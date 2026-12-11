"""Generic, non-local topics in regional feeds (user, 10.12.2026).

Example: the Kharkiv regional police channel (@police_kh_region) posted a national
interview «Як штучний інтелект змінює кіберзлочинність: начальник Департаменту
кіберполіції …» with fraud-prevention advice and no Kharkiv angle; 1svobodnyi.kh.ua
published it as «Кіберполіція розповіла, як шахраї використовують ШІ та дипфейки».

An item is dropped (``not_news:generic_topic``) only when BOTH hold:
  * no signal of the feed's region in the title or the lead (first ~600 characters):
    a place / institution from the region's title-keyword list, or a regional demonym;
  * the title or lead is a generic advisory topic: fraud / cyber-fraud warnings and
    explainers, safety reminders and advice («нагадуємо», «як захиститися», «поради»,
    «правила безпеки», «пам'ятка»), national programs / payments explained as how-to.
A local place anywhere in the title or lead keeps the item (local fraud case, local
outage, local service). Operational summaries always stay.
"""
from __future__ import annotations

import logging
import os
import re

log = logging.getLogger(__name__)

_I = re.IGNORECASE

LEAD_CHARS = 600

FRAUD_RE = re.compile(
    r"шахра(?:й|ї|їв|ям|ями|йств|йськ)\w*|кіберполіц\w*|кіберзлочин\w*|кібершахрай\w*|фішинг\w*|"
    r"д[іи]пфейк\w*|шахрайськ\w* (?:схем|дзвінк|повідомленн)\w*",
    _I,
)
ADVISORY_RE = re.compile(
    r"\bяк\s+(?:захиститис|уберегтис|вберегтис|розпізнати|не\s+стати\s+жертв|діяти|поводитис|уникнути)\w*|"
    r"щоб\s+не\s+стати\s+жертв\w*|нагадує\w*|нагадали|рад(?:имо|ять|ить)\b|рекоменд(?:уємо|ують|аці)\w*|"
    r"порад(?:а|и|у|ою|ам|ами)\b|правил\w*\s+(?:\w+\s+)?(?:безпек|поведінк)|"
    r"застереж\w*|будьте\s+(?:обережн|пильн)\w*|що\s+робити,?\s+(?:якщо|коли)|"
    r"не\s+(?:повідомляйте|передавайте|переказуйте)|"
    r"розпов(?:ів|іла|іли)\w*,?\s+як\b|нов\w*\s+(?:загроз|схем)\w*|інтерв['’ʼ]?ю",
    _I,
)
NATIONAL_PROGRAM_RE = re.compile(
    r"\bяк\s+(?:отримати|оформити|подати|зареєструватис)\w*|"
    r"(?:державн|урядов|національн)\w*\s+програм\w*|програм\w*\s+(?:державної\s+)?підтримки",
    _I,
)
# National awareness / prevention campaigns reposted by local councils (11.12.2026): teens lured
# into crimes / sabotage online, «легкі гроші», where to report to the SBU hotline, criminal
# liability by age. Two distinct markers = a generic prevention post.
PREVENTION_MARKERS = (
    re.compile(r"втягу\w*|втягн\w*|залуча\w*|вербу\w*|завербова\w*|вербувальник\w*", _I),
    re.compile(r"підлітк\w*|неповнолітн\w*|школяр\w*|молод\w*|діт(?:ей|и|ям|ьми)\b", _I),
    re.compile(r"диверс\w*|теракт\w*|протиправн\w*\s+діяльн\w*|злочин\w*", _I),
    re.compile(r"легк\w*\s+гроші|швидк\w*\s+(?:заробіт\w*|гроші)|легк\w*\s+заробіт\w*|заробіт\w*\s+в\s+інтернет\w*", _I),
    re.compile(r"кримінальн\w*\s+відповідальн\w*|відповідальн\w*\s+(?:настає|наступає)|незнання\b[^.]{0,80}не\s+звільня\w*", _I),
    re.compile(r"гаряч\w*\s+лінія\s+(?:сбу\s+)?1516|spaly_fsb_bot|чат-?бот\s+@?\w*fsb\w*|1516\b", _I),
    re.compile(r"телеграм-?канал\w*[^.]{0,80}(?:заробіт|роботу|робота)|шукаєте\s+(?:легк|швидк)", _I),
)
# Platforms / programs / campaigns of national scope (Дія.Освіта series, all-Ukrainian online
# courses) promoted by a local administration without a local event.
NATIONAL_PLATFORM_RE = re.compile(
    r"дія\.освіт\w*|освітн\w*\s+серіал\w*|всеукраїнськ\w*\s+(?:онлайн|курс|конкурс|акці|кампані|марафон|вікторин|освітн)\w*"
    r"|національн\w*\s+(?:онлайн|платформ|кампані)\w*|платформ\w*\s+[«\"]?дія\.?\w*|онлайн-курс\w*|відеоурок\w*|безкоштовн\w*\s+(?:онлайн-)?курс\w*",
    _I,
)
# National statistics digests posted by a regional office («256 457 проваджень щодо злочинів
# військових рф в Україні», 11.12.2026): all-Ukraine counts, no region data.
STATS_MARKER_RE = re.compile(
    r"з\s+початку\s+(?:повномасштабн\w*\s+)?(?:вторгнен\w*|війни|агресії)|станом\s+на\s+\d|за\s+(?:весь\s+)?період\s+(?:повномасштабн|війни)"
    r"|(?:загальна\s+)?кількість\s+[^.]{0,50}(?:в\s+Україні|по\s+Україні)|вчинен\w*\s+військов\w*\s+(?:рф|росі)",
    _I,
)
STATS_SCOPE_RE = re.compile(r"в\s+Україні|по\s+Україні|на\s+території\s+України|в\s+Україну|по\s+всій\s+(?:країні|території\s+України)|у\s+всіх\s+регіонах|загальнонаціональн\w*", _I)
BIG_NUMBER_RE = re.compile(r"(?<!\d)\d{1,3}(?:[\u00a0\u202f ]\d{3})+(?!\d)")
# Generic educational / explainer posts of national services (DSNS «Цивільний захист: просто про
# безпеку», «Мобільні укриття: як вони працюють…», 11.12.2026) reposted by local councils.
EXPLAINER_RE = re.compile(
    r"цивільн\w*\s+захист\w*\s*:?\s*просто|рубриц\w*\s+[«\"]|ви\s+дізнаєтес\w*|дізнайтес\w*,?\s+(?:як|що|де)"
    r"|як\s+(?:\w+\s+){0,2}працю\w*\s+та\s+(?:від\s+чого|як)|просто\s+про\s+(?:безпеку|важливе)"
    r"|що\s+таке\s+(?:мобільн\w*\s+)?укритт\w*|як\s+правильно\s+(?:користуватис|поводитис|діяти)\w*",
    _I,
)
OPSUMMARY_RE = re.compile(r"оперативн\w* (?:інформаці|зведенн|дані)", _I)

