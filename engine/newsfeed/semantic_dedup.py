"""Semantic same-event duplicate check (feature-flagged: dedup.semantic.enabled).

Catches rewrites of the same story by different outlets, where word-shingle
MinHash and title fuzz fail because the wording differs.

Signals for a candidate pair (new item vs. an earlier kept story):
  * emb   - cosine of multilingual-e5-small embeddings (quantized ONNX, CPU)
            over "title. first ~800 chars of text";
  * kw    - TF-IDF cosine of stemmed content words over title + full text;
  * ent   - IDF-weighted overlap of distinctive names / acronyms / numbers
            (e.g. "830", "Терехов"), as containment in the smaller story;
  * vetoes: both stories name explicit calendar dates and they are disjoint
            (daily round-ups of different days), or publish times too far apart.

Decision (thresholds in config.yaml -> dedup.semantic), calibrated on state.db:
  vetoes: same source (an outlet's own follow-ups / daily series), disjoint explicit
          dates (of the report itself: recaps of earlier days - "Нагадаємо", "Вчора,
          29 листопада", "Напередодні", a sentence opening with an earlier date - are cut
          off, also for the incident slots), or published more than max_hours_apart apart;
  duplicate if
     strong_embedding: emb >= emb_strong and kw >= kw_min_for_strong
  or combined:         emb >= emb_min and 0.40*norm(emb) + 0.35*kw + 0.25*ent >= score_threshold
  or anchor:           emb >= anchor_emb_min, kw >= anchor_kw_min, <= anchor_max_hours apart and
                       shared rare facts (df <= anchor_max_df): a number with >= 3 digits, or
                       >= 2 rare features incl. a number, or >= 2 rare names with kw >= 0.45.
  or incident:         short strike reports (attack word in both headlines, not daily
                       round-ups) <= incident_max_hours apart, emb >= incident_emb_min, the
                       same places (Jaccard >= 0.5), no conflicting specific weapon, target
                       type or clock time, and a shared weapon / target / time (see
                       incident_slots / incident_match).
  or event:            local non-strike incidents (rabies case, ASF / bird-flu outbreak, …):
                       the same EVENT_TYPES type in both headlines (not statistics,
                       vaccination or advice pieces), <= event_max_hours apart,
                       emb >= event_emb_min and the same set of places (village and/or
                       hromada, Jaccard >= event_min_place_jaccard).
  or crime:            police / court reports: the same crime type in both headlines (not
                       digests), <= crime_max_hours apart, emb >= crime_emb_min, the same
                       places in the leads and >= 2 shared case facts (uncommon amounts /
                       seized sums, or the date of the crime if older than yesterday).

  or samestory:       "same story, told twice" within topic_max_hours (default 24 h), the general
                       backstop for what the specific rules above miss (see topic_story_match):
                       tier A  - headlines mean the same (title embedding >= topic_title_emb) and
                                 the bodies agree (emb >= topic_emb_min, kw >= topic_kw_min);
                       tier B  - >= topic_min_shared rare facts (names / numbers seen in <=
                                 topic_rare_df distinct stories) shared by both, covering >=
                                 topic_min_jaccard of the union of each story's rare facts, <=
                                 topic_names_max_hours apart.
                       Vetoes: templated series ("Оперативна інформація по … району станом на …"),
                       conflicting numbers or places in the headlines, "за добу" round-ups more
                       than topic_summary_max_hours apart (a daily summary is not the 05:50 strike).

The model is downloaded once from the Hugging Face hub and cached in
``model_cache_dir`` (cache that directory on CI).
"""

from __future__ import annotations

from newsfeed.date_guard import different_dates

import logging
import math
import os
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime

log = logging.getLogger("newsfeed.semantic")

MONTHS = {
    "січня": 1, "лютого": 2, "березня": 3, "квітня": 4, "травня": 5, "червня": 6,
    "липня": 7, "серпня": 8, "вересня": 9, "жовтня": 10, "листопада": 11, "грудня": 12,
    # Russian forms, just in case a source writes in Russian.
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}

# Boilerplate lines that sources append to every article.
BOILERPLATE_RE = re.compile(
    r"^(читайте нас у|та дивіться наші відео|останні новини|підписуйтесь|читайте також|"
    r"facebook|telegram|instagram|youtube|youтube|tiktok|viber|twitter|x\.com|,|\.|та)\s*[.,]?\s*$",
    re.IGNORECASE,
)

# Capitalized tokens that carry no event identity (sources, platforms, generic).
ENTITY_STOP = {
    "інфос", "інфосіті", "facebook", "faceb", "teleg", "insta", "youtu", "youтu", "tikto", "viber",
    "твітт", "фейсб", "телег", "сайт", "фото", "відео", "оновл", "читай", "також", "крім",
    "проте", "однак", "тому", "також", "після", "наразі", "згідн", "окрім", "водно",
    "сьогод", "сього", "вчора", "зокре", "загал", "серед", "через", "також",
}

STOPWORDS = set(
    """і й та а але або чи що щоб як де коли який яка яке які якого якої яких цей ця це ці того тієї
    тих той ту те на в у з із зі до від по за під над про для при без між через біля після перед
    не ні так також вже ще лише тільки навіть було був була були буде будуть є бути має мають
    його її їх їм він вона воно вони ми ви ти я свій своя своє свої який також зокрема саме
    тому тоже то же ж б би бо адже хоча якщо поки""".split()
)

WORD_RE = re.compile(r"[^\W\d_][\w’'ʼ-]*", re.UNICODE)
NUM_RE = re.compile(r"(?<![\w.,])(\d{1,3}(?:[ \u00a0]\d{3})+|\d+(?:[.,]\d+)?)(?![\w])")
DATE_RE = re.compile(r"\b(\d{1,2})(?:-?го)?\s+(" + "|".join(MONTHS) + r")\b", re.IGNORECASE)
ABBR_PREFIX_RE = re.compile(r"(?<![\w’'ʼ])(?:ім|вул|просп|пр|бул|пров|пл|м|с|смт|сел|наб|ш|р-н|обл|ст|о|ак|проф|ген|гр|т|тов)\.\s*$", re.I)
CAP_RE = re.compile(r"(?<![\w’'ʼ])([A-ZА-ЯІЇЄҐ][a-zа-яіїєґ’'ʼ]{2,}|[A-ZА-ЯІЇЄҐ]{2,6})(?![\w’'ʼ])")


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return text.replace("ʼ", "’").replace("'", "’")


# Everything after these markers is an unrelated teaser block appended by the source.
TAIL_MARKERS_RE = re.compile(r"^вибір редакції\b", re.IGNORECASE)


def clean_text(text: str) -> str:
    lines = []
    for line in (text or "").splitlines():
        s = line.strip()
        if TAIL_MARKERS_RE.match(s):
            break
        if not s or BOILERPLATE_RE.match(s):
            continue
        lines.append(s)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Incident slots for short attack / shelling reports.
# Rewrites of one strike rarely share wording, but they share the same
# place + weapon / target / clock time within a short window. Different strikes
# on the same day differ in at least one of these, which acts as a veto.

ATTACK_RE = re.compile(
    r"(вдари|удар|атакув|атаку|атак(?:а|и|у|ою|і|ам|ами|ах)?\b|обстріл|обстрілю|прилет|приліт|прильот|влуча|влучи|влучан|поціли|вибух|уражен)",
    re.IGNORECASE,
)
SUMMARY_RE = re.compile(
    r"(за добу|протягом доби|минулої доби|за минулу добу|упродовж доби|за тиждень|за минулий тиждень|протягом дня)",
    re.IGNORECASE,
)
BACKGROUND_RE = re.compile(
    r"^(як писав|як повідомля|нагадаємо|раніше|нагадуємо|також раніше|до цього|перед цим|окрім того, раніше)",
    re.IGNORECASE,
)
# Recaps of earlier days that sources append without a "Нагадаємо" marker
# ("Вчора, 29 листопада, …", "Напередодні росіяни …", "Цілий день 29 листопада …").
# Only checked after the first sentence: a morning report about last evening may
# legitimately open with "Вчора ввечері …".
PRIOR_DAY_RE = re.compile(
    r"^(вчора|учора|позавчора|напередодні|днем раніше|минулого тижня|минулими вихідними|"
    r"цілий день|протягом (?:усього|всього) дня)\b",
    re.IGNORECASE,
)
# A sentence that opens with a calendar date before the publish day (Kyiv) is a recap too.
_KYIV_TZ = None


def _kyiv_day(published_at: str | None):
    """Publish date in Kyiv (stored timestamps are naive UTC), or None."""
    global _KYIV_TZ
    if not published_at:
        return None
    try:
        from datetime import timezone
        from zoneinfo import ZoneInfo

        if _KYIV_TZ is None:
            _KYIV_TZ = ZoneInfo("Europe/Kyiv")
        dt = datetime.fromisoformat(str(published_at).replace("Z", "").replace("T", " ")[:19])
        return dt.replace(tzinfo=timezone.utc).astimezone(_KYIV_TZ).date()
    except Exception:
        return None


def _opens_with_earlier_date(sent: str, day) -> bool:
    if day is None:
        return False
    m = DATE_RE.search(_norm(sent)[:40])
    if not m:
        return False
    d, mon = int(m.group(1)), MONTHS[m.group(2).casefold()]
    if not 1 <= d <= 31:
        return False
    try:
        from datetime import date

        cand = date(day.year, mon, d)
        if cand > day:
            cand = date(day.year - 1, mon, d)
    except ValueError:
        return False
    return 1 <= (day - cand).days <= 14


def is_background(sent: str, index: int, day=None) -> bool:
    """True if this sentence starts the background / recap part of a report."""
    s = sent.lstrip("«\"“—–- ")
    if BACKGROUND_RE.match(s):
        return True
    if index == 0:
        return False
    return bool(PRIOR_DAY_RE.match(s)) or _opens_with_earlier_date(s, day)


def report_body(text: str, published_at: str | None = None) -> str:
    """The report itself: sentences up to the first background recap."""
    day = _kyiv_day(published_at)
    keep = []
    for i, sent in enumerate(_sentences(text)):
        if is_background(sent, i, day):
            break
        keep.append(sent)
    return " ".join(keep)
