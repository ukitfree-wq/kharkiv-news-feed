"""Same-attack official updates, per-fact publication times, and complete headlines.

29.12.2026 Kharkiv: Terekhov's 19:43 details (hit near a private house, two affected) were written
under the 19:15 post, his 19:46 update (three affected) was lost, and Synegubov's 19:59 update about
three affected in the Kyivskyi district was attached to the Liubotyn strike. Later official posts of
the same attack are kept with their own publication time, and the latest official casualty count wins.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta, timezone

log = logging.getLogger("newsfeed.attack_wave")

CITY_DISTRICTS = {
    "kharkiv": ("київськ", "шевченківськ", "салтівськ", "немишлянськ", "індустріальн", "слобідськ",
                "основ'янськ", "новобаварськ", "холодногірськ"),
    "odesa": ("приморськ", "київськ", "хмельницьк", "суворовськ", "пересипськ", "хаджибейськ"),
    "dnipro": ("соборн", "шевченківськ", "центральн", "чечелівськ", "новокодацьк",
               "амур-нижньодніпровськ", "індустріальн", "самарськ"),
}
CITY_WORD = {
    "kharkiv": r"харк(?:ів|ові|ова|ову|овом)",
    "odesa": r"одес(?:а|і|у|ою)",
    "dnipro": r"дніпр(?:о|і|а|ом)",
}
OBLAST_TOWNS = {
    "kharkiv": r"люботин\w*|дергач\w*|мереф\w*|чугу\w*|ізюм\w*|куп['’ʼ]?янськ\w*|лозов\w*|богодухів\w*|вовчанськ\w*|балаклі\w*|золочів\w*|пісочин\w*|сороківк\w*|новопавлівк\w*|безлюдівк\w*|височан\w*|роган\w*|малоданилівк\w*|коротич\w*",
    "odesa": r"ізмаїл\w*|чорноморськ\w*|білгород-дністров\w*|подільськ\w*|південн\w*|болград\w*|роздільн\w*|овідіопол\w*|біляїв\w*",
    "dnipro": r"крив(?:ий|ого|ому)\s+ріг|криворіз\w*|нікопол\w*|кам['’ʼ]?янськ\w*|павлоград\w*|марганец\w*|синельник\w*|підгородн\w*|слобожанськ\w*",
}
DISTRICT_WORD = re.compile(
    r"\b([а-яіїєґ'’-]+(?:ський|ського|ському|ським|цький|цького|цькому|цьким|зький|зького|зькому|зьким))\s+район",
    re.I)
SETTLEMENT = re.compile(
    r"(?:\b(?:с|смт|м)\.\s*|\b(?:селі|село|села|селищі|селища|місті|міста|місто)\s+)([А-ЯІЇЄҐ][\w'’ʼ-]+)")
CASUALTY = re.compile(
    r"постражда|поранен|загин|загибл|гостр\w*\s+реакці|травмован|госпіталіз", re.I)
NEW_STRIKE = re.compile(
    r"ще\s+один\s+(?:удар|приліт)|ще\s+одн(?:е|а)\s+(?:влучання|атака)|повторн\w*\s+(?:удар|атак)|"
    r"знову\s+(?:завда|атаку|вдари)|нов\w*\s+(?:удар|влучання|атак)", re.I)
SKIP_SENT = re.compile(
    r"https?://|t\.me/|@\w+|підпис\w*|підтрим\w*\s+нас|telegram\s*\||тримаймося|"
    r"наслідк\w*\s+(?:уточню\w*|з['’ʼ]ясову\w*)|\bуточнюємо\b|\bз['’ʼ]ясовуємо\b|"
    r"інформаці\w*\s+про\s+постраждалих\s+не\s+надходила|"
    r"усім\s+надається|всім\s+надається|екстрені\s+служби|"
    r"досудов\w*\s+розслідуванн|читайте\s+також|^\s*фото|сайт\s*•",
    re.I)
SUMMARY = re.compile(
    r"за\s+добу|минулої\s+доби|протягом\s+доби|упродовж\s+доби|"
    r"внаслідок\s+ворожих\s+атак\s+на\s+область|під\s+ударом\s+опинилися\s+три\s+райони|"
    r"протягом\s+дня\s+місто\s+зазнавало|під\s+ударом\s+перебували",
    re.I)
EARLIER_COUNT = re.compile(
    r"повідомлял\w*\s+про|\bраніше\b|\bспочатку\b|на\s+той\s+(?:час|момент)", re.I)


def aw():
    from newsfeed import attack_wave
    return attack_wave


def clean(s) -> str:
    return " ".join(str(s or "").split())


def norm(s: str) -> str:
    return clean(s).lower().replace("’", "'").replace("ʼ", "'")


def item_key(d: dict):
    return d.get("canonical_url") or d.get("source_url") or d.get("key") or (
        ("id", d.get("id")) if d.get("id") is not None else ("obj", id(d)))


def dt_of(d: dict):
    t = aw()._item_dt(d)
    return t.astimezone(aw().KYIV) if t else None


def post_text(d: dict) -> str:
    return clean(d.get("content_text")) or clean(d.get("title"))


def hm(t: datetime | None) -> str:
    return t.astimezone(aw().KYIV).strftime("%H:%M") if t else ""


def _stem_district(word: str) -> str:
    w = norm(word)
    return re.sub(r"(?:ський|ського|ському|ським|цький|цького|цькому|цьким|зький|зького|зькому|зьким)$", "", w)


def _town_stem(word: str) -> str:
    w = norm(word)
    w = re.sub(r"(?:ового|овому|ової|ами|ями|ові|еві|ого|ому|ом|ем|ою|ею|ах|ях|ів|їв|у|ю|і|ї|а|я|и|е|о|ь)+$", "", w)
    return w[:7]


def locations(text: str, family: str) -> dict:
    """Districts, settlements and whether the regional centre itself is named."""
    a = aw()
    raw = clean(text)
    low = norm(raw)
    low = a._DL_INSTITUTION_RE.sub(" ", low)
    # «площа 10 Квітня», street names: not places of the strike, but keep «район»
    districts = set()
    for m in DISTRICT_WORD.finditer(low):
        districts.add(_stem_district(m.group(1)))
    towns = set()
    rx = OBLAST_TOWNS.get(family)
    if rx:
        for m in re.finditer(rx, low):
            towns.add(_town_stem(m.group(0).split()[0] if " " not in m.group(0) else m.group(0)))
    for m in SETTLEMENT.finditer(raw):
        name = m.group(1)
        if family in CITY_WORD and re.fullmatch(CITY_WORD[family], norm(name)):
            continue
        towns.add(_town_stem(name))
    city = bool(family in CITY_WORD and re.search(r"\b" + CITY_WORD[family] + r"\b", low))
    city_ds = CITY_DISTRICTS.get(family, ())
    if any(_is_city_district(d, family) for d in districts):
        city = True
    return {"districts": districts, "towns": towns, "city": city}


def _same_town(a: str, b: str) -> bool:
    if a == b:
        return True
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n >= 5


def _towns_overlap(xs: set, ys: set) -> bool:
    return any(_same_town(x, y) for x in xs for y in ys)


def _is_city_district(d: str, family: str) -> bool:
    return any(x.startswith(d) or d.startswith(x[:5]) for x in CITY_DISTRICTS.get(family, ()) if len(d) >= 4)


def relation(x: dict, y: dict, family: str) -> str:
    """'same', 'conflict' or 'unknown'."""
    if x["towns"] and y["towns"]:
        if _towns_overlap(x["towns"], y["towns"]):
            return "same"
        if len(x["towns"]) == 1 and len(y["towns"]) == 1:
            return "conflict"
    if x["districts"] and y["districts"] and not (x["towns"] and y["towns"] and _towns_overlap(x["towns"], y["towns"])):
        if x["districts"] & y["districts"]:
            if not x["towns"] or not y["towns"] or _towns_overlap(x["towns"], y["towns"]):
                return "same"
        elif not x["towns"] and not y["towns"]:
            return "conflict"
    # a named oblast town vs a city district
    for p, q in ((x, y), (y, x)):
        if p["towns"] and not q["towns"] and q["districts"] and all(_is_city_district(d, family) for d in q["districts"]):
            return "conflict"
        if p["towns"] and q["city"] and not q["towns"] and not q["districts"]:
            # town outside the city vs the city itself, unless the town is only a community label
            return "conflict"
    return "unknown"


def primary_location(text: str, family: str) -> dict:
    a = aw()
    found_city = None
    for s in a._sentences(text)[:5]:
        loc = locations(s, family)
        if loc["towns"] or loc["districts"]:
            return loc
        if found_city is None and loc["city"]:
            found_city = loc
    return found_city or locations(text[:400], family)


def flatten(c: dict) -> list[dict]:
    out, seen = [], set()

    def add(d):
        if not d:
            return
        k = item_key(d)
        if k in seen:
            return
        seen.add(k)
        out.append(d)
        for m in d.get("_members") or []:
            if m is not d:
                add(m)

    add(c.get("rep"))
    for m in c.get("merged_reps") or []:
        add(m)
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    out.sort(key=lambda d: dt_of(d) or epoch)
    return out


def sentences_of(d: dict) -> list[str]:
    a = aw()
    raw = str(d.get("content_text") or d.get("title") or "")
    title = clean(d.get("title"))
    chunks = []
    for line in re.split(r"[\r\n]+", raw):
        line = clean(line)
        if line:
            chunks.append(line)
    if not chunks and title:
        chunks = [title]
    if len(chunks) == 1 and title and chunks[0].startswith(title) and len(chunks[0]) > len(title) + 8:
        rest = chunks[0][len(title):]
        if title[-1:] not in ".!?:" and re.match(r"\s+[А-ЯІЇЄҐA-Z]", rest):
            chunks = [title, rest.strip()]
    out = []
    for ch in chunks:
        for s in a._sentences(ch):
            s = clean(s).lstrip("# ")
            if s:
                out.append(s)
    return out


def useful(s: str) -> bool:
    a = aw()
    return bool(s) and not SKIP_SENT.search(norm(s)) and not a.media_mention(s)


def punct(s: str) -> str:
    s = clean(s).strip(" ;,")
    if s and s[-1:] not in ".!?…»\"":
        s += "."
    return s


def casualties(s: str) -> tuple[int | None, int | None]:
    a = aw()
    low = norm(s)
    inj, dead = a._cas_numbers(low)
    if inj is None:
        m = re.search(r"(?:про\s+)?(?:вже\s+)?" + a._NUMTOK + a._NOT_AGE + r"\s+(?:постраждал\w*|поранен\w*)", low)
        if not m:
            m = re.search(
                a._NUMTOK + a._NOT_AGE + r"\s+(?:\w+\s+){0,2}?(?:зазнали|дістали|отримали)\s+(?:гостр\w*\s+реакц\w*|поранен\w*|травм\w*)",
                low)
        if m:
            n = a._numval(m.group(1))
            if n and n < 200:
                inj = n
    if inj is None and re.search(r"постраждал|поранен|зазнал", low):
        head = re.split(r"\b(?:постраждали|дістали\s+поранен\w*|зазнали\s+поранен\w*|зазнали\s+гостр)", low, maxsplit=1)[0]
        ages = re.findall(r"\b\d{1,3}[-\s]?річн\w*", head)
        if len(ages) >= 2 and len(head) < 220:
            inj = len(ages)
    return inj, dead


def event_time_of(s: str) -> str:
    a = aw()
    m = a._DL_CLOCK_RE.search(s or "")
    if not m:
        return ""
    before = (s or "")[max(0, m.start() - 16):m.start()]
    if re.search(r"станом\s*$", before, re.I):
        return ""
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return ""
    approx = bool(re.search(r"близько|приблизно|орієнтовно", m.group(0), re.I))
    return ("близько " if approx else "о ") + f"{h:02d}:{mi:02d}"


def event_date_of(s: str, pub: datetime | None) -> str:
    a = aw()
    months = "|".join(a.MONTHS_GEN)
    for m in re.finditer(r"\b(\d{1,2})\s+(" + months + r")\b", s or "", re.I):
        before = (s or "")[max(0, m.start() - 24):m.start()]
        if re.search(r"(?:площ\w*|пл\.|вулиц\w*|вул\.|проспект\w*|просп\.|провул\w*|імені|ім\.)\s*$", before, re.I):
            continue
        day = int(m.group(1))
        mon = a.MONTHS_GEN.index(m.group(2).lower()) + 1
        if pub and (mon, day) == (pub.month, pub.day):
            return ""
        return f"{day} {m.group(2).lower()}"
    return ""


def is_summary_post(d: dict) -> bool:
    t = post_text(d)
    head = clean(d.get("title")) + " " + " ".join(aw()._sentences(t)[:2])
    return bool(SUMMARY.search(head))


def official(d: dict) -> bool:
    return bool(aw()._chron_is_official(d))


def cluster_anchor(c: dict, family: str) -> dict:
    posts = flatten(c)
    for d in posts:
        if is_summary_post(d):
            continue
        loc = primary_location(post_text(d), family)
        if loc["towns"] or loc["districts"]:
            return loc
    loc = primary_location(c.get("line") or "", family)
    if c.get("district") and family == "kharkiv" and not loc["districts"] and not loc["towns"]:
        loc = dict(loc)
        loc["districts"] = {_stem_district(c["district"])}
        loc["city"] = True
    return loc


def post_location(d: dict, family: str) -> dict:
    return primary_location(post_text(d), family)


def _is_followup(d: dict) -> bool:
    t = post_text(d)
    if NEW_STRIKE.search(t):
        return False
    if CASUALTY.search(t) and not re.search(r"завда\w*\s+удар|вдарив|атакував|обстріляв|зафіксовано\s+влучання", t, re.I):
        return True
    if CASUALTY.search(t) and len(t) < 280:
        return True
    return False


def _strip_stale_counts(sentence: str, latest_inj: int | None, latest_dead: int | None) -> str:
    inj, dead = casualties(sentence)
    if inj is None and dead is None:
        return sentence
    stale_inj = inj is not None and latest_inj is not None and inj != latest_inj
    stale_dead = dead is not None and latest_dead is not None and dead != latest_dead
    if not stale_inj and not stale_dead:
        return sentence
    # keep non-count details from the same sentence
    parts = re.split(r",\s*", sentence)
    kept = []
    for p in parts:
        pi, pd = casualties(p)
        if (pi is not None and latest_inj is not None and pi != latest_inj) or (
                pd is not None and latest_dead is not None and pd != latest_dead):
            continue
        if CASUALTY.search(p) and casualties(p) == (None, None) and (stale_inj or stale_dead):
            # «є двоє постраждалих» may be split poorly; drop casualty clauses
            if re.search(r"постраждал|поранен|загин", p, re.I):
                continue
        kept.append(p)
    out = ", ".join(kept).strip(" ,")
    if out and CASUALTY.search(out):
        pi, pd = casualties(out)
        if (pi is not None and latest_inj is not None and pi != latest_inj) or (
                pd is not None and latest_dead is not None and pd != latest_dead):
            return ""
    return out


def latest_counts(posts: list[dict]) -> tuple[int | None, int | None, dict | None]:
    """Latest official casualty statement of this attack. Later official count wins."""
    best = None
    for d in posts:
        if not official(d) or is_summary_post(d):
            continue
        for s in sentences_of(d):
            if EARLIER_COUNT.search(s) or not CASUALTY.search(s):
                continue
            if re.search(r"без\s+постраждал|ніхто\s+не\s+постражда|постраждалих\s+немає|інформаці\w*\s+про\s+постраждалих\s+не\s+надходила", s, re.I):
                continue
            inj, dead = casualties(s)
            if inj is None and dead is None:
                continue
            t = dt_of(d)
            if best is None or (t and best[0] and t >= best[0]):
                prev_inj = best[1] if best else None
                prev_dead = best[2] if best else None
                best = (t, inj if inj is not None else prev_inj, dead if dead is not None else prev_dead, d, s)
    if not best:
        return None, None, None
    return best[1], best[2], best[3]


def fact_records(posts: list[dict], family: str) -> list[dict]:
    recs = []
    for d in posts:
        pub = dt_of(d)
        for s in sentences_of(d):
            if not useful(s):
                continue
            recs.append({
                "dt": pub,
                "text": punct(s),
                "event_time": event_time_of(s),
                "event_date": event_date_of(s, pub),
                "official": official(d),
                "url": d.get("source_url") or "",
                "inj": casualties(s)[0],
                "dead": casualties(s)[1],
                "post": d,
            })
    return recs


def _attackish(d: dict) -> bool:
    t = post_text(d)
    if re.search(r"нагород|посмертно|орден|героїв|хвилин\w*\s+мовчання|грошов\w*\s+допомог|єстонськ", t, re.I):
        return False
    return bool(re.search(r"удар|влучан|атак|обстріл|бпла|безпілот|дрон|шахед|постраждал|поранен", t, re.I))


def _followup_post(d: dict) -> bool:
    t = post_text(d)
    if not _attackish(d) or is_summary_post(d):
        return False
    if NEW_STRIKE.search(t):
        return False
    if len(t) > 700 and len(locations(t, "kharkiv")["towns"]) >= 2:
        return False
    return bool(CASUALTY.search(t) or re.search(r"влучанн\w*\s+біля|приватн\w*\s+будин", t, re.I))


def _clause_posts(posts: list[dict]) -> str:
    return ""


def render_line(base_line: str, base_posts: list[dict], posts: list[dict], family: str) -> str:
    """Keep the original event line, drop clauses copied from a detached post, and append later
    official updates with the publication time of that update."""
    line = clean(base_line)
    base_keys = {item_key(d) for d in base_posts}
    kept_keys = {item_key(d) for d in posts}
    # Remove «Згодом (о HH:MM) уточнили: ...» when that later post was detached.
    def drop_moved(m):
        hhmm = m.group(1)
        for d in base_posts:
            if item_key(d) not in kept_keys and hm(dt_of(d)) == hhmm:
                return ""
        return m.group(0)
    line = re.sub(r"\s*Згодом\s*\(о\s*(\d{1,2}:\d{2})\)\s*уточнили:\s*.*?(?=(?:\s*Згодом\s*\(о\s*\d{1,2}:\d{2}\))|$)",
                  drop_moved, line)
    line = re.sub(r"\s*Згодом\s*\(о\s*(\d{1,2}:\d{2})\)\s*уточнили:\s*", r" О \1 повідомили: ", line)
    line = clean(line)

    latest_inj, latest_dead, _src = latest_counts(posts)
    extras = []
    represented = norm(line)
    for d in sorted(posts, key=lambda x: dt_of(x) or datetime.min.replace(tzinfo=timezone.utc)):
        if item_key(d) in base_keys and hm(dt_of(d)) and f"О {hm(dt_of(d))} повідомили" not in line:
            # original member already covered by the base line, unless it is a later update missing from the line
            snippet = norm(post_text(d))[:40]
            if snippet and snippet[:24] in represented:
                continue
            if d is posts[0] or (dt_of(d) and dt_of(posts[0]) and abs((dt_of(d) - dt_of(posts[0])).total_seconds()) < 180):
                continue
        if not _followup_post(d) and item_key(d) in base_keys:
            snippet = norm(post_text(d))[:30]
            if snippet[:20] in represented:
                continue
        if not _attackish(d):
            continue
        bits = []
        for sent in sentences_of(d):
            if not useful(sent):
                continue
            sent2 = _strip_stale_counts(sent, latest_inj, latest_dead)
            if not sent2:
                continue
            if norm(sent2)[:28] in represented:
                continue
            bits.append(punct(sent2))
        if not bits:
            continue
        text = " ".join(bits)
        t = dt_of(d)
        if t and f"О {hm(t)} повідомили" not in line:
            extras.append(f"О {hm(t)} повідомили: {text}")
            represented += " " + norm(text)
    if extras:
        line = clean(line + " " + " ".join(extras))
    line = _drop_stale_in_updates(line, latest_inj, latest_dead)
    line = _restore_own_casualties(line, posts, latest_inj, latest_dead)
    line = _sort_update_clauses(line)
    line = re.sub(r"\s+(?=О \d{1,2}:\d{2} повідомили:)", ". ", line)
    line = re.sub(r"\.\.", ".", line)
    return line or clean(base_line)


def _restore_own_casualties(line: str, posts: list[dict], latest_inj, latest_dead) -> str:
    """If detaching a wrong update removed this attack's own casualty sentence, put it back."""
    if CASUALTY.search(line or ""):
        return line
    for d in posts:
        if not _attackish(d):
            continue
        for sent in sentences_of(d):
            if not useful(sent) or not CASUALTY.search(sent):
                continue
            inj, dead = casualties(sent)
            if inj is None and dead is None:
                continue
            if latest_inj is not None and inj is not None and inj != latest_inj:
                continue
            add = punct(sent)
            if norm(add)[:30] in norm(line):
                continue
            return clean(line.rstrip(".") + ". " + add)
    return line


