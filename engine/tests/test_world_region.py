"""National "Україна і світ" feed: config, new engine options, source metadata.

Every new option is opt-in; the region feeds (Kharkiv, Odesa, Dnipro, Lviv) must
render and filter exactly as before.
"""
from __future__ import annotations

import sqlite3
import xml.etree.ElementTree as ET

import feedparser
import pytest

from newsfeed.config import ROOT, load_config, load_feeds_file
from newsfeed.exclusions import TOO_SHORT_STATUS, compile_optional_re, excluded_by_rules, too_short_reason
from newsfeed.feed_write import SOURCES_NS, render_feed
from newsfeed.keywords import MatchAllKeywords, compile_keywords, near_misses, title_match
from newsfeed.rss_fetch import _collect
from newsfeed.sites import profile_for
from newsfeed.store import also_reported, connect, feed_candidates, insert_article, resolve_dup_root

WORLD = ROOT / "regions" / "world"
REGION_CONFIGS = ["config.yaml", "regions/odesa/config.yaml", "regions/dnipro/config.yaml", "regions/lviv/config.yaml"]


@pytest.fixture(scope="module")
def world():
    return load_config(WORLD / "config.yaml")


# ---------- config ----------

def test_world_config_basics(world):
    assert world["title_keyword_filter"] is False
    assert world["source_metadata"] is True
    assert world["max_age_minutes"] == 30
    assert world["feed_retention"]["max_items"] == 30
    assert world["window"]["ttl_minutes"] == 5
    assert world["paths"]["database"].endswith("data/world/state.db")
    assert world["paths"]["output_feed"].endswith("output/world/feed.xml")
    assert world["feed_self_link"].endswith("/world/news_feed.xml")
    assert world["min_article_chars"] >= 600
    assert world["dedup"]["semantic"]["enabled"] is True


def test_world_sources(world):
    ids = {f["id"] for f in world["feeds_enabled"]}
    assert {"ukrinform", "pravda", "liga", "rbc", "interfax", "unian", "nv", "bbc-ukrainian",
            "dw-ukrainian", "svoboda", "zn", "epravda"} <= ids
    assert not ids & {"censor", "president", "armyinform"}  # refused or unusable from GitHub runners
    urls = " ".join(f["url"] for f in world["feeds"])
    assert "suspilne" not in urls  # no consent
    for f in world["feeds"]:
        assert f["name"], f["id"]


@pytest.mark.parametrize("cfg", REGION_CONFIGS)
def test_region_feeds_keep_classic_behaviour(cfg):
    c = load_config(ROOT / cfg)
    assert c.get("title_keyword_filter", True) is not False
    assert not c.get("source_metadata")
    assert not c.get("title_exclude_re")
    assert not c.get("exclude_url_re")
    assert not c.get("min_article_chars")
    assert all("exclude_url_re" not in f for f in c["feeds"])


# ---------- title filter off ----------

def test_match_all_keywords():
    kw = MatchAllKeywords()
    assert title_match("Зеленський провів зустріч із Макроном", kw) == "*"
    assert title_match("Trump meets Merz", kw) == "*"
    assert title_match("", kw) is None
    assert title_match("   ", kw) is None
    assert near_misses("Будь-що", kw) == []


def test_regular_keywords_unchanged():
    kw = compile_keywords(["Харків"])
    assert title_match("У Харкові вибухи", kw) is None  # whole-word only, as before
    assert title_match("Харків: вибухи", kw) == "Харків"


# ---------- exclusions ----------

@pytest.mark.parametrize("title", [
    "Амосов — Геррі: прогноз букмекерів, де і коли дивитися бій",
    "Гороскоп на 5 грудня для всіх знаків",
    "Народний календар: що не можна робити 6 грудня",
    "Результати лотереї «Мегалот»: хто виграв джекпот",
    "Війна в Україні онлайн: 1015-й день",
    "Live: Росія атакує Київ",
    "Текстова трансляція матчу Динамо — Шахтар",
    "Карти таро на тиждень",
    "Іменини 4 грудня: в кого День ангела",
    "Масована атака на Київ (онлайн)",
    "Війна Росії проти України онлайн",
    "NAVI vs BB Team: де дивитися онлайн-трансляцію матчу",
    "Народні прикмети на 7 грудня",
    "Міжнародний день волонтера: привітання у прозі, віршах та листівках",
    "Все про 12 грудня: які церковні та міжнародні події святкуємо цього дня",
    "З Днем працівників статистики: найщиріші привітання своїми словами",
    "Яке церковне свято в Україні 12 грудня",
    "Церковне свято сьогодні: що не можна робити",
    "День ангела Варвари: як привітати",
    "Народний календар на 6 грудня",
])
def test_world_title_exclusions(world, title):
    rx = compile_optional_re(world["title_exclude_re"])
    assert excluded_by_rules(title, "", rx, None).startswith("title:")


