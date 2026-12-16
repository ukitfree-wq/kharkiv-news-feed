"""SQLite persistence for seen articles, feed HTTP cache, and history."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from newsfeed.require_image import (
    NO_IMAGE_STATUS,
    PENDING_IMAGE_STATUS,
    has_publishable_image,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_url TEXT UNIQUE,
    google_url TEXT,
    guid TEXT,
    feed_id TEXT,
    feed_url TEXT,
    canonical_url TEXT,
    url_hash TEXT,
    title TEXT,
    title_norm TEXT,
    title_hash TEXT,
    publisher TEXT,
    category TEXT,
    published_at TEXT,
    fetched_at TEXT,
    extraction_status TEXT,
    lead_image TEXT,
    images_json TEXT,
    embeds_json TEXT,
    minhash TEXT,
    content_len INTEGER DEFAULT 0,
    content_html TEXT,
    content_text TEXT,
    summary TEXT,
    skip_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_articles_url_hash ON articles(url_hash);
CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(published_at);
CREATE INDEX IF NOT EXISTS idx_articles_fetched ON articles(fetched_at);
CREATE INDEX IF NOT EXISTS idx_articles_status ON articles(extraction_status);

CREATE TABLE IF NOT EXISTS feeds (
    url TEXT PRIMARY KEY,
    feed_id TEXT,
    etag TEXT,
    last_modified TEXT,
    last_fetch TEXT,
    last_status INTEGER,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT,
    finished_at TEXT,
    stats_json TEXT
);
"""

ARTICLE_COLUMNS = {
    "source_url",
    "google_url",
    "guid",
    "feed_id",
    "feed_url",
    "canonical_url",
    "url_hash",
    "title",
    "title_norm",
    "title_hash",
    "publisher",
    "category",
    "published_at",
    "fetched_at",
    "extraction_status",
    "lead_image",
    "images_json",
    "embeds_json",
    "minhash",
    "content_len",
    "content_html",
    "content_text",
    "summary",
    "skip_reason",
    "attachments_json",
    "ad_json",
    "extract_rev",
    "dup_of",
}

EXTRA_COLUMNS = [
    ("source_url", "TEXT"),
    ("google_url", "TEXT"),
    ("guid", "TEXT"),
    ("feed_id", "TEXT"),
    ("feed_url", "TEXT"),
    ("embeds_json", "TEXT"),
    ("minhash", "TEXT"),
    ("content_len", "INTEGER DEFAULT 0"),
    # newsfeed/attachments.py scan of the page body; NULL = not scanned yet.
    ("attachments_json", "TEXT"),
    # newsfeed/advertorial.py page markers; NULL = not scanned yet.
    ("ad_json", "TEXT"),
    # 0 = extracted before the body.wp-custom-logo chrome-container fix.
    ("extract_rev", "INTEGER DEFAULT 0"),
    # Duplicates: id of the kept (earliest) story this row repeats; NULL otherwise.
    # Feeds with `source_metadata: true` list these publishers as "also reported".
    ("dup_of", "INTEGER"),
    # Sticky: set once a story has been accepted (status ok/partial/failed). Never cleared, so a
    # story that a later rule reclassifies (e.g. not_news:tg_too_short) stays a cross-feed dedup
    # reference for the retention window (newsfeed/cross_dedup.py).
    ("ever_published", "INTEGER DEFAULT 0"),
]


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


# Indexes no query uses (idx_articles_source duplicates the UNIQUE source_url
# index): together about 10% of state.db, which has a hard 100 MB limit on GitHub.
_UNUSED_INDEXES = (
    "idx_articles_title_hash",
    "idx_articles_canonical",
    "idx_articles_source",
    "idx_articles_guid",
    "idx_articles_google",
)


