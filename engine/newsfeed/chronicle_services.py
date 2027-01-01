"""Time-aware service announcements for the 20:00 daily chronicle."""
from __future__ import annotations

import contextvars
import functools
import hashlib
import inspect
import json
import os
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
I = re.I
MONTHS = ["січня", "лютого", "березня", "квітня", "травня", "червня",
          "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"]
CTX: contextvars.ContextVar = contextvars.ContextVar("chronicle_services", default=None)
MARK = "ЧАСОВИЙ СТАТУС СЕРВІСНИХ ПОВІДОМЛЕНЬ"

KINDS = {
    "power": r"\bсвітл(?:о|а|ом)\b|електроенерг\w*|електропостач\w*|електроживлен\w*|погодинн\w+\s+відключен\w*|\bгпв\b|знеструм\w*|\bнапруг\w*",
    "water": r"\bвод(?:а|и|у|ою)\b|водопостач\w*|водоканал\w*",
    "gas": r"\bгаз(?:у|ом)?\b|газопостач\w*",
    "heating": r"опален\w*|теплопостач\w*|\bтепла\b",
    "road": r"\b(?:доріг|дорог\w*|вулиц\w*|вул\b|міст|мосту|мости|проспект\w*|автошлях\w*|трас\w*|проїзд\w*)|рух\s+(?:транспорт|авто)",
    "transport": r"транспорт\w*|автобус\w*|тролейбус\w*|трамва\w*|\bметро\b|маршрут\w*|поїзд\w*|потяг\w*|електричк\w*",
}
OFF = (r"відключ\w*|вимкн\w*|вимика\w*|знеструм\w*|не\s+буде|не\s+будуть|"
       r"буд(?:е|уть)\s+(?:\w+\s+)?(?:відсутн|без)|без\s+(?:світла|води|газу|тепла|опалення)|"
       r"припин\w*|припинен\w*|\bгпв\b|відсутн\w*|погодинн\w+\s+відключен")
ROAD = r"перекри(?:ють|ємо|ватимуть|вається|ваються|ття|то|тий|та|те|є)|закри(?:ють|ватимуть)|обмеж(?:ать|уватимуть|ення\s+руху)|змінять\s+рух"
TRANS = (r"не\s+курсуватим\w*|не\s+ходитим\w*|курсуватим\w*\s+(?:змінен|інш)|"
         r"(?:змін\w*|припин\w*|обмеж\w*|скас\w*)\s+(?:\w+\s+){0,2}(?:рух|маршрут|курсув|робот)|"
         r"(?:рух|маршрут)\w*\s+(?:\w+\s+){0,3}(?:змін|припин|не\s+буде|обмеж)|припинять\s+курсувати")
ANNOUNCE = re.compile(
    r"\b(?:буде|будуть|відключ(?:ать|атимуть|имо)|вимкн(?:уть|емо)|вимикатимуть|"
    r"знеструмлять|припин(?:ять|иться|яться)|перекри(?:ють|ємо|ватимуть)|закриють|"
    r"обмеж(?:ать|уватимуть)|змін(?:ять|яться|иться|юватимуть)|не\s+курсуватимуть|не\s+ходитимуть|"
    r"планує\w*|плануємо|заплан\w*|попереджа\w*|завтра|післязавтра|діятимуть|"
    r"застосовуватимуть\w*|планов\w*|графік\w*|перекриття|тимчасов\w+\s+змін\w*)\b", I)
STRIKE = re.compile(r"\b(?:обстріл\w*|атак\w*|атакув\w*|удару?|удар\w*|влучан\w*|влучил\w*|бпла|дрон\w*|ракет\w*|каб|авіабомб\w*|артилер\w*)\b", I)

# past, future, noun, restoration genitive, fully restored
WORDS = {
    "power": ("не було світла", "не буде світла", "відключення світла", "електропостачання", "електропостачання відновлено"),
    "water": ("не було води", "не буде води", "відключення води", "водопостачання", "водопостачання відновлено"),
    "gas": ("не було газу", "не буде газу", "відключення газу", "газопостачання", "газопостачання відновлено"),
    "heating": ("не було опалення", "не буде опалення", "відключення опалення", "теплопостачання", "теплопостачання відновлено"),
    "road": ("було перекрито рух", "перекриють рух", "перекриття руху", "руху", "рух відновлено"),
    "transport": ("діяли зміни в русі громадського транспорту", "діятимуть зміни в русі громадського транспорту",
                  "зміну руху громадського транспорту", "звичайного руху транспорту", "звичайний рух транспорту відновлено"),
}

T = r"(?:[01]?\d|2[0-4])[:.][0-5]\d"
RANGE = re.compile(rf"(?<![\d.:])(?:(?:з|із|зі|від)\s+)?({T})\s*(?:годин\w*\s*)?(?:до|[-–—])\s*({T})(?![\d.:])", I)
START = re.compile(rf"\b(?:з|із|зі|від|о|об)\s+({T})(?![\d.:])", I)
END = re.compile(rf"\bдо\s+({T})(?![\d.:])", I)
DATE = re.compile(
    rf"\b(\d{{1,2}})\s+({'|'.join(MONTHS)})\b(?:\s+(20\d\d))?"
    r"|\b(\d{1,2})\.(\d{1,2})\.(20\d\d|\d\d)\b"
    r"|\b(післязавтра|завтра|сьогодні|вчора)\b", I)
