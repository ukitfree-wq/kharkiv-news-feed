"""Paid / partner material (advertorials) stays out of the feed and out of dedup."""
import json

from bs4 import BeautifulSoup

from newsfeed.advertorial import ADVERTORIAL_STATUS, advertorial_reason, scan_ad_markers, text_score
from newsfeed.store import (
    apply_advertorial_rescan,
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


# Trimmed copy of nashemisto.dp.ua (03.12.2026): no ad rubric, no "на правах
# реклами" label; three links to the shop and a company-profile write-up.
FLOWER_TITLE = "Перша в Дніпрі кур’єрська доставка квітів: Flower Market заснований у 2008 році"
FLOWER_BODY = """
<p>У 2008 році, коли більшість мешканців Дніпра купували квіти виключно в уличних кіосках або стаціонарних магазинах, з’явився сервіс, що назавжди змінив звички цілого міста. <a href="https://uk.flower-market.dp.ua/">Flower Market</a> став першою в Дніпрі професійною службою кур’єрської доставки квітів — і відтоді утримує позиції лідера ринку вже 18 років поспіль, доводячи кожним замовленням: бути першим — означає бути найкращим.</p>
<p>Компанія першою запропонувала мешканцям міста можливість замовити свіжий букет онлайн і отримати його в день замовлення — без черг, без поїздок через усе місто.</p>
<p>Сьогодні онлайн-каталог Flower Market налічує близько 2000 позицій. Троянди, тюльпани та півонії доступні для замовлення з доставкою в будь-яку точку міста.</p>
<p>Кур’єри працюють щодня й приймають замовлення <a href="https://uk.flower-market.dp.ua/">цілодобова доставка квітів Дніпро</a>.</p>
<p>Оформити замовлення тепер можна за кілька кліків на сайті та обрати <a href="https://uk.flower-market.dp.ua/троянди_дніпро">троянди у Дніпрі</a>.</p>
"""
FLOWER_URL = "https://nashemisto.dp.ua/2026/12/03/persha-v-dnipri-kur-ierska-dostavka-kvitiv-flower-market-zasnovanyi-u-2008-rotsi"
FLOWER_PAGE = """<html><head><title>Flower Market</title></head><body>
<nav><a href="/reklama">Реклама</a></nav>
<ol class="breadcrumb"><li><a href="https://nashemisto.dp.ua/">Главная страница</a></li>
<li><a href="https://nashemisto.dp.ua/category/novini-dnipra/">Новини Дніпра</a></li></ol>
<article class="post-1168305 post type-post category-novini-dnipra tag-ukrnet-3">
<h1>Перша в Дніпрі кур’єрська доставка квітів: Flower Market заснований у 2008 році</h1>
<div class="entry-content">""" + FLOWER_BODY + """
<p><a href="https://nashemisto.dp.ua/category/novini-dnipra/" rel="category tag">Новини Дніпра</a></p>
</div></article></body></html>"""


def test_nashemisto_flower_market_has_no_page_markers():
    soup = BeautifulSoup(FLOWER_PAGE, "lxml")
    m = scan_ad_markers(soup, soup.select_one(".entry-content"), FLOWER_URL)
    assert m["strong"] == [] and m["weak"] == [], m
    # Site-wide "Реклама" nav must not become a marker, same as dnepr.express.


def test_nashemisto_flower_market_text_is_advertorial():
    reason = advertorial_reason(_item(FLOWER_TITLE, FLOWER_BODY, url=FLOWER_URL))
    assert reason.startswith("advertorial:score="), reason
    assert "title=founded" in reason and "title=brand" in reason, reason
    assert "links=" in reason and "cta=" in reason, reason


def test_company_profile_without_shop_links_is_still_caught():
    # Same write-up if the newsroom drops the shop anchors.
    body = """<p>Flower Market став першою в Дніпрі службою доставки квітів і утримує позиції
    лідера ринку вже 18 років поспіль. Можна замовити свіжий букет онлайн, без черг.
    Онлайн-каталог налічує близько 2000 позицій. Оформити замовлення можна за кілька кліків на сайті.</p>"""
    reason = advertorial_reason(_item(FLOWER_TITLE, body, url=FLOWER_URL))
    assert reason.startswith("advertorial:score="), reason


def test_founding_year_war_news_is_kept():
    title = "Завод, заснований у 1932 році, знову під обстрілом"
    body = """<p>Уночі російські війська вдарили по території заводу, заснованого у 1932 році.
    Працюють поліція та ДСНС, постраждалих немає. Про це повідомила міська рада.</p>"""
    score, notes = text_score(_item(title, body, url="https://nashemisto.dp.ua/2026/12/03/zavod"))
    assert score < 4, (score, notes)
    assert advertorial_reason(_item(title, body, url="https://nashemisto.dp.ua/2026/12/03/zavod")) == ""


def test_order_via_cnap_is_kept():
    body = """<p>У Дніпрі мешканці можуть замовити дрова через ЦНАП. Запишіться або
    зателефонуйте за номером 056 123 45 67. Детальніше на сайті
    <a href="https://dniprorada.gov.ua/wood?utm_source=fb">міськради</a>.</p>"""
    score, notes = text_score(_item("У Дніпрі можна замовити дрова через ЦНАП", body))
    assert score < 4, (score, notes)
    assert advertorial_reason(_item("У Дніпрі можна замовити дрова через ЦНАП", body)) == ""


def test_latin_brand_in_news_title_is_kept():
    for title, body in (
        ("McDonald's закрив ресторан у Харкові через обстріл",
         "<p>Мережа призупинила роботу закладу після нічного удару. Поліція працює на місці.</p>"),
        ("НБУ випустив нові 10 грн: що змінилося в дизайні",
         "<p>Національний банк показав оновлену банкноту. Серійний номер і захисні елементи збережено.</p>"),
        ("АТБ відкриває новий магазин на Лівому березі",
         "<p>Про це повідомила пресслужба мережі. Відкриття заплановане на наступний тиждень.</p>"),
        ("NASA показала нові знімки Землі з МКС",
         "<p>На фото — циклон над Атлантикою. Знімки опублікували в офіційному акаунті агентства.</p>"),
    ):
        assert advertorial_reason(_item(title, body, url="https://news.ua/n/1")) == "", title


def test_utility_discount_news_is_kept():
    body = "<p>У Дніпрі діє знижка 50% на проїзд для пенсіонерів. Картку можна оформити в ЦНАП.</p>"
    assert advertorial_reason(_item("У Дніпрі діє знижка 50% на проїзд для пенсіонерів", body)) == ""


def test_price_and_discount_density_with_phones_is_advertorial():
    body = """<p>Запишіться на консультацію сьогодні. Знижка 15% за промокодом SPRING.
    Ціна від 2500 грн. Телефонуйте за номером 056 123 45 67 або 067 111 22 33.</p>"""
    reason = advertorial_reason(_item("Весняна пропозиція від клініки", body))
    assert reason.startswith("advertorial:score="), reason


def test_rescan_drops_already_stored_stealth_advertorial(tmp_path):
    conn = connect(tmp_path / "s.db")
    # Previously scanned as clean (empty markers), already in the feed.
    a = insert_article(conn, _row(
        1,
        title=FLOWER_TITLE,
        title_norm="перша в дніпрі",
        content_text=BeautifulSoup(FLOWER_BODY, "lxml").get_text("\n", strip=True),
        content_html=FLOWER_BODY,
        ad_json='{"strong": [], "weak": [], "categories": ["новини дніпра"]}',
        canonical_url=FLOWER_URL,
        source_url=FLOWER_URL,
    ))
    b = insert_article(conn, _row(2, title="У Дніпрі вночі лунали вибухи"))
    conn.commit()
    assert {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)} == {
        FLOWER_TITLE, "У Дніпрі вночі лунали вибухи",
    }
    assert apply_advertorial_rescan(conn) == 1
    conn.commit()
    titles = {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)}
    assert titles == {"У Дніпрі вночі лунали вибухи"}
    row = conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id = ?", (a,)).fetchone()
    assert row["extraction_status"] == ADVERTORIAL_STATUS
    assert row["skip_reason"].startswith("advertorial:score=")
    # The ordinary news row is untouched.
    assert conn.execute("SELECT extraction_status FROM articles WHERE id = ?", (b,)).fetchone()[0] == "ok"