# Weapon classes: specific ones conflict when disjoint; "drone" is generic.
WEAPONS = {
    "lancet": r"ланцет",
    "shahed": r"шахед|герань|герберa|гербер",
    "molniya": r"молні[яїюєй]",
    "banderol": r"бандерол",
    "fpv": r"\bfpv|\bфпв",
    "kab": r"\bкаб(?:и|ами|ом|ів)?\b|авіабомб|керован\w* авіа",
    "missile": r"ракет(?!к)|іскандер|\bс-300|\bс-400|балістик",
    "mlrs": r"рсзв|\bград(?:ом|у|и)?\b|ураган|смерч",
    "artillery": r"артилер|мінометн|міномет",
}
GENERIC_WEAPON = "drone"
GENERIC_WEAPON_RE = re.compile(r"дрон|безпілот|бпла|бпак", re.IGNORECASE)
TARGETS = {
    "fuel": r"\bазс\b|заправ",
    "highrise": r"багатоповерх|багатоквартир|висотк",
    "house": r"приватн\w* (?:житлов\w* )?будин|житлов\w*\s+будин|приватн\w* сектор|приватн\w* садиб",
    "enterprise": r"підприєм|завод|склад",
    "energy": r"енергооб|підстанц|енергетичн\w* інфрастр|тец\b",
    "school": r"школ|ліце|навчальн\w* заклад|виш|університет|інститут",
    "vehicle": r"автомоб|автівк|маршрутк|автобус|\bавто\b|легковик",
    "market": r"ринок|ринку",
    "shop": r"магазин|супермаркет",
    "railway": r"залізни|потяг|поїзд|вокзал",
    "medical": r"лікарн|медичн\w* заклад|амбулатор",
}
WEAPON_RES = {k: re.compile(v, re.IGNORECASE) for k, v in WEAPONS.items()}
TARGET_RES = {k: re.compile(v, re.IGNORECASE) for k, v in TARGETS.items()}
CLOCK_RE = re.compile(
    r"(?:\bо|\bоб|\bблизько|\bприблизно|\bз|\bвід|\bпісля|\bу|\bв)\s+(\d{1,2})[:.](\d{2})(?!\d)",
    re.IGNORECASE,
)
# Kharkiv city districts and region towns (stems); extended by config incident_places.
DEFAULT_PLACES = [
    "шевченків", "київськ", "салтівськ", "немишлянськ", "індустріальн", "слобідськ",
    "основ’янськ", "холодногірськ", "новобаварськ",
    "лозов", "ізюм", "чугуїв", "чугуєв", "куп’янськ", "люботин", "златопол", "златопіл", "мереф",
    "балакл", "валк", "вовчанськ", "дергач", "зміїв", "красноград", "південн", "богодух", "барвінков",
    "золочів", "золочев", "солоницівк", "пісочин", "безлюдівк", "циркун", "малоданилівк",
]
VILLAGE_RE = re.compile(
    r"(?:\bсел[оіаи]|\bселищ[еіаи]|\bбіля|\bпоблизу|\bнеподалік|\bмісті|\bмісто)\s+([A-ZА-ЯІЇЄҐ][\w’'ʼ-]+)"
    r"|([A-ZА-ЯІЇЄҐ][\w’'ʼ-]+(?:ській|ського|ська|ську))\s+(?:громад|район)",
)


# Region lexicon for incident slots and entity stop-words. Defaults are the Kharkiv
# values above; a region config (dedup.semantic.incident_places, …) replaces or
# extends them via configure_region(), called by SemanticDeduper.
_REGION: dict = {}


def configure_region(s: dict | None = None) -> None:
    """Set the place lexicon, city prefix, extra weapon / target classes and
    entity stop-words from semantic settings. With no region keys this restores
    the Kharkiv defaults exactly."""
    s = s or {}
    weapons = dict(WEAPON_RES)
    for k, v in (s.get("incident_weapons_extra") or {}).items():
        weapons[str(k)] = re.compile(str(v), re.IGNORECASE)
    targets = dict(TARGET_RES)
    for k, v in (s.get("incident_targets_extra") or {}).items():
        targets[str(k)] = re.compile(str(v), re.IGNORECASE)
    events = dict(EVENT_RES)
    for k, v in (s.get("event_types_extra") or {}).items():
        events[str(k)] = re.compile(str(v), re.IGNORECASE)
    _REGION.clear()
    _REGION.update(
        events=events,
        places=list(s.get("incident_places") or DEFAULT_PLACES),
        city_prefixes=tuple(str(x).casefold() for x in (s.get("incident_city_prefixes") or ["харк"])),
        weapons=weapons,
        targets=targets,
        ent_stop=frozenset(ENTITY_STOP) | frozenset(str(x).casefold() for x in (s.get("entity_stop_extra") or [])),
    )


def _sentences(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text or "") if p.strip()]


def incident_lead(title: str, text: str, chars: int = 700, published_at: str | None = None) -> str:
    """Title + the first sentences of the report, without background recaps."""
    keep = []
    total = 0
    day = _kyiv_day(published_at)
    for i, sent in enumerate(_sentences(text)):
        if is_background(sent, i, day):
            # Recaps of earlier events come last; everything after is background too.
            break
        keep.append(sent)
        total += len(sent)
        if total >= chars:
            break
    return _norm(title) + ". " + _norm(" ".join(keep))


# Media credits name the outlet, not the place of the event: «передає “Бессарабія
# INFORM”» made the Odesa place lexicon pick up "бессараб" (a region stem), so a
# strike report on Odesa city looked like a strike in Bessarabia and the
# incident rule refused it as no_shared_place. Only the outlet name itself is
# removed; a real mention of the region («на Бессарабії») stays.
MEDIA_CREDIT_RE = re.compile(
    r"[«\"“„]?\s*\bбессарабі[яїює]\s+(?:inform|інформ|информ)\b\s*[»\"”“]?"
    r"|[«\"“„]?\s*\bbessarabia\s*inform\b\s*[»\"”“]?",
    re.IGNORECASE,
)


def strip_media_credits(text: str) -> str:
    return MEDIA_CREDIT_RE.sub(" ", text or "")


def incident_slots(title: str, text: str, places: list[str] | None = None,
                   published_at: str | None = None) -> dict:
    lead = strip_media_credits(incident_lead(title, text, published_at=published_at))
    low = lead.casefold().replace("'", "’")
    if not _REGION:
        configure_region()
    weapons = {k for k, rx in _REGION["weapons"].items() if rx.search(low)}
    if GENERIC_WEAPON_RE.search(low):
        weapons.add(GENERIC_WEAPON)
    targets = {k for k, rx in _REGION["targets"].items() if rx.search(low)}
    plc = set()
    lexicon = places or _REGION["places"]
    for stem_ in lexicon:
        if re.search(r"\b" + re.escape(stem_), low):
            plc.add(stem_)
    for m in VILLAGE_RE.finditer(lead):
        word = (m.group(1) or m.group(2) or "").casefold().replace("'", "’")
        if not word or word.startswith(_REGION["city_prefixes"]):
            continue
        known = next((st for st in lexicon if word.startswith(st)), None)
        plc.add(known or word[:6])
    times = set()
    for m in CLOCK_RE.finditer(lead):
        h, mi = int(m.group(1)), int(m.group(2))
        if h < 24 and mi < 60:
            times.add(h * 60 + mi)
    return {
        # The headline itself must be about a strike (not an outage or digest story).
        "attack": bool(ATTACK_RE.search(_norm(title).casefold())),
        "summary": bool(SUMMARY_RE.search(low)),
        # Non-strike local events (rabies case, ASF outbreak, …) named in the headline.
        "events": event_types(title),
        "event_roundup": bool(EVENT_ROUNDUP_RE.search(_norm(title).casefold())),
        # Police / court reports: crime type named in the headline.
        "crimes": crime_types(title),
        "crime_roundup": bool(CRIME_ROUNDUP_RE.search(_norm(title).casefold())),
        "weapons": weapons,
        "targets": targets,
        "places": plc,
        "times": times,
    }


# ---------------------------------------------------------------------------
# Event rule for local non-strike incidents (animal disease outbreaks and the
# quarantines that follow). Two outlets rarely share a headline, and often name
# the village in one and the hromada in the other, but both name the same set of
# places; a different outbreak is in a different village / hromada.
EVENT_TYPES = {
    "rabies": r"\bсказ(?:у|ом|і)?\b",
    "asf": r"\bачс\b|африканськ\w* чум",
    "bird_flu": r"пташин\w* грип|грип\w* птиц",
    "anthrax": r"сибірк|сибірськ\w* виразк",
    "botulism": r"ботулізм",
    "leptospirosis": r"лептоспіроз",
}
EVENT_RES = {k: re.compile(v, re.IGNORECASE) for k, v in EVENT_TYPES.items()}
# Statistics, campaigns and advice about the disease are not one outbreak.
EVENT_ROUNDUP_RE = re.compile(
    r"\d+\s+випадк|випадк(?:ів|и)\b|за (?:рік|тиждень|місяць|добу|\d{4})|вакцинац|щеплен|кампані|"
    r"статистик|як (?:захистит|вберегт|розпізнат)|що (?:треба|потрібно|варто) знати|симптом",
    re.IGNORECASE,
)


def event_types(title: str) -> set[str]:
    low = _norm(title).casefold()
    if not _REGION:
        configure_region()
    return {k for k, rx in _REGION.get("events", EVENT_RES).items() if rx.search(low)}


# ---------------------------------------------------------------------------
# Crime rule for police / court reports. Outlets rewrite the same press release
# with synonyms (цвинтар / кладовище, авто / машина, украв / викрав) and one may
# name only the oblast in its headline, so wording barely overlaps. What they do
# share are the case facts: the town in the lead and the exact amounts / seized
# sums / the date of the crime. Police digests list several cases in different
# towns, so the place sets differ, and their headlines are excluded.
CRIME_TYPES = {
    "theft": r"\bвкра|\bукра[вл]|викра[вдл]|обікра|крадіж|\bкрав\b|поцуп|\bкраде",
    "fraud": r"шахра|ошука|ошуку",
    "robbery": r"пограбув|грабіж|грабу|розбій|розбійн",
    "drugs": r"наркот|амфетамін|метадон|канабіс|марихуан",
    "bribe": r"хабар|неправомірн\w* вигод",
    "murder": r"\bвбив|\bубив|вбивств|убивств",
    "traffic": r"\bдтп\b|збив\w* (?:пішох|жінк|чолов|дитин|хлоп|дівч)|потрапи\w* в аварі",
}
CRIME_RES = {k: re.compile(v, re.IGNORECASE) for k, v in CRIME_TYPES.items()}
CRIME_ROUNDUP_RE = re.compile(
    r"за (?:добу|тиждень|місяць|рік|вихідні)|протягом (?:доби|тижня|місяця)|кільк(?:а|ох)\b|низк|"
    r"сері[яюї]\b|\d+\s+\w*(?:крадіж|злочин|шахра|випадк|фігурант|осіб|людей)|зведенн|дайджест|резонансн",
    re.IGNORECASE,
)


