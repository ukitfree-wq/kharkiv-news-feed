"""Odesa port of the Kharkiv rules (16.12.2026) and the front-footage priority rule."""
from pathlib import Path

import pytest
import yaml

from newsfeed import volume_control as vc

ROOT = Path(__file__).resolve().parents[1]


# --- front-line combat footage: mid, not high (kharkiv-primary example, all regions) ---
@pytest.mark.parametrize("title", [
    "Окупанта, який гуляв вулицями під Куп'янськом, виявили оператори дронів",
    "Оператори БпЛА 92-ї бригади знищили ворожий танк на Харківщині",
    "Прикордонники відмінусували трьох окупантів на Куп'янському напрямку",
    "Ворожу піхоту знищили дронарі бригади «Хартія»",
])
@pytest.mark.parametrize("region", ["kharkiv-primary", "kharkiv", "odesa-primary", "dnipro-primary"])
def test_front_footage_is_mid(title, region):
    assert vc.priority_of(title, "", region) == "mid"


@pytest.mark.parametrize("title", [
    "Оператори дронів виявили окупантів, які обстріляли село: загинула жінка",
    "Окупанти вдарили дроном по Куп'янську: поранено двох цивільних",
    "Оператори дронів знищили окупантів, які заважали евакуації мешканців Куп'янська",
    "Окупантів активізувалися на Куп'янському напрямку: бійці знищили штурмову групу",
])
def test_front_footage_with_civilian_impact_stays_high(title):
    assert vc.priority_of(title, "", "kharkiv-primary") == "high"


def test_posthumous_award_is_not_a_death_report():
    assert vc.priority_of("Сергія Тетюхіна посмертно нагородили почесним знаком", "", "kharkiv") != "high"


def test_demobilised_is_not_mobilisation():
    assert vc.priority_of("У громаді почав роботу фахівець із супроводу демобілізованих", "", "kharkiv") != "high"


def test_pow_return_with_adjective():
    assert vc.priority_of("З російського полону повернулися 19 жителів Одещини", "", "kharkiv") == "high"


# --- Odesa calibration (competitors 14-16.12.2026) ---
@pytest.mark.parametrize("title", [
    "Ветерани та криза у будівельних закупівлях: Одеську міську раду скликали на сесію",
    "Пара з Одеси визнала провину у підпалі автівок на замовлення куратора",
    "На Одещині дозволили продати російські товари, арештовані на митниці",
    "В Одесі продовжили термін дії проїзних на трамваї та тролейбуси",
    "В Одесі двоє кандидатів відмовилися очолити управління охорони культурної спадщини",
    "В Одесі 15 грудня частково відключать світло у Приморському та Пересипському районах",
    "Безкоштовний електротранспорт в Одесі з 15 грудня: як перевірити рух трамваїв",
    "Опалення в Одесі: 997 будинків у центрі не платитимуть за листопад",
    "В Одесі за рік відкрили понад 120 укриттів",
    "Троє депутатів Одеської облради вирішили піти у відставку",
    "Вогонь охопив квартиру: в Одесі сталася смертельна пожежа",
])
def test_odesa_high(title):
    assert vc.priority_of(title, "", "odesa") == "high"


@pytest.mark.parametrize("title,lead", [
    ("Упродовж минулого тижня російські атаки не припинялися в різних куточках України", "Одещина, Харківщина"),
    ("Минулого тижня енергетики ДТЕК повернули світло для 1,5 млн родин після обстрілів рф", ""),
    ("Удари по Одесі та умови перемир'я на свята: головні події на ранок 15 грудня", ""),
    ("Тимчасове затримання та евакуація автомобіля: у яких випадках транспортний засіб можуть доставити", ""),
    ("40 років саркофагу над ЧАЕС: в Одесі вшанували ліквідаторів і рятувальників", ""),
    ("СБУ, ДБР і прокуратура затримали одного з головних податківців Донеччини", "На Донеччині затримали податківця"),
])
def test_odesa_buried_topics_not_high(title, lead):
    assert vc.priority_of(title, lead, "odesa-primary") != "high"


def test_odesa_rules_do_not_touch_kharkiv():
    t = "В Одесі за рік відкрили понад 120 укриттів"
    assert vc.priority_of(t, "", "kharkiv") == "mid"


# --- configs ---
def _cfg(name):
    return yaml.safe_load((ROOT / "regions" / name / "config.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name,peer", [("odesa", "fp/odesa-primary.json"), ("odesa-primary", "fp/odesa.json")])
def test_odesa_volume_and_dedup_config(name, peer):
    c = _cfg(name)
    assert c["region_id"] in vc.KH_REGIONS
    v = c["volume_control"]
    assert v["enabled"] and v["weekday_cap"] == 60 and v["weekend_cap"] == 30
    assert v["community_channel_cap"] == 2 and v["peer_file"] == peer
    s = c["dedup"]["semantic"]
    for k in ("topic_enabled", "cross_enabled", "late_enabled", "victim_sig_enabled"):
        assert s.get(k) is True, k
    assert "хаджибейськ" in s["victim_districts"]
    assert s["lookback_hours"] == 108


def test_odesa_primary_uncapped_channels_exist():
    c = _cfg("odesa-primary")
    feeds = yaml.safe_load((ROOT / "regions" / "odesa-primary" / "feeds.yaml").read_text(encoding="utf-8"))["feeds"]
    ids = {f["id"] for f in feeds}
    unc = set(c["volume_control"]["uncapped_channels"])
    assert unc <= ids
    assert {"tg-tairove", "tg-mayaky", "tg-izmail-rda"} <= ids - unc
    top = {f["id"] for f in feeds if f.get("tg_min_chars") == 400}
    assert {"tg-oda", "tg-kiper", "tg-omva", "tg-omva-lysak", "tg-cityrada"} <= top


def test_odesa_round_summary_prefix():
    from newsfeed import semantic_dedup as sd
    src = Path(sd.__file__).read_text(encoding="utf-8")
    assert "одеса|одещина)\\s+\\d{1,2}" in src
