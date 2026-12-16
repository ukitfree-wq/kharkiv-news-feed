"""Per-source intake window (feeds.yaml intake_minutes): Suspilne 120 min, others 30."""
from datetime import datetime, timedelta, timezone

from newsfeed.config import load_config
from newsfeed.dates import classify_feed_date
from newsfeed.dedup import normalize_title, title_hash, url_hash
from newsfeed.main import _choose_existing_match, intake_windows
from newsfeed.require_image import NO_IMAGE_STATUS, PENDING_IMAGE_STATUS
from newsfeed.store import connect, expire_pending_images, feed_candidates, insert_article

UTC = timezone.utc


def _ago(minutes):
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _row(conn, url, feed_id, published_at, status="ok", lead="https://ex/img.jpg"):
    return insert_article(conn, {
        "source_url": url, "canonical_url": url, "guid": url, "feed_id": feed_id,
        "title": url, "title_norm": url, "title_hash": url, "url_hash": url_hash(url),
        "publisher": feed_id, "published_at": published_at, "fetched_at": published_at,
        "extraction_status": status, "lead_image": lead, "images_json": "[]",
        "content_text": "x" * 250, "content_len": 250, "skip_reason": "",
    })


def test_intake_windows_override_only_listed_feeds():
    feeds = [{"id": "a", "intake_minutes": 120}, {"id": "b"}, {"id": "c", "intake_minutes": 30}]
    assert intake_windows(feeds, 30) == {"a": 120}


def test_no_region_fetches_suspilne(monkeypatch):
    """Suspilne was removed from all feeds on 02.12.2026 (article pages 403 to
    GitHub runners); every region is back to the default 30-min window."""
    for cfg_path in ("config.yaml", "regions/odesa/config.yaml", "regions/dnipro/config.yaml",
                     "regions/lviv/config.yaml"):
        monkeypatch.setenv("NEWSFEED_CONFIG", cfg_path)
        cfg = load_config()
        feeds = cfg["feeds_enabled"]
        assert feeds, cfg_path
        assert not [f for f in feeds if "suspilne" in (f.get("url") or "") or "suspilne" in (f.get("id") or "")], cfg_path
        assert not [f for f in feeds if f.get("shared_cache")], cfg_path
        want = {"2day": 120} if cfg_path == "config.yaml" else {}  # 2day RSS is delayed up to ~80 min
        assert intake_windows(feeds, int(cfg.get("max_age_minutes") or 30)) == want, cfg_path


def test_late_item_is_fresh_only_inside_its_own_window():
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    raw = "Tue, 01 Dec 2026 10:40:00 +0200"  # 80 min before now (08:40 UTC)
    assert classify_feed_date(raw, now, max_age_minutes=30)["status"] == "too_old"
    assert classify_feed_date(raw, now, max_age_minutes=120)["status"] == "fresh"
    # 110 min: a full 60-min pause plus the 15-min poll gap still fits; 130 min does not.
    assert classify_feed_date("Tue, 01 Dec 2026 10:10:00 +0200", now, max_age_minutes=120)["status"] == "fresh"
    assert classify_feed_date("Tue, 01 Dec 2026 09:50:00 +0200", now, max_age_minutes=120)["status"] == "too_old"


def test_pending_rows_expire_per_source_window(tmp_path):
    conn = connect(tmp_path / "s.db")
    _row(conn, "https://suspilne.media/kharkiv/1/", "suspilne", _ago(100), PENDING_IMAGE_STATUS, "")
    _row(conn, "https://suspilne.media/kharkiv/2/", "suspilne", _ago(130), PENDING_IMAGE_STATUS, "")
    _row(conn, "https://objectiv.tv/a/", "objectiv", _ago(45), PENDING_IMAGE_STATUS, "")
    n = expire_pending_images(conn, 30, overrides={"suspilne": 120})
    st = dict(conn.execute("SELECT source_url, extraction_status FROM articles").fetchall())
    assert n == 2
    assert st["https://suspilne.media/kharkiv/1/"] == PENDING_IMAGE_STATUS  # still inside 120 min
    assert st["https://suspilne.media/kharkiv/2/"] == NO_IMAGE_STATUS
    assert st["https://objectiv.tv/a/"] == NO_IMAGE_STATUS
    # Without overrides the old behaviour is unchanged.
    _row(conn, "https://suspilne.media/kharkiv/3/", "suspilne", _ago(45), PENDING_IMAGE_STATUS, "")
    assert expire_pending_images(conn, 30) == 2  # rows 1 and 3


def test_late_item_sorts_by_pubdate_and_cap_still_applies(tmp_path):
    conn = connect(tmp_path / "s.db")
    for i in range(35):
        _row(conn, f"https://objectiv.tv/n{i}/", "objectiv", _ago(5 + i * 10))
    late = _row(conn, "https://suspilne.media/kharkiv/late/", "suspilne", _ago(80))  # added last
    rows = feed_candidates(conn, max_age_days=3, max_items=30, include_failed=True)
    assert len(rows) == 30
    ids = [r["id"] for r in rows]
    # Placed by its publish time (between the 70- and 85-min items), not at the top.
    assert late in ids and ids.index(late) == 8


def test_late_item_on_a_kept_story_is_a_duplicate():
    title = "Росіяни вдарили по АЗС у Київському районі Харкова"
    kept = {"title": title, "title_norm": normalize_title(title), "title_hash": title_hash(normalize_title(title)),
            "url_hash": url_hash("https://objectiv.tv/azs/"), "published_at": _ago(40), "minhash": [],
            "content_text": ""}
    late = {"title": title + " (фото)", "title_norm": normalize_title(title + " (фото)"),
            "url_hash": url_hash("https://suspilne.media/kharkiv/azs/"), "published_at": _ago(80),
            "minhash": [], "content_text": ""}
    match, reason = _choose_existing_match(late, [kept], title_th=87, content_th=0.58)
    # Already kept wins even though the late item was published earlier.
    assert match is kept and reason == "duplicate_title"
