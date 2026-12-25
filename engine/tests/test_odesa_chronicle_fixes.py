"""20.12.2026 Odesa: no 20:00 chronicle on a quiet Sunday.
- «каб» matched inside «кабелю» (DTEK cable repair counted as an attack);
- a 45-char meaningful headline (tram routes) was replaced by a body sentence, so the digest headline promised
  trams missing from the text;
- 1 attack (< 2 for the attacks block) + 2 local events (< 3) -> nothing published."""
from datetime import datetime, timezone

import pytest

from newsfeed import attack_wave as aw
from newsfeed import store

UTC = timezone.utc


def kyiv(h, m, day=20):
    return datetime(2026, 12, day, h, m, tzinfo=aw.KYIV).astimezone(UTC)


def add(conn, i, title, text, feed_id, published, status="ok", skip=""):
    conn.execute(
        "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, publisher, published_at, "
        "extraction_status, content_text, ever_published, skip_reason, lead_image) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (i, f"https://t.me/{feed_id}/{i}", f"https://t.me/{feed_id}/{i}", feed_id, title, feed_id,
         published.strftime("%Y-%m-%d %H:%M:%S"), status, text, 1 if status == "ok" else 0, skip, ""))
    conn.commit()


def _pool(c):
    return aw.load_local(c, kyiv(0, 0))


NOT_KAB = ["кабель", "кабелю", "нового кабелю вагою 14 тонн", "кабінет", "кабмін", "Кабмін", "кабіни"]
IS_KAB = ["КАБ", "КАБи", "КАБами", "кабів", "удар КАБ по селу", "росіяни скинули КАБи"]


@pytest.mark.parametrize("text", NOT_KAB)
def test_kab_inside_other_words_is_not_an_attack(text):
    assert not aw._ATTACK_RE.search(text)
    assert not aw._CHRON_ATTACK_RE.search(text)
    assert not aw._CHRON_STRIKE_RE.search(text)
    assert not aw._headline_reports_strike(text + ": деталі")


@pytest.mark.parametrize("text", IS_KAB)
def test_kab_as_a_word_is_an_attack(text):
    assert aw._ATTACK_RE.search(text)
    assert aw._CHRON_ATTACK_RE.search(text)
    assert aw._CHRON_STRIKE_RE.search(text)
    assert aw._headline_reports_strike(text + ": деталі")


def test_dtek_cable_repair_is_not_a_short_official_strike():
    d = {"title": "Одеса: всі домівки знову зі світлом після аварії", "feed_id": "tg-dtek",
         "extraction_status": "not_news", "skip_reason": "not_news:tg_too_short:395",
         "content_text": "Одеса: всі домівки знову зі світлом після аварії\nЗавдяки зусиллям енергетиків ДТЕК вдалося "
                         "повернути світло в оселі всіх 75 тис. родин Київського району Одеси.\nЗа дві доби бригади "
                         "демонтували пошкоджене обладнання, проклали, змонтували й ввели в роботу 4,5 тис. метрів "
                         "нового кабелю вагою 14 тонн."}
    assert not aw._chron_short_official(d)
    assert not aw._chron_allowed(d)


TRAM_TITLE = "21 грудня зміниться рух трамваїв No 1 та No 7"
TRAM_TEXT = ("Шановні пасажири! 21 грудня 2026 року з 09:00 до 17:00 (або до завершення робіт) ДТЕК «Одеські "
             "електромережі» проводитиме ремонтні роботи на електропідстанціях Пересипського району. На час ремонту "
             "будуть знеструмлені тягові підстанції КП «Одесміськелектротранс», які живлять контактну мережу "
             "трамвайних маршрутів № 1 та № 7 на ділянці від Лузанівки до заводу «Центроліт».")


def test_short_meaningful_tram_headline_stays_in_event_line():
    assert len(TRAM_TITLE) == 45
    line = aw._daily_news_line({"title": TRAM_TITLE, "content_text": TRAM_TEXT})
    assert line.startswith(TRAM_TITLE)
    assert "трамва" in line


def test_fallback_title_uses_headline_category_not_body_side_topic():
    day = kyiv(12, 0).astimezone(aw.KYIV).date()
    news = [{"title": TRAM_TITLE, "content_text": TRAM_TEXT},
            {"title": "У Харкові поліцейські повідомили про підозру чоловіку, який ошукав покупців автомобілів на 2 млн грн",
             "content_text": "Слідчі поліції повідомили про підозру 34-річному чоловіку."}]
    t = aw.daily_fallback_title("odesa", day, [], news)
    assert t.startswith(aw.daily_title_prefix("odesa", day))
    assert "трамва" in t.lower() or "підозр" in t.lower()
    assert "комунальні аварії" not in t.lower()


