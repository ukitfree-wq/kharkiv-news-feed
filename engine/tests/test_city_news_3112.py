"""31.12.2026: more Kharkiv city news at the same volume.

* daily cap: Kharkiv feeds rank city mid items ahead of non-city mid items; non-city mid
  items pass only while the day is under pace;
* metro (@kh_metro): exit closures and line stoppages are service notices (exempt from the
  Telegram minimum, kept from 180 chars); the kh_appeal rule keeps stoppages; tg-metro cap 4/day;
* @citykharkivua: real city culture / holiday-location posts are not dropped as
  kh_appeal / kh_event / kh_feature / kh_protocol; children's visits stay dropped.
"""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from newsfeed import volume_control as vc
from newsfeed.city_geo import city_scope
from newsfeed.min_length import (is_metro_service_notice, is_service_notice, min_length_reason,
                                 telegram_min_length_reason)
from newsfeed.primary_filter import kharkiv_routine_reason as kr

TG = "https://t.me/x/1"


# ------------------------------------------------------------------ city vs oblast
@pytest.mark.parametrize("title,feed,scope", [
    ("У Харкові відкрили нову бібліотеку", "dumka", "city"),
    ("Святковий Харків у вихідні: Кай, Герда та крижаний палац у саду Шевченка", "objectiv", "city"),
    ("На станції «Архітектора Бекетова» тимчасово зачинено пішохідний вихід №1", "tg-metro", "city"),
    ("На Харківщині відремонтували дорогу", "dumka", "oblast"),
    ("В Ізюмі відновили світло", "tg-izium-mva", "oblast"),
    ("У Пісочині відкрили ЦНАП", "tg-pisochyn", "oblast"),
    ("У Кулиничах сталася ДТП", "", "oblast"),
    ("У Харкові: що зміниться для мешканців Кулиничів", "", "city"),
])
def test_city_scope(title, feed, scope):
    assert city_scope(title, "", feed) == scope


# ------------------------------------------------------------------ daily cap
def make_db():
    from newsfeed import store
    import tempfile
    return store.connect(tempfile.mktemp(suffix=".db"))


def add(conn, i, title, feed_id, published, ever=0, text=""):
    conn.execute(
        "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, publisher, published_at, "
        "extraction_status, content_text, ever_published, skip_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (i, f"{TG}/{i}", f"https://t.me/{feed_id}/{i}", feed_id, title, feed_id, published, "ok", text, ever, ""))
    conn.commit()


NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)  # 14:00 Kyiv, Thursday; pace = 60 * 8/18 = 26.7
RET = {"max_age_minutes": 180, "same_calendar_day": True}
CITY = "У Харкові {} відкрили нову виставку сучасного мистецтва"
OBL = "На Харківщині {} відкрили нову виставку сучасного мистецтва"


