"""Minimum source-body length for regional feeds.

Drop feed candidates whose source body has fewer than output.min_body_chars characters of
visible text (``not_news:too_short:<n>``). "Visible" means after cleanup: without the
«Джерело:» line, channel footers/social labels, signatures («Ім'я Прізвище | посада»,
institution signature lines), image captions, media and URLs. Operational daily
summaries are always kept.

Used for every regional feed (media and primary), never for world. Re-applied to stored
rows every run (``backfill_min_length`` in main.py), like the other filters.

16.12.2026 (user decision): official attack / casualty / fire / evacuation reports need at
least INCIDENT_MIN_CHARS (300) characters of body, more than the general floor
output.min_body_chars (250). Shorter flashes are dropped and never restored by the orphan
restore (see volume_control.restore_orphaned_duplicates), which had leaked e.g.
t.me/kupyansk_rva/51214 (108 chars) and t.me/citykharkivua/99288 (147 chars) into the feed.
"""
from __future__ import annotations

import logging
import re

from bs4 import BeautifulSoup

from newsfeed.primary_filter import FOOTER_LINE_RE, OPSUMMARY_RE
from newsfeed.primary_links import OFFICIAL_FOOTER_RE, READ_MORE_RE, SOCIAL_LABELS_RE

log = logging.getLogger(__name__)

# Fallback only; the live threshold is per feed: config.yaml -> output.min_body_chars.
MIN_BODY_CHARS = 0
REASON_PREFIX = "not_news:too_short"
STATUS = "not_news"

_I = re.IGNORECASE
_URL_RE = re.compile(
    r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:gov\.ua|com\.ua|org\.ua|edu\.ua|net\.ua|ua|com|org|net|me|io|info)\b(?:/\S*)?",
    _I,
)
_SOURCE_RE = re.compile(r"^\s*джерело\s*:", _I)
_AUTHOR_INLINE_RE = re.compile(r"(?:^|\s)(?:автор|author)\s*:\s*[^.\n]{0,60}$", _I)
_SOURCE_INLINE_RE = re.compile(r"(?:^|\s)джерело\s*:.*$", _I)
# «Віталій Карабанов | начальник Балаклійської МВА», «Ім'я – пресслужба …»
_SIGNATURE_PIPE_RE = re.compile(
    r"^[^|]{3,60}\|[^|]{3,90}$|^\s*[А-ЯІЇЄҐ][\w'’ʼ-]+\s+[А-ЯІЇЄҐ][\w'’ʼ-]+\s+[–—-]\s+.{3,80}$"
)
_SIGNATURE_WORDS_RE = re.compile(
    r"начальник|\bголов[аи]\b|директор|прес-?служб|речник|заступник|керівник|військов\w*\s+адміністрац",
    _I,
)


def _norm(t: str) -> str:
    return " ".join((t or "").replace("\xa0", " ").split())


_CHROME_RE = re.compile(
    r"^\s*\d{1,2}\s+(?:січня|лютого|березня|квітня|травня|червня|липня|серпня|вересня|жовтня|листопада|грудня),?\s+\d{4}\s*[-–—,]?\s*\d{1,2}:\d{2}\s*$"
    r"|^\s*(?:автор|author)\s*:.{0,60}$"
    r"|^\s*(?:останні|популярні|читайте також|інші|схожі)\s+(?:новини|матеріали|статті)\s*:?\s*$"
    r"|^\s*(?:нагадаємо|читайте також)\s*:?\s*$",
    _I,
)


def _is_meta_line(t: str) -> bool:
    """Source line, footer, social labels or signature line."""
    if not t:
        return True
    if _SOURCE_RE.match(t) or _CHROME_RE.match(t):
        return True
    # Photo-credit captions repeated («ФОТО: соц мережі ФОТО: соц мережі …»), e.g. meme galleries.
    rest = _CREDIT_RE.sub(" ", t)
    if _CREDIT_RE.search(t) and len(_norm(rest)) <= 20:
        return True
    if len(t) <= 160 and (FOOTER_LINE_RE.search(t) or SOCIAL_LABELS_RE.match(t)
                          or OFFICIAL_FOOTER_RE.match(t) or READ_MORE_RE.match(t)):
        return True
    if len(t) <= 140 and len(t.split()) <= 14 and _SIGNATURE_PIPE_RE.match(t):
        return True
    return False