NEWS = [
    (487, "В Одесі провели обʼїзд усіх чотирьох районів у межах контролю за санітарним станом та благоустроєм міських територій",
     'Як повідомив перший заступник Одеського міського голови Олександр Філатов, мета виїзду — разом з керівниками профільних служб, районних адміністрацій та органів самоорганізації населення (ОСН) визначити першочергові маршрути, найбільш проблемні локації та необхідний обсяг ресурсів. Окрему увагу під час інспекції приділили приватному сектору, де відповідальність за чистоту біля домоволодінь несуть самі мешканці, а координацією опікуються органи самоорганізації населення. Зокрема, учасники об’їзду обговорили впорядкування меж прибирання між територіями, що обслуговуються ЖКС, і кварталами приватної забудови. Також розглянули можливість спрямування фінансової підтримки з міського бюджету для найму двірників, які утримуватимуть у належному стані місця загального користування в приватному секторі. Серед ключових проблемних питань залишається низький рівень укладання договорів на вивіз побутових відходів. У міській раді наголошують: кількість контейнерів (альтфатерів), періодичність вивезення та загальний обсяг ресурсів, які залучають сміттєвивізні компанії, напряму залежать від кількості офіційно укладених договорів із мешканцями. Нагадуємо, що відповідно до Правил благоустрою міста Одеси власники приватних будинків, ОСББ та суб’єкти господарювання зобов’язані утримувати в належному санітарному стані закріплені та прилеглі території. Чистота міста — спільна справа влади та громади. Офіційні новини Одеси YouTube-канал Одеси Офіційний сайт Одеси Джерело: Telegram-канал «Одеса. Офіційно» (Одеська міська рада та МВА)', "tg-cityrada", (13, 40), "ok", ""),
    (536, TRAM_TITLE, TRAM_TEXT, "tg-cityrada", (19, 11), "ok", ""),
]
ATTACK = (485, "Масована російська атака півдня Одещини",
          "Масована російська атака півдня Одещини.\nВнаслідок ворожих ударів пошкоджено котельню на території "
          "дитячого санаторію та будівлю магазину.\nПожежі, що виникли, рятувальники оперативно ліквідували. "
          "За попередньою інформацією, постраждалих немає.\nНа місці працюють всі відповідні служби.",
          "tg-kiper", (13, 30), "not_news", "not_news:too_short:284")
DTEK = (529, "Одеса: всі домівки знову зі світлом після аварії",
        "Одеса: всі домівки знову зі світлом після аварії\nЗавдяки титанічним зусиллям енергетиків ДТЕК вдалося "
        "повернути світло в оселі всіх 75 тис. родин Київського району Одеси, що залишилися тимчасово без світла "
        "через аварію на обладнанні.\nЗа дві доби бригади демонтували пошкоджене обладнання, проклали, змонтували "
        "й ввели в роботу 4,5 тис. метрів нового кабелю вагою 14 тонн.",
        "tg-dtek", (18, 5), "not_news", "not_news:tg_too_short:395")


def _quiet(tmp_path, name, attack):
    c = store.connect(str(tmp_path / f"{name}.db"))
    for i, t, x, f, (h, m), st, sk in NEWS + [DTEK] + ([ATTACK] if attack else []):
        add(c, i, t, x, f, kyiv(h, m), st, sk)
    return c


def test_quiet_day_without_attacks_and_two_events_emits_digest(tmp_path):
    c = _quiet(tmp_path, "q0", attack=False)
    it = aw.chronicle_item("odesa-primary", "odesa", _pool(c), kyiv(20, 5))
    assert it is not None
    assert it["title"].startswith(aw.daily_title_prefix("odesa", kyiv(12, 0, day=20).astimezone(aw.KYIV).date()))
    assert len(it["title"]) <= aw.DAILY_TITLE_MAX_HARD
    assert "трамваїв" in it["content_html"] and "благоустроєм" in it["content_html"]
    assert "кабелю" not in it["content_html"]


def test_quiet_day_with_one_attack_and_two_events_emits_digest(tmp_path):
    c = _quiet(tmp_path, "q1", attack=True)
    pool = _pool(c)
    thin = []
    assert aw._chronicle_attacks("odesa-primary", "odesa", pool, kyiv(20, 5), thin_out=thin) is None
    assert len(thin) == 1  # only the real attack, not the DTEK cable repair
    it = aw.chronicle_item("odesa-primary", "odesa", pool, kyiv(20, 5))
    assert it is not None
    body = it["content_html"]
    assert "атака півдня Одещини" in body
    assert "трамваїв" in body and "благоустроєм" in body
    assert "кабелю" not in body
    assert "комунальні аварії" not in it["title"]
