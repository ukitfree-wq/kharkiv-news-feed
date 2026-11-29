"""Lead-image requirement: no enclosure, no publish; imageless items do not block dedup."""
from datetime import datetime, timedelta, timezone

from newsfeed.dedup import completeness, normalize_title, title_hash, url_hash
from newsfeed.main import _choose_existing_match
from newsfeed.require_image import (
    NO_IMAGE_STATUS,
    PENDING_IMAGE_STATUS,
    has_publishable_image,
    lead_mirror_failed,
    missing_image_status,
    publishable_lead,
)
from newsfeed.store import (
    apply_imageless_purge,
    connect,
    expire_pending_images,
    feed_candidates,
    has_url_hash,
    insert_article,
    recent_for_dedup,
    seen_guids,
    seen_source_urls,
    semantic_reference,
)


class _Mirror:
    def __init__(self, hosts, enabled=True):
        self.hosts = {h.lower() for h in hosts}
        self.enabled = enabled

    def _wanted(self, url: str) -> bool:
        host = url.split("/")[2].lower() if "://" in url else ""
        return any(host == h or host.endswith("." + h) for h in self.hosts)


def test_publishable_lead_from_lead_or_images():
    assert publishable_lead({"lead_image": "https://cdn.example/a.jpg"}) == "https://cdn.example/a.jpg"
    assert publishable_lead({"lead_image": "", "images": ["https://cdn.example/b.jpg"]}) == "https://cdn.example/b.jpg"
    assert publishable_lead({"lead_image": "", "images_json": '["https://cdn.example/c.webp"]'}) == "https://cdn.example/c.webp"
    assert publishable_lead({"lead_image": "  ", "images_json": "[]"}) == ""
    assert publishable_lead({"lead_image": "not-a-url", "images": []}) == ""
    assert not has_publishable_image({"lead_image": "", "images_json": "[]"})


def test_missing_image_status_terminal_vs_pending():
    assert missing_image_status({"extraction_status": "ok"}) == NO_IMAGE_STATUS
    assert missing_image_status({"extraction_status": "partial", "skip_reason": "short_text:80"}) == NO_IMAGE_STATUS
    assert missing_image_status({"extraction_status": "failed", "skip_reason": "timeout"}) == PENDING_IMAGE_STATUS
    assert missing_image_status({"extraction_status": "ok", "skip_reason": "mirror_failed"}) == PENDING_IMAGE_STATUS
    assert missing_image_status({"extraction_status": PENDING_IMAGE_STATUS}) == PENDING_IMAGE_STATUS


def test_lead_mirror_failed_when_original_url_kept():
    mirror = _Mirror(["cdn4.suspilne.media", "objectiv.tv"])
    original = "https://cdn4.suspilne.media/images/photo.jpg"
    mirrored = "https://ukitfree-wq.github.io/kharkiv-news-feed/img/abc.jpg"
    assert lead_mirror_failed(mirror, {"lead_image": original})
    assert not lead_mirror_failed(mirror, {"lead_image": mirrored})
    assert not lead_mirror_failed(mirror, {"lead_image": "https://infocity.kharkiv.ua/wp/x.jpg"})
    assert not lead_mirror_failed(None, {"lead_image": original})


def _row(conn, **fields):
    base = {
        "source_url": fields.get("source_url") or fields.get("canonical_url"),
        "canonical_url": fields.get("canonical_url") or fields.get("source_url") or "",
        "guid": fields.get("guid") or fields.get("canonical_url") or "",
        "title": fields.get("title") or "t",
        "title_norm": fields.get("title_norm") or "t",
        "title_hash": fields.get("title_hash") or "h",
        "url_hash": fields.get("url_hash") or "u",
        "publisher": fields.get("publisher") or "src",
        "published_at": fields.get("published_at") or "2026-11-29 07:00:00",
        "fetched_at": fields.get("fetched_at") or "2026-11-29 07:00:00",
        "extraction_status": fields.get("extraction_status") or "ok",
        "lead_image": fields.get("lead_image") or "",
        "images_json": fields.get("images_json") or "[]",
        "content_html": fields.get("content_html") or "",
        "content_text": fields.get("content_text") or "x" * 250,
        "content_len": fields.get("content_len") or 250,
        "skip_reason": fields.get("skip_reason") or "",
    }
    return insert_article(conn, base)


