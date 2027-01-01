"""Objectiv-style 20:00 daily chronicle: reverse-chronological per-event blocks.

Structure (Ukrainian):
1. Headline: varied daily-roundup prefix + colon + 2-3 key events, one complete sentence.
2. Lead: one paragraph listing the day's main events («Основні новини доби…: …; …; ….»).
3. Blocks in REVERSE chronological order (newest first):
   - <p><strong>HH:MM</strong></p>  (time of first official report, Kyiv)
   - <h2>Event headline</h2>
   - 1-3 short <p> paragraphs of news prose from original official sources, attribution
     woven in naturally, short quotes in «» where appropriate, no «О HH:MM повідомили:»
     prefix, one natural internal <a href="...">keyword phrase</a> when a same-day article
     on our site confidently matches the event.
   - optional <figure> with the mirrored photo from that event's own source post (or, if
     missing, og:image / first content image of the matched same-event article on our site).
4. Per-block fact-checking: each block is checked separately against its own source posts;
   a rejected block is repaired once or dropped alone; lead + headline are built only from
   blocks that passed. Checker errors fail closed (never publish unchecked text).
"""
from __future__ import annotations

import email.utils
import html
import json
import logging
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from typing import Callable

from newsfeed import chronicle_attacks as _atk

log = logging.getLogger(__name__)

MAX_BLOCKS = 14
SITE_FEEDS = {
    "kharkiv": "https://1svobodnyi.kh.ua/feed/",
    "odesa": "https://times.od.ua/feed/",
    "dnipro": "https://bloggers.dp.ua/feed/",
}
_SITE_HOSTS = {
    "kharkiv": "1svobodnyi.kh.ua",
    "odesa": "times.od.ua",
    "dnipro": "bloggers.dp.ua",
}
_SITE_LABELS = {
    "kharkiv": "«Перший Вільний»",
    "odesa": "Times.od.ua",
    "dnipro": "«ДніпроБлогер»",
}
_REGION_LOC = {
    "kharkiv": "на Харківщині",
    "odesa": "на Одещині",
    "dnipro": "на Дніпропетровщині",
}
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_SITE_FETCHER: Callable[[str, date], list[dict]] | None = None
_ARTICLE_PHOTO_FETCHER: Callable[[str], str] | None = None
_PHOTO_CACHE: dict[str, str] = {}


def set_site_articles_fetcher(fn: Callable[[str, date], list[dict]] | None) -> None:
    """Test hook: override site RSS fetching."""
    global _SITE_FETCHER
    _SITE_FETCHER = fn


def set_article_photo_fetcher(fn: Callable[[str], str] | None) -> None:
    """Test hook: override fetching og:image/content image from our matched site article."""
    global _ARTICLE_PHOTO_FETCHER
    _ARTICLE_PHOTO_FETCHER = fn
    _PHOTO_CACHE.clear()


def _aw():
    from newsfeed import attack_wave as aw
    return aw


# ------------------------------------------------------------------ routine / minor event exclusion
_ROUTINE_MINOR_RE = re.compile(
    r"застерігає\s+(?:громадян|мешканц|жител)\w*\s+від\s+шахрайств"
    r"|нагадує\s+(?:про\s+)?правил\w*\s+безпек"
    r"|порад[иа]\s+(?:з\s+обігріву|як\s+уберегти|щодо\s+безпек)"
    r"|як\s+(?:уберегтися|діяти\s+під\s+час|зігрітися|не\s+стати\s+жертв)"
    r"|засіданн\w+\s+(?:міждисциплінарн\w+\s+команд|комісії\s+з\s+питань\s+захист)"
    r"|обговорил\w+\s+(?:соціальн\w+\s+)?захист\s+дит"
    r"|вітаємо\s+з\s+(?:прийдешнім|новим\s+роком|різдвом|святом)"
    r"|з\s+прийдешнім\s+новим\s+роком"
    r"|цього\s+дня\s+(?:у|в)\s+(?:харков|дніпр|одес)\w*\s+(?:запущено|відкрито|народив|почав|було)"
    r"|\b19\d\d\s+р(?:оку|іку)\s+бул[аои]\s+введен"
    r"|обстріли\s+(?:харкова|харківщини|одеси|одещини|дніпра|дніпропетровщини)\s+\d{1,2}\s+"
    r"|хроніка\s+(?:обстрілів|дня|подій)",
    re.I,
)
_SINGLE_BUILDING_REPAIR_RE = re.compile(
    r"(?:аварійн\w+\s+робіт|ремонтн\w+\s+робіт|проведенн\w+\s+робіт)\s+(?:по\s+|на\s+)?вул(?:\.|иц[іія])\s+[^,.!?]{2,40}?,?\s+(?:будинок|буд\.?)\s+\d+",
    re.I,
)
_WIDE_UTILITY_RE = re.compile(
    r"міст[оаі]|район\w*|громад\w*|селищ\w*|десятк\w*|тисяч\w*|електротранспорт|метро|блекаут|повністю\s+припинен",
    re.I,
)


def is_routine_minor(d: dict) -> bool:
    """Exclude routine advice/PSA, small community meetings, greetings, historical trivia, and single-house repairs."""
    title = " ".join((d.get("title") or "").split())
    text = " ".join((d.get("content_text") or "").split())
    head = title + " " + text[:350]
    if _ROUTINE_MINOR_RE.search(head):
        return True
    if _SINGLE_BUILDING_REPAIR_RE.search(head) and not _WIDE_UTILITY_RE.search(head):
        return True
    return False


# ------------------------------------------------------------------ commentary and recap exclusion
_COMMENTATOR = (
    r"(?:експерт(?!из)\w*|експертн\w*\s+(?:оцін\w*|думк\w*|коментар\w*)|"
    r"аналітик\w*|аналітичн\w*\s+(?:центр\w*|огляд\w*)|оглядач\w*|політолог\w*|"
    r"коментатор\w*|блогер\w*|блогери\w*|військов\w*\s+інсайдер\w*)"
)
_OPINION_TITLE_RE = re.compile(
    r"\b(?:прогноз\w*|прогнозу\w*|спрогнозува\w*|" + _COMMENTATOR + r"|"
    r"оціни\w*\s+(?:\w+\s+){0,2}?(?:загроз\w*|ситуаці\w*|шанс\w*|перспектив\w*|можливіст\w*|ризик\w*|небезпек\w*|сили\w*)|"
    r"авторськ\w*\s+колонк\w*|колонк\w*\s+(?:редактора|оглядача)|думка\s+редакції|"
    r"що\s+чекає|чи\s+чекати|заяви\w*\s+в\s+інтер.ю)\b",
    re.I,
)
_OPINION_LEAD_RE = re.compile(
    r"\b" + _COMMENTATOR + r"\b.{0,140}?\b(?:вважа\w*|прокоментува\w*|комент\w*|заяви\w*|зазначи\w*|"
    r"оціни\w*|прогнозу\w*|розпові\w*|поясни\w*|припуска\w*|стверджу\w*|поперед\w*|перекона\w*|написа\w*|сказа\w*|вислови\w*)"
    r"|\b(?:прокоментува\w*|за\s+словами|на\s+думку|за\s+(?:оцінкою|прогнозом|словами))\s+.{0,80}?\b" + _COMMENTATOR + r"\b"
    r"|\bковаленк\w*\b.{0,120}\b(?:прогноз\w*|оціни\w*|заяви\w*|прокоментува\w*|розпові\w*|зазначи\w*|вважає)",
    re.I,
)
_ACTUAL_INCIDENT_RE = re.compile(
    r"\b(?:затрим\w*|вбил\w*|уби\w*|загин\w*|поранен\w*|поби\w*|напад\w*|повідомили\s+про\s+підозр\w*|"
    r"засуджен\w*|засудили|обшук\w*|вкра\w*|затриман\w*)\b",
    re.I,
)
_PERIOD = (
    r"(?:рік|року|році|тиждень|тижня|тижні|місяць|місяця|місяці|місяців|"
    r"півріччя|півроку|квартал|20\d\d)"
)
_RECAP_RE = re.compile(
    r"\bпідсум\w*|\bподитож\w*|\bретроспектив\w*|\bдайджест\w*|"
    r"\b(?:у|в)\s+20\d\d(?:-?(?:му|м))?\s*(?:році|р\.)"
    r"|\b(?:за|протягом|упродовж|впродовж)\s+"
    r"(?:(?:минул\w*|минулого|цей|цього|весь|поточн\w*|останн\w*|\d+|рік)\s+)?" + _PERIOD + r"\b"
    r"|\bрік\s+у\s+(?:фото\w*|цифрах|подіях|цитатах|фактах|історіях)\b"
    r"|^\s*20\d\d\s*[.:—–-]\s*рік\b"
    r"|\b20\d\d(?:-?й)?\s*(?:рік)?\s*[:—–-]\s*(?:підсум|головн|як)\w*"
    r"|\bрічн\w*\s+(?:звіт|огляд)\w*"
    r"|\b(?:як|яким)\s+(?:минув|минули|пройшов|став|був)\s+(?:20\d\d|рік|тиждень|місяць)"
    r"|\bголовн\w*\s+(?:за\s+(?:день|тиждень|місяць|рік)|події\s+(?:дня|тижня|місяця|року))"
    r"|\bдобірк\w*\s+(?:новин|подій|фото)\w*"
    r"|\b(?:тиждень|місяць|рік)\s+(?:у|в)\s+(?:нові\w*|цифрах|фото\w*|харкові|одесі|дніпрі)",
    re.I,
)
_RECAP_LEAD_RE = re.compile(
    r"\bпідсум\w*|\bпідби\w*\s+підсумк\w*|\bдайджест\w*|"
    r"\b(?:у|в)\s+20\d\d\s+році\b|"
    r"\b(?:за|протягом|упродовж)\s+(?:минулий\s+|цей\s+|весь\s+)?(?:рік|20\d\d(?:\s+рік)?)\b",
    re.I,
)
_FEW_EVENTS = 4


def _post_texts(d: dict) -> tuple[str, str]:
    return " ".join((d.get("title") or "").split()), " ".join((d.get("content_text") or "").split())


_EXPLICIT_OPINION_RE = re.compile(
    r"\b(?:прогноз\w*|спрогнозува\w*|коваленк\w*|" + _COMMENTATOR + r"|"
    r"оціни\w*\s+(?:\w+\s+){0,2}?(?:загроз\w*|ситуаці\w*|шанс\w*|перспектив\w*)|"
    r"авторськ\w*\s+колонк\w*|думка\s+редакції|що\s+чекає|чи\s+запускатимуть)\b",
    re.I,
)
_LONG_PERIOD_RE = (
    r"(?:підсум\w*\s+(?:\w+\s+){0,2}?(?:року|тижня|місяця|півріччя|20\d\d)|"
    r"(?:річн|тижнев|місячн)\w*\s+(?:звіт|огляд|підсумк)\w*|"
    r"дайджест\w*|ретроспектив\w*|"
    r"(?:за|протягом|упродовж|впродовж)\s+(?:(?:минул\w*|цей|цього|весь|останн\w*)\s+)?"
    r"(?:рік|тиждень|місяць|півріччя|20\d\d(?:\s+рік)?)\b|"
    r"(?:у|в)\s+20\d\d(?:-?(?:му|м|й))?\s*(?:році|рік|р\.)|"
    r"(?:у|в)\s+20\d\d-(?:му|м)\b|"
    r"рік\s+у\s+\w+|як\s+минув\s+(?:рік|20\d\d)|"
    r"підби\w*\s+підсумк\w*|підбиваємо\s+підсумк\w*)"
)
_ATTACK_FACT_RE = re.compile(
    r"\b(?:атакував\w*|атакувала\w*|атакували|атакувало|атаковано|"
    r"обстріляв\w*|обстріляла\w*|обстріляли|обстріляно|"
    r"влучив\w*|влучила|влучили|влучило|влучання|"
    r"завдав|завдала|завдали)\b"
    r"|\b(?:унаслідок|внаслідок|через|після|під\s+час)\s+(?:\w+\s+){0,3}?"
    r"(?:атак\w*|обстріл\w*|удар\w*|влучан\w*|бомбардуван\w*)\b"
    r"|\b(?:під|після)\s+(?:\w+\s+)?(?:ворожими\s+)?(?:атаками|обстрілами|ударами)\b"
    r"|\b(?:дрон\w*|бпла|ракет\w*|каб\w*|обстріл\w*|атак\w*|удар\w*)\b.{0,100}?"
    r"\b(?:загин\w*|поранен\w*|постражда\w*|пошкод\w*|зруйн\w*|почало\s+горіти)\b",
    re.I,
)
_CASUALTIES_RE = re.compile(
    r"\b(?:загин(?:ув|ула|ули|уло)|загибли\w*|загибл\w*|поранен(?:о|ий|а|і|их|у)|"
    r"поранили|постражда(?:в|ла|ли|ло)|постраждал\w*|дістал\w*\s+травм\w*|"
    r"дістала\s+травм\w*|зазнала?\s+поранен\w*|зазнали\s+поранен\w*|отрима\w*\s+поранен\w*)\b",
    re.I,
)


def _protected_attack_report(d: dict) -> bool:
    """Factual attack reports and official casualty reports outrank opinion/recap filters."""
    title, body = _post_texts(d)
    head = f"{title} {body[:420]}"
    if _EXPLICIT_OPINION_RE.search(title):
        return False
    if re.search(_LONG_PERIOD_RE, title, re.I) or re.search(_LONG_PERIOD_RE, body[:240], re.I):
        return False
    if _ATTACK_FACT_RE.search(title):
        # Future or hypothetical attacks are not reports of an event.
        if re.search(r"\b(?:можуть|може|загрожує|чи)\b", title, re.I):
            return False
        return True
    official = _official_post(d)
    if official and (_ATTACK_FACT_RE.search(head) or _CASUALTIES_RE.search(head)):
        # Do not rescue an official long-period review.
        return True
    if _ATTACK_FACT_RE.search(head) and not _OPINION_LEAD_RE.search(body[:320]):
        return True
    return False


def is_commentary(d: dict) -> bool:
    """Analyst, blogger and expert forecasts and opinion pieces are not events of the day."""
    if _protected_attack_report(d):
        return False
    title, body = _post_texts(d)
    lead = body[:320]
    # A real incident involving a blogger or expert remains a news event.
    actual = bool(_ACTUAL_INCIDENT_RE.search(title)) and not re.search(
        r"прогноз|експерт(?!из)\w*\s+(?:оціни|вважа|заяви)|аналітик\w*\s+(?:оціни|вважа|заяви)", title, re.I
    )
    if actual:
        return False
    if _OPINION_TITLE_RE.search(title):
        # Official announcements of outage schedules are handled by the existing outage rules.
        if re.search(r"прогноз\w*\s+(?:погодинн\w*\s+)?(?:відключен|знеструмлен)", title, re.I):
            return False
        return True
    if re.search(r"\bковаленк\w*", title, re.I):
        return True
    return bool(_OPINION_LEAD_RE.search(lead))


