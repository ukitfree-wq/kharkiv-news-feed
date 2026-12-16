"""Status Quo (sq.com.ua): reject a body that is really another article's card.

Live "Обстріли Харкова <date>" chronicles start with one short line. When that
body is under the 80-char selector minimum, the generic fallback took the first
``<article>`` on the page, which is the "Вибір редакції" sidebar card: another
article's headline, its date stamp and its teaser. Such a body is not this
story and must not be exported.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

WRONG_BODY_STATUS = "empty_article"
WRONG_BODY_REASON = "wrong_body:sq_foreign_card"

_STAMP_RE = re.compile(r"\b\d{2}\.\d{2}\.20\d{2},\s*\d{1,2}:\d{2}")
_WORD_RE = re.compile(r"[а-яіїєґa-z0-9]+", re.I)
_LINK_RE = re.compile(r"href=[\"']([^\"']*/(?:ukr|rus)/[a-z_]+/\d{2}\.\d{2}\.\d{4}/[^\"'#?]+)", re.I)


def _stems(text: str) -> set[str]:
    return {w[:5] for w in _WORD_RE.findall((text or "").lower()) if len(w) >= 4}


def _slug(url: str) -> str:
    path = urlparse(url or "").path.rstrip("/")
    return path.rsplit("/", 1)[-1].lower()


def is_sq_url(url: str) -> bool:
    host = urlparse(url or "").netloc.lower()
    return host in {"sq.com.ua", "www.sq.com.ua"}


def sq_wrong_body_reason(item: dict[str, Any]) -> str:
    """Reason when an SQ body opens with a different article's headline + date stamp."""
    url = item.get("canonical_url") or item.get("source_url") or ""
    if not is_sq_url(url):
        return ""
    text = " ".join((item.get("content_text") or "").split())
    if not text:
        return ""
    head = text[:300]
    m = _STAMP_RE.search(head)
    if not m or m.start() < 15:
        return ""
    before = head[: m.start()].strip()
    title_stems = _stems(item.get("title") or "")
    if not title_stems:
        return ""
    # The headline printed before the stamp belongs to this article: fine.
    if len(title_stems & _stems(before)) / len(title_stems) >= 0.5:
        return ""
    # Otherwise require a second sign: the body shares almost no words with the
    # title, or its HTML links to a different SQ article from that headline.
    body_overlap = len(title_stems & _stems(text[:1500])) / len(title_stems)
    own = _slug(url)
    links_other = any(_slug(h) and _slug(h) != own for h in _LINK_RE.findall(item.get("content_html") or ""))
    if body_overlap <= 0.2 or links_other:
        return WRONG_BODY_REASON
    return ""
