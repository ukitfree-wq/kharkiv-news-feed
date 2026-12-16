"""16.12.2026: hromada channels @valkygromada (official) and @ZOLOCHIVSHCHINA (community) added to
kharkiv-primary. An ALL-CAPS headline no longer drops a post from an official channel by itself
(t.me/valkygromada/12389); community channels keep the drop. Confirmed-death news of a named
soldier previously missing passes kh_memory; general memorial posts stay dropped."""

import pytest

from newsfeed import volume_control as vc
from newsfeed.primary_filter import kharkiv_routine_reason as kr

VALKY_TITLE = "ТРИ РОКИ НАДІЇ ЗМІНИЛИСЯ ПЕКУЧИМ БОЛЕМ: ВАЛКІВЩИНА ПРОЩАЄТЬСЯ ІЗ ЗАХИСНИКОМ ЮРІЄМ СНЬОЗИКОМ"
VALKY_TEXT = (
    VALKY_TITLE + "\nВалківська громада схиляє голови в глибокій скорботі — підтвердилася загибель нашого "
    "земляка, відважного воїна Юрія Васильовича Сньозика. Понад три роки рідні та близькі жили вірою, "
    "молилися та чекали на його повернення.\n8 грудня 2023 року під час виконання бойового завдання Юрій "
    "загинув… З того чорного дня він вважався зниклим безвісти."
)


def _row(title, text, feed_id):
    return {"title": title, "content_text": text, "feed_id": feed_id,
            "source_url": "https://t.me/x/1", "canonical_url": "https://t.me/x/1"}


@pytest.fixture(autouse=True)
def _community(monkeypatch):
    monkeypatch.setitem(vc._COMMUNITY_CHANNELS, "kharkiv-primary", {"tg-zolochiv"})


def test_sources_listed():
    import yaml
    from pathlib import Path
    feeds = yaml.safe_load((Path(__file__).resolve().parents[1] / "regions/kharkiv-primary/feeds.yaml").read_text(encoding="utf-8"))["feeds"]
    ids = {f["id"]: f for f in feeds}
    assert ids["tg-valky"]["channel"] == "valkygromada"
    assert ids["tg-zolochiv"]["channel"] == "ZOLOCHIVSHCHINA" and ids["tg-zolochiv"].get("community") is True
    assert "tg-slobozhanske" not in ids


def test_valky_confirmed_death_passes():
    assert vc.is_all_caps(VALKY_TITLE)
    assert kr(VALKY_TITLE, VALKY_TEXT, "kharkiv-primary") == ""
    assert vc.drop_reason(_row(VALKY_TITLE, VALKY_TEXT, "tg-valky"), "kharkiv-primary") == ""


def test_allcaps_still_dropped_for_community_channel():
    assert vc.drop_reason(_row(VALKY_TITLE, VALKY_TEXT, "tg-zolochiv"), "kharkiv-primary") == "not_news:allcaps_post"


@pytest.mark.parametrize("title", [
    "Сьогодні громада простилася із захисником України — солдатом Самигіним Вячеславом Олександровичем",
    "Вічна пам’ять Герою — САМИГІНУ Вячеславу Олександровичу",
    "Сьогодні наша громада з глибоким сумом провела в останню путь свого Захисника",
])
def test_general_memorial_posts_stay_dropped(title):
    assert kr(title, title, "kharkiv-primary") in ("not_news:kh_memory", "not_news:commemoration"), title
