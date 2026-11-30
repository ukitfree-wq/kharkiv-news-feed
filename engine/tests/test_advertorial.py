"""Paid / partner material (advertorials) stays out of the feed and out of dedup."""
import json

from bs4 import BeautifulSoup

from newsfeed.advertorial import ADVERTORIAL_STATUS, advertorial_reason, scan_ad_markers, text_score
from newsfeed.store import (
    connect,
    feed_candidates,
    insert_article,
    mark_ad_scan,
    recent_for_dedup,
    semantic_reference,
    unscanned_ad_rows,
)

DNEPR_URL = "https://dnepr.express/ua/post/plastichna-hirurgiya-v-dnipri-yak-obrati-kliniku-ta-likarya"

# Trimmed copy of the dnepr.express page (30.11.2026): nav "Реклама" link and a
# "Новини партнерів" teaser widget on every page; the story itself is in
# "Новини компаній" (article:section, breadcrumb, Категорії line).
NAV = """
<nav><ul class="navbar-nav">
 <li class="nav-item"><a class="nav-link" href="/ua/category/gizn-goroda">Місто</a></li>
 <li class="nav-item"><a class="nav-link" href="/ua/category/proischestvija">Події</a></li>
 <li class="nav-item"><a class="nav-link" href="/ua/reklama-uk">Реклама</a></li>
</ul></nav>
"""
WIDGET = """<h4 style="text-transform: uppercase">Новини партнерів</h4><div class="r100724"></div>"""

AD_BODY = """
<p>Пластична хірургія — це не примха, а усвідомлене рішення. <a href="https://onclinic.ua/dnipro/services/plastic-surgery?utm_source=statya&amp;utm_medium=p&amp;utm_campaign=dnepr_plast">ОН Клінік Дніпро</a> пропонує повний цикл пластичних операцій.</p>
<h2>Які пластичні операції проводять в <a href="https://onclinic.ua/dnipro/services/plastic-surgery?utm_source=statya&amp;utm_campaign=dnepr_plast">ОН Клінік Дніпро</a></h2>
<p>В ОН Клінік Дніпро блефаропластику проводить хірург-пластик. Вже через 10–14 днів пацієнт може повернутися до звичайного ритму життя.</p>
<h2>Чому обирають ОН Клінік Дніпро</h2>
<ul><li>Запис у день звернення — без черг і очікування тижнями</li></ul>
<h2>Запишіться на консультацію хірурга в ОН Клінік Дніпро</h2>
<p>З 1 листопада до 31 грудня діє спеціальна пропозиція: знижка 15% на три види естетичних операцій.</p>
"""


def _page(section: str, crumb_href: str, crumb_label: str, body: str, extra_head: str = "") -> str:
    return f"""<html><head>
<meta property="article:section" content="{section}"/>{extra_head}
</head><body>{NAV}
<ol class="breadcrumb"><li class="breadcrumb-item"><a href="https://dnepr.express/ua">Новини Дніпра</a></li>
<li class="breadcrumb-item"><a href="{crumb_href}">{crumb_label}</a></li>
<li class="breadcrumb-item active">Заголовок</li></ol>
<article><h1>Заголовок</h1><div class="post-content">{body}</div></article>
<p class="text-muted mb-0">Категорії: <a href="{crumb_href}">{crumb_label}</a></p>
{WIDGET}</body></html>"""


def _scan(html: str, url: str = DNEPR_URL):
    soup = BeautifulSoup(html, "lxml")
    return scan_ad_markers(soup, soup.select_one(".post-content"), url)


def _item(title: str, body: str, markers=None, url: str = DNEPR_URL):
    text = BeautifulSoup(body, "lxml").get_text("\n", strip=True)
    return {"title": title, "canonical_url": url, "content_text": text, "content_html": body, "ad_markers": markers or {}}


def test_dnepr_express_partner_section_is_strong():
    html = _page("Новини компаній укр.", "https://dnepr.express/ua/category/novosti-partnerov", "Новини компаній", AD_BODY)
    m = _scan(html)
    assert m["strong"], m
    reason = advertorial_reason(_item("Пластична хірургія в Дніпрі: як обрати клініку та лікаря", AD_BODY, m))
    assert reason.startswith("advertorial:")


def test_dnepr_express_ad_text_alone_scores_high():
    reason = advertorial_reason(_item("Пластична хірургія в Дніпрі: як обрати клініку та лікаря", AD_BODY))
    assert reason.startswith("advertorial:score=")


def test_news_page_with_ad_nav_and_partner_widget_is_kept():
    body = "<p>У Дніпрі вночі лунали вибухи. Пошкоджено багатоповерхівку, постраждала дитина.</p>"
    html = _page("Новини Дніпра", "https://dnepr.express/ua/category/proischestvija", "Події", body)
    m = _scan(html)
    assert m["strong"] == [] and m["weak"] == [], m
    assert advertorial_reason(_item("У Дніпрі вночі лунали вибухи", body, m)) == ""