# Trimmed copy of nashemisto.dp.ua (03.12.2026): a commercial lab catalogue
# sitting in "Новини Дніпра" / "Новини здоров'я Дніпра", no ad label, no shop
# links. The rewritten WordPress title was "підготовка та вартість процедури".
LAB_TITLE = "Аналіз на тестостерон у Дніпрі: як підготуватися й скільки це коштує"
LAB_TITLE_ALT = "Аналіз на тестостерон у Дніпрі: підготовка та вартість процедури"
LAB_URL = "https://nashemisto.dp.ua/2026/12/03/analiz-na-testosteron-u-dnipri-iak-pidhotuvatysia-i-skilky-tse-koshtuie"
LAB_BODY = """
<p>Набір ваги без видимих причин, постійна сонливість і перепади настрою можуть бути сигналами проблем із гормональним фоном. Рівень тестостерону визначають за аналізом крові. Скільки коштує таке дослідження й де його можна пройти у Дніпрі, з’ясували журналісти видання «Наше місто».</p>
<h2>Biotek</h2>
<p>Лабораторна мережа, у прайсі якої окремо вказаний тестостерон загальний.</p>
<p>Аналіз: тестостерон загальний — 320 грн.</p>
<p>Адреса: Дніпро, пр. Лесі Українки, 77 (вхід із вул. Робочої, 1).</p>
<p>Телефон: 0 800 33 22 03.</p>
<p>Графік: пн–пт 08:00–15:00; сб 09:00–11:00.</p>
<h2>CentroLab</h2>
<p>Лабораторія пропонує як загальний, так і вільний тестостерон.</p>
<p>Аналіз: тестостерон загальний — 360 грн; тестостерон вільний — 460 грн.</p>
<p>Адреса: Дніпро, вул. Святослава Хороброго, 38.</p>
<p>Телефон: 0 800 302 200.</p>
<h2>Діасервіс</h2>
<p>Мережа лабораторій, де можна здати не лише загальний тестостерон, а й розрахункові фракції.</p>
<p>Аналіз: тестостерон загальний — 350 грн; тестостерон вільний — 450 грн; комплекс фракцій тестостерону — 800 грн.</p>
<p>Адреса: Дніпро, вул. Панікахи, 15.</p>
<p>Телефон: 093 111 03 03.</p>
<h2>IQlab</h2>
<p>Медична лабораторія, яка працює і в Дніпрі.</p>
<p>Аналіз: тестостерон загальний — від 288 грн.</p>
<p>Адреса: Дніпро, пр. Героїв, 22А (головний офіс).</p>
<p>Телефон: +38 067 880 25 11.</p>
<p>Графік: пн–пт 07:00–16:00; сб 08:00–14:00.</p>
<p>Щоб результат був точним, кров найкраще здавати зранку. Розшифровувати результат слід разом із ендокринологом.</p>
"""
LAB_PAGE = """<html><head><title>Де здати аналіз на тестостерон у Дніпрі 2026 - Наше Місто</title></head><body>
<nav><a href="/reklama">Реклама</a></nav>
<ol class="breadcrumb"><li><a href="https://nashemisto.dp.ua/">Главная страница</a></li>
<li><a href="https://nashemisto.dp.ua/category/novini-dnipra/">Новини Дніпра</a></li></ol>
<article class="post-1167934 post type-post category-novini-dnipra category-novini-zdorov-ja-dnipra">
<h1>Аналіз на тестостерон у Дніпрі: як підготуватися й скільки це коштує</h1>
<div class="entry-content">""" + LAB_BODY + """
<p><a href="https://nashemisto.dp.ua/category/novini-dnipra/" rel="category tag">Новини Дніпра</a>
<a href="https://nashemisto.dp.ua/category/novini-dnipra/novini-zdorov-ja-dnipra/" rel="category tag">Новини здоров'я Дніпра</a></p>
</div></article></body></html>"""


