"""16.12.2026: the orphan restore must not bring back ultra-short posts.

The canonical copy of a short Telegram post is dropped as not_news:too_short after the
length check; restore_orphaned_duplicates then restored its mirror copy (a duplicate) to
ok, and the short post was in the feed for one run:
  * t.me/synegubov/28681 (canonical, dropped) + t.me/kupyansk_rva/51214 + t.me/kharkivoda/33831;
  * t.me/ihor_terekhov/5212 (canonical, dropped) + t.me/citykharkivua/99288.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from newsfeed import min_length as ml
from newsfeed import volume_control as vc
from newsfeed.config import load_config
from newsfeed.dedup import normalize_title
from newsfeed.store import connect, insert_article

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent

FLASH_TITLE = "Внаслідок удару ворожого БпЛА в Київському районі постраждали двоє людей"
FLASH_TEXT = FLASH_TITLE + ".\nМедики надають необхідну допомогу."
SHAHED_TITLE = "В Індустріальному районі ще один ворожий «шахед» влучив у багатоповерховий будинок"
SHAHED_TEXT = SHAHED_TITLE + ". За попередньою інформацією, обвалилися горішні поверхи, пожежа."
BALCONY_TITLE = "За уточненою інформацією, ворожий удар БпЛА в Київському районі зафіксовано в балкон багатоповерхівки"
BALCONY_TEXT = (BALCONY_TITLE + ".\nПошкоджено скління вікон та балкони будинку.\nОдна людина постраждала.\n"
                "Триває ліквідація наслідків «прильоту».")
THIN_TITLE = "Комунальники монтують новорічні декорації в саду ім. Шевченка"
THIN_TEXT = (THIN_TITLE + ". Зокрема, вони прикрашають головну ялинку саду та розміщують живі ялинки біля будинків "
             "казкового містечка. Крім того, декоратори вже прикрасили дерева вздовж озер і зараз оздоблюють альтанки.")


def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _cfg(region="kharkiv-primary"):
    path = ROOT / ("config.yaml" if region == "kharkiv" else f"regions/{region}/config.yaml")
    cfg = load_config(path)
    cfg.setdefault("region_id", region)
    return cfg


def _add(conn, url, feed_id, title, text, status, skip="", dup_of=None, minutes=20):
    return insert_article(conn, {
        "source_url": url, "canonical_url": url, "guid": url, "feed_id": feed_id,
        "title": title, "title_norm": normalize_title(title), "publisher": feed_id,
        "published_at": _ago(minutes), "fetched_at": _ago(minutes), "extraction_status": status,
        "skip_reason": skip, "dup_of": dup_of, "ever_published": 0,
        "content_text": text, "content_html": "<p>" + text.replace("\n", "</p>\n<p>") + "</p>",
        "content_len": len(text), "images_json": "[]",
    })


def _status(conn, i):
    return conn.execute("SELECT extraction_status FROM articles WHERE id = ?", (i,)).fetchone()[0]


def _restore(conn, region="kharkiv-primary"):
    return vc.restore_orphaned_duplicates(conn, _cfg(region), REPO, datetime.now(timezone.utc))


def test_flash_108_chars_synegubov_kupyansk_kharkivoda_nothing_restored(tmp_path):
    conn = connect(tmp_path / "p.db")
    root = _add(conn, "https://t.me/synegubov/28681", "tg-synegubov", FLASH_TITLE, FLASH_TEXT,
                "not_news", "not_news:too_short:108")
    rva = _add(conn, "https://t.me/kupyansk_rva/51214", "tg-kupiansk-rva", FLASH_TITLE, FLASH_TEXT,
               "duplicate_title", "duplicate_title", dup_of=root)
    oda = _add(conn, "https://t.me/kharkivoda/33831", "tg-kharkivoda", FLASH_TITLE, FLASH_TEXT,
               "duplicate_title", "duplicate_title", dup_of=root)
    assert ml.body_length("", FLASH_TEXT) < 200
    assert _restore(conn) == 0
    assert _status(conn, rva) == "duplicate_title" and _status(conn, oda) == "duplicate_title"


def test_shahed_147_chars_citykharkivua_not_restored(tmp_path):
    conn = connect(tmp_path / "p.db")
    root = _add(conn, "https://t.me/ihor_terekhov/5212", "tg-terekhov", SHAHED_TITLE, SHAHED_TEXT,
                "not_news", "not_news:too_short:147")
    city = _add(conn, "https://t.me/citykharkivua/99288", "tg-cityrada", SHAHED_TITLE, SHAHED_TEXT,
                "duplicate_title", "duplicate_title", dup_of=root)
    n = ml.body_length("", SHAHED_TEXT)
    assert 140 <= n < 200, n
    assert _restore(conn) == 0
    assert _status(conn, city) == "duplicate_title"


def test_incident_212_chars_balcony_not_restored(tmp_path):
    # User decision 16.12.2026: incident reports need >= 300 chars, so the 212-char balcony
    # follow-up (kupyansk_rva/51185) is not restored either.
    conn = connect(tmp_path / "p.db")
    n = ml.body_length("", BALCONY_TEXT)
    assert 200 <= n < 300, n
    root = _add(conn, "https://t.me/synegubov/28671", "tg-synegubov", BALCONY_TITLE, BALCONY_TEXT,
                "not_news", f"not_news:too_short:{n}")
    dup = _add(conn, "https://t.me/kharkivoda/33817", "tg-kharkivoda", BALCONY_TITLE, BALCONY_TEXT,
               "duplicate_title", "duplicate_title", dup_of=root)
    assert _restore(conn) == 0
    assert _status(conn, dup) == "duplicate_title"


def test_incident_floor_300_in_length_rules():
    assert ml.min_length_reason(BALCONY_TITLE, "", BALCONY_TEXT, 250).startswith("not_news:too_short:")
    assert ml.telegram_min_length_reason(BALCONY_TITLE, "", BALCONY_TEXT, 550, 250) != ""
    long_incident = BALCONY_TEXT + " Рятувальники обстежують квартири будинку та допомагають мешканцям."         " На місці працюють медики, поліція та комунальні служби міста, які розпочали прибирання."
    n = ml.body_length("", long_incident)
    assert 300 <= n < 400, n
    assert ml.min_length_reason(BALCONY_TITLE, "", long_incident, 250) == ""
    assert ml.telegram_min_length_reason(BALCONY_TITLE, "", long_incident, 550, 250) == ""
    # non-incident text of 250-299 chars is still kept by the general rule
    plain = THIN_TEXT
    n2 = ml.body_length("", plain)
    assert 250 <= n2 < 300, n2
    assert ml.min_length_reason(THIN_TITLE, "", plain, 250) == ""


def test_thin_telegram_post_below_tg_minimum_not_restored(tmp_path):
    conn = connect(tmp_path / "p.db")
    n = ml.body_length("", THIN_TEXT)
    assert 250 <= n < 550, n
    root = _add(conn, "https://t.me/kharkivoda/1", "tg-kharkivoda", THIN_TITLE, THIN_TEXT,
                "not_news", "not_news:operational_info")
    dup = _add(conn, "https://t.me/synegubov/1", "tg-synegubov", THIN_TITLE, THIN_TEXT,
               "duplicate_title", "duplicate_title", dup_of=root)
    assert _restore(conn) == 0
    assert _status(conn, dup) == "duplicate_title"


def test_per_channel_minimum_400_for_top_channels(tmp_path):
    # ~450 chars: passes the 400 minimum of the top official channels, not the default 550.
    text = THIN_TEXT + (" Працівники саду розповіли про плани на зимові свята та підготовку ковзанки, "
                        "а також про нові маршрути для відвідувачів і святкову програму вихідних.")
    n = ml.body_length("", text)
    assert 400 <= n < 550, n
    conn = connect(tmp_path / "p.db")
    root = _add(conn, "https://t.me/kharkivoda/2", "tg-kharkivoda", THIN_TITLE, text,
                "not_news", "not_news:operational_info")
    top = _add(conn, "https://t.me/synegubov/2", "tg-synegubov", THIN_TITLE, text,
               "duplicate_title", "duplicate_title", dup_of=root)
    assert _restore(conn) == 1 and _status(conn, top) == "ok"

    conn2 = connect(tmp_path / "p2.db")
    root2 = _add(conn2, "https://t.me/oblrada_kh/3", "tg-oblrada", THIN_TITLE, text,
                 "not_news", "not_news:operational_info")
    other = _add(conn2, "https://t.me/oblrada_kh/4", "tg-oblrada", THIN_TITLE, text,
                 "duplicate_title", "duplicate_title", dup_of=root2)
    assert _restore(conn2) == 0 and _status(conn2, other) == "duplicate_title"


def test_old_orphan_not_restored(tmp_path):
    conn = connect(tmp_path / "p.db")
    long_text = "Харківська міська рада повідомила про рішення сесії та його наслідки для громади. " * 9
    root = _add(conn, "https://t.me/kharkivoda/5", "tg-kharkivoda", "Рішення сесії", long_text,
                "not_news", "not_news:kh_feature", minutes=30)
    dup = _add(conn, "https://t.me/synegubov/5", "tg-synegubov", "Рішення сесії", long_text,
               "duplicate_title", "duplicate_title", dup_of=root, minutes=10 * 60)
    assert _restore(conn) == 0 and _status(conn, dup) == "duplicate_title"


def test_primary_source_preferred_over_district_reposter(tmp_path):
    conn = connect(tmp_path / "p.db")
    long_text = "Харківська обласна військова адміністрація повідомила про рішення та його наслідки. " * 9
    root = _add(conn, "https://t.me/synegubov/6", "tg-synegubov", "Рішення ОВА", long_text,
                "not_news", "not_news:kh_feature")
    rva = _add(conn, "https://t.me/kupyansk_rva/6", "tg-kupiansk-rva", "Рішення ОВА", long_text + " Ще.",
               "duplicate_title", "duplicate_title", dup_of=root)
    oda = _add(conn, "https://t.me/kharkivoda/6", "tg-kharkivoda", "Рішення ОВА", long_text,
               "duplicate_title", "duplicate_title", dup_of=root)
    assert _restore(conn) == 1
    assert _status(conn, oda) == "ok" and _status(conn, rva) == "duplicate_title"