def test_category_slug_without_label():
    body = "<p>Текст.</p>"
    html = _page("", "https://site.ua/category/partnerski-materialy/", "", body)
    assert _scan(html, "https://site.ua/news/123")["strong"]
    html = _page("", "https://site.ua/rubric/reklama-uk/", "", body)
    assert _scan(html, "https://site.ua/news/123")["strong"]
    html = _page("", "https://site.ua/category/spetsproekt/", "", body)
    assert _scan(html, "https://site.ua/news/123")["strong"]


def test_wordpress_post_class_and_rel_category():
    html = """<html><body><article class="post-77 post type-post category-na-pravah-reklamy"><div class="entry">
    <p>Текст</p></div></article></body></html>"""
    soup = BeautifulSoup(html, "lxml")
    assert scan_ad_markers(soup, soup.select_one(".entry"), "https://x.ua/2026/11/30/x/")["strong"]
    html = """<html><body><div class="entry"><p>Текст</p></div>
    <span class="cat-links"><a href="https://x.ua/category/news/" rel="category tag">PR</a></span></body></html>"""
    soup = BeautifulSoup(html, "lxml")
    assert scan_ad_markers(soup, soup.select_one(".entry"), "https://x.ua/2026/11/30/x/")["strong"]


def test_rel_sponsored_link_in_body():
    html = """<html><body><div class="entry"><p>Купуйте у <a rel="sponsored" href="https://shop.ua/">магазині</a>.</p></div></body></html>"""
    soup = BeautifulSoup(html, "lxml")
    assert "rel=sponsored" in scan_ad_markers(soup, soup.select_one(".entry"), "https://x.ua/n/1")["strong"]


def test_explicit_body_label():
    for label in ("На правах реклами", "Партнерський матеріал", "Матеріал опубліковано на правах реклами."):
        html = f"<html><body><div class='entry'><p>Текст новини про магазин.</p><p>{label}</p></div></body></html>"
        soup = BeautifulSoup(html, "lxml")
        assert scan_ad_markers(soup, soup.select_one(".entry"), "https://x.ua/n/1")["strong"], label


def test_bare_reklama_ad_slot_label_is_not_a_marker():
    html = """<html><body><div class='entry'><p>У Харкові відкрили новий укриттям-садок.</p>
    <div class="ad"><span>Реклама</span></div><p>Далі текст новини.</p></div></body></html>"""
    soup = BeautifulSoup(html, "lxml")
    assert scan_ad_markers(soup, soup.select_one(".entry"), "https://x.ua/n/1")["strong"] == []


def test_ad_directory_in_url_but_not_in_slug():
    assert _scan("<html><body><div class='post-content'><p>x</p></div></body></html>", "https://x.ua/promo/new-shop-opened")["strong"]
    # "partnery" in the article slug itself is a normal news headline.
    assert _scan("<html><body><div class='post-content'><p>x</p></div></body></html>",
                 "https://x.ua/news/mizhnarodni-partnery-peredaly-generatory")["strong"] == []


def test_press_release_rubric_is_only_weak():
    html = _page("Прес-релізи", "https://x.ua/category/press-releases/", "Прес-релізи", "<p>Поліція затримала крадія.</p>")
    m = _scan(html, "https://x.ua/news/1")
    assert m["strong"] == [] and m["weak"]
    assert advertorial_reason(_item("Поліція затримала крадія", "<p>Поліція затримала крадія.</p>", m, "https://x.ua/news/1")) == ""


def test_service_news_with_phone_and_signup_is_kept():
    body = """<p>У Дніпрі відкрили реєстрацію на допомогу для жінок-ВПО. Запишіться через ЦНАП
    або зателефонуйте за номером 056 123 45 67. Детальніше на сайті <a href="https://dniprorada.gov.ua/x?utm_source=fb">міськради</a>.</p>"""
    score, _ = text_score(_item("У Дніпрі відкрили реєстрацію на допомогу для жінок-ВПО", body))
    assert score < 4
    assert advertorial_reason(_item("У Дніпрі відкрили реєстрацію на допомогу для жінок-ВПО", body)) == ""


def test_how_to_titles_alone_are_kept():
    for t in ("Як обрати безпечне укриття під час тривоги", "Як отримати висновок ЛКК",
              "ТОП-5 подій тижня в Одесі", "Де купити ялинку в Харкові: адреси базарів"):
        assert advertorial_reason(_item(t, "<p>Поради від ДСНС та міської ради.</p>")) == "", t


def test_news_links_with_utm_are_kept():
    body = """<p>Як повідомляє <a href="https://www.ukrinform.ua/x?utm_source=sq">Укрінформ</a>, ракети...
    Раніше писав <a href="https://suspilne.media/y?utm_source=sq">Суспільне</a>.</p>"""
    assert advertorial_reason(_item("Понад 30 ракет випустила РФ по ХАЗу", body, url="https://sq.com.ua/ukr/novini/1")) == ""


def test_markers_given_as_json_string():
    assert advertorial_reason({"title": "x", "ad_markers": json.dumps({"strong": ["meta=реклама"]})})
    assert advertorial_reason({"title": "x", "ad_markers": "not json"}) == ""
    assert advertorial_reason({"title": "x"}) == ""


