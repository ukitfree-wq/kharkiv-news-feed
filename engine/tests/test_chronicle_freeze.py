"""17.12.2026 late: the 20:00 chronicle is generated once per (region, day), frozen in state and never regenerated;
failed attempts are backed off. All LLM / fact-check calls are mocked: zero real OpenAI calls."""
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone

import pytest

from newsfeed import attack_wave as aw
from newsfeed import store

from test_chronicle_daily_news import ATTACKS, NEWS, FLUFF, add, _ai_json  # noqa: F401

UTC = timezone.utc


def kyiv(h, m, day=17):
    return datetime(2026, 12, day, h, m, tzinfo=aw.KYIV).astimezone(UTC)


def _conn(tmp_path, name, attacks=True):
    c = store.connect(str(tmp_path / f"{name}.db"))
    if attacks:
        for i, t, x, f, (h, m) in ATTACKS:
            add(c, i, t, x, f, kyiv(h, m), status="not_news", skip="not_news:too_short:100")
    for i, t, x, f, (h, m) in NEWS + FLUFF:
        add(c, i, t, x, f, kyiv(h, m))
    return c


def _pool(c):
    return aw.load_local(c, kyiv(0, 0))


class Counter:
    def __init__(self):
        self.llm = 0
        self.fc = 0


CFG = {"region_id": "kharkiv-primary"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("CHRONICLE_AI_TEST", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def no_net(*a, **k):
        raise AssertionError("real network call attempted")

    monkeypatch.setattr(urllib.request, "urlopen", no_net)
    aw.set_fact_checker(None)
    aw._CHRON_AI_MEM.clear()
    aw._FC_MEM.clear()
    yield
    aw.set_fact_checker(None)
    aw._CHRON_AI_MEM.clear()


def _install(monkeypatch, ctr, fc_ok=True, llm_exc=None, prefix="Головне за день у Харкові 17 грудня: "):
    def llm(p):
        ctr.llm += 1
        if llm_exc:
            raise llm_exc
        if "\"news\"" in p or "lead" in p:
            return _ai_json(prefix, 4)
        return ""

    def checker(kind, t, b, s):
        ctr.fc += 1
        return {"pass": fc_ok, "issues": [] if fc_ok else ["вигадана сума"]}

    monkeypatch.setattr(aw, "_chron_ai_call", llm)
    aw.set_fact_checker(checker)


def test_second_run_returns_frozen_chronicle_without_ai(tmp_path, monkeypatch):
    ctr = Counter()
    _install(monkeypatch, ctr)
    c = _conn(tmp_path, "fz")
    rows1, _ = aw.apply_waves_and_chronicle(c, CFG, tmp_path, [], kyiv(20, 1))
    ch1 = [r for r in rows1 if r.get("synthetic") == "chronicle"]
    assert len(ch1) == 1
    first_calls = (ctr.llm, ctr.fc)
    assert ctr.llm >= 1 and ctr.fc >= 1
    # new evening items + changed peers arrive later
    add(c, 301, "У Харкові засуджено шахрая, який продавав неіснуючі квартири", "Суд визнав винним чоловіка.",
        "tg-prokuratura", kyiv(21, 5))
    aw._CHRON_AI_MEM.clear()  # new process, like a new CI run
    aw._FC_MEM.clear()
    ctr.llm = ctr.fc = 0
    for hh, mm in ((20, 3), (21, 30), (23, 50)):
        rows, _ = aw.apply_waves_and_chronicle(c, CFG, tmp_path, [], kyiv(hh, mm))
        ch = [r for r in rows if r.get("synthetic") == "chronicle"]
        assert len(ch) == 1
        assert ch[0]["title"] == ch1[0]["title"] and ch[0]["content_html"] == ch1[0]["content_html"]
    rows, _ = aw.apply_waves_and_chronicle(c, CFG, tmp_path, [], kyiv(1, 0, day=18))
    assert [r for r in rows if r.get("synthetic") == "chronicle"][0]["title"] == ch1[0]["title"]
    assert (ctr.llm, ctr.fc) == (0, 0), first_calls


def test_frozen_chronicle_survives_state_reload_from_disk(tmp_path, monkeypatch):
    ctr = Counter()
    _install(monkeypatch, ctr)
    c = _conn(tmp_path, "disk")
    it1 = aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 2), conn=c)
    assert it1 is not None and ctr.llm >= 1
    c.commit()
    c.close()
    c2 = store.connect(str(tmp_path / "disk.db"))
    aw._CHRON_AI_MEM.clear()
    ctr.llm = ctr.fc = 0
    it2 = aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c2), kyiv(22, 40), conn=c2)
    assert it2["title"] == it1["title"] and it2["content_html"] == it1["content_html"]
    assert (ctr.llm, ctr.fc) == (0, 0)


