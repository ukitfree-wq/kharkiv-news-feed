"""Tests for the Objectiv-style 20:00 daily chronicle pipeline (chronicle_objectiv.py)."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone

import pytest

from newsfeed import attack_wave as aw
from newsfeed import chronicle_objectiv as obj


def _dt(hh: int, mm: int, day: int = 30) -> str:
    return datetime(2026, 12, day, hh, mm, tzinfo=aw.KYIV).astimezone(timezone.utc).isoformat()


def _item(key: str, title: str, text: str, hh: int, mm: int, *, feed_id: str = "tg-city",
          feed_name: str = "Харківська міська рада", img: str = "", day: int = 30) -> dict:
    return {
        "key": key,
        "link": f"https://t.me/{feed_id}/{key}",
        "title": title,
        "content_text": text,
        "published": _dt(hh, mm, day),
        "fetched_at": _dt(hh, mm, day),
        "feed_id": feed_id,
        "feed_name": feed_name,
        "extraction_status": "ok",
        "skip_reason": "",
        "lead_image": img,
        "images": [img] if img else [],
    }


def test_is_routine_minor_filters_advice_meetings_and_single_house_repair():
    assert obj.is_routine_minor({"title": "Поліція Харківщини застерігає громадян від шахрайства", "content_text": ""})
    assert obj.is_routine_minor({"title": "У Донецькій громаді відбулося засідання міждисциплінарної команди", "content_text": ""})
    assert obj.is_routine_minor({"title": "У зв’язку з проведенням аварійних робіт по вулиці Ольвійська, будинок 25", "content_text": ""})
    assert not obj.is_routine_minor({"title": "У Харкові через знеструмлення зупинився електротранспорт", "content_text": ""})
    assert not obj.is_routine_minor({"title": "У Харкові поліція з’ясовує обставини ДТП, в якій постраждали двоє людей", "content_text": ""})


def test_parse_rss_items_skips_html_and_chronicle_self():
    html_splash = b"<!DOCTYPE html><html><title>One moment, please...</title></html>"
    assert obj._parse_rss_items(html_splash, date(2026, 12, 30), aw.KYIV) == ([], None)

    rss = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>
      <item>
        <title>Дніпропетровщина за день, 30 грудня: обстріли та затримання</title>
        <link>https://bloggers.dp.ua/dnipropetrovshhyna-za-den-30-grudnya/</link>
        <pubDate>Wed, 30 Dec 2026 18:05:00 +0000</pubDate>
      </item>
      <item>
        <title>У Салтівському районі Харкова горіла квартира на дев’ятому поверсі</title>
        <link>https://1svobodnyi.kh.ua/u-saltivskomu-rajoni-harkova-gorila-kvartyra/</link>
        <pubDate>Wed, 30 Dec 2026 15:10:00 +0000</pubDate>
      </item>
      <item>
        <title>Вчорашня новина про пожежу</title>
        <link>https://1svobodnyi.kh.ua/vchorashnya-novyna/</link>
        <pubDate>Tue, 29 Dec 2026 15:10:00 +0000</pubDate>
      </item>
    </channel></rss>""".encode("utf-8")
    items, oldest = obj._parse_rss_items(rss, date(2026, 12, 30), aw.KYIV)
    assert oldest == date(2026, 12, 29)
    assert len(items) == 1
    assert items[0]["url"] == "https://1svobodnyi.kh.ua/u-saltivskomu-rajoni-harkova-gorila-kvartyra/"


def test_match_site_article_conservative_and_no_wrong_place():
    arts = [
        {"title": "У Салтівському районі Харкова горіла квартира: загинула 75-річна жінка",
         "url": "https://1svobodnyi.kh.ua/saltivskyi-fire/"},
        {"title": "У Київському районі Харкова дрон пошкодив дах будинку",
         "url": "https://1svobodnyi.kh.ua/kyivskyi-drone/"},
    ]
    matched = obj.match_site_article(
        [{"title": "Пожежа у Салтівському районі"}],
        "У Салтівському районі загинула 75-річна жінка під час пожежі у квартирі",
        ["У Салтівському районі Харкова горіла квартира на дев’ятому поверсі, загинула 75-річна жінка."],
        arts, set(), "kharkiv",
    )
    assert matched is not None and matched["url"] == "https://1svobodnyi.kh.ua/saltivskyi-fire/"

    # Different district should NOT match
    no_match = obj.match_site_article(
        [{"title": "У Шевченківському районі дрон пошкодив енергооб’єкт"}],
        "У Шевченківському районі дрон пошкодив енергооб’єкт",
        ["Ворожий дрон пошкодив енергооб’єкт у Шевченківському районі Харкова."],
        arts, set(), "kharkiv",
    )
    assert no_match is None