CAP = r"[А-ЯІЇЄҐ][\w'’ʼ-]*"
LOC = re.compile(
    rf"(?<!\w)(?P<p>[ВвУу]|[Нн]а|[Пп]о)\s+"
    rf"(?P<part>частині\s+|території\s+)?"
    rf"(?:"
    rf"{CAP}\s+(?:(?:міської|селищної|сільської|територіальної)\s+)?(?:громаді|громади|районі|району|області)"
    rf"|(?:вулиці|проспекті|проспекту|бульварі|вул\.)\s*{CAP}(?:\s+{CAP})?"
    rf"|(?:місті|міста|селі|селищі|мікрорайоні)\s*{CAP}"
    rf"|{CAP}(?:\s+{CAP})?\s+(?:узвозі|вулиці|проспекті|бульварі|площі|мосту|шосе)"
    rf"|(?:м|с|смт)\.\s*{CAP}"
    rf"|Харківщині|Одещині|Дніпропетровщині|Харкові|Харків|Одесі|Одесу|Дніпрі|Дніпро|Ізюмі|Балаклії|Чугуєві|Лозовій|Дергачах|Люботині|"
    rf"Кривому\s+Розі|Нікополі|Кам['’]янському|Павлограді|Ізмаїлі|Чорноморську|Білгород-Дністровському"
    rf")(?!\w)")


def aw():
    from newsfeed import attack_wave
    return attack_wave


def clean(s) -> str:
    return " ".join(str(s or "").split())


def stamp(d: dict):
    v = aw()._item_dt(d)
    return v.astimezone(KYIV) if v else None


def identity(d: dict):
    return d.get("source_url") or d.get("canonical_url") or d.get("key") or d.get("id") or id(d)


def daystr(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]}"


def cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def find_dates(text: str, base: date) -> list[date]:
    explicit, relative = [], []
    for m in DATE.finditer(text):
        # Capitalized month names are often street names, e.g. «площа 10 Квітня».
        if m.group(2) and m.group(2)[0].isupper() and not m.group(2).isupper():
            continue
        try:
            if m.group(1) or m.group(4):
                n = int(m.group(1) or m.group(4))
                mo = MONTHS.index(m.group(2).lower()) + 1 if m.group(2) else int(m.group(5))
                y = int(m.group(3) or m.group(6) or base.year)
                if y < 100:
                    y += 2000
                if not (m.group(3) or m.group(6)):
                    if mo == 1 and base.month == 12:
                        y += 1
                    elif mo == 12 and base.month == 1:
                        y -= 1
                explicit.append(date(y, mo, n))
            else:
                delta = {"післязавтра": 2, "завтра": 1, "сьогодні": 0, "вчора": -1}[m.group(7).lower()]
                relative.append(base + timedelta(days=delta))
        except ValueError:
            continue
    return list(dict.fromkeys(explicit or relative))


def moment(d: date, t: str) -> datetime:
    h, m = map(int, re.split(r"[:.]", t))
    return datetime(d.year, d.month, d.day, tzinfo=KYIV) + timedelta(hours=h, minutes=m)


def schedule(text: str, base: date, assume_base: bool = False) -> dict:
    ds = find_dates(text, base)
    d = ds[0] if ds else (base if assume_base else None)
    normt = lambda x: '%02d:%02d' % tuple(map(int, re.split(r'[:.]', x)))
    ranges = list(dict.fromkeys((normt(m.group(1)), normt(m.group(2))) for m in RANGE.finditer(text)))
    rest = RANGE.sub(" ", text)
    # Do not read components of numeric dates as clock times.
    rest = DATE.sub(" ", rest)
    s = e = None
    uncertain = len(ds) > 1 or len(ranges) > 1 or d is None
    if ranges:
        a, b = ranges[0]
    else:
        ma, mb = START.search(rest), END.search(rest)
        a, b = (ma.group(1) if ma else None), (mb.group(1) if mb else None)
        if len({normt(x) for x in START.findall(rest)}) > 1 or len({normt(x) for x in END.findall(rest)}) > 1:
            uncertain = True
    if d:
        s = moment(d, a) if a else None
        e = moment(d, b) if b else None
        if s and e and e <= s:
            e += timedelta(days=1)
    return {"date": d, "start": s, "end": e, "uncertain": uncertain}


def status(info: dict, now: datetime) -> str:
    d, s, e = info["date"], info["start"], info["end"]
    if info.get("uncertain"):
        return "unknown"
    if s and now < s:
        return "future"
    if e and now >= e:
        return "finished"
    if s and e:
        return "ongoing"
    if s:
        return "started"
    if d and d > now.date():
        return "future"
    if d and d < now.date() and not e:
        return "finished"
    return "unknown"