def _migrate(conn: sqlite3.Connection) -> None:
    for name in _UNUSED_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {name}")
    cols = {row[1] for row in conn.execute("PRAGMA table_info(articles)")}
    for name, typ in EXTRA_COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {name} {typ}")
    # Backfill source_url from google_url if needed
    conn.execute(
        """
        UPDATE articles
        SET source_url = google_url
        WHERE (source_url IS NULL OR source_url = '')
          AND google_url IS NOT NULL AND google_url != ''
        """
    )


def now_iso() -> str:
    """UTC timestamp in a form SQLite datetime() accepts."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def normalize_ts(value: str | None, fallback: str | None = None) -> str:
    """Normalize a date string to 'YYYY-MM-DD HH:MM:SS' UTC."""
    if value:
        raw = value.strip().replace("T", " ")
        if raw.endswith("Z"):
            raw = raw[:-1]
        if len(raw) >= 19 and raw[4] == "-" and raw[10] in "  ":
            return raw[:19]
        try:
            from dateutil import parser as dateparser

            dt = dateparser.parse(value)
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass
    return fallback or now_iso()


def get_feed_meta(conn: sqlite3.Connection, url: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM feeds WHERE url = ?", (url,)).fetchone()
    if not row:
        return {"url": url, "etag": None, "last_modified": None}
    return dict(row)


def upsert_feed_meta(
    conn: sqlite3.Connection,
    url: str,
    feed_id: str = "",
    etag: str | None = None,
    last_modified: str | None = None,
    last_status: int | None = None,
    last_error: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO feeds (url, feed_id, etag, last_modified, last_fetch, last_status, last_error)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(url) DO UPDATE SET
            feed_id = excluded.feed_id,
            etag = COALESCE(excluded.etag, feeds.etag),
            last_modified = COALESCE(excluded.last_modified, feeds.last_modified),
            last_fetch = excluded.last_fetch,
            last_status = excluded.last_status,
            last_error = excluded.last_error
        """,
        (url, feed_id, etag, last_modified, now_iso(), last_status, last_error),
    )


def _chunked_in(conn, sql_template: str, values: list, key: str = "") -> set[str]:
    found: set[str] = set()
    if not values:
        return found
    for i in range(0, len(values), 400):
        chunk = values[i : i + 400]
        placeholders = ",".join("?" * len(chunk))
        rows = conn.execute(sql_template.format(placeholders=placeholders), chunk).fetchall()
        found.update(r[0] for r in rows if r[0])
    return found


def seen_source_urls(conn: sqlite3.Connection, urls: Iterable[str]) -> set[str]:
    urls = [u for u in urls if u]
    # pending_image rows are retried, so they must not count as already seen.
    skip = "AND extraction_status != 'pending_image'"
    a = _chunked_in(conn, "SELECT source_url FROM articles WHERE source_url IN ({placeholders}) " + skip, urls)
    b = _chunked_in(conn, "SELECT google_url FROM articles WHERE google_url IN ({placeholders}) " + skip, urls)
    return a | b


def seen_guids(conn: sqlite3.Connection, guids: Iterable[str]) -> set[str]:
    guids = [g for g in guids if g]
    return _chunked_in(
        conn,
        "SELECT guid FROM articles WHERE guid IN ({placeholders}) AND extraction_status != 'pending_image'",
        guids,
    )


def has_url_hash(conn: sqlite3.Connection, h: str) -> sqlite3.Row | None:
    if not h:
        return None
    return conn.execute(
        "SELECT * FROM articles WHERE url_hash = ? AND extraction_status NOT LIKE 'duplicate_%' "
        "AND extraction_status != 'pending_image' ORDER BY id DESC LIMIT 1",
        (h,),
    ).fetchone()


def recent_for_dedup(conn: sqlite3.Connection, lookback_days: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            """
            SELECT id, title, title_norm, title_hash, url_hash, canonical_url, source_url,
                   minhash, content_text, content_len, published_at, extraction_status,
                   lead_image, images_json, embeds_json, content_html, publisher
            FROM articles
            WHERE extraction_status IN ('ok', 'partial', 'failed', 'filtered_keyword')
              AND datetime(COALESCE(fetched_at, published_at)) >= datetime('now', ?)
            """,
            (f"-{int(lookback_days)} days",),
        ).fetchall()
    )


