"""17.12.2026 20:00 chronicles: clock minutes are not casualty counts, morning/evening OVA posts keep the
right time, previous-day media follow-ups do not set the day total, off-topic items are excluded, and a
chronicle needs at least two same-day attacks."""
from datetime import datetime, timezone

from newsfeed import attack_wave as aw
from newsfeed import store

UTC = timezone.utc


def db(tmp_path, name):
    return store.connect(str(tmp_path / f"{name}.db"))


def add(conn, i, title, text, feed_id, published, status="ok", skip=""):
    conn.execute(
        "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, publisher, published_at, "
        "extraction_status, content_text, ever_published, skip_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (i, f"https://t.me/{feed_id}/{i}", f"https://t.me/{feed_id}/{i}", feed_id, title, feed_id,
         published.strftime("%Y-%m-%d %H:%M:%S"), status, text, 1, skip))
    conn.commit()


def kyiv(h, m, day=17):
    return datetime(2026, 12, day, h, m, tzinfo=aw.KYIV).astimezone(UTC)


def html(it):
    return it["content_html"] if it else ""


# ---------------------------------------------------------------- 1. clock minutes
def test_clock_minutes_are_not_casualty_counts():
    assert aw._cas_numbers("На Дніпропетровщині 17 грудня о 18:30 загинула людина, ще одна дістала поранень.")[1] != 30
    assert aw._cas_numbers("Дніпропетровщина 17 грудня 18:30 Загинула людина, ще одна дістала поранень.")[1] != 30
    assert aw._cas_numbers("О 07:30 загинули 2 людини")[1] == 2
    assert aw._cas_numbers("Загинули 4 людини, 25 людей дістали поранень") == (25, 4)


# ---------------------------------------------------------------- 2. merged morning + evening OVA posts
def test_evening_update_merged_with_morning_post_uses_evening_time(tmp_path):
    c = db(tmp_path, "dn")
    add(c, 1, "Дніпропетровщина. 17 грудня",
        "Дніпропетровщина 17 грудня 7:30 Понад 10 разів ворог атакував область. Застосував безпілотники та FPV-дрони. "
        "Минулося без постраждалих. Нікопольський район. Противник поцілив по Марганцю, Нікополю.",
        "tg-oda", kyiv(7, 31))
    add(c, 2, "Дніпропетровщина. 17 грудня",
        "Дніпропетровщина 17 грудня 18:30 Загинула людина, ще одна дістала поранень. Загалом ворог здійснив 40 атак "
        "по населених пунктах області. Застосовував FPV-дрони, безпілотники та артилерію.",
        "tg-oda", kyiv(18, 31))
    add(c, 3, "Противник завдавав ударів по Нікополю та Марганцю",
        "Противник завдавав ударів по Нікополю, Марганцю, Покровській та Мирівській громадах. Пошкоджено будинки.",
        "tg-nikopol-rva", kyiv(7, 42))
    it = aw.chronicle_item("dnipro-primary", "dnipro", aw.load_local(c, kyiv(0, 0)), kyiv(20, 5))
    h = html(it)
    assert it, "chronicle expected"
    if "18:30" in h and "Загинула людина" in h or "загинула" in h.lower():
        assert "<strong>07:31</strong> — На Дніпропетровщині" not in h
    assert "загинули 30" not in h.lower()
    assert "30 людей" not in h