def test_inject_block_link_natural_anchor_and_no_banned_phrases():
    art = {
        "title": "У Салтівському районі Харкова горіла квартира на дев’ятому поверсі",
        "url": "https://1svobodnyi.kh.ua/saltivskyi-fire/",
    }
    html_paras, url = obj.inject_block_link(
        ["У Салтівському районі Харкова горіла квартира на дев’ятому поверсі житлового будинку, повідомили в ДСНС."],
        art,
        anchor_hint="горіла квартира на дев’ятому поверсі",
    )
    assert url == art["url"]
    assert '<a href="https://1svobodnyi.kh.ua/saltivskyi-fire/">горіла квартира на дев’ятому поверсі</a>' in html_paras[0]
    assert "читайте тут" not in html_paras[0].lower()


def test_per_block_fact_check_drops_only_rejected_block_and_reverse_chronological(monkeypatch):
    monkeypatch.setattr(aw, "_chron_ai_call", lambda prompt: json.dumps({
        "blocks": [
            {"id": "b1", "h2": "Перша подія: ДТП на Клочківській із двома постраждалими",
             "paragraphs": ["На вулиці Клочківській зіткнулися три автомобілі, двоє водіїв зазнали травм, повідомили в поліції Харківщини."],
             "anchor_hint": "зіткнулися три автомобілі"},
            {"id": "b2", "h2": "Друга подія: вигадана деталь, яку відхилить фактчекер",
             "paragraphs": ["Вигаданий текст, що не підтверджується джерелами."],
             "anchor_hint": ""},
            {"id": "b3", "h2": "Третя подія: пожежа у Салтівському районі забрала життя жінки",
             "paragraphs": ["У Салтівському районі Харкова під час пожежі у квартирі на дев’ятому поверсі загинула 75-річна жінка, повідомили в ДСНС."],
             "anchor_hint": "пожежі у квартирі"},
        ],
        "title": "Головне за день у Харкові 30 грудня: пожежа у Салтівському районі та ДТП на Клочківській",
        "lead": "Основні новини доби на Харківщині: пожежа у Салтівському районі; ДТП на Клочківській.",
    }, ensure_ascii=False))

    calls = []
    def fake_fc(kind, title, body, sources):
        calls.append(title)
        if "вигадана" in title.lower():
            return json.dumps({"pass": False, "issues": ["вигаданий факт"]})
        return json.dumps({"pass": True, "issues": []})

    aw.set_fact_checker(fake_fc)
    obj.set_site_articles_fetcher(lambda fam, day: [
        {"title": "У Салтівському районі під час пожежі у квартирі загинула 75-річна жінка",
         "url": "https://1svobodnyi.kh.ua/saltivskyi-fire/"},
    ])
    try:
        pool = [
            _item("k1", "У Харкові на Клочківській сталася ДТП із двома постраждалими",
                  "30 грудня на вулиці Клочківській у Харкові зіткнулися три автомобілі, двоє водіїв травмовані, повідомила поліція Харківщини.",
                  11, 10, feed_id="tg-police", feed_name="Поліція Харківщини", img="https://example.com/dtp.jpg"),
            _item("k2", "У Харкові судитимуть посадовця за розтрату бюджетних коштів",
                  "Прокуратура передала до суду справу щодо розтрати 2 мільйонів гривень у Харкові.",
                  14, 0, feed_id="tg-prokuratura", feed_name="Харківська обласна прокуратура"),
            _item("k3", "Харків: внаслідок пожежі у Салтівському районі загинула 75-річна жінка",
                  "30 грудня у Салтівському районі Харкова сталася пожежа у квартирі на дев’ятому поверсі, загинула 75-річна жінка, повідомили в ДСНС.",
                  17, 3, feed_id="tg-dsns", feed_name="ДСНС Харківщини", img="https://example.com/fire.jpg"),
        ]
        now = datetime(2026, 12, 30, 20, 5, tzinfo=aw.KYIV)
        row = aw._chronicle_item_build("kharkiv-primary", "kharkiv", pool, now, {}, None, pool)
        assert row is not None
        html_out = row["content_html"]
        # Rejected b2 dropped alone; b3 (17:03) comes BEFORE b1 (11:10) (reverse chronological)
        assert "вигадана" not in html_out.lower()
        assert html_out.index("<strong>17:03</strong>") < html_out.index("<strong>11:10</strong>")
        assert "<h2>Третя подія" in html_out
        assert "<h2>Перша подія" in html_out
        # Natural internal link preserved (NOT HTML-escaped!)
        assert '<a href="https://1svobodnyi.kh.ua/saltivskyi-fire/">' in html_out
        assert "&lt;a href=" not in html_out
        # No legacy «О HH:MM повідомили:» prefixes
        assert not re.search(r"О \d\d:\d\d повідомили:", html_out)
    finally:
        aw.set_fact_checker(None)
        obj.set_site_articles_fetcher(None)