def is_recap(d: dict) -> bool:
    """Year or period reviews and roundups."""
    if _protected_attack_report(d):
        return False
    title, body = _post_texts(d)
    if _RECAP_RE.search(title):
        return True
    # Telegram posts often repeat an uninformative first line; inspect only the opening sentence.
    first = re.split(r"(?<=[!?])\s+|(?<=\.)\s+(?=[А-ЯІЇЄҐA-Z])", body, maxsplit=1)[0][:300]
    if _RECAP_LEAD_RE.search(first):
        # A dated, specific report of today's event should not be lost because of a passing phrase.
        if re.search(r"\b(?:сьогодні|цього\s+ранку|вранці|удень|вдень)\b", title, re.I):
            return bool(re.search(r"\bпідсум\w*", first, re.I))
        return True
    if re.match(r"^\s*20\d\d\s*[.:—–-]\s*рік\b", body, re.I):
        return True
    return False


def _official_post(d: dict) -> bool:
    aw = _aw()
    try:
        if aw._chron_is_official(d):
            return True
    except Exception:
        pass
    label = " ".join(str(d.get(k) or "") for k in ("publisher", "feed_name"))
    return bool(re.search(
        r"поліці|прокуратур|міська\s+рада|міськрад|обласна\s+рада|адміністраці|\bова\b|\bрва\b|\bдснс\b|\bгунп\b",
        label, re.I,
    )) and not aw._MEDIA_NAMES_RE.search(label)


def is_official_one_line_stats(d: dict) -> bool:
    if not is_recap(d) or is_commentary(d) or not _official_post(d):
        return False
    title, body = _post_texts(d)
    text = body or title
    if "\n" in (d.get("content_text") or "").strip():
        return False
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", text) if x.strip()]
    return len(text) <= 280 and len(sentences) <= 1 and bool(re.search(r"\d", re.sub(r"\b20\d\d\b", "", text)))


def is_non_event(d: dict) -> bool:
    return is_routine_minor(d) or is_commentary(d) or is_recap(d)


# ------------------------------------------------------------------ glued words & sentence quality
_GLUED_LOWER_UPPER_RE = re.compile(r"([а-яіїєґ]{2,})([А-ЯІЇЄҐ][а-яіїєґ])")
_GLUED_PUNCT_RE = re.compile(r"([,;:!?»])([А-ЯІЇЄҐа-яіїєґ])")
_GLUED_DOT_WORD_RE = re.compile(
    r"(?<![А-ЯІЇЄҐа-яіїєґA-Za-z0-9])([А-ЯІЇЄҐа-яіїєґ]{3,})\.([А-ЯІЇЄҐ][а-яіїєґ]{2,})"
)
_GLUED_KNOWN_SECOND_RE = re.compile(
    r"([А-ЯІЇЄҐа-яіїєґ]{4,}(?:али|или|ули|ели|ли|ини|іни|ова|ева|ої|ій|ах|ях|ів|ам|ям))"
    r"(задокументувал\w*|повідомил\w*|зазначи\w*|встановил\w*|постраждал\w*|загинул\w*|"
    r"троє|двоє|четверо|п['’]ятеро|людей|осіб)\b",
    re.I,
)
_ACRONYM_FIXES = (
    (re.compile(r"\bРф\b"), "РФ"),
    (re.compile(r"\bЗсу\b"), "ЗСУ"),
    (re.compile(r"\bДснс\b"), "ДСНС"),
    (re.compile(r"\bСбу\b"), "СБУ"),
    (re.compile(r"\bОва\b"), "ОВА"),
    (re.compile(r"\bРва\b"), "РВА"),
    (re.compile(r"\bБпла\b"), "БпЛА"),
    (re.compile(r"\bФпв\b"), "FPV"),
    (re.compile(r"\bГунп\b"), "ГУНП"),
)
_LEGIT_LONG_WORDS = {
    "електропостачання", "електропостачанням", "електропостачанні",
    "військовослужбовцю", "військовослужбовця", "військовослужбовці",
    "військовослужбовців", "військовослужбовцем", "військовослужбовцям",
    "дніпропетровської", "дніпропетровській", "дніпропетровщині",
    "дніпропетровщина", "дніпропетровщини", "дніпропетровщину",
    "багатоповерхівки", "багатоповерхівку", "багатоповерхівці",
    "багатоповерхівок", "багатоповерховий", "багатоповерхового",
    "багатоповерховому", "багатоповерхових", "правоохоронцями",
    "правоохоронцям", "відповідальності", "відповідальність",
    "інфраструктурних", "інфраструктурного", "інфраструктурний",
    "сільськогосподарськ", "загальноосвітній", "загальноосвітньої",
    "міждисциплінарної", "адміністративної", "адміністративного",
    "адміністративних", "неповнолітнього", "неповнолітньому",
    "теплопостачання", "водопостачання", "газопостачання",
    "електротранспорт", "електротранспорту", "відеоспостереження",
    "повідомляється", "розпочинається", "продовжується",
}


def fix_glued_words(text: str) -> str:
    """Repair glued words, missing post-punctuation spaces, and mangled Ukrainian acronyms."""
    if not text:
        return ""
    t = " ".join(text.split())
    t = _GLUED_LOWER_UPPER_RE.sub(r"\1 \2", t)
    t = _GLUED_PUNCT_RE.sub(r"\1 \2", t)
    t = _GLUED_DOT_WORD_RE.sub(r"\1. \2", t)
    t = _GLUED_KNOWN_SECOND_RE.sub(r"\1 \2", t)
    for pat, repl in _ACRONYM_FIXES:
        t = pat.sub(repl, t)
    t = re.sub(r"\s+([.,;:!?])", r"\1", t)
    return " ".join(t.split()).strip()


def find_glued_words(text: str) -> list[str]:
    """Return suspicious glued Cyrillic tokens remaining in text (sanity check)."""
    hits: list[str] = []
    for m in _GLUED_LOWER_UPPER_RE.finditer(text or ""):
        start = max(0, m.start() - 10)
        end = min(len(text), m.end() + 10)
        hits.append(text[start:end].strip())
    for w in re.findall(r"[А-ЯІЇЄҐа-яіїєґ]{18,}", text or ""):
        lw = w.lower()
        if lw in _LEGIT_LONG_WORDS or any(lw.startswith(p) for p in _LEGIT_LONG_WORDS):
            continue
        hits.append(w)
    return hits


_ABBR_PROTECT_RE = re.compile(
    r"\b(вул|буд|тис|млн|млрд|р|рр|обл|ім|м|с|смт|ст|кв|пров|просп|пр|бульв|пл|р-н|р-ну|р-ні|див|н\.п)\.",
    re.I,
)
_DANGLING_ATTR_RE = re.compile(
    r"^(?:За\s+(?:даними|інформацією|словами|повідомленням|попередніми\s+даними|оцінкою)"
    r"|Як\s+(?:повідомил\w*|зазначи\w*|розпові\w*|уточни\w*|передає)"
    r"|Згідно\s+з\s+(?:даними|інформацією|повідомленням)"
    r"|За\s+попередніми\s+даними"
    r"|У\s+(?:поліції|прокуратурі|ДСНС|ОВА|РВА|міськраді|СБУ)\s+(?:повідомили|зазначили|додали|уточнили))"
    r"(?:\s+[^.!?]{0,75})?\.$",
    re.I,
)
_FINITE_VERB_HINT_RE = re.compile(
    r"\b(?:загину\w+|постражда\w+|поранен\w+|діста\w+|отрима\w+|пошкодж\w+|зруйнов\w+|"
    r"влучи\w+|удари\w+|вдари\w+|атакува\w+|обстріл\w+|стало\w*|стала\w*|стався|"
    r"відбул\w+|працюватим\w+|працює|вилучил\w+|затрима\w+|скерува\w+|оголоси\w+|"
    r"повідоми\w+\s+про\s+підозр|залиши\w+|виріши\w+|призначи\w+|госпіталізува\w+|"
    r"триває|тривають|загоріл\w+|виник\w+|загрожує|піднял\w+|встанови\w+|зіткнул\w+)\b",
    re.I,
)
_TRAILING_PREPOSITION_RE = re.compile(
    r"\b(?:у|в|на|до|та|і|й|з|із|зі|за|по|від|про|що|як|через|після|під|над|при|для|або|але)\.$",
    re.I,
)
_PROPER_START_RE = re.compile(
    r"^(?:Харк|Одес|Дніпр|Нікопол|Куп['’ʼ]ян|Крив|Ізюм|Чугу|Балакл|Лозов|Богодух|Берест|"
    r"Немишл|Салтів|Шевченк|Київ|Слобід|Холодног|Основ['’ʼ]ян|Новобав|Індустр|"
    r"Україн|Росі|РФ|ЗСУ|ДСНС|СБУ|ОВА|РВА|ГУНП|FPV|БпЛА|Верховн|Ігор|Олег|Олександр|"
    r"Визирк|Козач|Федорів|Елітн|Бугаїв|Барвінк|Мирн|Покров|Марган|Синельник)",
)


def _split_sentences(para: str) -> list[str]:
    """Split a Ukrainian paragraph into sentences while preserving common abbreviations."""
    if not para:
        return []
    placeholder = "\x01"
    protected = _ABBR_PROTECT_RE.sub(lambda m: m.group(1) + placeholder, para)
    parts = re.split(r"(?<=[.!?])\s+(?=[А-ЯІЇЄҐA-Z«\"0-9])", protected.strip())
    return [p.replace(placeholder, ".").strip() for p in parts if p.strip()]


def _lower_first_if_safe(sent: str) -> str:
    if not sent:
        return sent
    if _PROPER_START_RE.match(sent):
        return sent
    if len(sent) >= 2 and sent[0].isupper() and sent[1].isupper():
        return sent
    if sent[0] in "«\"(":
        return sent
    return sent[0].lower() + sent[1:]


def _is_dangling_attribution(sent: str) -> bool:
    """True when a sentence is only an attribution fragment like «За даними РВА.» with no main clause."""
    s = sent.strip()
    if not _DANGLING_ATTR_RE.match(s):
        return False
    if _FINITE_VERB_HINT_RE.search(s):
        return False
    return len(s.split()) <= 10


# «Повідомив в обласному управлінні ДСНС.» — the speaker was lost when a line break split the source.
_SUBJECTLESS_SAID_RE = re.compile(
    r"^Повідом(?:ив|ила|или|ляють|ляє)\s+(?:в|у|на)\s+[^,]{3,80}\.$"
)


def validate_and_repair_paragraphs(paragraphs: list[str]) -> tuple[list[str], list[str]]:
    """Repair dangling attribution fragments and detect remaining broken sentences.
    Returns (cleaned_paragraphs, remaining_issues)."""
    cleaned: list[str] = []
    issues: list[str] = []

    for raw_p in paragraphs:
        p = fix_glued_words(raw_p)
        if not p:
            continue
        sents = _split_sentences(p)
        repaired_sents: list[str] = []
        i = 0
        while i < len(sents):
            s = sents[i]
            if _is_dangling_attribution(s):
                if i + 1 < len(sents):
                    nxt = sents[i + 1]
                    merged = s.rstrip(".") + ", " + _lower_first_if_safe(nxt)
                    repaired_sents.append(merged)
                    i += 2
                    continue
                else:
                    issues.append(f"dangling fragment dropped: {s}")
                    i += 1
                    continue
            if _SUBJECTLESS_SAID_RE.match(s):
                issues.append(f"subjectless attribution dropped: {s}")
                i += 1
                continue
            if _TRAILING_PREPOSITION_RE.search(s):
                issues.append(f"incomplete sentence ending: {s[-40:]}")
                i += 1
                continue
            repaired_sents.append(s)
            i += 1

        if not repaired_sents:
            continue
        para_out = " ".join(repaired_sents).strip()
        if para_out and para_out[-1] not in ".!?»\"":
            para_out += "."
        cleaned.append(para_out)

    return cleaned, issues


def is_short_one_sentence(paragraphs: list[str]) -> bool:
    """True if a block has only 1 short sentence (< 105 chars) across all paragraphs."""
    all_sents = [s for p in paragraphs for s in _split_sentences(p)]
    total_len = sum(len(p) for p in paragraphs)
    return len(all_sents) <= 1 and total_len < 105


# ------------------------------------------------------------------ site RSS fetching & internal link matching
_CHRONICLE_SELF_RE = re.compile(
    r"/chronicle/|головне[- ]за[- ]день|підсумки[- ]дня|хроніка[- ]дня|вечірнє[- ]зведення|"
    r"що[- ]сталося[- ]за[- ]день|чим[- ]жила|новини[- ](?:харкова|одеси|дніпра).*головне|"
    r"vechirnye-zvedennya|pidsumky-dnya|hronika-dnya|golovne-za-den|shho-stalosya|"
    r"за[- ]день|za-den|за[- ]добу|za-dobu|головні[- ]події|golovni-podiyi",
    re.I,
)

_NON_EVENT_ARTICLE_RE = re.compile(
    r"графік\w*\s+відключен|grafik[-_]vidklyuchen|погодинн\w*\s+відключен|"
    r"відключен\w*\s+світла\s+(?:\d|на\s+\d|у\s+харкові\s+і|для\s+харкова)|"
    r"черг\w*\s+відключен\w*\s+світла|"
    r"прогноз\s+погоди|погода\s+(?:у|в|на)\s+|pogoda[-_]|"
    r"курс\s+(?:валют|долара|євро)|"
    r"привіта\w*\s+(?:жител|україн|з\s+новим\s+роком|з\s+різдвом|з\s+прийдешнім)|"
    r"pryvita[lv]",
    re.I,
)

