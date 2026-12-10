"""ci.compact keeps every state.db far below GitHub's 100 MB limit without changing feed behaviour."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from ci import compact
from newsfeed.dedup import content_minhash, minhash_to_str, normalize_title, title_hash
from newsfeed.main import _choose_existing_match, _row_as_item
from newsfeed.store import (
    apply_advertorial_rescan,
    apply_empty_article_rescan,
    apply_imageless_purge,
    apply_title_keyword_purge,
    connect,
    feed_candidates,
    insert_article,
    recent_for_dedup,
    semantic_reference,
)

NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
BODY = "Мер міста повідомив, що ремонт мосту завершать до кінця тижня, а рух відновлять. " * 12
HTML = "<p>" + BODY + '</p><img src="https://img.example.test/a.jpg">'


def _ts(age_days: float) -> str:
    return (NOW - timedelta(days=age_days)).strftime("%Y-%m-%d %H:%M:%S")


def _add(conn, n, age_days, *, status="ok", body=BODY, title=None, html=HTML, publisher="src"):
    url = f"https://example.test/story-{n}"
    title = title or f"Story number {n} about something unique {n * 7919}"
    norm = normalize_title(title)
    return insert_article(
        conn,
        {
            "source_url": url,
            "canonical_url": url,
            "guid": url,
            "feed_id": "f",
            "feed_url": "https://example.test/rss",
            "title": title,
            "title_norm": norm,
            "title_hash": title_hash(norm),
            "url_hash": f"uh-{n}",
            "publisher": publisher,
            "published_at": _ts(age_days),
            "fetched_at": _ts(age_days),
            "extraction_status": status,
            "lead_image": "https://img.example.test/a.jpg",
            "images_json": '["https://img.example.test/a.jpg"]',
            "embeds_json": "[]",
            "minhash": minhash_to_str(content_minhash(body)),
            "content_html": html,
            "content_text": body,
            "content_len": len(body),
            "summary": "s",
            "attachments_json": "[]",
            "ad_json": "{}",
            "skip_reason": "x" * 50 if status.startswith("duplicate") else "",
        },
    )


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "state.db")
    yield c
    c.close()


def _row(conn, rid):
    return conn.execute("SELECT * FROM articles WHERE id = ?", (rid,)).fetchone()


def test_tiers_level0(conn):
    ids = {}
    for n, age in enumerate([0.1, 2, 8, 12, 20, 40], start=1):
        ids[age] = _add(conn, n, age)
    # plenty of newer stories so the old ones are not in the "newest 200" keep set
    for n in range(100, 100 + compact.HTML_KEEP):
        _add(conn, n, 0.2 + n * 0.0001)
    conn.commit()
    stats = compact.prune(conn, 0, NOW)
    conn.commit()

    fresh, d2, d8, d12, d20, d40 = (_row(conn, ids[a]) for a in (0.1, 2, 8, 12, 20, 40))
    assert fresh["content_html"] and fresh["content_text"]
    # 2 days: out of the feed-candidate set (not in the newest 200) -> no HTML, text stays
    assert d2["content_html"] is None and d2["images_json"] is None and d2["ad_json"] is None
    assert d2["content_text"] == BODY and d2["minhash"] and d2["title"]
    # 8 days: still inside level-0 text window (14 d)
    assert d8["content_text"] == BODY
    # 12 days
    assert d12["content_text"] == BODY
    # 20 days: past the 14-day text and dedup windows -> tombstone
    assert d20["content_text"] is None and d20["minhash"] is None and d20["title"] is None
    assert d20["content_len"] == len(BODY) and d20["url_hash"] == "uh-5" and d20["canonical_url"]
    assert d20["publisher"] == "src" and d20["extraction_status"] == "ok"
    # 40 days: deleted
    assert d40 is None
    assert stats["deleted"] == 1


def test_html_kept_for_newest_feed_candidates_even_when_old(conn):
    # a quiet night: the 30 newest stories are 2.5 days old; they must keep their HTML
    old = [_add(conn, n, 2.5 + n * 0.001) for n in range(1, 31)]
    for n in range(100, 100 + 5):
        _add(conn, n, 2.0, status="duplicate_title", html="<p>dup</p>")
    conn.commit()
    compact.prune(conn, 5, NOW)
    conn.commit()
    assert all(_row(conn, i)["content_html"] for i in old)
    assert len(feed_candidates(conn, 3, 30, True)) == 30
    # the duplicates are pruned
    dups = conn.execute("SELECT content_html FROM articles WHERE extraction_status LIKE 'duplicate_%'").fetchall()
    assert all(r["content_html"] is None for r in dups)


def test_dedup_survives_pruned_text(conn):
    for n in range(100, 100 + compact.HTML_KEEP):
        _add(conn, n, 0.3)
    old_id = _add(conn, 1, 6.0, title="Старий заголовок про міст через річку Лопань")
    conn.commit()
    compact.prune(conn, 3, NOW)  # text 3 d, dedup 5 d, tombstone 10 d: 6 days old = fingerprint-less tombstone
    conn.commit()
    assert _row(conn, old_id)["minhash"] is None
    old_id2 = _add(conn, 2, 4.0, title="Інший заголовок про ремонт дороги на проспекті")
    conn.commit()
    compact.prune(conn, 3, NOW)
    conn.commit()
    row = _row(conn, old_id2)
    assert row["content_text"] is None and row["minhash"] and row["content_len"] == len(BODY)

    recent = [_row_as_item(r) for r in recent_for_dedup(conn, 14)]
    # same article text from another outlet: content duplicate of a row whose text was pruned
    other = {
        "url_hash": "new-hash",
        "title_norm": normalize_title("Зовсім інший заголовок без спільних слів xyz"),
        "title": "Зовсім інший заголовок без спільних слів xyz",
        "content_text": BODY,
        "minhash": content_minhash(BODY),
    }
    match, reason = _choose_existing_match(other, recent, 87, 0.58)
    assert reason == "duplicate_content"
    assert match["id"] in {old_id2} | {r["id"] for r in recent}
    # same title -> duplicate_title, same URL hash -> duplicate_url
    t = dict(other, content_text="", minhash=[], title_norm=row["title_norm"], title=row["title"])
    assert _choose_existing_match(t, recent, 87, 0.58)[1] == "duplicate_title"
    u = dict(other, content_text="", minhash=[], url_hash="uh-2", title_norm="zzz")
    assert _choose_existing_match(u, recent, 87, 0.58)[1] == "duplicate_url"


def test_rescans_and_purges_leave_pruned_rows_alone(conn):
    for n in range(100, 100 + compact.HTML_KEEP):
        _add(conn, n, 0.3)
    ids = [_add(conn, n, 5.0) for n in range(1, 6)]
    conn.commit()
    compact.prune(conn, 0, NOW)
    conn.commit()
    assert all(_row(conn, i)["content_html"] is None for i in ids)
    assert apply_advertorial_rescan(conn) == 0
    assert apply_empty_article_rescan(conn) == 0
    apply_imageless_purge(conn)
    apply_title_keyword_purge(conn, lambda title: "kw")
    conn.commit()
    for i in ids:
        r = _row(conn, i)
        assert r["extraction_status"] == "ok" and r["lead_image"]


def test_title_keyword_purge_ignores_stripped_titles(conn):
    for n in range(100, 100 + compact.HTML_KEEP):
        _add(conn, n, 0.3)
    old = _add(conn, 1, 9.0)
    conn.commit()
    compact.prune(conn, 3, NOW)  # fingerprints dropped at 5 d, title NULL
    conn.commit()
    assert _row(conn, old)["title"] is None
    out = apply_title_keyword_purge(conn, lambda title: None)  # nothing matches
    assert out["removed"] == compact.HTML_KEEP  # only the fresh titled rows, not the pruned one
    assert _row(conn, old)["extraction_status"] == "ok"


def test_semantic_reference_skips_rows_without_text(conn):
    for n in range(100, 100 + compact.HTML_KEEP):
        _add(conn, n, 0.3)
    _add(conn, 1, 1.2)
    conn.commit()
    compact.prune(conn, 0, NOW)
    conn.execute("UPDATE articles SET content_text = NULL WHERE source_url LIKE '%story-1'")
    conn.commit()
    ref, corpus = semantic_reference(conn, 48, 14)
    assert all(r["content_text"] for r in ref)
    assert all(r["content_text"] for r in corpus)


def test_ladder_goes_deeper_until_target_and_is_idempotent(tmp_path):
    path = tmp_path / "state.db"
    c = connect(path)
    n = 0
    for day in range(0, 20):
        for _ in range(60):
            n += 1
            _add(c, n, day + 0.5, status="ok" if n % 3 else "duplicate_semantic", body=BODY + f" {n}" * 50)
    c.commit()
    c.close()
    big = path.stat().st_size
    # nominal target is not reachable at level 0 for a tiny target: ladder must escalate
    rc = compact.compact(str(path), target_mb=big / 1e6 / 3, limit_mb=100, now=NOW)
    assert rc == 0
    small = path.stat().st_size
    assert small < big / 2
    c = sqlite3.connect(path)
    kept = c.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    assert 0 < kept < n
    c.close()
    # running it again changes nothing important and stays OK
    assert compact.compact(str(path), target_mb=big / 1e6 / 3, limit_mb=100, now=NOW) == 0
    # above the hard limit -> non-zero exit code
    assert compact.compact(str(path), target_mb=0.001, limit_mb=0.001, now=NOW) == 1


def test_small_region_stays_at_level0(tmp_path):
    path = tmp_path / "state.db"
    c = connect(path)
    for n in range(1, 30):
        _add(c, n, n * 0.4)
    c.commit()
    c.close()
    assert compact.compact(str(path), now=NOW) == 0
    c = sqlite3.connect(path)
    # level 0 keeps everything younger than 14 d with its text
    assert c.execute(
        "SELECT COUNT(*) FROM articles WHERE content_text IS NOT NULL"
    ).fetchone()[0] == sum(1 for n in range(1, 30) if n * 0.4 < 14)
    c.close()
