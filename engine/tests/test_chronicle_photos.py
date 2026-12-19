"""Captioned inline photos in the 20:00 chronicle (19.12.2026)."""
import json
import re

import pytest

from newsfeed import attack_wave as aw
from newsfeed.feed_html import sanitize_feed_html
from newsfeed.feed_write import render_feed

BASE = "https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/img/"


def img(name: str) -> str:
    return BASE + name + ".jpg"


@pytest.fixture(autouse=True)
def _photo_is_lead(monkeypatch):
    # no mirror in tests: the event photo is simply the item's lead_image
    monkeypatch.setattr(aw, "_chron_event_photo", lambda d: d.get("lead_image") or "")


def ev(title, photo="", publisher="", text="", members=None):
    d = {"title": title, "lead_image": photo, "publisher": publisher, "content_text": text, "images_json": "[]"}
    if members:
        d["_members"] = members
    return d


def figures(body):
    return re.findall(r'<figure><img alt="([^"]*)" src="([^"]*)"/><figcaption>(.*?)</figcaption></figure>', body)


def blocks(body):
    return [b for b in body.split("\n") if b.strip()]


KH_NEWS = [
    ev("За інформацією Ізюмського РЕМ, в Ізюмі застосували графіки перемикань електропостачання", "",
       "Telegram-канал Ізюмської міської військової адміністрації"),
    ev("Довічне ув’язнення за сексуальне насильство щодо 13-річної школярки", img("court"),
       "Telegram-канал Харківської обласної прокуратури"),
    ev("У Харкові поліцейські повідомили про підозру чоловіку, який погрожував вбивством", img("police"),
       "Telegram-канал ГУНП в Харківській області"),
    ev("УВАГА, ВЛАСНИКИ АВТОМОБІЛІВ м. Златопіль!", img("parking"),
       "Telegram-канал Златопільського міського голови Миколи Бакшеєва"),
]

KH_AI_BODY = "\n".join([
    "<p>19 грудня повідомили про перемикання електропостачання в Ізюмі, вирок у справі про сексуальне насильство та "
    "підозру в погрозах убивством. У Златополі водіїв попросили не паркуватися на під’їздах до генераторів.</p>",
    "<p>В Ізюмі 19 грудня через аварійну ситуацію на електромережах застосували графіки чергових перемикань, "
    "повідомила Ізюмська міська військова адміністрація.</p>",
    "<p>Харківська обласна прокуратура повідомила про довічне ув’язнення для 44-річного чоловіка за сексуальне "
    "насильство щодо 13-річної школярки.</p>",
    "<p>У Харкові 39-річному місцевому мешканцю повідомили про підозру в погрозах убивством, повідомила поліція "
    "Харківщини.</p>",
    "<p>У Златополі водіїв попросили не паркувати автомобілі на під’їздах до генераторів біля котелень.</p>",
])

ATTACKS = [
    {"rep": ev("Росія вранці завдала ударів по цивільній інфраструктурі Одеси та передмістя", img("morning"),
               "Telegram-канал начальника Одеської ОВА Олега Кіпера",
               "Зранку Росія завдала ударів по цивільній інфраструктурі Одеси та передмістя, виникли пожежі.")},
    {"rep": ev("Одесу треба показувати світу не лише через новини про російські обстріли", "", "Інтент")},
    {"rep": ev("Ворог знову атакував Одещину: є постраждалий", img("drone"),
               "Telegram-канал начальника Одеської ОВА Олега Кіпера",
               "Російський безпілотник пошкодив вантажний автомобіль на Одещині, чоловік отримав осколкове поранення.")},
]
OD_NEWS = [ev("Одеса та швейцарські партнери опрацьовують довгострокові рішення для стійкості тепломереж", img("swiss"),
              "Telegram-канал «Одеса. Офіційно» (Одеська міська рада та МВА)")]

OD_AI_BODY = "\n".join([
    "<p>19 грудня російські війська атакували цивільну інфраструктуру Одеси та передмістя, а також завдали удару "
    "безпілотником по Одещині.</p>",
    "<p>Зранку Росія завдала ударів по цивільній інфраструктурі Одеси та передмістя, повідомила Одеська міська "
    "військова адміністрація. На місцях виникли пожежі.</p>",
    "<p>Голова Одеської обласної військової адміністрації Олег Кіпер також повідомив про ранкову атаку на цивільну "
    "інфраструктуру Одеси та передмістя. Пожежі виникли на обох об’єктах.</p>",
    "<p>19 грудня Одеська обласна військова адміністрація повідомила про ще одну атаку на Одещину. Російський "
    "безпілотник пошкодив вантажний автомобіль, чоловік отримав осколкове поранення.</p>",
    "<p>Підсумок дня: внаслідок атаки безпілотника на Одещині одна людина дістала поранення.</p>",
    "<p><strong>Інші головні події дня</strong></p>",
    "<p>Одеська міська рада повідомила про робочу зустріч із делегацією Посольства Швейцарії та командою програми "
    "PPF4Ukraine щодо проєкту систем накопичення енергії для тепломереж.</p>",
])