_STOP_STEMS = {
    "харків", "харков", "харківс", "харківщ", "одес", "одеськ", "одещині", "одещин",
    "дніпр", "дніпроп", "област", "обласн", "міст", "місько", "міськи", "район", "районн",
    "громад", "україн", "україні", "українс",
    "сьогод", "сьогодн", "вчора", "грудн", "січн", "лютог", "березн", "квітн", "травн", "червн",
    "липн", "серпн", "вересн", "жовтн", "листоп", "року", "повідо", "зазнач", "інформ",
    "даними", "людей", "людин", "людини", "осіб", "ворог", "ворож", "ворожи",
    "російс", "росіян", "окупан", "армія", "військ", "міськр",
    "поліці", "дснс", "прокур", "сталос", "сталас", "стався", "внаслі", "унаслід", "наслідк",
    "через", "після", "близьк", "також", "цього", "який", "якого", "якій", "яких",
    "вони", "його", "вона", "було", "були", "буде", "може", "підозр", "новини",
    "відео", "фото", "оновле", "подію", "подія", "подій",
    "обстріл", "атак", "удар", "удари", "удару", "ударів", "відновл", "критичн",
    "інфраст", "енергет", "повідом",
    "станці", "станції", "станцій", "провели", "провела",
    "чоловік", "жінка", "жінку", "жінки", "слідчі", "містяни",
    "кривому", "кривого", "одесько", "одеськи",
}

_BANNED_ANCHOR_RE = re.compile(
    r"читайте|детальніше|посиланням|тут\b|докладніше|дізнайтеся",
    re.I,
)

_GENERIC_ANCHOR_RE = re.compile(
    r"^(?:у|в|на|по|до|із|з)?\s*(?:"
    r"харков\w*|харків\w*\s+област\w*|харківщин\w*|"
    r"одес\w*|одеськ\w*\s+област\w*|одещин\w*|"
    r"дніпр\w*|дніпропетров\w*\s+област\w*|дніпропетровщин\w*|"
    r"област\w*|міст\w*|район\w*|україн\w*|"
    r"кривому\s+розі|кривий\s+ріг|немишлянськ\w*\s+район\w*|салтівськ\w*\s+район\w*|"
    r"шевченківськ\w*\s+район\w*|київськ\w*\s+район\w*|слобідськ\w*\s+район\w*|"
    r"до\s+станції\s+метро|на\s+станції\s+метро|станції\s+метро|"
    r"(?:за\s+даними|за\s+інформацією|у\s+поліції|у\s+прокуратурі|у\s+дснс)\b.*"
    r")$",
    re.I,
)

_BAD_IMG_RE = re.compile(
    r"(?:logo|favicon|avatar|icon|sprite|placeholder|default[-_]img|no[-_]image|gravatar|emoji|1x1|\.svg(?:\?|$)|^data:)",
    re.I,
)


def _content_stems(text: str) -> set[str]:
    out: set[str] = set()
    for w in re.findall(r"[А-ЯІЇЄҐа-яіїєґA-Za-z0-9]{3,}", text or ""):
        lw = w.lower()
        if lw.isdigit():
            if lw in ("2024", "2025", "2026", "2027"):
                continue
            try:
                num = int(lw)
                if 1 <= num <= 31:
                    continue
            except ValueError:
                pass
            if len(lw) >= 2:
                out.add(lw)
            continue
        if len(lw) < 4:
            continue
        st = lw[:7]
        if st in _STOP_STEMS or lw in _STOP_STEMS:
            continue
        out.add(st)
    return out


def _extract_rss_item_image(el: ET.Element) -> str:
    """Extract an image URL from an RSS <item> element if present."""
    for child in el:
        tag = child.tag.lower()
        if tag.endswith("content") and "media" in tag:
            u = (child.attrib.get("url") or "").strip()
            if u.startswith("http") and not _BAD_IMG_RE.search(u):
                return u
        if tag.endswith("thumbnail") and "media" in tag:
            u = (child.attrib.get("url") or "").strip()
            if u.startswith("http") and not _BAD_IMG_RE.search(u):
                return u
        if tag.endswith("enclosure"):
            tp = (child.attrib.get("type") or "").lower()
            u = (child.attrib.get("url") or "").strip()
            if ("image" in tp or re.search(r"\.(?:jpe?g|png|webp)(?:\?|$)", u, re.I)) and u.startswith("http") and not _BAD_IMG_RE.search(u):
                return u
    for child in el:
        tag = child.tag.lower()
        if tag.endswith("encoded") or tag == "description":
            raw = child.text or ""
            for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', raw, re.I):
                u = html.unescape(m.group(1)).strip()
                if u.startswith("http") and not _BAD_IMG_RE.search(u):
                    return u
    return ""


def _parse_rss_items(xml_bytes: bytes, day: date, kyiv) -> tuple[list[dict], date | None]:
    """Parse RSS 2.0 XML bytes, returning (same_day_items, oldest_date_seen)."""
    head = xml_bytes[:400].lstrip()
    if not head.startswith(b"<?xml") and b"<rss" not in head and b"<feed" not in head:
        return [], None
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return [], None
    items: list[dict] = []
    oldest: date | None = None
    for el in root.findall(".//item"):
        title = " ".join((el.findtext("title") or "").split())
        link = (el.findtext("link") or "").strip()
        pub_raw = (el.findtext("pubDate") or "").strip()
        desc = html.unescape(re.sub(r"<[^>]+>", " ", el.findtext("description") or ""))
        desc = " ".join(desc.split())[:300]
        if not title or not link or not pub_raw:
            continue
        try:
            pub_dt = email.utils.parsedate_to_datetime(pub_raw)
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=timezone.utc)
            pub_day = pub_dt.astimezone(kyiv).date()
        except Exception:
            continue
        if oldest is None or pub_day < oldest:
            oldest = pub_day
        if pub_day != day:
            continue
        if _CHRONICLE_SELF_RE.search(link) or _CHRONICLE_SELF_RE.search(title):
            continue
        if _NON_EVENT_ARTICLE_RE.search(link) or _NON_EVENT_ARTICLE_RE.search(title):
            continue
        img = _extract_rss_item_image(el)
        items.append({"title": title, "url": link, "pub": pub_dt, "desc": desc, "image": img})
    return items, oldest



def _http_get_bytes(url: str, headers: dict[str, str], timeout: int = 10, max_bytes: int = 900_000) -> bytes:
    """Fetch URL bytes via urllib, falling back to curl if TLS/anti-bot splash interferes."""
    data = b""
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes)
    except Exception:
        data = b""
    head = data[:300].lower()
    is_splash = bool(data) and (b"<script nonce" in head or b"one moment, please" in head)
    if (not data or is_splash) and shutil.which("curl"):
        cmd = ["curl", "-fsSL", "--max-time", str(timeout), "-A", headers.get("User-Agent", _USER_AGENT)]
        if headers.get("Accept"):
            cmd += ["-H", f"Accept: {headers['Accept']}"]
        cmd.append(url)
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 2)
            if proc.returncode == 0 and proc.stdout:
                data = proc.stdout[:max_bytes]
        except Exception:
            pass
    return data

def _fetch_wp_rest_articles(host: str, day: date, kyiv) -> list[dict]:
    """Fallback: fetch same-day articles (and featured images) from WordPress REST API."""
    url = (
        f"https://{host}/wp-json/wp/v2/posts?per_page=35&_embed=wp:featuredmedia"
        "&_fields=link,title,date,date_gmt,content,_links,_embedded"
        f"&before={day.isoformat()}T23:59:59"
    )
    try:
        raw_bytes = _http_get_bytes(url, {"User-Agent": _USER_AGENT, "Accept": "application/json"}, timeout=12, max_bytes=900_000)
        if not raw_bytes:
            return []
        data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except Exception as exc:
        log.info("chronicle links: wp-json %s unreachable (%s)", host, type(exc).__name__)
        return []
    if not isinstance(data, list):
        return []
    out: list[dict] = []
    for post in data:
        if not isinstance(post, dict):
            continue
        link = (post.get("link") or "").strip()
        raw_title = (post.get("title") or {}).get("rendered") or ""
        title = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw_title)).split())
        date_gmt = (post.get("date_gmt") or post.get("date") or "").strip()
        if not link or not title or not date_gmt:
            continue
        try:
            pub_dt = datetime.fromisoformat(date_gmt.replace("Z", "+00:00"))
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=timezone.utc)
            if pub_dt.astimezone(kyiv).date() != day:
                continue
        except Exception:
            continue
        if _CHRONICLE_SELF_RE.search(link) or _CHRONICLE_SELF_RE.search(title):
            continue
        if _NON_EVENT_ARTICLE_RE.search(link) or _NON_EVENT_ARTICLE_RE.search(title):
            continue
        img = ""
        emb = post.get("_embedded") or {}
        media = emb.get("wp:featuredmedia") or []
        if isinstance(media, list) and media and isinstance(media[0], dict):
            cand = (media[0].get("source_url") or "").strip()
            if cand.startswith("http") and not _BAD_IMG_RE.search(cand):
                img = cand
        if not img:
            content_html = (post.get("content") or {}).get("rendered") or ""
            m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', content_html, re.I)
            if m:
                cand = html.unescape(m.group(1)).strip()
                if cand.startswith("http") and not _BAD_IMG_RE.search(cand):
                    img = cand
        out.append({"title": title, "url": link, "pub": pub_dt, "desc": "", "image": img})
    return out


def fetch_site_articles(family: str, day: date, max_pages: int = 2) -> list[dict]:
    """Fetch same-day published articles from our site's RSS feed (with WP REST fallback). Safe: returns [] on error."""
    if _SITE_FETCHER is not None:
        try:
            raw = _SITE_FETCHER(family, day) or []
            return [
                a for a in raw
                if a.get("url") and a.get("title")
                and not _CHRONICLE_SELF_RE.search(a["url"])
                and not _CHRONICLE_SELF_RE.search(a["title"])
                and not _NON_EVENT_ARTICLE_RE.search(a["url"])
                and not _NON_EVENT_ARTICLE_RE.search(a["title"])
            ]
        except Exception as exc:
            log.warning("chronicle links: custom site fetcher failed (%s)", type(exc).__name__)
            return []
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return []
    base = SITE_FEEDS.get(family)
    if not base:
        return []
    kyiv = _aw().KYIV
    out: list[dict] = []
    seen: set[str] = set()
    for page in range(1, max_pages + 1):
        url = base if page == 1 else f"{base}?paged={page}"
        data = _http_get_bytes(
            url,
            {
                "User-Agent": _USER_AGENT,
                "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
                "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.5",
            },
            timeout=10,
            max_bytes=500_000,
        )
        if not data:
            break
        page_items, oldest = _parse_rss_items(data, day, kyiv)
        for it in page_items:
            if it["url"] not in seen:
                seen.add(it["url"])
                out.append(it)
        if oldest is None or oldest < day:
            break
    if not out:
        host = _SITE_HOSTS.get(family)
        if host:
            out = _fetch_wp_rest_articles(host, day, kyiv)
            if not out:
                out = _fetch_wp_rest_articles(host, day, kyiv)
    log.info("chronicle links: %s %s -> %d same-day site articles", family, day.isoformat(), len(out))
    return out


def fetch_article_photo(url: str) -> str:
    """Fetch og:image or first content image from one of OUR site's articles. Safe: returns '' on error."""
    if not url:
        return ""
    if _ARTICLE_PHOTO_FETCHER is not None:
        try:
            return (_ARTICLE_PHOTO_FETCHER(url) or "").strip()
        except Exception:
            return ""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return ""
    if url in _PHOTO_CACHE:
        return _PHOTO_CACHE[url]
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return ""
    if host not in set(_SITE_HOSTS.values()):
        return ""
    img = ""
    try:
        raw_page = _http_get_bytes(
            url,
            {
                "User-Agent": _USER_AGENT,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "uk-UA,uk;q=0.9",
            },
            timeout=10,
            max_bytes=400_000,
        )
        page_html = raw_page.decode("utf-8", errors="replace") if raw_page else ""
        for pat in (
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        ):
            m = re.search(pat, page_html, re.I)
            if m:
                cand = html.unescape(m.group(1)).strip()
                if cand.startswith("http") and not _BAD_IMG_RE.search(cand):
                    img = cand
                    break
        if not img:
            art_m = re.search(r"<article\b[\s\S]*?</article>", page_html, re.I)
            scope = art_m.group(0) if art_m else page_html
            for m in re.finditer(r'<img[^>]+(?:src|data-src)=["\']([^"\']+)["\']', scope, re.I):
                cand = html.unescape(m.group(1)).strip()
                if cand.startswith("http") and not _BAD_IMG_RE.search(cand):
                    img = cand
                    break
    except Exception as exc:
        log.info("chronicle photo fallback: %s failed (%s)", url, type(exc).__name__)
    _PHOTO_CACHE[url] = img
    return img


def match_site_article(
    block_posts: list[dict],
    h2: str,
    paragraphs: list[str],
    articles: list[dict],
    used_urls: set[str],
    family: str,
) -> dict | None:
    """Strictly match a chronicle block to one same-day published article on our site about the SAME event."""
    if not articles:
        return None
    visible_text = f"{h2} {' '.join(paragraphs)}"
    visible_stems = _content_stems(visible_text)
    if not visible_stems:
        return None
    src_titles = " ".join((p.get("title") or "") for p in block_posts)
    block_text = f"{visible_text} {src_titles}"
    block_stems = _content_stems(block_text)
    block_loc = _atk.locations(block_text, family)
    block_places = set(block_loc.get("districts") or []) | set(block_loc.get("towns") or [])

    best: tuple[float, dict] | None = None
    for art in articles:
        url = art.get("url") or ""
        if not url or url in used_urls:
            continue
        art_title = art.get("title") or ""
        if _CHRONICLE_SELF_RE.search(url) or _CHRONICLE_SELF_RE.search(art_title):
            continue
        if _NON_EVENT_ARTICLE_RE.search(url) or _NON_EVENT_ARTICLE_RE.search(art_title):
            continue
        art_stems = _content_stems(art_title)
        if not art_stems:
            continue
        shared_visible = art_stems & visible_stems
        if len(shared_visible) < 2:
            continue
        shared = art_stems & block_stems
        containment = len(shared) / len(art_stems)
        if not ((len(shared) >= 2 and containment >= 0.50) or (len(shared) >= 3 and containment >= 0.35)):
            continue
        art_loc = _atk.locations(art_title, family)
        art_places = set(art_loc.get("districts") or []) | set(art_loc.get("towns") or [])
        if block_places and art_places:
            if not (block_places & art_places) and not _atk._towns_overlap(block_places, art_places):
                continue
        score = len(shared_visible) * 2.0 + len(shared) * 1.0 + containment * 3.0
        if best is None or score > best[0]:
            best = (score, art)
    return best[1] if best is not None else None


def _is_valid_anchor(phrase: str, art_stems: set[str], min_shared: int = 2) -> bool:
    clean = " ".join((phrase or "").split()).strip(".,;:!?«»\"'() ")
    if not clean or _BANNED_ANCHOR_RE.search(clean) or _GENERIC_ANCHOR_RE.match(clean):
        return False
    words = clean.split()
    if not (2 <= len(words) <= 7):
        return False
    shared = _content_stems(clean) & art_stems
    if len(shared) >= min_shared:
        return True
    if min_shared == 1 and 3 <= len(words) <= 5 and any(len(s) >= 6 for s in shared):
        return True
    return False


