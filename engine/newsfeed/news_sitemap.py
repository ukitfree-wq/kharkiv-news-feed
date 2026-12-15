"""News sources read from a Google-News sitemap (`type: news_sitemap`).

dumka.media («Думка», Kharkiv) has no RSS (/rss, /feed, /ukr/rss are 404). Its robots.txt
points to a sitemap index that lists `newsukr.xml`: the Ukrainian-edition Google-News
sitemap of roughly the last two days (about 50 items), regenerated every few minutes.
Each <url> carries the article link, <news:publication_date> (ISO with the Kyiv
offset), <news:title> and <news:language>. This source reads that public XML file
(no login, no cookies, no challenge handling) and returns items in the RSS item
shape, so article pages are scraped and filtered like RSS items.

Only links under `/ukr/` are kept (never the Russian `/rus/` edition), and only
entries whose <news:language> is `uk` (when present). A feed's `exclude_url_re`
drops further sections (blogs, sponsored special projects).
"""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlparse

from lxml import etree

from newsfeed.dates import parse_datetime
from newsfeed.rss_fetch import _exclude_re, clean_title

log = logging.getLogger(__name__)

_SM = "http://www.sitemaps.org/schemas/sitemap/0.9"
_NEWS = "http://www.google.com/schemas/sitemap-news/0.9"
_UKR_PATH_RE = re.compile(r"^/ukr/", re.I)


def _text(node, path: str) -> str:
    el = node.find(path)
    return (el.text or "").strip() if el is not None and el.text else ""


def parse_news_sitemap(content: bytes, feed: dict[str, Any]) -> list[dict[str, Any]]:
    """Items from a Google-News sitemap body (Ukrainian /ukr/ articles only)."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    try:
        root = etree.fromstring(content, parser=parser)
    except Exception as exc:  # noqa: BLE001
        log.error("news_sitemap %s: not XML: %s", feed.get("id"), exc)
        return []
    if root is None or not root.tag.endswith("urlset"):
        log.error("news_sitemap %s: not a sitemap urlset (possible block page)", feed.get("id"))
        return []
    feed_id = feed.get("id") or feed.get("url")
    exclude = _exclude_re(feed.get("exclude_url_re"))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for url in root.findall(f"{{{_SM}}}url"):
        link = _text(url, f"{{{_SM}}}loc")
        if not link or link in seen:
            continue
        parts = urlparse(link)
        if not _UKR_PATH_RE.match(parts.path or ""):
            continue
        lang = _text(url, f"{{{_NEWS}}}news/{{{_NEWS}}}publication/{{{_NEWS}}}language")
        if lang and lang.lower() != "uk":
            continue
        if exclude is not None and exclude.search(link):
            continue
        seen.add(link)
        title = clean_title(" ".join(_text(url, f"{{{_NEWS}}}news/{{{_NEWS}}}title").split()))
        raw_date = _text(url, f"{{{_NEWS}}}news/{{{_NEWS}}}publication_date") or _text(url, f"{{{_SM}}}lastmod")
        dt = parse_datetime(raw_date) if raw_date else None
        iso = dt.isoformat() if dt else None
        out.append(
            {
                "source_url": link,
                "google_url": None,
                "guid": link,
                "feed_id": feed_id,
                "feed_url": feed.get("url"),
                "title": title,
                "raw_title": title,
                "publisher": feed.get("name") or "",
                "author": "",
                "category": feed.get("category") or "",
                "published_at": iso,
                # Keep the original stamp (with offset) so the intake check honours the zone.
                "feed_published_raw": raw_date,
                "summary": "",
            }
        )
    return out


def fetch_news_sitemap_feeds(
    feeds: list[dict[str, Any]],
    session,
    timeout: float,
    stats: dict[str, Any],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for feed in feeds:
        url = feed["url"]
        feed_id = feed.get("id") or url
        try:
            resp = session.get(url, timeout=timeout, headers={"Accept": "application/xml, text/xml, */*"})
        except Exception as exc:  # noqa: BLE001
            log.error("news_sitemap %s: request failed: %s", feed_id, exc)
            stats["feeds_failed"] = stats.get("feeds_failed", 0) + 1
            continue
        if resp.status_code != 200:
            log.error("news_sitemap %s HTTP %s (%s)", feed_id, resp.status_code, url)
            stats["feeds_failed"] = stats.get("feeds_failed", 0) + 1
            continue
        got = parse_news_sitemap(resp.content, feed)
        if not got:
            log.error("news_sitemap %s: HTTP 200 but no items parsed (%s)", feed_id, url)
            stats["feeds_failed"] = stats.get("feeds_failed", 0) + 1
            continue
        stats["feeds_ok"] = stats.get("feeds_ok", 0) + 1
        stats["items"] = stats.get("items", 0) + len(got)
        log.info("news_sitemap %s (%s): HTTP %s, %d items", feed_id, urlparse(url).hostname, resp.status_code, len(got))
        items.extend(got)
    return items