def test_nashemisto_lab_catalogue_has_no_page_markers():
    soup = BeautifulSoup(LAB_PAGE, "lxml")
    m = scan_ad_markers(soup, soup.select_one(".entry-content"), LAB_URL)
    assert m["strong"] == [] and m["weak"] == [], m


def test_nashemisto_testosterone_lab_catalogue_is_advertorial():
    reason = advertorial_reason(_item(LAB_TITLE, LAB_BODY, url=LAB_URL))
    assert reason.startswith("advertorial:score="), reason
    assert "catalog=" in reason, reason
    assert "title=guide" in reason, reason


def test_lab_catalogue_alt_cost_title_is_advertorial():
    reason = advertorial_reason(_item(LAB_TITLE_ALT, LAB_BODY, url=LAB_URL))
    assert reason.startswith("advertorial:score="), reason
    assert "title=guide" in reason and "catalog=" in reason, reason


def test_ministry_of_health_news_is_kept():
    title = "МОЗ оновив протокол лікування гіпотиреозу"
    body = """<p>Міністерство охорони здоров’я затвердило новий протокол. У державних
    лікарнях аналізи на гормони залишаються безоплатними за направленням лікаря.
    Про це повідомила пресслужба МОЗ.</p>"""
    score, notes = text_score(_item(title, body, url="https://nashemisto.dp.ua/2026/12/03/moz-protokol"))
    assert score < 4, (score, notes)
    assert advertorial_reason(_item(title, body, url="https://nashemisto.dp.ua/2026/12/03/moz-protokol")) == ""