LEGAL_REF_RE = re.compile(
    r"(?:\bст\.|\bстатт\w*|\bч\.|\bчастин\w*|\bп\.|\bпункт\w*|\bкк\b|\bкупап\b)\s*(\d{1,4})",
    re.IGNORECASE,
)


def crime_types(title: str) -> set[str]:
    low = _norm(title).casefold()
    return {k for k, rx in CRIME_RES.items() if rx.search(low)}


def crime_facts(a: "Doc", b: "Doc", idf: "Idf", s: dict) -> list[str]:
    """Shared case facts: uncommon numbers (amounts, seized sums) and the date of
    the crime when it is not the publish day or the day before."""
    max_df = int(s["crime_max_num_df"])
    # Criminal-code article / part numbers (ч. 4 ст. 185) are shared by every case of a kind.
    legal = {m.group(1) for d in (a, b) for m in LEGAL_REF_RE.finditer(_norm(d.text))}
    facts = []
    for e in a.ents & b.ents:
        if not e.startswith("#"):
            continue
        v = e[1:]
        if v in legal:
            continue
        if re.fullmatch(r"(19|20)\d\d", v) or len(v.replace(".", "")) >= 6:
            continue
        if idf.df_ent.get(e, 0) > max_df:
            continue
        facts.append(e)
    day = _kyiv_day(a.published_at) or _kyiv_day(b.published_at)
    for d, mon in a.dates & b.dates:
        if day is None:
            continue
        try:
            from datetime import date

            cand = date(day.year, mon, d)
            if cand > day:
                cand = date(day.year - 1, mon, d)
        except ValueError:
            continue
        if (day - cand).days >= 2:
            facts.append(f"date:{d}.{mon}")
    return sorted(facts)


def crime_match(a: "Doc", b: "Doc", idf: "Idf", s: dict) -> tuple[bool, str]:
    """Same police / court case? Returns (match, reason or veto)."""
    sa, sb = a.slots, b.slots
    shared_types = sa.get("crimes", set()) & sb.get("crimes", set())
    if not shared_types:
        return False, "no_shared_crime"
    if sa.get("crime_roundup") or sb.get("crime_roundup") or sa["summary"] or sb["summary"]:
        return False, "roundup"
    shared_places = sa["places"] & sb["places"]
    if not shared_places:
        return False, "no_shared_place"
    if len(shared_places) / len(sa["places"] | sb["places"]) < float(s["crime_min_place_jaccard"]):
        return False, "place_mismatch"
    facts = crime_facts(a, b, idf, s)
    if len(facts) < int(s["crime_min_facts"]):
        return False, "few_facts"
    return True, sorted(shared_types)[0] + "+place+" + ",".join(facts[:4])


def event_match(a: dict, b: dict, s: dict) -> tuple[bool, str]:
    """Same local (non-strike) event? Returns (match, reason or veto)."""
    shared_types = a.get("events", set()) & b.get("events", set())
    if not shared_types:
        return False, "no_shared_event"
    if a.get("event_roundup") or b.get("event_roundup") or a["summary"] or b["summary"]:
        return False, "roundup"
    shared_places = a["places"] & b["places"]
    if not shared_places:
        return False, "no_shared_place"
    if len(shared_places) / len(a["places"] | b["places"]) < float(s["event_min_place_jaccard"]):
        return False, "place_mismatch"
    return True, sorted(shared_types)[0] + "+place"


def incident_match(a: dict, b: dict, s: dict, emb: float | None = None) -> tuple[bool, str]:
    """Same strike? Returns (match, reason or veto)."""
    if not (a["attack"] and b["attack"]):
        return False, "not_attack"
    if a["summary"] or b["summary"]:
        return False, "summary"
    shared_places = a["places"] & b["places"]
    # Neither report names a district / town: both are about the regional centre
    # (or its suburb) itself. There is no sub-place that could conflict, so the
    # pair is located well enough when both reports name the same kind of damage
    # (checked below); without that support it stays unmatched.
    centre_only = not a["places"] and not b["places"]
    if not shared_places and not centre_only:
        return False, "no_shared_place"
    # The two reports must be about the same set of places (a multi-district round-up
    # is not the same story as one strike it mentions).
    if not centre_only and len(shared_places) / len(a["places"] | b["places"]) < float(s["incident_min_place_jaccard"]):
        return False, "place_mismatch"
    spec_a = a["weapons"] - {GENERIC_WEAPON}
    spec_b = b["weapons"] - {GENERIC_WEAPON}
    if spec_a and spec_b and not (spec_a & spec_b):
        return False, "weapon_conflict"
    if a["targets"] and b["targets"] and not (a["targets"] & b["targets"]):
        return False, "target_conflict"
    tol = float(s["incident_time_tolerance_min"])
    if a["times"] and b["times"]:
        gap = min(abs(x - y) for x in a["times"] for y in b["times"])
        if gap > tol:
            return False, "time_conflict"
        time_ok = True
    else:
        time_ok = False
    support = []
    if spec_a & spec_b:
        support.append("weapon")
    max_t = int(s["incident_max_targets"])
    if (a["targets"] & b["targets"]) and len(a["targets"]) <= max_t and len(b["targets"]) <= max_t:
        support.append("target")
    if time_ok:
        support.append("time")
    if centre_only:
        # No named place at all: only the same damage counts as support (a shared
        # weapon or clock time is common to unrelated strikes on the same city).
        if "target" not in support:
            return False, "no_shared_place"
        # Without a named place the rule is weaker, so it needs a closer text match:
        # on the survey sample the false pairs (booking rules / insurance explainers
        # that merely use "вдарили", "прильотів") sat at 0.85-0.90, real leaked
        # duplicates at >= 0.905.
        if emb is not None and emb < float(s["incident_centre_emb_min"]):
            return False, "centre_low_similarity"
        return True, "+".join(["centre"] + support)
    if not support:
        # Shared places alone are not enough: round-ups of a day's strikes share them too.
        return False, "no_support"
    if len(shared_places) >= 2:
        support.append("places")
    return True, "+".join(["place"] + support)


def stem(word: str) -> str:
    w = word.casefold().replace("’", "")
    return w[:5] if len(w) > 5 else w


def content_stems(text: str) -> list[str]:
    out = []
    for m in WORD_RE.finditer(_norm(text)):
        w = m.group(0).casefold()
        if len(w) < 4 or w in STOPWORDS:
            continue
        out.append(stem(w))
    return out


def extract_dates(text: str) -> set[tuple[int, int]]:
    out = set()
    for m in DATE_RE.finditer(_norm(text)):
        day = int(m.group(1))
        if 1 <= day <= 31:
            out.add((day, MONTHS[m.group(2).casefold()]))
    return out


def extract_entities(title: str, text: str) -> set[str]:
    """Distinctive features: names/acronyms (stemmed, not sentence-initial) and numbers."""
    feats: set[str] = set()
    body = _norm(title) + ".\n" + _norm(text)
    no_dates = DATE_RE.sub(" ", body)
    for m in NUM_RE.finditer(no_dates):
        raw = re.sub(r"[ \u00a0]", "", m.group(1)).replace(",", ".")
        if raw.endswith(".0"):
            raw = raw[:-2]
        # Single digits are too generic to identify an event.
        if len(raw) < 2:
            continue
        feats.add("#" + raw)
    for m in CAP_RE.finditer(no_dates):
        start = m.start()
        prefix = no_dates[max(0, start - 3):start]
        # "ім. Шевченка", "вул. Сумська", "м. Харків": the dot ends an abbreviation, not a sentence.
        abbr = bool(ABBR_PREFIX_RE.search(no_dates[max(0, start - 8):start]))
        # Skip sentence-initial capitals (ordinary words).
        if not abbr and (start == 0 or re.search(r"[.!?…:\n«\"“—–-]\s*$", prefix)):
            if not m.group(1).isupper():
                continue
        token = m.group(1)
        st = token.casefold() if token.isupper() else stem(token)
        if not _REGION:
            configure_region()
        if st in _REGION["ent_stop"] or token.casefold() in STOPWORDS:
            continue
        feats.add("@" + st)
    return feats


@dataclass
class Doc:
    key: object
    title: str
    text: str
    published_at: str | None
    source: str = ""
    stems: Counter = field(default_factory=Counter)
    ents: set = field(default_factory=set)
    dates: set = field(default_factory=set)  # dates in the title + report (no recaps)
    all_dates: set = field(default_factory=set)  # dates anywhere in the story
    slots: dict = field(default_factory=dict)
    lead: set = field(default_factory=set)  # content stems of title + first LEAD_CHARS of the text
    recaps: list = field(default_factory=list)  # sentences opening with «Раніше …»
    emb: object = None
    temb: object = None  # headline embedding, computed lazily by the same-story rule


LEAD_CHARS = 400


def make_doc(key, title: str, text: str, published_at: str | None, source: str = "") -> Doc:
    body = clean_text(text)
    doc = Doc(key=key, title=title or "", text=body, published_at=published_at, source=source or "")
    # Title weighted twice in the bag of words.
    doc.stems = Counter(content_stems(doc.title) * 2 + content_stems(body))
    doc.ents = extract_entities(doc.title, body)
    # Dates of the report itself: a recap of yesterday's strikes must not make a
    # same-day report look like a different day's story (date veto).
    doc.dates = extract_dates(doc.title + "\n" + report_body(body, published_at))
    doc.all_dates = extract_dates(doc.title + "\n" + body)
    doc.slots = incident_slots(doc.title, body, published_at=published_at)
    doc.lead = set(content_stems(doc.title)) | set(content_stems(body[:LEAD_CHARS]))
    doc.recaps = [x for x in _sentences(body) if RECAP_SENT_RE.match(x)]
    return doc