def _html_blocks(content_html: str) -> tuple[list[str], list[str]]:
    """(text blocks, caption texts) of the stored HTML; media/embeds removed."""
    soup = BeautifulSoup(content_html, "lxml")
    captions = [_norm(f.get_text(" ")) for f in soup.find_all(["figcaption", "caption"])]
    for tag in soup.find_all(["img", "figure", "figcaption", "iframe", "video", "audio", "script", "style"]):
        tag.decompose()
    for bq in soup.find_all("blockquote"):
        cls = " ".join(bq.get("class") or [])
        if "embed" in cls or "telegram" in cls or "twitter" in cls or "instagram" in cls:
            bq.decompose()
    root = soup.body or soup
    lines = []
    for block in root.find_all(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "td", "pre"]):
        if block.find(["p", "li"]):
            continue
        lines.append(_norm(block.get_text(" ")))
    if not lines:
        lines = [_norm(x) for x in root.get_text("\n").split("\n")]
    return lines, captions


_CREDIT_RE = re.compile(
    r"(?:фото|відео|photo|video|колаж|скрин(?:шот)?)\s*[:\-–—/]\s*(?:[\w.'’ʼ-]+(?:\s+[\w.'’ʼ-]+){0,3}?)"
    r"(?=\s+(?:фото|відео|photo|video|колаж)\s*[:\-–—/]|$)", _I)
_CAPTION_RE = re.compile(r"^\s*(?:фото|відео|photo|video|скрин(?:шот)?|колаж)\s*[:\-–—/]|^\s*(?:фото|відео)\s+\S+\.\S+", _I)


def _caption_prefixes(captions: list[str]) -> list[str]:
    """Caption credit texts, e.g. «Фото t.me/kharkiv_pfc» (whitespace normalized)."""
    out = set()
    for c in captions:
        c = _norm(c)
        if 3 <= len(c) <= 120:
            out.add(c)
    return sorted(out, key=len, reverse=True)


def body_lines(content_html: str, content_text: str = "") -> list[str]:
    """Visible body lines after cleanup.

    Base text is ``content_text`` (for Telegram posts it keeps the opening line that was
    promoted to the title), plus any HTML block missing from it. Captions, media, the
    «Джерело:» line, footers, signatures and URLs are removed.
    """
    html_lines, captions = _html_blocks(content_html) if content_html else ([], [])
    text_lines = [_norm(x) for x in (content_text or "").split("\n") if _norm(x)]
    # Link anchors extracted on their own line («Інфосіті», «повідомив») and stray punctuation:
    # glue them back to the sentence they belong to.
    merged: list[str] = []
    for x in text_lines:
        if merged and (x[:1] in ",.;:!?…" or len(x) <= 25 and not re.search(r"[.!?…:;]\s*$", merged[-1]) and len(x.split()) <= 3
                       and not _SOURCE_RE.match(x) or re.fullmatch(r"[.!?,;:…]+", x)):
            merged[-1] = _norm(merged[-1] + ("" if re.fullmatch(r"[.!?,;:…]+", x) else " ") + x)
        else:
            merged.append(x)
    base = merged if merged else list(html_lines)
    # content_text sometimes glues the «Джерело: …» line onto the last sentence.
    base = [_norm(_SOURCE_INLINE_RE.sub(" ", x)) for x in base]
    base = [_norm(_AUTHOR_INLINE_RE.sub(" ", x)) for x in base]
    joined = " ".join(base)
    for hl in html_lines:
        if hl and hl not in joined and not _SOURCE_RE.match(hl):
            base.append(hl)
    caps = {c for c in captions if c}
    prefixes = _caption_prefixes(captions)
    out = []
    for t in base:
        for cp in prefixes:
            if t == cp:
                t = ""
                break
            if t.startswith(cp + " "):
                t = t[len(cp):].strip()
                break
        if not t or _is_meta_line(t) or t in caps or (_CAPTION_RE.search(t) and len(t) <= 60):
            continue
        t = _norm(_URL_RE.sub(" ", t))
        if t:
            out.append(t)
    return out


