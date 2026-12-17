"""odessa.online extraction (Odesa feed) and the different-date dedup guard (all feeds)."""

from pathlib import Path

import yaml
from bs4 import BeautifulSoup

from newsfeed.date_guard import different_dates, opening_dates
from newsfeed.dedup import content_minhash, normalize_title
from newsfeed.main import _choose_existing_match
from newsfeed.sites import profile_for
from tests.test_sites_extract import _extract

FIX = Path(__file__).parent / "fixtures"
ENGINE = Path(__file__).resolve().parents[1]


def test_odessa_online_is_an_odesa_source():
    feeds = yaml.safe_load((ENGINE / "regions/odesa/feeds.yaml").read_text(encoding="utf-8"))["feeds"]
    src = [f for f in feeds if f["id"] == "odessa-online"]
    assert src and src[0]["url"] == "https://odessa.online/feed/" and src[0]["enabled"]


def test_odessa_online_profile_uses_rss_date():
    prof = profile_for("https://odessa.online/pozhezha/")
    assert prof.get("ignore_page_date") is True
    assert "div.plain-text" in prof["selectors"]


def test_odessa_online_fire_article_is_clean():
    html, images, text = _extract((FIX / "odessa_online_fire.html").read_text(encoding="utf-8"),
                                  "https://odessa.online/pozhezha-v-odeskij-bagatopoverhivtsi/")
    assert text.startswith("Удень 16 грудня в Одесі")
    assert "18 вогнеборців" in text
    for junk in ("Головна", "Дізнайтесь головні новини", "Поділитися новиною", "09:41", "з’явилися спочатку"):
        assert junk not in text
    assert images and images[0] == "https://odessa.online/wp-content/uploads/2026/02/image.jpg"


def test_odessa_online_court_article_keeps_photos():
    html, images, text = _extract((FIX / "odessa_online_court.html").read_text(encoding="utf-8"),
                                  "https://odessa.online/v-odesi-suditimut-cholovika/")
    assert text.startswith("Правоохоронці завершили досудове розслідування")
    assert "4550 доларів" in text
    assert "Дізнайтесь головні новини" not in text and "Головна" not in text
    assert "https://odessa.online/wp-content/uploads/2026/12/6b1ff06130f11290330449.jpg" in images


# --- different-date guard ---------------------------------------------------------------

TRAM_BODY_15 = (
    "15 грудня з 09:00 тимчасово зміниться рух трамваїв і тролейбусів\n"
    "У зв’язку з аварійними роботами ДТЕК тимчасово буде знеструмлено контактну мережу на Французькому "
    "бульварі, Фонтанській дорозі, вулиці Сегедській та проспекті Шевченка.\n"
    "Трамваї\n• № 5 курсуватиме за маршрутом «Автовокзал — парк Шевченка».\n"
    "• № 17 та № 18 тимчасово не курсуватимуть.\nТролейбуси\n"
    "• № 7 курсуватиме на двох ділянках «вул. Архітекторська — площа 10 Квітня» та «вул. Новосельського — Привокзальна площа».\n"
    "• № 9 курсуватиме за маршрутом «вул. Інглезі — площа 10 Квітня».\n"
    "• № 10 курсуватиме на двох ділянках «вул. Інглезі — 4-та станція Великого Фонтану» та «вул. Приморська — Привокзальна площа».\n"
    "Просимо врахувати ці зміни під час планування поїздок."
)
TRAM_BODY_17 = TRAM_BODY_15.replace("15 грудня", "17 грудня", 1)


def _item(i, title, text, published):
    return {
        "id": i, "title": title, "title_norm": normalize_title(title), "content_text": text,
        "minhash": content_minhash(text), "published_at": published, "url_hash": f"u{i}",
    }


def test_street_name_is_not_a_date():
    dates, _ = opening_dates(_item(1, "17 грудня з 09:00 тимчасово зміниться рух", TRAM_BODY_17, "2026-12-17 06:35:53"))
    from datetime import date
    assert dates == {date(2026, 12, 17)}