def _drop_stale_in_updates(line: str, latest_inj: int | None, latest_dead: int | None) -> str:
    """Remove an earlier casualty count only inside a later-update clause, never from the event itself."""
    if latest_inj is None and latest_dead is None:
        return line
    def repl(m):
        head, body = m.group(1), m.group(2)
        body2 = _strip_stale_counts(body, latest_inj, latest_dead)
        if not clean(body2):
            return ""
        return head + body2
    return re.sub(r"(О \d{1,2}:\d{2} повідомили:\s*)(.*?)(?=\s*О \d{1,2}:\d{2} повідомили:|$)", repl, line)


def _sort_update_clauses(line: str) -> str:
    m = re.search(r"О \d{1,2}:\d{2} повідомили:", line)
    if not m:
        return line
    head = line[:m.start()].rstrip()
    rest = line[m.start():]
    parts = re.split(r"(?=О \d{1,2}:\d{2} повідомили:)", rest)
    parts = [clean(x) for x in parts if clean(x)]
    def key(x):
        mm = re.match(r"О (\d{1,2}:\d{2})", x)
        return mm.group(1) if mm else "99:99"
    parts.sort(key=key)
    return clean(head + " " + " ".join(parts))


def _candidate_updates(pool: list[dict], day, start: datetime, family: str) -> list[dict]:
    d0 = datetime(day.year, day.month, day.day, tzinfo=aw().KYIV)
    out = []
    for d in pool or []:
        t = dt_of(d)
        if t is None or not (d0 <= t < start):
            continue
        if not official(d) or not _followup_post(d):
            continue
        if re.search(r"повітрян\w*\s+тривог|відбій|за\s+тиждень|понад\s+\d+\s+ударн|безпекова\s+ситуація", post_text(d), re.I):
            continue
        out.append(d)
    return out


