from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import threading
import time
from typing import Any

import requests


STATS_BASE = "https://api.nhle.com/stats/rest/en"
WEB_BASE = "https://api-web.nhle.com/v1"

_session = requests.Session()
_session.headers.update({
    "User-Agent": "HockeyHub/0.58 (+personal hockey dashboard)",
    "Accept": "application/json",
})

_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}


def _cached(key: str, ttl: int, loader):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now < hit[0]:
            return hit[1]
    value = loader()
    # An outage must not poison the 4-6 hour statistics/roster cache.
    if not value or (isinstance(value, dict) and (
        value.get("errors") or ("skaters" in value and not (value["skaters"] or value.get("goalies")))
    )):
        ttl = min(ttl, 30)
    with _lock:
        _cache[key] = (time.time() + ttl, value)
    return value


def _get(url: str, *, params: dict | None = None, timeout: int = 12) -> dict:
    response = _session.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    return response.json()


def season_id_for_date(now: datetime) -> int:
    year = now.year
    start = year if now.month >= 7 else year - 1
    return int(f"{start}{start + 1}")


def previous_season_id(season_id: int) -> int:
    start = int(str(season_id)[:4]) - 1
    return int(f"{start}{start + 1}")


def _stats(report: str, season_id: int, limit: int = 100) -> list[dict]:
    sort_property = "wins" if report.startswith("goalie/") else "points"
    params = {
        "isAggregate": "false",
        "isGame": "false",
        "sort": json.dumps([{"property": sort_property, "direction": "DESC"}], separators=(",", ":")),
        "start": 0,
        "limit": limit,
        "cayenneExp": f'seasonId={season_id} and gameTypeId=2 and nationalityCode="RUS"',
    }
    payload = _get(f"{STATS_BASE}/{report}", params=params)
    return payload.get("data") or []