def test_tram_17_is_not_duplicate_of_tram_15_by_content():
    old = _item(1256, "15 грудня з 09:00 тимчасово зміниться рух трамваїв і тролейбусів", TRAM_BODY_15,
                "2026-12-15 07:22:28")
    new = _item(1667, "17 грудня з 09:00 тимчасово зміниться рух трамваїв і тролейбусів", TRAM_BODY_17,
                "2026-12-17 06:35:53")
    assert different_dates(new, old)
    match, reason = _choose_existing_match(new, [old], 87, 0.58)
    assert match is None, reason


def test_two_outlets_same_17_tram_announcement_still_duplicates():
    a = _item(1, "17 грудня з 09:00 тимчасово зміниться рух трамваїв і тролейбусів", TRAM_BODY_17,
              "2026-12-17 06:35:53")
    b = _item(2, "В Одесі 17 грудня знову не курсують трамваї No 17 і No 18", TRAM_BODY_17,
              "2026-12-17 06:43:52")
    assert not different_dates(b, a)
    match, reason = _choose_existing_match(b, [a], 87, 0.58)
    assert match is a and reason == "duplicate_content"


def test_same_day_weather_forecasts_still_duplicates():
    evening = _item(1, "Прогноз погоди в Одесі на 17 грудня: вночі мороз",
                    "У четвер, 17 грудня, в Одесі та області прогнозують хмарну погоду з проясненнями, без істотних опадів. "
                    "Вночі мороз, вдень до 8 градусів тепла.", "2026-12-16 20:12:00")
    morning = _item(2, "Погода в Одесі 17 грудня: вночі мороз, вдень до 8° тепла",
                    "У четвер, 17 грудня, в Одесі та області прогнозують хмарну погоду з проясненнями, без істотних опадів. "
                    "Вночі мороз, вдень до 8 градусів тепла.", "2026-12-17 05:10:00")
    assert not different_dates(morning, evening)


def test_weather_forecasts_for_different_days_are_separate():
    d16 = _item(1, "Прогноз погоди в Одесі на 16 грудня", "16 грудня в Одесі прогнозують хмарну погоду.", "2026-12-15 20:00:00")
    d17 = _item(2, "Прогноз погоди в Одесі на 17 грудня", "17 грудня в Одесі прогнозують хмарну погоду.", "2026-12-16 20:00:00")
    assert different_dates(d17, d16)


def test_next_day_recap_naming_event_day_still_duplicate():
    event = _item(1, "В Одесі сталася пожежа на складі", "16 грудня ввечері в Одесі на складі сталася пожежа, її гасили 20 рятувальників.",
                  "2026-12-16 19:00:00")
    recap = _item(2, "Пожежу на складі в Одесі ліквідували", "16 грудня ввечері в Одесі на складі сталася пожежа, її гасили 20 рятувальників.",
                  "2026-12-17 07:00:00")
    assert not different_dates(recap, event)


def test_numeric_dates():
    a = _item(1, "Графік руху на 15.12", "15.12 в Одесі зміниться рух транспорту.", "2026-12-15 07:00:00")
    b = _item(2, "Графік руху на 17.12", "17.12 в Одесі зміниться рух транспорту.", "2026-12-17 07:00:00")
    assert different_dates(b, a)


def test_older_undated_copy_of_previous_announcement():
    undated = _item(5111, "Три трамвайні та тролейбусні маршрути змінять рух в Одесі",
                    "Через аварійні роботи енергетиків у частині Одеси тимчасово змінять рух громадського електротранспорту. "
                    "Обмеження пов’язані з відключенням контактної мережі на Французькому бульварі, Фонтанській дорозі.",
                    "2026-12-15 08:04:17")
    new = _item(5415, "В Одесі 17 грудня змінять рух трамваїв і тролейбусів через аварійні роботи",
                TRAM_BODY_17, "2026-12-17 06:46:10")
    assert different_dates(new, undated)
    # An undated copy published the day before the named day may be the advance announcement.
    eve = dict(undated, published_at="2026-12-16 16:00:00")
    assert not different_dates(new, eve)