def test_fact_check_unavailable_fails_closed(monkeypatch):
    monkeypatch.setattr(aw, "_chron_ai_call", lambda prompt: None)
    def broken_fc(kind, title, body, sources):
        raise RuntimeError("API timeout")

    aw.set_fact_checker(broken_fc)
    obj.set_site_articles_fetcher(lambda fam, day: [])
    try:
        pool = [
            _item("k1", "У Харкові на Клочківській сталася ДТП із двома постраждалими",
                  "30 грудня на вулиці Клочківській зіткнулися три автомобілі, двоє водіїв травмовані.", 11, 10),
            _item("k2", "Харків: внаслідок пожежі загинула 75-річна жінка",
                  "30 грудня у Салтівському районі Харкова під час пожежі загинула 75-річна жінка.", 17, 3),
        ]
        now = datetime(2026, 12, 30, 20, 5, tzinfo=aw.KYIV)
        row = aw._chronicle_item_build("kharkiv-primary", "kharkiv", pool, now, {}, None, pool)
        assert row is None
    finally:
        aw.set_fact_checker(None)
        obj.set_site_articles_fetcher(None)


def test_merge_duplicate_events_combines_same_event_and_keeps_distinct_crimes_separate():
    start = datetime(2026, 12, 31, 8, 0, tzinfo=aw.KYIV)
    ev_strike1 = {
        "id": "b1", "kind": "attack", "dt": datetime(2026, 12, 31, 13, 45, tzinfo=aw.KYIV),
        "time_str": "13:45", "source_label": "Ігор Терехов", "photo_url": "", "photo_cap": "",
        "summary_hint": "Дрон ударив по авто у Немишлянському районі",
        "posts": [_item("s1", "Зафіксовано влучання дрона у Немишлянському районі",
                        "Російський дрон ударив по авто в Немишлянському районі Харкова.", 13, 45, day=31)],
    }
    ev_strike2 = {
        "id": "b2", "kind": "attack", "dt": datetime(2026, 12, 31, 14, 51, tzinfo=aw.KYIV),
        "time_str": "14:51", "source_label": "Ігор Терехов", "photo_url": "", "photo_cap": "",
        "summary_hint": "Повторний удар по Немишлянському району",
        "posts": [_item("s2", "Ворог завдав повторного удару дроном у Немишлянському районі",
                        "Повторне влучання бойового дрона у те саме місце Немишлянського району.", 14, 51, day=31)],
    }
    ev_strike3 = {
        "id": "b3", "kind": "attack", "dt": datetime(2026, 12, 31, 16, 40, tzinfo=aw.KYIV),
        "time_str": "16:40", "source_label": "Харківська обласна прокуратура",
        "photo_url": "https://example.com/strike.jpg", "photo_cap": "Фото: прокуратура",
        "summary_hint": "Загинув 16-річний хлопець у Немишлянському районі",
        "posts": [_item("s3", "У Харкові внаслідок удару БпЛА в Немишлянському районі загинув 16-річний хлопець",
                        "Загинув 16-річний хлопець, ще двоє людей поранені після удару по авто.", 16, 40, day=31)],
    }
    ev_tree1 = {
        "id": "b4", "kind": "news", "dt": datetime(2026, 12, 31, 9, 28, tzinfo=aw.KYIV),
        "time_str": "09:28", "source_label": "", "photo_url": "https://example.com/tree.jpg", "photo_cap": "",
        "summary_hint": "Ялинку встановили на вежі в Куп’янську",
        "posts": [_item("t1", "Ялинку, прикрашену шевронами, встановили за допомогою БпЛА в Куп’янську",
                        "Військові встановили ялинку на вежі в Куп’янську за допомогою дрона.", 9, 28, day=31)],
    }
    ev_tree2 = {
        "id": "b5", "kind": "news", "dt": datetime(2026, 12, 31, 11, 49, tzinfo=aw.KYIV),
        "time_str": "11:49", "source_label": "", "photo_url": "", "photo_cap": "",
        "summary_hint": "Ялинка над зруйнованим Куп’янськом",
        "posts": [_item("t2", "Ялинка над зруйнованим Куп’янськом: військові підняли дерево дроном на вежу",
                        "У Куп’янську бійці підняли ялинку на вежу за допомогою дрона.", 11, 49, day=31)],
    }
    merged = obj._merge_duplicate_events([ev_strike1, ev_strike2, ev_strike3, ev_tree1, ev_tree2], "kharkiv", start)
    assert len(merged) == 2
    strike_m = next(e for e in merged if e["kind"] == "attack")
    assert len(strike_m["posts"]) == 3
    assert strike_m["photo_url"] == "https://example.com/strike.jpg"

    # Distinct crimes in the same city (Kryvyi Rih) must NOT be merged
    ev_drugs = {
        "id": "b1", "kind": "news", "dt": datetime(2026, 12, 31, 11, 36, tzinfo=aw.KYIV),
        "time_str": "11:36", "source_label": "поліція", "photo_url": "", "photo_cap": "",
        "summary_hint": "Збут наркотиків",
        "posts": [_item("d1", "Слідчі Кривого Рогу повідомили про підозру чоловіку у збуті наркотичних речовин",
                        "У 38-річного чоловіка вилучили понад кілограм канабісу.", 11, 36, day=31)],
    }
    ev_burglary = {
        "id": "b2", "kind": "news", "dt": datetime(2026, 12, 31, 15, 19, tzinfo=aw.KYIV),
        "time_str": "15:19", "source_label": "поліція", "photo_url": "", "photo_cap": "",
        "summary_hint": "Проникнення до житла",
        "posts": [_item("d2", "У Кривому Розі поліцейські повідомили про підозру містянину у проникненні до житла та нападі",
                        "25-річний чоловік пошкодив вікно літньої кухні та вдарив господаря.", 15, 19, day=31)],
    }
    dn_merged = obj._merge_duplicate_events([ev_drugs, ev_burglary], "dnipro", start)
    assert len(dn_merged) == 2