def service_kind(text: str) -> str | None:
    # Classify by the first sentence that actually describes an interruption.
    for sen in re.split(r"(?<=[.!?;])\s+(?=[А-ЯІЇЄҐA-Z])", text):
        sen = re.sub(r"без\s+(?:відключення|припинення)\s+\w+|не\s+буде\s+відключень", " ", sen, flags=I)
        util = []
        for k in ("power", "water", "gas", "heating"):
            for m in re.finditer(KINDS[k], sen, I):
                nearby = sen[max(0, m.start() - 80):m.end() + 65]
                if re.search(OFF, nearby, I):
                    util.append((m.start(), k))
        actions = []
        if util:
            # Prioritize the utility closest after an interruption verb, otherwise the earliest one.
            moff = re.search(OFF, sen, I)
            after = [u for u in util if moff and u[0] >= moff.start()]
            before = [u for u in util if moff and u[0] < moff.start()]
            chosen = min(after) if after else max(before)
            actions.append((moff.start() if moff else chosen[0], chosen[1]))
        tr = re.search(TRANS, sen, I)
        rd = re.search(ROAD, sen, I)
        if tr and re.search(KINDS["transport"], sen, I):
            actions.append((tr.start(), "transport"))
        if rd and (re.search(KINDS["road"], sen, I) or re.search(r"перекри\w*\s+рух", sen, I)):
            actions.append((rd.start(), "road"))
        if actions:
            return min(actions)[1]
    return None


def location(text: str) -> str:
    for upper, normal in (("НА ХАРКІВЩИНІ", "на Харківщині"), ("НА ОДЕЩИНІ", "на Одещині"),
                          ("НА ДНІПРОПЕТРОВЩИНІ", "на Дніпропетровщині")):
        text = text.replace(upper, normal)
    m = LOC.search(text)
    if not m:
        return ""
    p = m.group("p").lower()
    rest = m.group(0)[len(m.group("p")):].strip()
    if p == "по":
        p = "на"
    elif p in ("у", "в"):
        p = "у"
    # The original text remains available to the AI; use only grammatically safe locations.
    if m.group("p").lower() == "по" and not re.match(r"(?:вулиц|вул|проспект)", rest):
        return ""
    if m.group(0).startswith(("в Одесу", "В Одесу", "у Одесу", "у Харків", "у Дніпро")):
        return ""
    if not m.group("part") and re.search(r"(?:громади|району)$", rest):
        return ""
    if p == "у" and re.match(r"[аеєиіїоуюя]", rest, I):
        p = "в"
    return f"{p} {rest}"


def opening(d: dict) -> str:
    title = clean(d.get("title"))
    body = clean(d.get("content_text"))
    # Address lists follow the announcement itself.
    head = re.split(r"\bа\s+саме\b|:\s*(?=(?:с\.|вул\.|м\.))", body, maxsplit=1, flags=I)[0][:650]
    norm = lambda x: re.sub(r"\W+", " ", x.lower()).strip()
    if title and norm(title) not in norm(head):
        return clean(title + ". " + head)
    return head or title


def analyze(d: dict) -> dict | None:
    if not d or d.get("_lone_attack"):
        return None
    pub = stamp(d)
    if not pub:
        return None
    title = clean(d.get("title"))
    head = opening(d)
    if STRIKE.search(title) or STRIKE.search(re.split(r"(?<=[.!?])\s+", clean(d.get("content_text")), maxsplit=1)[0]):
        # Scheduled outages whose notice only cites shelling as a background reason are still notices.
        if not re.search(r"(?:єдина|об['’]єднана|об['’]єднаній)\w*\s+енергосистем|укренерго", head, I) or d.get("_attack_cluster"):
            return None
        if re.search(r"залишил\w*\s+без|знеструмлен|знеструмил", title, I):
            return None
    kind = service_kind(head)
    if not kind or not ANNOUNCE.search(head):
        return None
    # A restoration or cancellation report is an update, not a new announcement.
    first = title or head
    upd = update_type(first, kind)
    if upd:
        return None
    info = schedule(head, pub.date(), assume_base=True)
    explicit = find_dates(head, pub.date())
    if not explicit and not info["start"] and not info["end"]:
        info["uncertain"] = True

    if re.search(r"аварійн\w*\s+(?:\w+\s+)?відключен|екстрені\s+відключен|екстрених\s+відключен", head, I):
        cause = "через аварійні відключення"
    elif re.search(r"аварійн\w*\s+(?:\w+\s+)?(?:робіт|роботи|ремонт)", head, I):
        cause = "через аварійні ремонтні роботи"
    elif re.search(r"\b(?:через|внаслідок|унаслідок|у\s+зв['’ʼ]язку\s+з)\s+(?:\w+\s+){0,2}(?:авар\w*|порив\w*|прорив\w*)", head, I):
        cause = "через аварію"
    elif re.search(r"планов\w*\s+(?:\w+\s+)?(?:робіт|робот|ремонт)", head, I):
        cause = "через планові роботи"
    elif re.search(r"ремонт\w*", head, I):
        cause = "через ремонтні роботи"
    elif re.search(r"графік\w*|\bгпв\b", head, I):
        cause = "за графіком"
    elif re.search(r"планов\w*", head, I):
        cause = "за планом"
    else:
        cause = "як попереджали"
    restricted = kind == "road" and bool(re.search(r"обмеж\w*", head, I)) and not re.search(r"перекри|закри", head, I)
    modes = []
    if kind == "transport":
        subject = title + " " + head[:250]
        for stem, name in (("трамва", "трамваїв"), ("тролейбус", "тролейбусів"),
                           ("автобус", "автобусів"), (r"\bметро\b", "метро"),
                           (r"поїзд|потяг", "поїздів")):
            if re.search(stem, title or subject, I):
                modes.append(name)
        if not modes:
            for stem, name in (("трамва", "трамваїв"), ("тролейбус", "тролейбусів"), ("автобус", "автобусів")):
                if re.search(stem, head[:250], I):
                    modes.append(name)
    info.update(kind=kind, cause=cause, location=location(head), pub=pub, update=None,
                restricted=restricted, modes=modes)
    return info


