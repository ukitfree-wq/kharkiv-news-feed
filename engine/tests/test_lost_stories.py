"""2026-12-16: stories lost to dedup / keyword / intake rules."""
import json
from datetime import datetime, timedelta, timezone

import yaml

from newsfeed import cross_dedup, volume_control as vc
from newsfeed.config import ROOT
from newsfeed.dedup import normalize_title
from newsfeed.keywords import compile_keywords, load_title_guards, load_title_keywords, title_match
from newsfeed.main import _desc_region_hit, _late_title_veto, intake_windows
from newsfeed.rss_fetch import _entry_description
from newsfeed.store import connect, insert_article


def _ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


def _add(conn, url, title, status, skip="", hours=5, dup_of=None, ever=0, length=600):
    rid = insert_article(conn, {
        "source_url": url, "canonical_url": url, "guid": url, "feed_id": "dumka",
        "title": title, "title_norm": normalize_title(title), "publisher": "dumka",
        "published_at": _ago(hours), "fetched_at": _ago(hours), "extraction_status": status,
        "skip_reason": skip, "dup_of": dup_of, "ever_published": ever,
        "content_text": "x" * length, "content_len": length, "images_json": "[]",
    })
    if ever:
        conn.execute("UPDATE articles SET ever_published = 1 WHERE id = ?", (rid,))
    return rid


def _status(conn, i):
    return conn.execute("SELECT extraction_status FROM articles WHERE id = ?", (i,)).fetchone()[0]


# 1. orphaned duplicates -------------------------------------------------------
def test_recap_not_exported_and_dropped_listed(tmp_path):
    conn = connect(tmp_path / "p.db")
    _add(conn, "u1", "Харківська область: оперативна інформація станом на 07:00 14 грудня 2026 року",
         "not_news", "not_news:operational_info", ever=1)
    _add(conn, "u2", "Оперативна інформація по Куп’янському району станом на 10:00 14 грудня", "ok", ever=1)
    held = _add(conn, "u3", "У Харкові відкрили виставку", "held_cap", "daily_cap:mid")
    ok = _add(conn, "u4", "У Харкові з палаючого будинку врятували дитину", "ok")
    out = tmp_path / "fp.json"
    cross_dedup.export_fingerprints(conn, out)
    p = json.loads(out.read_text())
    assert [i["id"] for i in p["items"]] == [ok]
    assert sorted(d["id"] for d in p["dropped"]) == [1, 2, held]  # recaps + never-published held
    assert all(d["recap"] for d in p["dropped"] if d["id"] != held)


def test_orphan_behind_dropped_recap_is_restored_once(tmp_path):
    prim = connect(tmp_path / "prim.db")
    recap = _add(prim, "p1", "Харківська область: оперативна інформація станом на 07:00 14 грудня 2026 року",
                 "not_news", "not_news:operational_info", ever=1)
    fpdir = tmp_path / "fp"
    fpdir.mkdir()
    cross_dedup.export_fingerprints(prim, fpdir / "kharkiv-primary.json")
    cfg = {"cross_dedup": {"peers": [{"name": "kharkiv-primary", "file": "fp/kharkiv-primary.json"}]}}

    conn = connect(tmp_path / "m.db")
    a = _add(conn, "a", "У Харкові з палаючого будинку врятували дитину – ДСНС", "duplicate_semantic",
             f"cross:duplicate_semantic:of=peer:kharkiv-primary:{recap};rule=combined", length=540)
    b = _add(conn, "b", "Пожежа у Слобідському районі Харкова: врятовано троє людей, зокрема дитина",
             "duplicate_semantic", f"duplicate_semantic:of={a};rule=strong_embedding", dup_of=a, length=438)
    c = _add(conn, "c", "У Харкові вогнеборці врятували дитину з пожежі", "duplicate_semantic",
             f"duplicate_semantic:of={a};rule=strong_embedding", dup_of=a, length=630)
    assert vc.restore_orphaned_duplicates(conn, cfg, tmp_path, datetime.now(timezone.utc)) == 1
    assert _status(conn, c) == "ok"
    assert _status(conn, a) != "ok" and _status(conn, b) != "ok"
    # second run: the story is out, nothing more is restored
    assert vc.restore_orphaned_duplicates(conn, cfg, tmp_path, datetime.now(timezone.utc)) == 0