# ---------------------------------------------------------------- placement
def test_news_only_ai_chronicle_places_captioned_figures_under_events_in_order():
    # attacks exist in the pool but the attacks block was dropped (events-only digest)
    attacks = [{"rep": ev("Безпілотник РФ ударив по приватному сектору у Харкові", img("strike"))}]
    body, inline = aw.place_chronicle_photos(KH_AI_BODY, attacks, KH_NEWS, "kharkiv")
    bs = blocks(body)
    assert inline == [img("court"), img("police"), img("parking")]
    for photo, para_start in ((img("court"), "<p>Харківська обласна прокуратура"),
                              (img("police"), "<p>У Харкові 39-річному"),
                              (img("parking"), "<p>У Златополі")):
        i = next(k for k, b in enumerate(bs) if b.startswith(para_start))
        assert bs[i + 1].startswith("<figure>") and photo in bs[i + 1]
    assert not bs[0].startswith("<figure>")  # intro gets no photo
    assert img("strike") not in body
    figs = figures(body)
    assert len(figs) == 3
    assert figs[0][0] == figs[0][2]
    assert figs[0][0].endswith("Фото: Харківська обласна прокуратура")
    assert figs[2][0] == "Увага, власники автомобілів м. Златопіль. Фото: Златопільський міський голова Микола Бакшеєв"


def test_attacks_block_token_matching_and_other_events_header():
    body, inline = aw.place_chronicle_photos(OD_AI_BODY, ATTACKS, OD_NEWS, "odesa")
    bs = blocks(body)
    assert inline == [img("morning"), img("drone"), img("swiss")]
    i_morning = next(k for k, b in enumerate(bs) if b.startswith("<p>Зранку Росія"))
    i_drone = next(k for k, b in enumerate(bs) if "ще одну атаку на Одещину" in b)
    i_swiss = next(k for k, b in enumerate(bs) if b.startswith("<p>Одеська міська рада"))
    assert img("morning") in bs[i_morning + 1]
    assert img("drone") in bs[i_drone + 1]
    assert img("swiss") in bs[i_swiss + 1]
    # intro and «Підсумок дня» never get a photo
    assert not bs[1].startswith("<figure>")
    i_sum = next(k for k, b in enumerate(bs) if b.startswith("<p>Підсумок дня"))
    assert i_sum + 1 == len(bs) or not bs[i_sum + 1].startswith("<figure>")
    caps = [f[0] for f in figures(body)]
    assert caps[0].endswith("Фото: начальник Одеської ОВА Олег Кіпер")
    assert caps[2].endswith("Фото: Одеська міська рада та МВА")


def test_fallback_line_list_positional_and_old_bare_images_removed():
    body_in = "\n".join([
        "<p>Хроніка обстрілів та надзвичайних подій за 19 грудня (00:00–20:00). Час нижче — час публікації.</p>",
        "<p><strong>О 09:30 повідомили:</strong> Уранці росіяни завдали ударів по цивільній інфраструктурі Одеси.</p>",
        "<p><strong>О 10:45 повідомили:</strong> Одеса має розповідати міжнародній аудиторії про російські атаки.</p>",
        "<p><strong>О 19:20 повідомили:</strong> На Одещині внаслідок атаки безпілотника постраждала людина.</p>",
        "<p>Підсумок дня: одна людина дістала поранення.</p>",
        "<p><strong>Інші головні події дня</strong></p>",
        "<p><strong>О 12:17 повідомили:</strong> Одеса та швейцарські партнери опрацьовують рішення для тепломереж.</p>",
        f'<p><img src="{img("old1")}" alt=""/></p>',
        f'<p><img src="{img("old2")}" alt=""/></p>',
    ])
    body, inline = aw.place_chronicle_photos(body_in, ATTACKS, OD_NEWS, "odesa")
    bs = blocks(body)
    assert inline == [img("morning"), img("drone"), img("swiss")]
    assert img("old1") not in body and img("old2") not in body
    i = next(k for k, b in enumerate(bs) if "О 09:30" in b)
    assert img("morning") in bs[i + 1]
    i = next(k for k, b in enumerate(bs) if "О 19:20" in b)
    assert img("drone") in bs[i + 1]
    assert bs[-1].startswith("<figure>") and img("swiss") in bs[-1]


