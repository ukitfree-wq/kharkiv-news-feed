import json
import sqlite3
import urllib.error

import pytest

from newsfeed import ai_region_check as airc


def make_db(n=3):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY, source_url TEXT, canonical_url TEXT, title TEXT,"
                 " content_text TEXT, extraction_status TEXT, skip_reason TEXT)")
    rows = []
    for i in range(1, n + 1):
        conn.execute("INSERT INTO articles VALUES (?, ?, ?, ?, ?, 'ok', '')",
                     (i, f"https://t.me/x/{i}", f"https://t.me/x/{i}", f"Title {i}", f"Body {i}"))
    conn.commit()
    for r in conn.execute("SELECT * FROM articles"):
        rows.append(dict(r))
    return conn, rows


class Fake:
    def __init__(self, verdicts=None, exc=None):
        self.calls = 0
        self.verdicts = verdicts or {}
        self.exc = exc

    def __call__(self, fam, title, text, key):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.verdicts.get(title, True), "r"


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.delenv("AI_REGION_CHECK", raising=False)


def status(conn, i):
    return tuple(conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id=?", (i,)).fetchone())


def test_non_regional_dropped():
    conn, rows = make_db(2)
    f = Fake({"Title 1": False})
    kept, st = airc.apply_ai_region_check(conn, rows, "kharkiv-primary", caller=f)
    assert [r["id"] for r in kept] == [2]
    assert status(conn, 1) == ("not_news", "not_news:ai_non_regional")
    assert status(conn, 2) == ("ok", "")
    assert st["ai_region_calls"] == 3 and st["ai_region_dropped"] == 1  # drop confirmed by a 2nd call


def test_regional_kept_and_cached_no_repeat_calls():
    conn, rows = make_db(2)
    f = Fake()
    kept, _ = airc.apply_ai_region_check(conn, rows, "odesa", caller=f)
    assert len(kept) == 2 and f.calls == 2
    f2 = Fake({"Title 1": False})  # would drop, but cache says regional
    kept, st = airc.apply_ai_region_check(conn, rows, "odesa-primary", caller=f2)
    assert len(kept) == 2 and f2.calls == 0 and st["ai_region_cached"] == 2


def test_cached_false_drops_without_call():
    conn, rows = make_db(1)
    airc.apply_ai_region_check(conn, rows, "dnipro", caller=Fake({"Title 1": False}))
    conn.execute("UPDATE articles SET extraction_status='ok', skip_reason=''")
    f = Fake()
    kept, st = airc.apply_ai_region_check(conn, rows, "dnipro-primary", caller=f)
    assert kept == [] and f.calls == 0
    assert status(conn, 1)[1] == "not_news:ai_non_regional"


def test_cache_is_per_region():
    conn, rows = make_db(1)
    airc.apply_ai_region_check(conn, rows, "kharkiv", caller=Fake())
    f = Fake()
    airc.apply_ai_region_check(conn, rows, "dnipro", caller=f)
    assert f.calls == 1


def test_fail_open_on_timeout_not_cached():
    conn, rows = make_db(2)
    f = Fake(exc=TimeoutError("timed out"))
    kept, st = airc.apply_ai_region_check(conn, rows, "kharkiv", caller=f)
    assert len(kept) == 2 and st["ai_region_errors"] == 2
    assert conn.execute("SELECT count(*) FROM ai_region_cache").fetchone()[0] == 0
    assert status(conn, 1) == ("ok", "")


class _Resp:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.mark.parametrize("code", [401, 403, 429])
def test_auth_or_quota_stops_run(monkeypatch, code):
    conn, rows = make_db(4)
    calls = []

    def boom(req, timeout=None):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, code, "err", {}, None)

    monkeypatch.setattr(airc.urllib.request, "urlopen", boom)
    kept, st = airc.apply_ai_region_check(conn, rows, "kharkiv")
    assert len(kept) == 4 and len(calls) == 1 and st["ai_region_errors"] == 1
    assert conn.execute("SELECT count(*) FROM ai_region_cache").fetchone()[0] == 0


def test_real_call_parses_json(monkeypatch):
    conn, rows = make_db(1)
    body = json.dumps({"choices": [{"message": {"content": '{"is_regional": false, "reason": "загальна"}'}}]}).encode()
    monkeypatch.setattr(airc.urllib.request, "urlopen", lambda req, timeout=None: _Resp(body))
    kept, _ = airc.apply_ai_region_check(conn, rows, "kharkiv")
    assert kept == [] and status(conn, 1)[1] == "not_news:ai_non_regional"


def test_bad_json_fail_open(monkeypatch):
    conn, rows = make_db(1)
    body = json.dumps({"choices": [{"message": {"content": "not json"}}]}).encode()
    monkeypatch.setattr(airc.urllib.request, "urlopen", lambda req, timeout=None: _Resp(body))
    kept, st = airc.apply_ai_region_check(conn, rows, "kharkiv")
    assert len(kept) == 1 and st["ai_region_errors"] == 1