def test_match_site_article_rejects_schedules_and_generic_anchors():
    articles = [
        {
            "title": "Графік відключення світла 31 грудня 2026 для Харкова і Харківської області сьогодні",
            "url": "https://1svobodnyi.kh.ua/grafik-vidklyuchennya-svitla-31-grudnya-2026-dlya-harkova-i-harkivskoyi-oblasti-sogodni/",
        },
        {
            "title": "На станції метро «Історичний музей» у Харкові провели новорічний концерт (Фото)",
            "url": "https://1svobodnyi.kh.ua/na-stantsiyi-metro-istorychnyj-muzej-u-harkovi-provely-novorichnyj-kontsert-foto/",
        },
    ]
    # Outage schedule must NEVER match a drone attack block
    m1 = obj.match_site_article(
        [_item("p1", "У Барвінковому дрон пошкодив енергооб’єкт", "Без світла залишилися 353 абоненти у Харківській області.", 10, 14, day=31)],
        "У Барвінковому після атаки дрона без світла залишилися 353 абоненти",
        ["У Харківській області через удар дрона без світла залишилися 353 абоненти."],
        articles, set(), "kharkiv",
    )
    assert m1 is None

    # Metro concert must NEVER match a transport restoration block
    m2 = obj.match_site_article(
        [_item("p2", "У Харкові відновили рух метро", "Автобус курсував до станції метро Захисників України.", 8, 1, day=31)],
        "У Харкові після знеструмлення відновлювався рух електротранспорту",
        ["Тимчасовий автобус курсував до станції метро «Захисників України»."],
        articles, set(), "kharkiv",
    )
    assert m2 is None

    # Generic geographic anchor like «у Харківській області» must be rejected
    _, linked = obj._inject_link_in_paragraph(
        "Подія сталася у Харківській області сьогодні вранці.",
        "https://1svobodnyi.kh.ua/some-article/",
        "Подія у Харківській області",
        anchor_hint="у Харківській області",
    )
    assert not linked


def test_fix_glued_words_and_preserves_bpla():
    assert obj.fix_glued_words("Постраждалитроє людей: поліцейські Харківщинизадокументували наслідки агресії Рф.") == (
        "Постраждали троє людей: поліцейські Харківщини задокументували наслідки агресії РФ."
    )
    # БпЛА must NOT be split into «Бп ЛА»
    assert "БпЛА" in obj.fix_glued_words("Ялинку встановили за допомогою БпЛА в Куп’янську.")
    assert "Бп ЛА" not in obj.fix_glued_words("Ялинку встановили за допомогою БпЛА в Куп’янську.")


def test_validate_and_repair_paragraphs_fixes_dangling_attribution_and_short_stub():
    paras, issues = obj.validate_and_repair_paragraphs([
        "За даними районної військової адміністрації. У Нікополі поранення дістала 50-річна жінка, її госпіталізували.",
    ])
    assert len(paras) == 1
    assert "адміністрації, у Нікополі" in paras[0]
    assert "адміністрації. У Нікополі" not in paras[0]

    assert obj.is_short_one_sentence(["Міськрада Дніпра нагадала про запуск трамвая № 11."])
    assert not obj.is_short_one_sentence([
        "У Барвінковому внаслідок атаки безпілотника пошкоджені два будинки. Без світла залишилися 353 абоненти.",
    ])
    assert obj.is_routine_minor({
        "title": "Цього дня у Дніпрі запущено трамвай № 11",
        "content_text": "1940 ріку була введена в експлуатацію трамвайна лінія по вулиці.",
    })
    assert obj.is_routine_minor({
        "title": "Обстріли Харкова 31 грудня: де були удари та скільки постраждалих",
        "content_text": "Хроніка обстрілів Харкова за 31 грудня.",
    })


