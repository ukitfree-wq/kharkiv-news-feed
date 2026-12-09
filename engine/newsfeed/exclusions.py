"""Optional region-wide exclusions (used by the national "Україна і світ" feed).

Region config keys (all optional; unset = no change, which is the case for the
Kharkiv, Odesa, Dnipro and Lviv feeds):
  title_exclude_re   regex on the headline: betting tips, horoscopes, lotteries,
                     live blogs / online text broadcasts, ...
  exclude_url_re     regex on the item link, applied to every source
                     (feeds.yaml also has a per-source exclude_url_re)
  min_article_chars  scraped stories with less text than this and fewer than 3
                     photos get the terminal status `too_short` (never in the feed,
                     never a dedup reference, so a fuller copy from another
                     publisher can still win)
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

TOO_SHORT_STATUS = "too_short"


def compile_optional_re(expr, label: str = "regex"):
    if not expr:
        return None
    try:
        return re.compile(str(expr), re.IGNORECASE | re.UNICODE)
    except re.error as exc:
        log.warning("bad %s %r ignored: %s", label, expr, exc)
        return None


def excluded_by_rules(title: str, url: str, title_rx, url_rx) -> str:
    """Return a short reason ('title:<match>' / 'url:<match>') or ''."""
    if title_rx is not None and title:
        m = title_rx.search(title)
        if m:
            return f"title:{m.group(0)[:40]}"
    if url_rx is not None and url:
        m = url_rx.search(url)
        if m:
            return f"url:{m.group(0)[:40]}"
    return ""


def too_short_reason(item: dict, min_chars: int) -> str:
    if not min_chars:
        return ""
    text = " ".join((item.get("content_text") or "").split())
    images = [u for u in (item.get("images") or []) if u]
    if len(text) >= min_chars or len(images) >= 3:
        return ""
    return f"too_short:text={len(text)};photos={len(images)}"


def backfill_exclusions(conn, title_rx, url_rx) -> int:
    """Mark already stored feed rows that the current exclusion rules reject.

    A rule added later must also clear stories stored before it. Rows become
    ``filtered_keyword`` (never in the feed). No-op when no rule is set.
    """
    if title_rx is None and url_rx is None:
        return 0
    hits = []
    for r in conn.execute(
        "SELECT id, title, source_url FROM articles "
        "WHERE extraction_status IN ('ok','partial','failed')"
    ):
        reason = excluded_by_rules(r[1] or "", r[2] or "", title_rx, url_rx)
        if reason:
            hits.append((f"filtered_exclude:{reason}", r[0]))
    if hits:
        conn.executemany(
            "UPDATE articles SET extraction_status='filtered_keyword', skip_reason=? WHERE id=?", hits
        )
        conn.commit()
    return len(hits)