class Idf:
    def __init__(self, docs: list[Doc]):
        self.n = max(1, len(docs))
        self.df_stem: Counter = Counter()
        self.df_ent: Counter = Counter()
        for d in docs:
            self.df_stem.update(set(d.stems))
            self.df_ent.update(d.ents)

    def stem_idf(self, s: str) -> float:
        return math.log((self.n + 1) / (self.df_stem.get(s, 0) + 1)) + 1.0

    def ent_idf(self, e: str) -> float:
        return math.log((self.n + 1) / (self.df_ent.get(e, 0) + 1)) + 1.0


def tfidf_cos(a: Doc, b: Doc, idf: Idf) -> float:
    if not a.stems or not b.stems:
        return 0.0
    va = {s: (1 + math.log(c)) * idf.stem_idf(s) for s, c in a.stems.items()}
    vb = {s: (1 + math.log(c)) * idf.stem_idf(s) for s, c in b.stems.items()}
    dot = sum(v * vb[s] for s, v in va.items() if s in vb)
    na = math.sqrt(sum(v * v for v in va.values()))
    nb = math.sqrt(sum(v * v for v in vb.values()))
    return dot / (na * nb) if na and nb else 0.0


def ent_overlap(a: Doc, b: Doc, idf: Idf, min_idf: float) -> tuple[float, list[str]]:
    """IDF-weighted containment of distinctive features in the smaller set."""
    fa = {e for e in a.ents if idf.ent_idf(e) >= min_idf}
    fb = {e for e in b.ents if idf.ent_idf(e) >= min_idf}
    if not fa or not fb:
        return 0.0, []
    shared = fa & fb
    wa = sum(idf.ent_idf(e) for e in fa)
    wb = sum(idf.ent_idf(e) for e in fb)
    ws = sum(idf.ent_idf(e) for e in shared)
    # Cap the denominator so a long feature list does not dilute a few strong hits.
    denom = min(wa, wb, 8 * min_idf * 2)
    return min(1.0, ws / denom) if denom else 0.0, sorted(shared, key=lambda e: -idf.ent_idf(e))


def anchors(a: Doc, b: Doc, idf: Idf, max_df: int) -> list[str]:
    """Shared rare features (df <= max_df): event-specific names and numbers.

    Years and long numbers (phones, hotlines, IDs) are ignored.
    """
    out = []
    for e in a.ents & b.ents:
        if idf.df_ent.get(e, 0) > max_df:
            continue
        if e.startswith("#"):
            v = e[1:]
            digits = v.replace(".", "")
            if re.fullmatch(r"(19|20)\d\d", v) or len(digits) >= 6:
                continue
        out.append(e)
    return sorted(out)


def _strong_numbers(anch: list[str]) -> list[str]:
    return [e for e in anch if e.startswith("#") and len(e[1:].replace(".", "")) >= 3]


def _hours_between(a: str | None, b: str | None) -> float | None:
    try:
        da = datetime.fromisoformat(str(a).replace("Z", "").replace("T", " ")[:19])
        db = datetime.fromisoformat(str(b).replace("Z", "").replace("T", " ")[:19])
    except Exception:
        return None
    return abs((da - db).total_seconds()) / 3600.0


DEFAULTS = {
    "enabled": False,
    "model_repo": "Xenova/multilingual-e5-small",
    "model_file": "onnx/model_quantized.onnx",
    "model_revision": "761b726dd34fb83930e26aab4e9ac3899aa1fa78",
    "model_cache_dir": "data/models",
    "text_chars": 800,
    "max_tokens": 256,
    "threads": 0,  # 0 = onnxruntime default (all cores)
    "lookback_hours": 48,
    "max_hours_apart": 20,
    "emb_min": 0.86,
    "emb_strong": 0.955,
    "kw_min_for_strong": 0.33,
    "score_threshold": 0.62,
    "w_emb": 0.40,
    "w_kw": 0.35,
    "w_ent": 0.25,
    "ent_min_idf": 2.0,
    "date_veto": True,
    # Off unless a region enables it: a date that both stories name, far from either
    # publish day (the crash date in a court report), is not evidence of different days.
    "date_shared_ok": False,
    "date_shared_recent_days": 2,
    # Rewrites by the same outlet are follow-ups/updates or daily series, not cross-source copies.
    "skip_same_source": True,
    # Anchor rule: moderate embedding + shared rare facts (numbers/names) within a short window.
    "anchor_emb_min": 0.86,
    "anchor_kw_min": 0.20,
    "anchor_max_hours": 12,
    "anchor_max_df": 3,
    "anchor_kw_for_names_only": 0.45,
    # Incident rule: short attack reports of the same strike (place + weapon/target/time).
    "incident_enabled": True,
    "incident_emb_min": 0.85,
    # Minimum text similarity for the incident rule when neither strike report
    # names a district / town (centre_only match).
    "incident_centre_emb_min": 0.90,
    "incident_max_hours": 3,
    "incident_time_tolerance_min": 30,
    "incident_min_place_jaccard": 0.5,
    # A report listing more damaged target types than this is a round-up; its targets
    # do not count as evidence of the same strike.
    "incident_max_targets": 3,
    # Event rule: local non-strike incidents of the same type (EVENT_TYPES, in both
    # headlines; extended by event_types_extra) about the same set of places.
    "event_enabled": True,
    "event_emb_min": 0.88,
    "event_max_hours": 18,
    "event_min_place_jaccard": 0.5,
    # Crime rule: the same crime type (CRIME_TYPES) in both headlines (no digests),
    # the same set of places in the leads, and >= crime_min_facts shared case facts
    # (numbers seen in <= crime_max_num_df stories, or the date of the crime).
    "crime_enabled": True,
    "crime_emb_min": 0.90,
    "crime_max_hours": 18,
    "crime_min_place_jaccard": 0.5,
    "crime_min_facts": 2,
    "crime_max_num_df": 10,
    # Lead rule (paraphrases of one source post by different outlets): very close
    # embeddings + the same distinctive title/lead words (place + object + occasion, e.g.
    # "сад Шевченка" + "ялинка" + "новорічні декорації"), a few hours apart, no conflicting
    # explicit numbers or dates.
    "lead_enabled": True,
    "lead_emb_min": 0.92,
    "lead_kw_min": 0.55,
    "lead_max_hours": 12,
    "lead_min_shared": 3,
    "lead_min_idf": 2.0,
    "lead_min_overlap": 0.40,
    # Recap rule: the later story retells the earlier one in a "Раніше …" sentence that
    # names >= recap_min_shared of the earlier story's people / places
    # and repeats a distinctive fact word of it.
    "recap_enabled": True,
    "recap_emb_min": 0.90,
    "recap_max_hours": 6,
    "recap_min_shared": 3,
    "recap_fact_min_idf": 4.0,
    "recap_kw_min": 0.25,
    # Same-story rule (topic_story_match): general backstop for one story told twice by
    # different outlets / channels within a day. Off unless a region enables it.
    "topic_enabled": False,
    "topic_max_hours": 24,
    "topic_emb_min": 0.92,
    "topic_kw_min": 0.28,
    "topic_title_emb": 0.93,
    "topic_names_max_hours": 12,
    "topic_rare_df": 6,
    "topic_min_shared": 2,
    "topic_min_jaccard": 0.33,
    "topic_summary_max_hours": 4,
    # Recurring subjects (outages, weather, prices): a new story a day later is a new event.
    "topic_recurring_max_hours": 6,
    # Operational bulletin («Оперативна інформація по … району станом на …») already published,
    # then a single-incident story of the same village + target + strike date/time. Off unless enabled.
    "bulletin_enabled": False,
    "bulletin_max_hours": 12,
    "bulletin_emb_min": 0.88,
    "bulletin_time_tolerance_min": 30,
    # A daily rescue-service summary («рятувальники здійснили 22 оперативні виїзди …») and another
    # text built on the same summary: the same total of trips, both naming ДСНС / рятувальники. Off unless enabled.
    "dsns_summary_enabled": False,
    "dsns_summary_max_hours": 12,
    "dsns_summary_emb_min": 0.85,
    # Cross-feed rule (stories of the two feeds that go to one site; the peer feed's stories carry
    # a "peer:" source). A rewrite of the same event is rarely as close as the in-feed thresholds
    # (headline and wording differ) and may come many hours later, so it needs: close meaning,
    # shared words, and mostly the same names/numbers, within cross_max_hours. Off unless a region
    # enables it (Kharkiv and Odesa feed pairs only).
    "cross_enabled": False,
    "cross_max_hours": 36,
    "cross_emb_min": 0.90,
    "cross_kw_min": 0.30,
    "cross_ent_min": 0.50,
    "victim_sig_enabled": False,
    "victim_sig_max_hours": 12,
    "victim_sig_emb_min": 0.90,
    # Late same-event rule (late_entity_match): a non-breaking story (community event,
    # announcement, official meeting) republished by another outlet / channel 1-4 days later.
    # Beyond max_hours_apart, up to late_max_hours: very close meaning, shared words and
    # >= late_min_shared shared rare names/numbers that make up >= late_min_jaccard of the
    # union of both stories' rare facts. Strike / casualty / outage / weather / digest stories
    # recur daily as different events and never use this rule. Off unless a region enables it.
    "late_enabled": False,
    "late_max_hours": 108,
    "late_emb_min": 0.945,
    "late_kw_min": 0.40,
    "late_rare_df": 6,
    "late_min_shared": 3,
    "late_min_jaccard": 0.25,
}


def settings(cfg: dict | None) -> dict:
    out = dict(DEFAULTS)
    out.update((cfg or {}))
    return out


