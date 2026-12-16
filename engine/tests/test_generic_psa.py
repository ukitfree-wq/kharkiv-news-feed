"""Generic national PSAs in the official-channel feeds (16.12.2026): izyumrda/62504 was copied
without Telegram's "forwarded from" label, so the forward rule never checked it."""
from __future__ import annotations

import pytest

from newsfeed import generic_topics, primary_filter
from newsfeed.primary_filter import forward_skip_reason, generic_psa_reason
from newsfeed.telegram import parse_page

ICE_TITLE = "Тонкий лід — не місце для розваг!"
ICE_TEXT = "\n".join([
    ICE_TITLE,
    "Зима перетворює водойми на зону прихованого ризику: лід здається міцним, але часто не витримує ваги дитини.",
    "ДСНС України розповідає головні правила, які батьки мають проговорити з дітьми просто зараз, щоб зимові "
    "розваги не закінчились трагедією.",
    "Обов'язково поясніть дітям наступне:",
    "не виходь на лід - є ризик провалитися, особливо, коли лід тонкий;",
    "не грайся біля річок, ставків та озер;",
    "не ризикуй заради фото чи відео;",
    "не йди рятувати друга сам — клич дорослих і телефонуй 101!",
    "ПАМ!ЯТАЙТЕ: одна мить необережності на зимовій водоймі може коштувати життя!",
    "ℹ Більше правил — на національній вебплатформі «101: Простір безпеки для дітей, батьків та освітян»: "
    "https://bezpeka.dsns.gov.ua/",
    "За матеріалами ДСНС України",
])
MINE_TITLE = "Навіть після відбою повітряної тривоги небезпека може залишатися"
MINE_TEXT = "\n".join([
    MINE_TITLE + ". На звичному маршруті додому чи на роботу можна натрапити на залишки ракет або дронів. "
    "На перший погляд вони можуть здаватися звичайними шматками металу, але приховують серйозну загрозу",
    "У каруселі нагадуємо алгоритм, що допоможе правильно зреагувати у разі виявлення підозрілих предметів.",
    "Обговоріть ці правила з дітьми — нагадайте їм не підходити, не чіпати уламки та одразу повідомити про "
    "знахідку дорослих. Поширюйте допис.",
    "Дотримання простих правил допомагає зберегти життя та здоров’я під час війни",
])
RABIES_TITLE = "Безоплатний захист від сказу: Україна отримала близько 29 тисяч доз вакцини"
RABIES_TEXT = "\n".join([
    RABIES_TITLE + ".",
    "За фінансової підтримки Norad Україна отримала 28 992 дози антирабічної вакцини від Всесвітньої організації "
    "охорони здоров'я. Вакцини вже доставлені до закладів охорони здоров'я для забезпечення потреб регіонів.",
    "Що робити після укусу, царапини чи ослинення твариною",
    "Якщо тварина скуштувала чи поцарапала вас або її слина потрапила на пошкоджену шкіру чи слизові оболонки, "
    "дійте негайно.",
    "1 Промийте контакт. Тщательно промивайте рану проточною водою з милом щонайменше 15 хвилин.",
    "За матеріалами Міністерства охорони здоров'я України",
])


def _use(monkeypatch, region):
    monkeypatch.setenv("NEWSFEED_CONFIG", f"regions/{region}/config.yaml")
    primary_filter._PLACES_CACHE.clear()
    generic_topics._PLACES.clear()


@pytest.fixture
def kharkiv_primary(monkeypatch):
    _use(monkeypatch, "kharkiv-primary")
    yield
    primary_filter._PLACES_CACHE.clear()
    generic_topics._PLACES.clear()


def test_izyumrda_62504_is_generic_psa(kharkiv_primary):
    assert generic_psa_reason(ICE_TITLE, ICE_TEXT) == "not_news:generic_psa"
    # the identical forward 51008 was already dropped by the forward rule
    assert forward_skip_reason(ICE_TITLE, ICE_TEXT) == "forward:no_region_signal"


def test_mine_safety_and_rabies_explainers_dropped(kharkiv_primary):
    assert generic_psa_reason(MINE_TITLE, MINE_TEXT) == "not_news:generic_psa"
    assert generic_psa_reason(RABIES_TITLE, RABIES_TEXT) == "not_news:generic_psa"