def _set_posts(c: dict, posts: list[dict]) -> None:
    posts = sorted(posts, key=lambda d: dt_of(d) or datetime.min.replace(tzinfo=timezone.utc))
    rep = dict(c.get("rep") or (posts[0] if posts else {}))
    members = []
    seen = set()
    for p in posts:
        k = item_key(p)
        if k in seen:
            continue
        seen.add(k)
        members.append({kk: vv for kk, vv in p.items() if kk != "_members"})
    rep["_members"] = members
    c["rep"] = rep
    c["merged_reps"] = [m for m in members if item_key(m) != item_key(rep)]
    c["_posts"] = members


def _summary_cluster(c: dict) -> bool:
    line = c.get("line") or ""
    if is_summary_post(c.get("rep") or {}):
        return True
    return bool(SUMMARY.search(line) or re.search(r"обстрілів не було|без надзвичайних ситуацій", line, re.I))


def reconcile(cs: list[dict], pool: list[dict], family: str, day, start: datetime) -> list[dict]:
    """Split posts merged into the wrong attack and attach later official updates to the right one."""
    if family not in ("kharkiv", "odesa", "dnipro") or not cs:
        return cs
    clusters = [dict(c) for c in cs]
    owned: list[list[dict]] = []
    originals: list[list[dict]] = []
    detached: list[tuple[dict, int]] = []
    for i, c in enumerate(clusters):
        posts = flatten(c)
        originals.append(posts)
        c["_base_line"] = c.get("line") or ""
        c["_base_dt"] = c.get("dt")
        anchor = cluster_anchor(c, family)
        c["_anchor"] = anchor
        keep = []
        if _summary_cluster(c):
            owned.append(list(posts))
            continue
        for p in posts:
            loc = post_location(p, family)
            rel = relation(anchor, loc, family)
            if rel == "conflict" and (loc["towns"] or loc["districts"]) and _attackish(p):
                detached.append((p, i))
            else:
                keep.append(p)
        if not keep and posts:
            keep = [posts[0]]
            detached = [(p, j) for p, j in detached if item_key(p) != item_key(posts[0])]
        owned.append(keep)

    def best_cluster(p: dict, skip: int | None = None) -> int | None:
        loc = post_location(p, family)
        pt = dt_of(p)
        scored = []
        for i, c in enumerate(clusters):
            if i == skip or _summary_cluster(c):
                continue
            anchor = c.get("_anchor") or cluster_anchor(c, family)
            rel = relation(anchor, loc, family)
            if rel == "conflict":
                continue
            ct = c.get("_base_dt") or c.get("dt")
            if ct is not None:
                ct = ct.astimezone(aw().KYIV)
            if pt and ct and pt + timedelta(minutes=2) < ct:
                continue
            if pt and ct and pt - ct > timedelta(hours=3):
                continue
            same_src = any((q.get("feed_id") or "") == (p.get("feed_id") or "") for q in owned[i])
            score = 0
            if rel == "same":
                score += 6
            placed = bool(loc["towns"] or loc["districts"])
            if not placed:
                if not same_src:
                    continue
                score += 2
            elif rel != "same" and not same_src:
                continue
            if same_src:
                score += 2
            if score <= 0:
                continue
            gap = abs((pt - ct).total_seconds()) if pt and ct else 10**9
            scored.append((score, -gap, i))
        if not scored:
            return None
        scored.sort(reverse=True)
        # if two clusters tie on score and the post has no place, do not guess
        if len(scored) > 1 and scored[0][0] == scored[1][0] and not (loc["towns"] or loc["districts"]):
            if abs(scored[0][1] - scored[1][1]) > 1:
                return scored[0][2]
            return None
        return scored[0][2]

    for p, src_i in detached:
        j = best_cluster(p, skip=src_i)
        if j is None:
            continue
        if all(item_key(x) != item_key(p) for x in owned[j]):
            owned[j].append(p)

    known = {item_key(p) for group in owned for p in group}
    for p in _candidate_updates(pool, day, start, family):
        if item_key(p) in known:
            continue
        j = best_cluster(p)
        if j is None:
            continue
        owned[j].append(p)
        known.add(item_key(p))

    out = []
    for c, posts, base_posts in zip(clusters, owned, originals):
        posts = sorted(posts, key=lambda d: dt_of(d) or datetime.min.replace(tzinfo=timezone.utc))
        if _summary_cluster(c):
            c["_posts"] = posts
            c["_facts"] = fact_records(posts, family)
            out.append(c)
            continue
        _set_posts(c, posts)
        c["line"] = render_line(c.get("_base_line") or c.get("line") or "", base_posts, posts, family)
        c["line"] = complete_cut_line(c["line"], posts)
        smoothed = smooth_updates(c["line"], posts, c.get("dt"))
        if smoothed != c["line"]:
            c["line"] = smoothed
            if not c.get("approx"):
                c["approx"] = _period(c.get("dt"))
        if c.get("_base_dt") is not None:
            c["dt"] = c["_base_dt"]
        inj, dead, _src = latest_counts([d for d in posts if _attackish(d)])
        c["_latest_inj"] = inj
        c["_latest_dead"] = dead
        c["_facts"] = fact_records([d for d in posts if _attackish(d)] or posts, family)
        if inj:
            c["injured"] = True
        if dead:
            c["dead"] = True
        out.append(c)
    out.sort(key=lambda c: c["dt"])
    return out


