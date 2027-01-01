"""AI same-event follow-up matcher (newsfeed/ai_followup.py): <nf:update_of> / duplicate / different."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import numpy as np

from newsfeed import ai_followup as af
from newsfeed.feed_write import render_feed
from newsfeed.store import connect

NOW = datetime.now(timezone.utc).replace(tzinfo=None).replace(microsecond=0)


def _t(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")


# Today's Kharkiv DTP (23.12.2026), texts as stored in state.db.
DUMKA = dict(id=7546, canonical_url="https://dumka.media/ukr/suspilstvo/1798017932-dtp", published_at=_t(150),
             publisher="DUMKA.MEDIA", extraction_status="ok",
             title="У Харкові зіткнулися три автомобілі: двоє людей загинули, серед постраждалих – дитина",
             content_text=("У Харкові сталася ДТП за участі трьох автомобілів. Попередньо, двоє людей загинули, ще троє "
                           "постраждали, зокрема дитина. Про це повідомили в ГУ ДСНС у Харківській області. "
                           "Рятувальники за допомогою спеціального обладнання деблокували з понівечених автомобілів "
                           "тіло загиблого чоловіка та одного з постраждалих. Обставини ДТП наразі встановлюють. "
                           "Як раніше повідомлялося в соцмережах, ДТП сталося сьогодні, 23 грудня, на мосту Героїв "
                           "Харкова. Одну з машин на великій швидкості розвернуло на трамвайних рейках."))
SQ = dict(id=7551, canonical_url="https://sq.com.ua/ukr/novini/23.12.2026/dtp-na-prospekti-geroyiv", published_at=_t(140),
          publisher="Status Quo", extraction_status="ok",
          title="ДТП на проспекті Героїв Харкова: загинули вагітна жінка та водій",
          content_text=("У Харкові 23 грудня на проспекті Героїв Харкова зіткнулися три автомобілі. За попередньою "
                        "інформацією, загинули двоє людей, ще троє постраждали, серед них дитина. Вагітна жінка "
                        "померла під час госпіталізації. За словами чоловіка загиблої, вона була на п'ятому місяці "
                        "вагітності. Також загинув один із водіїв, 30-річний чоловік."))
ATN = dict(id=7596, canonical_url="https://atn.ua/kharkiv/vyikhav-na-zustrichnu-smuhu-534491", published_at=_t(20),
           publisher="АТН", extraction_status="ok",
           title="Виїхав на зустрічну смугу: з’явилися подробиці ДТП у Харкові з двома загиблими",
           content_text=("Поліція встановлює обставини аварії, в якій загинуло двоє людей. Про це повідомляє ГУНП в "
                         "Харківській області. Дорожньо-транспортна пригода сталася 23 грудня близько 10:00 у місті "
                         "Харків. Попередньо встановлено, що водій автомобіля Mitsubishi, рухаючись по проспекту "
                         "Героїв Харкова, не впорався з керуванням, виїхав на зустрічну смугу руху, де сталося "
                         "зіткнення з автомобілями Volkswagen та КІА."))
OTHER = dict(id=7600, canonical_url="https://example.com/fire", published_at=_t(30), publisher="X",
             extraction_status="ok", title="У Харкові на Салтівці горів балкон багатоповерхівки",
             content_text="Рятувальники загасили пожежу на балконі дев'ятиповерхівки на Салтівці, ніхто не постраждав.")

FILLER = ["У Харкові відкрили виставку сучасного мистецтва",
          "Львівські трамваї змінять маршрути у вихідні",
          "Дніпро отримав нові автобуси від партнерів",
          "Одеський зоопарк поповнився рідкісними птахами",
          "Синоптики прогнозують потепління наприкінці тижня",
          "У Кривому Розі відремонтували школу"]


class FakeEmbedder:
    """DTP stories get near-identical vectors, everything else is spread out."""

    def embed(self, texts):
        out = []
        for i, t in enumerate(texts):
            v = np.zeros(16, dtype=np.float32)
            low = t.lower()
            if "дтп" in low or "зіткнул" in low or "аварі" in low and "mitsubishi" in low:
                v[0] = 1.0
                v[1] = 0.05 * (hash(t[:20]) % 5)
            else:
                v[2 + (sum(map(ord, t)) % 14)] = 1.0
            out.append(v / np.linalg.norm(v))
        return out


def _db(tmp_path, rows):
    conn = connect(tmp_path / "state.db")
    for r in rows:
        conn.execute(
            "INSERT INTO articles (id, title, content_text, published_at, extraction_status, canonical_url,"
            " publisher, url_hash, ever_published) VALUES (?,?,?,?,?,?,?,?,1)",
            (r["id"], r["title"], r["content_text"], r["published_at"], r["extraction_status"],
             r["canonical_url"], r["publisher"], f"h{r['id']}"))
    for k in range(36):
        t = FILLER[k % len(FILLER)]
        conn.execute(
            "INSERT INTO articles (id, title, content_text, published_at, extraction_status, canonical_url,"
            " url_hash, ever_published) VALUES (?,?,?,?,?,?,?,1)",
            (900 + k, f"{t} ({k})", t, _t(600 + k), "ok", f"https://example.com/f{k}", f"f{k}"))
    conn.commit()
    return conn


class Judge:
    def __init__(self, verdict="update", error=None):
        self.verdict, self.error, self.calls = verdict, error, []

    def __call__(self, a, b, key):
        self.calls.append((a["canonical_url"], b["canonical_url"]))
        if self.error:
            raise self.error
        return self.verdict, "test"


def _run(conn, rows, judge, **kw):
    return af.apply_ai_followups(conn, [dict(r) for r in rows], {"region_id": "kharkiv"}, [],
                                 FakeEmbedder(), {}, caller=judge, api_key=kw.pop("api_key", "k"), **kw)


def test_dtp_update_links_to_dumka(tmp_path):
    conn = _db(tmp_path, [DUMKA, SQ, ATN])
    rows = [ATN, SQ, DUMKA]
    judge = Judge("update")
    out, stats = _run(conn, rows, judge)
    by = {r["canonical_url"]: r for r in out}
    assert by[ATN["canonical_url"]].get("update_of") == DUMKA["canonical_url"]
    assert by[SQ["canonical_url"]].get("update_of") == DUMKA["canonical_url"]
    assert "update_of" not in by[DUMKA["canonical_url"]]
    assert stats["ai_followup_updates"] == 2
    xml = render_feed({"title": "t", "link": "l", "description": "d", "language": "uk"}, [dict(r, category="") for r in out], with_priority=True)
    assert f"<nf:update_of>{DUMKA['canonical_url']}</nf:update_of>" in xml
    assert xml.count("<nf:update_of>") == 2
    from xml.dom import minidom
    minidom.parseString(xml.encode())


def test_duplicate_verdict_drops_item(tmp_path):
    conn = _db(tmp_path, [DUMKA, ATN])
    out, stats = _run(conn, [ATN, DUMKA], Judge("duplicate"))
    assert [r["canonical_url"] for r in out] == [DUMKA["canonical_url"]]
    st = conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id=7596").fetchone()
    assert st[0] == "duplicate_semantic" and st[1].startswith("dedup:ai_followup:duplicate_of=")


def test_different_verdict_keeps_standalone(tmp_path):
    conn = _db(tmp_path, [DUMKA, ATN])
    out, _ = _run(conn, [ATN, DUMKA], Judge("different"))
    assert len(out) == 2 and all("update_of" not in r for r in out)


def test_cache_hit_no_repeat_call(tmp_path):
    conn = _db(tmp_path, [DUMKA, ATN])
    j1 = Judge("update")
    _run(conn, [ATN, DUMKA], j1)
    assert len(j1.calls) == 1
    j2 = Judge("different")
    out, stats = _run(conn, [ATN, DUMKA], j2)
    assert j2.calls == [] and stats["ai_followup_cached"] == 1
    assert {r["canonical_url"]: r for r in out}[ATN["canonical_url"]]["update_of"] == DUMKA["canonical_url"]


def test_llm_error_falls_back(tmp_path):
    conn = _db(tmp_path, [DUMKA, ATN])
    out, stats = _run(conn, [ATN, DUMKA], Judge(error=RuntimeError("HTTP 500")))
    assert len(out) == 2 and all("update_of" not in r for r in out)
    assert stats["ai_followup_errors"] == 1
    assert conn.execute("SELECT COUNT(*) FROM ai_followup_cache").fetchone()[0] == 0


def test_missing_key_falls_back(tmp_path):
    conn = _db(tmp_path, [DUMKA, ATN])
    j = Judge("update")
    out, _ = _run(conn, [ATN, DUMKA], j, api_key="")
    assert j.calls == [] and len(out) == 2 and all("update_of" not in r for r in out)


def test_disabled_for_world_and_env(tmp_path, monkeypatch):
    assert not af.enabled({"region_id": "world"})
    assert af.enabled({"region_id": "lviv"})
    assert not af.enabled({"region_id": "kharkiv", "ai_followup": {"enabled": False}})
    monkeypatch.setenv("AI_FOLLOWUP", "0")
    assert not af.enabled({"region_id": "kharkiv"})
