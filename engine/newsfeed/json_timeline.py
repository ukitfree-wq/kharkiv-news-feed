"""News-list sources read from a public JSON timeline (``type: json_timeline``).

od.npu.gov.ua (ГУНП в Одеській області) has no RSS: /rss, /feed and friends are 404,
and the /timeline page is an empty shell filled by the site's own JavaScript from
``/api/timeline?page=N``. This source reads that same public JSON list (no login, no
cookies, no challenge handling) and returns items in the RSS item shape, so the
article pages are scraped and filtered exactly like RSS items.

JSON shape (Kitsoft timeline): ``{"data": {"10.12.2026": [{"time": "17:50",
"date_from": "2026-12-10 17:50:00", "title": ..., "url": ..., "source": "posts"}]}}``.
``date_from`` is Kyiv local time; it is passed on as the feed date (the article pages
carry no machine-readable date) and parsed with the region time zone.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

KYIV = ZoneInfo("Europe/Kiev")
MAX_PAGES = 3


def _parse_local(value: str) -> datetime | None:
    try:
        return datetime.strptime(str(value).strip()[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KYIV)
    except Exception:
        return None


def parse_timeline(payload: Any, feed: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data") if isinstance(payload, dict) else None
    out: list[dict[str, Any]] = []
    if not isinstance(data, dict):
        return out
    feed_id = feed.get("id") or feed.get("url")
    for _day, entries in data.items():
        if not isinstance(entries, list):
            continue
        for e in entries:
            if not isinstance(e, dict):
                continue
            link = (e.get("url") or "").strip()
            if not link:
                continue
            if e.get("source") and e.get("source") != "posts":
                continue
            dt = _parse_local(e.get("date_from") or "")
            if dt is None:
                continue  # no date: the freshness rules would drop it anyway
            title = " ".join(str(e.get("title") or "").split())
            iso = dt.isoformat()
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
                    "feed_published_raw": iso,
                    "summary": "",
                }
            )
    return out


def fetch_json_timeline_feeds(
    feeds: list[dict[str, Any]],
    session,
    timeout: float,
    window_minutes: int,
    stats: dict[str, Any],
) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    oldest_wanted = now - timedelta(minutes=max(int(window_minutes or 180), 1))
    items: list[dict[str, Any]] = []
    for feed in feeds:
        url = feed["url"]
        feed_id = feed.get("id") or url
        got: list[dict[str, Any]] = []
        ok = False
        for page in range(1, MAX_PAGES + 1):
            sep = "&" if "?" in url else "?"
            try:
                resp = session.get(f"{url}{sep}page={page}", timeout=timeout,
                                   headers={"Accept": "application/json"})
            except Exception as exc:
                log.error("json_timeline %s: request failed: %s", feed_id, exc)
                break
            if resp.status_code != 200:
                log.error("json_timeline %s: HTTP %s", feed_id, resp.status_code)
                break
            try:
                payload = resp.json()
            except Exception:
                log.error("json_timeline %s: not JSON (possible block page)", feed_id)
                break
            ok = True
            page_items = parse_timeline(payload, feed)
            got.extend(page_items)
            if not page_items:
                break
            oldest = min(_parse_local_iso(it["published_at"]) for it in page_items)
            if oldest < oldest_wanted:
                break
        stats["feeds_ok" if ok else "feeds_failed"] = stats.get("feeds_ok" if ok else "feeds_failed", 0) + 1
        log.info("json_timeline %s: %d items", feed_id, len(got))
        stats["items"] = stats.get("items", 0) + len(got)
        items.extend(got)
    return items


def _parse_local_iso(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(timezone.utc)