def writer_facts(cs: list[dict], family: str) -> str:
    """Per-fact publication times for the chronicle writer."""
    lines = []
    for n, c in enumerate(cs or [], 1):
        posts = c.get("_posts") or flatten(c)
        facts = c.get("_facts") or fact_records(posts, family)
        anchor = anchor_post(c)
        src = (fact_source_label(anchor, family) if anchor else "") or c.get("src") or ""
        lines.append(f"УДАР {n} | місце: {c.get('district') or ''} | джерело першого повідомлення: {src or 'офіційне не названо'}")
        seen_facts: list[tuple[str, str]] = []
        latest_inj, latest_dead, latest_post = latest_counts(posts)
        for f in facts:
            pub = hm(f["dt"]) if f["dt"] else "?"
            when = []
            if f["event_date"]:
                when.append("дата події: " + f["event_date"])
            if f["event_time"]:
                when.append("час події: " + f["event_time"])
            if not when:
                when.append("час події у джерелі не вказано")
            fsrc = fact_source_label(f.get("post"), family)
            key = norm(f["text"])
            # the same text reposted later by another channel is not a second fact: listing it twice
            # makes the writer narrate the event twice and pair the time with the wrong channel
            if any(key == prev for prev, _src in seen_facts):
                continue
            seen_facts.append((key, fsrc))
            lines.append(f"  - опубліковано {pub} | джерело: {fsrc or 'офіційне не названо'} | {'; '.join(when)} | {f['text']}")
        if latest_inj is not None or latest_dead is not None:
            bits = []
            if latest_dead:
                bits.append(f"загиблих {latest_dead}")
            if latest_inj:
                bits.append(f"постраждалих/поранених {latest_inj}")
            when = hm(dt_of(latest_post)) if latest_post else ""
            lines.append("  актуальна офіційна кількість для цього удару"
                         + (f" (повідомлено о {when})" if when else "") + ": " + ", ".join(bits)
                         + ". Раніші менші цифри цього ж удару не подавай як підсумкові.")
    return "\n".join(lines)


def source_timeline(cs: list[dict], family: str) -> str:
    lines = ["ХРОНОЛОГІЯ ОФІЦІЙНИХ ПОВІДОМЛЕНЬ (час публікації кожного факту окремо; час публікації не є часом удару):"]
    txt = writer_facts(cs, family)
    if txt:
        lines.append(txt)
    return "\n".join(lines) if txt else ""


WRITER_RULES = (
    "ДЖЕРЕЛО КОЖНОГО ФАКТУ. Кожен факт нижче має власне джерело. Деталь приписуй лише тому посадовцю чи органу, "
    "який її опублікував: якщо вік чи стать постраждалих навів інший посадовець, ніж той, хто першим повідомив про удар, "
    "назви цього іншого або не називай джерело взагалі. У дужках після абзацу вказуй усіх посадовців, чиї факти використано.\n"
    "ЧАС ПУБЛІКАЦІЇ І ЧАС ПОДІЇ. Кожен факт нижче має власний час публікації. "
    "Не прив'язуй пізніші деталі до часу ранішого повідомлення. "
    "Якщо час самого удару в джерелі не вказано, пиши «увечері» / «удень» або «о HH:MM повідомили», "
    "де HH:MM — час публікації саме того повідомлення, з якого взята деталь. "
    "Для одного удару підсумковою є остання офіційна кількість постраждалих. "
    "Загальний підсумок загиблих і поранених за день додавай лише тоді, коли офіційне повідомлення прямо називає такий підсумок за цей день; "
    "не складай його з окремих ударів.\n"
)


def complete_headline(text: str, limit: int) -> str:
    """Shorten a headline only at a phrase boundary. Never append an ellipsis."""
    t = clean(text).strip(" .!")
    t = re.sub(r"(?<=[а-яіїєґ])\s+(За даними|Представництво)", r". \1", t)
    t = t.rstrip(".…")
    if len(t) <= limit:
        return t
    # Prefer the part before a colon if it is a complete phrase and fits.
    if ":" in t:
        head, tail = t.split(":", 1)
        head, tail = head.strip(), tail.strip()
        if 24 <= len(head) <= limit:
            return head
        if 24 <= len(tail) <= limit:
            return tail
    cut = t[:limit + 1]
    for sep in (". ", "; ", " — ", " – ", ", "):
        i = cut.rfind(sep)
        if i >= 24:
            return cut[:i].rstrip(" ,:;—-")
    # last resort: drop trailing words but stop before a dangling preposition/conjunction
    words = t.split()
    out = []
    for w in words:
        cand = " ".join(out + [w])
        if len(cand) > limit:
            break
        out.append(w)
    dangling = {"і", "й", "та", "а", "але", "у", "в", "на", "до", "з", "із", "зі", "по", "для", "про", "при", "від", "за", "що", "як", "або", "чи"}
    while out and norm(out[-1]).strip(" ,:;—-") in dangling:
        out.pop()
    return " ".join(out).rstrip(" ,:;—-")


def repair_title(title: str, family: str, day, fallback: str = "") -> str:
    t = clean(title)
    if "…" not in t and "..." not in t:
        if len(t) <= aw().DAILY_TITLE_MAX_HARD:
            return t
    t = t.replace("...", "…")
    if "…" in t:
        t = t.split("…", 1)[0].rstrip(" ,:;—-")
    t = complete_headline(t, aw().DAILY_TITLE_MAX_HARD)
    if fallback and (len(t) < 40 or "…" in t):
        t = fallback
    return t.replace("…", "").replace("...", "").strip()


def paragraph_texts(body: str) -> list[str]:
    return re.findall(r"<p\b[^>]*>.*?</p>", body or "", flags=re.S)


def issue_hits_cluster(issue: str, c: dict, family: str) -> bool:
    blob = norm(issue)
    line = norm((c.get("line") or "") + " " + post_text(c.get("rep") or {}))
    loc = c.get("_anchor") or cluster_anchor(c, family)
    keys = set()
    for t in loc.get("towns") or []:
        if len(t) >= 4:
            keys.add(t[:5])
    for d in loc.get("districts") or []:
        if len(d) >= 4:
            keys.add(d[:5])
    if c.get("district"):
        keys.add(norm(c["district"])[:5])
    for w in re.findall(r"[а-яіїєґ']{5,}", line):
        if w in blob and w not in ("повідомили", "внаслідок", "унаслідок", "постраждалих", "постраждали"):
            return True
    return any(k in blob for k in keys)