def test_duplicates_of_published_story_never_restored(tmp_path):
    conn = connect(tmp_path / "m.db")
    root = _add(conn, "r", "Росіяни атакували Харків: є поранені", "not_news", "not_news:too_short", ever=1)
    d = _add(conn, "d", "Удар по Харкову: поранені люди", "duplicate_semantic",
             f"duplicate_semantic:of={root}", dup_of=root)
    held = _add(conn, "h", "У Харкові відкрили ковзанку", "held_cap", "daily_cap:mid")
    d2 = _add(conn, "d2", "Ковзанка відкрилася у Харкові", "duplicate_title", "duplicate_title", dup_of=held)
    assert vc.restore_orphaned_duplicates(conn, {}, tmp_path, datetime.now(timezone.utc)) == 0
    assert _status(conn, d) == "duplicate_semantic" and _status(conn, d2) == "duplicate_title"
    # canonical dropped and never published -> restored
    conn.execute("UPDATE articles SET ever_published = 0 WHERE id = ?", (root,))
    assert vc.restore_orphaned_duplicates(conn, {}, tmp_path, datetime.now(timezone.utc)) == 1
    assert _status(conn, d) == "ok"


# 2. late title-duplicate veto -------------------------------------------------
def _veto(a, ta, b, tb):
    return _late_title_veto({"title": a, "published_at": ta}, {"title": b, "published_at": tb},
                            normalize_title(a), normalize_title(b))


def test_lion_cubs_not_title_duplicate_of_old_evacuation():
    assert _veto("Із прифронтової Харківщини евакуювали трьох левенят", "2026-12-14 16:21:00",
                 "«Білі янголи» евакуювали трьох маломобільних жителів прифронтової громади Харківщини",
                 "2026-12-03 16:27:32")
    # same titles close in time stay duplicates
    assert not _veto("Із прифронтової Харківщини евакуювали трьох левенят", "2026-12-14 16:21:00",
                     "«Білі янголи» евакуювали трьох маломобільних жителів прифронтової громади Харківщини",
                     "2026-12-14 10:27:32")


def test_recurring_front_counts_stay_deduped():
    assert not _veto("Одну атаку за добу відбили ЗСУ на Південно-Слобожанському напрямку", "2026-12-10 00:00:00",
                     "На Південно-Слобожанському напрямку за добу Сили оборони відбили дві атаки росіян",
                     "2026-12-05 00:00:00")
    assert not _veto("Аварійні відключення світла запровадили на Харківщині – що відомо", "2026-12-10 00:00:00",
                     "На Харківщині діють аварійні відключення світла", "2026-12-02 00:00:00")


# 3. keyword filter ------------------------------------------------------------
def _kw():
    return compile_keywords(load_title_keywords(ROOT / "title_keywords.txt"),
                            guards=load_title_guards(ROOT / "title_guards.txt"))


def test_terekhov_titles_pass_region_keywords():
    kw = _kw()
    assert title_match("До держбюджету-2027 не закладена компенсація різниці в тарифах – Терехов", kw)


def test_rss_description_admits_region_story_without_storing_it():
    kw = _kw()
    title = "РФ скинула 4 КАБи на село, де залишилося 5 жителів"
    assert not title_match(title, kw)
    desc = _entry_description({"summary": "15 грудня о 12:40 російська авіація скинула 4 КАБи на "
                                         "прикордонне село Одноробівка <b>Золочівської</b> громади"})
    assert _desc_region_hit({"rss_description": desc}, kw)
    assert not _desc_region_hit({"rss_description": "Погода у Львові"}, kw)
    assert not _desc_region_hit({}, kw)


# 4. mobilisation priority -----------------------------------------------------
def test_mobilisation_news_is_high_others_stay_mid():
    for t in ["Скільки людей заброньовано на Харківщині: дані ТЦК",
              "Нові критерії броні на Харківщині вдарили навіть по постачальниках ОПК – Чумак",
              "У Богодухівському районі обговорили стан виконання мобілізаційних завдань"]:
        assert vc.priority_of(t) == "high", t
    for t in ["На Харківщині розчистили від снігу понад 1300 км доріг",
              "Вифлеємський вогонь миру прибув до Харкова"]:
        assert vc.priority_of(t) == "mid", t


# 5. 2day intake window --------------------------------------------------------
def test_2day_has_120_minute_intake_window():
    feeds = yaml.safe_load((ROOT / "feeds.yaml").read_text(encoding="utf-8"))
    feeds = feeds["feeds"] if isinstance(feeds, dict) else feeds
    windows = intake_windows(feeds, 30)
    assert windows.get("2day") == 120
    assert "dumka" not in windows
