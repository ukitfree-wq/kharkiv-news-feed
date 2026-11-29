"""Published feed is capped at feed_retention.max_items; dedup history is not."""
from datetime import datetime, timedelta, timezone

from newsfeed.config import ROOT, load_config
from newsfeed.store import connect, feed_candidates, insert_article, recent_for_dedup


def test_both_regions_cap_published_feed_at_30():
    for rel in ("config.yaml", "regions/odesa/config.yaml"):
        cfg = load_config(ROOT / rel)
        assert cfg["feed_retention"]["max_items"] == 30, rel
        assert cfg["feed_retention"]["max_age_days"] == 3, rel


def _row(conn, *, n: int, published_at: str):
    url = f"https://example.test/story-{n}"
    insert_article(
        conn,
        {
            "source_url": url,
            "canonical_url": url,
            "guid": url,
            "title": f"Story {n}",
            "title_norm": f"story {n}",
            "title_hash": f"th-{n}",
            "url_hash": f"uh-{n}",
            "publisher": "src",
            "published_at": published_at,
            "fetched_at": published_at,
            "extraction_status": "ok",
            "lead_image": f"https://cdn.example/{n}.jpg",
            "images_json": f'["https://cdn.example/{n}.jpg"]',
            "content_html": f"<p>body {n}</p>",
            "content_text": f"body {n}",
        },
    )


def test_feed_candidates_returns_newest_max_items_only(tmp_path):
    conn = connect(tmp_path / "s.db")
    now = datetime.now(timezone.utc)
    for n in range(5):
        ts = (now - timedelta(minutes=4 - n)).strftime("%Y-%m-%d %H:%M:%S")
        _row(conn, n=n, published_at=ts)
    rows = feed_candidates(conn, max_age_days=3, max_items=3, include_failed=True)
    assert [r["canonical_url"] for r in rows] == [
        "https://example.test/story-4",
        "https://example.test/story-3",
        "https://example.test/story-2",
    ]
    # Stories that dropped out of the output window stay in the database and
    # in the dedup lookback, so they are not re-published later as "new".
    assert conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 5
    recent = recent_for_dedup(conn, lookback_days=14)
    assert {r["canonical_url"] for r in recent} == {f"https://example.test/story-{n}" for n in range(5)}
    conn.close()