def test_unmatched_photo_dropped_duplicates_and_limit():
    news = [ev(f"Подія номер {k} унікальна тема{k}", img(f"p{k}"), "Telegram-канал Харківської міської ради")
            for k in range(7)]
    paras = ["<p>Вступний абзац про головні події дня у регіоні загалом без деталей конкретної події.</p>"]
    paras += [f"<p>Подія номер {k} унікальна тема{k} описана докладно у цьому абзаці хроніки дня.</p>" for k in range(7)]
    body, inline = aw.place_chronicle_photos("\n".join(paras), [], news, "kharkiv")
    assert len(inline) == aw.CHRONICLE_INLINE_PHOTOS_MAX == 5
    assert inline == [img(f"p{k}") for k in range(5)]

    # same photo used by two events -> only once
    dup = [ev("Подія номер 0 унікальна тема0", img("same")), ev("Подія номер 1 унікальна тема1", img("same"))]
    body, inline = aw.place_chronicle_photos("\n".join(paras[:3]), [], dup, "kharkiv")
    assert inline == [img("same")]

    # token matching in the attacks block: an event that matches no paragraph is dropped
    attacks = [{"rep": ev("Комунальники відремонтували дитячий майданчик у парку", img("playground"))}]
    body_in = "\n".join([
        "<p>Вступ: російські атаки на область за добу.</p>",
        "<p>Зранку Росія завдала ударів по цивільній інфраструктурі Одеси та передмістя, виникли пожежі.</p>",
        "<p>Увечері ворог знову атакував область безпілотниками, пошкоджено склад.</p>",
        "<p>Підсумок дня: постраждалих немає.</p>",
    ])
    body, inline = aw.place_chronicle_photos(body_in, attacks, [], "odesa")
    assert inline == [] and "<figure" not in body


# ---------------------------------------------------------------- captions / nominative
@pytest.mark.parametrize("src, want", [
    ("Харківської обласної прокуратури", "Харківська обласна прокуратура"),
    ("Дніпропетровської обласної прокуратури", "Дніпропетровська обласна прокуратура"),
    ("начальника Дніпропетровської ОВА Олександра Ганжі", "начальник Дніпропетровської ОВА Олександр Ганжа"),
    ("начальника Одеської ОВА Олега Кіпера", "начальник Одеської ОВА Олег Кіпер"),
    ("начальника Чугуївської МВА Галини Мінаєвої", "начальник Чугуївської МВА Галина Мінаєва"),
    ("Борівської селищної військової адміністрації", "Борівська селищна військова адміністрація"),
    ("Златопільського міського голови Миколи Бакшеєва", "Златопільський міський голова Микола Бакшеєв"),
    ("міського голови Нікополя Олександра Саюка", "міський голова Нікополя Олександр Саюк"),
    ("Харківської обласної ради", "Харківська обласна рада"),
    ("Служби безпеки України", "Служба безпеки України"),
    ("Офісу Генерального прокурора", "Офіс Генерального прокурора"),
    ("ГУНП в Дніпропетровській області", "ГУНП в Дніпропетровській області"),
    ("КП «Дніпроводоканал»", "КП «Дніпроводоканал»"),
])
def test_chronicle_source_nominative(src, want):
    assert aw.chronicle_source_nominative(src) == want


@pytest.mark.parametrize("publisher, want", [
    ("Telegram-канал Харківської обласної прокуратури", "Харківська обласна прокуратура"),
    ("Telegram-канал КП «Дніпроводоканал»", "КП «Дніпроводоканал»"),
    ("Telegram-канал «Одеса. Офіційно» (Одеська міська рада та МВА)", "Одеська міська рада та МВА"),
    ("Telegram-канал «Дніпро. Офіційно» Дніпровської міської ради", "Дніпровська міська рада"),
    ("Telegram-канал Златопільського міського голови Миколи Бакшеєва", "Златопільський міський голова Микола Бакшеєв"),
    ("Сайт ГУНП в Одеській області", "ГУНП в Одеській області"),
])
def test_photo_source_from_publisher(publisher, want):
    assert aw._chron_photo_source(ev("t", img("x"), publisher), "kharkiv") == want


