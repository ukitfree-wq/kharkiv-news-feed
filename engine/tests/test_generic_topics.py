"""Generic, non-local topics (fraud / cyber-fraud warnings, safety reminders, national how-to)."""
from __future__ import annotations

import os

import pytest

from newsfeed import generic_topics as g

CYBER_TITLE = ("Як штучний інтелект змінює кіберзлочинність: начальник Департаменту кіберполіції Юрій Виходець "
               "розповів про нові загрози в інтерв’ю медіа Speka")
CYBER_TEXT = CYBER_TITLE + "\n" + (
    "За словами очільника Департаменту кіберполіції, зловмисники дедалі активніше використовують можливості "
    "штучного інтелекту для підготовки шахрайських атак.\n"
    "Щоб не стати жертвою подібних схем, необхідно дотримуватися базових правил цифрової безпеки: не повідомляти "
    "стороннім коди підтвердження та паролі.")


@pytest.fixture
def kharkiv_primary(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/kharkiv-primary/config.yaml")
    g._PLACES.clear()
    yield
    g._PLACES.clear()


def test_cyberpolice_generic_interview_dropped(kharkiv_primary):
    assert g.generic_topic_reason(CYBER_TITLE, CYBER_TEXT) == "not_news:generic_topic"


def test_local_fraud_case_kept(kharkiv_primary):
    assert g.generic_topic_reason("У Харкові затримали шахраїв, які ошукали пенсіонерів",
                                  "Поліцейські радять бути уважними.") == ""
    assert g.generic_topic_reason("Харків'янка втратила 50 тисяч гривень через телефонних шахраїв", "") == ""


def test_safety_reminder_with_region_in_lead_kept(kharkiv_primary):
    text = ("Нагадуємо про правила безпеки та законні вимоги щодо піротехніки!\n"
            "Фахівці ГУ ДСНС України у Харківській області підготували важливу пам'ятку.")
    assert g.generic_topic_reason("Нагадуємо про правила безпеки та законні вимоги щодо піротехніки!", text) == ""


def test_local_news_without_advisory_kept(kharkiv_primary):
    assert g.generic_topic_reason("У Дергачах проводяться роботи з розчищення автошляхів", "Комунальники працюють.") == ""


def test_odesa_adjective_counts_as_region(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/odesa-primary/config.yaml")
    g._PLACES.clear()
    assert g.generic_topic_reason("Коротко про те, як минула доба для одеських патрульних",
                                  "Нагадуємо про дію комендантської години.") == ""


# DSNS educational series reposted by the Pisochyn council (11.12.2026, t.me/Pisochingromada/7372).
SHELTER_TITLE = "ДСНС України Мобільні укриття: як вони працюють та від чого захищають"
SHELTER_TEXT = SHELTER_TITLE + ".\n" + (
    "Повітряна тривога може застати кожного з нас де завгодно – на зупинці транспорту, у парку чи під час прогулянки.\n"
    "Сьогодні в рубриці «Цивільний захист: просто про безпеку»: як працюють первинні (мобільні) укриття.\n"
    "Ви дізнаєтеся:\n- що таке мобільне укриття та від яких загроз воно рятує;\n"
    "- де дозволено встановлювати, а де – категорично заборонено.")


def test_dsns_mobile_shelter_explainer_dropped(kharkiv_primary):
    assert g.EXPLAINER_RE.search(SHELTER_TITLE + "\n" + SHELTER_TEXT)
    assert g.generic_topic_reason(SHELTER_TITLE, SHELTER_TEXT) == "not_news:generic_topic"


def test_explainer_flattened_text_dropped(kharkiv_primary):
    assert g.generic_topic_reason(SHELTER_TITLE, " ".join(SHELTER_TEXT.split())) == "not_news:generic_topic"


@pytest.mark.parametrize("title,text", [
    ("У Пісочині відкрили нове мобільне укриття біля зупинки",
     "Сьогодні в Пісочинській громаді встановили мобільне укриття. Ви дізнаєтеся більше на місці."),
    ("У Харкові внаслідок обстрілу пошкоджено укриття",
     "Рятувальники ДСНС обстежили укриття, пошкоджене внаслідок удару."),
])
def test_local_shelter_news_kept(kharkiv_primary, title, text):
    assert g.generic_topic_reason(title, text) == ""