def test_photo_fallback_uses_matched_site_article_image(monkeypatch):
    monkeypatch.setattr(aw, "_chron_ai_call", lambda prompt: json.dumps({
        "blocks": [
            {"id": "b1", "h2": "Біля Визирки зіткнулися вантажівка та легковик",
             "paragraphs": ["Вранці 31 грудня поблизу Визирки зіткнулися вантажівка та легковик. Водій легковика постраждав, повідомили в поліції Одещини."],
             "anchor_hint": "зіткнулися вантажівка та легковик"},
            {"id": "b2", "h2": "Справу про стрілянину на ринку передали до суду",
             "paragraphs": ["До суду скерували справу щодо стрілянини на промтоварному ринку в Одеському районі. Поранення отримала одна людина, повідомили в поліції."],
             "anchor_hint": "стрілянини на промтоварному ринку"},
            {"id": "b3", "h2": "На Одещині повідомили про підозру після вибуху гранати",
             "paragraphs": ["Поліція Одещини повідомила про підозру чоловіку після вибуху гранати у приватному будинку. Чоловіка взяли під варту."],
             "anchor_hint": "вибуху гранати"},
        ],
        "title": "Чим жила Одещина 31 грудня: ДТП біля Визирки та справа про стрілянину",
        "lead": "Основні новини доби на Одещині: ДТП біля Визирки; справу про стрілянину передали до суду.",
    }, ensure_ascii=False))
    monkeypatch.setattr(aw, "_mirror_one", lambda url: url)
    aw.set_fact_checker(lambda kind, title, body, sources: json.dumps({"pass": True, "issues": []}))
    obj.set_site_articles_fetcher(lambda fam, day: [
        {"title": "Поблизу Визирки в Одеському районі зіткнулися вантажівка та легковик",
         "url": "https://times.od.ua/vyzyrka-dtp/", "image": "https://times.od.ua/wp-content/uploads/vyzyrka.jpg"},
        {"title": "Поранення на ринку в Одеському районі: справу про стрілянину передали до суду",
         "url": "https://times.od.ua/rynok-strilyanyna/"},
    ])
    obj.set_article_photo_fetcher(lambda url: "https://times.od.ua/wp-content/uploads/rynok.jpg" if "rynok" in url else "")
    try:
        pool = [
            _item("o1", "Поліцейські встановлюють обставини ДТП в Одеському районі поблизу Визирки",
                  "Автопригода сталася 31 грудня зранку в Одеському районі поблизу села Визирка. Унаслідок зіткнення вантажівки та легковика постраждав водій легкового автомобіля, повідомила поліція Одещини.", 9, 30, day=31, feed_id="tg-police-od", feed_name="Поліція Одещини"),
            _item("o2", "Поліція передала до суду справу про стрілянину на ринку в Одеському районі",
                  "Слідчі поліції Одещини завершили досудове розслідування щодо 31-річного чоловіка, який влаштував стрілянину на промтоварному ринку в Одеському районі. Поранення отримала одна людина.", 10, 45, day=31, feed_id="tg-police-od", feed_name="Поліція Одещини"),
            _item("o3", "На Одещині чоловіку повідомили про підозру після вибуху гранати в будинку",
                  "Поліція Одещини повідомила про підозру 32-річному чоловіку після смертельного вибуху гранати в його будинку в Біляївській громаді.", 11, 15, day=31, feed_id="tg-police-od", feed_name="Поліція Одещини"),
        ]
        now = datetime(2026, 12, 31, 20, 5, tzinfo=aw.KYIV)
        row = aw._chronicle_item_build("odesa-primary", "odesa", pool, now, {}, None, pool)
        assert row is not None
        assert "https://times.od.ua/wp-content/uploads/vyzyrka.jpg" in row["content_html"]
        assert "https://times.od.ua/wp-content/uploads/rynok.jpg" in row["content_html"]
    finally:
        aw.set_fact_checker(None)
        obj.set_site_articles_fetcher(None)
        obj.set_article_photo_fetcher(None)


def test_chronicle_selection_excludes_commentary_and_recaps(monkeypatch):
    opinion = _item("op", "Чи запускатимуть FPV по Харкову з Козачої Лопані: прогноз Коваленка",
                    "Можливість запуску дронів прокоментував військово-політичний оглядач Олександр Коваленко.", 17, 0)
    expert = _item("ex", "Експерт оцінив загрозу для Харкова", "Експерт вважає, що загроза зросте.", 16, 0)
    recap = _item("rc", "Харків у 2026 році: новий рівень загроз",
                  "У 2026 році місто переживало обстріли.", 16, 33, feed_id="2day", feed_name="Харків Тудей")
    actual = _item("ac", "У Салтівському районі Харкова сталася пожежа",
                   "Сьогодні у Салтівському районі горіла квартира, рятувальники загасили вогонь.", 12, 0,
                   feed_id="tg-dsns", feed_name="ДСНС Харківщини")
    forensic = _item("fe", "У Харкові провели судову експертизу після вибуху",
                     "Результати судової експертизи передали слідчим.", 13, 0)
    assert obj.is_commentary(opinion)
    assert obj.is_commentary(expert)
    assert obj.is_recap(recap)
    assert not obj.is_non_event(actual)
    assert not obj.is_non_event(forensic)

    now = datetime(2026, 12, 30, 20, 5, tzinfo=aw.KYIV)
    day, d0, start = aw._chron_window(now)
    pool = [opinion, expert, recap, actual]
    events, _, _ = obj.collect_events("kharkiv-primary", "kharkiv", pool, pool, now, day, d0, start, {}, None)
    keys = {p["key"] for e in events for p in e["posts"]}
    assert actual["key"] in keys
    assert not keys & {opinion["key"], expert["key"], recap["key"]}


