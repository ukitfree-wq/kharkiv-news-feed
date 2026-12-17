"""Different-date guard for recurring announcements (all feeds, 17.12.2026).

A recurring announcement (transport changes, outages, daily schedules, forecasts) is
often repeated almost word for word on another day, only the date changes: the Odesa
city council post «15 грудня з 09:00 тимчасово зміниться рух трамваїв…» and the same
post for «17 грудня». Content and semantic dedup collapsed the 17.12 copies into the
15.12 ones.

Rule: when both items explicitly name a calendar date (``DD <month>``, ``DD.MM``) in
the title or the opening (~250 chars), the named dates are disjoint, and the two items
were published on different Kyiv days or more than 12 h apart, they are not duplicates
of each other.

* Copies of the SAME announcement (same named date) from different outlets still match.
* A next-day recap that names the event day («16 грудня») matches the 16.12 story.
* Forecasts for the same day (evening before / morning of) name the same date and match.
* Only dates near the item's own publish day (at most 14 days before, 7 after) count, so
  historical dates («з 24 лютого 2022») and street names («площа 10 Квітня») are ignored.
* An older copy that names no date at all (od-news «Три трамвайні та тролейбусні
  маршрути змінять рух в Одесі», 15.12, a duplicate kept as a semantic reference) is
  treated as belonging to its publish day, but only for an announcement published ahead
  of or on its named day and only when that copy is at least 2 days older and never
  mentions the named date.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

MONTHS = {
    "січня": 1, "лютого": 2, "березня": 3, "квітня": 4, "травня": 5, "червня": 6,
    "липня": 7, "серпня": 8, "вересня": 9, "жовтня": 10, "листопада": 11, "грудня": 12,
    "січень": 1, "лютий": 2, "березень": 3, "квітень": 4, "травень": 5, "червень": 6,
    "липень": 7, "серпень": 8, "вересень": 9, "жовтень": 10, "листопад": 11, "грудень": 12,
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
WORD_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})(?:-?(?:го|ого))?\s+(" + _MON + r")\b(?:\s+(\d{4}))?", re.IGNORECASE)
NUM_DATE_RE = re.compile(r"(?<![\d.:/])(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?![\d.:/])")
# «площа 10 Квітня», «вул. 28 Червня», «проспект 1 Травня»: a street, not a date.
# «який сьогодні, 16 грудня, втік»: the publication day of a repeated notice (missing
# person reposts on later days), not the date a recurring announcement is for.
TODAY_BEFORE_RE = re.compile(r"(?:сьогодні|сегодня|вчора|вчера)\s*,?\s*$", re.IGNORECASE)
STREET_BEFORE_RE = re.compile(
    r"(?:площ\w*|вулиц\w*|вул|проспект\w*|просп|бульвар\w*|бул|провул\w*|пров|набережн\w*|сквер\w*|шосе)\.?\s*$",
    re.IGNORECASE,
)
LEAD_CHARS = 250
# The undated-copy fallback applies only to planned announcements / schedules.
ANNOUNCEMENT_RE = re.compile(
    r"трамва|тролейбус|маршрут|рух\w*\s+(?:\S+\s+){0,3}?(?:транспорт|трамва|тролейбус)|громадськ\w*\s+транспорт|"
    r"погод|прогноз|синоптик|графік|розклад|перекри\w*\s+рух|змінит\w*\s+рух|обмеж\w*\s+рух",
    re.IGNORECASE,
)
# Routine power-outage schedules (ГПВ, «графік відключення світла», «погодинні
# відключення») are never separated by this guard: they stay deduplicated as before on
# every feed (many Lviv schedule copies are held back only by dedup).
OUTAGE_SCHEDULE_RE = re.compile(
    r"\bгпв\b|погодинн\w*\s+(?:\S+\s+){0,2}?(?:відключен|вимкнен)|(?:відключен|вимкнен)\w*\s+погодинн|"
    r"графік\w*\s+(?:\S+\s+){0,3}?(?:відключен|вимкнен|знеструмлен)|"
    r"(?:відключен|вимкнен)\w*\s+(?:електроенерг\w*|світла|електрики)|"
    r"(?:світл|електроенерг)\w*[^\n]{0,40}графік|графік\w*\s+світла|без\s+(?:світла|електроенерг\w*)",
    re.IGNORECASE,
)
MAX_DAYS_BEFORE = 14
MAX_DAYS_AFTER = 7
MIN_HOURS_APART = 12.0
UNDATED_MIN_DAYS_OLDER = 2


def _title_lead(item: dict) -> str:
    return (item.get("title") or "") + "\n" + (item.get("content_text") or "")[:LEAD_CHARS]


def is_outage_schedule(item: dict) -> bool:
    return bool(OUTAGE_SCHEDULE_RE.search(_title_lead(item)))


def is_announcement(item: dict) -> bool:
    blob = _title_lead(item)
    return bool(ANNOUNCEMENT_RE.search(blob)) and not OUTAGE_SCHEDULE_RE.search(blob)

_KYIV = None


def _kyiv_dt(published_at) -> datetime | None:
    """Stored timestamps are naive UTC."""
    global _KYIV
    if not published_at:
        return None
    try:
        from zoneinfo import ZoneInfo

        if _KYIV is None:
            _KYIV = ZoneInfo("Europe/Kyiv")
        s = str(published_at).replace("Z", "").replace("T", " ")[:19]
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_KYIV)
    except Exception:
        return None


def _resolve(day: int, mon: int, year: int | None, pub: date) -> date | None:
    if not (1 <= day <= 31 and 1 <= mon <= 12):
        return None
    years = [year] if year else [pub.year - 1, pub.year, pub.year + 1]
    best = None
    for y in years:
        if y < 100:
            y += 2000
        try:
            cand = date(y, mon, day)
        except ValueError:
            continue
        if best is None or abs((cand - pub).days) < abs((best - pub).days):
            best = cand
    return best


def find_dates(text: str, pub: date | None) -> set[date]:
    """Calendar dates named in ``text`` that lie near the publish day ``pub``."""
    if not text or pub is None:
        return set()
    out: set[date] = set()
    for m in WORD_DATE_RE.finditer(text):
        before = text[max(0, m.start() - 24):m.start()]
        if STREET_BEFORE_RE.search(before) or TODAY_BEFORE_RE.search(before):
            continue
        year = int(m.group(3)) if m.group(3) else None
        d = _resolve(int(m.group(1)), MONTHS[m.group(2).casefold()], year, pub)
        if d is not None:
            out.add(d)
    for m in NUM_DATE_RE.finditer(text):
        if TODAY_BEFORE_RE.search(text[max(0, m.start() - 24):m.start()]):
            continue
        year = int(m.group(3)) if m.group(3) else None
        d = _resolve(int(m.group(1)), int(m.group(2)), year, pub)
        if d is not None:
            out.add(d)
    return {d for d in out if -MAX_DAYS_BEFORE <= (d - pub).days <= MAX_DAYS_AFTER}


def opening_dates(item: dict) -> tuple[set[date], date | None]:
    pub_dt = _kyiv_dt(item.get("published_at"))
    pub = pub_dt.date() if pub_dt else None
    text = item.get("content_text") or ""
    blob = (item.get("title") or "") + "\n" + text[:LEAD_CHARS]
    return find_dates(blob, pub), pub


def _mentions(item: dict, dates: set[date], pub: date | None) -> bool:
    blob = (item.get("title") or "") + "\n" + (item.get("content_text") or "")
    return bool(find_dates(blob, pub) & dates)


def different_dates(a: dict, b: dict) -> bool:
    """True when ``a`` and ``b`` are recurring announcements for different dates."""
    ta, tb = _kyiv_dt(a.get("published_at")), _kyiv_dt(b.get("published_at"))
    if ta is None or tb is None:
        return False
    hours = abs((ta - tb).total_seconds()) / 3600.0
    if ta.date() == tb.date() and hours <= MIN_HOURS_APART:
        return False
    # Only planned / recurring announcements and schedules (transport changes, weather
    # forecasts, outage and daily schedules); ordinary stories that happen to name
    # different dates (obituaries, incidents, repeated search notices) are untouched.
    if is_outage_schedule(a) or is_outage_schedule(b):
        return False
    if not (is_announcement(a) and is_announcement(b)):
        return False
    da, _ = opening_dates(a)
    db, _ = opening_dates(b)
    if da and db:
        return da.isdisjoint(db)
    if not da and not db:
        return False
    # One side names no date in its opening: only an older, undated copy of an
    # announcement can be told apart, by its publish day.
    dated, undated, dd, td, tu = (a, b, da, ta, tb) if da else (b, a, db, tb, ta)
    if not ANNOUNCEMENT_RE.search((dated.get("title") or "") + "\n" + (dated.get("content_text") or "")[:LEAD_CHARS]):
        return False
    if tu >= td or (td.date() - tu.date()).days < UNDATED_MIN_DAYS_OLDER:
        return False
    # The announcement is published the day before or on its named day.
    if not any(0 <= (d - td.date()).days <= 1 for d in dd):
        return False
    # The undated copy names a date later in its text: not undated after all.
    if find_dates((undated.get("title") or "") + "\n" + (undated.get("content_text") or ""), tu.date()):
        return False
    return not _mentions(undated, dd, tu.date())