def update_type(text: str, kind: str) -> str | None:
    t = clean(text)
    if re.search(r"не\s+(?:було\s+)?(?:скасовано|скасували|відновлено|відновили|перенесено)", t, I):
        return None
    if re.search(r"\b(?:скасовано|скасували|скасовуємо|скасовується|відмінено|відмінили|скасовані)\b", t, I):
        return "cancelled"
    if re.search(r"\b(?:перенесено|перенесли|переносимо|переноситься|перенесені|перенесений)\b", t, I):
        return "moved"
    if re.search(r"(?:розпочат\w*|почал\w*|розпочал\w*|триває|тривають)\s+(?:\w+\s+){0,3}"
                 r"(?:віднов\w*|подач\w*|подаван\w*|подава\w*|подавати|підключ\w*)|"
                 r"(?:поступово|частково)\s+(?:віднов\w*|пода\w*)|"
                 r"відновлю(?:ють|ємо|ється|ються|ють|є)", t, I):
        return "restoring"
    if re.search(r"\b(?:відновлено|відновили|відновлені|відновлено|повернули|повернулося|"
                 r"відкрили\s+рух|рух\s+відкрито|відкрито\s+рух)\b", t, I):
        if re.search(r"частков|частині|частина|деяким|окремим", t, I):
            return "restoring"
        return "restored"
    return None


def topic(text: str, kind: str) -> bool:
    return bool(re.search(KINDS[kind], text or "", I) or (kind == "road" and re.search(r"\bрух\w*\s+(?:віднов|відкр)|віднов\w*\s+рух", text or "", I)))


def same_feed(a: dict, b: dict) -> bool:
    if a.get("feed_id") and b.get("feed_id"):
        return a["feed_id"] == b["feed_id"]
    return bool(a.get("publisher") and a.get("publisher") == b.get("publisher"))


def places(d: dict, text: str | None = None) -> set[str]:
    text = opening(d) if text is None else text
    out = set()
    for m in LOC.finditer(text):
        for w in re.findall(CAP, m.group(0)):
            if len(w) >= 4 and w.lower() not in MONTHS:
                out.add(w.lower()[:5])
    # Village/address mentions help match updates that name a specific affected village.
    for w in re.findall(rf"(?<!\w)(?:с\.|смт\.?|сел\.|м\.|вул\.|селі|місті|мікрорайоні)\s*({CAP})", 
                        clean((d.get("content_text") or "") if text == opening(d) else text)):
        if len(w) >= 4:
            out.add(w.lower()[:5])
    return out


def reply_target(u: dict, ctx: dict) -> str | None:
    for k in ("reply_to", "reply_to_url"):
        if u.get(k):
            return str(u[k])
    url = str(u.get("source_url") or u.get("canonical_url") or "")
    if not re.fullmatch(r"https://t\.me/\w+/\d+", url):
        return None
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("CHRONICLE_AI", "1") == "0":
        return None
    cache = ctx["replies"]
    if url not in cache:
        if len(cache) >= 4:
            return None
        cache[url] = None
        try:
            import urllib.request
            from bs4 import BeautifulSoup
            req = urllib.request.Request(url + "?embed=1&mode=tme", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=3) as r:
                soup = BeautifulSoup(r.read(500000), "html.parser")
            a = soup.select_one("a.tgme_widget_message_reply")
            if a and a.get("href"):
                cache[url] = a["href"].split("?")[0]
        except Exception:
            pass
    return cache[url]


def basic(d: dict, ctx: dict) -> dict | None:
    key = (identity(d), clean(d.get("title")), clean(d.get("content_text"))[:150], bool(d.get("_lone_attack")))
    cache = ctx["basic"]
    if key not in cache:
        cache[key] = analyze(d)
    return cache[key]