_ANCHOR_OPEN_VERBS = {
    "залишив", "залишила", "залишили", "отримав", "отримала", "отримали",
    "призначив", "призначила", "передали", "передав", "скерували", "оголосив",
}


_LINK_PREPS = {
    "у", "в", "на", "до", "з", "із", "зі", "за", "по", "від", "про", "після", "біля",
    "через", "для", "під", "над", "без", "при", "перед", "між", "поблизу", "щодо", "проти", "внаслідок", "унаслідок",
}
_LINK_CONNECTIVES = {
    "та", "і", "й", "або", "але", "а", "що", "як", "який", "яка", "яке", "які", "якого",
    "якій", "яким", "котрий", "коли", "де", "тому", "також", "ще", "ж", "же", "не",
}
_LINK_PLACE_NOUNS = {
    "районі", "району", "район", "області", "область", "області", "громаді", "громади",
    "громаду", "місті", "розі", "рогу", "розі", "украини", "україни",
}
_LINK_LOC_REORDER_RE = re.compile(
    r"\b(?P<verb>встановили|встановив|встановила|відкрили|відкрив|відкрила|"
    r"пошкодив|пошкодила|пошкодили|зруйнував|зруйнувала|зруйнували|"
    r"знайшли|вилучили|передали|показали|розмістили|поставили|"
    r"підняли|збудували|побудували|організували|висадили|створили|отримав|отримали)\s+"
    r"(?P<loc>(?:у|в|на|до|біля|поблизу)\s+[А-ЯІЇЄҐа-яіїєґ'’ʼ-]+"
    r"(?:\s+(?:у|в|на|до|біля|поблизу)\s+[А-ЯІЇЄҐа-яіїєґ'’ʼ-]+)?)\s+"
    r"(?P<obj>[а-яіїєґ][а-яіїєґ'’ʼ-]{2,}(?:у|ю))"
    r"(?P<dep>\s+(?:[а-яіїєґ'’ʼ-]+))?"
)

def _natural_link_word_order(para: str) -> str:
    """Move a direct object before an intervening location phrase when this preserves grammar."""
    def change(m: re.Match) -> str:
        obj_w = m.group("obj")
        dep = m.group("dep") or ""
        original = m.group(0)
        if obj_w in _LINK_CONNECTIVES or obj_w in {
            "цьому", "тому", "вранці", "удень", "вдень", "вночі", "ввечері",
            "знову", "додому", "вдома", "його", "йому", "ней", "неї",
        }:
            return original
        # Adjectives need their following noun; do not move them alone.
        if obj_w.endswith(("ну", "ну", "ову", "еву", "ську", "цьку", "ну", "жну", "шу", "лу")) and dep:
            if obj_w not in ("ялинку",):
                return original
        obj_full = obj_w
        rest = dep
        if dep:
            d = dep.strip().lower()
            if d in _LINK_PREPS or d in ("та", "і", "й", "але", "яку", "який", "прикрашену"):
                pass
            else:
                # Leave more complex constructions unchanged rather than splitting a noun phrase.
                return original
        return f'{m.group("verb")} {obj_full} {m.group("loc")}{rest}'
    return _LINK_LOC_REORDER_RE.sub(change, para)


def _link_is_past_verb(w: str) -> bool:
    w = w.lower()
    if w in {
        "ув’язнення", "вирок", "суд", "правил", "правил", "загиблих", "ліків",
    }:
        return False
    return bool(re.fullmatch(
        r"[а-яіїєґ]{3,}(?:ав|яв|ив|їв|ував|ала|яла|ила|їла|ало|ило|али|яли|или|їли|увала|ували)",
        w,
    )) and w not in {
        "правил", "правил", "генерал", "керівник", "матеріали", "матеріал",
        "переділи", "мешкали", "філії", "цілодобово",
    }


def _natural_anchor(para: str, start: int, end: int) -> bool:
    """Check that a contiguous anchor follows normal Ukrainian phrase structure."""
    phrase = para[start:end].strip()
    ws = re.findall(r"[А-ЯІЇЄҐа-яіїєґA-Za-z0-9'’ʼ-]+", phrase)
    if len(ws) < 2:
        return False
    low = [w.lower() for w in ws]
    if phrase.count("(") != phrase.count(")") or phrase.count("«") != phrase.count("»"):
        return False
    prev = re.search(r"([А-ЯІЇЄҐа-яіїєґA-Za-z0-9'’ʼ-]+)\s*$", para[:start])
    prev_w = prev.group(1).lower() if prev else ""
    nxt = re.match(r"\s+([А-ЯІЇЄҐа-яіїєґA-Za-z0-9'’ʼ-]+)", para[end:])
    next_w = nxt.group(1) if nxt else ""

    if prev_w in _LINK_PREPS:
        return False
    if low[0] in _LINK_PREPS or low[0] in _LINK_CONNECTIVES or low[0] in (
        "допомогою", "щодо", "удень", "вдень", "увечері", "ввечері", "вранці", "згодом", "наразі"
    ):
        return False
    if low[-1] in _LINK_PREPS or low[-1] in _LINK_CONNECTIVES:
        return False
    if low[-1].isdigit():
        return False
    if low[-1] in _ANCHOR_OPEN_VERBS or low[-1] in ("влучив", "влучила", "влучили", "вдарили", "вдарив"):
        return False

    # Don't cut an adjective off from the noun before or after the anchor.
    adj_end = ("ський", "цький", "зька", "ський", "ий", "ій", "ового", "ового", "ного", "ному", "ному")
    def adjective(w: str) -> bool:
        original = w
        w = w.lower()
        if original[:1].isupper() and w.endswith(("ова", "ове")):
            return False
        return len(w) > 4 and w.endswith(("ський", "цький", "зька", "ий", "ій", "ова", "ове", "ого", "ому", "ими", "их"))

    if prev and adjective(prev.group(1)) and not _link_is_past_verb(low[0]) and low[0] not in _LINK_PREPS:
        return False
    if next_w and adjective(ws[-1]):
        return False
    if next_w and low[-1].endswith(("ний", "ного", "ному", "ними")):
        return False

    for i in range(1, len(ws) - 1):
        if low[i] in ("та", "і", "й", "або"):
            # A leading verb/noun may join two parallel words; avoid fragments starting mid-list.
            if i == 1 and prev_w in _LINK_CONNECTIVES:
                return False
        if low[i] in ("який", "яка", "яке", "які", "що", "коли"):
            return False
        if low[i] in _LINK_PREPS:
            loc = ws[i + 1]
            after_i = i + 2
            if loc[:1].isupper():
                if after_i < len(ws) and low[after_i] in _LINK_PLACE_NOUNS:
                    after_i += 1
                if after_i < len(ws):
                    # «на вежі в Куп’янську ялинку»: an object placed after the location.
                    # Coordinated locations remain acceptable.
                    if low[after_i] not in ("та", "і", "й", "або"):
                        return False
            else:
                # A verb inside a prepositional phrase is usually a fragment.
                if _link_is_past_verb(loc):
                    return False

    # Do not combine two separate clauses.
    for i in range(len(low) - 1):
        if low[i] in ("та", "і", "й") and i == len(low) - 1:
            return False
    if low[-1] in ("залишив",) :
        return False
    return True


def _fallback_noun_anchor(paragraphs: list[str], art_title: str) -> tuple[int, int, int] | None:
    found = _find_fallback_noun_anchor(paragraphs, art_title, allow_after_prep=False)
    if found is None:
        found = _find_fallback_noun_anchor(paragraphs, art_title, allow_after_prep=True)
    return found


def _find_fallback_noun_anchor(paragraphs: list[str], art_title: str, allow_after_prep: bool) -> tuple[int, int, int] | None:
    """Choose the event's noun phrase for an article already confirmed to describe the same event."""
    art_stems = _content_stems(art_title)
    best = None
    non_noun_start = _LINK_PREPS | _LINK_CONNECTIVES | {
        "він", "вона", "вони", "його", "її", "їх", "це", "цей", "ця", "ці", "сьогодні",
        "вчора", "увечері", "ввечері", "вранці", "нині", "згодом", "потім", "зараз",
        "був", "була", "було", "були", "є", "буде", "про", "даними", "повідомленням",
    }
    for pi, para in enumerate(paragraphs):
        for seg_m in re.finditer(r'[^«»".,;:!?()—–]+', para):
            words = list(re.finditer(r"[А-ЯІЇЄҐа-яіїєґA-Za-z0-9'’ʼ-]+", seg_m.group(0)))
            for i in range(len(words)):
                for length in (2, 3):
                    j = i + length - 1
                    if j >= len(words):
                        break
                    start = seg_m.start() + words[i].start()
                    end = seg_m.start() + words[j].end()
                    phrase = para[start:end]
                    ws = [w.group(0) for w in words[i:j + 1]]
                    low = [w.lower() for w in ws]
                    if low[0] in non_noun_start or any(_link_is_past_verb(w) for w in low):
                        continue
                    if any(w in _LINK_CONNECTIVES or w in ("пошкоджено", "працюватимуть", "працює", "працюватиме") for w in low):
                        continue
                    if low[0].isdigit() and length == 2 and not low[1]:
                        continue
                    if length == 2 and low[1] in _LINK_PREPS:
                        continue
                    if length == 3 and (low[1] not in _LINK_PREPS or low[2] in _LINK_PREPS):
                        # Allow adjective + noun + dependent genitive only if the middle is not a preposition.
                        if any(w in _LINK_PREPS for w in low):
                            continue
                    if _BANNED_ANCHOR_RE.search(phrase) or _GENERIC_ANCHOR_RE.match(phrase):
                        continue
                    link_start = start
                    if not _natural_anchor(para, start, end):
                        prev = re.search(r"(?<![А-ЯІЇЄҐа-яіїєґ])([А-ЯІЇЄҐа-яіїєґ]+)\s+$", para[:start])
                        if not (allow_after_prep and prev and prev.group(1).lower() in _LINK_PREPS):
                            continue
                        # Validate the noun phrase itself, independently of the preceding preposition.
                        if not _natural_anchor(para[start:], 0, end - start):
                            continue

                    stems = _content_stems(phrase)
                    if not stems:
                        continue
                    shared = stems & art_stems
                    # Prefer phrases with content shared by the linked article.
                    score = 4.0 * len(shared) + 0.3 * len(stems) - 0.15 * pi
                    first = low[0]
                    if first.endswith(("ий", "ій", "ого", "ому", "ої", "ою", "на", "не", "ну", "ні", "ної", "ній", "ний")):
                        score += 1.2
                    if first.isdigit():
                        score += 0.6
                    if len(stems) == 1 and not shared:
                        continue
                    if best is None or score > best[0]:
                        best = (score, pi, link_start, end)
    if best is None:
        return None
    return best[1], best[2], best[3]


def _inject_link_in_paragraph(para: str, url: str, art_title: str, anchor_hint: str = "") -> tuple[str, bool]:
    """Return (html_paragraph_inner, linked). Escapes text safely and wraps one natural keyword phrase in <a>."""
    art_stems = _content_stems(art_title)
    href = html.escape(url, quote=True)

    hint = " ".join((anchor_hint or "").split()).strip(".,;:!?«»\"'() ")
    if hint.count("«") != hint.count("»"):
        hint = ""
    if hint and _is_valid_anchor(hint, art_stems, min_shared=2):
        m = re.search(re.escape(hint), para, re.I)
        if m and _natural_anchor(para, m.start(), m.end()):
            before = html.escape(para[:m.start()], quote=False)
            anchor = html.escape(para[m.start():m.end()], quote=False)
            after = html.escape(para[m.end():], quote=False)
            return f'{before}<a href="{href}">{anchor}</a>{after}', True

    best_span: tuple[float, int, int] | None = None
    for seg_m in re.finditer(r'[^«»".,;:!?()]+', para):
        seg = seg_m.group(0)
        seg_off = seg_m.start()
        words = list(re.finditer(r"[А-ЯІЇЄҐа-яіїєґA-Za-z0-9'’ʼ-]+", seg))
        if len(words) < 2:
            continue
        for i in range(len(words)):
            for length in (2, 3, 4, 5):
                j = i + length - 1
                if j >= len(words):
                    break
                start = seg_off + words[i].start()
                end = seg_off + words[j].end()
                phrase = para[start:end]
                if _BANNED_ANCHOR_RE.search(phrase) or _GENERIC_ANCHOR_RE.match(phrase.strip()):
                    continue
                first_w = words[i].group(0).lower()
                last_w = words[j].group(0).lower()
                if last_w in ("у", "в", "на", "до", "та", "і", "й", "з", "із", "зі", "за", "по", "від", "про", "що", "як"):
                    continue
                if first_w in ("та", "і", "й", "або", "що", "який", "яка", "яке", "які", "у", "в", "на"):
                    continue
                if last_w not in _ANCHOR_OPEN_VERBS and not _natural_anchor(para, start, end):
                    continue
                p_stems = _content_stems(phrase)
                shared = p_stems & art_stems
                if len(shared) < 2:
                    continue
                score = len(shared) * 2.0 + (0.3 if length in (3, 4) else 0.0) - 0.05 * len(phrase)
                if best_span is None or score > best_span[0]:
                    best_span = (score, start, end)

    if best_span is not None:
        _, s, e = best_span
        # Complete anchors that stop on a verb expecting an object («Верховний Суд залишив …»).
        last = para[s:e].split()[-1].lower()
        if last in _ANCHOR_OPEN_VERBS:
            tail = re.match(r"(?:\s+[^\s«»\".,;:!?()]+){1,6}", para[e:])
            if tail:
                extended = e
                for wm in re.finditer(r"\s+[^\s«»\".,;:!?()]+", tail.group(0)):
                    w = wm.group(0).strip().lower()
                    if w in ("у", "в", "на", "до", "та", "і", "й", "з", "із", "зі", "що", "який", "яка", "які", "якого", "якій"):
                        break
                    if w in ("без", "змінах", "змін", "силі"):
                        continue
                    extended = e + wm.end()
                    break
                if extended > e and len(para[s:extended].split()) <= 7:
                    e = extended
        if not _natural_anchor(para, s, e):
            fallback = _fallback_noun_anchor([para], art_title)
            if fallback is not None:
                _, s, e = fallback
        before = html.escape(para[:s], quote=False)
        anchor = html.escape(para[s:e], quote=False)
        after = html.escape(para[e:], quote=False)
        return f'{before}<a href="{href}">{anchor}</a>{after}', True

    if hint and _is_valid_anchor(hint, art_stems, min_shared=1):
        m = re.search(re.escape(hint), para, re.I)
        if m and _natural_anchor(para, m.start(), m.end()):
            before = html.escape(para[:m.start()], quote=False)
            anchor = html.escape(para[m.start():m.end()], quote=False)
            after = html.escape(para[m.end():], quote=False)
            return f'{before}<a href="{href}">{anchor}</a>{after}', True

    return html.escape(para, quote=False), False


