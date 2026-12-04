"""Reject site-chrome / default / placeholder images as lead photos.

A publishable lead must be a real article photo, not a logo, author avatar,
default Open Graph card, or a tiny / extreme-aspect site element. When the
same static image is the lead on several stories from one outlet, it is
treated as a site default: a unique in-article photo is preferred, and the
item is dropped if nothing real remains.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any
from urllib.parse import parse_qs, urlparse

# Filename / path tokens that almost never belong to a story photo.
# "icon" is included (favicons, share icons); outlets that put real posters
# under a path like /newsIcon/ whitelist it with allow_image_re.
SKIP_IMG_RE = re.compile(
    r"(sprite|pixel|spacer|blank|icon|logo|avatar|emoji|badge|button|1x1|"
    r"tracking|doubleclick|advert|adservice|gravatar|share-|facebook\.com/tr|"
    r"google-preferred|google-news|gnews|openweathermap|brand-icon|"
    r"custom-logo|/fb32\.|/tg32\.|/vb32\.|/x32\.|/wa32\.|my_kiev_ico|"
    r"round_blog|/images/round_|placeholder|"
    r"default[-_]?(?:image|img|og|logo|avatar|photo|thumb|share|cover|banner|poster)|"
    r"fallback[-_]?(?:image|img|photo|og)|"
    r"no[-_]?(?:image|photo|pic|img)|"
    r"og[-_]?default|default[-_]?og|social[-_]?share|share[-_]?card|"
    r"/favicons?/)",
    re.I,
)

_DIM_IN_PATH_RE = re.compile(r"(?:^|[^\d])(\d{2,4})x(\d{2,4})(?:[^\d]|$)")
_STATIC_DIR_RE = re.compile(
    r"/(?:images|img|static|assets|themes?|dist-assets|resources/img)/",
    re.I,
)
_ARTICLE_PATH_RE = re.compile(
    r"/20\d{2}/\d{2}/|/photos/news/|/resources/photos/|/uploads/20\d{2}/",
    re.I,
)

# Square or smaller than a typical thumbnail, or a banner-like strip.
_TINY_SIDE = 120
_EXTREME_RATIO = 4.0


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def declared_image_size(
    url: str,
    width: int | None = None,
    height: int | None = None,
) -> tuple[int, int] | None:
    """Best width/height from caller, the query string, or an NxN path token."""
    w, h = _as_int(width), _as_int(height)
    if w and h:
        return w, h
    parsed = urlparse(url or "")
    query = parse_qs(parsed.query)
    for w_key, h_key in (("w", "h"), ("width", "height")):
        qw = _as_int((query.get(w_key) or [None])[0])
        qh = _as_int((query.get(h_key) or [None])[0])
        if qw and qh:
            return qw, qh
    match = _DIM_IN_PATH_RE.search(parsed.path or "")
    if match:
        return int(match.group(1)), int(match.group(2))
    return None


def is_tiny_or_extreme(width: int, height: int) -> bool:
    if width <= 0 or height <= 0:
        return False
    if width <= _TINY_SIDE and height <= _TINY_SIDE:
        return True
    if max(width, height) < 160:
        return True
    ratio = width / height
    return ratio >= _EXTREME_RATIO or ratio <= 1.0 / _EXTREME_RATIO


def is_chrome_image(
    url: str,
    width: int | None = None,
    height: int | None = None,
) -> bool:
    """True for logos, default og/share cards, avatars, tiny or extreme-aspect art."""
    if not url:
        return True
    if SKIP_IMG_RE.search(url):
        return True
    size = declared_image_size(url, width, height)
    if size and is_tiny_or_extreme(*size):
        return True
    return False


def looks_article_specific(url: str) -> bool:
    """True when the path looks like a per-story photo, not a static site asset."""
    path = urlparse(url or "").path or ""
    if _ARTICLE_PATH_RE.search(path):
        return True
    if _STATIC_DIR_RE.search(path) and not _ARTICLE_PATH_RE.search(path):
        return False
    return False


def normalize_image_key(url: str) -> str:
    parsed = urlparse(url or "")
    return f"{parsed.netloc.lower()}{parsed.path}"


def _get(item: Any, key: str, default: Any = "") -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    try:
        keys = item.keys()
        return item[key] if key in keys else default
    except Exception:
        return default


def _page_url(item: Any) -> str:
    for key in ("canonical_url", "source_url", "link"):
        value = _get(item, key, "")
        if isinstance(value, str) and value.startswith("http"):
            return value
    return ""


def _publisher_host(item: Any) -> str:
    return (urlparse(_page_url(item)).hostname or "").lower()


def candidate_image_urls(item: Any) -> list[str]:
    """Lead first, then the rest of ``images`` / ``images_json``, de-duplicated."""
    lead = _get(item, "lead_image") or ""
    if not isinstance(lead, str):
        lead = ""
    lead = lead.strip()
    images = _get(item, "images", None)
    if images is None:
        raw = _get(item, "images_json") or "[]"
        if isinstance(raw, list):
            images = raw
        else:
            try:
                images = json.loads(raw or "[]")
            except (TypeError, json.JSONDecodeError):
                images = []
    if not isinstance(images, list):
        images = []
    out: list[str] = []
    for url in [lead, *images]:
        if not isinstance(url, str):
            continue
        url = url.strip()
        if url and url not in out:
            out.append(url)
    return out


def image_is_usable(
    url: str,
    page_url: str = "",
    width: int | None = None,
    height: int | None = None,
) -> bool:
    """True when ``url`` may be a lead: http(s), not chrome, allowed by the site profile."""
    if not url or " " in url or not re.match(r"^https?://", url, re.I):
        return False
    profile: dict[str, Any] = {}
    if page_url:
        try:
            from newsfeed.sites import profile_for

            profile = profile_for(page_url) or {}
        except Exception:
            profile = {}
    allow = profile.get("allow_image_re")
    if allow and re.search(allow, url, re.I):
        skip = profile.get("skip_image_re")
        return not (skip and re.search(skip, url, re.I))
    if is_chrome_image(url, width=width, height=height):
        return False
    skip = profile.get("skip_image_re")
    if skip and re.search(skip, url, re.I):
        return False
    return True


def usable_image_urls(
    item: Any,
    shared_defaults: set[str] | None = None,
) -> list[str]:
    """Usable photos in preference order, optionally skipping site-default URLs."""
    page = _page_url(item)
    usable = [url for url in candidate_image_urls(item) if image_is_usable(url, page)]
    if not shared_defaults:
        return usable
    unique = [url for url in usable if normalize_image_key(url) not in shared_defaults]
    return unique or usable


def choose_lead(item: Any, shared_defaults: set[str] | None = None) -> str:
    urls = usable_image_urls(item, shared_defaults)
    return urls[0] if urls else ""


def shared_default_keys(items: list[Any], min_count: int = 2) -> set[str]:
    """Image keys that look like a per-outlet default (same lead on many stories).

    A photo that already looks article-specific (dated uploads, /photos/news/)
    is never treated as a default just because two stories share it. A static
    path reused twice, or any non-article path reused ``min_count`` times
    from the same outlet, is.
    """
    counts: Counter[tuple[str, str]] = Counter()
    for item in items:
        lead = choose_lead(item)
        if not lead:
            # Fall back to the raw stored lead so a chrome default still clusters.
            raw = (_get(item, "lead_image") or "").strip() if isinstance(_get(item, "lead_image") or "", str) else ""
            lead = raw
        if not lead:
            continue
        host = _publisher_host(item)
        if not host:
            continue
        counts[(host, normalize_image_key(lead))] += 1
    keys: set[str] = set()
    for (host, key), count in counts.items():
        if count < min_count:
            continue
        # Reconstruct a URL-like string for the article-specific check from the key.
        sample = f"https://{key}" if "://" not in key else key
        if looks_article_specific(sample):
            continue
        keys.add(key)
    return keys


def strip_chrome_images(html: str, page_url: str = "") -> str:
    """Drop chrome/placeholder <img> tags from stored article HTML."""
    if not html or "<img" not in html.lower():
        return html
    from bs4 import BeautifulSoup, Tag

    soup = BeautifulSoup(html, "lxml")
    root = soup.body or soup
    changed = False
    for img in list(root.find_all("img")):
        src = img.get("src") or ""
        if image_is_usable(src, page_url):
            continue
        parent = img.parent
        img.decompose()
        changed = True
        if (
            parent
            and isinstance(parent, Tag)
            and parent.name in {"p", "figure", "div", "span", "a"}
            and not parent.get_text(strip=True)
            and not parent.find("img")
        ):
            parent.decompose()
    if not changed:
        return html
    if soup.body:
        return "".join(str(child) for child in soup.body.children).strip()
    return str(soup).strip()


def refresh_item_lead(item: dict[str, Any], shared_defaults: set[str] | None = None) -> bool:
    """Rewrite ``lead_image`` / ``images`` / HTML on a stored item. True if it changed."""
    page = _page_url(item)
    if "images" not in item or item.get("images") is None:
        raw = item.get("images_json") or "[]"
        if isinstance(raw, list):
            item["images"] = list(raw)
        else:
            try:
                item["images"] = json.loads(raw or "[]")
            except (TypeError, json.JSONDecodeError):
                item["images"] = []
    old_lead = item.get("lead_image") or ""
    old_html = item.get("content_html") or ""
    new_lead = choose_lead(item, shared_defaults)
    new_images = usable_image_urls(item, shared_defaults)
    new_html = strip_chrome_images(old_html, page)
    changed = (new_lead != old_lead) or (new_html != old_html) or (new_images != (item.get("images") or []))
    item["lead_image"] = new_lead
    item["images"] = new_images
    item["images_json"] = json.dumps(new_images, ensure_ascii=False)
    item["content_html"] = new_html
    return changed


def refresh_feed_leads(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fix chrome/default leads on a batch of feed rows. Returns the ones that changed."""
    shared = shared_default_keys(rows)
    changed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if refresh_item_lead(row, shared):
            changed.append(row)
    return changed
