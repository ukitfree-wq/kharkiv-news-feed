"""External daily / weekly news digests (newsfeed/daily_digest.py, 20.12.2026)."""

import sqlite3

import pytest

from newsfeed import daily_digest as dd


POSITIVE = [
    # the real 20.12.2026 case: «Мій Харків» evening digest, 19:46 Kyiv
    "Харків 20 грудня : 12 постраждалих внаслідок російський ударі, Ізюм без тепла",
    "Харків 19 грудня : внаслідок удару постраждала 12-річна дівчинка, П’ятихатки без світла",
    "Харків 7 грудня : удар по Основ’янському району, двоє загиблих в Ізюмі",
    # the rewritten headline on 1svobodnyi.kh.ua
    "12 людей постраждали від удару по Харкову, центр Ізюма без тепла: події 20 грудня",
    # Objectiv running morning chronicle
    "Новини Харкова 20 грудня 2026 року – головне за день",
    "Новини Харкова 8 грудня 2026 року – головне за день",
    # other media digest formats
    "Головні новини Харківщини за 20 грудня",
    "Головні новини дня: Харків",
    "Удари по Одесі та умови перемир’я на свята: головні події на ранок 15 грудня",
    "Зеленський заявив, що Трамп не хоче перемоги України: головні події 9 грудня",
    "Підсумки дня в Одесі: обстріли, транспорт і світло",
    "Підсумки доби на Дніпропетровщині",
    "Дайджест дня: головне з Харкова",
    "Харків: дайджест",
    "Одеса за добу: що сталося в місті за день",
    "Що сталося в Харкові за добу",
    "Події дня у Дніпрі",
    "Обстрілів Харкова поменшало вчетверо: підсумки тижня",
    "Головне за тиждень у Кам’янському та області: світло, бюджет-2027, транспорт і зимові свята",
    "Тиждень у подіях. Грудень",
    "Головні події Кам‘янського за тиждень",
    "Одеса, 20 грудня: головне",
]

NEGATIVE = [
    # operational daily reports from sources
    "На Харківщині рятувальники за добу ліквідували 14 пожеж – ДСНС 20.12.2026",
    "Два бої на Харківщині та втрати ворога за добу – зведення Генштабу ЗСУ",
    "За добу війська РФ атакували Харків та 7 населені пункти області",
    "На Харківщині за добу внаслідок російських обстрілів постраждали 14 людей , зокрема 6 дітей – Синєгубов",
    "Шестеро дітей постраждали в Харкові внаслідок обстрілів за добу",
    # «підсумки» of something else
    "Підсумки засідання міськради Харкова: бюджет і тарифи",
    "У Харківській ОВА підбили підсумки Тижня доброчесності",
    "Підсумки тижня у Кам’янському: допомога ЗСУ, лікарні та освіта",
    "Брифінг голови Ради оборони міста Олександра Вілкула за підсумками 20 12 26 та тижня",
    # anniversaries / history
    "Події 2 травня 2014 року в Одесі: що відомо",
    "Події дня: у Харкові вшанували пам'ять жертв",
    "До роковин: події 2 травня 2014 року",
    # single stories
    "П’ятихатки без світла: у Харківобленерго пояснили, що сталося",
    "Одеса сьогодні, 20 грудня: «Бал-маскарад» в опері, ялинка в Міському саду і 44 пункти незламності",
    "Зміниться рух трамваїв у Харкові 21 грудня: подробиці",
    "Харків 20 грудня",
    "У Харкові 20 грудня відкрили підземну школу",
    "Офіс Генерального прокурора зібрав у щотижневому дайджесті окремі судові вироки",
    "12 людей, серед них п’ятеро дітей, постраждали від обстрілів Основ’янського району Харкова",
    "",
]


@pytest.mark.parametrize("title", POSITIVE)
def test_digest_titles_are_detected(title):
    assert dd.digest_rule(title), title


@pytest.mark.parametrize("title", NEGATIVE)
def test_regular_news_is_kept(title):
    assert dd.digest_rule(title) == "", title


