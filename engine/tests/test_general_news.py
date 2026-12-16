"""General / national news rules for the Kharkiv and Odesa feeds (14.12.2026)."""
from __future__ import annotations

import pytest

from newsfeed import generic_topics as g
from newsfeed import region_scope as rs


def _cfg(monkeypatch, path):
    if path:
        monkeypatch.setenv("NEWSFEED_CONFIG", path)
    else:
        monkeypatch.delenv("NEWSFEED_CONFIG", raising=False)
    g._PLACES.clear()


@pytest.fixture
def kharkiv(monkeypatch):
    _cfg(monkeypatch, None)
    yield
    g._PLACES.clear()


@pytest.fixture
def odesa(monkeypatch):
    _cfg(monkeypatch, "regions/odesa/config.yaml")
    yield
    g._PLACES.clear()


def test_kharkiv_multi_region_roundup_dropped(kharkiv):
    assert rs.multi_region_reason("Харківщина серед семи областей, де через обстріли немає світла") == "not_news:multi_region"
    assert rs.multi_region_reason("На Харківщині та ще в шести областях зникло світло через обстріли") == "not_news:multi_region"


def test_kharkiv_local_outage_and_named_oblasts_kept(kharkiv):
    assert rs.multi_region_reason("Аварійні відключення світла запроваджені у Сумській, Полтавській та Харківській областях") == ""
    assert rs.multi_region_reason("Удари рф по енергетиці залишили без світла частину Харківщини",
                                  "Станом на ранок 13 грудня частина споживачів Харківщини та ще восьми областей залишається без електропостачання.") == ""
    assert rs.multi_region_reason("На Харківщині двоє енергетиків постраждали внаслідок російської атаки") == ""
    assert rs.multi_region_reason("Укрзалізниця виставила на продаж 12 об'єктів: серед них будівлі у Харкові") == ""


def test_odesa_licence_explainer_dropped(odesa):
    t = "Чи можна отримати або обміняти посвідчення водія за довіреністю: роз'яснення Головного сервісного центру МВС"
    x = "Посвідчення водія – це документ. Відповідно до законодавства України, оформити цей документ за довіреністю неможливо."
    assert g.legal_explainer_reason(t, x) == "not_news:legal_explainer"


def test_odesa_local_service_centre_news_kept(odesa):
    assert g.legal_explainer_reason("В Одесі відкрили новий сервісний центр МВС", "Сервісний центр МВС в Одесі почав видавати посвідчення водія.") == ""
    assert g.legal_explainer_reason("В Одесі затримали працівника сервісного центру МВС на хабарі", "") == ""


def test_odesa_origin_only_sports_dropped(odesa):
    t = "Аккерманець Василь Ломаченко повертається на ринг: названо дату бою та ім'я суперника"
    assert g.origin_only_reason(t, "Бій пройде в Лас-Вегасі, 13 лютого.") == "not_news:origin_only"


def test_odesa_local_court_and_fallen_kept(odesa):
    assert g.origin_only_reason("В Одесі засудили уродженця Ізмаїла за шахрайство", "") == ""
    assert g.origin_only_reason("Уродженець Ізмаїла загинув на фронті: в Одесі попрощалися із захисником", "") == ""
    assert g.origin_only_reason("Одесит став чемпіоном України з боксу в Одесі", "") == ""


def test_lviv_unaffected(monkeypatch):
    # Dnipro joined the general / non-local rules on 16.12.2026 (owner's request); Lviv stays out.
    for path in ("regions/lviv/config.yaml",):
        _cfg(monkeypatch, path)
        assert not rs.general_rules_enabled()
        assert rs.multi_region_reason("Дніпропетровщина серед семи областей, де немає світла") == ""
        assert g.legal_explainer_reason("Чи можна обміняти посвідчення водія за довіреністю: роз'яснення ГСЦ МВС", "законодавство") == ""
        assert g.origin_only_reason("Аккерманець Василь Ломаченко повертається на ринг", "") == ""
    g._PLACES.clear()


def test_kharkiv_national_company_results_dropped(kharkiv):
    assert g.national_results_reason("Людмила Кіндер підбила підсумки 100 днів на чолі «Газорозподільних мереж України»",
                                     "Джерело: Telegram-канал Харківської філії «Газмережі»") == "not_news:national_results"


def test_national_company_local_news_kept(kharkiv):
    assert g.national_results_reason("Харківська філія «Газорозподільних мереж України» підбила підсумки року") == ""
    assert g.national_results_reason("Нафтогаз відновив газопостачання у Харкові після обстрілу") == ""
    assert g.national_results_reason("Укренерго: аварійні відключення на Харківщині") == ""


def test_national_results_applied_to_dnipro(monkeypatch):
    _cfg(monkeypatch, "regions/dnipro/config.yaml")
    assert rs.general_rules_enabled()
    assert g.national_results_reason("Людмила Кіндер підбила підсумки 100 днів на чолі «Газорозподільних мереж України»") == "not_news:national_results"
    assert g.national_results_reason("Нафтогаз відновив газопостачання у Дніпрі після обстрілу") == ""
    g._PLACES.clear()


FREE_TRAVEL_TITLE = "На виконання рішення РНБО Уряд затвердив механізм реалізації програми «Державні маршрути підтримки»"
FREE_TRAVEL_TEXT = FREE_TRAVEL_TITLE + """
Програма охопить 29 міст у десяти регіонах.
Передусім це прифронтові громади та міста: Нікополь, Павлоград, Ізюм, Глухів, Кривий Ріг, Шостка, Охтирка та інші."""
GENERAL_TITLE = ("Президент України Володимир Зеленський присвоїв чергове військове звання бригадного генерала "
                 "нашому землякові з села Шийківка Івану Вінніку")


@pytest.fixture
def kharkiv_primary(monkeypatch):
    _cfg(monkeypatch, "regions/kharkiv-primary/config.yaml")
    yield
    g._PLACES.clear()


def test_national_decision_free_travel_dropped(kharkiv_primary):
    assert g.national_decision_reason(FREE_TRAVEL_TITLE, FREE_TRAVEL_TEXT) == "not_news:national_decision"


def test_general_rank_for_local_native_kept(kharkiv_primary):
    assert g.national_decision_reason(GENERAL_TITLE, GENERAL_TITLE + "\nВідповідний указ № 1211/2026 опубліковано.") == ""


def test_national_decision_local_cases_kept(kharkiv_primary):
    assert g.national_decision_reason("Уряд виділив Харкову 200 млн грн на відновлення", "") == ""
    assert g.national_decision_reason("Синєгубов: область отримала кошти за урядовою програмою", "") == ""
    assert g.national_decision_reason("Безоплатний проїзд у Харкові: Терехов розповів про запуск програми", "") == ""


def test_national_decision_not_applied_to_lviv(monkeypatch):
    _cfg(monkeypatch, "regions/lviv/config.yaml")
    assert g.national_decision_reason(FREE_TRAVEL_TITLE, FREE_TRAVEL_TEXT) == ""
    g._PLACES.clear()