def test_seen_and_url_hash_skip_pending_but_keep_no_image(tmp_path):
    conn = connect(tmp_path / "s.db")
    pending_url = "https://example.com/pending"
    done_url = "https://example.com/no-photo"
    _row(conn, source_url=pending_url, canonical_url=pending_url, guid=pending_url,
         url_hash="pend", extraction_status=PENDING_IMAGE_STATUS)
    _row(conn, source_url=done_url, canonical_url=done_url, guid=done_url,
         url_hash="done", extraction_status=NO_IMAGE_STATUS)
    assert pending_url not in seen_source_urls(conn, [pending_url, done_url])
    assert done_url in seen_source_urls(conn, [pending_url, done_url])
    assert pending_url not in seen_guids(conn, [pending_url, done_url])
    assert done_url in seen_guids(conn, [pending_url, done_url])
    assert has_url_hash(conn, "pend") is None
    assert has_url_hash(conn, "done") is not None
    conn.close()


def test_pending_row_is_updated_in_place_on_retry(tmp_path):
    conn = connect(tmp_path / "s.db")
    url = "https://suspilne.media/kharkiv/story"
    first = _row(conn, source_url=url, canonical_url=url, guid=url,
                 extraction_status=PENDING_IMAGE_STATUS, skip_reason="timeout")
    second = insert_article(conn, {
        "source_url": url,
        "canonical_url": url,
        "guid": url,
        "title": "ok now",
        "extraction_status": "ok",
        "lead_image": "https://cdn.example/lead.jpg",
        "images_json": '["https://cdn.example/lead.jpg"]',
        "published_at": "2026-11-29 07:10:00",
        "fetched_at": "2026-11-29 07:10:00",
    })
    assert second == first
    row = conn.execute("SELECT * FROM articles WHERE id = ?", (first,)).fetchone()
    assert row["extraction_status"] == "ok"
    assert row["lead_image"].endswith("lead.jpg")
    assert conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 1
    conn.close()


def test_purge_and_feed_candidates_drop_imageless(tmp_path):
    conn = connect(tmp_path / "s.db")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    _row(conn, source_url="https://a.example/with", canonical_url="https://a.example/with",
         published_at=now, fetched_at=now, lead_image="https://cdn.example/a.jpg",
         images_json='["https://cdn.example/a.jpg"]', extraction_status="ok")
    _row(conn, source_url="https://mykharkov.info/weather", canonical_url="https://mykharkov.info/weather",
         published_at=now, fetched_at=now, lead_image="", images_json="[]",
         extraction_status="ok", title="Погода у Харкові 29 листопада")
    _row(conn, source_url="https://suspilne.media/fail", canonical_url="https://suspilne.media/fail",
         published_at=now, fetched_at=now, lead_image="", images_json="[]",
         extraction_status="failed")
    removed = apply_imageless_purge(conn)
    assert removed == 2
    rows = feed_candidates(conn, max_age_days=3, max_items=200, include_failed=True)
    assert len(rows) == 1
    assert rows[0]["canonical_url"] == "https://a.example/with"
    # Purged imageless items must not sit in the dedup reference set.
    recent = recent_for_dedup(conn, lookback_days=14)
    urls = {r["canonical_url"] for r in recent}
    assert "https://a.example/with" in urls
    assert "https://mykharkov.info/weather" not in urls
    assert "https://suspilne.media/fail" not in urls
    ref, _corpus = semantic_reference(conn, lookback_hours=48, idf_days=14)
    ref_ids = {r["id"] for r in ref}
    recent_ids = {r["id"] for r in recent}
    weather_id = conn.execute(
        "SELECT id FROM articles WHERE source_url = ?",
        ("https://mykharkov.info/weather",),
    ).fetchone()["id"]
    assert weather_id not in recent_ids
    assert weather_id not in ref_ids
    conn.close()