def _repair_anchor_html(inner: str) -> str:
    """Keep links natural: do not split parentheses or end on an incomplete verb."""
    m = re.search(r'^(.*?)<a href="([^"]*)">(.*?)</a>(.*)$', inner, re.S)
    if not m:
        return inner
    before, a, after = (html.unescape(m.group(i)) for i in (1, 3, 4))

    if a.count("(") > a.count(")"):
        idx = a.rfind("(")
        if len(a[:idx].split()) >= 2:
            after = a[idx:] + after
            a = a[:idx].rstrip()
        else:
            close = after.find(")")
            if 0 <= close <= 60:
                a += after[:close + 1]
                after = after[close + 1:]
    elif a.count(")") > a.count("("):
        a_trim = a[:a.rfind(")")]
        # Move the closing parenthesis and anything after it out of the anchor.
        idx = a.find(")")
        if len(a_trim.split()) >= 2:
            after = a[idx:] + after
            a = a[:idx]

    words = a.split()
    if words and words[-1].lower() in ("влучив", "влучила", "влучили", "вдарили", "вдарив"):
        loc = re.match(r"^\s+(?:у|в|на|до|по)\s+([А-ЯІЇЄҐа-яіїєґ'’ʼ-]+)(?:\s+([А-ЯІЇЄҐа-яіїєґ'’ʼ-]+))?", after)
        if loc:
            end = loc.end(1)
            adjective = loc.group(1).lower()
            if loc.group(2) and adjective.endswith(("ий", "ій", "не", "ну", "на", "ому", "ій", "і", "у")):
                if loc.group(2).lower() in {
                    "автомобіль", "автомобілі", "авто", "будинок", "будинку", "машину",
                    "транспорт", "центр", "район", "районі", "місто", "місті", "квартиру",
                    "об’єкт", "об'єкт", "позиції",
                }:
                    end = loc.end(2)
            a += after[:end]
            after = after[end:]

    words = a.split()
    if words and words[0].lower() in ("допомогою", "допомозі"):
        prep = re.search(r"(?:за|при)\s+$", before, re.I)
        if prep:
            a = prep.group(0) + a
            before = before[:prep.start()]

    return (
        html.escape(before, quote=False)
        + f'<a href="{m.group(2)}">{html.escape(a, quote=False)}</a>'
        + html.escape(after, quote=False)
    )


def inject_block_link(paragraphs: list[str], article: dict | None, anchor_hint: str = "") -> tuple[list[str], str]:
    """Render paragraphs as HTML <p>...</p> strings, injecting at most one link if article matched.
    Returns (html_paragraphs, linked_url_or_empty)."""
    if not article:
        return [f"<p>{html.escape(p, quote=False)}</p>" for p in paragraphs], ""
    url = article["url"]
    art_title = article["title"]
    paragraphs = [_natural_link_word_order(p) for p in paragraphs]

    def render(pi: int, start: int, end: int) -> str:
        p = paragraphs[pi]
        return (
            f"<p>{html.escape(p[:start], quote=False)}"
            f'<a href="{html.escape(url, quote=True)}">{html.escape(p[start:end], quote=False)}</a>'
            f"{html.escape(p[end:], quote=False)}</p>"
        )

    for pi, p in enumerate(paragraphs):
        inner, ok = _inject_link_in_paragraph(p, url, art_title, anchor_hint)
        if not ok:
            continue
        inner = _repair_anchor_html(inner)
        m = re.search(r'^(.*?)<a href="[^"]*">(.*?)</a>', inner, re.S)
        if m:
            start = len(html.unescape(m.group(1)))
            end = start + len(html.unescape(m.group(2)))
            if _natural_anchor(p, start, end):
                out = [f"<p>{html.escape(x, quote=False)}</p>" for x in paragraphs]
                out[pi] = f"<p>{inner}</p>"
                return out, url
        # A later paragraph or the event noun phrase can provide a better anchor.
        break

    # Prefer another paragraph's natural phrase before falling back.
    for pi, p in enumerate(paragraphs[1:], 1):
        inner, ok = _inject_link_in_paragraph(p, url, art_title, anchor_hint)
        if ok:
            inner = _repair_anchor_html(inner)
            m = re.search(r'^(.*?)<a href="[^"]*">(.*?)</a>', inner, re.S)
            if m:
                start = len(html.unescape(m.group(1)))
                end = start + len(html.unescape(m.group(2)))
                if _natural_anchor(p, start, end):
                    out = [f"<p>{html.escape(x, quote=False)}</p>" for x in paragraphs]
                    out[pi] = f"<p>{inner}</p>"
                    return out, url

    fallback = _fallback_noun_anchor(paragraphs, art_title)
    out = [f"<p>{html.escape(x, quote=False)}</p>" for x in paragraphs]
    if fallback is not None:
        pi, start, end = fallback
        # Only create a fallback link when the phrase identifies the event or overlaps the article.
        phrase = paragraphs[pi][start:end]
        shared = _content_stems(phrase) & _content_stems(art_title)
        if shared or len(_content_stems(phrase)) >= 2:
            out[pi] = render(pi, start, end)
            return out, url
    return out, ""


def _choose_editorial_anchors(blocks: list[dict], articles: list[dict], family: str) -> dict[int, tuple[str, list[str], int, str]]:
    """Ask the editor for grammatical, contiguous link phrases in one batched call."""
    if os.environ.get("CHRONICLE_AI", "1") == "0":
        return {}
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("CHRONICLE_ANCHOR_TEST"):
        return {}

    used: set[str] = set()
    requests = []
    matched: dict[int, dict] = {}
    for i, b in enumerate(blocks):
        art = match_site_article(b["posts"], b["h2"], b["paragraphs"], articles, used, family)
        if not art:
            continue
        used.add(art["url"])
        matched[i] = art
        requests.append({
            "id": i,
            "article_title": art["title"],
            "paragraphs": [_natural_link_word_order(p) for p in b["paragraphs"]],
        })
    if not requests:
        return {}

    prompt = (
        "Ти редактор українських новин. Для кожного блоку вибери текст внутрішнього посилання на нашу статтю про ту саму подію.\n"
        "Анкор має бути СУЦІЛЬНОЮ природною фразою з 2–6 слів у прямому граматичному порядку, "
        "переважно іменниковою фразою, яка називає суть події. Приклад: «ялинку на вежі в Куп’янську». "
        "Поганий анкор: «вежі в Куп’янську ялинку», «Удень російський дрон», загальна назва міста чи області.\n"
        "Якщо в тексті немає такої суцільної фрази, можна лише змінити порядок слів в одному абзаці, "
        "не додаючи, не видаляючи і не змінюючи жодних слів, щоб створити природну фразу. "
        "Якщо так зробити не можна, залиш текст без змін і обери наявну іменникову фразу події.\n"
        "Поверни ЛИШЕ JSON: {\"links\":[{\"id\":0,\"paragraph\":0,\"text\":\"повний текст цього абзацу\","
        "\"anchor\":\"точна суцільна фраза з text\"}]}. Нумерація з нуля.\n\n"
        + json.dumps(requests, ensure_ascii=False)
    )
    try:
        raw = _aw()._chron_ai_call(prompt)
        data = _parse_json_obj(raw) or {}
    except Exception as exc:
        log.warning("chronicle objectiv: anchor editor failed (%s)", type(exc).__name__)
        return {}

    def tokens(text: str) -> list[str]:
        return sorted(w.lower() for w in re.findall(r"[А-ЯІЇЄҐа-яіїєґA-Za-z0-9]+(?:['’ʼ-][А-ЯІЇЄҐа-яіїєґA-Za-z0-9]+)*", text))

    out = {}
    links = data.get("links")
    if not isinstance(links, list):
        return {}
    for link in links:
        if not isinstance(link, dict):
            continue
        i, pi = link.get("id"), link.get("paragraph")
        if not isinstance(i, int) or i not in matched or not isinstance(pi, int):
            continue
        b = blocks[i]
        paras = [_natural_link_word_order(p) for p in b["paragraphs"]]
        if not (0 <= pi < len(paras)):
            continue
        text = " ".join(str(link.get("text") or "").split())
        anchor = " ".join(str(link.get("anchor") or "").split())
        original = paras[pi]
        if not text:
            text = original
        if tokens(text) != tokens(original):
            continue
        # Preserve punctuation, allowing only its movement with adjacent words.
        if sorted(re.findall(r"[^\w\s]", text)) != sorted(re.findall(r"[^\w\s]", original)):
            continue
        m = re.search(re.escape(anchor), text) if anchor else None
        if not m:
            continue
        words = anchor.split()
        if not (2 <= len(words) <= 6):
            continue
        if _BANNED_ANCHOR_RE.search(anchor) or _GENERIC_ANCHOR_RE.match(anchor):
            continue
        if anchor.count("(") != anchor.count(")") or anchor.count("«") != anchor.count("»"):
            continue
        before = text[:m.start()]
        prev = re.search(r"([А-ЯІЇЄҐа-яіїєґ]+)\s*$", before)
        if prev and prev.group(1).lower() in _LINK_PREPS:
            continue
        if (m.start() > 0 and text[m.start() - 1].isalnum()) or (m.end() < len(text) and text[m.end()].isalnum()):
            continue
        if words[-1].lower().strip(".,;:") in (_LINK_PREPS | _LINK_CONNECTIVES):
            continue
        paras[pi] = text
        out[i] = (matched[i]["url"], paras, pi, anchor)
    return out


# ------------------------------------------------------------------ candidate events assembly & deduplication
def _format_event_sources(ev: dict, family: str) -> str:
    """Format an event's official source posts for both the writer LLM and the per-block fact-checker."""
    aw = _aw()
    kyiv = aw.KYIV
    lines: list[str] = []
    seen_keys: set[str] = set()
    seen_titles: set[str] = set()
    for p in ev["posts"]:
        k = p.get("key") or p.get("link") or (p.get("title") or "")[:60]
        if k in seen_keys:
            continue
        seen_keys.add(k)
        title = fix_glued_words(" ".join((p.get("title") or "").split()))
        body = fix_glued_words(" ".join((p.get("content_text") or "").split()))[:1400]
        norm_t = re.sub(r"\W+", "", title.lower())[:50]
        if norm_t and norm_t in seen_titles and len(lines) >= 2:
            continue
        if norm_t:
            seen_titles.add(norm_t)
        dt = aw._item_dt(p)
        tm = dt.astimezone(kyiv).strftime("%d.%m %H:%M") if dt else ev["time_str"]
        src = _atk.fact_source_label(p, family) or aw._daily_src_label(p, family) or ev.get("source_label") or ""
        lines.append(f"[{tm}] Джерело: {src}\nЗаголовок: {title}\nТекст: {body}")
        if len(lines) >= 6:
            break
    return "\n---\n".join(lines)


_COMPETITOR_FEEDS = {
    "dumka", "objectiv", "2day", "nakypilo", "atn", "status-quo", "slk", "gwaramedia",
    "mykharkov", "infocity", "suspilne", "media", "sq", "kharkivtoday", "dumskaya",
}
_COMPETITOR_URL_RE = re.compile(
    r"dumka|objectiv|ob[iy]ekt|2day\.kh|kharkiv[-_]?today|nakypilo|atn\.ua|sq\.com\.ua|slk\.kh|"
    r"gwara|mykharkov|infocity|suspilne|dumskaya|slk[-_]|red-?post|media[-_]?port",
    re.I,
)


def _competitor_label(text: str) -> bool:
    aw = _aw()
    return bool(text and (aw._MEDIA_NAMES_RE.search(text) or _COMPETITOR_URL_RE.search(text)))


def _is_competitor_source(d: dict) -> bool:
    aw = _aw()
    fid = str(d.get("feed_id") or "").split(":")[-1].lower()
    label = " ".join(str(d.get(k) or "") for k in ("publisher", "feed_name"))
    if fid in _COMPETITOR_FEEDS:
        return True
    if aw._MEDIA_NAMES_RE.search(label) and not aw._OFFICIAL_WORD_RE.search(label):
        return True
    if _official_post(d):
        return False
    for k in ("canonical_url", "source_url"):
        u = str(d.get(k) or "")
        host = (urllib.parse.urlparse(u).hostname or "").lower()
        if not host or host in _SITE_HOSTS.values() or host in ("t.me", "telegram.me", "telegram.org"):
            continue
        if host.endswith(".gov.ua") or "city.kharkov.ua" in host or host.endswith("kharkivoda.gov.ua"):
            continue
        return True
    return False


def _is_competitor_photo(d: dict) -> bool:
    """Whether the photo taken from this post originates from another media outlet."""
    members = [d] + [m for m in (d.get("_members") or []) if isinstance(m, dict)]
    pick = d
    for m in members:
        if m.get("lead_image") or (m.get("images_json") or "[]") not in ("", "[]"):
            pick = m
            break
    if _is_competitor_source(pick):
        return True
    return _COMPETITOR_URL_RE.search(str(pick.get("lead_image") or "")) is not None


def _pick_event_photo(posts: list[dict], family: str) -> tuple[str, str]:
    """Pick and mirror the best relevant photo from THIS event's own source posts only."""
    aw = _aw()
    # Official and other non-media photos first; competitor media photos only as a last resort.
    ordered = sorted(posts, key=lambda p: 1 if _is_competitor_photo(p) else 0)
    for p in ordered:
        raw_url = aw._chron_event_photo(p)
        if not raw_url:
            continue
        mirrored = aw._mirror_one(raw_url)
        if mirrored:
            cap = fix_glued_words(aw.chronicle_photo_caption(p, family))
            return mirrored, cap
    return "", ""


_STRIKE_EVENT_RE = re.compile(
    r"дрон\w*|бпла|бпа|молн\w*|шахед\w*|ракет\w*|каб\w*|обстріл\w*|удар\w*|атак\w*|влучан\w*|приліт\w*",
    re.I,
)
_STRIKE_TARGET_RE = re.compile(
    r"авто\w*|машин\w*|підліт\w*|дитин\w*|16-річ|17-річ|24-річ|водій|немишлян\w*|нікополь\w*",
    re.I,
)