@pytest.mark.parametrize("title", [
    "Зеленський анонсував нові далекобійні удари по Росії",
    "Україна приєдналася до Антикорупційної конвенції ОЕСР",
    "Ремонт старого мосту у Києві завершать навесні",
    "Онлайновий сервіс Дії отримав нову функцію",
    "Олівія Родріго виступить у Варшаві",
    "Збірна України з футболу зіграла внічию",
    # real news that only mentions online / lottery / live
    "\"Чорна п'ятниця\" 2026: українці збільшили онлайн-витрати майже у 2,5 раза",
    "На Житомирщині викрито адміністратора онлайн-спільноти",
    "У ЦПД попередили про можливий витік даних онлайн-сервісу для бронювання ліків",
    "Без купівлі лотерейного білета: українці зможуть брати участь у розіграшах за чеками",
    "Велика Британія розподілить 100 тисяч віз для молоді з ЄС через лотерею",
    "У США відклали страту військового, яку раніше планували транслювати наживо",
    "Банки назвали прикмети фішингових листів",
    "Live Nation оштрафували у США",
    "Зеленський привітав юдеїв із початком Хануки",
    "Трамп надіслав привітання Сі Цзіньпіну після переговорів",
    "Все про зустріч Зеленського і Трампа в Женеві",
    "РФ атакувала Київ у церковне свято: є загиблі",
    "Укрпошта випустила марки і листи до Святого Миколая",
])
def test_world_title_not_excluded(world, title):
    rx = compile_optional_re(world["title_exclude_re"])
    assert excluded_by_rules(title, "", rx, None) == ""


@pytest.mark.parametrize("url,hit", [
    ("https://news.liga.net/ua/politics/chronicle/rosiiany-vdaryly-live", True),
    ("https://www.unian.ua/war/viyna-v-ukrajini-live-1324.html", True),
    ("https://example.ua/news/onlayn-translyatsiya-1", True),
    ("https://www.pravda.com.ua/news/2026/12/04/8066136/", False),
    ("https://www.dw.com/uk/olive-oil/a-1", False),
])
def test_world_url_exclusions(world, url, hit):
    rx = compile_optional_re(world["exclude_url_re"])
    assert bool(excluded_by_rules("", url, None, rx)) is hit


def test_bad_regex_is_ignored():
    assert compile_optional_re("(unclosed") is None
    assert compile_optional_re("") is None


def test_too_short():
    assert too_short_reason({"content_text": "x" * 300, "images": ["a"]}, 700).startswith("too_short:")
    assert too_short_reason({"content_text": "x" * 800, "images": []}, 700) == ""
    assert too_short_reason({"content_text": "x" * 50, "images": ["a", "b", "c"]}, 700) == ""  # gallery
    assert too_short_reason({"content_text": "x" * 10, "images": []}, 0) == ""
    assert TOO_SHORT_STATUS == "too_short"


def test_per_feed_exclude_url_re(tmp_path):
    p = tmp_path / "feeds.yaml"
    p.write_text('feeds:\n  - id: nv\n    url: https://nv.ua/ukr/rss/all.xml\n    name: NV\n'
                 '    exclude_url_re: "/opinion/"\n  - id: plain\n    url: https://x.ua/rss\n', encoding="utf-8")
    feeds = load_feeds_file(p)
    assert feeds[0]["exclude_url_re"] == "/opinion/"
    assert "exclude_url_re" not in feeds[1]
    rss = """<?xml version="1.0"?><rss version="2.0"><channel><title>NV</title>
      <item><title>Колонка</title><link>https://nv.ua/ukr/opinion/a-1.html</link></item>
      <item><title>Новина</title><link>https://nv.ua/ukr/world/b-2.html</link></item>
    </channel></rss>"""
    items: list = []
    n = _collect(feedparser.parse(rss), feeds[0], feeds[0]["url"], items, set())
    assert n == 1 and items[0]["source_url"].endswith("b-2.html")
    items2: list = []
    assert _collect(feedparser.parse(rss), feeds[1], feeds[1]["url"], items2, set()) == 2


# ---------- site profiles ----------

def test_world_site_profiles():
    u = profile_for("https://www.unian.ua/war/x-13581327.html")
    assert u["name"] == "УНІАН" and "div.article div.article-text" in u["selectors"]
    r = profile_for("https://www.rbc.ua/rus/news/x-1796421692.html")
    assert r["name"] == "РБК-Україна" and r["selectors"][0] == "article.full div.txt"
    assert profile_for("https://rbc.ua/rus/news/x.html")["name"] == "РБК-Україна"


# ---------- dup_of + also reported + nfs:* ----------

def _row(conn, **kw):
    base = {"source_url": kw["url"], "canonical_url": kw["url"], "title": kw.get("title", "t"),
            "publisher": kw["pub"], "published_at": kw.get("at", "2026-12-04 21:00:00"),
            "extraction_status": kw.get("status", "ok"), "lead_image": "https://img.example/a.jpg",
            "images_json": '["https://img.example/a.jpg"]', "content_html": "<p>Текст новини.</p>",
            "content_text": "Текст новини.", "dup_of": kw.get("dup_of")}
    return insert_article(conn, base)


