"""Regression coverage for app startup and the private area during an outage."""
import os
import secrets
import subprocess
import sys
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import psycopg
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app import app
import auth_v49 as auth
import app_v05 as core
import big_hockey_v58 as big
import personal_v56 as personal


DATABASE_URL = "postgresql://db.invalid/hockey"


def test_import_does_not_contact_services():
    subprocess.run(
        [sys.executable, "-c", """
from unittest.mock import patch
with patch('psycopg.connect', side_effect=OSError) as db, \\
     patch('requests.Session.request', side_effect=OSError) as http:
    import app
    db.assert_not_called()
    http.assert_not_called()
"""],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "DATABASE_URL": DATABASE_URL},
        timeout=30,
        check=True,
    )


@pytest.fixture
def offline(monkeypatch):
    stores = (auth.STORE, personal.PERSONAL, personal.DEV, personal.CLOSET, personal.MEMORY)
    for store in stores:
        monkeypatch.setattr(store, "database_url", DATABASE_URL)
        for field in ("_error", "_schema_ready"):
            if hasattr(store, field):
                monkeypatch.setattr(store, field, getattr(store, field))
    monkeypatch.setenv("AUTH_SESSION_SECRET", secrets.token_urlsafe(34))
    # Do not run background refresh workers in route tests.
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    with patch("psycopg.connect", side_effect=psycopg.OperationalError("db.invalid")), \
            patch("requests.Session.request", side_effect=OSError):
        yield client
    client.close()


def test_public_pages_do_not_depend_on_nhl_or_postgres(offline, monkeypatch):
    monkeypatch.setattr(big.ska.feature, "_fetch_standings", lambda key: {"rows": [], "headers": []})
    load = Mock(side_effect=OSError)
    monkeypatch.setattr(big.nhl, "load_russians", load)
    assert offline.get("/health").status_code == 200
    assert offline.get("/").status_code == 200
    page = offline.get("/big-hockey")
    assert page.status_code == 200
    for label in ("СКА-система", "СКА-ВМФ", "СКА-1946", "Академия СКА",
                  "Турнирное положение", "НХЛ: Наши", "Россияне в НХЛ"):
        assert label in page.text
    load.assert_not_called()
    assert offline.get("/big-hockey/nhl").status_code == 503
    load.side_effect = None
    load.return_value = {"players": []}
    assert offline.get("/big-hockey/nhl").status_code == 503
    load.return_value = {"players": [{"name": "Test Player", "team": "WSH", "kind": "skater"}]}
    panel = offline.get("/big-hockey/nhl")
    assert panel.status_code == 200
    assert "Все россияне в текущих ростерах" in panel.text
    assert "Test Player" in panel.text


def test_slow_sources_do_not_block_navigation(offline, monkeypatch):
    pending = Future()
    monkeypatch.setattr(big.ska.standings, "request_standings", lambda key: pending)
    monkeypatch.setattr(core, "RUNS", {})
    with core.REFRESH_LOCK:
        page = offline.get("/")
    assert "schedule-update" in page.text
    assert "location.reload()" not in page.text
    assert "schedule-update" not in offline.get("/").text
    page = offline.get("/big-hockey")
    assert page.status_code == 200 and not pending.done()
    assert "Загружаем таблицу" in page.text
    assert "НХЛ: Наши" in page.text


def test_guest_calendar_and_refresh(offline, monkeypatch):
    now = datetime.now(core.MOSCOW)
    sample = [
        core.Game("test", str(i), "КХЛ", "СКА", f"Клуб {i}", now + timedelta(days=i))
        for i in (-2, 1, 2, 3, 5, 6, 90)
    ]
    monkeypatch.setattr(core, "GAMES", {i: g for i, g in enumerate(sample + [sample[-1]])})
    soup = BeautifulSoup(offline.get("/").text, "html.parser")
    assert soup.select_one('a[href="#calendar"]')
    matches = soup.select("#calendar .calendar-game")
    assert len(matches) == 6
    assert "Клуб 90" in matches[-1].get_text()
    assert soup.select_one('form[action="/"][method="get"] button.refresh')
    assert offline.post("/refresh").status_code == 303


def test_unavailable_stats_are_not_zeroes_and_club_fallback_preserves_real_zeroes(monkeypatch):
    nhl = big.nhl
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(nhl, "_cache", {})
    monkeypatch.setattr(nhl, "team_context", lambda *args: {})
    monkeypatch.setattr(nhl, "current_russian_roster", lambda: [
        {"id": 1, "name": "Skater", "team": "WSH", "position": "C"},
        {"id": 2, "name": "Missing", "team": "WSH", "position": "D"},
        {"id": 3, "name": "Goalie", "team": "WSH", "position": "G"},
    ])
    def fake_get(url, **kwargs):
        if url.startswith(nhl.STATS_BASE):
            assert "gameTypeId=2" in kwargs["params"]["cayenneExp"]
            raise OSError("no league report")
        assert url.endswith("/club-stats/WSH/20262027/2")
        return {
            "season": 20262027,
            "skaters": [{"playerId": "1", "gamesPlayed": 2, "goals": 0, "assists": 0, "points": 0}],
            "goalies": [{"playerId": 3, "gamesPlayed": 4, "wins": 2, "savePercentage": .925}],
        }
    monkeypatch.setattr(nhl, "_get", fake_get)
    data = nhl.load_russians(now)
    assert data["is_current"]
    players = {p["id"]: p for p in data["players"]}
    assert "2 И · 0+0 · 0 О" in big._stat_line(players[1])
    assert "Статистика пока недоступна" in big._stat_line(players[2])
    assert "SV% 0.925" in big._stat_line(players[3])
    leaders = big._leaders(data)
    assert "Skater" in leaders and "Goalie" in leaders and "Missing" not in leaders
    assert "для 2 из 3" in big._nhl_panel(data)


def test_guest_cannot_read_private_data(offline):
    for suffix in ("", "/storage", "/closet"):
        response = offline.get("/api/v1/personal-hockey" + suffix)
        assert response.status_code == 401
        assert "no-store" in response.headers["cache-control"]
    response = offline.get("/my-hockey")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")
    for path in ("/login", "/setup"):
        response = offline.get(path)
        assert response.status_code == 503
        assert "Личный раздел временно недоступен" in response.text
        assert "db.invalid" not in response.text
        assert "<form" not in response.text


def test_existing_session_gets_read_only_seed_during_outage(offline):
    offline.cookies.set(auth.COOKIE_NAME, auth.make_session_token())
    with patch.object(personal.PERSONAL, "_connect", side_effect=OSError("db.invalid")) as connect:
        page = offline.get("/my-hockey?saved=1")
        connect.assert_called_once()
    assert page.status_code == 200
    assert "Только чтение" in page.text
    assert "Тренировка сохранена" not in page.text
    assert "db.invalid" not in page.text
    soup = BeautifulSoup(page.text, "html.parser")
    assert not soup.select('form[action^="/my-hockey/"]')
    for tab in ("environment", "closet", "memory"):
        response = offline.get("/my-hockey/" + tab)
        assert response.status_code == 200
        assert "<html" in response.text
        assert "недоступн" in response.text
        assert "db.invalid" not in response.text
    response = offline.get("/api/v1/personal-hockey")
    assert response.json()["storage"]["read_only"]
    assert response.json()["storage"]["mode"] == "seed_read_only"
    assert "db.invalid" not in response.text
    assert offline.post("/my-hockey/session", headers={"origin": "https://testserver"}).status_code == 503
