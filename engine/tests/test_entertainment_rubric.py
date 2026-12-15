"""Entertainment rubrics («Пісня неділі на «Одеса News» …») are not news."""
from __future__ import annotations

import pytest

from newsfeed import generic_topics as g

RUBRIC = "not_news:entertainment_rubric"

BLOCKED = [
    "Пісня неділі на «Одеса News»: Катерина Бужинська, «Оберіг для синів»",
    "Пісня тижня на «Одеса News»: Nogu Sveló!, «Our Young Funny Voices»",
    "Пісня неділі на «Одеса News» з осінньої Одеси: Ziferblat і Klavdia Petrivna, «По знайомим»",
    "Пісня неділі на Одеса News: Макс Барських, «Кольє»",
    "Недільна пісня в Odessa News: Марія Бурмака, «Лікарі,лікарі»",
    "Пісня дня: Океан Ельзи",
    "Песня недели на радио",
    "Кліп дня — новий кліп гурту",
    "Музична рубрика: прем'єри тижня",
    "«Пісня неділі»",
    "Song of the week: X",
]

KEPT = [
    "Пісня дня Перемоги прозвучала на площі в Одесі",
    "Пісні дня народження заспівали ветерану в Одесі",
    "Пісня неділі стала хітом серед одеситів",
    "Одеський оперний театр запрошує на «Бал-маскарад»",
    "Співачка з Одеси презентувала пісню тижня",
    "«Тузлівські лимани: війна та мир» (вип. 196-й): недоспівана пісня співочих дроздів",
    "Телепроект «МайстерШеф. Професіонали»: одесити у шістці найкращих",
    "Одеський Міжнародний культурний центр UNION запрошує послухати різдвяні хіти",
    "У харківському метро відбувся святковий концерт дитячих творчих колективів",
    "У Львові розпочався 26-й міжнародний фестиваль сучасної імпровізаційної музики Jazz Bez",
]


@pytest.mark.parametrize("title", BLOCKED)
def test_rubric_titles_blocked(title):
    assert g.entertainment_rubric_reason(title) == RUBRIC


@pytest.mark.parametrize("title", KEPT)
def test_cultural_news_kept(title):
    assert g.entertainment_rubric_reason(title) == ""


def test_rubric_url_slug_blocked():
    url = ("https://on.od.ua/uk/2026/12/13/pesnya-voskresenya-na-odessa-news-katerina-"
           "buzhinskaya-oberig-dlya-siniv-2-343004")
    assert g.entertainment_rubric_reason("Катерина Бужинська презентувала нову композицію", url) == RUBRIC
    assert g.entertainment_rubric_reason("Щось", "https://on.od.ua/uk/2026/12/06/pesnya-nedeli-na-odessa-news-x/") == RUBRIC
    assert g.entertainment_rubric_reason("Концерт", "https://on.od.ua/uk/2026/12/12/odesskij-opernyj-teatr-p/") == ""


def test_backfill_marks_stored_rubric_row():
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY, title TEXT, content_text TEXT, "
                 "source_url TEXT, canonical_url TEXT, extraction_status TEXT, skip_reason TEXT)")
    conn.execute("INSERT INTO articles VALUES (1, ?, 'текст', ?, ?, 'ok', NULL)",
                 (BLOCKED[0], "https://on.od.ua/uk/2026/12/13/pesnya-voskresenya-na-odessa-news-x/",
                  "https://on.od.ua/uk/2026/12/13/pesnya-voskresenya-na-odessa-news-x/"))
    conn.execute("INSERT INTO articles VALUES (2, ?, 'текст', ?, ?, 'ok', NULL)",
                 (KEPT[3], "https://on.od.ua/uk/2026/12/12/opera/", "https://on.od.ua/uk/2026/12/12/opera/"))
    rows = conn.execute("SELECT * FROM articles").fetchall()
    assert g.backfill_generic_topics(conn, rows) == 1
    st = dict(conn.execute("SELECT id, extraction_status FROM articles").fetchall())
    assert st == {1: "not_news", 2: "ok"}