def test_failed_chronicle_is_backed_off_and_capped(tmp_path, monkeypatch):
    ctr = Counter()
    _install(monkeypatch, ctr, fc_ok=False)
    c = _conn(tmp_path, "fail")
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 1), conn=c) is None
    assert ctr.fc >= 1
    ctr.llm = ctr.fc = 0
    # within the 30 min cooldown: no calls
    for mm in (3, 9, 20, 29):
        assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, mm), conn=c) is None
    assert (ctr.llm, ctr.fc) == (0, 0)
    # after cooldown: second attempt
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 35), conn=c) is None
    assert ctr.fc >= 1
    ctr.llm = ctr.fc = 0
    # within the next cooldown: no calls
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 50), conn=c) is None
    assert (ctr.llm, ctr.fc) == (0, 0)
    # after cooldown: third (last) attempt
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(21, 6), conn=c) is None
    assert ctr.fc >= 1
    ctr.llm = ctr.fc = 0
    for hh, mm, d in ((20, 40, 17), (21, 30, 17), (23, 0, 17), (1, 0, 18)):
        assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(hh, mm, day=d), conn=c) is None
    assert (ctr.llm, ctr.fc) == (0, 0)


def test_auth_error_stops_retries_for_the_day(tmp_path, monkeypatch):
    ctr = Counter()
    err = urllib.error.HTTPError("https://api.openai.com", 401, "Unauthorized", {}, None)

    def llm(p):
        ctr.llm += 1
        aw._note_ai_exception(err)
        raise err

    def checker(kind, t, b, s):
        ctr.fc += 1
        aw._note_ai_exception(err)
        return {"pass": False, "issues": ["fact-check unavailable: HTTPError"]}

    monkeypatch.setattr(aw, "_chron_ai_call", llm)
    aw.set_fact_checker(checker)
    c = _conn(tmp_path, "auth")
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 1), conn=c) is None
    ctr.llm = ctr.fc = 0
    for hh, mm in ((20, 5), (21, 0), (22, 59)):
        assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(hh, mm), conn=c) is None
    assert (ctr.llm, ctr.fc) == (0, 0)


def test_legacy_hash_keyed_daily_article_is_restored_without_ai(tmp_path, monkeypatch):
    ctr = Counter()
    _install(monkeypatch, ctr)
    c = _conn(tmp_path, "leg")
    aw._cache_get(c, "x")
    aw._cache_put(c, "fc1-daily-ai:kharkiv-primary:2026-12-17:abcdef0123456789", "daily-ai",
                  json.dumps(["Головне за день у Харкові 17 грудня: збережений підсумок", "<p>Збережений текст.</p>"],
                             ensure_ascii=False))
    rows, _ = aw.apply_waves_and_chronicle(c, CFG, tmp_path, [], kyiv(22, 30))
    ch = [r for r in rows if r.get("synthetic") == "chronicle"]
    assert len(ch) == 1 and ch[0]["title"] == "Головне за день у Харкові 17 грудня: збережений підсумок"
    assert (ctr.llm, ctr.fc) == (0, 0)


def test_published_chronicle_is_adopted_as_frozen(tmp_path, monkeypatch):
    ctr = Counter()
    _install(monkeypatch, ctr)
    c = _conn(tmp_path, "pub")
    d = tmp_path / "kharkiv-primary"
    d.mkdir()
    (d / "news_feed.xml").write_text(
        '<?xml version="1.0"?><rss xmlns:content="http://purl.org/rss/1.0/modules/content/" version="2.0"><channel>'
        '<item><title>Головне за день у Харкові 17 грудня: опублікований</title>'
        '<link>https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/chronicle/2026-12-17</link>'
        '<content:encoded>&lt;p&gt;Опублікований текст.&lt;/p&gt;</content:encoded></item></channel></rss>',
        encoding="utf-8")
    rows, _ = aw.apply_waves_and_chronicle(c, CFG, tmp_path, [], kyiv(22, 30))
    ch = [r for r in rows if r.get("synthetic") == "chronicle"]
    assert len(ch) == 1 and ch[0]["title"] == "Головне за день у Харкові 17 грудня: опублікований"
    assert (ctr.llm, ctr.fc) == (0, 0)

# ------------------------------------------------------------------ wave summaries
def test_failed_wave_summary_is_backed_off(tmp_path, monkeypatch):
    from test_attack_wave import build_pair

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    now0 = datetime(2026, 12, 16, 13, 0, tzinfo=aw.KYIV).astimezone(UTC)
    _m, prim_c, _cm, cp = build_pair(tmp_path, now0)
    calls = []
    aw.set_fact_checker(lambda *a: calls.append(1) or {"pass": False, "issues": ["вигадка"]})
    rows, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], now0)
    assert not [r for r in rows if r.get("synthetic") == "summary"]
    assert calls
    calls.clear()
    for mins in (5, 10, 25):
        aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], now0 + aw.timedelta(minutes=mins))
    assert calls == []  # cooldown
    aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], now0 + aw.timedelta(minutes=31))
    assert calls  # second attempt after cooldown
    calls.clear()
    aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], now0 + aw.timedelta(minutes=62))
    n_third = len(calls)
    calls.clear()
    for mins in (64, 95):
        aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], now0 + aw.timedelta(minutes=mins))
    assert calls == [], n_third


def test_passed_wave_summary_is_frozen_in_feed_without_ai(tmp_path):
    from test_attack_wave import build_pair

    now0 = datetime(2026, 12, 16, 13, 0, tzinfo=aw.KYIV).astimezone(UTC)
    _m, prim_c, _cm, cp = build_pair(tmp_path, now0)
    calls = []
    aw.set_fact_checker(lambda *a: calls.append(1) or {"pass": True, "issues": []})
    rows, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], now0)
    summ = [r for r in rows if r.get("synthetic") == "summary"]
    assert len(summ) == 1
