"""An outlet's own quiz / subscription promo stays out of every regional feed."""

from newsfeed.advertorial import ADVERTORIAL_STATUS, advertorial_reason
from newsfeed.selfpromo import outlet_brands, selfpromo_reason
from newsfeed.store import apply_advertorial_rescan, connect, feed_candidates, insert_article

OL_URL = "https://odessa-life.od.ua/uk/article-uk/znayete-vse-pro-odesu-a-pro-odeske-zhyttya-perevirymo"
OL_TITLE = "Ви знаєте все про Одесу? А про «Одеське життя»? Перевіримо!"
# Stored body of the odessa-life.od.ua item (09.12.2026) as it reached the Odesa feed.
OL_HTML = """
<p><img alt="" src="https://odessa-life.od.ua/wp-content/uploads/2026/08/viktorina-img00.webp"/></p>
<div>
<h2>А чи добре ви знаєте саме «Одеське життя»?</h2>
<p>Наприклад, чи знаєте ви, коли вперше з’явилася газета з такою назвою, хто підказує нам теми для статей і чому ми продовжуємо випускати паперову газету навіть у часи інтернету?</p>
<p>Ми підготували вікторину з дев’яти запитань про «Одеське життя». До кожного запитання є три варіанти відповіді, але правильний лише один. Спробуйте перевірити себе!</p>
<div data-content-id="1"></div>
<h3>Дякуємо, що ви з «Одеським життям»!</h3>
<p>«Одеське життя» — це не лише друкована газета, а й сайт, YouTube-канал та сторінки в соціальних мережах. Підтримайте нас — передплатіть газету «Одеське життя» на 2027 рік! Дізнайтеся, <a href="https://odessa-life.od.ua/uk/article-uk/peredplata-na-gazetu-odeske-zhyttya-na-2026-rik-oformit-sobi-abo-yak-podarunok-blyzkym/?utm_medium=quiz_ol&amp;utm_campaign=viktorina-ol-2026">як передплатити газету «Одеське життя»</a>.</p>
</div>
"""
OL_TEXT = (
    "А чи добре ви знаєте саме «Одеське життя»? Наприклад, чи знаєте ви, коли вперше з’явилася газета з такою назвою? "
    "Ми підготували вікторину з дев’яти запитань про «Одеське життя». Спробуйте перевірити себе! "
    "Дякуємо, що ви з «Одеським життям»! «Одеське життя» — це не лише друкована газета, а й сайт, YouTube-канал. "
    "Підтримайте нас — передплатіть газету «Одеське життя» на 2027 рік!"
)


def _promo(**kw):
    item = dict(title=OL_TITLE, publisher="Одеське Життя", canonical_url=OL_URL,
                content_text=OL_TEXT, content_html=OL_HTML)
    item.update(kw)
    return item


def test_odessa_life_quiz_is_selfpromo():
    reason = advertorial_reason(_promo())
    assert reason.startswith("selfpromo:"), reason
    assert "outlet_in_title" in reason and "support_us" in reason


def test_title_only_quiz_naming_outlet_is_selfpromo():
    # No body (failed extraction): headline invitation + outlet name is enough.
    assert selfpromo_reason(_promo(content_text="", content_html=""))


def test_body_only_subscription_appeal_with_quiz_is_selfpromo():
    # Neutral headline, but a quiz plus a "support us / subscribe" call in the body.
    item = dict(title="Одеса: дев’ять запитань для читачів", publisher="Інтент",
                canonical_url="https://intent.press/news/x",
                content_text="Ми підготували вікторину. Підтримайте нас — передплатіть газету на 2027 рік!")
    assert selfpromo_reason(item)


def test_quiz_news_without_self_promotion_is_kept():
    item = dict(title="У Дніпрі провели вуличну акцію до Всесвітнього дня боротьби зі СНІДом",
                publisher="Наше Місто", canonical_url="https://nashemisto.dp.ua/x",
                content_text="Про це повідомляє «Наше місто». Під час заходу перехожі долучалися до інтерактивної вікторини.")
    assert selfpromo_reason(item) == ""
    item = dict(title="Шість команд, чотири тури та одна хвиля: як ветерани й студенти зустрілися у Кривому Розі",
                publisher="KRIVBASS.CITY", canonical_url="https://krivbass.city/x",
                content_text="Студенти підготували квіз для ветеранів. У квізі взяли участь шість команд.")
    assert selfpromo_reason(item) == ""