def cluster_place_keys(c: dict, family: str) -> set[str]:
    """Distinctive place stems of an attack cluster (towns, districts), for matching fact-check issues."""
    loc = c.get("_anchor") or cluster_anchor(c, family)
    keys = set()
    for t in list(loc.get("towns") or []) + list(loc.get("districts") or []):
        if len(t) >= 4:
            keys.add(t[:5])
    if c.get("district") and len(norm(c["district"])) >= 4:
        keys.add(norm(c["district"])[:5])
    # the region name itself («Харківщина», «Одещина», «Дніпропетровщина») is not a distinctive place
    region_stems = {"kharkiv": "харкі", "odesa": "одещ", "dnipro": "дніпр"}
    keys.discard(region_stems.get(family, ""))
    return keys


def issue_names_cluster(issue: str, c: dict, family: str) -> bool:
    blob = norm(issue)
    return any(k in blob for k in cluster_place_keys(c, family))


def paragraph_place_score(plain: str, c: dict, family: str) -> int:
    blob = norm(plain)
    return sum(1 for k in cluster_place_keys(c, family) if k in blob)


def _flagged_by_place(issues: list[str], cs: list[dict], family: str) -> list[dict]:
    named = [c for c in cs if any(issue_names_cluster(x, c, family) for x in issues)]
    return named


def drop_flagged_attack_paragraphs(body: str, issues: list[str], cs: list[dict], family: str) -> tuple[str, int]:
    """Drop only attack paragraphs of the attack(s) named by place in the fact-check, keeping the other attacks."""
    if not body or not issues or not cs:
        return body, 0
    blob = " ".join(issues)
    if re.search(r"заголов", blob, re.I) and not re.search(r"удар|атак|обстріл|постражд|поранен|влучан", blob, re.I):
        return body, 0
    flagged = _flagged_by_place(issues, cs, family)
    if not flagged or len(flagged) >= len(cs):
        return body, 0
    others = [c for c in cs if all(c is not f for f in flagged)]
    blocks = _split_keep(body)
    drop = set()
    for i, b in enumerate(blocks):
        if not b.startswith("<p"):
            continue
        plain = clean(html.unescape(re.sub(r"<[^>]+>", " ", b)))
        if not plain or plain.startswith("Підсумок дня") or plain.startswith("Головні місцеві новини"):
            continue
        hit = max((paragraph_place_score(plain, c, family) for c in flagged), default=0)
        oth = max((paragraph_place_score(plain, c, family) for c in others), default=0)
        if hit and hit > oth:
            drop.add(i)
        elif not hit and any(_overlap_text(plain, c.get("line") or "") for c in flagged) \
                and not any(_overlap_text(plain, c.get("line") or "") for c in others) \
                and not any(cluster_place_keys(c, family) for c in flagged):
            drop.add(i)
    if not drop:
        return body, 0
    kept = [b for i, b in enumerate(blocks) if i not in drop]
    # drop headings left without content
    kept = [b for i, b in enumerate(kept)
            if not (b.startswith("<h2") and (i + 1 >= len(kept) or kept[i + 1].startswith("<h2")))]
    return "\n".join(kept), len(drop)


def _overlap_text(a: str, b: str) -> bool:
    ta = set(re.findall(r"[а-яіїєґ']{5,}", norm(a)))
    tb = set(re.findall(r"[а-яіїєґ']{5,}", norm(b)))
    if not ta or not tb:
        return False
    return len(ta & tb) >= 2


def _split_keep(body: str) -> list[str]:
    return [b.strip() for b in (body or "").split("\n") if b.strip()]


def strip_unsupported_total(body: str, issues: list[str]) -> str:
    blob = " ".join(issues or [])
    if re.search(r"підсум|загальн\w*\s+числ|поранених за день|складен", blob, re.I):
        return aw().strip_casualty_total(body)
    return body


_JOINED_SENTENCE_RE = re.compile(
    r"(?<=[а-яіїєґ'’\)»)0-9])\s+(?=(?:За даними|Наразі|Попередньо|Водночас|Також|Крім того|На місці|Рятувальники|Правоохоронці|Поліцейські|Медики|Про це|Як повідом))")


def fix_joined_sentences(line: str) -> str:
    """Put back the full stop when a headline was glued to the next sentence without punctuation."""
    return _JOINED_SENTENCE_RE.sub(". ", line or "")



def fact_source_label(d: dict | None, family: str) -> str:
    if not d:
        return ""
    try:
        # label this post's own channel: a merged rep carries the repost in _members, and the
        # Odesa OVA channel label would otherwise be attached to the OVA head's 09:41 / 13:00 posts
        own = dict(d)
        own.pop("_members", None)
        return aw()._daily_src_label(own, family) or ""
    except Exception:
        return ""


def _label_key(label: str) -> str:
    low = norm(label)
    if "синєгубов" in low or "ова" in low.split() or "обласн" in low and "військов" in low:
        return "ova"
    return low


def _clock_minutes(text: str) -> list[int]:
    out = []
    for h, m in re.findall(r"\b(\d{1,2})[:.](\d{2})\b", text or ""):
        if int(h) < 24 and int(m) < 60:
            out.append(int(h) * 60 + int(m))
    return out


def _minute_of(t) -> int | None:
    if not t:
        return None
    t = t.astimezone(aw().KYIV)
    return t.hour * 60 + t.minute


def _nums(text: str) -> set[str]:
    return set(re.findall(r"\d+", text or ""))


def anchor_post(c: dict) -> dict | None:
    """The official post published at the cluster time: the channel named next to that time."""
    posts = [p for p in (c.get("_posts") or flatten(c)) if official(p) and dt_of(p)]
    if not posts:
        return None
    target = _minute_of(c.get("dt"))
    same = [p for p in posts if _minute_of(dt_of(p)) == target]
    if same:
        return same[0]
    before = [p for p in posts if target is not None and (_minute_of(dt_of(p)) or 0) <= target]
    return before[-1] if before else posts[0]


def merged_source_label(c: dict, family: str) -> str:
    """Parentheses label: the channel that posted at the stated time, plus another official only
    when that official's own post supports a fact kept in the line and was published by the latest
    time stated in the line. A repost of the same text by another channel is not named."""
    posts = c.get("_posts") or flatten(c)
    anchor = anchor_post(c)
    base = fact_source_label(anchor, family) if anchor else (c.get("src") or "")
    if base and aw()._MEDIA_NAMES_RE.search(base):
        base = ""
    line = c.get("line") or ""
    line_words = set(re.findall(r"[а-яіїєґ']{5,}", norm(line)))
    cutoff = _minute_of(c.get("dt"))
    stated = _clock_minutes(line)
    if stated:
        cutoff = max([cutoff or 0] + stated)
    labels = [base] if base else []
    keys = {_label_key(base)} if base else set()
    anchor_text = norm(post_text(anchor)) if anchor else ""
    anchor_words = set(re.findall(r"[а-яіїєґ']{5,}", anchor_text))
    for p in posts:
        if not official(p) or p is anchor:
            continue
        pm = _minute_of(dt_of(p))
        if cutoff is not None and pm is not None and pm > cutoff:
            continue
        lab = fact_source_label(p, family)
        if not lab or _label_key(lab) in keys:
            continue
        words = set(re.findall(r"[а-яіїєґ']{5,}", norm(post_text(p))))
        if len(words & line_words) < 3:
            continue
        # a repost repeats the anchor text; it is the same message, so name only one channel
        if anchor_words and len(words & anchor_words) / max(1, min(len(words), len(anchor_words))) >= 0.8:
            continue
        # the post must support a fact kept in the line that the anchor itself does not state
        own = (words & line_words) - anchor_words
        own_nums = (_nums(post_text(p)) & _nums(line)) - _nums(anchor_text)
        if not own and not own_nums:
            continue
        labels.append(lab)
        keys.add(_label_key(lab))
    return "; ".join(labels)

def verbatim_attack_paragraphs(cs: list[dict], family: str) -> list[str]:
    out = []
    for c in cs or []:
        line = drop_repeated_time(fix_joined_sentences(clean(c.get("line") or "")))
        if not line:
            continue
        tm = c["dt"].astimezone(aw().KYIV)
        mark = c.get("approx") or f"О {tm.strftime('%H:%M')}"
        if not c.get("approx"):
            mark += " повідомили"
        src = merged_source_label(c, family)
        para = f"<p><strong>{html.escape(mark)}:</strong> {html.escape(line, quote=False)}"
        if src:
            para += f" <em>({html.escape(src)})</em>"
        para += "</p>"
        out.append(para)
    return out