def insert_article(conn: sqlite3.Connection, item: dict[str, Any]) -> int:
    payload = {k: item.get(k) for k in ARTICLE_COLUMNS}
    if not payload.get("source_url"):
        payload["source_url"] = item.get("google_url") or item.get("canonical_url") or None
    if payload.get("google_url") == "":
        payload["google_url"] = None
    if payload.get("content_len") is None:
        payload["content_len"] = len(item.get("content_text") or "")
    src = payload.get("source_url")
    if src:
        existing = conn.execute(
            "SELECT id, extraction_status FROM articles WHERE source_url = ?",
            (src,),
        ).fetchone()
        if existing:
            # A pending_image row is retried in place. Other statuses stay as-is
            # so a later pass cannot overwrite a published or terminal story.
            if existing["extraction_status"] == PENDING_IMAGE_STATUS:
                update_article(conn, int(existing["id"]), payload)
            return int(existing["id"])
    cols = ", ".join(ARTICLE_COLUMNS)
    params = ", ".join(":" + c for c in ARTICLE_COLUMNS)
    cur = conn.execute(f"INSERT INTO articles ({cols}) VALUES ({params})", payload)
    return int(cur.lastrowid)


def update_article(conn: sqlite3.Connection, article_id: int, item: dict[str, Any]) -> None:
    fields = {k: item[k] for k in ARTICLE_COLUMNS if k in item}
    if not fields:
        return
    assignments = ", ".join(f"{k} = :{k}" for k in fields)
    fields["id"] = article_id
    conn.execute(f"UPDATE articles SET {assignments} WHERE id = :id", fields)


def mark_duplicate(conn: sqlite3.Connection, article_id: int, reason: str) -> None:
    conn.execute(
        "UPDATE articles SET extraction_status = ?, skip_reason = ? WHERE id = ?",
        (reason, reason, article_id),
    )