class Embedder:
    """multilingual-e5-small (quantized ONNX) with mean pooling, lazily loaded."""

    def __init__(self, s: dict, root: str | os.PathLike | None = None):
        self.s = s
        self.root = str(root or ".")
        self._sess = None
        self._tok = None
        self.load_seconds = 0.0

    def _load(self):
        if self._sess is not None:
            return
        t0 = time.monotonic()
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        cache = self.s["model_cache_dir"]
        if not os.path.isabs(cache):
            cache = os.path.join(self.root, cache)
        kw = {"cache_dir": cache, "revision": self.s.get("model_revision") or None}
        try:
            mp = hf_hub_download(self.s["model_repo"], self.s["model_file"], **kw)
            tp = hf_hub_download(self.s["model_repo"], "tokenizer.json", **kw)
        except Exception:
            # Offline: fall back to whatever is cached.
            mp = hf_hub_download(self.s["model_repo"], self.s["model_file"], local_files_only=True, **kw)
            tp = hf_hub_download(self.s["model_repo"], "tokenizer.json", local_files_only=True, **kw)
        tok = Tokenizer.from_file(tp)
        tok.enable_truncation(int(self.s["max_tokens"]))
        tok.enable_padding()
        so = ort.SessionOptions()
        if int(self.s.get("threads") or 0) > 0:
            so.intra_op_num_threads = int(self.s["threads"])
        so.log_severity_level = 3
        self._sess = ort.InferenceSession(mp, so, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._sess.get_inputs()}
        self._tok = tok
        self.load_seconds = time.monotonic() - t0

    def embed(self, texts: list[str], batch: int = 16):
        import numpy as np

        self._load()
        out = []
        for i in range(0, len(texts), batch):
            enc = self._tok.encode_batch(["query: " + t for t in texts[i : i + batch]])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            hidden = self._sess.run(None, feed)[0]
            v = (hidden * mask[..., None]).sum(1) / mask.sum(1, keepdims=True)
            v = v / np.linalg.norm(v, axis=1, keepdims=True)
            out.extend(v.astype("float32"))
        return out


def embed_input(doc: Doc, chars: int) -> str:
    return (doc.title + ". " + doc.text.replace("\n", " ")[:chars]).strip()


def _date_conflict(a: Doc, b: Doc) -> bool:
    """Both stories name explicit calendar dates and they are disjoint.

    Dates in the report itself win: a same-day strike report that recaps
    yesterday's attacks is not a different day's story. Only when neither story
    names a date of its own are the dates anywhere in the text compared."""
    if a.dates or b.dates:
        return bool(a.dates and b.dates and not (a.dates & b.dates))
    return bool(a.all_dates and b.all_dates and not (a.all_dates & b.all_dates))


def _shares_background_date(a: Doc, b: Doc, recent_days: int) -> bool:
    """Both texts name the same date anywhere (a recap sentence included) and that date is
    not a recent one: the day of the accident in two reports of its verdict months later.
    Dates within recent_days of either publish day are excluded, so the day-by-day series
    («13 грудня» vs «14 грудня», where one recaps the other) keep the veto."""
    shared = a.all_dates & b.all_dates
    if not shared:
        return False
    days = [d for d in (_kyiv_day(a.published_at), _kyiv_day(b.published_at)) if d is not None]
    if not days:
        return False
    for day, mon in shared:
        recent = False
        for ref in days:
            for year in (ref.year - 1, ref.year, ref.year + 1):
                try:
                    delta = abs((date(year, mon, day) - ref).days)
                except ValueError:
                    continue
                if delta <= recent_days:
                    recent = True
        if not recent:
            return True
    return False


def is_cross_pair(a: Doc, b: Doc) -> bool:
    """One story is from the peer feed (cross_dedup), the other from this feed."""
    pa, pb = (a.source or "").startswith("peer:"), (b.source or "").startswith("peer:")
    return pa != pb


def cross_match(a: Doc, b: Doc, s: dict, emb: float, kw: float, ent: float, hours: float | None) -> str:
    """The same event published by both feeds of one site (see DEFAULTS cross_*)."""
    if not s.get("cross_enabled") or hours is None or hours > float(s["cross_max_hours"]):
        return ""
    if emb < float(s["cross_emb_min"]) or kw < float(s["cross_kw_min"]) or ent < float(s["cross_ent_min"]):
        return ""
    ta, tb = a.title or "", b.title or ""
    if TOPIC_TEMPLATE_RE.search(ta) and TOPIC_TEMPLATE_RE.search(tb):
        return ""
    na, nb = _title_numbers(ta), _title_numbers(tb)
    if na and nb and not (na & nb):
        return ""
    pa, pb = _title_places(ta), _title_places(tb)
    if pa and pb and not (pa & pb):
        return ""
    sum_a, sum_b = bool(TOPIC_SUMMARY_TITLE_RE.search(ta)), bool(TOPIC_SUMMARY_TITLE_RE.search(tb))
    if sum_a != sum_b or (sum_a and hours > float(s["topic_summary_max_hours"])):
        return ""
    if (TOPIC_RECURRING_RE.search(ta) or TOPIC_RECURRING_RE.search(tb)) and hours > float(s["topic_recurring_max_hours"]):
        return ""
    return f"cross:emb={emb:.3f};kw={kw:.2f};ent={ent:.2f}"


# Same-outlet follow-up: an outlet posts an update on one incident (official's statement,
# then its correspondent's report) and ends both with the same "Нагадаємо, …" sentence
# pointing at its earlier story. The same-source veto would let both through.
FOLLOWUP_SENT_RE = re.compile(r"^\s*[«\"]?(?:Нагадаємо|Нагадуємо|Як\s+повідомлял|Раніше)\b", re.IGNORECASE)


def _followup_sents(text: str) -> set[str]:
    out = set()
    for sent in re.split(r"(?<=[.!?…])\s+", text or ""):
        if FOLLOWUP_SENT_RE.match(sent):
            norm = re.sub(r"\W+", " ", sent).strip().casefold()
            if len(norm) >= 40:
                out.add(norm)
    return out


def same_source_followup(a: "Doc", b: "Doc", s: dict, hours: float | None) -> bool:
    if hours is None or hours > float(s.get("followup_max_hours", 6)):
        return False
    if a.emb is None or b.emb is None or float((a.emb * b.emb).sum()) < float(s.get("followup_emb_min", 0.90)):
        return False
    return bool(_followup_sents(a.text) & _followup_sents(b.text))


# Same strike, same victims: a later report from the other feed of the site (cross pair) tells the
# same attack in other words, so cross_match misses it on words/entities. Signature: both stories
# name the same Kharkiv city district and the same victim age ("10-річна" / "десятирічна"), both are
# strike reports, within victim_sig_max_hours, emb >= victim_sig_emb_min. Daily digests and regional
# round-ups (several places / "область") are excluded so they are not merged into one incident.
VICTIM_DISTRICT_RE = re.compile(
    r"\b(київськ|шевченківськ|салтівськ|немишлянськ|слобідськ|основ['’ʼ]?янськ|холодногірськ|індустріальн|новобаварськ)\w*\s+район",
    re.IGNORECASE,
)
VICTIM_AGE_RE = re.compile(r"\b(\d{1,2})\s*[-–]?\s*річн", re.IGNORECASE)
VICTIM_WORD_AGES = {"десятирічн": "10", "однорічн": "1", "дворічн": "2", "трирічн": "3", "чотирирічн": "4",
                    "п’ятирічн": "5", "п'ятирічн": "5", "шестирічн": "6", "семирічн": "7", "восьмирічн": "8",
                    "дев’ятирічн": "9", "дев'ятирічн": "9"}
VICTIM_ROUNDUP_TITLE_RE = re.compile(
    r"^\s*(?:харків|харківщина|дніпро|дніпропетровщина|одеса|одещина)\s+\d{1,2}\s+\w+\s*:|\bобласт\w*\s*:|\b(?:троє|четверо|п[’'ʼ]ятеро|шестеро|семеро)\s+постраждал|"
    r"головне за|підсумк|дайджест|за добу",
    re.IGNORECASE,
)


def _victim_ages(text: str) -> set[str]:
    low = (text or "").casefold()
    out = {m.group(1).lstrip("0") for m in VICTIM_AGE_RE.finditer(low)}
    for w, n in VICTIM_WORD_AGES.items():
        if w in low:
            out.add(n)
    return out


_VICTIM_DISTRICT_CACHE: dict[tuple, re.Pattern] = {}


def _victim_district_re(stems) -> re.Pattern:
    """District regex: the Kharkiv default, or the config list victim_districts (stems)."""
    if not stems:
        return VICTIM_DISTRICT_RE
    key = tuple(stems)
    if key not in _VICTIM_DISTRICT_CACHE:
        alt = "|".join(re.escape(str(x)).replace("’", "['’ʼ]") for x in stems)
        _VICTIM_DISTRICT_CACHE[key] = re.compile(r"\b(" + alt + r")\w*\s+район", re.IGNORECASE)
    return _VICTIM_DISTRICT_CACHE[key]


def _victim_districts(text: str, stems=None) -> set[str]:
    return {m.group(1).casefold()[:6] for m in _victim_district_re(stems).finditer(text or "")}


def victim_signature_match(a: "Doc", b: "Doc", s: dict, emb: float, hours: float | None) -> str:
    if not s.get("victim_sig_enabled") or not is_cross_pair(a, b):
        return ""
    if hours is None or hours > float(s.get("victim_sig_max_hours", 12)):
        return ""
    if emb < float(s.get("victim_sig_emb_min", 0.90)):
        return ""
    if not (a.slots.get("attack") and b.slots.get("attack")):
        return ""
    for d in (a, b):
        if VICTIM_ROUNDUP_TITLE_RE.search(d.title or "") or d.slots.get("summary"):
            return ""
        if len(d.slots.get("places") or ()) >= 3:
            return ""
    ta = (a.title or "") + "\n" + (a.text or "")
    tb = (b.title or "") + "\n" + (b.text or "")
    ages = _victim_ages(ta) & _victim_ages(tb)
    stems = s.get("victim_districts") or None
    dist = _victim_districts(ta, stems) & _victim_districts(tb, stems)
    if not ages or not dist:
        return ""
    return "victim_sig:" + ",".join(sorted(dist)) + "+" + ",".join(sorted(ages)) + "r"


