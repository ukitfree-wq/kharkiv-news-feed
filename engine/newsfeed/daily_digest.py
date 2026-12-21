"""External daily / weekly news digests (20.12.2026).

On 20.12.2026 at 19:46 Kyiv «Мій Харків» published its evening digest
«Харків 20 грудня : 12 постраждалих внаслідок російський ударі, Ізюм без тепла»
(tags #дайджест, #головні новини харкова). The Kharkiv media feed took it, and at 19:53
1svobodnyi.kh.ua published it as «12 людей постраждали від удару по Харкову, центр Ізюма без
тепла: події 20 грудня» — minutes before our own 20:00 chronicle, which it duplicates.
The same series («Харків <D> <місяця> : …») had been published almost every evening since
07.12, and Objectiv's running chronicle «Новини Харкова <D> <місяця> 2026 року – головне за
день» every morning.

Rule (Kharkiv / Odesa / Dnipro families, media and primary feeds; Lviv and world exempt):
an item whose TITLE is an editorial news digest / round-up of the day (or week) leaves the
feed as ``not_news:external_digest``. Signals:
  * rubric «<Місто> <D> <місяця> : …» (Мій Харків evening digest);
  * «головне за день / добу / тиждень / ніч»;
  * «головні новини / події … дня / доби / тижня / <D> <місяця>»;
  * «події дня / доби», or «… : події <D> <місяця>» at the end of a headline;
  * «підсумки дня / доби», «дайджест дня / новин», «дайджест» as a rubric at start / end;
  * «Новини <міста> <D> <місяця> …» rubric; «Тиждень у подіях»;
  * «що сталося / відбулося … за добу / за день / сьогодні» round-ups;
  * a WordPress tag ``/tag/dajdzhest`` / ``/tag/digest`` in the stored body.
Kept on purpose: operational daily reports of DSNS / police / General Staff / OVA
(«за добу … ДСНС», «зведення Генштабу»), «підсумки засідання / роботи / року», official
«Підсумки тижня у …» briefings, anniversaries («Події 2 травня 2014 року»), the morning
city agenda «Одеса сьогодні, …». Our own 20:00 chronicle is a synthetic row added after
this backfill and is never stored; any ``/chronicle/`` link is exempt anyway.
"""

from __future__ import annotations

import logging
import os
import re

log = logging.getLogger("newsfeed")

_I = re.IGNORECASE
_FAMILIES = {"kharkiv", "odesa", "dnipro"}
REASON = "not_news:external_digest"

_M = r"(?:січня|лютого|березня|квітня|травня|червня|липня|серпня|вересня|жовтня|листопада|грудня)"
_CITY = r"(?:харків|харківщин\w*|одес\w*|дніпр\w*|дніпропетровщин\w*|кам['’ʼ]?янськ\w*)"
_Q = r"[\s«»\"“”„]*"

_RULES: list[tuple[str, re.Pattern]] = [
    # «Харків 20 грудня : 12 постраждалих …» (Мій Харків)
    ("city_date", re.compile(
        rf"^{_Q}{_CITY}\s*[,:]?\s*\d{{1,2}}\s+{_M}\b\s*(?:\d{{4}}\s*(?:року|р\.)?\s*)?[:：]", _I)),
    # «… – головне за день», «Головне за тиждень у Кам'янському»
    ("golovne_za", re.compile(r"\bголовне\s+за\s+(?:день|добу|тиждень|ніч|минулу\s+добу)\b", _I)),
    # «Головні події тижня», «головні події 9 грудня», «Головні новини Харківщини за 20 грудня»
    ("golovni", re.compile(
        rf"\bголовні\s+(?:новини|події)\s+(?:\S+\s+){{0,3}}?(?:дня|доби|тижня|ночі|ранку|вечора"
        rf"|за\s+(?:день|добу|тиждень|ніч|\d{{1,2}}\s+{_M})|(?:на\s+\S+\s+)?\d{{1,2}}\s+{_M})\b", _I)),
    # «… : події 20 грудня», «Події дня»
    ("podiyi", re.compile(
        rf"(?:[:：–—-]\s*|^\s*)(?:головні\s+)?події\s+(?:дня|доби|тижня)\b"
        rf"|[:：]\s*(?:головні\s+)?події\s+(?:за\s+)?\d{{1,2}}\s+{_M}\s*(?:\d{{4}}\s*(?:року|р\.)?)?\s*$", _I)),
    ("pidsumky_dnya", re.compile(r"\bпідсумки\s+(?:дня|доби)\b|[:：–—-]\s*підсумки\s+тижня\s*$", _I)),
    ("digest", re.compile(
        rf"\bдайджест\s+(?:дня|доби|тижня|новин|головних\s+новин)\b|^{_Q}дайджест\b|[:：–—-]\s*дайджест\s*$", _I)),
    # «Новини Харкова 20 грудня 2026 року – головне за день»
    ("novyny_date", re.compile(rf"^{_Q}новини\s+{_CITY}\s+(?:за\s+)?\d{{1,2}}\s+{_M}\b", _I)),
    ("tyzhden_podiy", re.compile(r"^\s*тиждень\s+у\s+подіях\b", _I)),
    ("shcho_stalosya", re.compile(
        r"\bщо\s+(?:сталося|відбулося|трапилося|відбувалось|сталось)\s+(?:\S+\s+){0,4}?"
        r"(?:за\s+(?:добу|день|тиждень)|сьогодні)\b", _I)),
]
_TAG_RE = re.compile(r"/tag/(?:dajdzhest|daydzhest|digest|dajdzhest-\w+|digest-\w+)[/\"']", _I)