def test_official_one_line_stats_only_on_quiet_day(monkeypatch):
    stats = _item("st", "За тиждень на Харківщині розмінували 120 вибухівок",
                  "За тиждень на Харківщині розмінували 120 вибухівок.", 10, 0,
                  feed_id="tg-dsns", feed_name="ДСНС Харківщини")
    media = dict(stats, key="stm", feed_id="dumka", feed_name="DUMKA.MEDIA", publisher="DUMKA.MEDIA")
    assert obj.is_official_one_line_stats(stats)
    assert not obj.is_official_one_line_stats(media)

    actuals = [
        _item("a1", "У Салтівському районі Харкова сталася пожежа",
              "Сьогодні у Салтівському районі горіла квартира, рятувальники загасили вогонь.", 8, 0,
              feed_id="tg-dsns", feed_name="ДСНС Харківщини"),
        _item("a2", "У Харкові відкрили новий пункт незламності",
              "У Харкові сьогодні відкрили новий пункт незламності для мешканців.", 9, 0),
        _item("a3", "На Клочківській зіткнулися автобуси",
              "На Клочківській у Харкові зіткнулися два автобуси, постраждали пасажири.", 11, 0),
        _item("a4", "У Харкові затримали злодія",
              "Поліцейські затримали у Харкові злодія, який обікрав магазин.", 12, 0),
    ]
    monkeypatch.setattr(aw, "_chronicle_attacks", lambda *a, **k: None)
    monkeypatch.setattr(aw, "select_daily_news", lambda pool, *a, **k: list(pool))
    monkeypatch.setattr(aw, "chronicle_later_updates", lambda *a, **k: [])
    now = datetime(2026, 12, 30, 20, 5, tzinfo=aw.KYIV)
    day, d0, start = aw._chron_window(now)

    quiet, _, _ = obj.collect_events("kharkiv-primary", "kharkiv", [actuals[0], stats], [actuals[0], stats],
                                     now, day, d0, start, {}, None)
    assert stats["key"] in {p["key"] for e in quiet for p in e["posts"]}
    busy_pool = actuals + [stats]
    busy, _, _ = obj.collect_events("kharkiv-primary", "kharkiv", busy_pool, busy_pool,
                                    now, day, d0, start, {}, None)
    assert stats["key"] not in {p["key"] for e in busy for p in e["posts"]}


def test_prefers_our_site_photo_over_competitor_photo(monkeypatch):
    monkeypatch.setattr(aw, "_mirror_one", lambda u: u)
    competitor = _item("c1", "У Куп’янську військові встановили ялинку на вежі",
                       "Військові встановили ялинку на вежі в Куп’янську.", 9, 28,
                       feed_id="objectiv", img="https://example.com/competitor.jpg")
    competitor["publisher"] = "МГ «Обʼєктив»"
    official = _item("c2", "У Куп’янську військові встановили ялинку на вежі",
                     "Військові встановили ялинку на вежі в Куп’янську.", 9, 30,
                     feed_id="tg-synegubov", img="https://example.com/official.jpg")
    official["publisher"] = "Харківська ОВА"
    url, cap = obj._pick_event_photo([competitor], "kharkiv")
    assert url == "https://example.com/competitor.jpg"
    assert obj._event_photo_is_competitor({"photo_url": url, "photo_cap": cap, "posts": [competitor]})
    url2, cap2 = obj._pick_event_photo([competitor, official], "kharkiv")
    assert url2 == "https://example.com/official.jpg"
    assert not obj._event_photo_is_competitor({"photo_url": url2, "photo_cap": cap2, "posts": [competitor, official]})

    competitor2 = _item("c3", "У Харкові горіла квартира у Салтівському районі",
                        "У Харкові горіла квартира у Салтівському районі, загинула жінка.", 17, 0,
                        feed_id="2day", img="https://example.com/competitor2.jpg")
    competitor2["publisher"] = "Харків Тудей"
    now = datetime(2026, 12, 30, 20, 5, tzinfo=aw.KYIV)
    events = []
    for i, p in enumerate([competitor, competitor2], 1):
        pu, pc = obj._pick_event_photo([p], "kharkiv")
        dt = aw._item_dt(p)
        e = {"id": f"b{i}", "kind": "news", "dt": dt, "time_str": dt.astimezone(aw.KYIV).strftime("%H:%M"),
             "posts": [p], "source_label": "", "photo_url": pu, "photo_cap": pc, "summary_hint": p["title"]}
        e["sources_text"] = obj._format_event_sources(e, "kharkiv")
        events.append(e)
    monkeypatch.setattr(obj, "collect_events", lambda *a, **k: (events, [], []))
    monkeypatch.setattr(obj, "_generate_blocks_llm", lambda *a, **k: {
        "b1": {"h2": competitor["title"], "paragraphs": ["Військові встановили ялинку на вежі в Куп’янську. Дерево підняли за допомогою дрона."], "anchor_hint": ""},
        "b2": {"h2": competitor2["title"], "paragraphs": ["У Харкові горіла квартира у Салтівському районі. Під час пожежі загинула жінка."], "anchor_hint": ""},
    })
    monkeypatch.setattr(obj, "_generate_head_llm", lambda *a, **k: ("Головне за день у Харкові", "Основні новини доби."))
    monkeypatch.setattr(aw, "fact_check_active", lambda: False)
    obj.set_site_articles_fetcher(lambda fam, day: [
        {"title": "У Куп’янську військові встановили ялинку на вежі",
         "url": "https://1svobodnyi.kh.ua/tree/", "image": "https://1svobodnyi.kh.ua/wp-content/uploads/tree.jpg"},
    ])
    obj.set_article_photo_fetcher(lambda u: "")
    try:
        row = obj.build_objectiv_chronicle("kharkiv", "kharkiv", [], now, {}, None, [])
        assert row is not None
        out = row["content_html"]
        assert "https://1svobodnyi.kh.ua/wp-content/uploads/tree.jpg" in out
        assert "https://example.com/competitor.jpg" not in out
        # Without our own article, the remaining source photo is still allowed.
        assert "https://example.com/competitor2.jpg" in out
    finally:
        obj.set_site_articles_fetcher(None)
        obj.set_article_photo_fetcher(None)