def get_article(conn: sqlite3.Connection, article_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()


def feed_candidates(
    conn: sqlite3.Connection,
    max_age_days: int,
    max_items: int,
    include_failed: bool,
) -> list[sqlite3.Row]:
    status_filter = ""
    if not include_failed:
        status_filter = "AND extraction_status = 'ok'"
    rows = conn.execute(
        f"""
        SELECT *
        FROM articles
        WHERE canonical_url IS NOT NULL AND canonical_url != ''
          AND extraction_status NOT LIKE 'duplicate_%'
          AND extraction_status NOT IN (
              'decode_failed', 'too_old', 'no_date', 'filtered_keyword',
              'no_image', 'pending_image', 'attachment_only', 'advertorial',
              'empty_article', 'too_short', 'not_news'
          )
          AND datetime(published_at) >= datetime('now', ?)
          {status_filter}
        ORDER BY datetime(published_at) DESC, id DESC
        LIMIT ?
        """,
        (f"-{int(max_age_days)} days", int(max_items)),
    ).fetchall()
    from newsfeed.require_image import feed_image_ok

    return [row for row in rows if feed_image_ok(row)]


def apply_title_keyword_purge(conn: sqlite3.Connection, matcher) -> dict[str, int]:
    """Retag collected items so only keyword-matching titles stay in the output feed.

    Non-matches become filtered_keyword (content is kept for dedup). If the
    keyword file later gains a form that matches, a previously purged item
    with stored content is restored.
    ``matcher`` is a callable title -> matched keyword or None.
    """
    rows = conn.execute(
        """
        SELECT id, title, extraction_status, skip_reason, content_html
        FROM articles
        WHERE extraction_status IN ('ok', 'partial', 'failed', 'filtered_keyword')
          AND title IS NOT NULL
        """
    ).fetchall()
    removed = 0
    restored = 0
    for row in rows:
        matched = matcher(row["title"] or "")
        status = row["extraction_status"] or ""
        if matched:
            if status == "filtered_keyword" and (row["content_html"] or "").strip():
                prev = (row["skip_reason"] or "")
                if prev.startswith("filtered_keyword:"):
                    prev = prev.split(":", 1)[1] or "ok"
                if prev not in {"ok", "partial", "failed"}:
                    prev = "ok"
                conn.execute(
                    "UPDATE articles SET extraction_status = ?, skip_reason = '' WHERE id = ?",
                    (prev, row["id"]),
                )
                restored += 1
        else:
            if status in {"ok", "partial", "failed"}:
                conn.execute(
                    "UPDATE articles SET extraction_status = 'filtered_keyword', skip_reason = ? WHERE id = ?",
                    (f"filtered_keyword:{status}", row["id"]),
                )
                removed += 1
    return {"removed": removed, "restored": restored}


def apply_imageless_purge(conn: sqlite3.Connection) -> int:
    """Retag already-collected stories that have no lead image so they leave the feed.

    ``ok`` / ``partial`` / ``failed`` rows without a publishable lead become
    ``no_image``. Content is kept, but they no longer appear in the output
    feed or in dedup reference sets, so a later duplicate with an image can
    take the slot. ``pending_image`` rows are left for ``expire_pending_images``.
    """
    from newsfeed import require_image

    if require_image.ALLOW_IMAGELESS:
        return 0
    rows = conn.execute(
        """
        SELECT id, lead_image, images_json, extraction_status
        FROM articles
        WHERE extraction_status IN ('ok', 'partial', 'failed')
          AND content_html IS NOT NULL
        """
    ).fetchall()
    removed = 0
    for row in rows:
        if has_publishable_image(row):
            continue
        prev = row["extraction_status"] or "ok"
        conn.execute(
            "UPDATE articles SET extraction_status = ?, skip_reason = ? WHERE id = ?",
            (NO_IMAGE_STATUS, f"no_image:{prev}", row["id"]),
        )
        removed += 1
    return removed


def unscanned_attachment_rows(conn: sqlite3.Connection, ids: list[int]) -> list[sqlite3.Row]:
    """Rows among ``ids`` stored before attachment scanning existed (attachments_json NULL)."""
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return conn.execute(
        f"SELECT id, title, canonical_url, content_text FROM articles WHERE id IN ({marks}) "
        "AND attachments_json IS NULL",
        [int(i) for i in ids],
    ).fetchall()


def mark_attachment_scan(conn: sqlite3.Connection, article_id: int, scan_json: str, reason: str) -> None:
    """Store a late attachment scan; with a reason the story leaves the feed as attachment_only."""
    if reason:
        conn.execute(
            "UPDATE articles SET attachments_json = ?, extraction_status = 'attachment_only', skip_reason = ? "
            "WHERE id = ? AND extraction_status IN ('ok', 'partial', 'failed')",
            (scan_json, reason, int(article_id)),
        )
    conn.execute(
        "UPDATE articles SET attachments_json = ? WHERE id = ? AND attachments_json IS NULL",
        (scan_json, int(article_id)),
    )


def expire_pending_images(conn: sqlite3.Connection, max_age_minutes: int,
                          overrides: dict[str, int] | None = None) -> int:
    """Turn stale pending_image rows into terminal no_image after the intake window.

    ``overrides`` maps feed id -> that source's own intake window (feeds.yaml
    intake_minutes); every other row uses ``max_age_minutes``."""
    sql = """
        UPDATE articles
        SET extraction_status = ?,
            skip_reason = CASE
              WHEN skip_reason IS NULL OR skip_reason = '' THEN 'pending_image_expired'
              WHEN skip_reason LIKE '%;expired' THEN skip_reason
              ELSE skip_reason || ';expired'
            END
        WHERE extraction_status = ?
          AND datetime(COALESCE(published_at, fetched_at)) < datetime('now', ?)
    """
    overrides = {k: int(v) for k, v in (overrides or {}).items() if k}
    total = 0
    if overrides:
        marks = ",".join("?" for _ in overrides)
        cur = conn.execute(sql + f" AND COALESCE(feed_id, '') NOT IN ({marks})",
                           (NO_IMAGE_STATUS, PENDING_IMAGE_STATUS, f"-{int(max_age_minutes)} minutes", *overrides))
        total += int(cur.rowcount)
        for feed_id, minutes in overrides.items():
            cur = conn.execute(sql + " AND feed_id = ?",
                               (NO_IMAGE_STATUS, PENDING_IMAGE_STATUS, f"-{minutes} minutes", feed_id))
            total += int(cur.rowcount)
        return total
    cur = conn.execute(sql, (NO_IMAGE_STATUS, PENDING_IMAGE_STATUS, f"-{int(max_age_minutes)} minutes"))
    return int(cur.rowcount)


def record_run(
conn: sqlite3.Connection, started_at: str, finished_at: str, stats_json: str) -> None:
    conn.execute(
        "INSERT INTO runs (started_at, finished_at, stats_json) VALUES (?, ?, ?)",
        (started_at, finished_at, stats_json),
    )


def semantic_reference(
    conn: sqlite3.Connection, lookback_hours: float, idf_days: int
) -> tuple[list[dict], list[dict]]:
    """Stories a new item is compared with by the semantic check, plus the IDF corpus.

    Reference: kept stories and earlier same-event duplicates (so a cluster keeps
    matching) published or fetched within ``lookback_hours``. Keyword-filtered items
    are excluded so a non-feed story can never suppress a feed story.
    IDF corpus: every stored body from the last ``idf_days`` days.
    """
    ref = conn.execute(
        """
        SELECT id, feed_id, title, content_text, published_at FROM articles
        WHERE extraction_status IN ('ok', 'partial', 'failed',
                                    'duplicate_title', 'duplicate_content', 'duplicate_semantic')
          AND content_len >= 200 AND content_text IS NOT NULL
          AND datetime(COALESCE(published_at, fetched_at)) >= datetime('now', ?)
        ORDER BY datetime(published_at), id
        """,
        (f"-{int(lookback_hours * 60)} minutes",),
    ).fetchall()
    corpus = conn.execute(
        """
        SELECT title, content_text FROM articles
        WHERE content_len >= 200 AND content_text IS NOT NULL
          AND datetime(COALESCE(fetched_at, published_at)) >= datetime('now', ?)
        """,
        (f"-{int(idf_days)} days",),
    ).fetchall()
    return [dict(r) for r in ref], [dict(r) for r in corpus]


def semantic_story_corpus(conn: sqlite3.Connection, idf_days: int) -> list[dict]:
    """Distinct stories (accepted into a feed, not their duplicates) of the last idf_days days.

    Document frequencies over these stories tell how rare a name or a number is as an event:
    a village named in eight copies of one daily summary is still a single story."""
    rows = conn.execute(
        """
        SELECT title, content_text FROM articles
        WHERE (extraction_status IN ('ok', 'partial', 'failed') OR COALESCE(ever_published, 0) = 1)
          AND content_len >= 200 AND content_text IS NOT NULL
          AND datetime(COALESCE(published_at, fetched_at)) >= datetime('now', ?)
        """,
        (f"-{int(idf_days)} days",),
    ).fetchall()
    return [dict(r) for r in rows]


def unscanned_ad_rows(conn: sqlite3.Connection, ids: list[int]) -> list[sqlite3.Row]:
    """Rows among ``ids`` stored before the advertorial scan existed (ad_json NULL)."""
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return conn.execute(
        f"SELECT id, title, canonical_url, source_url, publisher, content_text, content_html FROM articles WHERE id IN ({marks}) "
        "AND ad_json IS NULL",
        [int(i) for i in ids],
    ).fetchall()


def mark_ad_scan(conn: sqlite3.Connection, article_id: int, scan_json: str, reason: str) -> None:
    """Store a late advertorial scan; with a reason the story leaves the feed as advertorial."""
    if reason:
        conn.execute(
            "UPDATE articles SET ad_json = ?, extraction_status = 'advertorial', skip_reason = ? "
            "WHERE id = ? AND extraction_status IN ('ok', 'partial', 'failed')",
            (scan_json, reason, int(article_id)),
        )
    conn.execute(
        "UPDATE articles SET ad_json = ? WHERE id = ? AND ad_json IS NULL",
        (scan_json, int(article_id)),
    )


def apply_title_badge_cleanup(conn: sqlite3.Connection) -> dict[str, int]:
    """Clean leading editorial badges on already-collected titles.

    A leading «Реклама» / partner-content label is treated as advertorial
    first (the story leaves the feed). Other badges are stripped and the
    stored title / title_norm / title_hash updated so the next feed write
    is clean without re-fetching the page.
    """
    from newsfeed.advertorial import ADVERTORIAL_STATUS, advertorial_reason
    from newsfeed.dedup import normalize_title, title_hash
    from newsfeed.title_badges import leading_ad_title_badges, strip_leading_title_badges

    rows = conn.execute(
        """
        SELECT id, title, content_text, content_html, canonical_url, source_url, publisher, ad_json
        FROM articles
        WHERE extraction_status IN ('ok', 'partial', 'failed')
        """
    ).fetchall()
    cleaned = 0
    dropped = 0
    for row in rows:
        title = row["title"] or ""
        if leading_ad_title_badges(title):
            reason = advertorial_reason({
                "title": title,
                "content_text": row["content_text"] or "",
                "content_html": row["content_html"] or "",
                "canonical_url": row["canonical_url"] or "",
                "source_url": row["source_url"] or "",
                "publisher": row["publisher"] or "",
            })
            if reason:
                conn.execute(
                    "UPDATE articles SET extraction_status = ?, skip_reason = ? WHERE id = ?",
                    (ADVERTORIAL_STATUS, reason, row["id"]),
                )
                dropped += 1
                continue
        cleaned_title = strip_leading_title_badges(title)
        if cleaned_title and cleaned_title != title:
            norm = normalize_title(cleaned_title)
            conn.execute(
                "UPDATE articles SET title = ?, title_norm = ?, title_hash = ? WHERE id = ?",
                (cleaned_title, norm, title_hash(norm), row["id"]),
            )
            cleaned += 1
    return {"cleaned": cleaned, "advertorial": dropped}


def apply_advertorial_rescan(conn: sqlite3.Connection) -> int:
    """Re-apply current advertorial heuristics to already-stored stories.

    Rows whose body was pruned by ``ci.compact`` (``content_html IS NULL``) are
    final and are skipped here and in the other rescans.

    Page markers are stored once in ``ad_json``; text scoring can get stricter
    later, so feed rows that passed an older scan are checked again from the
    stored title and body, without refetching the page.
    """
    from newsfeed.advertorial import ADVERTORIAL_STATUS, advertorial_reason

    rows = conn.execute(
        """
        SELECT id, title, content_text, content_html, canonical_url, source_url, publisher, ad_json
        FROM articles
        WHERE extraction_status IN ('ok', 'partial', 'failed')
          AND content_html IS NOT NULL
        """
    ).fetchall()
    removed = 0
    for row in rows:
        reason = advertorial_reason({
            "title": row["title"] or "",
            "content_text": row["content_text"] or "",
            "content_html": row["content_html"] or "",
            "canonical_url": row["canonical_url"] or "",
            "source_url": row["source_url"] or "",
            "publisher": row["publisher"] or "",
            "ad_markers": row["ad_json"] or {},
        })
        if not reason:
            continue
        conn.execute(
            "UPDATE articles SET extraction_status = ?, skip_reason = ? WHERE id = ?",
            (ADVERTORIAL_STATUS, reason, row["id"]),
        )
        removed += 1
    return removed


def apply_empty_article_rescan(conn: sqlite3.Connection) -> int:
    """Strip template chrome from stored stories and drop empty shell pages.

    Re-applies ``empty_article_reason`` to ``ok`` / ``partial`` / ``failed``
    rows without refetching. Shared widget images (the same banner on many
    stories from one outlet) are removed from the stored HTML even when the
    story itself is kept.
    """
    from bs4 import BeautifulSoup

    from newsfeed.empty_article import (
        EMPTY_ARTICLE_STATUS,
        empty_article_reason,
        real_article_text,
        shared_template_image_keys,
        strip_template_from_html,
    )

    rows = conn.execute(
        """
        SELECT id, title, content_text, content_html, lead_image, images_json,
               canonical_url, source_url
        FROM articles
        WHERE extraction_status IN ('ok', 'partial', 'failed')
          AND content_html IS NOT NULL
        """
    ).fetchall()
    items = [dict(r) for r in rows]
    shared = shared_template_image_keys(items)
    removed = 0
    for item in items:
        page = item.get("canonical_url") or item.get("source_url") or ""
        old_html = item.get("content_html") or ""
        old_lead = item.get("lead_image") or ""
        old_images = item.get("images_json") or "[]"
        new_html = strip_template_from_html(old_html, page, shared)
        item["content_html"] = new_html
        if new_html != old_html:
            cleaned_text = real_article_text(new_html, item.get("title") or "")
            if cleaned_text:
                item["content_text"] = cleaned_text
        imgs: list[str] = []
        if new_html:
            soup = BeautifulSoup(new_html, "lxml")
            for img in (soup.body or soup).find_all("img"):
                src = (img.get("src") or "").strip()
                if src and src not in imgs:
                    imgs.append(src)
        item["images"] = imgs
        item["lead_image"] = imgs[0] if imgs else ""
        item["images_json"] = json.dumps(imgs, ensure_ascii=False)
        reason = empty_article_reason(item, shared)
        if reason:
            conn.execute(
                """
                UPDATE articles
                SET extraction_status = ?, skip_reason = ?,
                    content_html = ?, content_text = ?,
                    lead_image = ?, images_json = ?,
                    content_len = ?
                WHERE id = ? AND extraction_status IN ('ok', 'partial', 'failed')
                """,
                (
                    EMPTY_ARTICLE_STATUS,
                    reason,
                    item.get("content_html") or "",
                    item.get("content_text") or "",
                    item.get("lead_image") or "",
                    item["images_json"],
                    len(item.get("content_text") or ""),
                    int(item["id"]),
                ),
            )
            removed += 1
            continue
        if new_html != old_html or item["images_json"] != old_images or item["lead_image"] != old_lead:
            conn.execute(
                """
                UPDATE articles
                SET content_html = ?, content_text = ?,
                    lead_image = ?, images_json = ?, content_len = ?
                WHERE id = ?
                """,
                (
                    item.get("content_html") or "",
                    item.get("content_text") or "",
                    item.get("lead_image") or "",
                    item["images_json"],
                    len(item.get("content_text") or ""),
                    int(item["id"]),
                ),
            )
    return removed


# is_in_chrome_container treated <body class="wp-custom-logo"> (and similar
# page-level theme classes) as a chrome wrapper from the empty-shell rule
# (2026-12-03) until the 2026-12-04 fix. Stories extracted in that window
# may be missing in-article photos and need a one-time re-extract.
CHROME_BODY_CLASS_BUG_START = "2026-12-03 00:00:00"
CHROME_BODY_CLASS_FIX_AT = "2026-12-04 18:00:00"  # UTC
EXTRACT_REV_CHROME_BODY = 1


def chrome_body_refresh_pending(conn: sqlite3.Connection, candidate_ids: list[int]) -> list[sqlite3.Row]:
    """Feed-candidate rows extracted while body theme classes hid article photos."""
    ids = [int(i) for i in candidate_ids if i is not None]
    if not ids:
        return []
    placeholders = ",".join("?" * len(ids))
    return list(
        conn.execute(
            f"""
            SELECT *
            FROM articles
            WHERE id IN ({placeholders})
              AND extraction_status IN ('ok', 'partial')
              AND COALESCE(extract_rev, 0) < ?
              AND datetime(fetched_at) >= datetime(?)
              AND datetime(fetched_at) < datetime(?)
            """,
            [*ids, EXTRACT_REV_CHROME_BODY, CHROME_BODY_CLASS_BUG_START, CHROME_BODY_CLASS_FIX_AT],
        ).fetchall()
    )


def mark_extract_rev(conn: sqlite3.Connection, article_id: int, rev: int) -> None:
    conn.execute("UPDATE articles SET extract_rev = ? WHERE id = ?", (int(rev), int(article_id)))



def resolve_dup_root(conn: sqlite3.Connection, article_id: int | None) -> int | None:
    """Follow dup_of links to the kept story (semantic references chain duplicates)."""
    seen: set[int] = set()
    cur = article_id
    while cur and cur not in seen:
        seen.add(int(cur))
        row = conn.execute("SELECT dup_of FROM articles WHERE id = ?", (int(cur),)).fetchone()
        if row is None or not row["dup_of"]:
            return int(cur)
        cur = int(row["dup_of"])
    return int(cur) if cur else None


def also_reported(conn: sqlite3.Connection, article_ids: list[int]) -> dict[int, list[dict[str, str]]]:
    """For each kept story id: other publishers whose copy was dropped as a duplicate.

    One entry per publisher (earliest copy), oldest first. The kept story's own
    publisher is never listed.
    """
    out: dict[int, list[dict[str, str]]] = {}
    ids = [int(i) for i in article_ids if i]
    if not ids:
        return out
    own = {
        int(r["id"]): (r["publisher"] or "").strip().casefold()
        for r in conn.execute(
            f"SELECT id, publisher FROM articles WHERE id IN ({','.join('?' * len(ids))})", ids
        )
    }
    rows = conn.execute(
        f"""
        SELECT dup_of, publisher, canonical_url, source_url, published_at
        FROM articles
        WHERE dup_of IN ({','.join('?' * len(ids))})
        ORDER BY datetime(published_at), id
        """,
        ids,
    ).fetchall()
    for r in rows:
        root = int(r["dup_of"])
        name = (r["publisher"] or "").strip()
        url = (r["canonical_url"] or r["source_url"] or "").strip()
        if not name or not url or url.startswith("https://news.google.com/"):
            continue
        key = name.casefold()
        if key == own.get(root):
            continue
        bucket = out.setdefault(root, [])
        if any(e["name"].casefold() == key for e in bucket):
            continue
        bucket.append({"name": name, "url": url, "published_at": r["published_at"] or ""})
    return out


def apply_sq_wrong_body_rescan(conn: sqlite3.Connection) -> int:
    """Drop stored Status Quo rows whose body is another article's sidebar card."""
    from newsfeed.sq_body import WRONG_BODY_REASON, WRONG_BODY_STATUS, sq_wrong_body_reason

    rows = conn.execute(
        """
        SELECT id, title, content_text, content_html, canonical_url, source_url
        FROM articles
        WHERE extraction_status IN ('ok', 'partial', 'failed')
          AND content_html IS NOT NULL
          AND (source_url LIKE '%sq.com.ua%' OR canonical_url LIKE '%sq.com.ua%')
        """
    ).fetchall()
    removed = 0
    for row in rows:
        if sq_wrong_body_reason(dict(row)):
            conn.execute(
                "UPDATE articles SET extraction_status = ?, skip_reason = ? WHERE id = ?",
                (WRONG_BODY_STATUS, WRONG_BODY_REASON, row["id"]),
            )
            removed += 1
    return removed
