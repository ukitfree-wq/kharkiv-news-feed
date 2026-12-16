"""16.12.2026: mirror copies of official posts - prefer the primary source over district re-posters."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from newsfeed import source_preference as sp
from newsfeed.dedup import normalize_title
from newsfeed.store import connect, insert_article

FLASH_TITLE = "Внаслідок удару ворожого БпЛА в Київському районі постраждали двоє людей"
FLASH_TEXT = FLASH_TITLE + ".\nМедики надають необхідну допомогу."
LONG_TITLE = "Олег Синєгубов розповів про підсумки засідання Ради оборони Харківської області"
LONG_TEXT = LONG_TITLE + ". " + "На засіданні обговорили захист критичної інфраструктури та підготовку громад до зими. " * 8
KUP_TITLE = "Оперативна інформація по Куп’янському району: обстріли сіл громади"
KUP_TEXT = KUP_TITLE + ". " + "У Куп'янському районі внаслідок обстрілів пошкоджено приватні будинки. " * 6


def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _add(conn, url, feed_id, title, text, status="ok", skip="", dup_of=None, minutes=20, ever=0):
    rid = insert_article(conn, {
        "source_url": url, "canonical_url": url, "guid": url, "feed_id": feed_id,
        "title": title, "title_norm": normalize_title(title), "publisher": feed_id,
        "published_at": _ago(minutes), "fetched_at": _ago(minutes), "extraction_status": status,
        "skip_reason": skip, "dup_of": dup_of, "ever_published": ever,
        "content_text": text, "content_html": "<p>" + text + "</p>", "content_len": len(text),
        "images_json": "[]",
    })
    if ever:
        conn.execute("UPDATE articles SET ever_published = 1 WHERE id = ?", (rid,))
    return rid


def _row(conn, i):
    return dict(conn.execute("SELECT extraction_status, dup_of, skip_reason FROM articles WHERE id = ?", (i,)).fetchone())


def test_kupyansk_copy_in_feed_swapped_for_ova_copy(tmp_path):
    # The OVA copy is a duplicate of the Kupyansk RVA copy, which is in the feed.
    conn = connect(tmp_path / "p.db")
    rva = _add(conn, "https://t.me/kupyansk_rva/20", "tg-kupiansk-rva", LONG_TITLE, LONG_TEXT, "ok")
    oda = _add(conn, "https://t.me/kharkivoda/20", "tg-kharkivoda", LONG_TITLE, LONG_TEXT,
               "duplicate_title", "duplicate_title", dup_of=rva)
    out = sp.prefer_primary_source(conn, "kharkiv-primary")
    assert len(out) == 1
    assert _row(conn, rva)["extraction_status"] == "duplicate_title"
    assert _row(conn, rva)["dup_of"] == oda
    assert _row(conn, oda)["extraction_status"] == "ok"
    # idempotent
    assert sp.prefer_primary_source(conn, "kharkiv-primary") == []


def test_short_primary_copy_not_promoted(tmp_path):
    conn = connect(tmp_path / "p.db")
    rva = _add(conn, "https://t.me/kupyansk_rva/21", "tg-kupiansk-rva", LONG_TITLE, LONG_TEXT, "ok")
    oda = _add(conn, "https://t.me/synegubov/21", "tg-synegubov", LONG_TITLE, LONG_TEXT,
               "duplicate_title", "duplicate_title", dup_of=rva)
    sp.prefer_primary_source(conn, "kharkiv-primary", can_promote=lambda p: False)
    assert _row(conn, rva)["extraction_status"] == "duplicate_title"
    assert _row(conn, oda)["extraction_status"] == "duplicate_title"


def test_reposter_yields_to_dropped_primary_copy(tmp_path):
    conn = connect(tmp_path / "p.db")
    syn = _add(conn, "https://t.me/synegubov/28681", "tg-synegubov", FLASH_TITLE, FLASH_TEXT,
               "not_news", "not_news:too_short:108")
    rva = _add(conn, "https://t.me/kupyansk_rva/51214", "tg-kupiansk-rva", FLASH_TITLE, FLASH_TEXT, "ok")
    sp.prefer_primary_source(conn, "kharkiv-primary")
    assert _row(conn, rva)["extraction_status"] == "duplicate_title"
    assert _row(conn, rva)["dup_of"] == syn


def test_kupyansk_own_district_news_kept(tmp_path):
    conn = connect(tmp_path / "p.db")
    _add(conn, "https://t.me/kharkivoda/30", "tg-kharkivoda", "Інша новина області", LONG_TEXT, "ok")
    own = _add(conn, "https://t.me/kupyansk_rva/30", "tg-kupiansk-rva", KUP_TITLE, KUP_TEXT, "ok")
    assert sp.prefer_primary_source(conn, "kharkiv-primary") == []
    assert sp.drop_kupyansk_offtopic_mirrors(conn, "kharkiv-primary") == []
    assert _row(conn, own)["extraction_status"] == "ok"


def test_kupyansk_offtopic_repost_with_changed_title_dropped(tmp_path):
    conn = connect(tmp_path / "p.db")
    oda = _add(conn, "https://t.me/kharkivoda/40", "tg-kharkivoda", LONG_TITLE, LONG_TEXT,
               "not_news", "not_news:kh_feature", ever=1, minutes=600)
    rva = _add(conn, "https://t.me/kupyansk_rva/40", "tg-kupiansk-rva", "Підсумки засідання Ради оборони",
               LONG_TEXT, "ok", minutes=60)
    out = sp.drop_kupyansk_offtopic_mirrors(conn, "kharkiv-primary")
    assert len(out) == 1 and _row(conn, rva)["dup_of"] == oda


def test_kupyansk_offtopic_without_primary_copy_kept(tmp_path):
    conn = connect(tmp_path / "p.db")
    rva = _add(conn, "https://t.me/kupyansk_rva/41", "tg-kupiansk-rva", LONG_TITLE, LONG_TEXT, "ok")
    assert sp.drop_kupyansk_offtopic_mirrors(conn, "kharkiv-primary") == []
    assert _row(conn, rva)["extraction_status"] == "ok"


def test_odesa_and_dnipro_generic_preference(tmp_path):
    conn = connect(tmp_path / "o.db")
    rda = _add(conn, "https://t.me/izmailrda/1", "tg-izmail-rda", LONG_TITLE, LONG_TEXT, "ok")
    oda = _add(conn, "https://t.me/odesaoda/1", "tg-oda", LONG_TITLE, LONG_TEXT,
               "duplicate_title", "duplicate_title", dup_of=rda)
    assert len(sp.prefer_primary_source(conn, "odesa-primary")) == 1
    assert _row(conn, oda)["extraction_status"] == "ok" and _row(conn, rda)["extraction_status"] == "duplicate_title"

    conn = connect(tmp_path / "d.db")
    rva = _add(conn, "https://t.me/adm_nikrda/1", "tg-nikopol-rva", LONG_TITLE, LONG_TEXT, "ok")
    oda = _add(conn, "https://t.me/dnipropetrovskaODA/1", "tg-oda", LONG_TITLE, LONG_TEXT,
               "duplicate_title", "duplicate_title", dup_of=rva)
    assert len(sp.prefer_primary_source(conn, "dnipro-primary")) == 1
    assert _row(conn, oda)["extraction_status"] == "ok"


def test_main_feeds_untouched(tmp_path):
    conn = connect(tmp_path / "m.db")
    a = _add(conn, "https://example.com/1", "dumka", LONG_TITLE, LONG_TEXT, "ok")
    assert sp.prefer_primary_source(conn, "kharkiv") == []
    assert _row(conn, a)["extraction_status"] == "ok"