def russian_stats(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    current = season_id_for_date(now)

    def load():
        errors: list[str] = []
        skaters: list[dict] = []
        goalies: list[dict] = []
        used = current

        try:
            skaters = _stats("skater/summary", current)
        except Exception as exc:
            errors.append(f"current skaters: {type(exc).__name__}: {exc}")

        try:
            goalies = _stats("goalie/summary", current)
        except Exception as exc:
            errors.append(f"current goalies: {type(exc).__name__}: {exc}")

        # A failed request in mid-season must not change the year of the leaderboard.
        if not skaters and not goalies and 7 <= now.month <= 9:
            used = previous_season_id(current)
            try:
                skaters = _stats("skater/summary", used)
            except Exception as exc:
                errors.append(f"previous skaters: {type(exc).__name__}: {exc}")
            try:
                goalies = _stats("goalie/summary", used)
            except Exception as exc:
                errors.append(f"previous goalies: {type(exc).__name__}: {exc}")

        return {
            "season_id": used,
            "current_season_id": current,
            "is_current": used == current,
            "skaters": skaters,
            "goalies": goalies,
            "errors": errors,
        }

    return _cached(f"rus-stats-{current}", 60 * 60 * 4, load)


def _team_abbr(value: str | None) -> str:
    if not value:
        return ""
    # Stats sometimes returns comma-separated teams after a trade.
    return value.split(",")[-1].strip().upper()


def player_rows(stats_payload: dict) -> list[dict]:
    rows: list[dict] = []

    for row in stats_payload.get("skaters") or []:
        rows.append({
            "id": row.get("playerId"),
            "name": row.get("skaterFullName") or row.get("playerName") or "—",
            "team": _team_abbr(row.get("teamAbbrevs") or row.get("teamAbbrev")),
            "position": row.get("positionCode") or "",
            "kind": "skater",
            "gp": row.get("gamesPlayed"),
            "goals": row.get("goals"),
            "assists": row.get("assists"),
            "points": row.get("points"),
            "plus_minus": row.get("plusMinus"),
        })

    for row in stats_payload.get("goalies") or []:
        rows.append({
            "id": row.get("playerId"),
            "name": row.get("goalieFullName") or row.get("playerName") or "—",
            "team": _team_abbr(row.get("teamAbbrevs") or row.get("teamAbbrev")),
            "position": "G",
            "kind": "goalie",
            "gp": row.get("gamesPlayed"),
            "wins": row.get("wins"),
            "losses": row.get("losses"),
            "ot_losses": row.get("otLosses"),
            "save_pct": row.get("savePct", row.get("savePercentage")),
            "gaa": row.get("goalsAgainstAverage"),
            "shutouts": row.get("shutouts"),
        })

    rows.sort(
        key=lambda x: (
            0 if x["kind"] == "skater" else 1,
            -(x.get("points") or 0) if x["kind"] == "skater" else -(x.get("wins") or 0),
            x.get("name") or "",
        )
    )
    return rows



NHL_TEAMS = (
    "ANA","BOS","BUF","CAR","CBJ","CGY","CHI","COL","DAL","DET","EDM","FLA",
    "LAK","MIN","MTL","NJD","NSH","NYI","NYR","OTT","PHI","PIT","SEA","SJS",
    "STL","TBL","TOR","UTA","VAN","VGK","WPG","WSH",
)


def _localized(value) -> str:
    if isinstance(value, dict):
        return value.get("default") or value.get("en") or next(iter(value.values()), "")
    return str(value or "")


def club_roster(team: str) -> dict:
    team = team.upper()
    def load():
        try:
            return _get(f"{WEB_BASE}/roster/{team}/current")
        except Exception as exc:
            print(f"[nhl] roster {team}: {type(exc).__name__}: {exc}", flush=True)
            return {}
    return _cached(f"roster-current-{team}", 60 * 60 * 6, load)


def current_russian_roster() -> list[dict]:
    def load():
        rows: list[dict] = []

        def one(team: str):
            payload = club_roster(team)
            found = []
            for section, fallback_pos in (("forwards", "F"), ("defensemen", "D"), ("goalies", "G")):
                for player in payload.get(section) or []:
                    country = (player.get("birthCountry") or player.get("countryCode") or "").upper()
                    if country != "RUS":
                        continue
                    first = _localized(player.get("firstName"))
                    last = _localized(player.get("lastName"))
                    found.append({
                        "id": player.get("id"),
                        "name": " ".join(x for x in (first, last) if x).strip() or "—",
                        "team": team,
                        "position": player.get("positionCode") or fallback_pos,
                    })
            return found

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(one, team) for team in NHL_TEAMS]
            for future in as_completed(futures):
                try:
                    rows.extend(future.result())
                except Exception as exc:
                    print(f"[nhl] roster discovery: {type(exc).__name__}: {exc}", flush=True)

        dedup: dict[int | str, dict] = {}
        for row in rows:
            key = row.get("id") or f'{row.get("team")}:{row.get("name")}'
            dedup[key] = row
        return sorted(dedup.values(), key=lambda x: (x.get("team") or "", x.get("name") or ""))

    return _cached("current-russian-roster", 60 * 60 * 6, load)


def _club_stats(team: str, season_id: int) -> list[dict]:
    """Regular-season club totals when the league-wide report is missing."""
    def load():
        try:
            data = _get(f"{WEB_BASE}/club-stats/{team}/{season_id}/2", timeout=6)
            if str(data.get("season", season_id)) != str(season_id):
                return []
            return player_rows(data)
        except Exception as exc:
            print(f"[nhl] stats {team}: {type(exc).__name__}", flush=True)
            return []

    return _cached(f"club-stats-{team}-{season_id}", 60 * 60, load)


def _fill_missing_stats(players: list[dict], season_id: int) -> None:
    """Keep actual zeroes and use only matches for this team, season and player."""
    missing = {}
    for player in players:
        if player.get("gp") is None and player.get("team") and player.get("id"):
            missing.setdefault(player["team"], {})[str(player["id"])] = player
    if not missing:
        return
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(_club_stats, team, season_id): team for team in missing}
        for future in as_completed(futures):
            by_id = missing[futures[future]]
            for row in future.result():
                player = by_id.get(str(row.get("id")))
                if not player or row["kind"] != player["kind"] or row.get("gp") is None:
                    continue
                for key in ("gp", "goals", "assists", "points", "wins", "save_pct"):
                    player[key] = row.get(key)
                player["club_stats"] = True