def find_update(d: dict, info: dict, ctx: dict) -> dict | None:
    latest = None
    base = info["pub"]
    kind = info["kind"]
    for u in ctx["pool"]:
        ud = stamp(u)
        if ud is None or not (base < ud <= ctx["now"]) or identity(u) == identity(d):
            continue
        if u.get("peer") or str(u.get("key") or "").startswith("P:"):
            continue
        a = aw()
        if not a._chron_is_official(u) or not a._chron_region_ok(u, a.FAMILIES.get(ctx["region"], "")):
            continue
        if str(u.get("skip_reason") or "").startswith(("off_region", "national")):
            continue
        text = clean(u.get("content_text") or u.get("title"))[:700]
        typ = update_type(text, kind)
        if not typ:
            continue
        same = same_feed(d, u)
        named = topic(text, kind)
        if re.search(r"тривог\w*\s+скас|скас\w*\s+(?:\w+\s+)?тривог|захід\w*\s+скас|скас\w*\s+(?:\w+\s+)?захід", text, I) and not topic(text, kind):
            continue
        if not named:
            other = any(topic(text, k) for k in KINDS if k != kind)
            if other or not same or len(text) > 220:
                continue
            # Generic restoration must still refer to a utility or to traffic.
            if not re.search(r"абонент|споживач|напруг|постач|подач|подава|відключ|вимкн|перекри|^\W*(?:скасовано|скасували|відновлено)[.!]?\s*$", text, I):
                continue

        target = None
        if same and (u.get("reply_to") or u.get("reply_to_url") or (len(text) <= 220 and not places(u, text))):
            target = reply_target(u, ctx)
        direct = False
        if target:
            norm = lambda x: re.sub(r"^https?://(?:www\.)?t\.me/(?:s/)?", "", str(x or "")).rstrip("/").lower()
            if not any(norm(target) == norm(x) for x in (d.get("source_url"), d.get("canonical_url")) if x):
                continue
            direct = True

        if not direct:
            if typ in ("restoring", "restored"):
                st = info["start"] or datetime.combine(info["date"] or base.date(), datetime.min.time(), KYIV)
                if ud < st:
                    continue
            ds = find_dates(text, ud.date())
            if typ != "moved" and ds and info["date"] not in ds:
                continue
            if info["date"] and info["date"] < ud.date() and info["date"] not in ds and typ != "moved":
                continue
            mine, theirs = places(d), places(u, text)
            shared = mine & theirs
            if theirs and not shared:
                continue
            if not same and not shared:
                continue
            if not shared or same:
                # Without a direct reply, use the latest relevant notice from the same source.
                candidates = []
                for o in list(ctx["pool"]) + [d]:
                    od = stamp(o)
                    if not od or od >= ud or not same_feed(o, d):
                        continue
                    oi = basic(o, ctx)
                    if not oi or oi["kind"] != kind:
                        continue
                    if oi["date"] and oi["date"] != (info["date"] or oi["date"]) and oi["date"] != ud.date():
                        continue
                    if typ in ("restoring", "restored") and oi["start"] and oi["start"] > ud:
                        continue
                    if typ in ("cancelled", "moved") and oi["end"] and oi["end"] <= ud:
                        continue
                    if theirs and not (places(o) & theirs):
                        continue
                    candidates.append((od, o))
                if candidates:
                    newest = max(candidates, key=lambda x: x[0])[1]
                    if identity(newest) != identity(d):
                        continue
                # Older events from another day are not updated by an unspecified generic post.
                if base.date() != ud.date() and not ds:
                    continue
        if latest is None or ud >= latest["dt"]:
            fam = a.FAMILIES.get(ctx["region"], "")
            latest = {"type": typ, "dt": ud, "text": text, "source": a._daily_src_label(u, fam)}
    return latest


def get(d: dict | None) -> dict | None:
    ctx = CTX.get()
    if ctx is None or not d:
        return None
    b = basic(d, ctx)
    if not b:
        return None
    key = (identity(d), clean(d.get("title")), clean(d.get("content_text"))[:150])
    if key in ctx["memo"]:
        return ctx["memo"][key]
    info = dict(b)
    info["update"] = find_update(d, info, ctx)
    u = info["update"]
    if u and u["type"] == "moved":
        tail = re.split(r"перенесено|перенесли|переносимо|переноситься|перенесені|перенесений", u["text"], maxsplit=1, flags=I)[-1]
        tail = re.split(r"\bна\b", tail, maxsplit=1, flags=I)
        new = schedule(tail[-1], u["dt"].date(), assume_base=len(tail) > 1)
        if len(tail) > 1 and (new["date"] or new["start"]):
            info.update(new)
        else:
            info["uncertain"] = True
    st = status(info, ctx["now"])
    if u and u["type"] != "moved":
        st = u["type"]
    elif u and u["type"] == "moved" and info["uncertain"]:
        st = "moved"
    info.update(status=st, now=ctx["now"], day=ctx["day"])
    ctx["memo"][key] = info
    return info


def ctx_day(info: dict):
    return info.get("day") or info["now"].date()


def hm(t: datetime) -> str:
    return t.strftime("%H:%M")


def at_time(t: datetime) -> str:
    return ("об " if t.hour == 11 else "о ") + hm(t)


def words(info: dict):
    k = info["kind"]
    if k == "transport" and info.get("modes"):
        name = " і ".join(info["modes"])
        return (f"діяли зміни в русі {name}", f"діятимуть зміни в русі {name}", f"зміну руху {name}",
                f"звичайного руху {name}", f"звичайний рух {name} відновлено")
    return WORDS[k]


