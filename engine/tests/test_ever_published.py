"""Sticky ever_published flag for cross-feed dedup (amp-football case, 13-14.12.2026).

A primary-feed Telegram story was accepted and published on the site; the next morning a new
rule (Telegram >= 550 chars) reclassified it as not_news:tg_too_short. It dropped out of
fp/kharkiv-primary.json, so the media feed accepted the same story from Status Quo and the site
published it a second time. Stories that were ever accepted must stay in the export for the
retention window regardless of their current status or the primary feed's calendar-day cutoff.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone

from newsfeed import cross_dedup
from newsfeed.dedup import content_minhash, minhash_to_str, normalize_title, title_hash
from newsfeed.main import _choose_existing_match
from newsfeed.store import connect

TG_TITLE = "Олег Синєгубов привітав команду «Харків Незламні» з перемогою в Кубку з ампфутболу"
TG_TEXT = ("Олег Синєгубов привітав команду «Харків Незламні» з перемогою в Кубку з ампфутболу. "
          "«Цей трофей — результат вашої наполегливої праці, мужності та справжнього спортивного характеру. "
          "Пишаємося вами! Дякуємо за гідне представлення Харківщини та за приклад сили й незламності. "
          "Бажаємо нових перемог, яскравих матчів і найвищих спортивних досягнень у 2027 році!»")
SQ_TITLE = "Команда «Харків Незламні» перемогла в Кубку з ампфутболу FANT 2026"
SQ_TEXT = ("Команда «Харків Незламні» перемогла в Кубку з ампфутболу FANT 2026. З перемогою спортсменів "
          "привітав голова Харківської ОВА Олег Синєгубов. " + TG_TEXT.split(". «", 1)[1])


def _ts(hours_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S")


def _add(conn, url, title, text, status="ok", hours_ago=12.0, skip=""):
    conn.execute(
        "INSERT INTO articles (source_url, canonical_url, guid, title, title_norm, title_hash, publisher, "
        "published_at, fetched_at, extraction_status, skip_reason, content_text, content_len, minhash, feed_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (url, url, url, title, normalize_title(title), title_hash(normalize_title(title)), "P",
         _ts(hours_ago), _ts(hours_ago), status, skip, text, len(text), minhash_to_str(content_minhash(text)), "f"),
    )
    conn.commit()


def _export(conn, path, hours=48):
    cross_dedup.mark_ever_published(conn)
    cross_dedup.export_fingerprints(conn, path, hours, region="kharkiv-primary")
    return json.loads(path.read_text(encoding="utf-8"))


def test_reclassified_story_stays_in_export_and_blocks_media_copy(tmp_path):
    db = connect(tmp_path / "kp.db")
    url = "https://t.me/kharkivoda/33700"
    _add(db, url, TG_TITLE, TG_TEXT, hours_ago=11)          # yesterday evening, accepted
    fp = tmp_path / "fp" / "kharkiv-primary.json"
    assert [i["url"] for i in _export(db, fp)["items"]] == [url]

    # Next morning a new rule reclassifies the stored story.
    db.execute("UPDATE articles SET extraction_status='not_news', skip_reason='not_news:tg_too_short:439' WHERE source_url=?", (url,))
    db.commit()
    items = _export(db, fp)["items"]
    assert [i["url"] for i in items] == [url], "ever accepted story must stay exported after reclassification"

    # The media feed sees it as a peer reference and rejects the Status Quo copy.
    cfg = {"cross_dedup": {"hours": 48, "peers": [{"name": "kharkiv-primary", "file": str(fp)}]}}
    peers = cross_dedup.load_peers(cfg, tmp_path)
    assert len(peers) == 1
    media = {"url_hash": "sq", "title": SQ_TITLE, "title_norm": normalize_title(SQ_TITLE),
             "content_text": SQ_TEXT, "minhash": content_minhash(SQ_TEXT)}
    match, reason = _choose_existing_match(media, peers, 87, 0.58)
    assert match is not None and cross_dedup.is_peer(match), (match, reason)
    db.close()


def test_without_flag_reclassified_story_is_lost(tmp_path):
    """Documents the bug: a reclassified story that was never marked drops out of the export."""
    db = connect(tmp_path / "kp.db")
    _add(db, "https://t.me/kharkivoda/33700", TG_TITLE, TG_TEXT, status="not_news",
         skip="not_news:tg_too_short:439", hours_ago=11)
    fp = tmp_path / "fp.json"
    assert _export(db, fp)["items"] == []
    db.close()


def test_never_accepted_story_not_exported(tmp_path):
    db = connect(tmp_path / "kp.db")
    _add(db, "https://t.me/a/1", "Щиро вітаю всіх", "Вітаю " * 30, status="not_news", skip="not_news:greeting")
    _add(db, "https://t.me/a/2", TG_TITLE, TG_TEXT, status="duplicate_title")
    assert _export(db, tmp_path / "fp.json")["items"] == []
    db.close()


def test_flag_is_sticky_and_respects_retention_window(tmp_path):
    db = connect(tmp_path / "kp.db")
    _add(db, "https://t.me/a/3", TG_TITLE, TG_TEXT, hours_ago=2)
    cross_dedup.mark_ever_published(db)
    db.execute("UPDATE articles SET extraction_status='not_news'")
    db.commit()
    cross_dedup.mark_ever_published(db)
    assert db.execute("SELECT ever_published FROM articles").fetchone()[0] == 1
    assert len(_export(db, tmp_path / "fp.json")["items"]) == 1
    # Outside the retention window the story is not exported even with the flag.
    db.execute("UPDATE articles SET published_at=?, fetched_at=?", (_ts(50), _ts(50)))
    db.commit()
    assert _export(db, tmp_path / "fp.json", 48)["items"] == []
    db.close()


def test_previous_day_story_exported_despite_calendar_day_cutoff(tmp_path):
    """The primary feed XML drops yesterday's posts at 00:00 Kiev, but the export keeps them (48 h)."""
    db = connect(tmp_path / "kp.db")
    _add(db, "https://t.me/a/4", TG_TITLE, TG_TEXT, hours_ago=20)
    _add(db, "https://t.me/a/5", SQ_TITLE, SQ_TEXT, hours_ago=30)
    db.execute("UPDATE articles SET extraction_status='not_news' WHERE source_url='https://t.me/a/5'")
    cross_dedup.mark_ever_published(db)  # a/5 was accepted before reclassification? no: never marked
    db.execute("UPDATE articles SET ever_published=1 WHERE source_url='https://t.me/a/5'")
    db.commit()
    urls = sorted(i["url"] for i in _export(db, tmp_path / "fp.json", 48)["items"])
    assert urls == ["https://t.me/a/4", "https://t.me/a/5"]
    db.close()


