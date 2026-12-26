"""Public SKA calendar fallback. No personal data, browser headers or cookies."""
from datetime import datetime, timedelta
import re

from bs4 import BeautifulSoup
import requests

import app_v05 as core

URL = "https://www.championat.com/hockey/_superleague/tournament/7092/teams/279576/result/"
# Moscow times checked on 26 December with the calendar above and
# https://www.sports.ru/hockey/club/ska/calendar/2026-2027/4084863/
_UPCOMING = (
    ("2026-12-27 17:00", "СКА", "Шанхайские Драконы"),
    ("2026-12-29 19:30", "СКА", "Шанхайские Драконы"),
    ("2027-01-04 17:00", "СКА", "Спартак"),
    ("2027-01-06 17:00", "СКА", "Спартак"),
    ("2027-01-09 17:00", "Локомотив", "СКА"),
)
_STAMP = re.compile(r"(\d{2}\.\d{2}\.\d{4})\s+(\d{1,2}:\d{2})")
_MATCH = re.compile(
    r"^\s*([А-Яа-яЁё0-9 .-]{1,39}?)\s+[—–-]\s+([А-Яа-яЁё0-9 .-]{1,39}?)"
    r"\s+(\d{1,2}|[—–-])\s*:\s*(\d{1,2}|[—–-])(?:\s+(ОТ|Б|ОБ))?(?:\s|$)"
)


def parse_calendar(page: str, now: datetime) -> list[core.Game]:
    games = {}
    for row in BeautifulSoup(page, "html.parser").select("tr"):
        text = core.compact(row.get_text(" ", strip=True))
        # Wide and mobile layouts can both contain the start time.
        dates = list(_STAMP.finditer(text))
        if not dates:
            continue
        stamp = dates[-1]
        m = _MATCH.match(text[stamp.end():])
        if not m:
            continue
        home, away, hs, aw, extra = m.groups()
        if "СКА" not in (home, away) or home == away:
            continue
        try:
            start = datetime.strptime(" ".join(stamp.groups()), "%d.%m.%Y %H:%M").replace(tzinfo=core.MOSCOW)
        except ValueError:
            continue
        if not "2026-09-05" <= start.date().isoformat() <= "2027-03-20":
            continue
        ref = "ska-" + start.strftime("%Y%m%d")
        game = core.Game("ska_calendar", ref, "КХЛ", home, away, start, source_url=URL)
        # This source is not live. Ignore running, missing and tied scores.
        if start <= now:
            if (start > now - timedelta(hours=6) or not hs.isdigit() or not aw.isdigit()
                    or int(hs) == int(aw) or re.search(r"перенес|отмен|период|live", text, re.I)):
                continue
            game.home_score, game.away_score = int(hs), int(aw)
            game.status = "finished"
            game.decision = {"ОТ": "OT", "Б": "SO", "ОБ": "SO"}.get(extra)
        games[ref] = game
    return sorted(games.values(), key=lambda g: g.start_at)


def upcoming_copy(now: datetime) -> list[core.Game]:
    games = []
    for stamp, home, away in _UPCOMING:
        start = datetime.fromisoformat(stamp).replace(tzinfo=core.MOSCOW)
        if start > now:
            games.append(core.Game("ska_snapshot", "ska-" + start.strftime("%Y%m%d"),
                                   "КХЛ", home, away, start, source_url=URL))
    return games


def reserve(now: datetime) -> list[core.Game]:
    if not "2026-09-05" <= now.date().isoformat() <= "2027-03-20":
        raise ValueError("Нет дополнительного календаря на эту дату")
    try:
        response = requests.get(URL, headers={"User-Agent": "HockeyHub/0.59"}, timeout=(4, 6))
        response.raise_for_status()
        games = parse_calendar(response.content.decode("utf-8", "replace"), now)
        if games:
            print(f"[schedule] СКА: alternate schedule {len(games)}", flush=True)
            return games
    except requests.RequestException as error:
        print(f"[schedule] СКА: alternate calendar {type(error).__name__}", flush=True)
    with core.LOCK:
        if any(g.source == "ska_calendar" for g in core.GAMES.values()):
            raise ValueError("Сохранён предыдущий календарь СКА")
    games = upcoming_copy(now)
    if not games:
        raise ValueError("Нет свежего календаря СКА")
    print(f"[schedule] СКА: dated schedule only {len(games)}", flush=True)
    return games