# Late same-event rule: stories whose events recur (strikes, casualties, fires, outages,
# weather, daily digests, front-line reports) are excluded; only non-breaking stories qualify.
LATE_RECURRING_RE = re.compile(
    r"обстріл|удар|вдарил|атак|атакув|шахед|дрон|безпілот|ракет|\bкаб|бомб|вибух|прильот|влучан|"
    r"поране|поранен|загин|загиб|постражд|пожеж|евакуа|фронт|напрямк|бойов|зсу\b|сили оборони|"
    r"відключен|вимкнен|знеструм|графік|гпв|гав\b|електропостач|блекаут|погод|прогноз|"
    r"синоптик|ожелед|снігопад|мороз|\bсніг|підсумк|головне за|головні новини|за добу|за ніч|хроніка|"
    r"оперативна інформація|станом на|тривог|радіаційн|курс валют|вакансі",
    re.IGNORECASE,
)


def _late_rare(doc_ents: set[str], idf: Idf, max_df: int) -> set[str]:
    out = set()
    for e in doc_ents:
        if idf.df_ent.get(e, 0) > max_df:
            continue
        if e.startswith("#"):
            v = e[1:]
            digits = v.replace(".", "")
            if re.fullmatch(r"(19|20)\d\d", v) or len(digits) >= 6 or len(digits) < 2:
                continue
        out.add(e)
    return out


def late_entity_match(a: Doc, b: Doc, idf: Idf, s: dict, emb: float, kw: float, hours: float | None) -> str:
    """Same non-breaking story republished 1-4 days later by another source (see DEFAULTS late_*)."""
    if not s.get("late_enabled") or hours is None:
        return ""
    if hours <= float(s["max_hours_apart"]) or hours > float(s["late_max_hours"]):
        return ""
    if emb < float(s["late_emb_min"]) or kw < float(s["late_kw_min"]):
        return ""
    for d in (a, b):
        if LATE_RECURRING_RE.search(_norm(d.title or "")):
            return ""
        if TOPIC_SUMMARY_TITLE_RE.search(d.title or "") or TOPIC_TEMPLATE_RE.search(d.title or ""):
            return ""
    ta, tb = a.title or "", b.title or ""
    na, nb = _title_numbers(ta), _title_numbers(tb)
    if na and nb and not (na & nb):
        return ""
    max_df = int(s["late_rare_df"])
    ra, rb = _late_rare(a.ents, idf, max_df), _late_rare(b.ents, idf, max_df)
    shared = ra & rb
    union = ra | rb
    if len(shared) < int(s["late_min_shared"]) or not union:
        return ""
    if len(shared) / len(union) < float(s["late_min_jaccard"]):
        return ""
    return "late:" + ",".join(sorted(shared)[:5])


def score_pair(a: Doc, b: Doc, idf: Idf, s: dict, story_idf: "Idf | None" = None, title_vec=None) -> dict:
    emb = float((a.emb * b.emb).sum()) if a.emb is not None and b.emb is not None else 0.0
    kw = tfidf_cos(a, b, idf)
    ent, shared = ent_overlap(a, b, idf, float(s["ent_min_idf"]))
    hours = _hours_between(a.published_at, b.published_at)
    veto = ""
    if s.get("skip_same_source") and a.source and a.source == b.source:
        veto = "same_source"
        if s.get("same_source_followup", True) and same_source_followup(a, b, s, hours):
            return {
                "emb": round(emb, 4), "kw": round(kw, 4), "ent": round(ent, 4), "score": 1.0,
                "shared": shared[:8], "anchors": [], "hours": None if hours is None else round(hours, 2),
                "veto": "", "duplicate": True, "rule": "same_source_followup",
            }
        # Option same_source_story (Dnipro primary, 16.12.2026): one channel tells one event twice
        # within a few hours in other words (police «ліквідували чоловіка…» / «ліквідували стрільця…»).
        if (s.get("same_source_story") and s.get("topic_enabled") and hours is not None
                and hours <= float(s.get("same_source_story_max_hours", 6))):
            rule = topic_story_match(a, b, story_idf or idf, s, emb, kw, hours, title_vec)
            if not rule and emb >= float(s["topic_emb_min"]) and title_vec is not None \
                    and not _weather_dates_differ(a, b):
                va, vb = title_vec(a), title_vec(b)
                if va is not None and vb is not None and float((va * vb).sum()) >= float(s.get("same_source_story_title_emb", 0.93)) \
                        and not (TOPIC_TEMPLATE_RE.search(a.title or "") and TOPIC_TEMPLATE_RE.search(b.title or "")):
                    na_, nb_ = _title_numbers(a.title or ""), _title_numbers(b.title or "")
                    if not (na_ and nb_ and not (na_ & nb_)):
                        rule = f"samestory:title={float((va * vb).sum()):.3f}"
            if rule:
                return {
                    "emb": round(emb, 4), "kw": round(kw, 4), "ent": round(ent, 4), "score": 1.0,
                    "shared": shared[:8], "anchors": [], "hours": round(hours, 2),
                    "veto": "", "duplicate": True, "rule": "same_source_" + rule,
                }
    elif s.get("date_veto") and _date_conflict(a, b) and not (
        s.get("date_shared_ok") and _shares_background_date(a, b, int(s["date_shared_recent_days"]))
    ):
        veto = "date_conflict"
    elif hours is not None and hours > float(s["max_hours_apart"]):
        veto = "too_far_apart"
    elif s.get("digest_title_re") and (
        re.search(s["digest_title_re"], _norm(a.title), re.I) or re.search(s["digest_title_re"], _norm(b.title), re.I)
    ):
        # Daily round-ups ("Одеса сьогодні, 27 листопада: …") overlap many single stories.
        veto = "digest"
    lo = float(s["emb_min"])
    emb_n = max(0.0, min(1.0, (emb - lo) / (1.0 - lo)))
    score = float(s["w_emb"]) * emb_n + float(s["w_kw"]) * kw + float(s["w_ent"]) * ent
    anch = anchors(a, b, idf, int(s["anchor_max_df"]))
    strong_nums = _strong_numbers(anch)
    num_anch = [e for e in anch if e.startswith("#")]
    rule = ""
    if veto in ("", "too_far_apart") and s.get("cross_enabled") and is_cross_pair(a, b):
        rule = cross_match(a, b, s, emb, kw, ent, hours)
        if rule:
            veto = ""
    if not rule and veto in ("", "too_far_apart"):
        rule = victim_signature_match(a, b, s, emb, hours)
        if rule:
            veto = ""
    if not rule and veto in ("", "too_far_apart"):
        # Same strike, same district, same injured / injured-children figures across the two
        # feeds of one site, also when one side is a daily police round-up (casualty_sig.py).
        from newsfeed.casualty_sig import casualty_signature_match
        rule = casualty_signature_match(a, b, s, emb, hours)
        if rule:
            veto = ""
    if not rule and veto == "too_far_apart" and s.get("topic_enabled") and hours is not None and hours <= float(s["topic_max_hours"]):
        # Only the same-story rule reaches beyond max_hours_apart.
        rule = topic_story_match(a, b, story_idf or idf, s, emb, kw, hours, title_vec)
        if rule:
            veto = ""
    if not rule and veto in ("", "too_far_apart") and s.get("late_enabled"):
        rule = late_entity_match(a, b, story_idf or idf, s, emb, kw, hours)
        if rule:
            veto = ""
    if not veto and not rule:
        if emb >= float(s["emb_strong"]) and kw >= float(s["kw_min_for_strong"]):
            rule = "strong_embedding"
        elif emb >= lo and score >= float(s["score_threshold"]):
            rule = "combined"
        elif (
            emb >= float(s["anchor_emb_min"])
            and kw >= float(s["anchor_kw_min"])
            and hours is not None
            and hours <= float(s["anchor_max_hours"])
            and (
                strong_nums
                or (len(anch) >= 2 and num_anch)
                or (len(anch) >= 2 and kw >= float(s["anchor_kw_for_names_only"]))
            )
        ):
            rule = "anchor"
        elif (
            s.get("incident_enabled")
            and emb >= float(s["incident_emb_min"])
            and hours is not None
            and hours <= float(s["incident_max_hours"])
        ):
            ok, why = incident_match(a.slots, b.slots, s, emb)
            if ok:
                rule = "incident:" + why
        if (
            not rule
            and s.get("event_enabled")
            and emb >= float(s["event_emb_min"])
            and hours is not None
            and hours <= float(s["event_max_hours"])
        ):
            ok, why = event_match(a.slots, b.slots, s)
            if ok:
                rule = "event:" + why
        if (
            not rule
            and s.get("crime_enabled")
            and emb >= float(s["crime_emb_min"])
            and hours is not None
            and hours <= float(s["crime_max_hours"])
        ):
            ok, why = crime_match(a, b, idf, s)
            if ok:
                rule = "crime:" + why
        if not rule:
            rule = lead_match(a, b, idf, s, emb, kw, hours)
        if not rule:
            rule = recap_match(a, b, idf, s, emb, kw, hours)
        if not rule:
            rule = topic_match(a, b, hours, s)
        if not rule and s.get("topic_enabled"):
            rule = topic_story_match(a, b, story_idf or idf, s, emb, kw, hours, title_vec)
        if not rule and s.get("bulletin_enabled"):
            rule = bulletin_match(a, b, s, emb, hours)
        if not rule and s.get("dsns_summary_enabled"):
            rule = dsns_summary_match(a, b, s, emb, hours)
    return {
        "emb": round(emb, 4),
        "kw": round(kw, 4),
        "ent": round(ent, 4),
        "score": round(score, 4),
        "shared": shared[:8],
        "anchors": anch[:8],
        "hours": None if hours is None else round(hours, 2),
        "veto": veto,
        "duplicate": bool(rule),
        "rule": rule,
    }


# ---------------------------------------------------------------------------
# Recap rule: a later story from another outlet that retells an earlier story in a
# sentence opening with "Раніше …" (e.g. a regional round-up: "Раніше голова
# Малоданилівської громади Олександр Гололобов повідомляв, що рух між Малою
# Данилівкою та Дергачами був паралізований"). Headlines and wording differ, so the
# similarity rules miss it, but the recap sentence names the same people / places as
# the earlier story. Only the later story's recap counts, and its names must also be
# in the earlier story.
# Region / country names that a recap sentence shares with many unrelated stories.
RECAP_GENERIC_ENTS = {
    "@харко", "@харкі", "@украї", "@одес", "@одесь", "@дніпр", "@львів", "@льво",
    "@польщ", "@польс",
}