def test_migration_adds_column_and_history_recovers_published_story(tmp_path):
    # Old database without the column: full current schema minus ever_published.
    p = tmp_path / "old.db"
    c0 = connect(p)
    _add(c0, "https://t.me/kharkivoda/33700", TG_TITLE, TG_TEXT, status="not_news",
         skip="not_news:tg_too_short:439", hours_ago=11)
    _add(c0, "https://t.me/x/1", "Щиро вітаю всіх", "Вітаю " * 30, status="not_news", skip="not_news:greeting", hours_ago=5)
    c0.execute("ALTER TABLE articles DROP COLUMN ever_published")
    c0.commit()
    c0.close()
    db = connect(p)
    assert "ever_published" in {r[1] for r in db.execute("PRAGMA table_info(articles)")}

    # A git repo whose published feed once contained the story.
    repo = tmp_path / "repo"
    (repo / "kharkiv-primary").mkdir(parents=True)
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
    feed = repo / "kharkiv-primary" / "news_feed.xml"
    feed.write_text('<rss><channel><item><guid isPermaLink="true">https://t.me/kharkivoda/33700</guid></item></channel></rss>')
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "feed"], check=True, env=env)
    feed.write_text("<rss><channel></channel></rss>")
    subprocess.run(["git", "-C", str(repo), "commit", "-qam", "gone"], check=True, env=env)

    cfg = {"feed_self_link": "https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/news_feed.xml"}
    assert cross_dedup.published_feed_path(cfg) == "kharkiv-primary/news_feed.xml"
    assert cross_dedup.backfill_ever_published_from_history(db, repo, cross_dedup.published_feed_path(cfg), 72) == 1
    flags = dict(db.execute("SELECT source_url, ever_published FROM articles").fetchall())
    assert flags == {"https://t.me/kharkivoda/33700": 1, "https://t.me/x/1": 0}
    db.close()
