import json
import sqlite3
from datetime import datetime, timezone

import pytest

from newsfeed import attack_wave as aw
from newsfeed import chronicle_services as svc

NOW = datetime(2026, 12, 29, 20, 1, tzinfo=aw.KYIV)
DAY, D0, START = aw._chron_window(NOW)


def post(i, text, hour=10, feed="tg-balakliia-mva", title=None):
    t = datetime(2026, 12, 29, hour, 0, tzinfo=aw.KYIV).astimezone(timezone.utc)
    url = f"https://t.me/balakleyamer/{i}"
    return {"id": i, "key": f"L{i}", "source_url": url, "canonical_url": url,
            "feed_id": feed, "publisher": "Telegram-канал Балаклійської міської військової адміністрації",
            "title": title or text, "content_text": text, "published_at": t.strftime("%Y-%m-%d %H:%M:%S"),
            "extraction_status": "ok", "skip_reason": ""}


NOTICE = "У місті Балаклія сьогодні, 29 грудня, через планові роботи з 13:00 вимкнуть світло."


@pytest.fixture
def context():
    tokens = []

    def make(*pool):
        tokens.append(svc.CTX.set(svc.make_context("kharkiv-primary", NOW, [list(pool)], DAY)))
    yield make
    for t in reversed(tokens):
        svc.CTX.reset(t)


@pytest.mark.parametrize("text,expected,status", [
    ("У Харкові сьогодні з 09:00 до 17:00 через планові роботи не буде води.",
     "Сьогодні з 09:00 до 17:00 у Харкові через планові роботи не було води.", "finished"),
    ("В Одесі сьогодні з 18:00 до 22:00 через ремонтні роботи перекриють рух.",
     "Сьогодні о 18:00 в Одесі через ремонтні роботи почалося перекриття руху і, за планом, триватиме до 22:00.", "ongoing"),
    ("У Дніпрі з 13:00 почнуться аварійні відключення: буде відсутнє електропостачання.",
     "Сьогодні з 13:00 у Дніпрі через аварійні відключення не було світла.", "started"),
    ("Завтра, 30 грудня, у Харкові з 08:30 до 17:00 через ремонтні роботи не буде газу.",
     "30 грудня з 08:30 до 17:00 у Харкові через ремонтні роботи не буде газу.", "future"),
])
def test_time_relative_wording(context, text, expected, status):
    d = post(1, text)
    context(d)
    assert svc.get(d)["status"] == status
    assert aw._daily_news_line(d) == expected


def test_cancelled(context):
    d = post(1, NOTICE)
    u = post(2, "Відключення світла скасовано.", 12)
    context(d, u)
    assert svc.get(d)["status"] == "cancelled"
    assert "скасували" in aw._daily_news_line(d)


def test_restoring_is_not_restored(context):
    d = post(1, NOTICE)
    u = post(2, "Розпочато процес подачі напруги абонентам", 16)
    u["extraction_status"] = "too_short"
    context(d, u)
    assert svc.get(d)["status"] == "restoring"
    line = aw._daily_news_line(d)
    assert "початок відновлення" in line
    assert "електропостачання відновлено" not in line


def test_attack_outage_kept_as_real_event(context):
    text = "Унаслідок обстрілу в Харкові частина мешканців залишилася без світла. Буде проводитися відновлення до 22:00."
    d = post(1, text)
    context(d)
    assert svc.get(d) is None
    assert aw._daily_news_line(d) == text


def test_headline_prefers_real_event(context):
    d = post(1, NOTICE)
    crime = post(2, "У Харкові суд виніс вирок чоловікові за крадіжку.", 12,
                 title="У Харкові суд виніс вирок чоловікові за крадіжку")
    context(d, crime)
    title = aw.daily_fallback_title("kharkiv", DAY, [], [d, crime])
    assert "вирок" in title and "світл" not in title
    alone = aw.daily_fallback_title("kharkiv", DAY, [], [d])
    assert "не було світла" in alone and "вимкнуть" not in alone


def test_cache_and_factcheck(context, monkeypatch):
    d = post(1, NOTICE)
    conn = sqlite3.connect(":memory:")
    aw._cache_get(conn, "init")
    key = "fc1-daily-ai:kharkiv-primary:2026-12-29"
    old = ["Старий заголовок", "<p>З 13:00 вимкнуть світло.</p>"]
    aw._cache_put(conn, key, "daily-ai", json.dumps(old, ensure_ascii=False))
    monkeypatch.setattr(aw, "_CHRON_AI_MEM", {key: json.dumps(old, ensure_ascii=False)})
    monkeypatch.setattr(aw, "_FC_MEM", {})
    monkeypatch.setenv("CHRONICLE_AI_TEST", "1")
    monkeypatch.setenv("CHRONICLE_AI", "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen = []

    def checker(kind, title, body, sources):
        seen.append(sources)
        return json.dumps({"ok": True, "issues": []})

    monkeypatch.setattr(aw, "_FACT_CHECKER", checker)
    monkeypatch.setattr(aw, "_parse_factcheck", lambda raw: (True, []))
    context(d)
    assert aw.build_daily_article("kharkiv-primary", "kharkiv", DAY, [], None, [d], [d], conn) is None
    assert json.loads(aw._cache_get(conn, key)[1]) == old
    src = aw._daily_fact_sources([], [d], [d])
    assert aw.run_fact_check("daily", "Заголовок", "<p>" + svc.render(svc.get(d)) + "</p>", src)[0]
    assert svc.MARK in seen[0]
    ok, _ = aw.run_fact_check("daily", "Заголовок", "<p>З 13:00 вимкнуть світло.</p>", src)
    assert not ok


def test_published_chronicle_stays_frozen():
    conn = sqlite3.connect(":memory:")
    aw._cache_get(conn, "init")
    row = {"title": "Опублікована хроніка", "body": "текст", "frozen": True}
    aw._chron_frozen_put(conn, "kharkiv-primary", DAY, row)
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", [post(1, NOTICE)], NOW, {}, conn) == row


def test_figurative_veteran_route_is_community():
    d = {"title": "Стартував прийом заявок на участь у проєкті «Маршрут зайнятості ветерана»",
         "content_text": "Проєкт допоможе ветеранам знайти роботу."}
    assert aw.daily_event_section(d) == "community"


@pytest.mark.parametrize("title", [
    "У Харкові змінили автобусний маршрут № 25",
    "Змінили маршрут № 11: що відомо",
    "Трамваї повертаються на звичні маршрути",
    "Змінився маршрут руху до станцій метро",
])
def test_real_transport_routes_stay_transport(title):
    assert aw.daily_event_section({"title": title, "content_text": ""}) == "transport"