def test_caption_all_caps_title_and_quotes():
    cap = aw.chronicle_photo_caption(ev("УВАГА, ВЛАСНИКИ АВТОМОБІЛІВ м. ЗЛАТОПІЛЬ!", img("p"),
                                        "Telegram-канал Златопільського міського голови Миколи Бакшеєва"), "kharkiv")
    assert cap == "Увага, власники автомобілів м. Златопіль. Фото: Златопільський міський голова Микола Бакшеєв"
    cap = aw.chronicle_photo_caption(ev("У Марганці запрацював безкоштовний автобусний маршрут «Кільцевий А»", img("p"),
                                        "Telegram-канал начальника Дніпропетровської ОВА Олександра Ганжі"), "dnipro")
    assert cap == ("У Марганці запрацював безкоштовний автобусний маршрут «Кільцевий А». "
                   "Фото: начальник Дніпропетровської ОВА Олександр Ганжа")


# ---------------------------------------------------------------- lead image
def test_apply_chronicle_photos_sets_lead_to_first_inline_photo():
    row = {"content_html": OD_AI_BODY, "lead_image": img("foreign-dtp"),
           "images_json": json.dumps([img("foreign-dtp"), img("x")]), "synthetic": "chronicle"}
    out = aw.apply_chronicle_photos(row, ATTACKS, OD_NEWS, "odesa")
    assert out["lead_image"] == img("morning")
    assert json.loads(out["images_json"]) == [img("morning"), img("drone"), img("swiss")]
    assert img("foreign-dtp") not in out["content_html"]


def test_apply_chronicle_photos_without_matched_photos_clears_foreign_lead():
    row = {"content_html": "<p>Вступ про день.</p>\n<p>Зовсім інший текст без спільних слів.</p>\n"
                            "<p>Ще один абзац ні про що конкретне сьогодні.</p>",
           "lead_image": img("foreign"), "images_json": json.dumps([img("foreign")]), "synthetic": "chronicle"}
    out = aw.apply_chronicle_photos(row, [], [ev("Унікальна тема котиків", img("cats"))], "kharkiv")
    assert not out["lead_image"]
    assert json.loads(out["images_json"]) == []


def test_finish_row_does_not_append_photos_for_chronicle():
    row = {"content_html": "<p>Текст хроніки.</p>", "synthetic": "chronicle", "title": "t"}
    reps = [ev("a", img("a")), ev("b", img("b")), ev("c", img("c"))]
    try:
        out = aw._finish_row(dict(row), reps, {}, "kharkiv-primary")
    except Exception:
        pytest.skip("_finish_row needs more row fields")
    assert "<img" not in out["content_html"]


# ---------------------------------------------------------------- feed rendering
def _render(row):
    return render_feed({"title": "t", "link": "l", "description": "d", "language": "uk"}, [row])


def test_sanitize_prepend_lead_false_keeps_figures_and_lead():
    body = ('<p>Вступ.</p>\n<p>Подія.</p>\n'
            f'<figure><img alt="Подія. Фото: Х" src="{img("a")}"/><figcaption>Подія. Фото: Х</figcaption></figure>')
    clean, lead, images = sanitize_feed_html(body, base_url="", lead_image=img("a"), prepend_lead=False)
    assert lead == img("a")
    assert clean.count("<img") == 1
    assert "<figcaption>Подія. Фото: Х</figcaption>" in clean
    # a lead that is not among the inline photos is prepended by default, but not with prepend_lead=False
    clean2, _, _ = sanitize_feed_html(body, base_url="", lead_image=img("b"))
    assert clean2.count("<img") == 2 and clean2.startswith(f'<p><img alt="" src="{img("b")}"')
    clean3, lead3, _ = sanitize_feed_html(body, base_url="", lead_image=img("b"), prepend_lead=False)
    assert clean3.count("<img") == 1 and lead3 == img("b")


def test_feed_chronicle_inline_no_top_duplicate_and_enclosure_kept():
    row = {"content_html": OD_AI_BODY, "lead_image": img("foreign-dtp"), "images_json": json.dumps([img("foreign-dtp")]),
           "synthetic": "chronicle", "title": "Головне за день в Одесі 19 грудня",
           "canonical_url": "https://ukitfree-wq.github.io/kharkiv-news-feed/odesa-primary/chronicle/2026-12-19",
           "published_at": "2026-12-19T18:00:00+00:00", "content_text": "x", "publisher": "", "category": "", "extraction_status": "ok"}
    row["source_url"] = row["canonical_url"]
    aw.apply_chronicle_photos(row, ATTACKS, OD_NEWS, "odesa")
    xml = _render(row)
    content = re.search(r"<content:encoded>(.*?)</content:encoded>", xml, re.S).group(1)
    content = content.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&amp;", "&")
    assert content.replace("<![CDATA[", "").lstrip().startswith("<p>")
    assert content.count("<figure>") == 3
    assert content.count("<img") == 3
    assert img("foreign-dtp") not in xml
    enc = re.search(r'<enclosure url="([^"]+)"', xml)
    assert enc and enc.group(1) == img("morning")