def body_length(content_html: str, content_text: str = "") -> int:
    lines = body_lines(content_html, content_text)
    return len(" ".join(lines))


def is_operational_summary(title: str) -> bool:
    return bool(OPSUMMARY_RE.search(title or ""))


# Official attack / casualty / fire / evacuation reports: at least 300 characters of body
# (above the general output.min_body_chars of 250).
INCIDENT_MIN_CHARS = 300


def incident_floor(floor_chars: int) -> int:
    """Floor for incident reports: INCIDENT_MIN_CHARS, never below the general floor."""
    if floor_chars <= 0:
        return 0
    return max(int(floor_chars), INCIDENT_MIN_CHARS)


def min_length_reason(title: str, content_html: str, content_text: str = "",
                      min_chars: int = MIN_BODY_CHARS) -> str:
    if is_operational_summary(title):
        return ""
    lines = body_lines(content_html, content_text)
    n = len(" ".join(lines))
    if n >= min_chars:
        fl = incident_floor(min_chars)
        if fl and n < fl and is_incident_report(title, " ".join(lines)):
            return f"{REASON_PREFIX}:{n}"
        return ""
    if min_chars > 0 and n >= METRO_NOTICE_MIN_CHARS and is_metro_service_notice(title, " ".join(lines)):
        return ""
    return f"{REASON_PREFIX}:{n}"


def backfill_min_length(conn, rows, min_chars: int = MIN_BODY_CHARS) -> int:
    """Re-apply the minimum-length rule to stored feed candidates."""
    from newsfeed.store import update_article

    changed = 0
    for r in rows:
        reason = min_length_reason(r.get("title") or "", r.get("content_html") or "", r.get("content_text") or "",
                                   min_chars)
        if not reason:
            continue
        update_article(conn, int(r["id"]), {"extraction_status": STATUS, "skip_reason": reason})
        changed += 1
        log.info("too short (%s): left out: %s", reason, (r.get("title") or "")[:90])
    if changed:
        conn.commit()
    return changed


# --------------------------------------------------------------------------- Telegram
# Telegram posts (official channels, primary feeds) need more text than media articles:
# a 250-550 char post is usually 1-3 sentences of routine / ceremonial / promo content that
# becomes a thin rewritten article. Telegram items whose cleaned body is shorter than
# output.telegram_min_body_chars leave the feed as not_news:tg_too_short:<n>.
# Kept below the threshold:
#   * operational daily summaries (same as the general rule);
#   * short official reports about an enemy attack / shelling, casualties, destruction, fire
#     or evacuation (is_incident_report), which are major news even when brief. The general
#     output.min_body_chars floor still applies to them.
TG_REASON_PREFIX = "not_news:tg_too_short"

_ATTACK_RE = re.compile(
    r"ворож\w*\s+(?:\w+\s+)?(?:удар|атак|обстріл|дрон|бпла)\w*|ворог\w*\s+(?:\w+\s+){0,3}?(?:завда|атакува|обстріля|вдари)\w*"
    r"|росі[йя]\w*\s+(?:\w+\s+)?(?:атак|удар|обстріл)\w*|атак\w*\s+(?:ворога|росіян|рф|росії)"
    r"|обстріл\w*|\bудар(?:у|ом|ів|и)?\b|влучанн\w*|влучи\w*|\b(?:шахед|геран[ьі]|бпла|fpv|фпв)\w*"
    r"|місц\w*\s+(?:ворожого\s+)?удару",
    _I,
)
_HARM_RE = re.compile(
    r"загин\w*|загиб\w*|постраждал\w*|поранен\w*|травмован\w*|вбит\w*|зруйнов\w*|зруйнув\w*|пошкодж\w*\b(?!\s+(?:\w+\s+)?(?:електромереж|електроліні|ліні\w*\s+електропередач|електропостач|мереж))"
    r"|пожеж\w*|загоранн\w*|займанн\w*|руйнуван\w*|евакую\w*|евакуйов\w*|евакуац\w*",
    _I,
)
# Prevention / advice / ceremony posts that merely mention attacks or fires.
_NOT_INCIDENT_RE = re.compile(
    r"безпек|правил|порад|нагаду|як\s+(?:діяти|поводити|користуват)|застеріга|пам.ят|вшанув|привіта|вітаємо"
    r"|віта\w*\s+з|річниц|роковин|навчанн|тренуван|інструкц|рекоменд",
    _I,
)


