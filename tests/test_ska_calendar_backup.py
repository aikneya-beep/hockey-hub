from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pytest
import requests

from app import app
import app_v05 as core
import khl_schedule_v36 as ska


@pytest.fixture
def team(monkeypatch):
    monkeypatch.setattr(core, "GAMES", {})
    return next(t for t in core.TEAMS if t.key == "ska")


def test_ska_calendar_on_cold_start_uses_existing_club_parser(team):
    def row(*values):
        return "".join(f"<span>{v}</span>" for v in values)

    text = (
        row("2026/2027")
        + row("01.08", "Сб", "15:00", "СКА", "4", ":", "0", "A")
        + row("22.09", "Вт", "19:30", "СКА", "2", ":", "1", "Овертайм", "B")
        + row("01.03", "Пн", "19:00", "C", "0", ":", "0", "СКА")
        + row("22.09.2027", "Ср", "15:00", "СКА", "-", ":", "-", "D")
    )
    now = datetime(2026, 12, 26, tzinfo=core.MOSCOW)
    with patch.object(ska, "datetime", wraps=datetime) as clock, \
         patch.object(ska.api, "_get_teams", side_effect=requests.ConnectTimeout), \
         patch("requests.get", return_value=Mock(text=text)) as club:
        clock.now.return_value = now
        games = core.fetch_team(team)
    assert club.call_args.args[0] == ska.SKA_GAMES_URL
    assert len(games) == 2
    assert games[0].status == "finished" and games[0].decision == "OT"
    assert games[1].start_at.year == 2027 and games[1].status == "scheduled"
    assert games[1].home_score is games[1].away_score is None


def test_league_recovery_replaces_club_ids_in_both_refresh_paths(team):
    start = datetime(2026, 12, 25, 19, tzinfo=core.MOSCOW)
    club_game = core.Game("кхл_ska_site", "c", team.league, team.name, "A", start)
    league_game = core.Game("khl_api", "1", team.league, team.name, "A", start + timedelta(hours=1))
    other = core.Game("spbhl", "99", "СПбХЛ", "Эскулап", "B", start)
    core.GAMES[(other.source, other.source_game_id)] = other
    core.merge_team_games(team, [club_game])
    assert len(core.GAMES) == 2
    core.merge_team_games(team, [league_game])
    core.merge_team_games(team, [club_game])
    assert list(core.GAMES.values()) == [other, league_game]
    with patch.object(ska.api, "_get_teams", side_effect=requests.ConnectTimeout), \
         patch.object(core, "fetch_ska_site") as club, pytest.raises(requests.ConnectTimeout):
        core.fetch_team(team)
    club.assert_not_called()


def test_unusable_calendar_does_not_invent_matches(team):
    with patch.object(ska.api, "_get_teams", side_effect=requests.ConnectTimeout), \
         patch.object(core, "fetch_ska_site", return_value=[]), pytest.raises(ValueError):
        core.fetch_team(team)


def test_normal_source_is_still_primary(team):
    with patch.object(ska, "_ska_from_league", return_value=["league"]) as league, \
         patch.object(core, "fetch_ska_site") as club:
        assert core.fetch_team(team) == ["league"]
    league.assert_called_once_with("КХЛ")
    club.assert_not_called()