def test_digest_tag_in_body():
    html = '<div><a href="https://mykharkov.info/tag/dajdzhest">#дайджест</a></div>'
    assert dd.digest_rule("Вечір у Харкові", html) == "tag_digest"
    assert dd.digest_rule("Вечір у Харкові", '<a href="https://x.ua/tag/harkiv">#харків</a>') == ""


def test_own_chronicle_is_exempt():
    url = "https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/chronicle/2026-12-20"
    assert dd.digest_rule("Головне за день у Харкові 20 грудня: вода у Златополі, тепло в Ізюмі", "", url) == ""
    url = "https://ukitfree-wq.github.io/kharkiv-news-feed/dnipro-primary/chronicle/2026-12-20"
    assert dd.digest_rule("Головне за день у Дніпрі 20 грудня: обстріли Нікополя", "", url) == ""


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE articles (id INTEGER PRIMARY KEY, title TEXT, source_url TEXT, canonical_url TEXT,"
        " content_html TEXT, extraction_status TEXT, skip_reason TEXT)"
    )
    rows = [
        (1, "Харків 20 грудня : 12 постраждалих внаслідок російський ударі, Ізюм без тепла",
         "https://mykharkov.info/news/harkiv-20-grudnya-12-postrazhdalyh-75274.html", "ok"),
        (2, "Новини Харкова 20 грудня 2026 року – головне за день",
         "https://www.objectiv.tv/uk/objectively/2026/12/20/novini-harkova-20-grudnya-2026-roku-golovne-za-den/", "ok"),
        (3, "На Харківщині рятувальники за добу ліквідували 14 пожеж – ДСНС 20.12.2026",
         "https://infocity.kharkiv.ua/x", "ok"),
        (4, "Головне за день у Харкові 20 грудня: вода у Златополі",
         "https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/chronicle/2026-12-20", "ok"),
    ]
    for i, t, u, st in rows:
        conn.execute("INSERT INTO articles VALUES (?,?,?,?,?,?,?)", (i, t, u, u, "", st, ""))
    conn.commit()
    return conn


def _statuses(conn):
    return {r["id"]: (r["extraction_status"], r["skip_reason"]) for r in conn.execute("SELECT * FROM articles")}


def test_backfill_purges_stored_digests_only(monkeypatch):
    monkeypatch.delenv("NEWSFEED_CONFIG", raising=False)
    conn = _db()
    rows = conn.execute("SELECT * FROM articles").fetchall()
    assert dd.backfill_external_digests(conn, rows, "kharkiv") == 2
    st = _statuses(conn)
    assert st[1] == ("not_news", dd.REASON)
    assert st[2] == ("not_news", dd.REASON)
    assert st[3][0] == "ok"
    assert st[4][0] == "ok"


def test_backfill_skips_synthetic_rows(monkeypatch):
    monkeypatch.delenv("NEWSFEED_CONFIG", raising=False)
    conn = _db()
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles WHERE id = 4")]
    rows[0]["synthetic"] = True
    rows[0]["source_url"] = rows[0]["canonical_url"] = ""
    assert dd.backfill_external_digests(conn, rows, "kharkiv-primary") == 0


@pytest.mark.parametrize("region", ["lviv", "world"])
def test_backfill_exempt_regions(monkeypatch, region):
    monkeypatch.delenv("NEWSFEED_CONFIG", raising=False)
    conn = _db()
    rows = conn.execute("SELECT * FROM articles").fetchall()
    assert dd.backfill_external_digests(conn, rows, region) == 0
    assert all(v[0] == "ok" for v in _statuses(conn).values())


ENABLED = ["kharkiv", "kharkiv-primary", "odesa", "odesa-primary", "dnipro", "dnipro-primary"]


@pytest.mark.parametrize("region", ENABLED)
def test_backfill_enabled_regions(monkeypatch, region):
    monkeypatch.delenv("NEWSFEED_CONFIG", raising=False)
    conn = _db()
    rows = conn.execute("SELECT * FROM articles").fetchall()
    assert dd.backfill_external_digests(conn, rows, region) == 2