def is_incident_report(title: str, text: str = "") -> bool:
    """Short official report of an attack / shelling with harm, a fire or casualties."""
    t = title or ""
    if _NOT_INCIDENT_RE.search(t):
        return False
    if _ATTACK_RE.search(t) or _HARM_RE.search(t):
        return True
    # Generic title («Про поточну ситуацію з місця події…»): the lead must describe an attack.
    lead = (text or "")[:300]
    return bool(_ATTACK_RE.search(lead) and _HARM_RE.search(lead))


def is_telegram_row(row) -> bool:
    url = ""
    for key in ("source_url", "canonical_url"):
        try:
            url = row[key] or ""
        except (KeyError, IndexError, TypeError):
            url = ""
        if url:
            break
    return bool(re.match(r"https?://(?:www\.)?t\.me/", url))


# --------------------------------------------------------------------------- Service notices
# 15.12.2026: short official local service notices (>= output.min_body_chars) are exempt from
# the Telegram minimum, like incident reports. The Izium MVA post about the temporary crossing
# over the Siverskyi Donets closed on 15.12 (t.me/izyum_official/50882, 279 chars) was dropped
# as tg_too_short:279, so Status Quo had the story first.
#   * road / bridge / crossing closures or traffic restrictions;
#   * emergency or planned water / heating / gas outages;
#   * emergency power cuts (аварійне вимкнення, ГАВ / СГАВ, екстрені, grid damage).
# Routine daily ГПВ schedules are never exempt: the existing scheduled-outage rule
# (generic_topics.scheduled_outage_reason) takes precedence, and any mention of ГПВ /
# погодинні відключення also blocks the power-cut exemption.
_SVC_TRAFFIC_RE = re.compile(
    r"перекри\w*\s+(?:\S+\s+){0,4}?(?:рух|проїзд|прохід|міст|шляхопровід|переправ|дорог|вулиц|в'?їзд|виїзд)"
    r"|(?:рух|проїзд|прохід)\w*\s+(?:\S+\s+){0,4}?(?:перекри|обмеж|закри)\w*"
    r"|обмежен\w*\s+(?:\S+\s+){0,2}?рух\w*|обмеж\w*\s+рух"
    r"|(?:міст|мост[уі]|шляхопровід|переправ)\w*\s+(?:\S+\s+){0,4}?(?:перекри|закри|обмеж)\w*",
    _I,
)
_SVC_SUPPLY = r"(?:водопостачанн|водовідведенн|теплопостачанн|опаленн|газопостачанн)\w*"
_SVC_CUT = r"(?:припинен|припин|відсутн|не\s+буде|відключ|вимкн|обмеж|перебо|зупинен|зупиня)\w*"
_SVC_UTILITY_RE = re.compile(
    rf"{_SVC_CUT}\s+(?:\S+\s+){{0,4}}?{_SVC_SUPPLY}"
    rf"|{_SVC_SUPPLY}\s+(?:\S+\s+){{0,6}}?{_SVC_CUT}"
    r"|(?:не\s+буде|без|відсутн\w*)\s+(?:холодн\w*\s+|гаряч\w*\s+)?(?:вод[иі]|газу|тепла|опалення)\b"
    r"|вод[иі]\s+не\s+буде",
    _I,
)
_SVC_POWER_EMERG_RE = re.compile(
    r"аварійн\w*\s+(?:\S+\s+){0,2}?(?:вимкнен|відключен|знеструмлен)\w*"
    r"|графік\w*\s+аварійн\w*\s+(?:відключ|вимкнен)\w*|аварійн\w*\s+графік\w*"
    r"|\bс?гав\b|екстрен\w*\s+(?:відключ|вимкнен|знеструмлен)\w*|стабілізаційн\w*\s+(?:відключ|вимкнен)\w*"
    r"|пошкоджен\w*\s+(?:\S+\s+){0,2}?(?:електромереж|ліні\w*\s+електропередач|електрообладнан)\w*"
    r"|(?:електромереж|ліні\w*\s+електропередач)\w*\s+(?:\S+\s+){0,2}?пошкодж\w*",
    _I,
)
_SVC_POWER_CTX_RE = re.compile(r"знеструмл|світл|електроенерг|електропостач|електрик", _I)
_GPV_ANY_RE = re.compile(
    r"\bгпв\b|погодинн\w*\s+(?:відключен|вимкнен)\w*|\bпланов\w*\s+(?:\S+\s+){0,2}?(?:відключен|вимкнен)\w*\s+"
    r"(?:\S+\s+){0,2}?(?:електроенерг|світл)",
    _I,
)
_SVC_NOT_NOTICE_RE = re.compile(
    r"правил\w*\s+(?:\S+\s+){0,2}?безпек|як\s+(?:діяти|поводити|користуват|підготуват)|порад\w*|рекомендаці\w*"
    r"|привіта|вітаємо|віта\w*\s+з|конкурс|опитуванн",
    _I,
)