def render(info: dict) -> str:
    k = info["kind"]
    past, future, noun, supply, restored = words(info)
    if info.get("restricted"):
        past, future, noun = "обмежували рух", "обмежать рух", "обмеження руху"
    st, u = info["status"], info.get("update")
    now = info["now"]
    d = info["date"]
    when = daystr(d) if d else ""
    if d and d == now.date():
        when = "сьогодні"
    s, e = info["start"], info["end"]
    loc = info["location"]
    cause = info["cause"]

    def join(*parts):
        return clean(" ".join(p for p in parts if p))

    update = ""
    if u:
        ut = u["dt"]
        at = cap(at_time(ut)) if ut.date() == now.date() else f"{daystr(ut.date())} {at_time(ut)}"
        src = u.get("source") or ""
        who = f"{src} повідомила" if src.endswith(("а", "я")) and "голова" not in src.lower() else (
            f"{src} повідомив" if "голова" in src.lower() or "мер" == src.lower().split(" ")[-1] else (
            "повідомила поліція" if src.lower() == "поліція" else ""))
        # Use the source label without trying to inflect unfamiliar names.
        intro = f"{at} {who}" if who else f"{at} офіційно повідомили"
        if u["type"] == "restoring":
            update = f"{intro} про початок відновлення {supply}."
        elif u["type"] == "restored":
            update = f"{intro}, що {restored}."

    if st in ("cancelled", "moved"):
        subject = {
            "power": "Відключення світла", "water": "Відключення води",
            "gas": "Відключення газу", "heating": "Відключення опалення",
            "road": "Перекриття руху", "transport": "Зміни в русі громадського транспорту",
        }[k]
        action = "скасували" if st == "cancelled" else "перенесли"
        scheduled = ""
        if d:
            scheduled = ("заплановані" if k == "transport" else "заплановане") + f" на {daystr(d)}"
        addition = join(scheduled, loc)
        if k == "transport" and info.get("modes"):
            subject = "Зміни в русі " + " і ".join(info["modes"])
        return subject + (", " + addition + "," if addition else "") + f" {action}."

    hours = ""
    if s and e:
        hours = f"з {hm(s)} до {hm(e)}"
        if e.date() != s.date():
            hours += f" {daystr(e.date())}"
    elif s:
        hours = f"з {hm(s)}"

    if st == "unknown":
        if d and d < ctx_day(info):
            return join("На", daystr(d), "попереджали про", noun, loc) + "."
        return cap(join(when, loc, "попереджали про " + noun)) + "."
    if st == "future":
        if not s and e:
            hours = f"до {hm(e)}"
        text = join(daystr(d), hours, loc, cause if cause != "як попереджали" else "", future)
        out = cap(text) + "."
    elif st == "ongoing":
        if k == "transport":
            begin = "почали діяти " + past[len("діяли "):]
        elif k == "road":
            begin = "почалося обмеження руху" if info.get("restricted") else "почалося перекриття руху"
        else:
            begin = "почалося " + noun
        out = cap(join(when, at_time(s), loc, cause, begin)) + f" і, за планом, {"триватимуть" if k == "transport" else "триватиме"} до {hm(e)}"
        if e.date() != s.date():
            out += f" {daystr(e.date())}"
        out += "."
    elif st in ("restoring", "restored"):
        hours = f"з {hm(s)}" if s else ""
        out = cap(join(when, hours, loc, cause, past)) + "."
    else:
        out = cap(join(when, hours, loc, cause, past)) + "."
    if u and u["type"] == "moved":
        out = "Після перенесення " + out[0].lower() + out[1:]
    for phrase in (" як попереджали",):
        if phrase in out:
            out = out.replace(phrase, "", 1)
            out = "Як попереджали, " + out[:1].lower() + out[1:]
    return join(out, update)


def headline(info: dict) -> str:
    k, st = info["kind"], info["status"]
    if info.get("restricted") and st in ("finished", "started", "restoring", "restored", "future"):
        main = (f"{daystr(info['date'])} обмежать рух" if st == "future" else "обмежували рух")
        return clean(main + " " + info["location"])
    if st == "future":
        main = f"{daystr(info['date'])} {words(info)[1]}"
    elif st == "cancelled":
        main = "скасували " + words(info)[2]
    elif st == "moved":
        main = "перенесли " + words(info)[2]
    elif st == "unknown":
        main = "попереджали про " + words(info)[2]
    elif st == "ongoing":
        main = "триває " + words(info)[2] if k != "transport" else ("тривають зміни в русі " + (" і ".join(info["modes"]) if info.get("modes") else "громадського транспорту"))
    else:
        main = words(info)[0]
    return clean(main + " " + info["location"])


