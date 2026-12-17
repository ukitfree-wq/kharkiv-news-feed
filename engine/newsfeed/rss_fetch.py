"""Fetch arbitrary RSS/Atom feeds with conditional GET (ETag / Last-Modified)."""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

import feedparser
import requests

from newsfeed import polite
from newsfeed import proxy as relay
from newsfeed.dedup import is_google_news_url
from newsfeed.store import get_feed_meta, upsert_feed_meta

log = logging.getLogger(__name__)

_ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z]+);", re.I)


def clean_title(title: str) -> str:
    """Strip and decode entities left in a title by double-escaping feeds
    (kamenskoe.city sends "Кам&amp;#039;янському", which feedparser turns into
    "Кам&#039;янському"; the keyword filter would then miss the word)."""
    title = (title or "").strip()
    return html.unescape(title) if _ENTITY.search(title) else title


def _publisher_from_title(title: str) -> tuple[str, str]:
    if " - " in (title or ""):
        head, _, tail = title.rpartition(" - ")
        if head and tail and len(tail) <= 60:
            return head.strip(), tail.strip()
    return (title or "").strip(), ""


def _pub_iso(entry: Any) -> str | None:
    for key in ("published", "updated"):
        raw = entry.get(key)
        if not raw:
            continue
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            pass
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed:
        try:
            dt = datetime(*parsed[:6], tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            pass
    return None


def _entry_link(entry: Any) -> str:
    link = (entry.get("link") or "").strip()
    if link:
        return link
    for cand in entry.get("links") or []:
        href = (cand.get("href") or "").strip()
        if href:
            return href
    return (entry.get("id") or entry.get("guid") or "").strip()


def _entry_guid(entry: Any) -> str:
    return (entry.get("id") or entry.get("guid") or _entry_link(entry) or "").strip()


def fetch_feeds(
    feeds: list[dict[str, Any]],
    conn,
    user_agent: str,
    timeout: float,
    accept_language: str,
    shared=None,
    telegram_window_minutes: int = 180,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Download enabled feeds. Returns (items, stats).

    RSS/Atom bodies are treated as metadata only — full text is always
    scraped from the article page later.
    """
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
            "Accept-Language": accept_language,
        }
    )
    relay.install(session)
    polite.install(session)
    items: list[dict[str, Any]] = []
    seen_links: set[str] = set()
    stats = {"feeds_ok": 0, "feeds_not_modified": 0, "feeds_failed": 0, "items": 0, "feeds_cached": 0}

    # Primary sources: public Telegram channel previews (newsfeed/telegram.py).
    tg_feeds = [f for f in feeds if (f.get("type") or "") == "telegram"]
    if tg_feeds:
        from newsfeed.telegram import fetch_telegram_feeds

        for it in fetch_telegram_feeds(tg_feeds, user_agent, timeout, telegram_window_minutes, stats, all_feeds=feeds):
            if it["source_url"] in seen_links:
                continue
            seen_links.add(it["source_url"])
            items.append(it)

    # News-list sources from a public JSON timeline (newsfeed/json_timeline.py).
    jt_feeds = [f for f in feeds if (f.get("type") or "") == "json_timeline"]
    if jt_feeds:
        from newsfeed.json_timeline import fetch_json_timeline_feeds

        for it in fetch_json_timeline_feeds(jt_feeds, session, timeout, telegram_window_minutes, stats):
            if it["source_url"] in seen_links:
                continue
            seen_links.add(it["source_url"])
            items.append(it)

    # News-list sources from a public Google-News sitemap (newsfeed/news_sitemap.py).
    ns_feeds = [f for f in feeds if (f.get("type") or "") == "news_sitemap"]
    if ns_feeds:
        from newsfeed.news_sitemap import fetch_news_sitemap_feeds

        for it in fetch_news_sitemap_feeds(ns_feeds, session, timeout, stats):
            if it["source_url"] in seen_links:
                continue
            seen_links.add(it["source_url"])
            items.append(it)

    for feed in feeds:
        if (feed.get("type") or "") in ("telegram", "json_timeline", "news_sitemap"):
            continue
        url = feed["url"]
        feed_id = feed.get("id") or url
        if feed.get("shared_cache"):
            content = _shared_feed_content(feed, session, conn, shared, timeout, stats)
            if content is None:
                continue
            parsed = feedparser.parse(content)
            if getattr(parsed, "bozo", False) and not parsed.entries:
                log.error("failed to parse shared copy of feed %s", feed_id)
                stats["feeds_failed"] += 1
                continue
            count = _collect(parsed, feed, url, items, seen_links)
            log.info("feed %s (%s): %d items", feed_id, urlparse(url).hostname or feed_id, count)
            stats["items"] += count
            continue
        meta = get_feed_meta(conn, url)
        headers: dict[str, str] = {}
        if meta.get("etag"):
            headers["If-None-Match"] = meta["etag"]
        if meta.get("last_modified"):
            headers["If-Modified-Since"] = meta["last_modified"]
        try:
            resp = session.get(url, headers=headers, timeout=timeout)
        except Exception as exc:
            log.error("failed to fetch feed %s (%s): %s", feed_id, url, exc)
            upsert_feed_meta(conn, url, feed_id=feed_id, last_status=0, last_error=str(exc))
            stats["feeds_failed"] += 1
            _html_fallback(feed, session, timeout, conn, items, seen_links, stats)
            continue

        if resp.status_code == 304:
            upsert_feed_meta(conn, url, feed_id=feed_id, last_status=304, last_error=None)
            log.info("feed %s not modified (304)", feed_id)
            stats["feeds_not_modified"] += 1
            continue
        if resp.status_code >= 400:
            log.error("feed %s HTTP %s (%s)", feed_id, resp.status_code, url)
            upsert_feed_meta(conn, url, feed_id=feed_id, last_status=resp.status_code, last_error=f"http:{resp.status_code}")
            stats["feeds_failed"] += 1
            if _html_fallback(feed, session, timeout, conn, items, seen_links, stats):
                continue

        parsed = feedparser.parse(resp.content)
        if getattr(parsed, "bozo", False) and not parsed.entries:
            log.error("failed to parse feed %s: %s", feed_id, getattr(parsed, "bozo_exception", ""))
            upsert_feed_meta(conn, url, feed_id=feed_id, last_status=resp.status_code, last_error="parse_error")
            stats["feeds_failed"] += 1
            if _html_fallback(feed, session, timeout, conn, items, seen_links, stats):
                continue

        upsert_feed_meta(
            conn,
            url,
            feed_id=feed_id,
            etag=resp.headers.get("ETag"),
            last_modified=resp.headers.get("Last-Modified"),
            last_status=resp.status_code,
            last_error=None,
        )
        stats["feeds_ok"] += 1
        count = _collect(parsed, feed, url, items, seen_links)
        host = urlparse(url).hostname or feed_id
        log.info("feed %s (%s): %d items", feed_id, host, count)
        stats["items"] += count

    return items, stats


def _html_fallback(feed, session, timeout, conn, items, seen_links, stats) -> bool:
    """RSS failed: read the feed's HTML listing pages (html_fallback_urls) instead.

    Returns True when at least one listing page was read (the source counts as ok,
    even if every listed post was already seen)."""
    if not feed.get("html_fallback_urls"):
        return False
    from newsfeed.html_listing import fetch_html_listing_fallback

    try:
        read_ok, got = fetch_html_listing_fallback(feed, session, timeout, conn)
    except Exception as exc:  # noqa: BLE001
        log.error("html_listing fallback %s failed: %s", feed.get("id"), exc)
        return False
    if not read_ok:
        return False
    added = 0
    for it in got:
        if it["source_url"] in seen_links:
            continue
        seen_links.add(it["source_url"])
        items.append(it)
        added += 1
    stats["feeds_failed"] -= 1
    stats["feeds_ok"] += 1
    stats["items"] += added
    log.info("feed %s: RSS failed, HTML listing fallback gave %d new items", feed.get("id"), added)
    return True


def _shared_feed_content(feed, session, conn, shared, timeout, stats) -> bytes | None:
    """Body of a ``shared_cache`` feed: fetched by the owner job when due, else the cached copy."""
    url = feed["url"]
    feed_id = feed.get("id") or url
    key = str(feed["shared_cache"])
    interval = float(feed.get("min_interval_minutes") or 15)
    if shared is None:
        log.error("feed %s needs shared_cache in the config; skipped", feed_id)
        stats["feeds_failed"] += 1
        return None
    fetched_now = False
    if shared.due(key, interval):
        until = polite.POLITE.blocked_until(url)
        if until:
            log.info("feed %s: host backed off for %.0f more min; using the cached copy",
                     feed_id, (until - datetime.now(timezone.utc).timestamp()) / 60)
        else:
            e = shared.entry(key)
            headers = {}
            if e.get("etag"):
                headers["If-None-Match"] = e["etag"]
            if e.get("last_modified"):
                headers["If-Modified-Since"] = e["last_modified"]
            try:
                resp = session.get(url, headers=headers, timeout=timeout)
            except Exception as exc:  # noqa: BLE001 (HostBackoff, network errors)
                log.error("failed to fetch feed %s (%s): %s", feed_id, url, exc)
                shared.record(key, url, 0, error=str(exc)[:200])
                upsert_feed_meta(conn, url, feed_id=feed_id, last_status=0, last_error=str(exc)[:200])
                resp = None
            if resp is not None:
                if resp.status_code == 304:
                    shared.record(key, url, 304)
                    stats["feeds_not_modified"] += 1
                    log.info("feed %s not modified (304)", feed_id)
                elif resp.status_code >= 400:
                    log.error("feed %s HTTP %s (%s)", feed_id, resp.status_code, url)
                    shared.record(key, url, resp.status_code, error=f"http:{resp.status_code}")
                else:
                    shared.record(key, url, resp.status_code, body=resp.content,
                                  etag=resp.headers.get("ETag"), last_modified=resp.headers.get("Last-Modified"))
                    fetched_now = True
                upsert_feed_meta(conn, url, feed_id=feed_id, last_status=resp.status_code,
                                 last_error=None if resp.status_code < 400 else f"http:{resp.status_code}")
    body = shared.body(key)
    if body is None:
        log.warning("feed %s: no shared copy yet (%s)", feed_id, "owner job fetches it" if not shared.owner else "fetch failed")
        stats["feeds_failed"] += 1
        return None
    age = shared.age_minutes(key) or 0.0
    if fetched_now:
        stats["feeds_ok"] += 1
    else:
        stats["feeds_cached"] += 1
        log.info("feed %s: shared copy from %.0f min ago (fetched every %.0f min by one job)", feed_id, age, interval)
        if age > 3 * interval + 15:
            log.warning("feed %s: shared copy is stale (%.0f min)", feed_id, age)
    return body


def _exclude_re(expr):
    """Compile a feed's exclude_url_re (None when unset or invalid)."""
    if not expr:
        return None
    try:
        return re.compile(str(expr), re.IGNORECASE)
    except re.error as exc:
        log.warning("bad exclude_url_re %r ignored: %s", expr, exc)
        return None



def _entry_description(entry) -> str:
    raw = entry.get("summary") or entry.get("description") or ""
    if not raw:
        return ""
    import html as _html
    text = re.sub(r"<[^>]+>", " ", str(raw))
    return " ".join(_html.unescape(text).split())[:600]


def _collect(parsed, feed: dict[str, Any], url: str, items: list, seen_links: set) -> int:
    feed_id = feed.get("id") or url
    feed_title = (parsed.feed.get("title") or feed.get("name") or "").strip()
    exclude = _exclude_re(feed.get("exclude_url_re"))
    count = 0
    for entry in parsed.entries:
        link = _entry_link(entry)
        if not link or link in seen_links:
            continue
        if exclude is not None and exclude.search(link):
            continue
        seen_links.add(link)
        raw_title = clean_title(entry.get("title") or "")
        headline, suffix_pub = _publisher_from_title(raw_title)
        # For Google News titles the suffix is the publisher; otherwise use the feed title.
        publisher = feed.get("name") or feed_title
        if is_google_news_url(link) and suffix_pub:
            headline = headline or raw_title
            publisher = suffix_pub
        else:
            headline = raw_title or headline
        author = ""
        if entry.get("author"):
            author = entry.get("author")
        raw_pub = (entry.get("published") or entry.get("updated") or "").strip()
        items.append(
            {
                "source_url": link,
                "google_url": link if is_google_news_url(link) else None,
                "guid": _entry_guid(entry),
                "feed_id": feed_id,
                "feed_url": url,
                "title": headline or raw_title,
                "raw_title": raw_title,
                "publisher": publisher,
                "author": author,
                "category": feed.get("category") or "",
                "published_at": _pub_iso(entry),
                "feed_published_raw": raw_pub,
                # Kept only as a short teaser / fallback description — never as full text.
                "summary": "",
                # RSS description, kept in memory only (never stored): the region keyword
                # check also looks at it when the title alone has no regional keyword.
                "rss_description": _entry_description(entry),
            }
        )
        count += 1
    return count