def test_local_psa_kept(kharkiv_primary):
    local = ICE_TEXT + "\nРятувальники Ізюмського району провели бесіди у школах громади."
    assert generic_psa_reason(ICE_TITLE, local) == ""
    assert generic_psa_reason(ICE_TITLE, ICE_TEXT + "\nПро це нагадав начальник Харківської ОВА Олег Синєгубов.") == ""
    assert generic_psa_reason("Шановна громадо!", "Шановна громадо! Нагадуємо правила безпеки на льоду.") == ""


def test_incident_kept(kharkiv_primary):
    t = "Дитина провалилася під лід"
    text = t + "\nНа водоймі дитина провалилася під лід, її врятували перехожі. Нагадуємо правила безпеки на льоду."
    assert generic_psa_reason(t, text) == ""
    t2 = "Внаслідок ворожого удару виникла пожежа"
    assert generic_psa_reason(t2, t2 + ". Рятувальники нагадують правила безпеки.") == ""
    t3 = "Увага! Тимчасове припинення електропостачання"
    assert generic_psa_reason(t3, t3 + "\nНагадуємо про планові роботи.") == ""


def test_odesa_and_dnipro_primary(monkeypatch):
    for region in ("odesa-primary", "dnipro-primary"):
        _use(monkeypatch, region)
        assert generic_psa_reason(ICE_TITLE, ICE_TEXT) == "not_news:generic_psa"
    _use(monkeypatch, "odesa-primary")
    drunk = ("Протягом вихідних патрульні виявили 24 водіїв, які керували транспортними засобами з явними ознаками "
             "сп’яніння. На всіх порушників інспектори склали адміністративні протоколи.\n"
             "Закликаємо водіїв бути відповідальними та пам’ятати: не сідайте за кермо напідпитку.")
    assert generic_psa_reason(drunk.split(".")[0], drunk) == ""
    primary_filter._PLACES_CACHE.clear()
    generic_topics._PLACES.clear()


def test_not_applied_to_media_and_lviv_feeds(monkeypatch):
    for region in ("lviv", "kharkiv", "odesa", "dnipro"):
        cfg = "config.yaml" if region == "kharkiv" else f"regions/{region}/config.yaml"
        monkeypatch.setenv("NEWSFEED_CONFIG", cfg)
        primary_filter._PLACES_CACHE.clear()
        generic_topics._PLACES.clear()
        assert generic_psa_reason(ICE_TITLE, ICE_TEXT) == "", region
    primary_filter._PLACES_CACHE.clear()
    generic_topics._PLACES.clear()


def _msg(pid, text, forwarded=None, chan="izyumrda"):
    fw = ""
    if forwarded:
        fw = ('<div class="tgme_widget_message_forwarded_from accent_color">Forwarded from&nbsp;'
              f'<a class="tgme_widget_message_forwarded_from_name" href="https://t.me/{forwarded}">'
              '<span dir="auto">X</span></a></div>')
    body = text.replace("\n", "<br/>")
    return (f'<div class="tgme_widget_message js-widget_message" data-post="{chan}/{pid}">'
            f'<div class="tgme_widget_message_bubble">{fw}'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">{body}</div>'
            f'<div class="tgme_widget_message_footer"><span class="tgme_widget_message_meta">'
            f'<a class="tgme_widget_message_date" href="https://t.me/{chan}/{pid}">'
            f'<time datetime="2026-12-16T11:28:01+00:00">13:28</time></a></span></div></div></div>')


def test_parse_page_original_copy_and_forward(kharkiv_primary):
    feed = {"id": "tg-izium-rva", "type": "telegram", "channel": "izyumrda", "url": "https://t.me/s/izyumrda",
            "name": "Telegram-канал Ізюмської районної військової адміністрації"}
    page = "<html><body>" + _msg(62504, ICE_TEXT) + _msg(62505, ICE_TEXT, forwarded="dsns_telegram") + "</body></html>"
    orig, fwd = parse_page(page, feed)
    assert orig["primary_skip"] == "not_news:generic_psa"
    assert fwd["primary_skip"] == "forward:no_region_signal"
    local = ICE_TEXT + "\nРятувальники перевірили водойми Ізюмського району."
    [kept] = parse_page("<html><body>" + _msg(62506, local) + "</body></html>", feed)
    assert kept["primary_skip"] == ""