# Demonyms and regional adjective forms missing from the keyword lists (e.g. «одеських патрульних»).
DEMONYMS = {
    "kharkiv": r"харків['’ʼ]?ян\w*|харківц\w*|слобожан\w*|харківськ\w*",
    "odesa": r"одесит\w*|одеситк\w*|одесц\w*|одеськ\w*",
    "dnipro": r"дніпр['’ʼ]?ян\w*|дніпрян\w*|дніпровськ\w*|дніпропетровськ\w*",
    "lviv": r"львів['’ʼ]?ян\w*|львівц\w*|львівськ\w*",
}

_PLACES: dict[str, object] = {}


def _region_id() -> str:
    try:
        from newsfeed.config import load_config

        cfg = load_config()
        return str(cfg.get("region_id") or "kharkiv")
    except Exception:  # noqa: BLE001
        return "kharkiv"


def region_family(region_id: str) -> str:
    rid = (region_id or "").lower()
    for fam in DEMONYMS:
        if rid.startswith(fam):
            return fam
    return ""


def _places():
    key = os.environ.get("NEWSFEED_CONFIG", "")
    if key in _PLACES:
        return _PLACES[key]
    compiled = None
    try:
        from newsfeed.config import ROOT, load_config
        from newsfeed.keywords import compile_keywords, load_title_guards, load_title_keywords

        cfg = load_config()
        files: list[str] = []
        guards: list[str] = []
        fp = cfg.get("forward_places") or {}
        files += list(fp.get("keywords_files") or [])
        guards += list(fp.get("guards_files") or [])
        if not files and cfg.get("title_keywords_file"):
            files.append(cfg["title_keywords_file"])
            if cfg.get("title_keyword_guards_file"):
                guards.append(cfg["title_keyword_guards_file"])
        kws: list[str] = []
        gs: list[str] = []
        for f in files:
            p = ROOT / f
            if p.is_file():
                kws.extend(load_title_keywords(p))
        for f in guards:
            p = ROOT / f
            if p.is_file():
                gs.extend(load_title_guards(p))
        if kws:
            compiled = compile_keywords(kws, gs)
    except Exception:  # noqa: BLE001
        compiled = None
    _PLACES[key] = compiled
    return compiled


