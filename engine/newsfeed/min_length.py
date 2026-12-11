"""Minimum source-body length for regional feeds.

Drop feed candidates whose source body has fewer than output.min_body_chars characters of
visible text (``not_news:too_short:<n>``). "Visible" means after cleanup: without the
«Джерело:» line, channel footers/social labels, signatures («Ім'я Прізвище | посада»,
institution signature lines), image captions, media and URLs. Operational daily
summaries are always kept.

Used for every regional feed (media and primary), never for world. Re-applied to stored
rows every run (``backfill_min_length`` in main.py), like the other filters.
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


def min_length_reason(title: str, content_html: str, content_text: str = "",
                      min_chars: int = MIN_BODY_CHARS) -> str:
    if is_operational_summary(title):
        return ""
    n = body_length(content_html, content_text)
    if n >= min_chars:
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