def _event_blob(ev: dict) -> str:
    parts = [ev.get("summary_hint") or ""]
    for p in ev.get("posts") or []:
        parts.append(p.get("title") or "")
        parts.append((p.get("content_text") or "")[:450])
    return " ".join(parts)


def _event_post_keys(ev: dict) -> set[str]:
    keys: set[str] = set()
    for p in ev.get("posts") or []:
        k = p.get("key") or p.get("link")
        if k:
            keys.add(str(k))
    return keys


def _events_same_story(a: dict, b: dict, family: str) -> bool:
    """True when two candidate chronicle events describe the SAME real-world event (or updates to it)."""
    if _event_post_keys(a) & _event_post_keys(b):
        return True

    blob_a = _event_blob(a)
    blob_b = _event_blob(b)
    loc_a = _atk.locations(blob_a, family)
    loc_b = _atk.locations(blob_b, family)
    places_a = set(loc_a.get("districts") or []) | set(loc_a.get("towns") or [])
    places_b = set(loc_b.get("districts") or []) | set(loc_b.get("towns") or [])

    if places_a and places_b and not (places_a & places_b) and not _atk._towns_overlap(places_a, places_b):
        return False

    stems_a = _content_stems(blob_a[:900])
    stems_b = _content_stems(blob_b[:900])
    if not stems_a or not stems_b:
        return False
    shared = stems_a & stems_b
    small = min(len(stems_a), len(stems_b))

    same_place = bool(places_a and places_b and ((places_a & places_b) or _atk._towns_overlap(places_a, places_b)))
    if same_place:
        if _STRIKE_EVENT_RE.search(blob_a) and _STRIKE_EVENT_RE.search(blob_b):
            if len(shared) >= 1 or (a.get("kind") == "attack" and b.get("kind") == "attack"):
                return True
        if len(shared) >= 3 and (len(shared) / small) >= 0.40:
            return True

    if _STRIKE_EVENT_RE.search(blob_a) and _STRIKE_EVENT_RE.search(blob_b):
        t_a = set(m.group(0).lower()[:6] for m in _STRIKE_TARGET_RE.finditer(blob_a))
        t_b = set(m.group(0).lower()[:6] for m in _STRIKE_TARGET_RE.finditer(blob_b))
        if len(t_a & t_b) >= 2:
            return True

    if len(shared) >= 3 and (len(shared) / small) >= 0.35:
        return True
    if len(shared) >= 2 and small <= 5 and (len(shared) / small) >= 0.50:
        return True

    return False


def _event_photo_is_competitor(ev: dict) -> bool:
    url = ev.get("photo_url") or ""
    if not url:
        return False
    if _COMPETITOR_URL_RE.search(url):
        return True
    cap = ev.get("photo_cap") or ""
    credit = cap.rsplit("Фото:", 1)[1].strip() if "Фото:" in cap else ""
    aw = _aw()
    if credit and any(label and label.lower() in credit.lower() for label in _SITE_LABELS.values()):
        return False
    if credit and _media_credit(credit):
        return True
    # Verify against the source post that supplied this caption when credits are absent.
    for p in ev.get("posts") or []:
        if _is_competitor_photo(p):
            try:
                if fix_glued_words(aw.chronicle_photo_caption(p, ev.get("_family") or "")) == fix_glued_words(cap) and cap:
                    return True
            except Exception:
                pass
    if credit and _official_credit(credit):
        return False
    img_posts = [p for p in ev.get("posts") or [] if p.get("lead_image") or (p.get("images_json") or "[]") not in ("", "[]")]
    return bool(img_posts) and all(_is_competitor_photo(p) for p in img_posts)


def _official_credit(credit: str) -> bool:
    return bool(_aw()._OFFICIAL_WORD_RE.search(credit))


def _media_credit(credit: str) -> bool:
    return bool(_aw()._is_media_part(credit)) or bool(_COMPETITOR_URL_RE.search(credit))



_NEW_DEVELOPMENT_RE = re.compile(
    r"повторн|другий\s+\S{0,2}приліт|вдруге\s+(?:вдар|атакув|поціл)|ще\s+один\s+(?:удар|приліт)|повторного\s+удару",
    re.I,
)


def _development_time(posts: list[dict], base):
    """Latest time among posts that report a new development of the same event."""
    aw = _aw()
    best = None
    for p in posts or []:
        blob = (p.get("title") or "") + " " + (p.get("content_text") or "")[:240]
        if not _NEW_DEVELOPMENT_RE.search(blob):
            continue
        dt = aw._item_dt(p)
        if dt is None or (base is not None and dt <= base):
            continue
        if best is None or dt > best:
            best = dt
    return best


def _apply_development_times(events: list[dict]) -> None:
    for ev in events:
        dt = _development_time(ev.get("posts") or [], ev.get("dt"))
        if dt is None:
            continue
        ev["dt"] = dt
        ev["time_str"] = dt.astimezone(_aw().KYIV).strftime("%H:%M")


def _merge_two_events(a: dict, b: dict, family: str, start: datetime) -> dict:
    """Fold event b into event a, keeping all unique posts sorted chronologically."""
    aw = _aw()
    seen_keys: set[str] = set()
    merged_posts: list[dict] = []
    for p in (a.get("posts") or []) + (b.get("posts") or []):
        k = str(p.get("key") or p.get("link") or (p.get("title") or "")[:80])
        if k in seen_keys:
            continue
        seen_keys.add(k)
        merged_posts.append(p)
    merged_posts.sort(key=lambda p: aw._item_dt(p) or start)

    dt_a = a.get("dt") or start
    dt_b = b.get("dt") or start
    dt = min(dt_a, dt_b)
    dt = _development_time(merged_posts, dt) or dt

    srcs: list[str] = []
    for s in (a.get("source_label") or "", b.get("source_label") or ""):
        for part in s.split(";"):
            p_clean = part.strip()
            if p_clean and p_clean not in srcs:
                srcs.append(p_clean)
    src_lbl = "; ".join(srcs)

    first, second = a, b
    if _event_photo_is_competitor(a) and b.get("photo_url") and not _event_photo_is_competitor(b):
        first, second = b, a
    photo_url = first.get("photo_url") or second.get("photo_url") or ""
    photo_cap = first.get("photo_cap") if first.get("photo_url") else (second.get("photo_cap") or "")
    if not photo_url:
        photo_url, photo_cap = _pick_event_photo(merged_posts, family)

    merged = {
        **a,
        "kind": "attack" if ("attack" in (a.get("kind"), b.get("kind"))) else "news",
        "dt": dt,
        "time_str": dt.astimezone(aw.KYIV).strftime("%H:%M"),
        "posts": merged_posts,
        "source_label": src_lbl,
        "photo_url": photo_url,
        "photo_cap": fix_glued_words(photo_cap),
    }
    merged["sources_text"] = _format_event_sources(merged, family)
    return merged


def _merge_duplicate_events(events: list[dict], family: str, start: datetime) -> list[dict]:
    """Merge candidate events that refer to the same real-world event into ONE block."""
    merged: list[dict] = []
    for ev in events:
        target_idx: int | None = None
        for i, existing in enumerate(merged):
            if _events_same_story(existing, ev, family):
                target_idx = i
                break
        if target_idx is not None:
            merged[target_idx] = _merge_two_events(merged[target_idx], ev, family, start)
        else:
            merged.append(ev)

    changed = True
    while changed and len(merged) > 1:
        changed = False
        i = 0
        while i < len(merged):
            j = i + 1
            while j < len(merged):
                if _events_same_story(merged[i], merged[j], family):
                    merged[i] = _merge_two_events(merged[i], merged[j], family, start)
                    merged.pop(j)
                    changed = True
                else:
                    j += 1
            i += 1

    for idx, ev in enumerate(merged, start=1):
        ev["id"] = f"b{idx}"
    return merged



_ROUTINE_TRANSPORT_RE = re.compile(
    r"замін\w*\s+автобус|замінять\s+автобус|частково\s+замін|на\s+час\s+ремонту|ремонт\w*\s+енергообладнан",
    re.I,
)
_BLACKOUT_TRANSPORT_RE = re.compile(
    r"(?:трамва|тролейбус|метро|електротранспорт).{0,160}(?:блекаут|знеструмлен|відновл|виход\w*\s+на\s+маршрут|поновлю)"
    r"|(?:блекаут|знеструмлен).{0,160}(?:трамва|тролейбус|метро|електротранспорт)",
    re.I | re.S,
)


def _routine_transport(d: dict) -> bool:
    title = d.get("title") or ""
    return bool(_ROUTINE_TRANSPORT_RE.search(title))


def _blackout_transport(ev: dict) -> bool:
    if ev.get("kind") != "news":
        return False
    posts = ev.get("posts") or []
    blob = " ".join((p.get("title") or "") + " " + (p.get("content_text") or "")[:300] for p in posts)
    return bool(_BLACKOUT_TRANSPORT_RE.search(blob)) and not any(_routine_transport(p) for p in posts)


def _merge_blackout_transport(events: list[dict], family: str, start: datetime) -> list[dict]:
    """Posts about restoring trams, trolleybuses and metro after a blackout are one recovery story."""
    out: list[dict] = []
    first: int | None = None
    for ev in events:
        if _blackout_transport(ev):
            if first is None:
                first = len(out)
                out.append(ev)
            else:
                out[first] = _merge_two_events(out[first], ev, family, start)
            continue
        out.append(ev)
    return out


