import os
import subprocess
import sys
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from app import app
from journal_link import journal_url

SITE = "https://my-journal.example.chatgpt.site"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("HOCKEY_JOURNAL_URL", SITE + "/")
    with patch("psycopg.connect", side_effect=AssertionError) as db, \
            patch("requests.Session.request", side_effect=OSError):
        c = TestClient(app, base_url="https://testserver", follow_redirects=False)
        yield c
        c.close()
        db.assert_not_called()


def test_tabs_only_pass_a_fixed_destination(client):
    for tab in ("", "environment", "closet", "memory", "archive"):
        path = "/my-hockey" + ("/" + tab if tab else "")
        result = client.get(path + "?private=notes&next=https://example.com")
        assert result.status_code == 303
        assert result.headers["location"] == SITE + "/" + ("?tab=" + tab if tab else "")
        assert result.headers["referrer-policy"] == "no-referrer"
        assert "no-store" in result.headers["cache-control"]
    for route in ["/login", "/setup"]:
        assert client.get(route).headers["location"] == SITE + "/"


def test_private_post_and_legacy_api_never_reach_remote(client):
    for path in ("/setup", "/login", "/my-hockey/session", "/my-hockey/memory", "/my-hockey/closet/item/3/delete"):
        response = client.post(path, data={"note": "personal"})
        assert response.status_code == 410
        assert "location" not in response.headers
    for path in ("/api/v1/personal-hockey", "/my-hockey/memory/photo/1"):
        assert client.get(path).status_code == 410


def test_public_home_stays_separate(client):
    with patch("auth_v49.verify_session_token", return_value=True):
        page = client.get("/")
    assert page.status_code == 200 and 'href="/my-hockey"' in page.text
    assert "Вход через ChatGPT" in page.text
    assert "24,65" not in page.text
    assert client.get("/health").status_code == 200
    assert client.get("/api/v1/games?team=Эскулап").status_code == 200


def test_old_mirror_and_private_bootstrap_stay_off():
    subprocess.run([sys.executable, "-c", """
from unittest.mock import patch
from app import app
import app_v34,personal_v56
assert not app_v34.STORE.status()['enabled']
with patch('personal_v56.Thread') as thread:
    personal_v56.start_homework_sync()
    thread.assert_not_called()
"""], env={**os.environ,"HOCKEY_JOURNAL_URL":SITE,"DATABASE_URL":"postgresql://db.invalid/account"}, check=True, timeout=30)


def test_rejects_non_site_origin(monkeypatch):
    for invalid in ["http://x.chatgpt.site", "https://x.chatgpt.site.spoof.com", "https://a.com@x.chatgpt.site", SITE+"?token=123"]:
        monkeypatch.setenv("HOCKEY_JOURNAL_URL", invalid)
        assert not journal_url()