def attack_paragraph_html(c: dict, family: str, official_sentence: bool = False) -> str:
    """One attack paragraph: time of the post at the stated time, its text, its own source."""
    anchor = anchor_post(c)
    if official_sentence and anchor is not None:
        raw = fix_joined_sentences(clean(post_text(anchor)))
        sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", raw) if x.strip()]
        weak = re.compile(r"^(?:інформація станом|шановн|дорог|добр(?:ого|ий)|друзі|\d{1,2}\s+\S+\s+\d{4}|\d{1,2}[:.]\d{2}$)", re.I)
        useful = [x for x in sents if len(x) >= 25 and not weak.search(x)]
        line = useful[0] if useful else (sents[0] if sents else raw)
        src = fact_source_label(anchor, family)
        tm = dt_of(anchor) or c.get("dt")
    else:
        line = drop_repeated_time(fix_joined_sentences(clean(c.get("line") or "")))
        src = merged_source_label(c, family)
        tm = c.get("dt")
    if not line:
        return ""
    mark = c.get("approx") if not official_sentence else ""
    if not mark and tm:
        mark = "О " + tm.astimezone(aw().KYIV).strftime("%H:%M") + " повідомили"
    para = f"<p><strong>{html.escape(mark or 'Повідомили')}:</strong> {html.escape(line, quote=False)}"
    if src:
        para += f" <em>({html.escape(src)})</em>"
    return para + "</p>"


def attack_headline(c: dict, family: str, day) -> str:
    """Deterministic headline from one kept attack's own text (no damage word the source does not use)."""
    a = aw()
    line = drop_repeated_time(fix_joined_sentences(clean(c.get("line") or "")))
    anchor = anchor_post(c)
    src_text = (post_text(anchor) if anchor else "") + " " + line + " " + post_text(c.get("rep") or {})
    first = [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=[А-ЯІЇЄҐA-Z])", line) if x.strip()]
    if first and len(first[0]) >= 25:
        line = first[0]
    t = a._daily_headline_clean(line) or line
    if re.search(r"пошкодж", t, re.I) and not re.search(r"пошкодж", src_text, re.I):
        t = line
    prefix = a.daily_title_prefix(family, day)
    budget = a.DAILY_TITLE_MAX_HARD - len(prefix)
    full = t
    t = complete_headline(t, max(20, budget))
    if len(t) < len(full.rstrip(" .!")) and "без електропостачання" in full and "без електропостачання" not in t:
        # the cut headline lost the consequence; use the clause that still names it, if it fits
        m = re.search(r"((?:місто\s+)?[А-ЯІЇЄҐ][^,]{0,60}?залишилися без електропостачання)", full)
        if m and len(m.group(1)) <= budget:
            t = m.group(1)
    return (prefix + a._daily_lower_first(t)).replace("…", "").replace("...", "").strip()

def verbatim_news_paragraphs(news: list[dict], family: str) -> list[str]:
    a = aw()
    out = []
    for d in news or []:
        service = a._svc.get(d)
        sen = a._svc.render(service) if service else a._verbatim_sentences(d)
        if not sen:
            continue
        tm = dt_of(d)
        mark = f"О {hm(tm)} повідомили" if tm else "Повідомили"
        pre = d.get("_date_prefix") or ""
        if pre and sen:
            sen = f"{pre} " + sen[0].lower() + sen[1:]
        src = a._daily_src_label(d, family)
        para = f"<p><strong>{mark}:</strong> {html.escape(sen, quote=False)}"
        if src:
            para += f" <em>({html.escape(src)})</em>"
        para += "</p>"
        out.append(para)
    return out


def verbatim_attacks_news(family: str, day, cs: list[dict], news: list[dict], attack_cs: list[dict] | None = None) -> tuple[str, str]:
    a = aw()
    title = a.daily_fallback_title(family, day, attack_cs if attack_cs is not None else cs, news)
    title = repair_title(title, family, day, title)
    parts = [f"<p>{html.escape(a.daily_fallback_lead(family, day), quote=False)}</p>"]
    parts.extend(verbatim_attack_paragraphs(cs, family))
    news_ps = verbatim_news_paragraphs(news, family)
    if news_ps:
        parts.append(f"<p><strong>{html.escape(a.DAILY_OTHER_HEADER)}</strong></p>")
        parts.extend(news_ps)
    body = "\n".join(parts)
    try:
        body = a._daily_strip_marks(a.structure_daily_body(body, news, family, day, bool(cs), cs))
    except Exception:
        pass
    return title, body

AID_RE = re.compile(
    r"естонськ\w*\s+рад|грошов\w*\s+допомог|цільов\w*\s+грошов|"
    r"тисяч\s+гривень\s+для\s+постраждал|програм\w*\s+відновлення\s+засобів\s+до\s+існування|"
    r"допомог\w*\s+для\s+постраждалих\s+від\s+війни",
    re.I)
FRONT_RE = re.compile(
    r"(?:оператор\w*\s+бпла|зенітник\w*|військов\w*\s+зсу|сил\w*\s+оборони|бригад\w*)"
    r".{0,80}?(?:знищил\w*|збил\w*|уразил\w*)"
    r"|(?:знищил\w*|збил\w*)\s+(?:\w+\s+){0,3}?(?:ворож\w*\s+)?(?:гармат\w*|бпла|дрон\w*|безпілотник\w*)"
    r"|\bнапрямок\b.{0,40}?(?:знищил\w*|збил\w*)",
    re.I)
ENEMY_HIT_RE = re.compile(
    r"влучанн\w*\s+(?:ворож|по|у|в|біля)|ворог\w*\s+(?:вдарив|завдав|атакував)|"
    r"окупант\w*\s+завдал|росі\w*\s+(?:завдал|атакув|вдарил)|"
    r"внаслідок\s+(?:\w+\s+){0,3}(?:удар|атак|обстріл|влучан)",
    re.I)


def non_attack_reason(c: dict) -> str:
    """Aid payments and reports that our units destroyed enemy weapons are not enemy strikes."""
    rep = c.get("rep") or {}
    blob = clean((c.get("line") or "") + " " + (rep.get("title") or "") + " " + post_text(rep))
    if AID_RE.search(blob) and not ENEMY_HIT_RE.search(blob):
        return "aid"
    if FRONT_RE.search(blob) and not ENEMY_HIT_RE.search(blob):
        return "frontline"
    if re.search(r"обстрілів\s+не\s+було|без\s+надзвичайних\s+ситуацій", blob, re.I) and not ENEMY_HIT_RE.search(blob):
        return "no-strike"
    return ""


def _period(dt) -> str:
    if dt is None:
        return "Увечері"
    h = dt.astimezone(aw().KYIV).hour
    if h < 6:
        return "Уночі"
    if h < 12:
        return "Уранці"
    if h < 17:
        return "Удень"
    return "Увечері"


def smooth_updates(line: str, posts: list[dict], cluster_dt=None) -> str:
    """Turn repeated «О HH:MM повідомили: …» clauses into one natural sentence with the final count."""
    if not line or len(re.findall(r"О \d{1,2}:\d{2} повідомили:", line)) < 2:
        return line
    m = re.search(r"О \d{1,2}:\d{2} повідомили:", line)
    head = clean(line[:m.start()]).rstrip(".")
    head = re.sub(r"\bво\s+ворож", "ворож", head, flags=re.I)
    rest = line[m.start():]
    clauses = []
    for part in re.split(r"(?=О \d{1,2}:\d{2} повідомили:)", rest):
        part = clean(part)
        mm = re.match(r"О (\d{1,2}:\d{2}) повідомили:\s*(.*)", part)
        if mm:
            clauses.append((mm.group(1), clean(mm.group(2)).rstrip(".")))
    latest_inj, latest_dead, latest_post = latest_counts(posts)
    details = []
    final_bits = []
    final_time = ""
    for t, text in clauses:
        low = norm(text)
        if re.search(r"біля\s+приватн\w*\s+будин", low) and "біля приватного будинку" not in norm(head):
            details.append("біля приватного будинку")
        inj, dead = casualties(text)
        listed = bool(re.search(r"\d{1,3}[-\s]?річн", low))
        if listed and (latest_inj is None or inj in (None, latest_inj)):
            final_bits.append(text)
            final_time = t
        elif inj is not None and latest_inj is not None and inj == latest_inj and not final_bits:
            final_bits.append(text)
            final_time = t
        elif dead is not None and latest_dead is not None and dead == latest_dead and not final_bits:
            final_bits.append(text)
            final_time = t
    sentence = head
    if details:
        sentence = sentence.rstrip(".") + " " + ", ".join(details)
    sentence = punct(sentence)
    if final_bits:
        body = final_bits[-1]
        body = body[:1].lower() + body[1:] if body else body
        if final_time:
            sentence += f" О {final_time} повідомили, що {body}"
        else:
            sentence += " " + punct(final_bits[-1])
        if sentence[-1:] not in ".!?":
            sentence += "."
    elif latest_inj:
        sentence += f" Пізніше повідомили, що постраждали {latest_inj} людей."
    return clean(sentence)