def test_educational_test_title_is_kept():
    item = dict(title="304 роки тому народився Григорій Сковорода. Що ми знаємо про філософа? Тест",
                publisher="Накипіло", canonical_url="https://nakypilo.ua/testy/x", content_text="")
    assert selfpromo_reason(item) == ""


def test_outlet_named_in_headline_without_quiz_is_kept():
    for title, pub, url in [
        ("Інтент підтвердив міжнародний сертифікат журналістської довіри", "Інтент", "https://intent.press/x"),
        ("Фотожурналістка Інтента показала 53 світлини життя Одеси на West Media Forum", "Інтент", "https://intent.press/y"),
        ("У 2027 році виконком Чорноморська витратить на рекламні послуги майже 700 тис. грн",
         "Чорноморська інформаційна служба", "https://chis-chernomorsk.com.ua/x"),
    ]:
        assert selfpromo_reason(dict(title=title, publisher=pub, canonical_url=url, content_text="")) == ""


def test_place_names_are_not_outlet_brands():
    assert outlet_brands("Чорноморська інформаційна служба", "https://chis-chernomorsk.com.ua/x") == {"chis-chernomorsk"}
    assert outlet_brands("Одеса News", "https://on.od.ua/x") == set()
    assert "одеське життя" in outlet_brands("Одеське Життя", OL_URL)


def _row(n, **kw):
    row = dict(
        source_url=f"https://example.com/{n}", google_url=None, guid=f"g{n}", feed_id="f",
        feed_url="https://example.com/feed", canonical_url=f"https://example.com/{n}", url_hash=f"h{n}",
        title=f"t{n}", title_norm=f"t{n}", title_hash=f"th{n}", publisher="", category="",
        published_at="2026-12-09 08:00:00", fetched_at="2026-12-09 08:05:00", extraction_status="ok",
        lead_image="https://example.com/i.jpg", images_json="[]", embeds_json="[]", minhash="",
        content_len=500, content_html="<p>x</p>", content_text="x" * 500, summary="", skip_reason="",
    )
    row.update(kw)
    return row


def test_rescan_removes_stored_selfpromo(tmp_path):
    conn = connect(tmp_path / "s.db")
    a = insert_article(conn, _row(1, title=OL_TITLE, publisher="Одеське Життя", source_url=OL_URL,
                                  canonical_url=OL_URL, content_text=OL_TEXT, content_html=OL_HTML,
                                  ad_json='{"strong": [], "weak": [], "categories": ["місто", "статті"]}'))
    b = insert_article(conn, _row(2, title="Одеські рятувальники визволили жінку з понівеченого автомобіля"))
    conn.commit()
    assert apply_advertorial_rescan(conn) == 1
    conn.commit()
    titles = {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)}
    assert titles == {"Одеські рятувальники визволили жінку з понівеченого автомобіля"}
    row = conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id = ?", (a,)).fetchone()
    assert row["extraction_status"] == ADVERTORIAL_STATUS
    assert row["skip_reason"].startswith("selfpromo:")
    assert conn.execute("SELECT extraction_status FROM articles WHERE id = ?", (b,)).fetchone()[0] == "ok"


def test_no_quiz_selfpromo_needs_outlet_name_and_two_calls():
    base = dict(title="«Одеське життя» — ваша газета", publisher="Одеське Життя", canonical_url=OL_URL,
                content_text="Дякуємо, що ви з нами! Підтримайте нас — передплатіть газету «Одеське життя» на 2027 рік.")
    assert selfpromo_reason(base).startswith("selfpromo:no_quiz;")
    # Outlet named only via «про "outlet"» in the body.
    body_named = dict(title="Передплата на 2027 рік", publisher="Інтент", canonical_url="https://intent.press/x",
                      content_text="Усе про «Інтент». Підтримайте нас і підписуйтесь на наш Telegram-канал.")
    assert selfpromo_reason(body_named).startswith("selfpromo:no_quiz;")
    # Only one self-promo call: kept.
    one = dict(base, content_text="Підтримайте нас — разом ми сильніші.")
    assert selfpromo_reason(one) == ""
    # Two calls but the outlet is not named: kept.
    unnamed = dict(base, title="Газета для всієї родини")
    assert selfpromo_reason(unnamed) == ""