def _keyword_hit(text: str) -> bool:
    from newsfeed.keywords import apply_guards, normalize_match_text

    comp = _places()
    if not comp or not text:
        return False
    norm = normalize_match_text(text)
    norm, _ = apply_guards(norm, comp)
    return any(rx.search(norm) for _kw, rx in comp)


_FOOTER_LINE_RE = re.compile(r"^(?:(?:telegram|facebook|instagram|youtube|tiktok|website|viber|twitter|x)\b[\s|•·,/-]*)+$", _I)
_SIGNATURE_RE = re.compile(r"адміністраці|міськ\w*\s+рад|сільськ\w*\s+рад|селищн\w*\s+рад|громад|управлінн|департамент|відділ", _I)


def _strip_signature(lines: list[str]) -> list[str]:
    """Drop the trailing «Telegram Facebook …» footer and a one-line organisation signature
    («Балаклійська міська військова адміністрація»): the sender is not what the post is about."""
    out = list(lines)
    while len(out) > 2 and _FOOTER_LINE_RE.match(out[-1]):
        out.pop()
    if len(out) > 2 and len(out[-1].split()) <= 8 and not re.search(r"[.!?:;…]$", out[-1]) and _SIGNATURE_RE.search(out[-1]):
        out.pop()
    return out


def lead_of(title: str, text: str) -> str:
    lines = _strip_signature([l.strip() for l in (text or "").splitlines() if l.strip()])
    t = " ".join((title or "").split())
    if lines and " ".join(lines[0].split()).rstrip(" .:") == t.rstrip(" .:"):
        lines = lines[1:]
    return " ".join(lines)[:LEAD_CHARS]


def has_region_signal(title: str, text: str, region_id: str | None = None) -> bool:
    head = f"{title or ''}\n{lead_of(title, text)}"
    if _keyword_hit(head):
        return True
    fam = region_family(region_id or _region_id())
    dem = DEMONYMS.get(fam)
    return bool(dem and re.search(rf"(?<!\w)(?:{dem})", head, _I))


def generic_topic_reason(title: str, text: str, region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:generic_topic'."""
    title = title or ""
    if OPSUMMARY_RE.search(title):
        return ""
    head = f"{title}\n{lead_of(title, text)}"
    fraud = bool(FRAUD_RE.search(head))
    advisory = bool(ADVISORY_RE.search(head))
    program = bool(NATIONAL_PROGRAM_RE.search(title))
    prevention = sum(1 for rx in PREVENTION_MARKERS if rx.search(head)) >= 3 and bool(
        PREVENTION_MARKERS[0].search(head) or PREVENTION_MARKERS[3].search(head) or PREVENTION_MARKERS[5].search(head))
    platform = bool(NATIONAL_PLATFORM_RE.search(head))
    stats = bool(STATS_MARKER_RE.search(head) and STATS_SCOPE_RE.search(head) and len(BIG_NUMBER_RE.findall(head)) >= 2)
    explainer = bool(EXPLAINER_RE.search(head))
    generic = prevention or platform or stats or explainer or (fraud and advisory) or (advisory and bool(re.search(r"безпек|правил|порад|пам['’ʼ]?ятк|нагадує", head, _I))) \
        or program
    if not generic:
        return ""
    if has_region_signal(title, text, region_id):
        return ""
    return "not_news:generic_topic"


def backfill_generic_topics(conn, rows) -> int:
    """Re-apply the generic-topic rule to stored feed candidates (all regional feeds)."""
    from newsfeed.store import update_article

    changed = 0
    for r in rows:
        keys = r.keys()
        title = (r["title"] if "title" in keys else "") or ""
        text = (r["content_text"] if "content_text" in keys else "") or ""
        reason = generic_topic_reason(title, text)
        if not reason:
            continue
        update_article(conn, int(r["id"]), {"extraction_status": "not_news", "skip_reason": reason})
        changed += 1
        log.info("generic topic: left out: %s", title[:90])
    if changed:
        conn.commit()
    return changed