def test_city_hospital_health_news_is_kept():
    title = "У міській лікарні №4 у Дніпрі відкрили нове ендокринологічне відділення"
    body = """<p>У комунальній установі «Міська лікарня №4» запрацювало нове відділення.
    Пацієнтів прийматимуть за направленням сімейного лікаря. Про це повідомив
    департамент охорони здоров’я Дніпровської міської ради. Телефон реєстратури
    лікарні — 056 732 11 00.</p>"""
    score, notes = text_score(_item(title, body, url="https://nashemisto.dp.ua/2026/12/03/likarnia-4"))
    assert score < 4, (score, notes)
    assert advertorial_reason(_item(title, body, url="https://nashemisto.dp.ua/2026/12/03/likarnia-4")) == ""


def test_rescan_drops_already_stored_lab_catalogue(tmp_path):
    conn = connect(tmp_path / "s.db")
    a = insert_article(conn, _row(
        1,
        title=LAB_TITLE,
        title_norm="аналіз на тестостерон",
        content_text=BeautifulSoup(LAB_BODY, "lxml").get_text("\n", strip=True),
        content_html=LAB_BODY,
        ad_json='{"strong": [], "weak": [], "categories": ["новини дніпра"]}',
        canonical_url=LAB_URL,
        source_url=LAB_URL,
    ))
    b = insert_article(conn, _row(2, title="МОЗ оновив протокол лікування гіпотиреозу"))
    conn.commit()
    assert {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)} == {
        LAB_TITLE, "МОЗ оновив протокол лікування гіпотиреозу",
    }
    assert apply_advertorial_rescan(conn) == 1
    conn.commit()
    titles = {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)}
    assert titles == {"МОЗ оновив протокол лікування гіпотиреозу"}
    row = conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id = ?", (a,)).fetchone()
    assert row["extraction_status"] == ADVERTORIAL_STATUS
    assert row["skip_reason"].startswith("advertorial:score=")
    assert conn.execute("SELECT extraction_status FROM articles WHERE id = ?", (b,)).fetchone()[0] == "ok"