def test_semantic_check_skips_different_date():
    from newsfeed.semantic_dedup import SemanticDeduper

    sem = SemanticDeduper({"enabled": True}, ENGINE)
    try:
        sem.load_reference([
            {"id": 1, "title": "15 грудня з 09:00 тимчасово зміниться рух трамваїв і тролейбусів",
             "content_text": TRAM_BODY_15, "published_at": "2026-12-15 07:22:28", "feed_id": "tg"},
        ])
    except Exception as exc:  # model unavailable offline
        import pytest
        pytest.skip(f"embedding model unavailable: {exc}")
    key, sc = sem.check({"id": 2, "title": "17 грудня з 09:00 тимчасово зміниться рух трамваїв і тролейбусів",
                         "content_text": TRAM_BODY_17, "published_at": "2026-12-17 06:35:53", "feed_id": "tg2"})
    assert key is None
    key, sc = sem.check({"id": 3, "title": "17 грудня з 09:00 тимчасово зміниться рух трамваїв і тролейбусів",
                         "content_text": TRAM_BODY_17, "published_at": "2026-12-17 06:50:00", "feed_id": "tg3"})
    sem.add({"id": 4, "title": "17 грудня з 09:00 тимчасово зміниться рух трамваїв і тролейбусів",
             "content_text": TRAM_BODY_17, "published_at": "2026-12-17 06:35:53", "feed_id": "tg"})
    key, sc = sem.check({"id": 5, "title": "В Одесі 17 грудня знову зміниться рух трамваїв і тролейбусів",
                         "content_text": TRAM_BODY_17, "published_at": "2026-12-17 07:10:00", "feed_id": "grad"})
    assert key == 4


def test_outage_schedules_are_never_separated_by_date_guard():
    from newsfeed.date_guard import is_outage_schedule

    body = ('"Львівобленерго" опублікувало графіки відключення електроенергії на Львівщині на завтра, {d} грудня.\n'
            'Дізнатись свою чергу аварійних чи погодинних відключень можна на сайті "Львівобленерго".')
    old = _item(2544, "У Львові вкотре оновили графіки відключення світла на сьогодні", body.format(d=8), "2026-12-08 14:00:24")
    new = _item(5421, "Графік відключення світла у Львові та області на 17 грудня", body.format(d=17), "2026-12-16 19:29:46")
    assert is_outage_schedule(old) and is_outage_schedule(new)
    assert not different_dates(new, old)
    odesa_old = _item(4399, "Відключення світла 10 грудня: графік для Одеси та області за групами",
                      "Графік погодинних відключень електроенергії в Одеській області на 10 грудня.", "2026-12-09 19:11:19")
    odesa_new = _item(5399, "Відключення світла 17 грудня: графік для Одеси та області за групами",
                      "Графік погодинних відключень електроенергії в Одеській області на 17 грудня.", "2026-12-16 20:29:38")
    assert not different_dates(odesa_new, odesa_old)
    gpv = _item(9, "ГПВ на 16 грудня", "Графік погодинних відключень на 16 грудня.", "2026-12-15 18:00:00")
    assert is_outage_schedule(gpv)


def test_new_odesa_oblast_keywords():
    from newsfeed.keywords import load_title_keywords, load_title_guards, compile_keywords, title_match
    kw = compile_keywords(load_title_keywords("regions/odesa/title_keywords.txt"),
                          load_title_guards("regions/odesa/title_guards.txt"))
    assert title_match("У Кілійському районі сталася ДТП", kw)
    assert title_match("У Тузлах відкрили амбулаторію", kw)
    assert title_match("Тузлівська громада отримала генератори", kw)