def complete_cut_line(line: str, posts: list[dict]) -> str:
    """If the extracted line stops mid-phrase, finish it from the same source sentence."""
    t = clean(line)
    if t.endswith(".") and not t.endswith("..."):
        t = t[:-1].rstrip()
    if not t or t[-1:] in "!?…":
        return clean(line)
    tail = norm(t)[-24:]
    for d in posts:
        for sent in sentences_of(d):
            ns = norm(sent)
            i = ns.find(tail)
            if i >= 0 and len(ns) > i + len(tail):
                extra = sent[i + len(tail):]
                # map roughly by using the source sentence if it contains the tail
                src = clean(sent)
                j = norm(src).find(tail)
                if j >= 0:
                    finished = src[j + len(tail):]
                    if finished and not finished.startswith(" "):
                        finished = " " + finished if finished[:1].isalnum() else finished
                    out = clean(t + finished)
                    return punct(out)
    return t


def drop_heading_echo(body: str) -> str:
    """If the paragraph right under an <h2> starts by repeating that heading, drop the repetition."""
    if not body or "<h2" not in body:
        return body
    blocks = body.split("\n")
    for i, b in enumerate(blocks):
        if not b.strip().startswith("<h2"):
            continue
        h = clean(html.unescape(re.sub(r"<[^>]+>", " ", b))).strip(" .")
        if len(h) < 20:
            continue
        for j in range(i + 1, min(i + 3, len(blocks))):
            p = blocks[j]
            if not p.strip().startswith("<p"):
                continue
            m = re.match(r"(<p\b[^>]*>(?:\s*<strong>.*?</strong>)?\s*)(.*)", p.strip(), flags=re.S)
            if not m:
                break
            rest = m.group(2)
            plain = html.unescape(re.sub(r"<[^>]+>", "", rest))
            if plain.lower().startswith(h.lower()):
                tail = rest[len(h):] if rest.lower().startswith(h.lower()) else None
                if tail is None:
                    break
                tail = tail.lstrip(" .:—–-")
                # the source in <em>(...)</em> is not content: a paragraph that only repeats the heading must stay
                content = re.sub(r"<em>\s*\(.*?\)\s*</em>", " ", tail, flags=re.S)
                if len(clean(re.sub(r"<[^>]+>", " ", content))) < 25:
                    break
                tail = tail[:1].upper() + tail[1:]
                blocks[j] = m.group(1) + tail
            break
    return "\n".join(blocks)


def replace_flagged_with_verbatim(body: str, issues: list[str], cs: list[dict], family: str) -> tuple[str, int]:
    """Repair: rewrite only the paragraph of the attack named by place in the fact-check with its official line."""
    if not body or not issues or not cs:
        return body, 0
    flagged = _flagged_by_place(issues, cs, family)
    if not flagged or (len(flagged) >= len(cs) and len(cs) > 1):
        return body, 0
    blocks = _split_keep(body)
    changed = 0
    for c in flagged:
        line = drop_repeated_time(fix_joined_sentences(clean(c.get("line") or "")))
        if not line:
            continue
        best, best_score = None, 0
        for i, b in enumerate(blocks):
            if not b.startswith("<p"):
                continue
            plain = clean(html.unescape(re.sub(r"<[^>]+>", " ", b)))
            if plain.startswith("Підсумок дня") or plain.startswith("Головні місцеві новини"):
                continue
            score = paragraph_place_score(plain, c, family)
            if score > best_score and not any(
                    paragraph_place_score(plain, o, family) > score for o in cs if o is not c):
                best, best_score = i, score
        if best is None:
            continue
        plain = clean(html.unescape(re.sub(r"<[^>]+>", " ", blocks[best])))
        if norm(line) in norm(plain):
            continue
        tm = c["dt"].astimezone(aw().KYIV)
        mark = c.get("approx") or f"О {tm.strftime('%H:%M')}"
        if not c.get("approx"):
            mark += " повідомили"
        srcm = re.search(r"<em>.*?</em>", blocks[best], flags=re.S)
        new = f"<p><strong>{html.escape(mark)}:</strong> {html.escape(line, quote=False)}"
        if srcm:
            new += " " + srcm.group(0)
        new += "</p>"
        blocks[best] = new
        changed += 1
    if not changed:
        return body, 0
    return "\n".join(blocks), changed


def drop_attack_clusters_except(body: str, keep: list[dict], cs: list[dict], family: str) -> str:
    """Remove paragraphs of attacks that are not in `keep` (used when attacks are checked one by one)."""
    drop_cs = [c for c in cs if all(c is not k for k in keep)]
    blocks = _split_keep(body)
    out = []
    for b in blocks:
        plain = clean(html.unescape(re.sub(r"<[^>]+>", " ", b)))
        if b.startswith("<p") and any(_overlap_text(plain, c.get("line") or "") for c in drop_cs) \
                and not any(_overlap_text(plain, k.get("line") or "") for k in keep):
            continue
        out.append(b)
    # drop headings left without content
    res = [b for i, b in enumerate(out)
           if not (b.startswith("<h2") and (i + 1 >= len(out) or out[i + 1].startswith("<h2")))]
    return "\n".join(res)


# --- 30.12.2026: the attack block holds only strikes and their consequences in this feed's region ---

_JUNK_FOREIGN_RE = re.compile(
    r"курськ|курщин|\bльгов|бєлгород|бєлгородщин|білгородськ\w*\s+област\w*\s+(?:рф|росі)|брянськ|воронезьк|"
    r"\bмоскв|ростовськ\w*\s+област|краснодар|у\s+росії\b|на\s+території\s+росії|\bрус(?:ак|н)\w*",
    re.I)
_JUNK_MONITOR_RE = re.compile(
    r"монітор\w*\b|триватиме|триватимуть|готує\s+(?:\w+\s+){0,2}удар|буде\s+(?:\w+\s+){0,4}бити|"
    r"атака\s+продовжується|продовжується\s+атака|загроза\s+(?:\w+\s+){0,2}(?:удар|атак|обстріл)",
    re.I)
_JUNK_APPEAL_RE = re.compile(
    r"будь\s+ласка|бережіть\s+себе|реагуйте\s+на\s+сигнал|не\s+ігноруйте|просимо\s+(?:\w+\s+){0,3}(?:бути|дотримув)|"
    r"заклика\w*\s+(?:\w+\s+){0,3}(?:мешканц|бути|дотримув)|способи\s+обігріву|правил\w*\s+безпеки|"
    r"шановн\w*\s+(?:споживач|мешканц|громадян)",
    re.I)
_JUNK_OFFICIAL_VOICE_RE = re.compile(
    r"зазначив\s+президент|президент\s+(?:\w+\s+){0,2}(?:заявив|зазначив|відреагував)|зеленськ|"
    r"укренерго\s+(?:повідом|заяв)|прем'єр",
    re.I)
_JUNK_NATIONAL_RE = re.compile(
    r"у\s+більшості\s+(?:\w+\s+){0,2}регіон|більшості\s+атакованих\s+регіон|по\s+всій\s+україні|"
    r"у\s+(?:багатьох|різних|низці)\s+регіон\w*\s+україни|\d+\s+регіонах\s+та\s+києві|"
    r"відновлювальн\w*\s+робот\w*\s+(?:\w+\s+){0,3}(?:тривають|почалися)|почалися\s+відновлювальн",
    re.I)
_JUNK_UTILITY_RE = re.compile(
    r"дисбаланс\w*\s+навантаж|графік\w*\s+(?:погодинних|аварійних)\s+відключень|передач\w*\s+показів|"
    r"енергосистем\w*\s+країн|загальн\w*\s+енергосистем",
    re.I)
_JUNK_ALERT_RE = re.compile(
    r"^\s*(?:\d{1,2}[.:]\d{2}\s+)?(?:увага[!:.]?\s*)?каб\w*\b|\bкаб\w*\s+(?:на|у\s+напрямку|курсом)|"
    r"чути\s+(?:\w+\s+){0,2}вибух|пуск\w*\s+каб|загроз\w*\s+каб|ракетн\w*\s+небезпек|"
    r"повітрян\w*\s+тривог|відбій\s+тривоги|укритт",
    re.I)
_JUNK_CONSEQUENCE_RE = re.compile(
    r"влучи|влучан|приліт|поцілив|пошкодж|зруйнов|зруйнув|поранен|поране|загин|загибл|постражда|травмован|"
    r"пожеж|займан|руйнуван|без\s+(?:світла|електро|газу|тепла|водопостач)|знеструм|блекаут|"
    r"припинено\s+електро|відключен\w*\s+(?:світл|електро)|гостр\w*\s+реакці",
    re.I)