def _row(i: int, status: str = "ok", **kw):
    base = {
        "source_url": f"https://x.ua/{i}", "canonical_url": f"https://x.ua/{i}", "url_hash": f"h{i}",
        "title": f"Новина {i}", "title_norm": f"новина {i}", "title_hash": f"t{i}", "publisher": "X",
        "published_at": "2099-01-01T00:00:00+00:00", "fetched_at": "2099-01-01T00:00:00+00:00",
        "extraction_status": status, "lead_image": "https://x.ua/a.jpg", "images_json": '["https://x.ua/a.jpg"]',
        "content_len": 900, "content_text": "текст " * 150, "content_html": "<p>текст</p>",
    }
    base.update(kw)
    return base


def test_advertorial_rows_never_feed_or_dedup(tmp_path):
    conn = connect(tmp_path / "s.db")
    a = insert_article(conn, _row(1))
    insert_article(conn, _row(2, ADVERTORIAL_STATUS, skip_reason="advertorial:meta=реклама",
                              ad_json=json.dumps({"strong": ["meta=реклама"]})))
    conn.commit()
    titles = {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)}
    assert titles == {"Новина 1"}
    assert {r["title"] for r in recent_for_dedup(conn, 3650)} <= {"Новина 1"}
    ref, _ = semantic_reference(conn, lookback_hours=10**7, idf_days=3650)
    assert all(r["title"] != "Новина 2" for r in ref)
    # Late scan of a legacy feed row.
    assert [r["id"] for r in unscanned_ad_rows(conn, [a])] == [a]
    mark_ad_scan(conn, a, json.dumps({"strong": ["crumb=новини компаній"]}), "advertorial:crumb=новини компаній")
    conn.commit()
    assert feed_candidates(conn, 3650, 50, include_failed=True) == []
    assert unscanned_ad_rows(conn, [a]) == []


def test_clean_late_scan_keeps_row(tmp_path):
    conn = connect(tmp_path / "s.db")
    a = insert_article(conn, _row(1))
    mark_ad_scan(conn, a, json.dumps({"strong": [], "weak": []}), "")
    conn.commit()
    assert [r["id"] for r in feed_candidates(conn, 3650, 50, include_failed=True)] == [a]
    assert unscanned_ad_rows(conn, [a]) == []


def test_jsonld_section_alone_is_not_trusted():
    # slk.kh.ua stamps articleSection "Новини компаній" on every NewsArticle.
    ld = '<script type="application/ld+json">{"@type":"NewsArticle","articleSection":"Новини компаній"}</script>'
    html = f"""<html><head>{ld}</head><body>
    <ol class="breadcrumb"><li><a href="https://www.slk.kh.ua/news">Новини</a></li><li><a href="https://www.slk.kh.ua/news/suspilstvo">Суспільство</a></li></ol>
    <article><div class="post-content"><p>Росіяни повторно атакували Харків: загорілися два автомобілі.</p></div></article></body></html>"""
    url = "https://slk.kh.ua/news/suspilstvo/rosiyani-atakuvali.html"
    m = _scan(html, url)
    assert m["strong"] == [] and m["weak"], m
    assert advertorial_reason(_item("Росіяни повторно атакували Харків", "<p>Росіяни атакували.</p>", m, url)) == ""
    # The same site's real partner page has a visible breadcrumb / directory too.
    url = "https://www.slk.kh.ua/novini-kompanij/lizing-dla-fop.html"
    html = html.replace("https://www.slk.kh.ua/news/suspilstvo", "https://www.slk.kh.ua/novini-kompanij").replace("Суспільство", "Новини компаній")
    assert _scan(html, url)["strong"]


def test_teaser_category_links_of_other_stories_are_ignored():
    # odessa-life.od.ua: related-story teasers carry rel="category tag" links to the promo rubric.
    html = """<html><body><main>
    <article class="post-1086398 post category-news-uk"><header><span class="cat-links">
      <a href="https://odessa-life.od.ua/uk/category/news-uk" rel="category tag">Новини Одеси</a></span></header>
      <div class="entry-content"><p>В Одесі дорожчає проїзд у приміських маршрутках.</p></div></article>
    <div class="wpnbha"><article><div class="entry-wrapper"><div class="cat-links">
      <a href="https://odessa-life.od.ua/uk/category/article-uk/promo-uk" rel="category tag">Реклама / Новини партнерів</a></div>
      <h3><a href="https://odessa-life.od.ua/uk/article-uk/shampun">Як підібрати шампунь</a></h3></div></article></div>
    </main></body></html>"""
    soup = BeautifulSoup(html, "lxml")
    m = scan_ad_markers(soup, soup.select_one(".entry-content"), "https://odessa-life.od.ua/uk/news-uk/v-odesi-dorozhchaye")
    assert m["strong"] == [] and m["weak"] == [], m
    promo = html.replace("category-news-uk", "category-promo-uk")
    soup = BeautifulSoup(promo, "lxml")
    assert scan_ad_markers(soup, soup.select_one(".entry-content"), "https://odessa-life.od.ua/uk/article-uk/shampun")["strong"]