RULES = (
    "- Пиши про сервісні анонси відносно часу публікації вечірньої хроніки за Києвом, не видаляй їх. "
    "Якщо оголошений час минув — минулий час і години, причина один раз і лише та, яку назвало джерело "
    "(«через планові роботи», «через аварійні відключення», «за графіком»). Аварійне відключення не називай плановим. "
    "Якщо триває і відомий кінець — почалося о X, за планом до Y. Якщо кінець невідомий — лише початок у минулому часі "
    "(«сьогодні з 13:00 не було світла…»), не вигадуй закінчення чи відновлення. "
    "Майбутні події — у майбутньому часі з точною датою. Якщо час невідомий — нейтральний минулий час без вигадок. "
    "Пізніше офіційне уточнення має пріоритет: скасування, перенесення, початок відновлення або відновлення. "
    "«Розпочато процес подачі напруги» — почали відновлювати, а не повністю відновили. "
    "Відключення після обстрілу залишай реальною подією.\n"
    "- Сервісні анонси не винось у заголовок чи лід, якщо є важливіші реальні події; у заголовку й ліді ніколи не подавай "
    "почате або завершене відключення як майбутнє.\n"
)
FACT_RULES = (
    "\nПеревір також сервісні повідомлення: відхили текст, якщо вже почате або завершене відключення, "
    "перекриття чи зміна руху транспорту подані як майбутні (зокрема в заголовку або підзаголовках), "
    "якщо текст суперечить пізнішому офіційному уточненню, вигадує кінець або повне відновлення, "
    "або називає аварійне відключення плановим. Переказ майбутнього анонсу в минулому часі "
    "відповідно до наведеного нижче статусу не вважай вигадкою.\n"
)


def items(cs=None, news=None) -> list[dict]:
    return [c["rep"] for c in (cs or []) if c.get("rep")] + list(news or [])


def context_text(cs=None, news=None) -> str:
    ctx = CTX.get()
    if ctx is None:
        return ""
    lines, seen = [], set()
    for d in items(cs, news):
        info = get(d)
        if not info or identity(d) in seen:
            continue
        seen.add(identity(d))
        ctx["used"][identity(d)] = d
        u = info.get("update")
        st = {"finished": "завершилося", "ongoing": "триває", "started": "почалося, кінець невідомий",
              "future": "ще не почалося", "unknown": "точний час невідомий", "cancelled": "скасовано",
              "moved": "перенесено", "restoring": "почали відновлювати", "restored": "відновлено"}[info["status"]]
        line = f"- {clean(d.get('title'))[:180]}: {st}."
        if u:
            line += f" Пізніше офіційне уточнення ({daystr(u['dt'].date())} {hm(u['dt'])}, {u['source'] or 'офіційне джерело'}): {u['text'][:500]}."
        line += " Безпечний зміст (сформулюй природно): " + render(info)
        lines.append(line)
    if not lines:
        return ""
    return f"{MARK} станом на {daystr(ctx['now'].date())} {hm(ctx['now'])} (Київ):\n" + "\n".join(lines) + "\n" + RULES


def add_fact_context(kind: str, sources: str) -> str:
    ctx = CTX.get()
    if ctx is None or kind == "wave" or MARK in (sources or ""):
        return sources
    extra = context_text([], list(ctx["used"].values()))
    return (sources or "") + ("\n\n" + MARK + extra.split(MARK, 1)[1] if extra else "")


def register(cs=None, news=None) -> None:
    context_text(cs, news)


def cache_key(key: str, cs=None, news=None) -> str:
    ctx = CTX.get()
    if ctx is None:
        return key
    states = []
    for d in items(cs, news):
        info = get(d)
        if info:
            u = info.get("update")
            states.append([str(identity(d)), info["status"], u["text"] if u else ""])
            ctx["used"][identity(d)] = d
    if not states:
        return key
    digest = hashlib.sha1(json.dumps(states, ensure_ascii=False).encode()).hexdigest()[:12]
    return key + ":services-v1-" + digest


FUTURE_OUT = re.compile(
    r"\b(?:не\s+буде|не\s+будуть|відключ(?:ать|атимуть)|вимкн(?:уть|емо)|вимикатимуть|"
    r"перекри(?:ють|ємо|ватимуть)|обмежать|припинять|не\s+курсуватимуть|не\s+ходитимуть|"
    r"змінять|діятимуть|буде\s+(?:тимчасово\s+)?відсутн\w*|будуть\s+діяти|закриють)\b", I)


def sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+(?=[А-ЯІЇЄҐA-Z«])", clean(text)) if x]


def mentions(text: str, kind: str) -> bool:
    if topic(text, kind):
        return True
    return bool(re.search(r"відключен", text, I) and kind in ("power", "water", "gas", "heating"))


def problems(title: str, lead: str, paras: list[str], cs=None, news=None) -> list[str]:
    news = list(news or [])
    infos = [(d, get(d)) for d in items(cs, news)]
    svc = [i for _, i in infos if i]
    if not svc:
        return []
    probs = []

    def stale(text: str, candidates: list[dict]) -> bool:
        for sen in sentences(text):
            if not FUTURE_OUT.search(sen):
                continue
            relevant = [i for i in candidates if mentions(sen, i["kind"])]
            if not relevant or any(i["status"] == "future" and (
                    not FUTURE_OUT.search(sen) or relevant_future(sen, i)) for i in relevant):
                continue
            if any(i["status"] != "future" for i in relevant):
                return True
        return False

    if len(paras) == len(news):
        for p, d in zip(paras, news):
            i = get(d)
            if i and stale(p, [i]):
                probs.append("сервісне повідомлення вже почалося або змінилося; не пиши як початковий анонс: " + render(i))
    for part in (title, lead):
        if stale(part, svc):
            probs.append("у заголовку або ліді сервісне повідомлення подано як майбутнє; виправ час")
    return list(dict.fromkeys(probs))


