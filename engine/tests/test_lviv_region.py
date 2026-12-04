"""Lviv region: keyword list, guards, config, site profiles (no Suspilne source)."""
from __future__ import annotations

import pytest

from newsfeed.config import ROOT, load_config
from newsfeed.keywords import compile_keywords, load_title_guards, load_title_keywords, title_match
from newsfeed import sites
from newsfeed.sites import apply_overrides, profile_for

LVIV = ROOT / "regions" / "lviv"


@pytest.fixture(scope="module")
def kw():
    return compile_keywords(load_title_keywords(LVIV / "title_keywords.txt"),
                            guards=load_title_guards(LVIV / "title_guards.txt"))


@pytest.mark.parametrize("title", [
    "У Львові скасували повітряну тривогу",
    "Над Львівщиною вранці збили два ворожі дрони",
    "Біля Львова пошкоджено сім будинків",
    "Львів попрощається із захисником",
    "Львів'яни отримають компенсацію за тепло",
    "У Дрогобичі підлітки зняли відео на даху гімназії",
    "Школяр із Трускавця став чемпіоном світу",
    "У Стрию відкрили новий ЦНАП",
    "У Самборі ремонтують дорогу",
    "Старому Самборі відкрили укриття",
    "У Мостиськах відремонтують лікарню",
    "Брюховичам пропонують надати статус курорту",
    "Без світлофорів три дні: на Сихові модернізують перехрестя",
    "У Шептицькому відкрили пункт незламності",
    "У Червонограді затримали крадія",
    "У Новому Роздолі горів будинок",
    "Рава-Руський профліцей придбає самоскид",
    "У Кам'янці-Бузькій відкрили ринок",
    "У Золочеві на Львівщині відкрили музей",
    "Золочівська громада отримала автобус",
    "Львівобленерго оновило графік відключень",
    "На Яворівському полігоні провели навчання",
    "У Сокалі відкрили школу",
    "У Великих Мостах ремонтують дорогу",
    "У Бродах відкрили укриття",
    "Сколівщина: у горах випав сніг",
    "У Жовкві реставрують замок",
])
def test_lviv_keywords_match(kw, title):
    assert title_match(title, kw)


@pytest.mark.parametrize("title", [
    # Kharkiv oblast's Золочів (frontline)
    "Російський FPV-дрон пошкодив будинок молитви у Золочеві",
    "Росіяни тричі атакували Золочівську громаду: поранено жінку",
    "Армія РФ вкотре атакувала цивільне авто на Золочівщині",
    "Без світла був Золочів на Харківщині",
    # Mykolaiv (south) and Ivano-Frankivsk are never matched
    "Армія РФ удень атакувала Миколаїв реактивними дронами",
    "Миколаївська громада отримала автобус",
    "В Івано-Франківську вантажівка в'їхала у тролейбус",
    # Metropolitan Andrey Sheptytsky, not the city
    "Митрополит Андрей Шептицький: виставка у Києві",
    "Музей Шептицького відкрили після реставрації",
    # Khmelnytskyi's Городок and the common noun
    "У Городку на Хмельниччині відкрили школу",
    "Різдвяний городок відкрили в Ужгороді",
    # Chernihiv oblast's Kulykivka hromada
    "У Куликівській громаді через атаку БпЛА травмувалась жінка",
    # Kyiv's Львівська площа
    "На Львівській площі в Києві встановили ялинку",
    # ordinary words / other regions that are also Lviv village names
    "На Буковині прощаються з військовим",
    "Ворог атакував навчальний заклад у Харкові",
    "Школярі Одеської області побували на екскурсіях",
    "Трамп назвав прогресом готовність до перемир'я за нинішньою лінією фронту",
    "Затримали турка, який перевозив наркотики",
])
def test_lviv_guards_and_omissions(kw, title):
    assert not title_match(title, kw)


def test_keyword_list_shape():
    words = load_title_keywords(LVIV / "title_keywords.txt")
    assert len(words) > 5000
    low = {w.casefold() for w in words}
    for bad in ("миколаїв", "миколаєві", "івано-франківськ", "турки", "турку", "соснівка",
                "буковина", "заклад", "лінії", "школярі", "галицький", "шевченківський"):
        assert bad not in low
    for good in ("львів", "львові", "львівщина", "дрогобич", "стрий", "шептицький", "червоноград"):
        assert good in low


def test_lviv_config(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/lviv/config.yaml")
    monkeypatch.setattr(sites, "SITE_PROFILES", dict(sites.SITE_PROFILES))
    cfg = load_config()
    assert cfg["paths"]["database"].endswith("data/lviv/state.db")
    assert cfg["paths"]["output_feed"].endswith("output/lviv/feed.xml")
    assert cfg["feed_retention"]["max_items"] == 30
    assert cfg["max_age_minutes"] == 30
    assert cfg["image_mirror"]["public_dir"] == "lviv/img"
    assert {"portal.lviv.ua", "dailylviv.com"} <= set(cfg["image_mirror"]["hosts"])
    ids = {f["id"] for f in cfg["feeds"] if f["enabled"]}
    assert ids >= {"zaxid", "tvoemisto", "dyvys", "portal-lviv", "dailylviv", "varta1"}
    # 403 to GitHub runners: kept in the file but off.
    assert not ids & {"zahid-espreso", "lviv-032"}
    # The owner asked to leave Suspilne out of the Lviv feed.
    assert not any("suspilne" in f["url"] or "suspilne" in f["id"] for f in cfg["feeds"])
    assert not (cfg.get("site_overrides") or {}).get("suspilne.media")
    apply_overrides(cfg.get("site_overrides"))


@pytest.mark.parametrize("url,name", [
    ("https://zaxid.net/x_n1651333", "ZAXID.NET"),
    ("https://portal.lviv.ua/news/2026/12/01/x", "Львівський портал"),
    ("https://tvoemisto.tv/uk/news/14451-x", "Твоє місто"),
    ("https://dyvys.info/2026/12/01/x/", "Дивись.info"),
    ("https://leopolis.news/x/", "Leopolis.news"),
    ("https://zahid.espreso.tv/x", "Еспресо.Захід"),
    ("https://dailylviv.com/news/sport/x-200406", "Daily Lviv"),
    ("https://varta1.com.ua/news/x_415580.html", "Varta1"),
    ("https://www.032.ua/news/4187040/x", "032.ua"),
])
def test_lviv_site_profiles(url, name):
    assert profile_for(url)["name"] == name