def merge_current_roster_with_stats(roster: list[dict], stats_rows: list[dict]) -> list[dict]:
    by_id = {str(row["id"]): row for row in stats_rows if row.get("id") is not None}
    result = []
    for player in roster:
        merged = dict(by_id.get(str(player.get("id"))) or {})
        merged.update({
            "id": player.get("id"),
            "name": player.get("name") or merged.get("name") or "—",
            "team": player.get("team") or merged.get("team") or "",
            "position": player.get("position") or merged.get("position") or "",
            "kind": "goalie" if (player.get("position") == "G") else "skater",
        })
        result.append(merged)

    result.sort(
        key=lambda x: (
            0 if x.get("kind") == "skater" else 1,
            -(x.get("points") or 0) if x.get("kind") == "skater" else -(x.get("wins") or 0),
            x.get("name") or "",
        )
    )
    return result


def club_schedule(team: str, season_id: int) -> list[dict]:
    team = (team or "").strip().upper()
    if not team:
        return []

    def load():
        try:
            payload = _get(f"{WEB_BASE}/club-schedule-season/{team}/{season_id}")
            return payload.get("games") or []
        except Exception as exc:
            print(f"[nhl] schedule {team}: {type(exc).__name__}: {exc}", flush=True)
            return []

    return _cached(f"schedule-{team}-{season_id}", 60 * 30, load)


def _game_start(game: dict) -> datetime | None:
    raw = game.get("startTimeUTC")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception:
        return None


def next_game(team: str, season_id: int, now: datetime | None = None) -> dict | None:
    now = now or datetime.now(timezone.utc)
    games = club_schedule(team, season_id)
    candidates = []
    for game in games:
        start = _game_start(game)
        state = game.get("gameState") or ""
        if start and start >= now and state not in {"FINAL", "OFF"}:
            candidates.append((start, game))
    return min(candidates, key=lambda x: x[0])[1] if candidates else None


def recent_game(team: str, season_id: int, now: datetime | None = None) -> dict | None:
    now = now or datetime.now(timezone.utc)
    games = club_schedule(team, season_id)
    candidates = []
    for game in games:
        start = _game_start(game)
        state = game.get("gameState") or ""
        if start and start <= now and state in {"FINAL", "OFF"}:
            candidates.append((start, game))
    return max(candidates, key=lambda x: x[0])[1] if candidates else None


def team_context(players: list[dict], current_season_id: int, now: datetime | None = None) -> dict[str, dict]:
    now = now or datetime.now(timezone.utc)
    teams = sorted({p.get("team") for p in players if p.get("team")})
    contexts: dict[str, dict] = {}

    # Keep first render bounded: schedule requests are done only once per unique team.
    def load(team: str):
        return team, next_game(team, current_season_id, now), recent_game(team, current_season_id, now)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(load, team) for team in teams]
        for future in as_completed(futures):
            try:
                team, nxt, recent = future.result()
                contexts[team] = {"next": nxt, "recent": recent}
            except Exception as exc:
                print(f"[nhl] team context: {type(exc).__name__}: {exc}", flush=True)

    return contexts


def load_russians(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    stats = russian_stats(now)
    stat_rows = player_rows(stats)
    roster = current_russian_roster()
    players = merge_current_roster_with_stats(roster, stat_rows) if roster else stat_rows
    if roster and stats["is_current"]:
        _fill_missing_stats(players, stats["season_id"])
    if stats["errors"]:
        print(f"[nhl] statistics: {len(stats['errors'])} failed reports, "
              f"{sum(p.get('gp') is not None for p in players)}/{len(players)} matched", flush=True)
    contexts = team_context(players, stats["current_season_id"], now)
    return {
        **stats,
        "players": players,
        "teams": contexts,
        "roster_source": "current" if roster else "stats-fallback",
        "loaded_at": datetime.now(timezone.utc).isoformat(),
    }