RECAP_SENT_RE = re.compile(r"^\s*[«\"]?Раніше\b", re.IGNORECASE)


# Words of attribution / region that say nothing about what the earlier story reported.
RECAP_STOP_STEMS = {
    "раніш", "повід", "повідо", "повідо", "інфор", "заявл", "заяви", "писал", "писав", "зазнач",
    "нагал", "нагад", "розпо", "уточн", "повідо", "харкі", "харко", "облас", "украї",
}
# Corrections / denials ("пожежа не підтвердилась", "спростували") are news of their own.
RECAP_CORRECTION_RE = re.compile(
    r"не\s+підтверд|спростув|не\s+відповіда\w*\s+дійсност|виявил\w*\s+(?:\w+\s+)?(?:фейк|неправд|хибн)",
    re.IGNORECASE,
)


def _published_before(a: str | None, b: str | None) -> bool | None:
    """True if a is strictly earlier than b, None if unknown."""
    try:
        da = datetime.fromisoformat(str(a).replace("Z", "").replace("T", " ")[:19])
        db = datetime.fromisoformat(str(b).replace("Z", "").replace("T", " ")[:19])
    except Exception:
        return None
    if da == db:
        return None
    return da < db


def recap_match(a: Doc, b: Doc, idf: Idf, s: dict, emb: float, kw: float, hours: float | None) -> str:
    """Later story retells the earlier one in a «Раніше …» sentence?

    The recap sentence must name >= recap_min_shared people / places of the earlier
    story and repeat at least one distinctive fact word (idf >= recap_fact_min_idf)
    that is not itself a name, e.g. «паралізований». Names alone are not enough:
    officials are quoted about many different events on the same day.
    """
    if not s.get("recap_enabled") or hours is None or hours > float(s["recap_max_hours"]):
        return ""
    if emb < float(s["recap_emb_min"]):
        return ""
    # The later story must still share a minimum of wording with the earlier one; the
    # same official quoted in a "Раніше …" sentence about a different event (e.g. a
    # power cut) shares names and a background word but little else.
    if kw < float(s["recap_kw_min"]):
        return ""
    a_first = _published_before(a.published_at, b.published_at)
    if a_first is None:
        return ""
    later, earlier = (b, a) if a_first else (a, b)
    if not later.recaps:
        return ""
    if RECAP_CORRECTION_RE.search(later.title or ""):
        return ""
    names = {e[1:] for e in (later.ents | earlier.ents) if e.startswith("@")}
    min_idf = float(s["recap_fact_min_idf"])
    for sent in later.recaps:
        shared = {e for e in extract_entities("", sent) & earlier.ents
                  if e.startswith("@") and e not in RECAP_GENERIC_ENTS}
        if len(shared) < int(s["recap_min_shared"]):
            continue
        facts = sorted(
            w for w in set(content_stems(sent))
            if w not in names and w not in RECAP_STOP_STEMS and w in earlier.stems and idf.stem_idf(w) >= min_idf
        )
        if facts:
            return "recap:" + ",".join(sorted(shared)[:4]) + "+" + ",".join(facts[:3])
    return ""


def lead_match(a: Doc, b: Doc, idf: Idf, s: dict, emb: float, kw: float, hours: float | None) -> str:
    """Paraphrased copies of one announcement: close embeddings and shared rare lead words."""
    if not s.get("lead_enabled") or hours is None:
        return ""
    if emb < float(s["lead_emb_min"]) or kw < float(s["lead_kw_min"]) or hours > float(s["lead_max_hours"]):
        return ""
    shared = {w for w in (a.lead & b.lead) if idf.stem_idf(w) >= float(s["lead_min_idf"])}
    if len(shared) < int(s["lead_min_shared"]):
        return ""
    wa = sum(idf.stem_idf(w) for w in a.lead if idf.stem_idf(w) >= float(s["lead_min_idf"]))
    wb = sum(idf.stem_idf(w) for w in b.lead if idf.stem_idf(w) >= float(s["lead_min_idf"]))
    ws = sum(idf.stem_idf(w) for w in shared)
    denom = min(wa, wb)
    if not denom or ws / denom < float(s["lead_min_overlap"]):
        return ""
    # Different explicit figures (casualties, amounts, addresses with numbers): different stories.
    na = {e for e in a.ents if e.startswith("#") and len(e[1:].replace(".", "")) >= 2}
    nb = {e for e in b.ents if e.startswith("#") and len(e[1:].replace(".", "")) >= 2}
    if na and nb and not (na & nb):
        return ""
    return "lead:" + ",".join(sorted(shared)[:5])


def topic_match(a: Doc, b: Doc, hours: float | None, s: dict) -> str:
    """Region option topic_rules: recurring service items (e.g. the daily weather
    forecast) from different sites for the same day are one story. Each rule:
    {name, title_re, max_hours}; both headlines must match title_re, and either
    name the same calendar date or (if one has no date) be <= max_hours apart."""
    for rule in s.get("topic_rules") or []:
        rx = rule.get("title_re")
        if not rx:
            continue
        ta, tb = _norm(a.title), _norm(b.title)
        if not (re.search(rx, ta, re.I) and re.search(rx, tb, re.I)):
            continue
        da, db = extract_dates(ta), extract_dates(tb)
        if da and db:
            if da & db:
                return f"topic:{rule.get('name', 'topic')}"
            continue
        if hours is not None and hours <= float(rule.get("max_hours") or 12):
            return f"topic:{rule.get('name', 'topic')}"
    return ""


# ---------------------------------------------------------------------------
# Same-story rule: the general backstop (see the module docstring).
# Templated series that repeat the same headline skeleton for another place / hour.
TOPIC_TEMPLATE_RE = re.compile(r"станом на|оперативна інформація|оперативна обстановка", re.IGNORECASE)
# "Round-up" headlines: counters and summaries of a whole day, which differ by hour.
TOPIC_SUMMARY_TITLE_RE = re.compile(
    r"за добу|з початку доби|протягом (?:минулої )?доби|минулої доби|за минулу добу|упродовж доби|"
    r"за тиждень|за ніч|за вихідні|підсумки|головне за день",
    re.IGNORECASE,
)
TOPIC_RECURRING_RE = re.compile(
    r"відключен|вимкнен|знеструм|електропостач|електроенерг|світл[ао]\b|блекаут|погод|прогноз|синоптик|"
    r"ожеледиц|ожеледь|снігопад|мороз|курс\b|ціни|тарифи|комендантськ|повітряна тривога|тривог",
    re.IGNORECASE,
)
CLOCK_ANY_RE = re.compile(r"\b\d{1,2}[:.]\d{2}\b")


def _title_numbers(title: str) -> set[str]:
    t = DATE_RE.sub(" ", _norm(title))
    t = CLOCK_ANY_RE.sub(" ", t)
    return set(re.findall(r"\d+", t))


def _title_places(title: str) -> set[str]:
    if not _REGION:
        configure_region()
    low = _norm(title).casefold()
    return {p for p in _REGION["places"] if re.search(r"\b" + re.escape(p), low)}


def _rare_facts(a: Doc, b: Doc | None, idf: Idf, max_df: int) -> set[str]:
    """Names / numbers of a story (or shared with b) seen in at most max_df distinct stories."""
    ents = a.ents if b is None else (a.ents & b.ents)
    out = set()
    for e in ents:
        if idf.df_ent.get(e, 0) > max_df:
            continue
        if e.startswith("#"):
            v = e[1:]
            digits = v.replace(".", "")
            if re.fullmatch(r"(19|20)\d\d", v) or len(digits) >= 6 or len(digits) < 2:
                continue
        out.add(e)
    return out


def topic_story_match(a: Doc, b: Doc, idf: Idf, s: dict, emb: float, kw: float,
                      hours: float | None, title_vec=None) -> str:
    """One story told twice (different outlets / channels, <= topic_max_hours apart).

    Needs a clear overall match (emb >= topic_emb_min and kw >= topic_kw_min), then either
      A: the two headlines mean the same (title embedding >= topic_title_emb), or
      B: the stories share >= topic_min_shared rare facts (names / numbers that occur in
         <= topic_rare_df distinct stories; the idf passed in must count stories, not copies)
         which make up >= topic_min_jaccard of the union of each story's rare facts,
         <= topic_names_max_hours apart.
    Vetoes: both headlines templated, conflicting headline numbers or places, a round-up
    headline against a specific one, round-ups more than topic_summary_max_hours apart, and
    recurring subjects (outages, weather) more than topic_recurring_max_hours apart.
    """
    if not s.get("topic_enabled") or hours is None or hours > float(s["topic_max_hours"]):
        return ""
    if emb < float(s["topic_emb_min"]) or kw < float(s["topic_kw_min"]):
        return ""
    if _weather_dates_differ(a, b):
        return ""
    ta, tb = a.title or "", b.title or ""
    if TOPIC_TEMPLATE_RE.search(ta) and TOPIC_TEMPLATE_RE.search(tb):
        return ""
    na, nb = _title_numbers(ta), _title_numbers(tb)
    if na and nb and not (na & nb):
        return ""
    pa, pb = _title_places(ta), _title_places(tb)
    if pa and pb and not (pa & pb):
        return ""
    sum_a, sum_b = bool(TOPIC_SUMMARY_TITLE_RE.search(ta)), bool(TOPIC_SUMMARY_TITLE_RE.search(tb))
    if sum_a != sum_b:
        # A day round-up never suppresses a specific report, and the other way round.
        return ""
    if sum_a and hours > float(s["topic_summary_max_hours"]):
        return ""
    if (TOPIC_RECURRING_RE.search(ta) or TOPIC_RECURRING_RE.search(tb)) and hours > float(s["topic_recurring_max_hours"]):
        return ""
    max_df = int(s["topic_rare_df"])
    # Tier B first: it does not need the headline embedding.
    shared = _rare_facts(a, b, idf, max_df)
    if len(shared) >= int(s["topic_min_shared"]) and hours <= float(s["topic_names_max_hours"]):
        union = _rare_facts(a, None, idf, max_df) | _rare_facts(b, None, idf, max_df)
        if union and len(shared) / len(union) >= float(s["topic_min_jaccard"]):
            return "samestory:B:" + ",".join(sorted(shared)[:5])
    if title_vec is not None:
        va, vb = title_vec(a), title_vec(b)
        if va is not None and vb is not None:
            temb = float((va * vb).sum())
            if temb >= float(s["topic_title_emb"]):
                return f"samestory:A:t={temb:.3f}"
    return ""


