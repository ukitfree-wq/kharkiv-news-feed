"""Keep state.db small enough to live on a `state*` branch indefinitely.

GitHub rejects any file over 100 MB, and the world feed (about 1600 stored
stories a day) reached that with the old policy that kept every body for 30 days.
This tool prunes by age in four tiers and then VACUUMs:

  tier            what an article row keeps
  --------------  -------------------------------------------------------------
  fresh           everything. Full HTML / media JSON only for the newest
                  ``HTML_KEEP`` feed-eligible stories and for anything fetched in
                  the last 3 hours (the feed is 30 items from the last 3 days).
  text window     plain text (semantic same-event reference, IDF corpus) + the
                  dedup fingerprints, but no HTML / images / embeds / summary.
  dedup window    dedup fingerprints only: titles, title_norm, url / title hashes,
                  minhash, content_len. No body at all.
  tombstone       ids, urls, url/title hash, status, dates, publisher, dup_of:
                  enough that a story is never added twice.
  older           row deleted.

The windows are chosen adaptively. Level 0 is the generous nominal setting (the
engine's 14-day dedup lookback); if the file is still above ``--target-mb`` after
VACUUM the next, shorter level is applied, and so on. Small regions stay at level 0
and keep their full 14-day behaviour; the busy world feed settles on a deeper level.
Engine code treats a pruned row gracefully: ``content_html IS NULL`` marks it final
(rescans skip it), ``content_len`` + ``minhash`` still drive content dedup.

Usage (from engine/): python -m ci.compact [path/to/state.db] [--target-mb 45]
Exit code 1 if the database is corrupt or still above ``--limit-mb`` (GitHub's 100 MB).
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

RUNS_DAYS = 2          # the runs table is write-only history
HTML_KEEP = 200        # newest feed-eligible stories that keep their HTML (feed is 30)
FRESH_HOURS = 3.0      # nothing is pruned from rows fetched in the last hours (in-flight work)
TARGET_MB = 45.0       # try to end below this
LIMIT_MB = 95.0        # GitHub refuses 100 MB; fail early above this

# (text_days, dedup_days, tombstone_days). The semantic same-event check looks back
# 48 h but only pairs published <= 20 h apart can match (semantic.max_hours_apart), so
# the last levels cut the text window to 1.5 days; only the IDF corpus gets smaller.
LEVELS: list[tuple[float, float, float]] = [
    (14, 14, 30),
    (7, 10, 21),
    (5, 7, 14),
    (3, 5, 10),
    (2.5, 4, 7),
    (2, 3, 5),
    (1.5, 3, 4),
]

LIVE_STATUSES = ("ok", "partial", "failed", "pending_image")

_AGE = "datetime(COALESCE(fetched_at, published_at))"
_BODY_COLS = (
    "content_html = NULL, images_json = NULL, embeds_json = NULL, "
    "attachments_json = NULL, ad_json = NULL, summary = NULL"
)
_FINGERPRINT_DROP = (
    "title = NULL, title_norm = NULL, minhash = NULL, guid = NULL, feed_url = NULL, "
    "google_url = NULL, skip_reason = NULL, category = NULL, feed_id = NULL, lead_image = NULL"
)


def _ts(now: datetime, days: float) -> str:
    return (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def prune(conn: sqlite3.Connection, level: int, now: datetime | None = None) -> dict[str, int]:
    """Apply one retention level in place (no VACUUM). Idempotent."""
    now = now or datetime.now(timezone.utc)
    text_days, dedup_days, tomb_days = LEVELS[min(level, len(LEVELS) - 1)]
    fresh_cut = _ts(now, FRESH_HOURS / 24)
    out: dict[str, int] = {}
    with conn:
        out["runs"] = conn.execute(
            "DELETE FROM runs WHERE started_at < ?", (_ts(now, RUNS_DAYS),)
        ).rowcount
        has_vt = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='video_transcripts'"
        ).fetchone()
        if has_vt:
            out["video_transcripts"] = conn.execute(
                "DELETE FROM video_transcripts WHERE created_at < ?", (_ts(now, 30),)
            ).rowcount
        marks = ",".join("?" for _ in LIVE_STATUSES)
        conn.execute("DROP TABLE IF EXISTS temp.keep_ids")
        conn.execute("CREATE TEMP TABLE keep_ids (id INTEGER PRIMARY KEY)")
        conn.execute(
            f"""
            INSERT INTO keep_ids
            SELECT id FROM articles
            WHERE extraction_status IN ({marks})
            ORDER BY datetime(published_at) DESC, id DESC
            LIMIT ?
            """,
            (*LIVE_STATUSES, HTML_KEEP),
        )
        # 1. HTML / media of everything that is neither fresh nor a feed candidate.
        out["bodies"] = conn.execute(
            f"UPDATE articles SET {_BODY_COLS} "
            f"WHERE {_AGE} < datetime(?) AND id NOT IN (SELECT id FROM keep_ids) "
            "AND (content_html IS NOT NULL OR images_json IS NOT NULL OR embeds_json IS NOT NULL "
            "     OR attachments_json IS NOT NULL OR ad_json IS NOT NULL OR summary IS NOT NULL)",
            (fresh_cut,),
        ).rowcount
        # 2. Plain text after the text window.
        out["texts"] = conn.execute(
            f"UPDATE articles SET content_text = NULL, {_BODY_COLS} "
            f"WHERE {_AGE} < datetime(?) AND id NOT IN (SELECT id FROM keep_ids) "
            "AND content_text IS NOT NULL",
            (_ts(now, text_days),),
        ).rowcount
        # 3. Fingerprints after the dedup window (rows become tombstones).
        out["fingerprints"] = conn.execute(
            f"UPDATE articles SET content_text = NULL, {_BODY_COLS}, {_FINGERPRINT_DROP} "
            f"WHERE {_AGE} < datetime(?) AND id NOT IN (SELECT id FROM keep_ids) "
            "AND (title IS NOT NULL OR minhash IS NOT NULL OR guid IS NOT NULL OR content_text IS NOT NULL)",
            (_ts(now, dedup_days),),
        ).rowcount
        # 4. Tombstones are deleted at the end of their window.
        out["deleted"] = conn.execute(
            f"DELETE FROM articles WHERE {_AGE} < datetime(?)",
            (_ts(now, tomb_days),),
        ).rowcount
        conn.execute("DROP TABLE temp.keep_ids")
    return out


def compact(path: str, target_mb: float = TARGET_MB, limit_mb: float = LIMIT_MB,
            now: datetime | None = None) -> int:
    before = os.path.getsize(path)
    conn = sqlite3.connect(path)
    conn.row_factory = None
    level = 0
    stats: dict[str, int] = {}
    while True:
        stats = prune(conn, level, now)
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = os.path.getsize(path)
        if size <= target_mb * 1_000_000 or level >= len(LEVELS) - 1:
            break
        level += 1
    ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    conn.close()
    size = os.path.getsize(path)
    print(
        f"compact: level {level} (text/dedup/tombstone days {LEVELS[level]}), {total} article rows kept, "
        f"{stats.get('bodies', 0) + stats.get('texts', 0) + stats.get('fingerprints', 0)} pruned this pass, "
        f"{stats.get('deleted', 0)} deleted, {stats.get('runs', 0)} old run rows deleted, "
        f"{before} -> {size} bytes, integrity {ok}"
    )
    if size > target_mb * 1_000_000:
        print(f"compact: WARNING still above the {target_mb:g} MB target at the deepest level", file=sys.stderr)
    if size > limit_mb * 1_000_000:
        print(f"compact: ERROR {size} bytes is above the {limit_mb:g} MB limit", file=sys.stderr)
        return 1
    return 0 if ok == "ok" else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", default="data/state.db")
    ap.add_argument("--target-mb", type=float, default=TARGET_MB)
    ap.add_argument("--limit-mb", type=float, default=LIMIT_MB)
    args = ap.parse_args(argv)
    return compact(args.path, args.target_mb, args.limit_mb)


if __name__ == "__main__":
    raise SystemExit(main())