@pytest.fixture()
def db(tmp_path):
    conn = connect(tmp_path / "state.db")
    yield conn
    conn.close()


def test_dup_root_and_also_reported(db):
    a = _row(db, url="https://lb.ua/news/1.html", pub="LB.ua", at="2026-12-04 21:50:00")
    b = _row(db, url="https://interfax.com.ua/news/2.html", pub="Інтерфакс-Україна",
             status="duplicate_semantic", dup_of=a, at="2026-12-04 21:51:00")
    # a semantic reference chain: c matched b, which itself repeats a
    c = _row(db, url="https://rbc.ua/rus/news/3.html", pub="РБК-Україна", status="duplicate_title",
             dup_of=resolve_dup_root(db, b), at="2026-12-04 21:55:00")
    _row(db, url="https://lb.ua/news/1-copy.html", pub="LB.ua", status="duplicate_title", dup_of=a)  # same publisher
    _row(db, url="https://interfax.com.ua/news/2b.html", pub="Інтерфакс-Україна", status="duplicate_title", dup_of=a,
         at="2026-12-04 22:30:00")  # a later second copy from the same publisher
    assert resolve_dup_root(db, c) == a
    also = also_reported(db, [a])[a]
    assert [e["name"] for e in also] == ["Інтерфакс-Україна", "РБК-Україна"]
    assert also[0]["url"] == "https://interfax.com.ua/news/2.html"
    assert also_reported(db, []) == {}


def test_too_short_never_in_feed(db):
    _row(db, url="https://nv.ua/ukr/sport/1.html", pub="NV", status="too_short", at="2099-01-01 00:00:00")
    _row(db, url="https://lb.ua/news/9.html", pub="LB.ua", at="2099-01-01 00:00:00")
    rows = feed_candidates(db, max_age_days=3, max_items=30, include_failed=True)
    assert [r["publisher"] for r in rows] == ["LB.ua"]


def _rows(db):
    return [dict(r) for r in db.execute("SELECT * FROM articles WHERE extraction_status = 'ok'")]


def test_render_with_source_metadata(db):
    a = _row(db, url="https://lb.ua/news/1.html", pub="LB.ua", at="2026-12-04 21:50:00")
    _row(db, url="https://interfax.com.ua/news/2.html", pub="Інтерфакс-Україна",
         status="duplicate_semantic", dup_of=a, at="2026-12-04 21:51:00")
    xml = render_feed({"title": "T", "link": "L", "description": "D", "language": "uk"}, _rows(db),
                      source_meta=also_reported(db, [a]))
    root = ET.fromstring(xml)
    item = root.find("channel/item")
    src = item.find(f"{{{SOURCES_NS}}}source")
    assert src.get("name") == "LB.ua" and src.get("url") == "https://lb.ua/news/1.html"
    assert src.get("published") == "2026-12-04T21:50:00Z"
    also = item.findall(f"{{{SOURCES_NS}}}also")
    assert [(e.get("name"), e.get("url")) for e in also] == [("Інтерфакс-Україна", "https://interfax.com.ua/news/2.html")]
    assert not feedparser.parse(xml).bozo


def test_render_classic_feed_has_no_source_metadata(db):
    _row(db, url="https://lb.ua/news/1.html", pub="LB.ua")
    xml = render_feed({"title": "T", "link": "L", "description": "D", "language": "uk"}, _rows(db))
    assert "nfs:" not in xml and SOURCES_NS not in xml
    assert "<source url=" in xml  # the classic RSS <source> stays


def test_dup_of_column_migrates(tmp_path):
    p = tmp_path / "old.db"
    conn = connect(p)
    conn.execute("ALTER TABLE articles DROP COLUMN dup_of")  # a state.db from before this column
    conn.commit()
    conn.close()
    conn = connect(p)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(articles)")}
    assert "dup_of" in cols
    conn.close()


def test_backfill_exclusions(db):
    from newsfeed.exclusions import backfill_exclusions
    a = _row(db, url="https://tsn.ua/ukrayina/yake-cerkovne-svyato-1.html", pub="ТСН")
    db.execute("UPDATE articles SET title='Яке церковне свято в Україні 12 грудня' WHERE id=?", (a,))
    b = _row(db, url="https://lb.ua/news/2.html", pub="LB.ua")
    db.execute("UPDATE articles SET title='Україна приєдналася до конвенції ОЕСР' WHERE id=?", (b,))
    rx = compile_optional_re("яке (?:церковне )?свято")
    assert backfill_exclusions(db, None, None) == 0
    assert backfill_exclusions(db, rx, None) == 1
    st = dict(db.execute("SELECT id, extraction_status FROM articles WHERE id IN (?,?)", (a, b)).fetchall())
    assert st[a] == "filtered_keyword" and st[b] == "ok"