def test_expire_pending_after_window(tmp_path):
    conn = connect(tmp_path / "s.db")
    stale = (datetime.now(timezone.utc) - timedelta(minutes=45)).strftime("%Y-%m-%d %H:%M:%S")
    fresh = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
    _row(conn, source_url="https://ex/stale", canonical_url="https://ex/stale",
         published_at=stale, fetched_at=stale, extraction_status=PENDING_IMAGE_STATUS,
         skip_reason="timeout")
    _row(conn, source_url="https://ex/fresh", canonical_url="https://ex/fresh",
         published_at=fresh, fetched_at=fresh, extraction_status=PENDING_IMAGE_STATUS,
         skip_reason="mirror_failed")
    n = expire_pending_images(conn, max_age_minutes=30)
    assert n == 1
    stale_row = conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE source_url = ?",
                             ("https://ex/stale",)).fetchone()
    fresh_row = conn.execute("SELECT extraction_status FROM articles WHERE source_url = ?",
                             ("https://ex/fresh",)).fetchone()
    assert stale_row["extraction_status"] == NO_IMAGE_STATUS
    assert "expired" in (stale_row["skip_reason"] or "")
    assert fresh_row["extraction_status"] == PENDING_IMAGE_STATUS
    conn.close()


def test_imageless_earliest_publisher_does_not_block_later_with_image():
    """Dedup decision: a no_image / pending row is not in `recent`, so a later
    duplicate that has an image can take its place in the feed."""
    early = {
        "title": "Погода у Харкові 29 листопада: сухо до пʼятниці",
        "title_norm": normalize_title("Погода у Харкові 29 листопада: сухо до пʼятниці"),
        "title_hash": title_hash(normalize_title("Погода у Харкові 29 листопада: сухо до пʼятниці")),
        "url_hash": url_hash("https://mykharkov.info/news/weather"),
        "canonical_url": "https://mykharkov.info/news/weather",
        "content_text": "У Харкові 29 листопада вранці −5°, вдень до −3°.",
        "lead_image": "",
        "images": [],
        "extraction_status": NO_IMAGE_STATUS,
        "published_at": "2026-11-29 05:32:11",
        "minhash": [],
        "publisher": "Мій Харків",
    }
    later = {
        "title": "Погода у Харкові 29 листопада: сухо до пʼятниці, у суботу — дощ",
        "title_norm": normalize_title("Погода у Харкові 29 листопада: сухо до пʼятниці, у суботу — дощ"),
        "title_hash": title_hash(normalize_title("Погода у Харкові 29 листопада: сухо до пʼятниці, у суботу — дощ")),
        "url_hash": url_hash("https://objectiv.tv/uk/pogoda-29"),
        "canonical_url": "https://objectiv.tv/uk/pogoda-29",
        "content_text": "У Харкові 29 листопада вранці −5°, вдень до −3°, дощу не буде.",
        "lead_image": "https://ukitfree-wq.github.io/kharkiv-news-feed/img/abcd.jpg",
        "images": ["https://ukitfree-wq.github.io/kharkiv-news-feed/img/abcd.jpg"],
        "extraction_status": "ok",
        "published_at": "2026-11-29 06:10:00",
        "minhash": [],
        "publisher": "Обʼєктив",
    }
    # The main loop only appends items that passed the image check to `recent`.
    recent = []
    match, reason = _choose_existing_match(later, recent, title_th=87, content_th=0.58)
    assert match is None and reason == ""
    # If we mistakenly kept the imageless item as a winner, the later one would be skipped.
    recent_wrong = [early]
    match_wrong, reason_wrong = _choose_existing_match(later, recent_wrong, title_th=87, content_th=0.58)
    assert reason_wrong == "duplicate_title"
    assert match_wrong is early
    # Completeness still prefers the illustrated item when both are in the same run
    # and times tie, but publish time is the primary key; this just documents rank.
    assert completeness(later)[0] >= completeness(early)[0]