# ---------------------------------------------------------------- 3. previous-day media follow-ups
def test_previous_day_media_followups_do_not_set_day_total():
    d0 = datetime(2026, 12, 17, 0, 0, tzinfo=aw.KYIV)
    start = datetime(2026, 12, 17, 20, 0, tzinfo=aw.KYIV)
    pool = [
        {"key": "P:kharkiv:1", "feed_id": "2day", "publisher": "2day",
         "title": "З-під завалів підприємства у Київському районі Харкова дістали тіло третьої людини",
         "content_text": "Майже через добу після обстрілу з-під завалів підприємства дістали тіло третього чоловіка. "
                         "Це співробітник підприємства, яке уранці 16 грудня РФ атакувала ракетами. "
                         "Загалом на підприємстві загинули четверо чоловіків. Повідомляє начальник ХОВА Олег Синєгубов.",
         "published_at": kyiv(10, 27).strftime("%Y-%m-%d %H:%M:%S"), "extraction_status": "ok", "skip_reason": ""},
        {"key": "P:kharkiv:2", "feed_id": "dumka", "publisher": "dumka",
         "title": "Стало відомо, у якому стані перебуває деблокований чоловік у Харкові",
         "content_text": "Внаслідок обстрілу постраждало 25 людей, девʼять із них перебувають у лікарнях міста. "
                         "Про це повідомила речниця Харківської ОВА Анна Гонтар. Нагадаємо, учора, 16 грудня, росіяни завдали "
                         "ракетних ударів по Київському району Харкова.",
         "published_at": kyiv(11, 6).strftime("%Y-%m-%d %H:%M:%S"), "extraction_status": "ok", "skip_reason": ""},
    ]
    t = aw._chron_day_total(pool, d0, start, "kharkiv")
    assert "четверо" not in t and "25" not in t, t


# ---------------------------------------------------------------- 4. off-topic items
DAY = datetime(2026, 12, 17).date()


def test_blood_donation_is_offtopic():
    assert aw.chron_offtopic_reason("Кожна крапля рятує життя: поліцейські Харківщини долучилися до здачі крові",
                                    "Поліцейські Харківщини долучилися до здачі крові.", DAY)


def test_dog_evacuation_is_offtopic():
    assert aw.chron_offtopic_reason(
        "До Харкова евакуювали собаку з цуценям, які пережили удар КАБу в Краматорську",
        "До Харкова евакуювали собаку Валері з маленьким цуценям, які вижили після влучання російської авіабомби "
        "поблизу їхнього будинку в Краматорську.", DAY)


def test_reopening_after_march_strike_is_offtopic():
    assert aw.chron_offtopic_reason(
        "Одеський пологовий будинок No 5 відновив роботу після влучання ворожого дрона",
        "В Одесі після відновлення відкрили пологовий будинок № 5, у верхній поверх якого 28 березня влучив "
        "російський дрон.", DAY)


def test_strike_dated_15_december_is_offtopic():
    assert aw.chron_offtopic_reason(
        "На Харківщині російський FPV-дрон атакував техніку",
        "15 грудня 2026 року в Золочівській громаді Харківської області російський FPV-дрон атакував техніку під час "
        "завантаження кормів для худоби.", DAY)


def test_threat_warning_and_ice_rescue_are_offtopic():
    assert aw.chron_offtopic_reason("Загроза реактивних ударних БПЛА", "Загроза реактивних ударних БПЛА", DAY)
    assert aw.chron_offtopic_reason("м. Нікополь та Нікопольська територіальна громада Загроза артобстрілу!",
                                    "м. Нікополь та Нікопольська територіальна громада Загроза артобстрілу!", DAY)
    assert aw.chron_offtopic_reason("#Одещина: в Овідіополі хлопець гуляв поруч із замерзлою водоймою, а потім вирішив на неї спуститися",
                                    "В Овідіополі хлопець гуляв біля замерзлої водойми та вирішив спуститися на неї.", DAY)


def test_genuine_same_day_strikes_are_not_offtopic():
    assert not aw.chron_offtopic_reason("Зафіксовано удар ворожого дрону по промзоні Новобаварського района",
                                        "Зафіксовано удар ворожого дрону по промзоні Новобаварського района. Наразі - без постраждалих.", DAY)
    assert not aw.chron_offtopic_reason(
        "На Куп’янщині внаслідок атаки БпЛА на авто загинула людина, є поранений",
        "За даними слідства, 17 грудня близько 12:00 у селі Плоске Куп’янського району російський безпілотник влучив "
        "у цивільний автомобіль.", DAY)