WEATHER_TITLE_RE = re.compile(r"погод|прогноз|синоптик", re.IGNORECASE)
_DATE_RANGE_RE = re.compile(r"\b(\d{1,2})\s*[-–—]\s*(\d{1,2})\s+(" + "|".join(MONTHS) + r")\b", re.IGNORECASE)


def _forecast_dates(title: str) -> set[tuple[int, int]]:
    t = _norm(title)
    out = set(extract_dates(t))
    for m in _DATE_RANGE_RE.finditer(t):
        d1, d2, mon = int(m.group(1)), int(m.group(2)), MONTHS[m.group(3).casefold()]
        if 1 <= d1 <= 31 and d1 <= d2 <= 31 and d2 - d1 <= 14:
            out.update((d, mon) for d in range(d1, d2 + 1))
    return out


def _weather_dates_differ(a: "Doc", b: "Doc") -> bool:
    """A weekly forecast («15–20 грудня») and a daily one («15 грудня») are different stories."""
    if not (WEATHER_TITLE_RE.search(a.title or "") or WEATHER_TITLE_RE.search(b.title or "")):
        return False
    da, db = _forecast_dates(a.title or ""), _forecast_dates(b.title or "")
    return bool(da and db and da != db)


# ---------------------------------------------------------------------------
# Bulletin rule: a multi-incident operational bulletin («Оперативна інформація по … району
# станом на …») is published first, then another outlet retells ONE of its lines as a story.
# The retelling is a duplicate when the bulletin has a line with the same village, the same
# target type and the same strike date (and clock time, if both give one). Only the later
# single story is dropped; a later bulletin is never dropped for one repeated line.
BULLETIN_VILLAGE_RE = re.compile(
    r"(?:\bс\.|\bсел[оіаи]\b|\bселищ[еіаи]\b|\bсмт\.?)\s*([A-ZА-ЯІЇЄҐ][\w’'ʼ-]+)"
)
BULLETIN_CLOCK_RE = re.compile(r"(?<![\d.,:])([01]?\d|2[0-3])[.:]([0-5]\d)(?!\d|\.\d)")


def _clock_minutes(text: str) -> set[int]:
    return {int(m.group(1)) * 60 + int(m.group(2)) for m in BULLETIN_CLOCK_RE.finditer(text)}


def _line_targets(low: str) -> set[str]:
    if not _REGION:
        configure_region()
    return {k for k, rx in _REGION["targets"].items() if rx.search(low)}


def bulletin_match(new: Doc, old: Doc, s: dict, emb: float, hours: float | None) -> str:
    if hours is None or hours > float(s["bulletin_max_hours"]) or emb < float(s["bulletin_emb_min"]):
        return ""
    if not TOPIC_TEMPLATE_RE.search(old.title or "") or TOPIC_TEMPLATE_RE.search(new.title or ""):
        return ""
    if not new.all_dates:
        return ""
    new_targets = new.slots.get("targets") or set()
    if not new_targets:
        return ""
    new_times = _clock_minutes(new.text)
    tol = int(s["bulletin_time_tolerance_min"])
    for line in (old.text or "").split("\n"):
        if TOPIC_TEMPLATE_RE.search(line):
            continue
        dates = extract_dates(line)
        if not (dates & new.all_dates):
            continue
        targets = _line_targets(_norm(line).casefold().replace("'", "’")) & new_targets
        if not targets:
            continue
        villages = [m.group(1) for m in BULLETIN_VILLAGE_RE.finditer(line)]
        same = [v for v in villages if "@" + stem(v) in new.ents]
        if not same:
            continue
        line_times = _clock_minutes(DATE_RE.sub(" ", line))
        if line_times and new_times and not any(abs(x - y) <= tol for x in line_times for y in new_times):
            continue
        return f"bulletin:{same[0].casefold()}+{sorted(targets)[0]}+{min(dates)[0]:02d}.{min(dates)[1]:02d}"
    return ""


# ---------------------------------------------------------------------------
# DSNS daily-summary rule: the rescue service posts one «за добу … здійснили N оперативних виїздів»
# summary; a Telegram copy of it and a media story built on it (with the incident details added)
# tell the same story. They match when both name ДСНС / рятувальники, give the same total N of
# trips in their first «N … виїзд…» phrase, and were published within a few hours of each other.
# A story that only shares one incident line with a summary has no such total and never matches;
# summaries of different days have different totals or are far apart in time. Symmetric.
DSNS_TRIPS_RE = re.compile(r"(?<![\d.,])(\d{1,3})\s+(?:[^\W\d_]+\s+){0,2}виїзд", re.IGNORECASE)
DSNS_WHO_RE = re.compile(r"ДСНС|рятувальник|надзвичайник", re.IGNORECASE)


def rescue_trips_total(doc: Doc) -> int | None:
    text = doc.title + "\n" + doc.text
    if not DSNS_WHO_RE.search(text):
        return None
    m = DSNS_TRIPS_RE.search(text)
    return int(m.group(1)) if m else None


def dsns_summary_match(new: Doc, old: Doc, s: dict, emb: float, hours: float | None) -> str:
    if hours is None or hours > float(s["dsns_summary_max_hours"]) or emb < float(s["dsns_summary_emb_min"]):
        return ""
    n_new, n_old = rescue_trips_total(new), rescue_trips_total(old)
    if n_new is None or n_new != n_old:
        return ""
    return f"dsns_summary:{n_new}"


class SemanticDeduper:
    """Holds earlier stories (with embeddings) and checks new items against them."""

    def __init__(self, cfg: dict | None, root=None):
        self.s = settings(cfg)
        configure_region(self.s)
        self.embedder = Embedder(self.s, root)
        self.docs: list[Doc] = []
        self.idf: Idf | None = None
        # Document frequencies over distinct stories (kept ones, not their copies); used by
        # the same-story rule so a place mentioned in eight copies of one summary stays rare.
        self.story_idf: Idf | None = None
        self.embed_seconds = 0.0

    def title_vec(self, doc: Doc):
        """Headline embedding of a doc (lazy, cached)."""
        if doc.temb is None and (doc.title or "").strip():
            t0 = time.monotonic()
            doc.temb = self.embedder.embed([doc.title])[0]
            self.embed_seconds += time.monotonic() - t0
        return doc.temb

    def load_reference(self, rows: list[dict], idf_rows: list[dict] | None = None,
                       story_rows: list[dict] | None = None) -> None:
        """rows: dicts with id/title/content_text/published_at for the lookback window."""
        self.docs = [
            make_doc(r.get("id"), r.get("title") or "", r.get("content_text") or "", r.get("published_at"),
                     r.get("feed_id") or "")
            for r in rows
            if len(r.get("content_text") or "") >= 200
        ]
        idf_docs = self.docs
        if idf_rows:
            idf_docs = [make_doc(None, r.get("title") or "", r.get("content_text") or "", None) for r in idf_rows]
        self.idf = Idf(idf_docs)
        if story_rows is not None:
            self.story_idf = Idf([make_doc(None, r.get("title") or "", r.get("content_text") or "", None)
                                  for r in story_rows])
        self._embed(self.docs)

    def _embed(self, docs: list[Doc]) -> None:
        todo = [d for d in docs if d.emb is None]
        if not todo:
            return
        t0 = time.monotonic()
        vecs = self.embedder.embed([embed_input(d, int(self.s["text_chars"])) for d in todo])
        for d, v in zip(todo, vecs):
            d.emb = v
        self.embed_seconds += time.monotonic() - t0

    def _story_df(self, doc: Doc, sign: int) -> None:
        """Add (+1) or remove (-1) a doc's facts in the distinct-story document frequencies."""
        sid = self.story_idf
        if sid is None:
            return
        sid.n += sign
        if sign > 0:
            sid.df_stem.update(set(doc.stems))
            sid.df_ent.update(doc.ents)
        else:
            sid.df_stem.subtract(set(doc.stems))
            sid.df_ent.subtract(doc.ents)

    def check(self, item: dict) -> tuple[object | None, dict | None]:
        """Return (matching doc key, scores) of the best duplicate match, or (None, None)."""
        text = item.get("content_text") or ""
        if len(text) < 200 or not self.docs:
            return None, None
        doc = make_doc(item.get("id"), item.get("title") or "", text, item.get("published_at"),
                       item.get("feed_id") or "")
        self._embed([doc])
        # Count the new story in the document frequencies while scoring it (as in calibration).
        self.idf.n += 1
        self.idf.df_stem.update(set(doc.stems))
        self.idf.df_ent.update(doc.ents)
        self._story_df(doc, +1)
        best = None
        try:
            for other in self.docs:
                sc = score_pair(doc, other, self.idf, self.s, story_idf=self.story_idf, title_vec=self.title_vec)
                if sc["duplicate"] and (best is None or sc["score"] > best[1]["score"]):
                    if different_dates(
                        {"title": doc.title, "content_text": doc.text, "published_at": doc.published_at},
                        {"title": other.title, "content_text": other.text, "published_at": other.published_at},
                    ):
                        # Recurring announcement repeated for another date (all feeds).
                        continue
                    best = (other.key, sc)
        finally:
            self.idf.n -= 1
            self.idf.df_stem.subtract(set(doc.stems))
            self.idf.df_ent.subtract(doc.ents)
            self._story_df(doc, -1)
        return best if best else (None, None)

    def add(self, item: dict, story: bool = True) -> None:
        """Add a story as a reference. story=False for a copy of an earlier story (a duplicate):
        it stays a reference so later rewrites keep matching, but does not count as a distinct story."""
        text = item.get("content_text") or ""
        if len(text) < 200:
            return
        doc = make_doc(item.get("id"), item.get("title") or "", text, item.get("published_at"),
                       item.get("feed_id") or "")
        self._embed([doc])
        self.docs.append(doc)
        if self.idf is not None:
            # Keep document frequencies current so a story's own facts are not "rare" forever.
            self.idf.n += 1
            self.idf.df_stem.update(set(doc.stems))
            self.idf.df_ent.update(doc.ents)
        if story:
            self._story_df(doc, +1)