def collect_events(
    region: str,
    family: str,
    pool: list[dict],
    news_pool: list[dict],
    now: datetime,
    day: date,
    d0: datetime,
    start: datetime,
    cfg: dict | None = None,
    conn=None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Collect candidate events (attacks + main daily news), merge duplicates, and exclude routine minor items.
    Returns (events, attack_cs, selected_news)."""
    aw = _aw()
    thin: list[dict] = []
    src_pool = news_pool if news_pool is not None else pool

    def _strip_non_events(items: list[dict] | None) -> list[dict]:
        out: list[dict] = []
        for d in items or []:
            if is_commentary(d) or is_recap(d):
                continue
            members = d.get("_members") or []
            if members and any(is_commentary(m) or is_recap(m) for m in members if isinstance(m, dict)):
                d = {**d, "_members": [m for m in members if not (is_commentary(m) or is_recap(m))]}
            out.append(d)
        return out

    deferred_stats = [
        d for d in (src_pool or [])
        if not is_routine_minor(d) and is_official_one_line_stats(d)
    ]
    pool = _strip_non_events(pool)
    src_pool = _strip_non_events(src_pool)
    att = aw._chronicle_attacks(region, family, pool, now, cfg, conn, thin_out=thin)
    cs = list(att["cs"]) if att else []

    if not cs and thin:
        for c in thin:
            if not _atk.non_attack_reason(c) and not _atk.junk_attack_reason(c, family):
                cs.append(c)

    raw_news = aw.select_daily_news(src_pool, day, d0, start, cs, region, limit=24)
    news = [n for n in raw_news if not is_non_event(n)][:12]

    day_updates = [u for u in aw.chronicle_later_updates(cs, news, pool, day) if not (is_commentary(u) or is_recap(u))]

    events: list[dict] = []
    idx = 0

    for c in cs:
        posts = _atk.flatten(c)
        if not posts and c.get("rep"):
            posts = [c["rep"]]
        posts = [p for p in posts if not is_non_event(p)]
        if not posts:
            continue
        idx += 1
        posts = sorted(posts, key=lambda p: aw._item_dt(p) or start)
        c_places = _atk.cluster_place_keys(c, family)
        for u in day_updates:
            if any((u.get("key") and u.get("key") == p.get("key")) for p in posts):
                continue
            u_blob = (u.get("title") or "") + " " + (u.get("content_text") or "")[:400]
            if c_places and any(pl in u_blob.lower() for pl in c_places):
                posts.append(u)
        posts = sorted(posts, key=lambda p: aw._item_dt(p) or start)
        dt = c.get("dt") or (aw._item_dt(posts[0]) if posts else start)
        src_lbl = _atk.merged_source_label(c, family) or c.get("src") or ""
        photo_url, photo_cap = _pick_event_photo(posts, family)
        ev = {
            "id": f"b{idx}",
            "kind": "attack",
            "dt": dt,
            "time_str": dt.astimezone(aw.KYIV).strftime("%H:%M"),
            "posts": posts,
            "source_label": src_lbl,
            "cluster": c,
            "photo_url": photo_url,
            "photo_cap": photo_cap,
            "summary_hint": c.get("line") or "",
        }
        ev["sources_text"] = _format_event_sources(ev, family)
        events.append(ev)

    events = _merge_duplicate_events(events, family, start)

    remaining_slots = max(0, MAX_BLOCKS - len(events))
    # news is chronological: when slots run out, drop the least important items,
    # routine transport first, not simply the latest ones (31.12: the 19:22 liberation was cut).
    if len(news) > remaining_slots:
        ranked = sorted(news, key=lambda n: (_routine_transport(n), 0 if aw._morning_attack_summary(n) else 1, -aw._daily_score(n)))
        # A second post of the post-blackout transport recovery is folded into the kept
        # recovery block later, so it must not take a slot from another event.
        primary, extra, seen_recovery = [], [], False
        for n in ranked:
            if _blackout_transport({"kind": "news", "posts": [n]}):
                if seen_recovery:
                    extra.append(n)
                    continue
                seen_recovery = True
            primary.append(n)
        ranked = primary + extra
        chosen = {id(n) for n in ranked[:remaining_slots]}
        kept_news = [n for n in news if id(n) in chosen]
    else:
        kept_news = list(news)
    for n in kept_news:
        idx += 1
        posts = [n]
        n_places = aw._daily_places(n)
        for u in day_updates:
            if u.get("key") == n.get("key"):
                continue
            u_places = aw._daily_places(u)
            if n_places and u_places and (n_places & u_places) and aw._tok_overlap(n.get("title") or "", u.get("title") or "") >= 0.3:
                posts.append(u)
        posts = sorted(posts, key=lambda p: aw._item_dt(p) or start)
        dt = aw._item_dt(n) or start
        src_lbl = aw._daily_src_label(n, family)
        photo_url, photo_cap = _pick_event_photo(posts, family)
        ev = {
            "id": f"b{idx}",
            "kind": "news",
            "dt": dt,
            "time_str": dt.astimezone(aw.KYIV).strftime("%H:%M"),
            "posts": posts,
            "source_label": src_lbl,
            "item": n,
            "photo_url": photo_url,
            "photo_cap": photo_cap,
            "summary_hint": n.get("title") or "",
        }
        ev["sources_text"] = _format_event_sources(ev, family)
        events.append(ev)

    events = _merge_duplicate_events(events, family, start)
    events = _merge_blackout_transport(events, family, start)
    # A later post of the same post-blackout transport recovery may have lost its slot in ranking:
    # fold it into the kept recovery block instead of losing its details.
    for ev in events:
        if not _blackout_transport(ev):
            continue
        have = {p.get("key") for p in ev["posts"]}
        for n in news:
            if n.get("key") in have or n in kept_news:
                continue
            if _blackout_transport({"kind": "news", "posts": [n]}):
                ev["posts"].append(n)
                have.add(n.get("key"))
        ev["posts"].sort(key=lambda p: aw._item_dt(p) or start)

    # On a quiet day, allow one short statistical report from an official institution.
    if len(events) < _FEW_EVENTS and deferred_stats and len(events) < MAX_BLOCKS:
        allowed = aw.select_daily_news(deferred_stats, day, d0, start, cs, region, limit=12)
        if allowed:
            n = allowed[0]
            dt = aw._item_dt(n) or start
            photo_url, photo_cap = _pick_event_photo([n], family)
            ev = {
                "id": f"b{len(events) + 1}",
                "kind": "news",
                "dt": dt,
                "time_str": dt.astimezone(aw.KYIV).strftime("%H:%M"),
                "posts": [n],
                "source_label": aw._daily_src_label(n, family),
                "item": n,
                "photo_url": photo_url,
                "photo_cap": photo_cap,
                "summary_hint": n.get("title") or "",
                "official_stats": True,
            }
            ev["sources_text"] = _format_event_sources(ev, family)
            events = _merge_duplicate_events(events + [ev], family, start)
            kept_news = kept_news + [n]

    events = events[:MAX_BLOCKS]
    _apply_development_times(events)
    return events, cs, kept_news


# ------------------------------------------------------------------ LLM generation & deterministic fallbacks
_TIME_PREFIX_RE = re.compile(
    r"^(?:О\s+\d{1,2}[:.]\d{2}\s+(?:повідомили|стало відомо)[:.,—–-]?\s*|"
    r"\d{1,2}[:.]\d{2}\s*[:—–-]\s*)",
    re.I,
)
_FENCE_RE = re.compile(r"^(?:" + chr(96) * 3 + r")(?:json)?\s*|\s*(?:" + chr(96) * 3 + r")$", re.S)


def _clean_para(text: str) -> str:
    t = " ".join((text or "").split()).strip()
    t = _TIME_PREFIX_RE.sub("", t).strip()
    t = re.sub(r"\s*https?://\S+", "", t).strip()
    t = _aw().strip_media_attribution(t)
    t = fix_glued_words(t)
    return t


def _clean_h2(text: str) -> str:
    t = " ".join((text or "").split()).strip().rstrip(".")
    t = _TIME_PREFIX_RE.sub("", t).strip()
    t = fix_glued_words(t)
    return t


def _parse_json_obj(raw: str | None) -> dict | None:
    if not raw:
        return None
    s = _FENCE_RE.sub("", raw.strip()).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def _fallback_block(ev: dict, family: str) -> dict:
    """Clean deterministic block when LLM is unavailable (e.g. offline tests)."""
    aw = _aw()
    p0 = ev["posts"][0]
    raw_title = " ".join((p0.get("title") or "").split()).rstrip(".")
    content = p0.get("content_text") or ""
    if ev["kind"] == "attack":
        hint = _clean_para(ev.get("summary_hint") or raw_title)
        h2 = _clean_h2(_atk.complete_headline(raw_title or hint, 95))
    else:
        hint = ""
        h2 = _clean_h2(_atk.complete_headline(raw_title, 120))

    # Preserve line boundaries as sentence boundaries and discard bare date/time lines.
    pieces: list[str] = []
    for line in content.splitlines() or [content]:
        line = " ".join(line.split()).strip()
        if not line or re.fullmatch(r"\d{1,2}(?:[.:]\d{2})?|(?:\d{1,2}\s+\w+)|https?://\S+", line):
            continue
        line = re.sub(r"https?://\S+", "", line).strip()
        for sent in aw._sentences(line):
            sent = " ".join(str(sent).split()).strip()
            if not sent:
                continue
            if sent[-1] not in ".!?»\"":
                sent += "."
            norm = re.sub(r"\W+", "", sent.lower())
            if any(norm == re.sub(r"\W+", "", x.lower()) for x in pieces):
                continue
            pieces.append(sent)

    chosen: list[str] = []
    limit = 900 if ev["kind"] == "attack" else 600
    for sent in pieces:
        if chosen and len(" ".join(chosen + [sent])) > limit:
            break
        chosen.append(sent)
        if len(chosen) >= (5 if ev["kind"] == "attack" else 3):
            break
    body = " ".join(chosen).strip() or hint or raw_title
    if ev["kind"] == "attack":
        for extra in ev["posts"][1:]:
            for sent in aw._sentences(" ".join((extra.get("content_text") or "").split())):
                sent = " ".join(str(sent).split()).strip()
                if sent and sent.lower().rstrip(".") not in body.lower():
                    if len(body) + len(sent) < 1000:
                        body += " " + sent
                    break

    src = (ev.get("source_label") or "").strip()
    # Append attribution only when it can be written grammatically.
    if src and src.lower()[:8] not in body.lower():
        low = src.lower()
        verb = ""
        subject = src
        if re.match(r"(?:міський голова|голова|мер|начальник)\b", low, re.I):
            verb = "повідомив"
            subject = src[0].lower() + src[1:]
        elif re.search(r"(?:поліція|прокуратура|міська рада|міськрада|адміністрація|ова|рва|служба)\b", low):
            verb = "повідомила"
        elif re.search(r"(?:дснс|гунп|військові|рятувальники)\b", low):
            verb = "повідомили"
        if verb:
            body = body.rstrip(".") + f". Про це {verb} {subject}."
    paras, _ = validate_and_repair_paragraphs([_clean_para(body)])
    return {"h2": h2, "paragraphs": paras or [_clean_para(body)], "anchor_hint": ""}


def _generate_blocks_llm(events: list[dict], family: str, day: date) -> dict[str, dict]:
    """Generate Objectiv-style h2 + 1-3 paragraphs for all events in ONE LLM call."""
    aw = _aw()
    day_str = f"{day.day} {aw.MONTHS_GEN[day.month - 1]} {day.year} року"
    reg_loc = _REGION_LOC.get(family, "")
    blocks_input = []
    for ev in events:
        blocks_input.append(
            f"=== BLOCK {ev['id']} (час: {ev['time_str']}, тип: {ev['kind']}) ===\n{ev['sources_text']}"
        )
    prompt = (
        f"Ти редактор українського регіонального новинного сайту ({reg_loc}). "
        f"Сьогодні {day_str}, 20:00. Напиши блоки для щоденної хроніки подій у стилі «Об’єктив» "
        f"ЛИШЕ за наведеними сирими постами-джерелами для кожного блоку.\n\n"
        "СУВОРІ ПРАВИЛА ДЛЯ КОЖНОГО БЛОКУ:\n"
        "1. h2: інформативний новинний підзаголовок для цієї події (50–100 символів, без крапки в кінці, "
        "без часу на початку, без рубрик на кшталт «Події дня»).\n"
        "2. paragraphs: масив з 1–3 коротких абзаців (ЗАГАЛОМ щонайменше 2 повноцінні речення в блоці) живою, "
        "грамотною журналістською українською мовою. НЕ починай абзац із «О HH:MM повідомили:» чи часу — "
        "час стоїть окремо над блоком.\n"
        "3. Вплітай посилання на офіційне джерело природно всередину речення («повідомили в ДСНС», "
        "«за даними міського голови Ігоря Терехова, …», «у поліції зазначили»). НІКОЛИ не пиши обірваних "
        "фрагментів із крапкою на кшталт «За даними районної військової адміністрації.» — після ввідної "
        "конструкції ставиться кома і продовжується речення. НЕ став джерело в дужках і НЕ згадуй медіа.\n"
        "4. Якщо в джерелі є влучна пряма цитата посадовця чи відомства, додай 1 коротку дослівну цитату в «лапках».\n"
        "5. Якщо в блоці кілька постів (оновлення події), об'єднай їх хронологічно в одну зв'язну історію "
        "(«Згодом…», «За уточненими даними…»), використовуй останні підтверджені цифри, не дублюй застарілі.\n"
        "6. Анонси відключень світла/води НА СЬОГОДНІ (наприклад, «сьогодні з 13:00 буде відключення») переписуй "
        "у МИНУЛОМУ часі, оскільки зараз уже 20:00 («сьогодні з 13:00 не було світла…», «запроваджували графік…»), "
        "а не «не буде».\n"
        "7. Загальноукраїнський контекст згадуй ЛИШЕ якщо він прямо пояснює місцевий наслідок у джерелі "
        "(наприклад, обстріли в суміжних регіонах спричинили блекаут), максимум одним реченням усередині блоку.\n"
        "8а. Атака попереднього вечора або ночі та повідомлення прокуратури чи влади про неї — звичайна подія " "щоденної хроніки. У заголовку й тексті прямо вкажи дату атаки, якщо вона сталася не сьогодні, і збережи " "назви місць та кількість постраждалих.\n"
        "8. Точність дат і фактів: ніколи не видавай подію попереднього дня за сьогоднішню; не додавай бекграунд "
        "старіший за 7 днів; НЕ вигадуй жодної цифри, вулиці, району, зброї, імені чи постраждалого, яких немає "
        "в джерелах саме цього блоку. Ніяких фраз-заповнювачів («деталі уточнюються», «інформація уточнюється»).\n"
        "9. НЕ вставляй сирі інтернет-адреси (https://...) і перевіряй пробіли між усіма словами.\n"
        "10. anchor_hint: суцільна природна іменникова фраза у прямому граматичному порядку (наприклад, «ялинку на вежі в Куп’янську»), коротка змістовна ключова фраза (2–5 слів) дослівно з одного твого абзацу, яка називає "
        "конкретну суть події (для внутрішнього посилання). НІКОЛИ не роби анкором загальні слова на кшталт "
        "«у Харківській області», «у Харкові», «читайте», «тут», «детальніше».\n\n"
        "Поверни ЛИШЕ валідний JSON без markdown:\n"
        '{"blocks": [{"id": "b1", "h2": "...", "paragraphs": ["...", "..."], "anchor_hint": "..."}]}\n\n'
        + "\n\n".join(blocks_input)
    )
    try:
        raw = aw._chron_ai_call(prompt)
    except Exception as exc:
        log.warning("chronicle objectiv: block generation LLM failed (%s)", type(exc).__name__)
        return {}
    obj = _parse_json_obj(raw)
    if not obj or not isinstance(obj.get("blocks"), list):
        return {}
    out: dict[str, dict] = {}
    for b in obj["blocks"]:
        if not isinstance(b, dict) or not b.get("id"):
            continue
        h2 = _clean_h2(str(b.get("h2") or ""))
        raw_paras = [_clean_para(str(p)) for p in (b.get("paragraphs") or []) if _clean_para(str(p))]
        paras, _ = validate_and_repair_paragraphs(raw_paras)
        if h2 and paras:
            out[str(b["id"])] = {
                "h2": h2,
                "paragraphs": paras[:3],
                "anchor_hint": fix_glued_words(str(b.get("anchor_hint") or "").strip()),
            }
    return out


def _repair_block_llm(ev: dict, h2: str, paragraphs: list[str], issues: list[str], family: str, day: date) -> dict | None:
    """Repair ONE fact-check- or quality-rejected block against its own sources (bounded to 1 call)."""
    aw = _aw()
    day_str = f"{day.day} {aw.MONTHS_GEN[day.month - 1]} {day.year} року"
    prompt = (
        f"Ти редактор новин ({day_str}, 20:00). Перевірка відхилила цей блок хроніки.\n"
        "ЗАУВАЖЕННЯ ФАКТЧЕКЕРА:\n- " + "\n- ".join(issues) + "\n\n"
        f"ПОПЕРЕДНЯ ВЕРСІЯ:\nЗаголовок: {h2}\nТекст:\n" + "\n".join(paragraphs) + "\n\n"
        "СИРІ ПОСТИ-ДЖЕРЕЛА (єдина дозволена основа):\n" + ev["sources_text"] + "\n\n"
        "Виправ УСІ зауваження, прибери все непідтверджене, зроби щонайменше 2 повноцінні зв'язні речення "
        "без обірваних фраз («За даними… .»), без «О HH:MM повідомили:» та без фраз-заповнювачів. "
        'Поверни ЛИШЕ JSON: {"h2": "...", "paragraphs": ["..."], "anchor_hint": "..."}'
    )
    try:
        raw = aw._chron_ai_call(prompt)
    except Exception as exc:
        log.warning("chronicle objectiv: repair LLM failed for %s (%s)", ev["id"], type(exc).__name__)
        return None
    obj = _parse_json_obj(raw)
    if not obj:
        return None
    nh2 = _clean_h2(str(obj.get("h2") or ""))
    raw_paras = [_clean_para(str(p)) for p in (obj.get("paragraphs") or []) if _clean_para(str(p))]
    nparas, _ = validate_and_repair_paragraphs(raw_paras)
    if not nh2 or not nparas:
        return None
    return {"h2": nh2, "paragraphs": nparas[:3], "anchor_hint": fix_glued_words(str(obj.get("anchor_hint") or "").strip())}


def _rescue_attack_block(b: dict, family: str, day: date, issues: list[str]) -> tuple[dict | None, list[str]]:
    """One final, fact-checked attempt to retain an important attack block."""
    aw = _aw()
    official = [p for p in b.get("posts") or [] if _official_post(p)]
    # Prefer a single official report so the final draft does not mix details from several messages.
    candidates: list[dict] = []
    if official:
        ranked = sorted(official, key=lambda p: (
            bool(_CASUALTIES_RE.search((p.get("title") or "") + " " + (p.get("content_text") or ""))),
            "прокуратур" in str(p.get("publisher") or "").lower(),
        ), reverse=True)
        one = dict(b)
        one["posts"] = [ranked[0]]
        one["sources_text"] = _format_event_sources(one, family)
        candidates.append(one)
    if not candidates or candidates[0]["sources_text"] != b["sources_text"]:
        candidates.append(b)

    last_issues = issues
    for ev in candidates[:1]:
        notes = [
            "Напиши блок заново, коротко і просто. Не використовуй попереднє формулювання.",
            "Це атака, про яку повідомили в межах доби; сам факт, що атака сталася попереднього вечора, "
            "не є помилкою, якщо в заголовку та тексті правильно вказана її дата.",
            "Перше речення: повне речення із суб'єктом, дієсловом, датою і місцем атаки. "
            "Друге: загиблі й поранені та/або початок розслідування чи інші підтверджені наслідки.",
            *issues,
        ]
        rep_b = _repair_block_llm(ev, "", [], notes, family, day)
        if not rep_b:
            continue
        ok, iss = aw.run_fact_check("daily", rep_b["h2"], "\n".join(rep_b["paragraphs"]), ev["sources_text"])
        if ok:
            log.info("chronicle %s %s: attack block %s retained after final repair", family, day.isoformat(), b["id"])
            return rep_b, []
        last_issues = iss
    return None, last_issues


def _fallback_head(passed: list[dict], family: str, day: date) -> tuple[str, str]:
    """Deterministic title + Objectiv-style lead built ONLY from passed blocks."""
    aw = _aw()
    pref = aw.daily_title_prefix(family, day)
    ordered_for_title = sorted(passed, key=lambda b: (0 if b["kind"] == "attack" else 1))
    budget = max(35, aw.DAILY_TITLE_MAX_HARD - len(pref) - 2)
    parts = []
    for b in ordered_for_title[:2]:
        h = b["h2"].split(":", 1)[0].strip()
        h = _atk.complete_headline(h, min(55, budget)) if len(h) > min(55, budget) else h
        if h:
            parts.append(aw._daily_lower_first(h))
    if len(parts) == 2 and len(" та ".join(parts)) > budget:
        parts = parts[:1]
    tail = " та ".join(parts) if parts else "головні події доби"
    if len(pref + tail) > aw.DAILY_TITLE_MAX_HARD:
        words = tail.split()
        while len(words) > 2 and len(pref + " ".join(words)) > aw.DAILY_TITLE_MAX_HARD:
            words.pop()
        tail = " ".join(words)
    title = fix_glued_words((pref + tail).rstrip(".,;: "))

    reg_loc = _REGION_LOC.get(family, "")
    lead_bits = [aw._daily_lower_first(b["h2"].rstrip(".")) for b in passed[:6]]
    lead = fix_glued_words(f"Основні новини доби {reg_loc}: " + "; ".join(lead_bits) + ".")
    return title, lead


def _generate_head_llm(passed: list[dict], family: str, day: date, issues: list[str] | None = None) -> tuple[str, str] | None:
    """Generate headline + Objectiv-style lead paragraph strictly from the passed blocks."""
    aw = _aw()
    pref = aw.daily_title_prefix(family, day)
    reg_loc = _REGION_LOC.get(family, "")
    block_summaries = "\n".join(
        f"- [{b['time_str']}] {b['h2']}: {b['paragraphs'][0][:260]}"
        for b in passed
    )
    fix_note = ""
    if issues:
        fix_note = "\nВИПРАВ ЗАУВАЖЕННЯ ФАКТЧЕКЕРА:\n- " + "\n- ".join(issues) + "\n"
    prompt = (
        f"Напиши заголовок і один вступний абзац (лід) для вечірньої хроніки дня ({reg_loc}) "
        f"ЛИШЕ на основі наведених нижче перевірених блоків.\n"
        f"1. title: має починатися ТОЧНО з «{pref}» і далі називати 2–3 головні події дня "
        f"одним завершеним реченням (до 135 символів загалом, ніколи не обривати фразу, без трикрапок).\n"
        f"2. lead: ОДИН абзац у стилі «Основні новини доби {reg_loc}: …; …; … .», що коротко "
        f"перелічує головні події з блоків нижче через крапку з комою.\n"
        f"3. Не додавай ЖОДНОГО факту, цифри чи місця, яких немає в блоках нижче.\n"
        + fix_note
        + "\nПЕРЕВІРЕНІ БЛОКИ:\n" + block_summaries + "\n\n"
        'Поверни ЛИШЕ JSON без markdown: {"title": "...", "lead": "..."}'
    )
    try:
        raw = aw._chron_ai_call(prompt)
    except Exception as exc:
        log.warning("chronicle objectiv: head LLM failed (%s)", type(exc).__name__)
        return None
    obj = _parse_json_obj(raw)
    if not obj:
        return None
    t = fix_glued_words(" ".join(str(obj.get("title") or "").split()).strip())
    l = fix_glued_words(" ".join(str(obj.get("lead") or "").split()).strip())
    if not t or not l:
        return None
    t = aw.apply_daily_title_variant(t, family, day).rstrip(".")
    return t, l


# ------------------------------------------------------------------ main per-block chronicle builder
def build_objectiv_chronicle(
    region: str,
    family: str,
    pool: list[dict],
    now: datetime,
    cfg: dict | None = None,
    conn=None,
    news_pool: list[dict] | None = None,
) -> dict | None:
    """Build the 20:00 Objectiv-style daily chronicle with per-block fact-checking, dedup, and internal links."""
    aw = _aw()
    win = aw._chron_window(now)
    if win is None:
        return None
    day, d0, start = win

    events, attack_cs, selected_news = collect_events(
        region, family, pool, news_pool if news_pool is not None else pool,
        now, day, d0, start, cfg, conn,
    )
    if len(events) < aw.DAILY_NEWS_QUIET_MIN and not any(e["kind"] == "attack" and len(e.get("posts") or []) >= 2 for e in events):
        log.info(
            "chronicle %s %s: too few events (%d); not emitted",
            region, day.isoformat(), len(events),
        )
        return None

    generated = _generate_blocks_llm(events, family, day)
    draft_blocks: list[dict] = []
    for ev in events:
        g = generated.get(ev["id"]) or _fallback_block(ev, family)
        paras, _ = validate_and_repair_paragraphs(g["paragraphs"])
        if not paras:
            continue
        draft_blocks.append({**ev, **g, "paragraphs": paras})

    fc_on = aw.fact_check_active()
    passed: list[dict] = []
    for b in draft_blocks:
        if is_short_one_sentence(b["paragraphs"]) and len(b["sources_text"]) > 120 and not b.get("official_stats"):
            if fc_on:
                rep_s = _repair_block_llm(
                    b, b["h2"], b["paragraphs"],
                    ["Блок занадто короткий (лише одне речення). Розшир його до 2 повноцінних новинних речень лише на основі джерела."],
                    family, day,
                )
                if rep_s and not is_short_one_sentence(rep_s["paragraphs"]):
                    b = {**b, **rep_s}
            if is_short_one_sentence(b["paragraphs"]):
                log.info("chronicle %s %s: dropping short one-sentence block %s (%s)", region, day.isoformat(), b["id"], b["h2"][:60])
                continue

        if fc_on:
            body_txt = "\n".join(b["paragraphs"])
            ok, issues = aw.run_fact_check("daily", b["h2"], body_txt, b["sources_text"])
            if not ok and aw._fc_unavailable(issues):
                aw._CHRON_OUTCOME["failed"] = True
                log.warning("chronicle %s %s: fact-check unavailable on block %s; aborting", region, day.isoformat(), b["id"])
                return None
            if not ok:
                log.info("chronicle %s %s: block %s rejected (%s); attempting 1 repair", region, day.isoformat(), b["id"], "; ".join(issues)[:180])
                rep = _repair_block_llm(b, b["h2"], b["paragraphs"], issues, family, day)
                if rep:
                    ok2, issues2 = aw.run_fact_check("daily", rep["h2"], "\n".join(rep["paragraphs"]), b["sources_text"])
                    if not ok2 and aw._fc_unavailable(issues2):
                        aw._CHRON_OUTCOME["failed"] = True
                        return None
                    if ok2:
                        b = {**b, **rep}
                        ok = True
                    else:
                        log.warning("chronicle %s %s: block %s dropped after repair (%s)", region, day.isoformat(), b["id"], "; ".join(issues2)[:180])
                else:
                    log.warning("chronicle %s %s: block %s dropped (repair failed)", region, day.isoformat(), b["id"])
            if not ok and (b.get("kind") == "attack" or any(
                _official_post(p) and _protected_attack_report(p) and
                _CASUALTIES_RE.search((p.get("title") or "") + " " + (p.get("content_text") or "")[:420])
                for p in b.get("posts") or []
            )):
                rescued, rescue_issues = _rescue_attack_block(b, family, day, issues)
                if rescued:
                    b = {**b, **rescued}
                    ok = True
                elif aw._fc_unavailable(rescue_issues):
                    aw._CHRON_OUTCOME["failed"] = True
                    return None
                else:
                    log.warning("chronicle %s %s: final attack repair rejected for %s (%s)",
                                region, day.isoformat(), b["id"], "; ".join(rescue_issues)[:180])
            if ok:
                passed.append(b)
        else:
            passed.append(b)

    if len(passed) < aw.DAILY_NEWS_QUIET_MIN and not any(b["kind"] == "attack" for b in passed):
        aw._CHRON_OUTCOME["failed"] = True
        log.warning("chronicle %s %s: only %d block(s) passed fact-check; not emitted", region, day.isoformat(), len(passed))
        return None

    passed.sort(key=lambda b: b["dt"], reverse=True)

    head_pair = _generate_head_llm(passed, family, day) or _fallback_head(passed, family, day)
    title, lead = head_pair
    if fc_on:
        combined_sources = "\n===\n".join(
            f"[{b['time_str']}] {b['h2']}\n" + "\n".join(b["paragraphs"])
            for b in passed
        )
        ok_h, issues_h = aw.run_fact_check("daily", title, lead, combined_sources)
        if not ok_h and aw._fc_unavailable(issues_h):
            aw._CHRON_OUTCOME["failed"] = True
            return None
        if not ok_h:
            rep_h = _generate_head_llm(passed, family, day, issues=issues_h)
            if rep_h:
                title2, lead2 = rep_h
                ok_h2, issues_h2 = aw.run_fact_check("daily", title2, lead2, combined_sources)
                if not ok_h2 and aw._fc_unavailable(issues_h2):
                    aw._CHRON_OUTCOME["failed"] = True
                    return None
                if ok_h2:
                    title, lead = title2, lead2
                    ok_h = True
            if not ok_h:
                title_fb, lead_fb = _fallback_head(passed, family, day)
                ok_fb, issues_fb = aw.run_fact_check("daily", title_fb, lead_fb, combined_sources)
                if not ok_fb and aw._fc_unavailable(issues_fb):
                    aw._CHRON_OUTCOME["failed"] = True
                    return None
                if ok_fb:
                    title, lead = title_fb, lead_fb
                else:
                    aw._CHRON_OUTCOME["failed"] = True
                    log.warning("chronicle %s %s: head failed fact-check (%s); not emitted", region, day.isoformat(), "; ".join(issues_fb)[:180])
                    return None

    site_articles = fetch_site_articles(family, day)
    used_urls: set[str] = set()
    placed_images: list[str] = []
    html_parts: list[str] = [f"<p>{html.escape(fix_glued_words(lead), quote=False)}</p>"]
    linked_count = 0
    site_label = _SITE_LABELS.get(family, "")

    editorial_anchors = _choose_editorial_anchors(passed, site_articles, family)
    for bi, b in enumerate(passed):
        art = match_site_article(b["posts"], b["h2"], b["paragraphs"], site_articles, used_urls, family)
        edited = editorial_anchors.get(bi)
        if art and edited and edited[0] == art["url"]:
            _, edited_paras, pi, anchor = edited
            para_htmls = [f"<p>{html.escape(x, quote=False)}</p>" for x in edited_paras]
            anchor_start = edited_paras[pi].index(anchor)
            anchor_end = anchor_start + len(anchor)
            para_htmls[pi] = (
                f"<p>{html.escape(edited_paras[pi][:anchor_start], quote=False)}"
                f'<a href="{html.escape(art["url"], quote=True)}">{html.escape(anchor, quote=False)}</a>'
                f"{html.escape(edited_paras[pi][anchor_end:], quote=False)}</p>"
            )
            used_url = art["url"]
        else:
            para_htmls, used_url = inject_block_link(b["paragraphs"], art, b.get("anchor_hint") or "")
        if used_url:
            used_urls.add(used_url)
            linked_count += 1
        html_parts.append(f"<p><strong>{html.escape(b['time_str'], quote=False)}</strong></p>")
        html_parts.append(f"<h2>{html.escape(fix_glued_words(b['h2']), quote=False)}</h2>")
        html_parts.extend(para_htmls)

        photo_url = b.get("photo_url") or ""
        photo_cap = fix_glued_words(b.get("photo_cap") or "")
        competitor_photo = _event_photo_is_competitor(b)
        if art:
            art_img = (art.get("image") or "").strip() or fetch_article_photo(art["url"])
            if art_img and _COMPETITOR_URL_RE.search(art_img):
                alt_img = fetch_article_photo(art["url"])
                art_img = alt_img if alt_img and not _COMPETITOR_URL_RE.search(alt_img) else ""
            if art_img:
                mirrored = aw._mirror_one(art_img)
                candidate_img = mirrored or art_img
                if candidate_img not in placed_images or not photo_url:
                    photo_url = candidate_img
                    photo_cap = fix_glued_words(f"{b['h2']}. Фото: {site_label}" if site_label else b["h2"])
                elif competitor_photo:
                    # Our own photo is already used; do not replace it with another outlet's branded image.
                    photo_url = ""
                    photo_cap = ""

        if photo_url and photo_url not in placed_images:
            placed_images.append(photo_url)
            html_parts.append(aw._chron_figure(photo_url, photo_cap))

    body_html = "\n".join(html_parts)
    text = fix_glued_words(" ".join(html.unescape(re.sub(r"<[^>]+>", " ", body_html)).split()))
    glued_left = find_glued_words(text)
    if glued_left:
        log.warning("chronicle %s %s: remaining suspicious glued words: %s", region, day.isoformat(), glued_left[:5])

    log.info(
        "chronicle %s %s: built %d blocks (%d attacks, %d news), %d internal link(s), %d photo(s)",
        region, day.isoformat(), len(passed),
        sum(1 for b in passed if b["kind"] == "attack"),
        sum(1 for b in passed if b["kind"] == "news"),
        linked_count, len(placed_images),
    )

    link = f"{aw.SITE}/{region}/chronicle/{day.isoformat()}"
    row = aw._synthetic_row(title, link, start, body_html, text, "", "", "", 0, "high", "chronicle")
    row["_objectiv_chronicle"] = True
    row = aw._finish_row(row, [p for b in passed for p in b["posts"]], cfg or {}, region)
    row["lead_image"] = placed_images[0] if placed_images else (row.get("lead_image") or "")
    row["images"] = list(placed_images)
    row["images_json"] = json.dumps(placed_images)
    return row