@pytest.mark.parametrize("rid", ["lviv", "lviv-primary", "world", "", None])
def test_lviv_world_exempt(rid):
    conn, rows = make_db(2)
    f = Fake({"Title 1": False, "Title 2": False})
    kept, st = airc.apply_ai_region_check(conn, rows, rid, caller=f)
    assert len(kept) == 2 and f.calls == 0 and st == {}


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("AI_REGION_CHECK", "0")
    conn, rows = make_db(1)
    f = Fake({"Title 1": False})
    kept, _ = airc.apply_ai_region_check(conn, rows, "kharkiv", caller=f)
    assert len(kept) == 1 and f.calls == 0


def test_per_run_cap(monkeypatch):
    monkeypatch.setattr(airc, "MAX_CALLS_PER_RUN", 3)
    conn, rows = make_db(5)
    f = Fake()
    kept, st = airc.apply_ai_region_check(conn, rows, "kharkiv", caller=f)
    assert len(kept) == 5 and f.calls == 3 and st["ai_region_capped"] == 2
    # next run continues with the remaining uncached items
    f2 = Fake()
    airc.apply_ai_region_check(conn, rows, "kharkiv", caller=f2)
    assert f2.calls == 2


def test_missing_key_keeps_all(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    conn, rows = make_db(2)
    f = Fake({"Title 1": False})
    kept, _ = airc.apply_ai_region_check(conn, rows, "kharkiv", caller=f)
    assert len(kept) == 2 and f.calls == 0


def test_synthetic_rows_skipped():
    conn, rows = make_db(1)
    syn = {"synthetic": "summary", "title": "Головне за день", "id": 0}
    f = Fake({"Головне за день": False})
    kept, _ = airc.apply_ai_region_check(conn, [syn] + rows, "kharkiv-primary", caller=f)
    assert kept[0] is syn and f.calls == 1


def test_prompt_contains_region_and_truncates():
    p = airc.build_user_prompt("kharkiv", "T", "x" * 5000 + chr(10) + "Джерело: канал")
    assert "Харків" in p and len(p) < 1200


def test_prompt_bump_rechecks_once_and_can_restore(monkeypatch):
    conn, rows = make_db(1)
    monkeypatch.setattr(airc, "PROMPT_VERSION", 1)
    airc.apply_ai_region_check(conn, rows, "odesa", caller=Fake({"Title 1": False}))
    assert status(conn, 1)[1] == "not_news:ai_non_regional"
    # same version: stays dropped, nothing restored
    assert airc.restore_recheckable(conn, "odesa") == 0
    # new prompt version: restored, re-asked once, new verdict cached
    monkeypatch.setattr(airc, "PROMPT_VERSION", 2)
    assert airc.restore_recheckable(conn, "odesa") == 1
    assert status(conn, 1) == ("ok", "")
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles")]
    f = Fake({"Title 1": True})
    kept, st = airc.apply_ai_region_check(conn, rows, "odesa", caller=f)
    assert len(kept) == 1 and f.calls == 1
    assert airc.restore_recheckable(conn, "odesa") == 0
    f2 = Fake()
    airc.apply_ai_region_check(conn, rows, "odesa", caller=f2)
    assert f2.calls == 0


def test_restore_keeps_current_false_dropped_via_cache(monkeypatch):
    conn, rows = make_db(1)
    monkeypatch.setattr(airc, "PROMPT_VERSION", 2)
    airc.apply_ai_region_check(conn, rows, "kharkiv", caller=Fake({"Title 1": False}))
    assert airc.restore_recheckable(conn, "kharkiv") == 0
    assert status(conn, 1)[1] == "not_news:ai_non_regional"


class Flip:
    """First verdict False, confirmation True."""

    def __init__(self):
        self.calls = 0

    def __call__(self, fam, title, text, key):
        self.calls += 1
        return self.calls % 2 == 0, "r"


def test_unconfirmed_drop_keeps_item():
    conn, rows = make_db(1)
    f = Flip()
    kept, st = airc.apply_ai_region_check(conn, rows, "dnipro-primary", caller=f)
    assert len(kept) == 1 and f.calls == 2 and st["ai_region_dropped"] == 0
    assert status(conn, 1) == ("ok", "")
    assert conn.execute("SELECT is_regional FROM ai_region_cache").fetchone()[0] == 1


def test_confirmation_respects_cap(monkeypatch):
    monkeypatch.setattr(airc, "MAX_CALLS_PER_RUN", 1)
    conn, rows = make_db(1)
    kept, st = airc.apply_ai_region_check(conn, rows, "kharkiv", caller=Fake({"Title 1": False}))
    assert len(kept) == 1 and st["ai_region_calls"] == 1
    assert conn.execute("SELECT count(*) FROM ai_region_cache").fetchone()[0] == 0