_JUNK_STRIKE_RE = re.compile(
    r"удар|атак|обстріл|влучи|влучан|приліт|дрон|бпла|безпілотник|ракет|каб|снаряд|фпв|fpv|шахед|рсзв|"
    r"ворог|ворож|росі\w*\s+(?:\w+\s+){0,2}(?:вдари|атакув|обстріл)|окупант",
    re.I)
_JUNK_FIRE_RE = re.compile(r"пожеж|займан|загоран", re.I)
_JUNK_RESTORE_RE = re.compile(
    r"знову\s+(?:зі|із)\s+світлом|відновил\w*\s+(?:\w+\s+){0,3}(?:світл|електропостач)|"
    r"ситуацію\s+з\s+електропостачанням\s+\w*\s*вдалося\s+стабілізувати|продовжують\s+працювати",
    re.I)
_JUNK_OBLAST_RE = {
    "kharkiv": re.compile(r"харківщин|харківськ\w*\s+(?:област|район)|слобожанщин", re.I),
    "odesa": re.compile(r"одещин|одеськ\w*\s+(?:област|район)|буджак|придністров", re.I),
    "dnipro": re.compile(
        r"дніпропетровщин|дніпропетровськ\w*\s+(?:област|район)|нікопольщин|криворіжж|павлоградщин|"
        r"синельниківщин|зеленодольськ|покровськ\w*\s+(?:сільськ\w*\s+)?громад|верхньодніпровськ|мирівськ",
        re.I),
}
_JUNK_OTHER_OBLAST_RE = re.compile(
    r"київщин|києві|сумщин|полтавщин|чернігівщин|житомирщин|вінниччин|львівщин|запоріжж|запорізьк\w*\s+област|"
    r"херсонщин|миколаївщин|кіровоградщин|черкащин|донеччин|луганщин|закарпатт|прикарпатт|тернопільщин|"
    r"хмельниччин|рівненщин|волин|буковин|кропивницьк",
    re.I)


def _junk_blob(c: dict) -> tuple[str, str]:
    rep = c.get("rep") or {}
    posts = c.get("_posts") or []
    line = clean(c.get("line") or "")
    src = clean(" ".join([rep.get("title") or "", post_text(rep)] + [post_text(p) for p in posts]))
    return line, src


_JUNK_MULTIREGION_RE = re.compile(
    r"\b(?:двох|трьох|чотирьох|п'яти|шести|семи|восьми|дев'яти|десяти|\d{1,2})\s+област|"
    r"масштабні\s+знеструмлення\s+у",
    re.I)
_JUNK_OBLAST_ADJ_RE = re.compile(r"\b[а-яіїєґ'’-]+(?:ській|цькій|зькій)\s+област|\b[а-яіїєґ'’-]+щин[іа]\b", re.I)


def _junk_local_only(line: str, family: str) -> bool:
    """The line names this region and is not a list of several other regions."""
    if not _junk_local_place(line, family):
        return False
    rx = _JUNK_OBLAST_RE.get(family)
    foreign = [m.group(0) for m in _JUNK_OBLAST_ADJ_RE.finditer(norm(line))
               if not (rx and rx.search(m.group(0))) and not _junk_local_place(m.group(0), family)]
    return len(foreign) < 2


def _junk_local_place(text: str, family: str) -> bool:
    if not text:
        return False
    loc = locations(text, family)
    if loc.get("city") or loc.get("towns") or loc.get("districts"):
        return True
    rx = _JUNK_OBLAST_RE.get(family)
    return bool(rx and rx.search(norm(text)))


def junk_attack_reason(c: dict, family: str) -> str:
    """Why an attack candidate is not a strike or consequence in this feed's city/oblast ('' = keep).

    Drops threat/alert notices, forecasts and monitors, appeals and advice, official commentary,
    national or other-region posts, utility notices, restoration reports, household fires without
    an attack cause, and lines with no stated place in the region."""
    if family not in ("kharkiv", "odesa", "dnipro"):
        return ""
    line, src = _junk_blob(c)
    if not line:
        return "empty"
    both = line + " " + src
    if _JUNK_FOREIGN_RE.search(both):
        return "foreign"
    if _JUNK_MONITOR_RE.search(line) or _JUNK_MONITOR_RE.search(clean((c.get("rep") or {}).get("title") or "")):
        return "forecast"
    if _JUNK_APPEAL_RE.search(line):
        return "appeal"
    if _JUNK_OFFICIAL_VOICE_RE.search(line):
        return "commentary"
    if _JUNK_UTILITY_RE.search(line) or _JUNK_UTILITY_RE.search(clean((c.get("rep") or {}).get("title") or "")):
        return "utility"
    if (_JUNK_NATIONAL_RE.search(line) or _JUNK_MULTIREGION_RE.search(both)) and not _junk_local_only(line, family):
        return "national"
    if _JUNK_ALERT_RE.search(line) and not _JUNK_CONSEQUENCE_RE.search(line):
        return "alert"
    if _JUNK_FIRE_RE.search(line) and not _JUNK_STRIKE_RE.search(both):
        return "household-fire"
    if _JUNK_RESTORE_RE.search(line) and not _JUNK_STRIKE_RE.search(line):
        return "restoration"
    if not _JUNK_STRIKE_RE.search(line) and not _JUNK_CONSEQUENCE_RE.search(line):
        return "not-strike"
    if not (_junk_local_place(line, family) or _junk_local_place(src, family)):
        return "no-local-place"
    if _JUNK_OTHER_OBLAST_RE.search(line) and not _junk_local_place(line, family):
        return "other-region"
    return ""


_DUP_TIME_RE = re.compile(r"(повідомили[:,]\s*)(?:о\s+)?\d{1,2}[.:]\d{2}\.?\s+(?=[А-ЯІЇЄҐA-Z])", re.I)
_LEAD_TIME_RE = re.compile(r"^\s*(?:о\s+)?\d{1,2}[.:]\d{2}\.?\s+(?=[А-ЯІЇЄҐA-Z])", re.I)


def drop_repeated_time(line: str) -> str:
    """«О 13:19 повідомили: 12.58. Зафіксовано …» -> «О 13:19 повідомили: Зафіксовано …»."""
    if not line:
        return line
    out = _DUP_TIME_RE.sub(r"\1", line)
    out = _LEAD_TIME_RE.sub("", out)
    return clean(out)


_HEAD_CONSEQ_RE = re.compile(
    r"постражда|поранен|загин|загибл|травмован|пошкодж|зруйнов|руйнуван|пожеж|займан|"
    r"без\s+(?:світла|електропостачання|електроенергії|тепла|водопостачання|газу)|знеструмл|блекаут|"
    r"припинено\s+електро|гостр\w*\s+реакці|влучанн\w*\s+(?:\w+\s+){0,3}(?:по|у|в|біля)|влучи",
    re.I)
_HEAD_REGION = {"kharkiv": "Харкові та області", "odesa": "Одесі та області", "dnipro": "Дніпрі та області"}


def attack_is_concrete(c: dict) -> bool:
    return bool(_HEAD_CONSEQ_RE.search(clean(c.get("line") or "")))


def neutral_attack_headline(family: str, day) -> str:
    a = aw()
    return (a.daily_title_prefix(family, day) + "атаки та їхні наслідки в " + _HEAD_REGION.get(family, "області")).strip()


def choose_attack_headline(cs: list[dict], family: str, day) -> str:
    """Headline from a kept local attack that states consequences; otherwise a neutral regional summary."""
    for c in cs or []:
        if attack_is_concrete(c):
            return attack_headline(c, family, day)
    if cs:
        t = attack_headline(cs[0], family, day)
        tail = t.split(": ", 1)[1] if ": " in t else t
        if junk_attack_reason({"line": tail, "rep": {}}, family) in ("national", "foreign", "forecast", "appeal", "utility", "alert", "commentary"):\
            return neutral_attack_headline(family, day)
        return t
    return neutral_attack_headline(family, day)


def title_needs_neutral(title: str, cs: list[dict], family: str) -> bool:
    """A chronicle title built from a national/junk line, or from a vague attack while none is concrete."""
    if family not in _HEAD_REGION:
        return False
    t = clean(title)
    tail = t.split(": ", 1)[1] if ": " in t else t
    probe = {"line": tail, "rep": {}}
    if junk_attack_reason(probe, family) in ("national", "foreign", "forecast", "appeal", "utility", "alert", "commentary"):
        return True
    if cs and not any(attack_is_concrete(c) for c in cs) and not _HEAD_CONSEQ_RE.search(tail):\
        # a raw sentence copied from one vague attack; a written summary mentions the attacks in its own words
        raw = norm(tail).rstrip('.!')
        for c in cs:
            line = norm(c.get('line') or '').rstrip('.!')
            if raw and line and (raw in line or line.startswith(raw[:40])):
                return True
    return False