def test_anchor_does_not_end_on_transitive_verb():
    inner, ok = obj._inject_link_in_paragraph(
        "Верховний Суд залишив без змін вирок харків’янину.",
        "https://1svobodnyi.kh.ua/court/",
        "Верховний Суд залишив у силі 15 років за держзраду",
    )
    assert ok
    assert ">Верховний Суд залишив без змін вирок</a>" in inner


def _dnipro_attack_post():
    return _item(
        "nikopol", "На Нікопольщині одна людина загинула та одна поранена — розпочато провадження",
        "За підсумками ранкового огляду: увечері 29 грудня російські війська завдали удару по Нікопольському району FPV-дронами. "
        "Унаслідок атаки одна людина загинула, ще одна зазнала поранень. Прокуратура розпочала кримінальні провадження.",
        7, 32, feed_id="tg-prokuratura", feed_name="Дніпропетровська обласна прокуратура",
    )


def test_attacks_and_official_casualties_survive_opinion_and_recap_filters(monkeypatch):
    attack = _dnipro_attack_post()
    assert obj._RECAP_LEAD_RE.search(attack["content_text"])
    assert not obj.is_recap(attack)
    assert not obj.is_commentary(attack)

    official = _item(
        "cas", "Підсумки ранку: на Нікопольщині одна людина поранена",
        "За підсумками ранку на Нікопольщині одна людина загинула, ще одна поранена.",
        8, 0, feed_id="tg-oda", feed_name="Дніпропетровська ОВА",
    )
    assert not obj.is_non_event(official)

    opinion = _item("op2", "Чи запускатимуть FPV по Харкову з Козачої Лопані: прогноз Коваленка",
                    "Оглядач Коваленко оцінив загрозу для Харкова.", 17, 0)
    recap = _item("rc2", "Підсумки року: Харків у 2026 році пережив обстріли",
                  "У 2026 році російські дрони атакували Харків, загинули люди.", 16, 33,
                  feed_id="tg-oda", feed_name="Харківська ОВА")
    assert obj.is_commentary(opinion)
    assert obj.is_recap(recap)

    monkeypatch.setattr(aw, "_chronicle_attacks", lambda *a, **k: None)
    monkeypatch.setattr(aw, "select_daily_news", lambda pool, *a, **k: list(pool))
    monkeypatch.setattr(aw, "chronicle_later_updates", lambda *a, **k: [])
    now = datetime(2026, 12, 30, 20, 5, tzinfo=aw.KYIV)
    day, d0, start = aw._chron_window(now)
    pool = [attack, opinion, recap]
    events, _, _ = obj.collect_events("dnipro-primary", "dnipro", pool, pool, now, day, d0, start, {}, None)
    keys = {p["key"] for e in events for p in e["posts"]}
    assert attack["key"] in keys
    assert not keys & {opinion["key"], recap["key"]}


