"""29.12.2026: 27.12 chronicle failed in all three primary regions. Core fixes."""
import pickle
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from newsfeed import attack_wave as aw

DATA = Path("/workspace/chronicle-2712")
UTC = timezone.utc


def test_media_mention_respects_word_boundaries():
    assert aw.media_mention("по території приватного домоволодіння") == ""
    assert aw.media_mention("бійці гвардії та гвардійці") == ""
    assert aw.media_mention("АТН")
    assert aw.media_mention("телеканал АТН повідомив")
    assert aw.media_mention("за даними «Думки»")
    assert aw.media_mention("Суспільне Харків")
    assert aw.media_mention("Ґвара Медіа")
    kept = aw.strip_media_attribution("Унаслідок влучання по території приватного домоволодіння зруйновано будинок.")
    assert "приватного" in kept


def _kh():
    p = DATA / "reconstructed-kharkiv-2026-12-27.pkl"
    if not p.exists():
        pytest.skip("reconstructed 27.12 data not on this machine")
    return pickle.load(open(p, "rb"))


def test_izium_and_balakliia_outages_are_not_one_event():
    p = _kh()
    iz = [d for d in p["news_pool"] if "Ситуація з електропостачанням" in (d.get("title") or "")
          and "Ізюмськ" in (d.get("publisher") or "")]
    ba = [d for d in p["news_pool"] if (d.get("title") or "").startswith("Відключення електроенергії")
          and "Балакл" in (d.get("publisher") or "")]
    assert iz and ba
    assert not aw._daily_same_event(iz[0], ba[0])
    now = datetime.fromisoformat("2026-12-27T20:01:00").replace(tzinfo=aw.KYIV)
    day, d0, start = aw._chron_window(now)
    news = aw.select_daily_news(p["news_pool"], day, d0, start, p["cs"], "kharkiv-primary")
    titles = " ".join((d.get("title") or "") for d in news)
    assert "електропостачанням" in titles and "Відключення" in titles


def test_true_duplicates_still_merge():
    a = {"title": "Відключення електроенергії у Балаклії",
         "content_text": "Відключення електроенергії у м. Балаклія завтра з 08:30 до 17:00 через ремонтні роботи."}
    b = {"title": "Відключення електроенергії у Балаклії",
         "content_text": "Відключення електроенергії у м. Балаклія завтра з 08:30 до 17:00 через ремонтні роботи на мережах."}
    assert aw._daily_same_event(a, b)


def test_prosecutor_update_reaches_writer_sources_and_total_is_unsafe():
    p = _kh()
    day = date(2026, 12, 27)
    ups = aw.chronicle_later_updates(p["cs"], p["news"], p["news_pool"], day)
    txt = aw.chronicle_updates_text(ups)
    assert "22:10" in txt and "26 грудня" in txt
    assert aw.casualty_total_unsafe(p["cs"], p["local"], day, ups)
    stripped = aw.strip_casualty_total(p["att"]["b"])
    assert "Підсумок дня" not in stripped
    assert "Новопавлівка" in stripped


def test_dnipro_national_total_is_unsafe():
    pth = DATA / "reconstructed-dnipro-2026-12-27.pkl"
    if not pth.exists():
        pytest.skip("no data")
    p = pickle.load(open(pth, "rb"))
    day = date(2026, 12, 27)
    ups = aw.chronicle_later_updates(p["cs"], p["news"], p["news_pool"], day)
    assert aw.casualty_total_unsafe(p["cs"], p["local"], day, ups)


def test_last_resort_kharkiv_2712_passes_mocked_factcheck(monkeypatch):
    import sqlite3
    db = DATA / "kharkiv.db"
    if not db.exists():
        pytest.skip("no db")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    now = datetime.fromisoformat("2026-12-27T20:05:00").replace(tzinfo=aw.KYIV)
    pool = aw.load_local(conn, datetime.fromisoformat("2026-12-27T00:00:00").replace(tzinfo=aw.KYIV))
    seen = []

    def checker(kind, title, body, sources):
        seen.append((title, body, sources))
        plain = title + " " + body
        if "приватного" in plain and "атн" in aw.media_mention(plain).lower():
            return {"pass": False, "issues": ["media name"]}
        if "Підсумок дня" in body and "загин" in body:
            return {"pass": False, "issues": ["Удар по Новопавлівці подано як подію 27 грудня, підсумок дня хибний"]}
        return {"pass": True, "issues": []}

    aw.set_fact_checker(checker)
    monkeypatch.setenv("CHRONICLE_AI", "0")
    try:
        day, d0, start = aw._chron_window(now)
        got = aw.last_resort_chronicle("kharkiv-primary", "kharkiv", day, d0, start, pool, pool, [])
    finally:
        aw.set_fact_checker(None)
    assert got, "last-resort chronicle was not produced"
    title, body = got
    assert ":" in title
    assert "27 грудня" in title
    assert "Підсумок дня: загин" not in body
    assert seen


def test_last_resort_emits_nothing_when_factcheck_rejects():
    p = _kh()
    now = datetime.fromisoformat("2026-12-27T20:05:00").replace(tzinfo=aw.KYIV)
    day, d0, start = aw._chron_window(now)
    aw.set_fact_checker(lambda *a: {"pass": False, "issues": ["ні"]})
    try:
        got = aw.last_resort_chronicle("kharkiv-primary", "kharkiv", day, d0, start, p["news_pool"], p["local"], p["cs"])
    finally:
        aw.set_fact_checker(None)
    assert got is None
