"""Strip editorial badge labels from headlines.

Some CMS themes (nashemisto.dp.ua and similar city sites) put labels such as
«Ексклюзив» or «Офіційно» in <span> elements inside the <h1>. ``get_text()``
then concatenates them with the real headline, and the feed / the WordPress
slug starts with those words. RSS and og:title usually already have the
clean headline.

Two layers:

* Drop badge-like child elements from the heading tag, then prefer that
  headline, falling back to og:title / the RSS title.
* A text-level safeguard that peels known badge tokens only from the start
  of a string, and only when they look like separate labels (ALL CAPS, a
  colon/pipe, brackets, or another badge), so «Фото з місця події…» or
  «ТОП-5 ресторанів…» stay intact.

Advertorial detection must run on the raw heading *before* this stripping,
otherwise a leading «Реклама» badge would disappear.
"""
from __future__ import annotations

import re
import unicodedata
from bs4 import Tag

# Editorial labels, not part of the headline. Lower-cased / casefolded forms.
_BADGE_WORDS = {
    "ексклюзив",
    "эксклюзив",
    "exclusive",
    "офіційно",
    "официально",
    "official",
    "фото",
    "photo",
    "відео",
    "видео",
    "video",
    "оновлено",
    "обновлено",
    "updated",
    "update",
    "топ",
    "top",
    "реклама",
    "advertisement",
    "advertorial",
    "sponsored",
    "терміново",
    "срочно",
    "breaking",
    "urgent",
    "спецпроєкт",
    "спецпроект",
    "промо",
    "promo",
    "партнерський",
    "партнерский",
    "фоторепортаж",
    "онлайн",
    "online",
    "live",
    "сюжет",
    "репортаж",
    "стрім",
    "stream",
}

# Multi-word badges, longest first. Matched as a whole leading phrase.
_MULTI_BADGES = (
    "на правах реклами",
    "на правах рекламы",
    "партнерський матеріал",
    "партнерский материал",
    "рекламний матеріал",
    "рекламный материал",
    "sponsored content",
    "paid partnership",
    "paid post",
)

# A leading badge of this kind is paid / promotional material.
_AD_BADGE_WORDS = {
    "реклама",
    "advertisement",
    "advertorial",
    "sponsored",
    "промо",
    "promo",
    "партнерський",
    "партнерский",
}
_AD_MULTI = {
    "на правах реклами",
    "на правах рекламы",
    "партнерський матеріал",
    "партнерский материал",
    "рекламний матеріал",
    "рекламный материал",
    "sponsored content",
    "paid partnership",
    "paid post",
}

# Tokens that are only stripped when they look like a label (CAPS / brackets /
# punctuation / another badge follows). Title-case "Фото з місця…" stays.
_CAUTIOUS = {
    "фото",
    "photo",
    "відео",
    "видео",
    "video",
    "онлайн",
    "online",
    "live",
    "сюжет",
    "репортаж",
    "стрім",
    "stream",
}

_BADGE_CLASS_RE = re.compile(
    r"(badge|label|tag|flag|chip|kicker|rubric|exclusive|oficial|official|markera?)\b",
    re.I,
)

_MULTI_ALT = "|".join(re.escape(p) for p in _MULTI_BADGES)
_WORD_ALT = "|".join(sorted((re.escape(w) for w in _BADGE_WORDS), key=len, reverse=True))
# Optional brackets / quotes, a badge (multi-word first), then separators.
_LEADING = re.compile(
    rf"^[\s\[\(\{{«\"'']*(?:(?P<multi>{_MULTI_ALT})|(?P<word>{_WORD_ALT}))"
    rf"(?=$|[\s\]\)\}}»\"':|/;,\.·•]|[–—]|-(?!\w))"
    rf"[\s\]\)\}}»\"']*(?P<sep>[:|/;,·•]|[-–—])?[\s\]\)\}}»\"']*",
    re.I | re.UNICODE,
)

_MIN_REMAINDER = 8


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").casefold().strip()


def _is_ad_badge(token: str) -> bool:
    folded = _fold(token)
    return folded in _AD_BADGE_WORDS or folded in _AD_MULTI


def _site_suffix(title: str, site_name: str = "") -> str:
    """Drop a trailing ' - Publisher' / ' | Publisher' / ' — Publisher' suffix."""
    text = unicodedata.normalize("NFKC", title or "").strip()
    if not text:
        return ""
    for sep in (" - ", " — ", " | ", " – "):
        if sep in text:
            head, _, tail = text.rpartition(sep)
            if head and tail and len(tail) <= 60:
                if not site_name or _fold(tail) == _fold(site_name) or len(tail) <= 40:
                    return head.strip()
    return text


def _looks_like_headline(text: str, site_name: str = "") -> bool:
    t = (text or "").strip()
    if len(t) < _MIN_REMAINDER:
        return False
    if site_name and _fold(t) == _fold(site_name):
        return False
    return True


def _remainder_ok(had_separator: bool, rest: str) -> bool:
    rest = rest.strip()
    if len(rest) < _MIN_REMAINDER:
        return False
    if had_separator:
        return True
    first = rest[0]
    if first.isdigit() or first in "«„“\"'(":
        return True
    return first.isupper()


