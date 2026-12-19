"""Odesa leaks of 19.12.2026: the FlixBus route promo and the morning-strike duplicate."""

import json
from pathlib import Path

import numpy as np
import pytest
import yaml

from newsfeed import semantic_dedup as sd
from newsfeed.advertorial import advertorial_reason, carrier_route_promo

FIX = json.loads((Path(__file__).parent / "data" / "odesa_carrier_and_strike_dup.json").read_text(encoding="utf-8"))
ROOT = Path(__file__).parent.parent


def _item(title, text, url="https://example.od.ua/news/1"):
    return {"title": title, "content_text": text, "canonical_url": url, "content_html": ""}


# --- commercial carrier route promo -----------------------------------------

def test_flixbus_route_promo_is_advertorial():
    f = FIX["5808"]
    item = _item(f["title"], f["text"], f["url"])
    reason = carrier_route_promo(item)
    assert reason.startswith("advertorial:carrier_route="), reason
    for sig in ("price", "timetable", "days", "baggage", "booking"):
        assert sig in reason
    assert advertorial_reason(item).startswith("advertorial:carrier_route=")


def test_other_carrier_route_promo_without_flixbus_is_caught():
    title = "Новий рейс Київ — Кишинів: автобусний перевізник відкрив пряме сполучення"
    text = ("Автобусний перевізник Ecolines відкрив новий рейс з Києва до Кишинева. "
            "Автобуси курсуватимуть щосереди та щосуботи, відправлення о 7:30, 9:10, 14:00 і 21:45. "
            "Вартість квитка — від 35 євро. Перед покупкою квитка варто перевірити документи для перетину кордону.")
    assert carrier_route_promo(_item(title, text)).startswith("advertorial:carrier_route=")


def test_carrier_route_news_with_one_signal_is_kept():
    # A launch report that only mentions the price is news, not a promo.
    title = "Авіакомпанія запускає новий рейс з Кишинева до Європи: ціни"
    text = "Молдовська авіакомпанія запускає новий рейс. Квитки коштують від 49 євро."
    assert carrier_route_promo(_item(title, text)) == ""


@pytest.mark.parametrize("key", ["4083", "4442"])
def test_real_odesa_transport_news_is_kept(key):
    f = FIX[key]
    assert carrier_route_promo(_item(f["title"], f["text"], f["url"])) == ""
    assert not advertorial_reason(_item(f["title"], f["text"], f["url"])).startswith("advertorial:carrier_route")


@pytest.mark.parametrize("title,text", [
    ("З Харкова до Європи: «Укрзалізниця» оновила розклад",
     "Пасажири поїзда Харків — Перемишль матимуть більше часу для пересадки на потяг до Мюнхена. "
     "«Укрзалізниця» запустила новий розклад: відправлення о 18:20, прибуття о 7:05, 9:40 і 12:15. "
     "Квитки на міжнародні рейси доступні за 30 діб, вартість від 1 200 грн."),
    ("В Одесі трамвай №7 змінює маршрут через ремонт мосту: розклад руху",
     "Перевізник повідомив, що трамвай курсуватиме за новим маршрутом. Відправлення о 6:10, 7:20, 8:30, 9:40. "
     "Проїзд коштує 15 грн, щодня."),
    ("Евакуаційний потяг з Одеси до Львова: як отримати квиток",
     "Укрзалізниця запускає додатковий евакуаційний рейс. Купити квиток можна безкоштовно, багаж дозволено. "
     "Відправлення щодня о 20:00, 21:00, 22:00 і 23:00."),
    ("На трасі Одеса — Рені перекрили рух через ремонт мосту",
     "Рух автобусів і перевізників обмежено. Об'їзд через міст займає більше часу, роботи триватимуть щодня."),
])
def test_public_transport_and_road_news_is_kept(title, text):
    assert carrier_route_promo(_item(title, text)) == ""


# --- morning-strike duplicate ------------------------------------------------

@pytest.fixture
def odesa_region():
    cfg = yaml.safe_load((ROOT / "regions/odesa/config.yaml").read_text(encoding="utf-8"))
    s = sd.settings(cfg["dedup"]["semantic"])
    sd.configure_region(s)
    yield s
    sd.configure_region(None)


def _slots(key):
    f = FIX[key]
    return sd.incident_slots(f["title"], sd.clean_text(f["text"]), published_at=f["pub"])


def test_media_credit_is_not_a_place(odesa_region):
    a = _slots("5810")
    assert "бессараб" not in a["places"], a["places"]
    assert a["places"] == set()
    # A real mention of the region stays a place.
    real = sd.incident_slots("Росіяни атакували Бессарабію", "Унаслідок удару по Бессарабії пошкоджено склад.")
    assert "бессараб" in real["places"]
    assert sd.strip_media_credits("на півдні Бессарабії, передає «Бессарабія Інформ».") .split()[:3] == ["на", "півдні", "Бессарабії,"]


def test_morning_strike_pair_matches(odesa_region):
    a, b = _slots("5810"), _slots("5811")
    assert b["places"] == set()
    assert a["targets"] & b["targets"]
    ok, why = sd.incident_match(a, b, odesa_region, 0.9364)
    assert ok and why.startswith("centre"), why


def test_centre_match_needs_high_similarity(odesa_region):
    a, b = _slots("5810"), _slots("5811")
    assert sd.incident_match(a, b, odesa_region, 0.899) == (False, "centre_low_similarity")


def test_centre_match_needs_shared_damage(odesa_region):
    a = sd.incident_slots("В Одесі внаслідок атаки загорілися автомобілі", "Унаслідок удару по Одесі загорілися автомобілі.")
    b = sd.incident_slots("Російська атака на Одесу: пошкоджено школу", "Унаслідок атаки в Одесі пошкоджено школу.")
    assert a["places"] == b["places"] == set()
    ok, why = sd.incident_match(a, b, odesa_region, 0.95)
    assert not ok, why


def test_different_named_places_still_do_not_match(odesa_region):
    a = sd.incident_slots("Унаслідок атаки пошкоджено склад в Ізмаїлі", "В Ізмаїлі пошкоджено склад.")
    b = sd.incident_slots("Унаслідок атаки пошкоджено склад у Болграді", "У Болграді пошкоджено склад.")
    assert a["places"] and b["places"]
    assert sd.incident_match(a, b, odesa_region, 0.95) == (False, "no_shared_place")
    # One report names a town, the other only the city: still no shared place.
    c = _slots("5811")
    assert sd.incident_match(a, c, odesa_region, 0.95) == (False, "no_shared_place")


def _vec(c):
    return np.array([c, (1 - c * c) ** 0.5], dtype="float32")


def test_morning_strike_pair_is_duplicate_in_score_pair(odesa_region):
    docs = []
    for key, emb in (("5810", 1.0), ("5811", 0.9364)):
        f = FIX[key]
        d = sd.make_doc(key, f["title"], f["text"], f["pub"], f["src"])
        d.emb = _vec(emb)
        docs.append(d)
    filler = [sd.make_doc(None, "", ("Новина %d про погоду в Одесі, синоптик Петренко%d. " % (i, i)) * 6, None)
              for i in range(30)]
    idf = sd.Idf(docs + filler)
    sc = sd.score_pair(docs[1], docs[0], idf, odesa_region)
    assert sc["duplicate"] and sc["rule"].startswith("incident:centre"), sc