# Metro stoppage posts are brief («Шановні пасажири! У зв'язку з проблемами в енергопостачанні
# рух поїздів лініями метрополітену тимчасово зупинено…» is 216 cleaned chars), so metro
# exit closures / stoppages are kept from METRO_NOTICE_MIN_CHARS, below the 250 floor.
METRO_NOTICE_MIN_CHARS = 180

# 31.12.2026: Kharkiv metro (@kh_metro) exit closures and line stoppages are city service
# notices too (e.g. t.me/kh_metro/3072 «На станції «Архітектора Бекетова» тимчасово зачинено
# пішохідний вихід №1», «… рух поїздів лініями метрополітену тимчасово зупинено»).
# Interval-only updates and restorations («рух … відновлено», «вихід … відчинено») are not.
_SVC_METRO_EXIT_RE = re.compile(
    r"(?:вихід|виходи|виходу|виходів)\w*\s+(?:\S+\s+){0,8}?(?:зачинен|закрит|буде\s+(?:\S+\s+){0,2}?зачин|не\s+працю)\w*"
    r"|(?:зачинен|закрит)\w*\s+(?:\S+\s+){0,4}?(?:вихід|виходи)\w*",
    _I,
)
_SVC_METRO_STOP_RE = re.compile(
    r"рух\w*\s+(?:\S+\s+){0,3}?поїзд\w*\s+(?:\S+\s+){0,6}?(?:зупинен|припинен|зупиня|припиня)\w*"
    r"|(?:зупинен|припинен)\w*\s+рух\w*\s+(?:\S+\s+){0,3}?поїзд\w*",
    _I,
)
_SVC_METRO_CTX_RE = re.compile(r"метро|станці|ліні", _I)
_SVC_METRO_RESTORE_RE = re.compile(r"відновлен|відчинен|відкрит\w*\s+(?:\S+\s+){0,3}?вихід", _I)


def is_metro_service_notice(title: str, text: str = "") -> bool:
    """Metro exit closure or train-service stoppage (not a restoration / interval update)."""
    title = title or ""
    full = f"{title}\n{text or ''}"
    if not _SVC_METRO_CTX_RE.search(full):
        return False
    if _SVC_METRO_RESTORE_RE.search(title):
        return False
    return bool(_SVC_METRO_EXIT_RE.search(full) or _SVC_METRO_STOP_RE.search(full))


def is_service_notice(title: str, text: str = "") -> bool:
    """Short official local service notice: road / bridge / crossing closure, water / heating /
    gas outage, or emergency power cut. Routine ГПВ schedules are never service notices."""
    title = title or ""
    full = f"{title}\n{text or ''}"
    if _SVC_NOT_NOTICE_RE.search(title):
        return False
    if is_metro_service_notice(title, text):
        return True
    traffic = bool(_SVC_TRAFFIC_RE.search(full))
    utility = bool(_SVC_UTILITY_RE.search(full))
    power = bool(_SVC_POWER_EMERG_RE.search(full) and _SVC_POWER_CTX_RE.search(full))
    if not (traffic or utility or power):
        return False
    if power and not (traffic or utility) and _GPV_ANY_RE.search(full):
        return False
    from newsfeed.generic_topics import scheduled_outage_reason

    if scheduled_outage_reason(title, text or ""):
        return False
    return True