# Operational source reports and official briefings are news, not editorial digests.
_KEEP_RE = re.compile(
    r"\bдснс\b|рятувальник\w*|поліц\w*|генштаб\w*|генеральн\w*\s+штаб"
    r"|\bова\b|синєгубов|брифінг|оперативн\w*\s+(?:інформац|зведенн)"
    r"|підсумк\w*\s+(?:засіданн|робот|року|зустріч|нарад|переговор|конкурс|відбор|сезон|чемпіонат|турнір|голосуванн|вибор)"
    r"|підби(?:в|ла|ли)\s+підсумк|річниц\w*|пам['’ʼ]?ят\w*|роковин\w*",
    _I,
)
_OLD_YEAR_RE = re.compile(r"\b(?:19\d{2}|20[01]\d|202[0-5])\s*(?:року|році|рік|р\.)?", _I)
_CHRONICLE_RE = re.compile(r"/chronicle/", _I)


def _norm(s: str) -> str:
    return " ".join((s or "").replace("\u00a0", " ").split())


def digest_rule(title: str, html: str = "", url: str = "") -> str:
    """Name of the matching digest rule, or '' when the item is not an external digest."""
    if _CHRONICLE_RE.search(url or ""):
        return ""
    t = _norm(title)
    if not t:
        return ""
    hit = ""
    for name, rx in _RULES:
        if rx.search(t):
            hit = name
            break
    if not hit and html and _TAG_RE.search(html):
        hit = "tag_digest"
    if not hit:
        return ""
    if _KEEP_RE.search(t) or _OLD_YEAR_RE.search(t):
        return ""
    return hit


def _enabled(region_id: str | None) -> bool:
    from newsfeed.generic_topics import _region_id, region_family

    cfg_path = os.environ.get("NEWSFEED_CONFIG", "").replace("\\", "/").lower()
    if "regions/lviv/" in cfg_path or "regions/world/" in cfg_path:
        return False
    fam = region_family(region_id or _region_id())
    return fam in _FAMILIES


def backfill_external_digests(conn, rows, region_id: str | None = None) -> int:
    """Drop stored feed candidates that are external daily / weekly news digests."""
    if not _enabled(region_id):
        return 0
    from newsfeed.store import update_article

    changed = 0
    for r in rows:
        keys = r.keys()
        if "synthetic" in keys and r["synthetic"]:
            continue
        title = (r["title"] if "title" in keys else "") or ""
        html = (r["content_html"] if "content_html" in keys else "") or ""
        url = " ".join(str(r[k] or "") for k in ("source_url", "canonical_url") if k in keys)
        rule = digest_rule(title, html, url)
        if not rule:
            continue
        update_article(conn, int(r["id"]), {"extraction_status": "not_news", "skip_reason": REASON})
        changed += 1
        log.info("external digest (%s), left out: %s", rule, title[:90])
    if changed:
        conn.commit()
    return changed
