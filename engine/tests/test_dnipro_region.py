"""Dnipro region: keyword list, guards, config, site profiles, title clean-up."""
from __future__ import annotations

import pytest

from newsfeed.config import ROOT, load_config
from newsfeed.keywords import compile_keywords, load_title_guards, load_title_keywords, title_match
from newsfeed.rss_fetch import clean_title
from newsfeed import sites
from newsfeed.sites import apply_overrides, item_url_allowed, profile_for

DNIPRO = ROOT / "regions" / "dnipro"


@pytest.fixture(scope="module")
def kw():
    return compile_keywords(load_title_keywords(DNIPRO / "title_keywords.txt"),
                            guards=load_title_guards(DNIPRO / "title_guards.txt"))


@pytest.mark.parametrize("title", [
    "Удар по Дніпру: є загиблі",
    "На Дніпропетровщині збили 20 дронів",
    "У Кривому Розі сталася ДТП",
    "Атака на Кривий Ріг: пошкоджено будинки",
    "Обстріл Кам'янського: пошкоджено підприємство",
    "У Кам’янському відключили світло",
    "Нікополь знову під обстрілом",
    "У Павлограді відкрили укриття",
    "У Синельниковому через атаку російських дронів постраждали двоє підлітків",
    "Російські дрони атакували Самар",
    "У Покрові знеструмлено частину міста",
    "У Царичанській громаді готують евакуацію",
    "Дніпряни отримають компенсацію",
    "У Жовтих Водах ремонтують дорогу",
    "Шахтарське: відкрили новий пункт незламності",
    "У Новомосковську відкрили школу",
    "В Амур-Нижньодніпровському районі горів будинок",
    "Василівка-на-Дніпрі отримала генератор",
    "У Софіївській громаді відкрили ЦНАП",
    "Тернівського району Кривого Рогу",
])
def test_dnipro_keywords_match(kw, title):
    assert title_match(title, kw)


@pytest.mark.parametrize("title", [
    "ЗСУ форсували Дніпро біля Херсона",
    "На лівому березі Дніпра тривають бої",
    "Свято Покрови: традиції та прикмети",
    "Удар по НПЗ у Самарі",
    "Вибухи у Самарі в Росії",
    "Бої біля Кам'янського на Запоріжжі",
    "У Дніпровському районі Києва пожежа",
    "Ситуація на Покровському напрямку",
    "Слобожанський напрямок: ворог штурмує",
    "Новини Шахтарського краю",
    "Дрони атакували Новомосковськ у Тульській області",
    "Німеччина хоче розширити військове співробітництво з Україною",
    "Пожежа в Шевченківському районі Києва",
    "Миколаївська громада отримала автобус",
])
def test_dnipro_guards_and_omissions(kw, title):
    assert not title_match(title, kw)


def test_keyword_list_shape():
    words = load_title_keywords(DNIPRO / "title_keywords.txt")
    assert len(words) > 3500
    low = {w.casefold() for w in words}
    # Donetsk-oblast Покровськ forms and dictionary words must never be keywords.
    for bad in ("покровськ", "покровського", "покровська", "любов", "прапор", "військове", "поле",
                "слобожанщина", "могилівщина"):
        assert bad not in low


def test_dnipro_config(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/dnipro/config.yaml")
    # apply_overrides() edits the shared profile table; keep other tests isolated.
    monkeypatch.setattr(sites, "SITE_PROFILES", dict(sites.SITE_PROFILES))
    cfg = load_config()
    assert cfg["paths"]["database"].endswith("data/dnipro/state.db")
    assert cfg["paths"]["output_feed"].endswith("output/dnipro/feed.xml")
    assert cfg["feed_retention"]["max_items"] == 30
    assert cfg["max_age_minutes"] == 30
    assert cfg["image_mirror"]["public_dir"] == "dnipro/img"
    assert "nashemisto.dp.ua" in cfg["image_mirror"]["hosts"]
    enabled = {f["id"] for f in cfg["feeds"] if f["enabled"]}
    assert enabled >= {"nashemisto", "dnepr-express"}
    assert "suspilne-dnipro" not in enabled  # removed 02.12.2026 (403 to GitHub runners)
    apply_overrides(cfg.get("site_overrides"))
    prof = profile_for("https://suspilne.media/dnipro/1458915-x/")
    assert item_url_allowed("https://suspilne.media/dnipro/1458915-x/", prof)
    assert not item_url_allowed("https://suspilne.media/odesa/1458915-x/", prof)
    assert not item_url_allowed("https://suspilne.media/kharkiv/1458915-x/", prof)


@pytest.mark.parametrize("url,name", [
    ("https://nashemisto.dp.ua/2026/11/29/x/", "Наше Місто"),
    ("https://dnepr.express/ua/post/x", "Дніпро Оперативний"),
    ("https://krivbass.city/news/view/x", "Krivbass.City"),
    ("https://kamenskoe.city/news/view/x", "Kamenskoe.City"),
    ("https://www.ukrinform.ua/rubric-regions/1-x.html", "Укрінформ"),
])
def test_dnipro_site_profiles(url, name):
    assert profile_for(url)["name"] == name


def test_clean_title_decodes_double_escaped_entities():
    assert clean_title(" Світло у Кам&#039;янському ") == "Світло у Кам'янському"
    assert clean_title("Без змін") == "Без змін"
