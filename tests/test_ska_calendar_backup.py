from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pytest
import requests

from app import app
import app_v05 as core
import app_v33
import home_v44
import khl_schedule_v36 as ska
import ska_calendar as calendar


NOW = datetime(2026, 12, 26, 20, tzinfo=core.MOSCOW)


@pytest.fixture
def team(monkeypatch):
    monkeypatch.setattr(core, "GAMES", {})
    return next(t for t in core.TEAMS if t.key == "ska")


def row(stamp, clubs, score):
    return f"<tr><td>{stamp}</td><td>{stamp} {clubs}</td><td>{score}</td></tr>"


def test_ska_calendar_after_timeout_filters_scores_and_season(team):
    text = "<table>" + "".join([
        row("01.08.2026 15:00", "СКА – Лада", "2 : 1"),
        row("05.09.2026 17:00", "<b>СКА</b> – Лада", "4 : 3 ОТ"),
        row("25.12.2026 17:00", "СКА-ВМФ – Лада", "4 : 3"),
        row("26.12.2026 19:30", "СКА – Динамо М", "1 : 0"),
        row("29.12.2026 19:30", "СКА – Шанхайские Драконы", "0 : 0"),
        row("09.01.2027 17:00", "Локомотив – <a>СКА</a>", "– : –"),
        row("01.08.2027 15:00", "СКА – Лада", "– : –"),
    ]) + "</table>"
    with patch.object(ska, "datetime", wraps=datetime) as clock, \
         patch.object(ska.api, "_get_teams", side_effect=requests.ConnectTimeout), \
         patch("requests.get", return_value=Mock(content=text.encode())) as alternate:
        clock.now.return_value = NOW
        games = core.fetch_team(team)
    assert alternate.call_args.args[0] == calendar.URL
    assert len(games) == 3
    assert games[0].status == "finished" and games[0].decision == "OT"
    assert games[1].home_score is games[1].away_score is None
    assert games[2].start_at.year == 2027 and games[2].away_team == "СКА"
    assert all(g.status != "live" for g in games)


def test_league_recovery_replaces_backup_ids_in_both_refresh_paths(team):
    start = NOW + timedelta(days=1)
    static = calendar.upcoming_copy(NOW)
    fresh = core.Game("ska_calendar", "c", team.league, team.name, "A", start)
    league_game = core.Game("khl_api", "1", team.league, team.name, "A", start + timedelta(hours=1))
    other = core.Game("spbhl", "99", "СПбХЛ", "Эскулап", "B", start)
    core.GAMES[(other.source, other.source_game_id)] = other
    core.merge_team_games(team, static)
    core.merge_team_games(team, [fresh])
    core.merge_team_games(team, static)
    assert list(core.GAMES.values()) == [other, fresh]
    core.merge_team_games(team, [league_game])
    core.merge_team_games(team, [fresh])
    assert list(core.GAMES.values()) == [other, league_game]
    with patch.object(ska.api, "_get_teams", side_effect=requests.ConnectTimeout), \
         patch.object(calendar, "reserve") as alt, pytest.raises(requests.ConnectTimeout):
        core.fetch_team(team)
    alt.assert_not_called()


def test_offline_snapshot_is_labelled_and_expires(team):
    with patch("requests.get", side_effect=requests.ConnectTimeout):
        games = calendar.reserve(NOW)
    assert len(games) == 5
    assert len(calendar.upcoming_copy(games[0].start_at)) == 4
    assert calendar.upcoming_copy(games[-1].start_at) == []
    assert all(g.status == "scheduled" and g.home_score is g.away_score is None for g in games)
    core.merge_team_games(team, games)
    app_v33._backfill_home_arenas()
    assert all(g.arena is None for g in games)
    with patch.object(home_v44, "datetime", wraps=datetime) as clock:
        clock.now.return_value = NOW
        page = home_v44.render_home_v44()
    assert "СКА по календарю от 26.12.2026" in page and "Шанхайские Драконы" in page


def test_no_stale_schedule_when_backup_expires(team):
    with patch("requests.get", return_value=Mock(content=b"No data")), pytest.raises(ValueError):
        calendar.reserve(datetime(2027, 2, 1, tzinfo=core.MOSCOW))


def test_normal_source_is_still_primary(team):
    with patch.object(ska, "_ska_from_league", return_value=["league"]) as league, \
         patch.object(calendar, "reserve") as alt:
        assert core.fetch_team(team) == ["league"]
    league.assert_called_once_with("КХЛ")
    alt.assert_not_called()