def fill(conn, n):
    for i in range(n):
        add(conn, 100 + i, f"Новина номер {i} про життя міста", "dumka",
            (datetime(2026, 12, 31, 5, 0) + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"), ever=1)


def rows_of(conn):
    return conn.execute("SELECT * FROM articles WHERE extraction_status = 'ok' ORDER BY published_at DESC").fetchall()


def test_priorities_are_mid():
    assert vc.priority_of(CITY.format(1), "", "kharkiv") == "mid"
    assert vc.priority_of(OBL.format(1), "", "kharkiv") == "mid"


def test_city_mid_passes_with_margin_noncity_mid_only_under_pace(tmp_path):
    # 27 already published: above pace (26.7) but below pace + margin (28.7).
    conn = make_db()
    fill(conn, 27)
    add(conn, 1, OBL.format("a"), "dumka", "2026-12-31 11:00:00")
    add(conn, 2, CITY.format("b"), "dumka", "2026-12-31 11:05:00")
    kept, _ = vc.apply_caps(conn, rows_of(conn), {"region_id": "kharkiv", "volume_control": {"peer_file": ""}},
                            tmp_path, NOW, {})
    ids = {r["id"] for r in kept}
    assert 2 in ids and 1 not in ids
    assert conn.execute("SELECT skip_reason FROM articles WHERE id = 1").fetchone()[0] == "daily_cap:mid"


def test_city_mid_ranked_ahead_of_earlier_noncity_mid(tmp_path):
    # 26 published: under pace, room for one more mid before the non-city limit is reached...
    # city mid (later) is taken first; the earlier oblast mid then sees count 27 >= pace.
    conn = make_db()
    fill(conn, 26)
    add(conn, 1, OBL.format("a"), "dumka", "2026-12-31 11:00:00")
    add(conn, 2, CITY.format("b"), "dumka", "2026-12-31 11:30:00")
    kept, _ = vc.apply_caps(conn, rows_of(conn), {"region_id": "kharkiv", "volume_control": {"peer_file": ""}},
                            tmp_path, NOW, {})
    ids = {r["id"] for r in kept}
    assert 2 in ids and 1 not in ids


def test_noncity_mid_passes_under_pace(tmp_path):
    conn = make_db()
    fill(conn, 20)
    add(conn, 1, OBL.format("a"), "dumka", "2026-12-31 11:00:00")
    kept, _ = vc.apply_caps(conn, rows_of(conn), {"region_id": "kharkiv", "volume_control": {"peer_file": ""}},
                            tmp_path, NOW, {})
    assert 1 in {r["id"] for r in kept}


def test_dnipro_has_no_city_priority(tmp_path):
    conn = make_db()
    fill(conn, 27)
    add(conn, 1, OBL.format("a"), "dumka", "2026-12-31 11:00:00")
    kept, _ = vc.apply_caps(conn, rows_of(conn), {"region_id": "dnipro", "volume_control": {"peer_file": ""}},
                            tmp_path, NOW, {})
    assert 1 in {r["id"] for r in kept}


def test_metro_channel_cap_four(tmp_path):
    conn = make_db()
    base = datetime(2026, 12, 31, 7, 0)
    for i in range(3):
        add(conn, 10 + i, f"У Харкові метро повідомляє про зміни {i}", "tg-metro",
            (base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"), ever=1)
    add(conn, 20, "У Харкові метро повідомляє про ремонт ескалатора", "tg-metro", "2026-12-31 11:00:00")
    add(conn, 21, "У Харкові метро повідомляє про ремонт станції", "tg-metro", "2026-12-31 11:05:00")
    c = {"region_id": "kharkiv-primary", "volume_control": {"peer_file": "", "channel_caps": {"tg-metro": 4}}}
    kept, _ = vc.apply_caps(conn, rows_of(conn), c, tmp_path, NOW, RET)
    ids = {r["id"] for r in kept}
    assert 20 in ids and 21 not in ids
    assert conn.execute("SELECT skip_reason FROM articles WHERE id = 21").fetchone()[0] == "channel_cap:community"



def test_kharkiv_primary_config_metro_cap():
    import yaml
    from pathlib import Path
    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "regions/kharkiv-primary/config.yaml").read_text())
    assert cfg["volume_control"]["channel_caps"]["tg-metro"] == 4


# ------------------------------------------------------------------ metro notices
EXIT1 = "На станції «Архітектора Бекетова» тимчасово зачинено пішохідний вихід №1"
EXIT1_TEXT = ("На станції «Архітектора Бекетова» тимчасово зачинено пішохідний вихід №1\n"
              "Сьогодні, 29 грудня, вихід №1 (у бік вулиці Жон Мироносиць) з підвуличного пішохідного переходу "
              "на станції «Архітектора Бекетова» тимчасово зачинено до 17:00 для користування пасажирів у звʼязку "
              "з проведенням ремонтних робіт.\nПриносимо вибачення за тимчасові незручності!")
STOP = ("Шановні пасажири! У зв’язку з проблемами в енергопостачанні рух поїздів лініями метрополітену "
        "тимчасово зупинено")
STOP_TEXT = ("Шановні пасажири!\nУ зв’язку з проблемами в енергопостачанні рух поїздів лініями метрополітену "
             "тимчасово зупинено.\nПро відновлення руху поїздів буде повідомлено додатково.\n"
             "Приносимо вибачення за тимчасові незручності!")


def html(text):
    return "".join(f"<p>{ln}</p>" for ln in text.split("\n"))


def test_metro_exit_closure_exempt_from_telegram_minimum():
    assert is_service_notice(EXIT1, EXIT1_TEXT)
    assert telegram_min_length_reason(EXIT1, html(EXIT1_TEXT), EXIT1_TEXT, 550, 250) == ""


def test_metro_stoppage_kept_above_180():
    assert is_metro_service_notice(STOP, STOP_TEXT)
    assert min_length_reason(STOP, html(STOP_TEXT), STOP_TEXT, 250) == ""
    assert telegram_min_length_reason(STOP, html(STOP_TEXT), STOP_TEXT, 550, 250) == ""
    assert kr(STOP, STOP_TEXT, "kharkiv-primary", "tg-metro") == ""


@pytest.mark.parametrize("title", [
    "Рух поїздів Холодногірсько-заводською лінією метрополітену відновлено",
    "Шановні пасажири! З 5:30 рух поїздів усіма лініями метрополітену відновлено",
    "Інтервали руху поїздів усіма лініями метрополітену скорочено до 10 хв",
    "Вихід №1 (у бік вулиці Жон Мироносиць) з підвуличного пішохідного переходу на станції «Архітектора Бекетова» відчинено для користування пасажирів",
])
def test_metro_restorations_and_intervals_not_notices(title):
    assert not is_metro_service_notice(title, title)


def test_metro_restoration_appeal_still_dropped():
    t = "Шановні пасажири! З 5:30 рух поїздів усіма лініями метрополітену відновлено"
    assert kr(t, t, "kharkiv-primary", "tg-metro") == "not_news:kh_appeal"


# ------------------------------------------------------------------ culture
CHILDREN_BODIES = {
    "Понад 90 дітей працівників служб житлово-комунального господарства, підприємств, організацій та установ Основ’янського району відвідали виставу": "Понад 90 дітей працівників служб житлово-комунального господарства, підприємств, організацій та установ Основ’янського району відвідали виставу.\nДля них виступили зразковий театр дітей «Тимур» ім. В. Сідіна та зразковий ансамбль танцю «Джерельце».\nЗ вітальним словом до юних глядачів звернулася голова райадміністрації Ганна Головчанська, яка привітала їх з прийдешнім Новим роком. За сприяння БО «Благодійний фонд «Основа майбутнього» дітям вручили солодкі подарунки.",
    "Понад 500 учнів закладів загальної середньої освіти Основ’янського району відвідали новорічну виставу «Чарівний замок» (за мотивами казки «Красуня і…»": "Понад 500 учнів закладів загальної середньої освіти Основ’янського району відвідали новорічну виставу «Чарівний замок» (за мотивами казки «Красуня і Чудовисько»).\nЗ новорічними святами юних глядачів привітала голова райадміністрації Ганна Головчанська. Вона побажала їм гарних канікул, приємних новорічних сюрпризів, а найголовніше - мирного неба.",
    "Міський голова Ігор Терехов провів передноворічну зустріч з представниками релігійних громад міста Харкова": "Міський голова Ігор Терехов провів передноворічну зустріч з представниками релігійних громад міста Харкова.\nУ заході взяли участь духовні лідери різних конфесій, капелани, керівники благодійних організацій. Присутні підбили підсумки роботи у 2026 році, обговорили актуальні потреби релігійних громад.\nІгор Терехов подякував представникам релігійних громад за допомогу в евакуації населення, забезпеченні людей продуктами й медикаментами, наданні прихистку і духовної підтримки.\nОкрему увагу приділили розвитку військового капеланства, організації міжконфесійних молитовних сніданків, облаштуванню каплиці для спільних молитов і створенню умов для розширення гуманітарної діяльності релігійних організацій.\nМуфтій Духовного управління мусульман України «УММА» Мурат Сулейманов вручив Ігорю Терехову медаль «За служіння Ісламу і Україні» на знак вдячності за підтримку мусульманської громади, зокрема за сприяння в облаштуванні мусульманського кладовища. Ігор Терехов став першим мером в Україні, який отримав цю відзнаку.",
    "Для дітей з родин внутрішньо переміщених осіб, які знайшли прихисток у гуртожитках в Немишлянському районі, відбулася новорічна інтерактивна вистава":
    "Для дітей з родин внутрішньо переміщених осіб, які знайшли прихисток у гуртожитках в Немишлянському районі, відбулася новорічна інтерактивна вистава.\n"
    "На юних учасників заходу чекали солодощі, а також подарунки та частування піцою.\n"
    "Дітей та їхніх батьків з Різдвом Христовим і прийдешнім Новим роком привітала голова Адміністрації "
    "Немишлянського району Тетяна Мироненко, яка побажала Україні довгоочікуваного миру.",
}

LOC = "Для мешканців і гостей Харкова підготували святкові локації з нагоди Різдва та Нового року"
LOC_TEXT = (LOC + ".\nМіський голова Ігор Терехов 24 грудня, у Святвечір, відвідав кілька з них. Зокрема, він "
            "прогулявся садом ім. Шевченка та оглянув святкові інсталяції перед Харківським національним "
            "академічним театром опери та балету імені М. В. Лисенка.")


def test_holiday_locations_pass_appeal():
    assert kr(LOC, LOC_TEXT, "kharkiv-primary", "tg-cityrada") == ""


@pytest.mark.parametrize("title,text", [
    ("Святкові концерти в межах проєкту «Разом до Перемоги» продовжують проходити в харківському метрополітені",
     "Зокрема, напередодні на ст. м. «Історичний музей» виступили солісти-вокалісти."),
    ("Напередодні Різдва на ст. м. «Історичний музей» відбувся святковий концерт", "Концерт відбувся."),
    ("У харківському метрополітені триває марафон святкових концертів", "Так, у Різдво на ст. м. «Університет» виступили."),
])
def test_city_concerts_kept(title, text):
    assert kr(title, text, "kharkiv-primary", "tg-cityrada") == ""


@pytest.mark.parametrize("title", [
    "Для дітей з родин внутрішньо переміщених осіб, які знайшли прихисток у гуртожитках в Немишлянському районі, відбулася новорічна інтерактивна вистава",
    "Понад 90 дітей працівників служб житлово-комунального господарства, підприємств, організацій та установ Основ’янського району відвідали виставу",
    "Понад 500 учнів закладів загальної середньої освіти Основ’янського району відвідали новорічну виставу «Чарівний замок»",
    "Міський голова Ігор Терехов провів передноворічну зустріч з представниками релігійних громад міста Харкова",
    "Міський голова Ігор Терехов сьогодні, 25 грудня, відвідав храми міста та привітав духовенство і парафіян з Різдвом Христовим",
])
def test_children_visits_meetings_greetings_still_dropped(title):
    from newsfeed.primary_filter import is_city_culture_event
    from newsfeed.telegram import _compute_primary_skip
    assert not is_city_culture_event(title, title, "tg-cityrada")
    # The greeting rule reads the body: use the stored text of the IDP children's performance.
    body = next((v for k, v in CHILDREN_BODIES.items() if k.startswith(title[:60])), title)
    reason = kr(title, body, "kharkiv-primary", "tg-cityrada") or _compute_primary_skip(
        title=title, content_text=body, content_html="", n_images=1, feed_id="tg-cityrada")
    assert reason.startswith("not_news:"), (title, reason)


def test_culture_exemption_only_cityrada():
    t = "Напередодні Різдва на ст. м. «Історичний музей» відбувся святковий концерт"
    assert kr(t, t, "kharkiv-primary", "tg-metro") == "not_news:kh_event"
    assert kr(t, t, "kharkiv-primary") == "not_news:kh_event"


def test_culture_not_exempt_from_400_minimum():
    t = "Напередодні Різдва на ст. м. «Історичний музей» відбувся святковий концерт"
    text = t + ". " + "Музичну програму підготував культурний десант бригади. " * 5
    assert telegram_min_length_reason(t, html(text), text, 400, 250).startswith("not_news:tg_too_short")
