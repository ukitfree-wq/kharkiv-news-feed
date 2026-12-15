"""Per-channel Telegram minimum length (tg_min_chars, top official channels 400 vs default 550)
and safe re-acceptance of stored posts dropped as not_news:tg_too_short."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

from newsfeed import min_length as ml
from newsfeed.config import load_config
from newsfeed.primary_filter import output_freshness_reason
from newsfeed.store import connect

KH_POST = (
    "Олег Синєгубов привітав команду «Харків Незламні» з перемогою в Кубку з ампфутболу\n"
    "«Цей трофей — результат вашої наполегливої праці, мужності та справжнього спортивного характеру. "
    "Пишаємося вами! Дякуємо за гідне представлення Харківщини та за приклад сили й незламності. "
    "Бажаємо нових перемог, яскравих матчів і найвищих спортивних досягнень у 2027 році!» — зазначив "
    "начальник Харківської обласної військової адміністрації Олег Синєгубов.\n"
    "Детальніше — за посиланням"
)
ROOT = Path(__file__).resolve().parents[1]


def _utc(minutes_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")


def _ins(conn, id_, feed_id, text, status="ok", skip="", minutes_ago=30, url=None):
    url = url or f"https://t.me/{feed_id}/{id_}"
    conn.execute(
        "INSERT INTO articles (id, feed_id, title, content_text, content_html, published_at, fetched_at, "
        "extraction_status, skip_reason, source_url, canonical_url, url_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (id_, feed_id, text.split("\n", 1)[0], text, "", _utc(minutes_ago), _utc(minutes_ago), status, skip, url, url, f"h{id_}"))
    conn.commit()


def _status(conn):
    return {r[0]: (r[1], r[2] or "") for r in conn.execute("SELECT id, extraction_status, skip_reason FROM articles")}


def test_kharkivoda_post_is_439_chars():
    assert ml.body_length("", KH_POST) == 439


def test_config_priority_channels():
    kh = load_config(ROOT / "regions/kharkiv-primary/feeds.yaml")
    kh = {f["id"]: f.get("tg_min_chars") for f in load_config(ROOT / "regions/kharkiv-primary/config.yaml")["feeds_enabled"]}
    assert {k for k, v in kh.items() if v == 400} == {"tg-synegubov", "tg-kharkivoda", "tg-terekhov", "tg-cityrada"}
    od = {f["id"]: f.get("tg_min_chars") for f in load_config(ROOT / "regions/odesa-primary/config.yaml")["feeds_enabled"]}
    assert {k for k, v in od.items() if v == 400} == {"tg-oda", "tg-kiper", "tg-omva-lysak", "tg-omva", "tg-cityrada", "tg-koval"}
    feeds = [{"id": "tg-kharkivoda", "tg_min_chars": 400}, {"id": "tg-dsns"}]
    assert ml.channel_min_chars(feeds, 550) == {"tg-kharkivoda": 400}


def test_439_priority_passes_non_priority_fails(tmp_path):
    conn = connect(tmp_path / "s.db")
    _ins(conn, 1, "tg-kharkivoda", KH_POST)
    _ins(conn, 2, "tg-dsns", KH_POST)
    by_feed = {"tg-kharkivoda": 400}
    cands = [dict(r) for r in conn.execute("SELECT * FROM articles")]
    assert ml.backfill_telegram_min_length(conn, cands, 550, 250, by_feed) == 1
    st = _status(conn)
    assert st[1] == ("ok", "")
    assert st[2] == ("not_news", "not_news:tg_too_short:439")  # reason still carries the length


def test_priority_below_400_still_dropped(tmp_path):
    conn = connect(tmp_path / "s.db")
    short = "Харківська міська рада повідомила про відновлення руху трамваїв. " * 5
    n = ml.body_length("", short)
    assert 250 <= n < 400
    _ins(conn, 1, "tg-cityrada", short)
    cands = [dict(r) for r in conn.execute("SELECT * FROM articles")]
    assert ml.backfill_telegram_min_length(conn, cands, 550, 250, {"tg-cityrada": 400}) == 1
    assert _status(conn)[1] == ("not_news", f"not_news:tg_too_short:{n}")


def _fresh(now):
    def ok(r):
        return not output_freshness_reason(r.get("published_at"), now, ZoneInfo("Europe/Kiev"),
                                           max_age_minutes=180, same_calendar_day=True)
    return ok


def test_restore_only_fresh_priority_posts(tmp_path):
    conn = connect(tmp_path / "s.db")
    now = datetime.now(timezone.utc)
    # fresh priority post dropped earlier at 550 -> re-accepted
    _ins(conn, 1, "tg-kharkivoda", KH_POST, "not_news", "not_news:tg_too_short:439", minutes_ago=40)
    # yesterday's kharkivoda/33700 (439) -> stays dropped
    _ins(conn, 2, "tg-kharkivoda", KH_POST, "not_news", "not_news:tg_too_short:439", minutes_ago=26 * 60,
         url="https://t.me/kharkivoda/33700")
    # fresh non-priority 439 -> stays dropped
    _ins(conn, 3, "tg-dsns", KH_POST, "not_news", "not_news:tg_too_short:439", minutes_ago=20)
    # greeting is a different rule -> never restored
    _ins(conn, 4, "tg-synegubov", KH_POST, "not_news", "not_news:greeting", minutes_ago=20)
    n = ml.restore_telegram_min_length(conn, 550, 250, {"tg-kharkivoda": 400, "tg-synegubov": 400}, _fresh(now))
    assert n == 1
    st = _status(conn)
    assert st[1] == ("ok", "")
    assert st[2] == ("not_news", "not_news:tg_too_short:439")
    assert st[3] == ("not_news", "not_news:tg_too_short:439")
    assert st[4] == ("not_news", "not_news:greeting")
