"""Utility billing / customer-service posts (18.12.2026): khm_grmu/1867 is a payment reminder of
the Kharkiv city gas distribution company, not news."""
from __future__ import annotations

import pytest

from newsfeed.primary_filter import utility_billing_reason

PAY_TITLE = "У новий рік без боргів: подбайте про оплату розподілу газу вже сьогодні!"
PAY_TEXT = "\n".join([
    PAY_TITLE,
    "Наприкінці року завжди багато турбот: завершити важливі справи, підготуватися до свят, придбати подарунки.",
    "Нагадуємо, що оплачувати послугу з розподілу природного газу необхідно щомісяця до 20 числа.",
    "Своєчасна оплата допомагає уникнути накопичення заборгованості та додаткового фінансового навантаження.",
    "Кошти, які надходять від споживачів за розподіл газу, спрямовуються на утримання газорозподільних мереж Харкова.",
    "Сплатити за розподіл газу можна зручним для вас способом: через мобільний додаток «КУБ».",
])

DROP = [
    (PAY_TITLE, PAY_TEXT),
    ("Квитанція за розподіл газу доступна у смартфоні в будь-який час",
     "Паперову платіжку не обов'язково чекати у поштовій скриньці. Перевірити суму до сплати за розподіл газу."),
    ("Оплата за розподіл газу онлайн або офлайн", "Є різні способи оплати за розподіл газу."),
    ("#Газмережі Рахунок за розподіл газу можна завантажити онлайн", "Усе це можна зробити онлайн."),
    ("Сьогодні останній день, щоб передати показання газового лічильника!", ""),
    ("Випадково передали неправильні показання газового лічильника?", ""),
    ("Передати показання газового лічильника можна просто телефоном!", ""),
    ("Втратили доступ до особистого кабінету «Газмережі»Його можна в кілька кроків відновити", ""),
]

KEEP = [
    ("Фахівці Харківської міської філії «Газмережі» відремонтували підземний газопровід у Немишлянському районі Харкова",
     "Під час робіт ліквідували витоки газу."),
    ("932 виїзди на місця обстрілів: як харківські газовики відновлюють пошкоджені мережі",
     "З початку року наші бригади 932 рази виїжджали на місця обстрілів."),
    ("Увага! Планові роботи на газових мережах у Шевченківському районі Харкова",
     "На час робіт Харківська міська філія «Газмережі» тимчасово припинить газопостачання за адресами."),
    ("Чадний газ: небезпека, яку неможливо побачити чи відчути", "З настанням холодів у домівках харків'ян."),
    ("Через значні борги змушені обмежувати надання послуг",
     "Через накопичені борги ми змушені припиняти надання послуг боржникам."),
    ("У Дніпрі заборгованість перед «Теплонерго» перевищила 1,4 млрд грн: на підприємстві нагадують про важливість своєчасної оплати", ""),
    ("Комунальні платіжки з 1 січня: як перерахують доставку газу та які послуги подорожчають", ""),
    ("Дніпро чи не єдине місто в Україні, яке надає щомісячну допомогу на оплату комунальних послуг родинам чорнобильців", ""),
    ("Друзі, ви можете оформити пільгу на оплату комунальних послуг за фактичним місцем проживання", ""),
    ("А ви знали, який шлях проходить газовий лічильник під час повірки?", ""),
]


def _use(monkeypatch, region):
    monkeypatch.setenv("NEWSFEED_CONFIG", f"regions/{region}/config.yaml")


@pytest.mark.parametrize("title,text", DROP)
def test_billing_posts_dropped_in_primary_feeds(monkeypatch, title, text):
    for region in ("kharkiv-primary", "odesa-primary", "dnipro-primary"):
        _use(monkeypatch, region)
        assert utility_billing_reason(title, text) == "not_news:utility_billing", (region, title)


@pytest.mark.parametrize("title,text", KEEP)
def test_real_utility_news_kept(monkeypatch, title, text):
    _use(monkeypatch, "kharkiv-primary")
    assert utility_billing_reason(title, text) == ""


def test_not_applied_to_media_and_lviv_feeds(monkeypatch):
    for cfg in ("regions/odesa/config.yaml", "regions/dnipro/config.yaml", "regions/lviv/config.yaml"):
        monkeypatch.setenv("NEWSFEED_CONFIG", cfg)
        assert utility_billing_reason(PAY_TITLE, PAY_TEXT) == ""
    assert utility_billing_reason(PAY_TITLE, PAY_TEXT, "lviv") == ""
    assert utility_billing_reason(PAY_TITLE, PAY_TEXT, "world") == ""
    assert utility_billing_reason(PAY_TITLE, PAY_TEXT, "kharkiv") == ""


def test_stored_row_rechecked_by_backfill(monkeypatch):
    import sqlite3

    from newsfeed.primary_filter import backfill_primary_value

    _use(monkeypatch, "kharkiv-primary")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY, title TEXT, content_text TEXT, "
                 "content_html TEXT, extraction_status TEXT, skip_reason TEXT)")
    conn.execute("INSERT INTO articles VALUES (1, ?, ?, '', 'ok', '')", (PAY_TITLE, PAY_TEXT))
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles")]
    assert backfill_primary_value(conn, rows) == 1
    row = conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id = 1").fetchone()
    assert (row[0], row[1]) == ("not_news", "not_news:utility_billing")