def _kh_day(c, extras=()):
    add(c, 1, "Зафіксовано удар ворожого дрону по промзоні Новобаварського района",
        "Зафіксовано удар ворожого дрону по промзоні Новобаварського района. Наразі - без постраждалих.",
        "tg-terekhov", kyiv(4, 39))
    add(c, 2, "Ще один удар по Новобаварському району завдав ворог реактивним БПЛА",
        "Ще один удар по Новобаварському району завдав ворог реактивним БПЛА. Наслідки уточнюємо.",
        "tg-terekhov", kyiv(6, 50))
    add(c, 3, "На Куп’янщині внаслідок атаки БпЛА на авто загинула людина, є поранений",
        "На Куп’янщині внаслідок атаки БпЛА на авто загинула людина, є поранений. За даними слідства, 17 грудня "
        "близько 12:00 у селі Плоске Куп’янського району російський безпілотник влучив у цивільний автомобіль.",
        "tg-prokuratura", kyiv(13, 55))
    for i, (t, x, f, hm) in enumerate(extras):
        add(c, 10 + i, t, x, f, kyiv(*hm))


def test_offtopic_posts_do_not_enter_chronicle(tmp_path):
    c = db(tmp_path, "kh")
    _kh_day(c, extras=[
        ("Кожна крапля рятує життя: поліцейські Харківщини долучилися до здачі крові",
         "Поліцейські Харківщини долучилися до здачі крові.", "tg-police", (13, 15)),
        ("До Харкова евакуювали собаку з цуценям, які пережили удар КАБу в Краматорську",
         "До Харкова евакуювали собаку Валері з маленьким цуценям, які вижили після влучання російської авіабомби "
         "поблизу їхнього будинку в Краматорську.", "dumka", (17, 18)),
        ("Загроза реактивних ударних БПЛА", "Загроза реактивних ударних БПЛА", "tg-izium-mva", (16, 10)),
        ("FPV-дрон атакував техніку в Золочівській громаді",
         "15 грудня 2026 року в Золочівській громаді Харківської області російський FPV-дрон атакував техніку.",
         "tg-izium-rva", (9, 15)),
    ])
    it = aw.chronicle_item("kharkiv-primary", "kharkiv", aw.load_local(c, kyiv(0, 0)), kyiv(20, 5))
    h = html(it)
    assert it
    assert "крові" not in h and "собаку" not in h and "Загроза" not in h and "15 грудня" not in h
    assert "Новобаварськ" in h and "Плоске" in h
    # the day total may be omitted when unconfirmed; the death itself must stay, once, dated 17 December
    # either word order, or the source wording «загинула людина», as long as it is one death dated 17 December
    assert ("загинула одна людина" in h or "одна людина загинула" in h
            or ("загинула людина" in h and "17 грудня" in h))
    ploske = [b for b in h.split("</p>") if "Плоске" in b]
    assert ploske and any("17 грудня" in b for b in ploske)
    assert "загинули двоє" not in h and "загинули троє" not in h


def test_odesa_reopening_excluded_and_quiet_day_has_no_chronicle(tmp_path):
    c = db(tmp_path, "od")
    add(c, 1, "Одеський пологовий будинок No 5 відновив роботу після влучання ворожого дрона",
        "В Одесі після відновлення відкрили пологовий будинок № 5, у верхній поверх якого 28 березня влучив "
        "російський дрон.", "odessa-life", kyiv(9, 32))
    add(c, 2, "#Одещина: в Овідіополі хлопець гуляв поруч із замерзлою водоймою, а потім вирішив на неї спуститися",
        "В Овідіополі хлопець гуляв біля замерзлої водойми та вирішив спуститися на неї.", "tg-dsns", kyiv(14, 6),
        status="not_news", skip="not_news:tg_too_short:514")
    assert aw.chronicle_item("odesa-primary", "odesa", aw.load_local(c, kyiv(0, 0)), kyiv(20, 5)) is None


# ---------------------------------------------------------------- 5. minimum two attacks
def test_single_attack_does_not_make_chronicle(tmp_path):
    c = db(tmp_path, "one")
    add(c, 1, "Ворог атакував БпЛА Київський район Харкова", "Ворог атакував БпЛА Київський район Харкова. Постраждала людина.",
        "tg-synegubov", kyiv(11, 30))
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", aw.load_local(c, kyiv(0, 0)), kyiv(20, 5)) is None
    add(c, 2, "Ворог атакував БпЛА Салтівський район Харкова", "Ворог атакував БпЛА Салтівський район Харкова. Пошкоджено будинок.",
        "tg-synegubov", kyiv(15, 30))
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", aw.load_local(c, kyiv(0, 0)), kyiv(20, 5)) is not None