def relevant_future(sen: str, info: dict) -> bool:
    # A future event excuses future tense only if the sentence names its date or is otherwise unambiguous.
    now = CTX.get()["now"]
    ds = find_dates(sen, now.date())
    return info["date"] in ds if ds else True


def strong(cs=None, news=None) -> bool:
    a = aw()
    if any(c.get("rep") and not get(c["rep"]) for c in (cs or [])):
        return True
    for d in news or []:
        if get(d):
            continue
        if d.get("_lone_attack"):
            return True
        head = clean(d.get("title")) + " " + clean(d.get("content_text"))[:300]
        cats = a._daily_categories(head)[0]
        if any(c in cats for c in ("crime", "emergency")) or STRIKE.search(head):
            return True
    return False


def starts_with_service(text: str, cs=None, news=None) -> bool:
    first = (sentences(text) or [""])[0]
    if STRIKE.search(first):
        return False
    # A lead that opens with another event remains a valid lead even if it lists services later.
    if re.search(r"підозр|вирок|суд|затрим|вбив|загин|загиб|поранен|постраж|пожеж|дтп|злочин", first, I):
        event = re.search(r"підозр|вирок|суд|затрим|вбив|загин|загиб|поранен|постраж|пожеж|дтп|злочин", first, I)
        service = re.search(r"відключ|вимк|не\s+було|не\s+буде|перекри|без\s+(?:світла|води|газу)", first, I)
        if not service or event.start() < service.start():
            return False
    for d in items(cs, news):
        i = get(d)
        if i and mentions(first, i["kind"]) and re.search(
                r"відключ|вимк|не\s+було|не\s+буде|перекри|без\s+(?:світла|води|газу)|віднов\w*\s+(?:електро|водо|газо)|змін\w*\s+.*транспорт", first, I):
            return True
    return False


def body_problems(title: str, body: str) -> list[str]:
    ctx = CTX.get()
    if ctx is None or not ctx["used"]:
        return []
    svc = [i for d in ctx["used"].values() if (i := get(d))]
    import html
    chunks = [title] + [clean(html.unescape(re.sub(r"<[^>]+>", " ", x)))
                        for x in re.findall(r"<(?:p|h[23])(?:\s[^>]*)?>(.*?)</(?:p|h[23])>", body or "", re.S)]
    if len(chunks) == 1 and body:
        chunks.append(body)
    for chunk in chunks:
        for sen in sentences(chunk):
            if not FUTURE_OUT.search(sen):
                continue
            relevant = [i for i in svc if i and mentions(sen, i["kind"])]
            if not relevant or not any(i["status"] != "future" for i in relevant):
                continue
            ds = find_dates(sen, ctx["now"].date())
            if any(i["status"] == "future" and i["date"] in ds for i in relevant):
                continue
            if STRIKE.search(sen):
                continue
            return ["сервісне повідомлення вже почалося або змінилося; не подавай його як майбутній анонс: " + sen[:180]]
    return []


def plain_body(body: str) -> list[str]:
    import html
    return [clean(html.unescape(re.sub(r"<[^>]+>", " ", m))) for m in re.findall(r"<p(?:\s[^>]*)?>(.*?)</p>", body or "", re.S)]


def make_context(region, now, pools, day=None):
    now = now.replace(tzinfo=KYIV) if now.tzinfo is None else now.astimezone(KYIV)
    pool, seen = [], set()
    for p in pools:
        for d in p or []:
            k = identity(d)
            if k in seen:
                continue
            seen.add(k)
            pool.append(d)
    return {"region": region, "now": now, "day": day or now.date(), "pool": pool,
            "basic": {}, "memo": {}, "replies": {}, "used": {}}


def scoped(fn):
    """Create a per-chronicle context without changing published/frozen chronicles."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        outer = CTX.get()
        b = sig.bind(*args, **kwargs)
        b.apply_defaults()
        v = b.arguments
        region = v.get("region")
        if region not in ("kharkiv", "kharkiv-primary", "odesa", "odesa-primary", "dnipro", "dnipro-primary"):
            return fn(*args, **kwargs)
        if outer is not None:
            return fn(*args, **kwargs)
        if "now" in v:
            win = aw()._chron_window(v["now"])
            if win is None:
                return fn(*args, **kwargs)
            day, now = win[0], v["now"]
        else:
            day, now = v["day"], v.get("start")
            if now is None:
                now = datetime.combine(day, datetime.min.time(), KYIV) + timedelta(hours=20)
            conn = v.get("conn")
            # Direct builder calls have no 'now'; use the real time only for the same chronicle day.
            if "start" not in v:
                actual = datetime.now(KYIV)
                win = aw()._chron_window(actual)
                if win and win[0] == day:
                    now = actual
        ctx = make_context(region, now, [v.get("news_pool"), v.get("src_pool"), v.get("pool")], day)
        token = CTX.set(ctx)
        try:
            return fn(*args, **kwargs)
        finally:
            CTX.reset(token)
    return wrapper
