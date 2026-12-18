"""Volume control for the Kharkiv feeds (newsfeed/volume_control.py)."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from newsfeed import volume_control as vc

TG = "https://t.me/x/1"


def row(title, text="", feed_id="tg-pisochyn", url=TG, **kw):
    d = {"id": kw.get("id", 1), "title": title, "content_text": text, "feed_id": feed_id,
         "canonical_url": url, "source_url": url, "published_at": kw.get("published_at", ""),
         "ever_published": kw.get("ever_published", 0), "skip_reason": kw.get("skip_reason", "")}
    return d


# ---------------------------------------------------------------- drop filters
@pytest.mark.parametrize("title", [
    "Харківська область: оперативна інформація станом на 07:00 14 грудня 2026 року",
    "Оперативна інформація по Куп’янському району станом на 10:00 15 грудня 2026 року",
    "Оперативна інформація по Ізюмському району станом на 09:00 14 грудня 2026 року",
])
def test_operational_info_dropped(title):
    assert vc.drop_reason(row(title), "kharkiv-primary") == "not_news:operational_info"


def test_operational_info_with_casualties_kept():
    t = "Оперативна інформація станом на 07:00: внаслідок обстрілів загинула людина"
    assert vc.drop_reason(row(t), "kharkiv-primary") == ""


@pytest.mark.parametrize("title", [
    "Запрошуємо на зустріч та консультацію з лікарем-мамологом!",
    "Запрошуємо жителів Балаклійської громади долучитися до громадського обговорення проєкту Статуту",
    "Пишаюся нашими колегами! Центр соціальних служб відзначено Почесною грамотою",
    "Шановні ліквідатори аварії на Чорнобильській АЕС!",
    "На Харківщині вшановують учасників ліквідації наслідків аварії на Чорнобильській АЕС",
    "Представник поліції Харківщини долучився до тренінгу з комплексної безпеки",
])
def test_community_pr_dropped(title):
    assert vc.drop_reason(row(title), "kharkiv-primary") == "not_news:community_pr"


@pytest.mark.parametrize("title", [
    "УВАГА! ОГОЛОШЕННЯ",
    "ЗАПРОШУЄМО НА РІЗДВЯНО-НОВОРІЧНЕ СВЯТО!",
    "ХАРКІВСЬКІ СИНХРОНІСТКИ — ТРИУМФАТОРКИ КОМАНДНОГО ЧЕМПІОНАТУ УКРАЇНИ!",
])
def test_allcaps_dropped(title, monkeypatch):
    # 16.12.2026: the ALL-CAPS drop stays for community channels only.
    monkeypatch.setitem(vc._COMMUNITY_CHANNELS, "kharkiv-primary", {"tg-zolochiv"})
    assert vc.drop_reason(row(title, feed_id="tg-zolochiv"), "kharkiv-primary") == "not_news:allcaps_post"


@pytest.mark.parametrize("title", [
    "УВАГА! ОГОЛОШЕННЯ",
    "ЗАПРОШУЄМО НА РІЗДВЯНО-НОВОРІЧНЕ СВЯТО!",
])
def test_allcaps_official_channel_not_dropped_by_caps(title, monkeypatch):
    monkeypatch.setitem(vc._COMMUNITY_CHANNELS, "kharkiv-primary", {"tg-zolochiv"})
    assert vc.drop_reason(row(title, feed_id="tg-valky"), "kharkiv-primary") != "not_news:allcaps_post"


@pytest.mark.parametrize("title", [
    "Увага! Тимчасове припинення електропостачання",
    "Сьогодні, 14 грудня 2026 року, близько 05:50 ворог завдав удару по місту Ізюм із застосуванням БпЛА",
    "У Харкові внаслідок ворожого удару постраждали двоє людей, серед них дитина",
    "В частині Балаклійської громади сьогодні заплановано графік аварійних відключень електроенергії",
    "КП «Чугуїввода» повідомляє: водопостачання буде відсутнє через аварійно-ремонтні роботи",
    "Минулого тижня з небезпечних районів Харківщини евакуйовано 281 людину",
])
def test_emergency_and_service_notices_kept(title):
    assert vc.drop_reason(row(title), "kharkiv-primary") == ""


def test_media_items_not_touched_by_community_rules():
    r = row("Зеленський нагородив колишнього головного тренера харківського «Металіста»",
            feed_id="dumka", url="https://dumka.media/x")
    assert vc.drop_reason(r, "kharkiv") == ""
    assert vc.drop_reason(row("ЗАПРОШУЄМО НА РІЗДВЯНЕ СВЯТО ДО ПАЛАЦУ"), "lviv") == ""


# ---------------------------------------------------------------- priority
@pytest.mark.parametrize("title,want", [
    ("Ракетами вдарили росіяни по Харкову вранці – Терехов", "high"),
    ("Ситуацію зі світлопостачанням у Харкові прокоментував Терехов: відео", "high"),
    ("рф атакувала Харків та область: п’ятеро постраждалих, серед них – десятирічна дівчинка", "high"),
    ("Віцемер Харкова на смерть збив мотоцикліста: вирок", "high"),
    ("ДСНС: у вогні в Лозовій загинув чоловік, у Харкові палала багатоповерхівка", "high"),
    ("Харківська облрада затвердила механізм безоплатного проїзду на 65 маршрутах області", "high"),
    ("ЗСУ відбили п'ять російських атак на Харківщині: де тривали бої", "high"),
    ("Харківські баскетболістки підкорили п'єдестал EYBL U-13", "mid"),
    ("Тролейбуси No2 та 40 у середу тимчасово змінять маршрути", "high"),
    ("Дива трапляються там, де живуть добрі та небайдужі серця!", "mid"),
])
def test_priority(title, want):
    assert vc.priority_of(title) == want


def test_priority_in_rss():
    from newsfeed.feed_write import render_feed
    import xml.etree.ElementTree as ET

    items = [{"id": 1, "title": "Ракетами вдарили росіяни по Харкову", "canonical_url": "https://e/1",
              "publisher": "P", "category": "", "extraction_status": "ok", "published_at": "2026-12-16 06:00:00",
              "content_html": "<p>x</p>", "content_text": "", "lead_image": "", "images_json": "[]"}]
    xml = render_feed({"title": "t", "link": "l", "description": "d", "language": "uk"}, items, with_priority=True)
    assert 'xmlns:nf="https://ukitfree-wq.github.io/kharkiv-news-feed/ns"' in xml
    root = ET.fromstring(xml)
    el = root.find(".//item/{https://ukitfree-wq.github.io/kharkiv-news-feed/ns}priority")
    assert el is not None and el.text == "high"
    plain = render_feed({"title": "t", "link": "l", "description": "d", "language": "uk"}, items)
    assert "nf:priority" not in plain


# ---------------------------------------------------------------- caps
def make_db():
    from newsfeed import store
    import tempfile, os
    path = tempfile.mktemp(suffix=".db")
    conn = store.connect(path)
    return conn


def add(conn, i, title, feed_id, published, ever=0, text=""):
    conn.execute(
        "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, publisher, published_at, "
        "extraction_status, content_text, ever_published, skip_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (i, f"{TG}/{i}", f"https://t.me/{feed_id}/{i}", feed_id, title, feed_id, published, "ok", text, ever, ""))
    conn.commit()


NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)  # 14:00 Kyiv, Wednesday
CFG = {"region_id": "kharkiv-primary", "volume_control": {"peer_file": ""}}
RET = {"max_age_minutes": 180, "same_calendar_day": True}


def rows_of(conn):
    return conn.execute("SELECT * FROM articles WHERE extraction_status = 'ok' ORDER BY published_at DESC").fetchall()


def test_channel_cap_small_community(tmp_path):
    conn = make_db()
    base = datetime(2026, 12, 16, 7, 0)
    for i in range(2):
        add(conn, 10 + i, f"У Пісочині відкрили новий ЦНАП, повідомлення {i}", "tg-pisochyn",
            (base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"), ever=1)
    add(conn, 20, "У Пісочині комунальники прибирають сніг у парку", "tg-pisochyn", "2026-12-16 11:00:00")
    add(conn, 21, "У Пісочині сталася пожежа у приватному будинку", "tg-pisochyn", "2026-12-16 11:05:00")
    add(conn, 22, "Тролейбуси тимчасово змінять маршрути", "tg-cityrada", "2026-12-16 11:10:00")
    kept, st = vc.apply_caps(conn, rows_of(conn), CFG, tmp_path, NOW, RET)
    ids = {r["id"] for r in kept}
    assert 20 not in ids and 21 in ids and 22 in ids
    assert conn.execute("SELECT skip_reason FROM articles WHERE id = 20").fetchone()[0] == "channel_cap:community"


def test_daily_cap_high_always_passes_mid_low_trimmed(tmp_path):
    conn = make_db()
    # 40 already published today -> above pace at 14:00 (pace = 60 * 8/18 = 26.7)
    for i in range(40):
        add(conn, 100 + i, f"Новина номер {i} про життя міста", "dumka",
            (datetime(2026, 12, 16, 5, 0) + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"), ever=1)
    add(conn, 1, "Росіяни вдарили ракетами по Харкову", "tg-terekhov", "2026-12-16 11:50:00")
    add(conn, 2, "Харківські баскетболістки підкорили п'єдестал", "tg-cityrada", "2026-12-16 11:40:00")
    add(conn, 3, "У громаді підбили підсумки роботи комунальників", "tg-cityrada", "2026-12-16 11:30:00")
    kept, st = vc.apply_caps(conn, rows_of(conn), CFG, tmp_path, NOW, RET)
    ids = {r["id"] for r in kept}
    assert 1 in ids
    assert 2 not in ids
    s2 = conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id = 2").fetchone()
    assert tuple(s2) == ("held_cap", "daily_cap:mid")
    # held items are restored and reconsidered next run
    assert vc.restore_held(conn) >= 1


def test_daily_cap_under_pace_passes(tmp_path):
    conn = make_db()
    add(conn, 2, "Харківські баскетболістки підкорили п'єдестал", "tg-cityrada", "2026-12-16 11:40:00")
    kept, st = vc.apply_caps(conn, rows_of(conn), CFG, tmp_path, NOW, RET)
    assert {r["id"] for r in kept} == {2}


def test_peer_count_is_combined(tmp_path):
    conn = make_db()
    peer = tmp_path / "peer.json"
    peer.write_text(json.dumps({"items": [], "published_today": {"day": "2026-12-16", "count": 45, "channels": {}}}))
    cfg = {"region_id": "kharkiv-primary", "volume_control": {"peer_file": str(peer)}}
    add(conn, 2, "Харківські баскетболістки підкорили п'єдестал", "tg-cityrada", "2026-12-16 11:40:00")
    add(conn, 3, "Поліція затримала підозрюваного у крадіжці", "tg-police", "2026-12-16 11:45:00")
    kept, st = vc.apply_caps(conn, rows_of(conn), cfg, tmp_path, NOW, RET)
    assert {r["id"] for r in kept} == {3}
    assert st["vc_count_today"] == 45


def test_pace_weekend_and_weekday():
    s = vc.settings({})
    wed = datetime(2026, 12, 16, 23, 59)
    sat = datetime(2026, 12, 19, 23, 59)
    assert round(vc.pace(s, wed)) == 60
    assert round(vc.pace(s, sat)) == 30
    assert vc.pace(s, datetime(2026, 12, 16, 6, 0)) < 6


# ------------------------------------------- priority check vs competitors, 16.12.2026
@pytest.mark.parametrize("title,want", [
    ("Перший етап великого обміну полоненими", "high"),
    ("51 житель Харківщини повернувся додому з полону", "high"),
    ("На Харківщині росіян вибили з села, яке перебувало в окупації з 2024 року – Deep State", "high"),
    ("Ворог активізувався на фронтах Харківської області", "high"),
    ("Мікроавтобус врізався у «швидку» на блокпосту в Харківській області", "high"),
    ("На Харківщині виявили сказ у дикої лисиці: у місті ввели карантин", "high"),
    ("Яка ситуація зі світлом в Харкові, повідомив Терехов (відео)", "high"),
    ("Безкоштовно чи за гроші? Чи запрацює на Харківщині з 15 грудня державна програма громадського транспорту?", "high"),
    ("Як змінилися ціни на Харківщині в листопаді", "mid"),
    ("До держбюджету-2027 не закладена компенсація різниці в тарифах – Терехов", "mid"),
    ("Доба на Харківщині минула без постраждалих, але обстріли були – ОВА", "mid"),
    ("Харківські баскетболістки підкорили п'єдестал EYBL U-13", "mid"),
])
def test_priority_competitor_alignment(title, want):
    assert vc.priority_of(title) == want


def test_prices_are_cap_exempt_but_mid():
    t = "Як змінилися ціни на Харківщині в листопаді"
    assert vc.priority_of(t) == "mid"
    assert vc.is_cap_exempt(t)
    assert not vc.is_cap_exempt("Харківські баскетболістки підкорили п'єдестал EYBL U-13")


def test_captivity_return_not_greeting():
    from newsfeed import primary_filter as pf
    text = ("51 житель Харківщини повернувся додому з полону.\nСьогодні розпочався масштабний обмін "
            "у форматі «1702 на 1702». Він стане найбільшим за час повномасштабної війни та триватиме кілька днів.\n"
            "Вітаємо наших людей вдома! І чекаємо на кожного, хто ще залишається в полоні.")
    assert pf.primary_skip_reason("51 житель Харківщини повернувся додому з полону", text) != "not_news:greeting"
    greet = "Щиро вітаю працівників сільського господарства з професійним святом! " + "Дякую за працю. " * 10
    assert pf.primary_skip_reason(greet[:60], greet) == "not_news:greeting"


# 18.12.2026: verdicts in the past tense («засудили») and «отримав N років <prison term>» are high,
# so the daily cap does not hold them (t.me/prokuratura_kharkiv/31715 was held as daily_cap:mid).
@pytest.mark.parametrize("title", [
    "Адміністрував проросійські спільноти та поширював антиукраїнські дописи: на Харківщині засудили чоловіка",
    "На Харківщині чоловіка засудили до 7 років за проросійські дописи: що він публікував у Telegram",
    "Пенсіонера- наркокур'єра засудили до дев'яти років тюрми у Харкові",
    "Суд засудив харків'янина до 5 років ув'язнення",
    "Апеляція засудила експосадовця Харківської міськради",
    "Понад 460 згортків із PVP: у Харкові чоловіка засуджено до 9 років ув’язнення",
    "Житель Харківщини отримав сім років ув’язнення за проросійські дописи в Телеграм",
    "Готував теракт у Харкові: житель Кіровоградщини отримав сім років тюрми",
    "За матеріалами СБУ 15 років тюрми отримала коригувальниця гру рф, яка шпигувала на півночі України",
    "Суд призначив 7 років ув’язнення чоловікові, який планував організувати вибух у Харкові за $10 000",
    "На Харківщині рецидивіст отримав довічне за сексуальне насильство над дівчинкою біля школи",
])
def test_verdict_priority_high(title):
    assert vc.priority_of(title, region_id="kharkiv-primary") == "high"
    assert vc.priority_of(title, region_id="kharkiv") == "high"


@pytest.mark.parametrize("title,want", [
    ("Харківські генетики отримали грант від Simons Foundation у розмірі 600 тисяч доларів", "mid"),
    ("На Харківщині провели в останню путь захисника, який два роки вважався безвісти зниклим", "mid"),
    ("Харківські баскетболістки підкорили п'єдестал EYBL U-13", "mid"),
    ("Школярка з Харкова отримала 200 балів на НМТ з математики", "mid"),
    ("У Харкові привітали працівників Державної виконавчої служби з професійним святом", "low"),
])
def test_verdict_priority_non_verdicts_unchanged(title, want):
    assert vc.priority_of(title, region_id="kharkiv") == want