def _split_leading_badges(title: str) -> tuple[list[str], str]:
    """Return ``(badges, remainder)``. Remainder is the original text when nothing is peeled."""
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", title or "")).strip()
    if not text:
        return [], ""
    badges: list[str] = []
    cursor = text
    while cursor and len(badges) < 6:
        m = _LEADING.match(cursor)
        if not m:
            break
        token = (m.group("multi") or m.group("word") or "").strip()
        if not token:
            break
        rest = cursor[m.end():]
        folded = _fold(token)
        raw_prefix = m.group(0)
        had_sep = bool(m.group("sep"))
        bracketed = bool(re.search(r"[\[\(\{«]", raw_prefix[:3] or raw_prefix))
        all_caps = token.isupper() and any(ch.isalpha() for ch in token)
        if folded in {"топ", "top"} and re.match(r"^[-–—]?\s*\d", rest):
            break
        if folded in _CAUTIOUS:
            next_is_badge = bool(_LEADING.match(rest.strip()))
            if not (all_caps or bracketed or had_sep or next_is_badge):
                break
        if not _remainder_ok(had_sep, rest):
            break
        badges.append(token)
        cursor = rest.strip()
    if not badges:
        return [], text
    return badges, cursor


def strip_leading_title_badges(title: str) -> str:
    """Peel leading editorial labels; return the original string when none apply."""
    badges, rest = _split_leading_badges(title)
    if badges and rest:
        return rest
    return unicodedata.normalize("NFKC", title or "").strip()


def leading_title_badges(title: str) -> list[str]:
    badges, _rest = _split_leading_badges(title)
    return badges


def leading_ad_title_badges(title: str) -> list[str]:
    """Paid-content badges at the start of a raw title (before stripping)."""
    return [b for b in leading_title_badges(title) if _is_ad_badge(b)]


def _is_badge_element(tag: Tag) -> bool:
    if not isinstance(tag, Tag):
        return False
    text = tag.get_text(" ", strip=True)
    if not text or len(text) > 40:
        return False
    words = text.split()
    if len(words) > 4:
        return False
    folded = _fold(text)
    if folded in _AD_MULTI or folded in { _fold(p) for p in _MULTI_BADGES }:
        return True
    tokens = [_fold(re.sub(r"^[^\w]+|[^\w]+$", "", w, flags=re.UNICODE)) for w in words]
    tokens = [t for t in tokens if t]
    if tokens and all(t in _BADGE_WORDS or t in _AD_BADGE_WORDS for t in tokens):
        return True
    classes = " ".join(tag.get("class") or []) + " " + (tag.get("id") or "")
    style = tag.get("style") or ""
    if _BADGE_CLASS_RE.search(classes) and (tokens and all(t in _BADGE_WORDS or len(t) <= 16 for t in tokens)):
        return True
    if "uppercase" in style.lower() and tokens and all(t in _BADGE_WORDS or t.isupper() for t in words):
        return True
    return False


def heading_text_without_badges(heading: Tag | None) -> str:
    """Visible headline with badge / label child elements removed.

    Does not mutate ``heading``, so later advertorial scans still see the
    raw labels on the page soup.
    """
    if heading is None:
        return ""
    parts: list[str] = []
    for child in heading.contents:
        if isinstance(child, Tag):
            if _is_badge_element(child):
                continue
            # Nested wrappers (a label row next to the title text).
            if child.find(True):
                inner = heading_text_without_badges(child)
            else:
                inner = child.get_text(" ", strip=True)
            if inner:
                parts.append(inner)
        else:
            piece = str(child).strip()
            if piece:
                parts.append(piece)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def raw_heading_text(heading: Tag | None) -> str:
    if heading is None:
        return ""
    return re.sub(r"\s+", " ", heading.get_text(" ", strip=True)).strip()


def choose_article_title(
    heading: str = "",
    og_title: str = "",
    rss_title: str = "",
    site_name: str = "",
) -> str:
    """Pick a clean headline: stripped heading, then og:title, then RSS."""
    heading_c = strip_leading_title_badges(heading or "")
    og_c = strip_leading_title_badges(_site_suffix(og_title or "", site_name))
    rss_c = strip_leading_title_badges(rss_title or "")
    if _looks_like_headline(heading_c, site_name):
        return heading_c
    if _looks_like_headline(og_c, site_name):
        return og_c
    if _looks_like_headline(rss_c, site_name):
        return rss_c
    return heading_c or og_c or rss_c or (heading or "").strip() or (og_title or "").strip() or (rss_title or "").strip()


def resolve_page_title(
    heading_tag: Tag | None,
    og_title: str = "",
    rss_title: str = "",
    site_name: str = "",
) -> tuple[str, list[str]]:
    """Return ``(clean_title, leading_ad_badges_from_raw)``.

    Ad badges are taken from the raw heading (and, if none, the RSS title)
    *before* stripping, so a «Реклама» label still reaches the advertorial
    filter.
    """
    raw = raw_heading_text(heading_tag)
    heading = heading_text_without_badges(heading_tag)
    ad = leading_ad_title_badges(raw) or leading_ad_title_badges(rss_title or "")
    title = choose_article_title(
        heading=heading,
        og_title=og_title,
        rss_title=rss_title,
        site_name=site_name,
    )
    return title, ad
