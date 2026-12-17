"""HTML listing fallback for an RSS source whose feed is broken (`html_fallback_urls`).

pushkinska.net redesigned the site in December 2026; since then its RSS (`/feed/`,
`/odessa/feed/`), the WP REST API and the sitemaps answer HTTP 500 ("Database Error"),
while the HTML category pages and article pages still load. When such an RSS source
fails (request error, HTTP >= 400, or an unparseable body) and the feed lists
`html_fallback_urls`, those public category pages are read instead and turned into
items in the RSS item shape, so article pages are scraped, dated and filtered exactly
like RSS items. When the RSS works again it is used as before and the listings are
not requested.

Listing cards are WordPress posts: `<div id="post-<id>">` / `<article id="post-<id>">`
with a heading link (`h2/h3/h4.pfy-post-title > a`). The guid is built as
`https://pushkinska.net/?p=<id>`, the same guid the RSS used, so items the feed has
already handled are skipped by guid. The dates printed on the listing cards are wrong
(every card shows the same day), so no feed date is set: the engine reads the real
publish time from the article page (article:published_time).

The same post can be linked under different sections over time (the RSS once gave
`/raznoe/<slug>/`, the listing now gives `/odessa/<slug>/`), and older stored rows
have no `?p=` guid. Items whose slug matches a stored article of the same host are
therefore dropped as well.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from lxml import html as lhtml

from newsfeed.rss_fetch import clean_title

log = logging.getLogger(__name__)

_POST_ID_RE = re.compile(r"^post-(\d+)$")
_SKIP_SECTIONS = {"tag", "author", "page", "category", "wp-content", "wp-json", "feed"}


def _slug(url: str) -> str:
    path = unquote(urlparse(url or "").path or "").rstrip("/")
    return path.rsplit("/", 1)[-1].lower() if path else ""


def _host(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def parse_listing(content: bytes | str, page_url: str, feed: dict[str, Any]) -> list[dict[str, Any]]:
    """Items from one HTML category page (cards with a WordPress post id)."""
    if isinstance(content, bytes):
        # Pages are UTF-8; without a declared charset lxml would guess latin-1.
        content = content.decode("utf-8", "replace")
    try:
        doc = lhtml.fromstring(content)
    except Exception as exc:  # noqa: BLE001
        log.error("html_listing %s: cannot parse %s: %s", feed.get("id"), page_url, exc)
        return []
    site_host = _host(page_url)
    feed_id = feed.get("id") or feed.get("url")
    out: list[dict[str, Any]] = []
    for node in doc.xpath('//*[@id]'):
        m = _POST_ID_RE.match(node.get("id") or "")
        if not m:
            continue
        classes = node.get("class") or ""
        if "type-post" not in classes and "hentry" not in classes:
            continue
        anchors = node.xpath('.//*[self::h2 or self::h3 or self::h4][contains(@class,"pfy-post-title")]//a[@href]')
        if not anchors:
            anchors = node.xpath('.//*[self::h2 or self::h3 or self::h4]//a[@href]')
        if not anchors:
            continue
        a = anchors[0]
        link = urljoin(page_url, (a.get("href") or "").strip())
        parts = urlparse(link)
        if _host(link) != site_host:
            continue
        segs = [s for s in (parts.path or "").split("/") if s]
        if len(segs) < 2 or segs[0].lower() in _SKIP_SECTIONS:
            continue
        link = parts._replace(query="", fragment="").geturl()
        heading = a.getparent()
        title = (heading.get("title") or "").strip() if heading is not None else ""
        title = clean_title(" ".join((title or a.text_content() or "").split()))
        out.append(
            {
                "source_url": link,
                "google_url": None,
                "guid": f"{parts.scheme or 'https'}://{parts.netloc}/?p={m.group(1)}",
                "feed_id": feed_id,
                "feed_url": feed.get("url"),
                "title": title,
                "raw_title": title,
                "publisher": feed.get("name") or "",
                "author": "",
                "category": feed.get("category") or "",
                # Listing dates are unreliable: let the article page supply the date.
                "published_at": None,
                "feed_published_raw": "",
                "summary": "",
            }
        )
    return out


def known_slugs(conn, host: str) -> set[str]:
    """Slugs of this host's articles already stored in state (any section / guid form)."""
    slugs: set[str] = set()
    if conn is None:
        return slugs
    try:
        rows = conn.execute(
            "SELECT source_url, canonical_url, guid FROM articles "
            "WHERE source_url LIKE ? OR canonical_url LIKE ?",
            (f"%{host}/%", f"%{host}/%"),
        ).fetchall()
    except Exception as exc:  # noqa: BLE001
        log.warning("html_listing: cannot read stored URLs: %s", exc)
        return slugs
    for row in rows:
        for value in tuple(row):
            if value and _host(value) == host and "?p=" not in value:
                s = _slug(value)
                if s:
                    slugs.add(s)
    return slugs


def _get(session, url: str, timeout: float):
    last = None
    for attempt in range(2):  # the site occasionally stalls; one retry
        try:
            resp = session.get(url, timeout=timeout, headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
            if resp.status_code == 200:
                return resp
            last = f"HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            last = type(exc).__name__
        if attempt == 0:
            time.sleep(2)
    log.error("html_listing %s: %s", url, last)
    return None


def fetch_html_listing_fallback(
    feed: dict[str, Any], session, timeout: float, conn=None
) -> tuple[bool, list[dict[str, Any]]]:
    """Read the feed's HTML listing pages; (at least one page read, unseen items)."""
    urls = feed.get("html_fallback_urls") or []
    if isinstance(urls, str):
        urls = [urls]
    feed_id = feed.get("id") or feed.get("url")
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_slugs: set[str] = set()
    pages_ok = 0
    for page in urls:
        resp = _get(session, page, timeout)
        if resp is None:
            continue
        got = parse_listing(resp.content, page, feed)
        if not got:
            log.error("html_listing %s: no posts parsed on %s", feed_id, page)
            continue
        pages_ok += 1
        for it in got:
            s = _slug(it["source_url"])
            if it["guid"] in seen_ids or s in seen_slugs:
                continue
            seen_ids.add(it["guid"])
            seen_slugs.add(s)
            items.append(it)
    stored = known_slugs(conn, _host(feed.get("url") or urls[0])) if items else set()
    fresh = [it for it in items if _slug(it["source_url"]) not in stored]
    log.info(
        "html_listing fallback %s: %d/%d listing pages read, %d posts, %d not seen before (by slug)",
        feed_id, pages_ok, len(urls), len(items), len(fresh),
    )
    return pages_ok > 0, fresh
