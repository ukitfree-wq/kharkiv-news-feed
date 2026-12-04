"""Drop pages that have no real article text and no real article photos.

Site chrome — sidebars, widgets, logos, banners, related-news thumbs — is
not article content. After it is stripped, a shell page (a title, maybe an
Open Graph card, and template images) must not enter the feed.

Status ``empty_article`` is terminal, like ``attachment_only``: the row is
stored so the URL is not retried every cycle, but it never appears in the
output feed.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from newsfeed.lead_image import (
    declared_image_size,
    is_chrome_image,
    is_tiny_or_extreme,
    normalize_image_key,
)

EMPTY_ARTICLE_STATUS = "empty_article"

# A lede shorter than this, with no real in-body photos, is not a story.
MIN_REAL_TEXT = 80
# A caption-only photo report is kept when this many real photos remain.
MIN_GALLERY_PHOTOS = 2

# class / id / role tokens for site-template containers (not the article body).
CHROME_CONTAINER_RE = re.compile(
    r"(sidebar|side-bar|side_bar|widget|footer|site-header|page-header|"
    r"masthead|navbar|nav-menu|menubar|custom-logo|site-logo|branding|"
    r"related|read-also|readalso|more-news|recommend|popular|"
    r"breadcrumbs|share-box|social-share|socials|modal|"
    r"advert|adsbygoogle|ad-slot|ad-block|ad-container|"
    r"media_image|top-sidebar|top_sidebar|foot-logo|foot_logo|"
    r"cookie|newsletter|promo-banner|site-banner)",
    re.I,
)

# Tag names that are almost always page chrome when they wrap an image.
_CHROME_TAGS = frozenset({"aside", "nav", "footer"})

# Short standalone lines that are template chrome, not article prose.
_CHROME_LINE_RE = re.compile(
    r"^\s*(?:тв-?про[еє]кти\s*)?(?:архів\s+випусків)\s*$"
    r"|^\s*газета\s+[«\"“\"].{0,60}[»\"”\"]\s*$"
    r"|^\s*(?:категорія|рубрика|теги|мітки|автор|авторка)\s*:.*$"
    r"|^\s*читайте\s+нас\s+у\b.*$"
    r"|^\s*(?:підпишіться|підписуйтесь|підписатися)\s+на\b.*$"
    r"|^\s*(?:share\s+this|поділитися|поделиться)\s*$",
    re.I,
)

# Phrases that mark a stored body as a chrome dump (e.g. trafilatura recall
# of an Infocity sidebar) even when they are not alone on a line.
_CHROME_PHRASE_RE = re.compile(
    r"архів\s+випусків|тв-?про[еє]кти",
    re.I,
)

_TITLE_CRUMB_RE = re.compile(r"^\s*/\s*\S.+$")
_AUTHOR_DATE_RE = re.compile(
    r"^\s*(?:\d{1,2}[./]\d{1,2}[./]\d{2,4}(?:\s+\d{1,2}:\d{2})?\s*)?(?:[-–—]\s*)?(?:автор\s*:.*)?\s*$",
    re.I,
)


def is_in_chrome_container(tag: Any) -> bool:
    """True when ``tag`` sits in a sidebar, widget, footer, logo or similar."""
    node = tag
    hops = 0
    while node is not None and hops < 12:
        name = (getattr(node, "name", None) or "").lower()
        # <body> / <html> carry site-wide theme classes (WordPress adds
        # ``wp-custom-logo`` and often ``has-sidebar``). Those describe the
        # page, not a wrapper around this image — stop without matching them.
        if name in {"body", "html", "[document]"}:
            break
        if name in _CHROME_TAGS:
            return True
        classes = " ".join(node.get("class") or []) if hasattr(node, "get") else ""
        ident = node.get("id") or "" if hasattr(node, "get") else ""
        role = node.get("role") or "" if hasattr(node, "get") else ""
        blob = " ".join([name, classes, ident, role])
        if blob and CHROME_CONTAINER_RE.search(blob):
            # An article-level <header> often wraps the headline / hero;
            # only treat it as chrome when the token is more specific.
            if name == "header" and not re.search(
                r"site-header|page-header|masthead|navbar|branding|custom-logo|site-logo",
                blob,
                re.I,
            ):
                node = getattr(node, "parent", None)
                hops += 1
                continue
            return True
        node = getattr(node, "parent", None)
        hops += 1
    return False


def _plain(value: str) -> str:
    if not value:
        return ""
    if "<" in value and ">" in value:
        from bs4 import BeautifulSoup

        return BeautifulSoup(value, "lxml").get_text(" ", strip=True)
    return " ".join(value.split())


def _lines_of(text: str) -> list[str]:
    raw = text.replace("\r", "\n")
    # Also split on typical block boundaries already flattened to spaces
    # when the only source is a single get_text(" ") string.
    parts = re.split(r"[\n\u2028]+", raw)
    lines: list[str] = []
    for part in parts:
        bit = " ".join(part.split())
        if bit:
            lines.append(bit)
    return lines


def real_article_text(text_or_html: str, title: str = "") -> str:
    """Article prose after template lines (archives, tags, 'share this') are removed."""
    text = _plain(text_or_html or "")
    if not text:
        return ""
    title_norm = " ".join((title or "").split()).casefold()
    kept: list[str] = []
    for line in _lines_of(text):
        folded = line.casefold()
        if title_norm and (folded == title_norm or folded.endswith(title_norm)):
            # Breadcrumb or repeated headline.
            if len(line) <= len(title or "") + 40:
                continue
        if _CHROME_LINE_RE.match(line) or _AUTHOR_DATE_RE.match(line):
            continue
        if _TITLE_CRUMB_RE.match(line) and (not title_norm or title_norm in folded):
            continue
        kept.append(line)
    leftover = " ".join(kept)
    leftover = _CHROME_PHRASE_RE.sub(" ", leftover)
    leftover = re.sub(
        r"газета\s+[«\"“\"].{0,60}[»\"”\"]",
        " ",
        leftover,
        flags=re.I,
    )
    return " ".join(leftover.split()).strip()


def has_chrome_phrases(text_or_html: str) -> bool:
    """True when the body still contains template phrases like «Архів випусків»."""
    text = _plain(text_or_html or "")
    return bool(text and _CHROME_PHRASE_RE.search(text))


def _item_get(item: Any, key: str, default: Any = "") -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    try:
        return item[key] if key in item.keys() and item[key] is not None else default
    except Exception:
        return default


def _as_images(item: Any) -> list[str]:
    images = _item_get(item, "images", None)
    if images is None:
        raw = _item_get(item, "images_json", "[]")
        if isinstance(raw, list):
            images = raw
        else:
            try:
                images = json.loads(raw or "[]")
            except (TypeError, json.JSONDecodeError):
                images = []
    if not isinstance(images, list):
        return []
    out: list[str] = []
    for url in images:
        if isinstance(url, str) and url.strip() and url.strip() not in out:
            out.append(url.strip())
    return out


def _html_images(html: str) -> list[str]:
    if not html or "<img" not in html.lower():
        return []
    from bs4 import BeautifulSoup

    urls: list[str] = []
    soup = BeautifulSoup(html, "lxml")
    for img in (soup.body or soup).find_all("img"):
        src = (img.get("src") or "").strip()
        if src and src not in urls:
            urls.append(src)
    return urls


def is_widget_sized(url: str, width: int | None = None, height: int | None = None) -> bool:
    """True for typical theme thumbs (widget_thumb 350×200, 80×80 sliders, …)."""
    size = declared_image_size(url, width, height)
    if not size:
        return False
    w, h = size
    if is_tiny_or_extreme(w, h):
        return True
    if (w, h) in {(350, 200), (100, 100), (220, 175), (155, 115), (255, 150), (230, 96)}:
        return True
    # A short side at or under 200px with a modest long side is a teaser, not a report photo.
    if min(w, h) <= 200 and max(w, h) < 400:
        return True
    return False


def is_real_article_photo(
    url: str,
    width: int | None = None,
    height: int | None = None,
) -> bool:
    """True for a photo that may belong to the story, not a logo/banner/widget thumb."""
    if not url or is_chrome_image(url, width=width, height=height):
        return False
    if is_widget_sized(url, width=width, height=height):
        return False
    return True


def real_article_photos(item: Any, shared_keys: set[str] | None = None) -> list[str]:
    """De-duplicated in-item photos that are not chrome / shared template assets."""
    urls = _as_images(item)
    html = _item_get(item, "content_html", "") or ""
    for src in _html_images(html):
        if src not in urls:
            urls.append(src)
    out: list[str] = []
    shared_keys = shared_keys or set()
    for url in urls:
        if shared_keys and normalize_image_key(url) in shared_keys:
            continue
        if not is_real_article_photo(url):
            continue
        if url not in out:
            out.append(url)
    return out


def shared_template_image_keys(items: list[Any], min_count: int = 3) -> set[str]:
    """Image keys reused on many stories from the same outlet (sidebar widgets).

    Dated upload paths are included: Infocity widget banners live under
    ``/uploads/20xx/`` but appear on every article. A unique event photo
    used as the lead on two follow-ups is left alone. An *extra* image that
    is not the lead on two or more stories is treated as template chrome
    (the same sidebar widget on every page).
    """
    from urllib.parse import urlparse

    counts: Counter[tuple[str, str]] = Counter()
    lead_counts: Counter[tuple[str, str]] = Counter()
    for item in items:
        page = (
            _item_get(item, "canonical_url", "")
            or _item_get(item, "source_url", "")
            or _item_get(item, "link", "")
            or ""
        )
        host = (urlparse(page).hostname or "").lower()
        if not host:
            continue
        seen: set[str] = set()
        urls = _as_images(item) + _html_images(_item_get(item, "content_html", "") or "")
        lead = (_item_get(item, "lead_image", "") or "").strip()
        lead_key = normalize_image_key(lead) if lead else ""
        for url in urls:
            key = normalize_image_key(url)
            if not key or key in seen:
                continue
            seen.add(key)
            counts[(host, key)] += 1
            if lead_key and key == lead_key:
                lead_counts[(host, key)] += 1
    keys: set[str] = set()
    for (host, key), n in counts.items():
        if n >= min_count:
            keys.add(key)
            continue
        # Extra (non-lead) image reused on two stories: a sidebar widget.
        if n >= 2 and lead_counts[(host, key)] == 0:
            keys.add(key)
    return keys


def empty_article_reason(item: Any, shared_keys: set[str] | None = None) -> str:
    """A skip reason when the item has no real prose and no real article photos.

    An Open Graph / featured card alone does not keep a shell page in the feed.
    A caption-only gallery is kept when at least ``MIN_GALLERY_PHOTOS`` real
    photos remain and the body is not a template-chrome dump.
    """
    if isinstance(item, dict):
        title = item.get("title") or ""
        html = item.get("content_html") or ""
        text = item.get("content_text") or ""
        body_images = item.get("body_images")
    else:
        def _get(key: str, default: str = "") -> str:
            try:
                return item[key] if key in item.keys() and item[key] is not None else default
            except Exception:
                return default

        title = _get("title")
        html = _get("content_html")
        text = _get("content_text")
        body_images = None
        try:
            if "body_images" in item.keys():
                body_images = item["body_images"]
        except Exception:
            body_images = None

    prose = real_article_text(text or html, title=title)
    if len(prose) >= MIN_REAL_TEXT:
        return ""

    if isinstance(body_images, list):
        photos = [
            u for u in body_images
            if isinstance(u, str) and is_real_article_photo(u)
            and not (shared_keys and normalize_image_key(u) in shared_keys)
        ]
        # De-dup while preserving order.
        seen: set[str] = set()
        uniq: list[str] = []
        for url in photos:
            if url not in seen:
                seen.add(url)
                uniq.append(url)
        photos = uniq
    else:
        photos = real_article_photos(item, shared_keys)

    chrome_dump = has_chrome_phrases(text or html)
    if chrome_dump or len(photos) < MIN_GALLERY_PHOTOS:
        return (
            f"empty_article:text={len(prose)};photos={len(photos)}"
            + (";chrome" if chrome_dump else "")
        )
    return ""

def strip_template_from_html(
    html: str,
    page_url: str = "",
    shared_keys: set[str] | None = None,
) -> str:
    """Drop template images and standalone chrome phrases from stored article HTML."""
    if not html:
        return html
    from bs4 import BeautifulSoup, Tag

    from newsfeed.lead_image import image_is_usable

    soup = BeautifulSoup(html, "lxml")
    root = soup.body or soup
    shared_keys = shared_keys or set()
    for img in list(root.find_all("img")):
        src = (img.get("src") or "").strip()
        drop = False
        if shared_keys and normalize_image_key(src) in shared_keys:
            drop = True
        elif is_in_chrome_container(img):
            drop = True
        elif not is_real_article_photo(src) or not image_is_usable(src, page_url):
            drop = True
        if not drop:
            continue
        parent = img.parent
        img.decompose()
        if (
            parent
            and isinstance(parent, Tag)
            and parent.name in {"p", "figure", "div", "span", "a"}
            and not parent.get_text(strip=True)
            and not parent.find("img")
        ):
            parent.decompose()
    for tag in list(root.find_all(["p", "h1", "h2", "h3", "h4", "div", "span"])):
        if tag.parent is None:
            continue
        if tag.find("img"):
            continue
        text = tag.get_text(" ", strip=True)
        if not text:
            continue
        if _CHROME_LINE_RE.match(text) or _AUTHOR_DATE_RE.match(text):
            tag.decompose()
    # A chrome dump (sidebar recall with «Архів випусків» and no real prose)
    # should not keep the leftover widget photos either.
    current = "".join(str(child) for child in (soup.body or soup).children)
    if has_chrome_phrases(html) and not real_article_text(current):
        for img in list(root.find_all("img")):
            parent = img.parent
            img.decompose()
            if (
                parent
                and isinstance(parent, Tag)
                and parent.name in {"p", "figure", "div", "span", "a"}
                and not parent.get_text(strip=True)
                and not parent.find("img")
            ):
                parent.decompose()
    if soup.body:
        return "".join(str(child) for child in soup.body.children).strip()
    return str(soup).strip()