def telegram_min_length_reason(title: str, content_html: str, content_text: str = "",
                               min_chars: int = 0, floor_chars: int = 0) -> str:
    if min_chars <= 0 or is_operational_summary(title):
        return ""
    lines = body_lines(content_html, content_text)
    n = len(" ".join(lines))
    if n >= min_chars:
        return ""
    if n >= max(incident_floor(floor_chars), 1) and is_incident_report(title, " ".join(lines)):
        return ""
    if n >= max(floor_chars, 1) and is_service_notice(title, " ".join(lines)):
        return ""
    if n >= METRO_NOTICE_MIN_CHARS and is_metro_service_notice(title, " ".join(lines)):
        return ""
    return f"{TG_REASON_PREFIX}:{n}"


def channel_min_chars(feeds, default_chars: int) -> dict:
    """feed_id -> Telegram minimum length. A channel in feeds.yaml may set its own
    tg_min_chars (e.g. 400 for the top official channels); others use the default."""
    out = {}
    for f in feeds or []:
        try:
            v = int(f.get("tg_min_chars") or 0)
        except (TypeError, ValueError):
            v = 0
        if v > 0 and f.get("id"):
            out[str(f["id"])] = v
    return out


def _row_get(row, key):
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return None


def row_min_chars(row, default_chars: int, by_feed: dict | None) -> int:
    if by_feed:
        v = by_feed.get(str(_row_get(row, "feed_id") or ""))
        if v:
            return int(v)
    return default_chars


def backfill_telegram_min_length(conn, rows, min_chars: int, floor_chars: int = 0,
                                 by_feed: dict | None = None) -> int:
    """Apply the Telegram-only minimum length to stored Telegram feed candidates.

    by_feed (feed_id -> chars) overrides min_chars for listed channels."""
    from newsfeed.store import update_article

    if min_chars <= 0:
        return 0
    changed = 0
    for r in rows:
        if not is_telegram_row(r):
            continue
        limit = row_min_chars(r, min_chars, by_feed)
        reason = telegram_min_length_reason(r.get("title") or "", r.get("content_html") or "",
                                            r.get("content_text") or "", limit, floor_chars)
        if not reason:
            continue
        update_article(conn, int(r["id"]), {"extraction_status": STATUS, "skip_reason": reason})
        changed += 1
        log.info("telegram post too short (%s < %d): left out: %s", reason, limit, (r.get("title") or "")[:90])
    if changed:
        conn.commit()
    return changed


def restore_telegram_min_length(conn, min_chars: int, floor_chars: int = 0, by_feed: dict | None = None,
                                eligible=None) -> int:
    """Re-accept stored posts dropped as not_news:tg_too_short that pass the (lowered or
    per-channel) threshold now. Only rows for which eligible(row) is true are restored
    (the caller passes the output-freshness check), so older posts never come back into the
    feed. Rows whose body was pruned are left alone."""
    from newsfeed.store import update_article

    if min_chars <= 0:
        return 0
    rows = conn.execute(
        "SELECT * FROM articles WHERE extraction_status = 'not_news' AND skip_reason LIKE ? "
        "AND content_text IS NOT NULL AND datetime(COALESCE(published_at, fetched_at)) >= datetime('now', '-1 day')",
        (TG_REASON_PREFIX + "%",),
    ).fetchall()
    changed = 0
    for r in rows:
        r = dict(r)
        if not is_telegram_row(r):
            continue
        limit = row_min_chars(r, min_chars, by_feed)
        if telegram_min_length_reason(r.get("title") or "", r.get("content_html") or "",
                                      r.get("content_text") or "", limit, floor_chars):
            continue
        if eligible is not None and not eligible(r):
            continue
        update_article(conn, int(r["id"]), {"extraction_status": "ok", "skip_reason": ""})
        changed += 1
        log.info("telegram post re-accepted (>= %d chars, fresh): %s", limit, (r.get("title") or "")[:90])
    if changed:
        conn.commit()
    return changed