@pytest.mark.parametrize("rescue_passes", [True, False])
def test_dnipro_attack_gets_final_checked_repair_before_dropping(monkeypatch, rescue_passes):
    attack = _dnipro_attack_post()

    def event(i, p, kind):
        dt = aw._item_dt(p)
        e = {"id": f"b{i}", "kind": kind, "dt": dt,
             "time_str": dt.astimezone(aw.KYIV).strftime("%H:%M"),
             "posts": [p], "source_label": "", "photo_url": "", "photo_cap": "",
             "summary_hint": p["title"]}
        e["sources_text"] = obj._format_event_sources(e, "dnipro")
        return e

    other = _item("other", "У Дніпрі відкрили новий сквер",
                  "У Дніпрі відкрили новий сквер для мешканців. Там висадили дерева.", 12, 0)
    third = _item("third", "У Кривому Розі поліція затримала злодія",
                  "У Кривому Розі поліція затримала злодія. Його підозрюють у крадіжці з магазину.", 13, 0)
    events = [event(1, attack, "attack"), event(2, other, "news"), event(3, third, "news")]
    initial = "Атака на Нікопольщині: початковий варіант"
    final = "Увечері 29 грудня на Нікопольщині загинула людина через удар дронів"
    final_paras = [
        "Увечері 29 грудня російські війська завдали удару по Нікопольському району FPV-дронами.",
        "Унаслідок атаки одна людина загинула, ще одна зазнала поранень, а прокуратура розпочала кримінальні провадження.",
    ]
    monkeypatch.setattr(obj, "collect_events", lambda *a, **k: (events, [], []))
    monkeypatch.setattr(obj, "_generate_blocks_llm", lambda *a, **k: {
        "b1": {"h2": initial, "paragraphs": final_paras, "anchor_hint": ""},
        "b2": {"h2": other["title"], "paragraphs": [other["content_text"]], "anchor_hint": ""},
        "b3": {"h2": third["title"], "paragraphs": [third["content_text"]], "anchor_hint": ""},
    })
    monkeypatch.setattr(obj, "_generate_head_llm", lambda *a, **k: ("Головне за день у Дніпрі", "Основні новини доби."))
    repairs = []

    def fake_repair(ev, h2, paragraphs, issues, family, day):
        repairs.append(h2)
        if len(repairs) == 1:
            return {"h2": "Невдала перша правка про атаку", "paragraphs": ["За даними адміністрації, де сталася пожежа."], "anchor_hint": ""}
        return {"h2": final, "paragraphs": final_paras, "anchor_hint": ""}

    monkeypatch.setattr(obj, "_repair_block_llm", fake_repair)

    def checker(kind, title, body, sources):
        if title in (initial, "Невдала перша правка про атаку") or (title == final and not rescue_passes):
            return {"pass": False, "issues": ["Перевірка відхилила блок про атаку"]}
        return {"pass": True, "issues": []}

    aw.set_fact_checker(checker)
    obj.set_site_articles_fetcher(lambda fam, day: [])
    try:
        now = datetime(2026, 12, 30, 20, 5, tzinfo=aw.KYIV)
        row = obj.build_objectiv_chronicle("dnipro-primary", "dnipro", [], now, {}, None, [])
        assert row is not None
        assert len(repairs) == 2
        assert (final in row["content_html"]) == rescue_passes
        assert initial not in row["content_html"]
    finally:
        aw.set_fact_checker(None)
        obj.set_site_articles_fetcher(None)


def test_anchor_is_contiguous_natural_noun_phrase():
    art = {"url": "https://1svobodnyi.kh.ua/tree/",
           "title": "Ялинку на вежі в Куп’янську військові встановили за допомогою бомбера Nemesis"}
    out, url = obj.inject_block_link(
        ["Бійці 2-го батальйону охорони встановили на вежі в Куп’янську ялинку, прикрашену шевронами підрозділів."],
        art, anchor_hint="вежі в Куп’янську ялинку",
    )
    assert url == art["url"]
    assert "встановили ялинку на вежі в Куп’янську, прикрашену" in re.sub(r"</?a[^>]*>", "", out[0])
    anchor = re.search(r"<a [^>]*>(.*?)</a>", out[0]).group(1)
    assert anchor in ("ялинку на вежі", "ялинку на вежі в Куп’янську", "встановили ялинку на вежі",
                      "встановили ялинку на вежі в Куп’янську", "встановили ялинку")

    # When the text cannot be reordered, use an existing noun phrase.
    out2, url2 = obj.inject_block_link(
        ["У Кривому Розі чоловіку повідомили про підозру в незаконному проникненні до житла."],
        {"url": "https://bloggers.dp.ua/home/", "title": "Проник до оселі й побив господаря: у Кривому Розі чоловіку повідомили про підозру"},
    )
    assert url2 == "https://bloggers.dp.ua/home/"
    assert "незаконному проникненні до житла" in out2[0]


def test_editorial_anchor_renders_full_chronicle(monkeypatch):
    monkeypatch.setenv("CHRONICLE_ANCHOR_TEST", "1")
    original = obj.build_objectiv_chronicle

    def wrapped(*args, **kwargs):
        ai = aw._chron_ai_call

        def editor(prompt):
            if prompt.startswith("Ти редактор українських новин. Для кожного блоку"):
                req = json.loads(prompt.split("Нумерація з нуля.", 1)[1].strip())
                links = []
                for item in req:
                    text = item["paragraphs"][0]
                    if "вантажівка та легковик" in text:
                        links.append({"id": item["id"], "paragraph": 0, "text": text,
                                      "anchor": "вантажівка та легковик"})
                return json.dumps({"links": links}, ensure_ascii=False)
            return ai(prompt)

        with monkeypatch.context() as m:
            m.setattr(aw, "_chron_ai_call", editor)
            row = original(*args, **kwargs)
            assert row is not None
            assert '<a href="https://times.od.ua/vyzyrka-dtp/">вантажівка та легковик</a>' in row["content_html"]
            return row

    monkeypatch.setattr(obj, "build_objectiv_chronicle", wrapped)
    test_photo_fallback_uses_matched_site_article_image(monkeypatch)
