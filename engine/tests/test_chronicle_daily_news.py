"""17.12.2026 «Головне за день»: attacks block + 3-5 other top local events, news-only digest on quiet days,
headline format, filters, attack/news dedup and the fail-closed AI fact-check over attack AND news sources."""
import json
from datetime import datetime, timezone

import pytest

from newsfeed import attack_wave as aw
from newsfeed import store

UTC = timezone.utc


def kyiv(h, m, day=17):
    return datetime(2026, 12, day, h, m, tzinfo=aw.KYIV).astimezone(UTC)


def add(conn, i, title, text, feed_id, published, status="ok", skip="", img=""):
    conn.execute(
        "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, publisher, published_at, "
        "extraction_status, content_text, ever_published, skip_reason, lead_image) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (i, f"https://t.me/{feed_id}/{i}", f"https://t.me/{feed_id}/{i}", feed_id, title, feed_id,
         published.strftime("%Y-%m-%d %H:%M:%S"), status, text, 1 if status == "ok" else 0, skip, img))
    conn.commit()


NEWS = [
    (101, "У Харкові поліцейські повідомили про підозру чоловіку, який ошукав покупців автомобілів на 2 млн грн",
     "Слідчі поліції Харківщини повідомили про підозру 34-річному чоловіку. Він продавав неіснуючі автомобілі через інтернет і "
     "отримав від покупців понад 2 млн грн. Йому загрожує до 12 років позбавлення волі.", "tg-police", (9, 40)),
    (102, "Через аварійні роботи тимчасово припинено водопостачання на вулиці Сумській у Харкові",
     "Через аварійно-ремонтні роботи на водогоні тимчасово припинено водопостачання будинків на вулиці Сумській. "
     "Фахівці КП «Харківводоканал» обіцяють відновити подачу води до вечора.", "tg-vodokanal", (11, 5)),
    (103, "Низка трамваїв і тролейбусів у Харкові тимчасово змінить маршрути 18 грудня",
     "18 грудня з 9:00 до 18:00 трамваї №5 та 8 курсуватимуть до вулиці Мухачова через ремонт контактної мережі. "
     "Про це повідомила Харківська міська рада.", "tg-cityrada", (15, 40)),
    (104, "Організатора наркобізнесу у Харкові засуджено до 9 років ув’язнення",
     "Прокурори довели вину 41-річного харків’янина, який збував психотропи через закладки. Суд призначив йому 9 років "
     "позбавлення волі з конфіскацією майна.", "tg-prokuratura", (16, 20)),
]
FLUFF = [
    (201, "Ти як? Психологи радять, як зберегти спокій під час тривог",
     "Ти як? Ментальне здоров’я важливе: психологи радять говорити з близькими.", "tg-oda", (10, 0)),
    (202, "Вітаємо переможців молодіжного фестивалю реклами", "Вітаємо переможців фестивалю реклами «Креативна орбіта».",
     "tg-oblrada", (12, 0)),
    (203, "Графік погодинних відключень світла на 17 грудня", "Сьогодні діятимуть графіки погодинних відключень (ГПВ): "
     "черги 1-6.", "tg-oblenergo", (8, 0)),
    (204, "Долучайтеся до здачі крові для поранених військових", "Поліцейські долучилися до акції зі здачі крові для поранених.",
     "tg-police", (13, 15)),
    (205, "Ожеледиця: рятувальники радять бути обережними на дорогах", "Через ожеледицю рятувальники радять обирати безпечні маршрути.",
     "tg-dsns", (14, 0)),
    (206, "Пожежа у Салтівському районі 15 грудня: рятувальники оприлюднили деталі",
     "15 грудня у Салтівському районі горіла квартира, рятувальники ліквідували пожежу.", "tg-dsns", (14, 30)),
]
ATTACKS = [
    (1, "Ворог атакував БпЛА Київський район Харкова", "Ворог атакував БпЛА Київський район Харкова. Постраждала людина.",
     "tg-synegubov", (1, 30)),
    (2, "Ворог атакував БпЛА Немишлянський район Харкова", "Ворог атакував БпЛА Немишлянський район Харкова. Пошкоджено будинок.",
     "tg-synegubov", (15, 10)),
]


@pytest.fixture(autouse=True)
def _clean():
    aw.set_fact_checker(None)
    aw._CHRON_AI_MEM.clear()
    yield
    aw.set_fact_checker(None)


def _conn(tmp_path, name, news=True, fluff=True, attacks=True):
    c = store.connect(str(tmp_path / f"{name}.db"))
    if attacks:
        for i, t, x, f, (h, m) in ATTACKS:
            add(c, i, t, x, f, kyiv(h, m), status="not_news", skip="not_news:too_short:100")
    for i, t, x, f, (h, m) in (NEWS if news else []) + (FLUFF if fluff else []):
        add(c, i, t, x, f, kyiv(h, m))
    return c


def _pool(c):
    return aw.load_local(c, kyiv(0, 0))


# ------------------------------------------------------------------ format
def test_attacks_plus_top_local_news_combined_format(tmp_path):
    c = _conn(tmp_path, "a")
    it = aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 10))
    assert it is not None
    body = it["content_html"]
    assert it["title"].startswith(aw.daily_title_prefix("kharkiv", kyiv(12, 0).date()))
    assert len(it["title"]) <= aw.DAILY_TITLE_MAX_HARD
    assert "бпла" in it["title"].lower() or "атакув" in it["title"].lower()
    assert "Інші головні події дня" not in body
    # Reverse chronological: newer news block precedes earlier attack block
    assert body.index("Сумській") < body.index("Київський")
    for marker in ("ошукав покупців", "Сумській", "трамваї №5 та 8 курсуватимуть до вулиці Мухачова", "наркобізнесу"):
        assert marker in body
    # fluff / PSA / ГПВ / blood donation / weather / past date never make it into the summary
    for bad in ("Психологи", "фестивал", "погодинних", "крові", "Ожеледиця", "Салтівському районі 15 грудня"):
        assert bad not in body
    assert it["link"] if "link" in it else it["canonical_url"].endswith("/kharkiv-primary/chronicle/2026-12-17")


def test_no_attack_day_emits_top_news_digest(tmp_path):
    c = _conn(tmp_path, "o", attacks=False)
    it = aw.chronicle_item("odesa-primary", "odesa", _pool(c), kyiv(20, 5))
    assert it is not None
    assert it["title"].startswith(aw.daily_title_prefix("odesa", kyiv(12, 0).date()))
    assert "обстріл" not in it["title"].lower()
    assert "Інші головні події дня" not in it["content_html"]
    assert "<h2>" in it["content_html"]
    assert it["content_html"].startswith("<p>Основні новини доби на Одещині:")
    assert it["content_html"].count("<h2>") == 4
    assert "повідомили:</strong>" not in it["content_html"]


def test_no_attacks_and_fewer_than_three_events_emits_nothing(tmp_path):
    # quiet-day rule (20.12.2026): 2 genuine events -> the 20:00 digest is still published, 1 event -> nothing
    assert aw.DAILY_NEWS_QUIET_MIN == 2
    c = store.connect(str(tmp_path / "few.db"))
    for i, t, x, f, (h, m) in NEWS[:2] + FLUFF:
        add(c, i, t, x, f, kyiv(h, m))
    assert aw.chronicle_item("odesa-primary", "odesa", _pool(c), kyiv(20, 5)) is not None
    assert aw.chronicle_item("dnipro-primary", "dnipro", _pool(c), kyiv(20, 5)) is not None
    c1 = store.connect(str(tmp_path / "one.db"))
    for i, t, x, f, (h, m) in NEWS[:1] + FLUFF:
        add(c1, i, t, x, f, kyiv(h, m))
    assert aw.chronicle_item("odesa-primary", "odesa", _pool(c1), kyiv(20, 5)) is None
    assert aw.chronicle_item("dnipro-primary", "dnipro", _pool(c1), kyiv(20, 5)) is None


def test_attacks_without_other_news_still_emitted(tmp_path):
    c = _conn(tmp_path, "an", news=False, fluff=True)
    it = aw.chronicle_item("dnipro-primary", "dnipro", _pool(c), kyiv(20, 5))
    assert it and it["title"].startswith(aw.daily_title_prefix("dnipro", kyiv(12, 0).date()))
    assert len(it["title"]) <= aw.DAILY_TITLE_MAX_HARD
    assert "Інші головні події дня" not in it["content_html"]


# ------------------------------------------------------------------ selection
def test_dedup_between_attack_block_and_other_news(tmp_path):
    c = _conn(tmp_path, "d")
    # a published (ok) copy of an attack post and an aftermath post must not be repeated in block 2
    add(c, 301, "Ворог атакував БпЛА Київський район Харкова: постраждала людина",
        "Ворог атакував БпЛА Київський район Харкова. Постраждала людина.", "tg-terekhov", kyiv(1, 40))
    add(c, 302, "У Харкові триває ліквідація наслідків ворожих обстрілів",
        "Комунальники прибирають наслідки обстрілу, відновлюють водопостачання.", "tg-synegubov", kyiv(9, 55))
    pool = _pool(c)
    day, d0, start = aw._chron_window(kyiv(20, 10))
    att = aw._chronicle_attacks("kharkiv-primary", "kharkiv", pool, kyiv(20, 10))
    assert att and att["cs"]
    news = aw.select_daily_news(pool, day, d0, start, att["cs"], "kharkiv-primary")
    titles = " ".join(d["title"] for d in news)
    assert "атакував" not in titles and "наслідків ворожих обстрілів" not in titles
    # attack items handed in as attack lines are excluded by key as well
    fake_cs = [{"line": NEWS[0][1], "rep": {"key": "L101", "_members": []}}]
    news2 = aw.select_daily_news(pool, day, d0, start, fake_cs, "kharkiv-primary")
    assert all(d["key"] != "L101" for d in news2)
    # duplicate copies of one event (police + prosecutor) collapse into one
    add(c, 303, "У Харкові чоловіку повідомили про підозру за ошуканих покупців автомобілів на 2 млн грн",
        "Слідчі повідомили про підозру 34-річному чоловіку, який продавав неіснуючі автомобілі і отримав понад 2 млн грн.",
        "tg-prokuratura", kyiv(10, 30))
    news3 = aw.select_daily_news(_pool(c), day, d0, start, [], "kharkiv-primary")
    assert sum(1 for d in news3 if "покупц" in d["title"]) == 1
    assert 3 <= len(news3) <= aw.DAILY_NEWS_MAX
    assert [aw._item_dt(d) for d in news3] == sorted(aw._item_dt(d) for d in news3)


@pytest.mark.parametrize("title,text,why", [
    ("Ти як? Психологи радять, як зберегти спокій", "Ти як? Ментальне здоров’я важливе.", "fluff"),
    ("Графік погодинних відключень на 17 грудня", "Діятимуть ГПВ, черги 1-6.", "fluff"),
    ("Долучайтеся до здачі крові", "Поліцейські долучилися до здачі крові для поранених.", "fluff"),
    ("Ожеледиця: рятувальники радять бути обережними", "Через ожеледицю будьте обережні.", "fluff"),
    ("Пологовий будинок, пошкоджений 28 березня, відкрили після ремонту",
     "Пологовий будинок, пошкоджений 28 березня, знову приймає породіль після ремонту.", "past date"),
    ("Пожежа у Салтівському районі 15 грудня: деталі", "15 грудня горіла квартира.", "past date"),
    ("Ворог атакував Київський район Харкова", "Ворог атакував Київський район. Пошкоджено будинок.", "attack"),
    ("Працівники обленерго безкоштовно перевірили зір", "854 працівники перевірили зір.", "fluff"),
])
def test_top_news_filters(title, text, why):
    d = {"title": title, "content_text": text, "extraction_status": "ok", "skip_reason": "", "feed_id": "tg-oda"}
    assert aw.daily_news_reason(d, kyiv(12, 0).astimezone(aw.KYIV).date()).startswith(why)


def test_top_news_filters_unpublished_and_national():
    day = kyiv(12, 0).astimezone(aw.KYIV).date()
    nat = {"title": "Нацполіція та INL продовжать партнерство", "content_text": "Партнерство триватиме.",
           "extraction_status": "not_news", "skip_reason": "not_news:national_non_local"}
    assert aw.daily_news_reason(nat, day) == "not published"
    # an arrest announced today for an earlier crime is today's news
    arrest = {"title": "У Дніпрі за розбійний напад поліцейські повідомили про підозру 61-річному чоловіку",
              "content_text": "Повідомлення про напад надійшло 14 грудня. Чоловіку повідомили про підозру.",
              "extraction_status": "ok", "skip_reason": ""}
    assert aw.daily_news_reason(arrest, day) == ""
    # «кабінет» is not a КАБ (17.12 Nikopol free buses were dropped as an «attack»)
    bus = {"title": "Запроваджуємо безкоштовний проїзд у всіх автобусах Нікополя",
           "content_text": "Рішення ухвалила сесія міськради. Кабінет Міністрів погодив програму.",
           "extraction_status": "ok", "skip_reason": ""}
    assert aw.daily_news_reason(bus, day) == ""


def test_npu_partnership_release_is_not_a_terror_explosion():
    d = {"feed_id": "web-gunp-odesa", "skip_reason": "not_news:national_non_local", "title": "Нацполіція та INL продовжать партнерство",
         "content_text": "Обмін досвідом допоміг би запобігати терактам. Так ми працюємо у вибухотехнічних підрозділах."}
    assert not aw._chron_official_terror(d)
    d2 = dict(d, skip_reason="", content_text="Обмін досвідом допоміг би запобігати терактам. Так ми працюємо у вибухотехнічних підрозділах.")
    assert not aw._chron_official_terror(d2)


def test_police_hero_feature_is_offtopic_for_attacks():
    assert aw.chron_offtopic_reason(
        "Дмитро на псевдо «Чорномор» допоміг загасити пожежу після влучання ворожого дрона в обійстя сусідки",
        "Коли безпілотник упав на подвір’я, поліцейський кинувся на допомогу.")


# ------------------------------------------------------------------ headline
@pytest.mark.parametrize("region,family,prefix", [
    ("kharkiv-primary", "kharkiv", "Головне за день у Харкові 17 грудня: "),
    ("dnipro-primary", "dnipro", "Головне за день у Дніпрі 17 грудня: "),
    ("odesa-primary", "odesa", "Головне за день в Одесі 17 грудня: "),
])
def test_headline_format_all_regions(tmp_path, region, family, prefix):
    day = kyiv(12, 0).astimezone(aw.KYIV).date()
    c = _conn(tmp_path, family)
    it = aw.chronicle_item(region, family, _pool(c), kyiv(20, 10))
    day_prefix = aw.daily_title_prefix(family, day)
    assert it["title"].startswith(day_prefix) and len(it["title"]) <= aw.DAILY_TITLE_MAX_HARD
    t = aw.daily_fallback_title(family, day, [{"line": "Ворог атакував дронами район області"}], [])
    assert t.startswith(day_prefix) and "атакував дронами" in t
    src = "трамваї маршрути 17 грудня 18 грудня вирок 9 років удари по області"
    good = day_prefix + "удари по області, вирок на 9 років і нові маршрути трамваїв"
    assert aw.daily_title_problems(good, family, day, src) == []
    assert aw.daily_title_problems("Обстріли 17 грудня: хроніка дня", family, day, src)
    assert any("numbers" in p for p in aw.daily_title_problems(day_prefix + "вирок на 12 років, нові маршрути трамваїв і ремонт", family, day, src))
    assert any("clickbait" in p for p in aw.daily_title_problems(day_prefix + "шок у місті: нові маршрути трамваїв і вирок!", family, day, src))
    wrong = {"kharkiv": "Головне за день в Одесі", "dnipro": "Головне за день у Харкові", "odesa": "Головне за день у Дніпрі"}[family]
    assert aw.daily_title_problems(wrong + " 17 грудня: удари по області, вирок і нові маршрути трамваїв", family, day, src)


def test_headline_date_is_dynamic(tmp_path):
    day18 = kyiv(12, 0, day=18).astimezone(aw.KYIV).date()
    t18 = aw.daily_fallback_title("odesa", day18, [], [])
    assert "Одещини" in t18 and "18 грудня" in t18


def test_attack_prompt_uses_the_chronicle_date_not_17_december(monkeypatch):
    monkeypatch.setenv("CHRONICLE_AI_TEST", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    prompts = []
    monkeypatch.setattr(aw, "_chron_ai_call", lambda p: prompts.append(p) or "")
    d0 = datetime(2026, 12, 18, 0, 0, tzinfo=aw.KYIV)
    start = datetime(2026, 12, 18, 20, 0, tzinfo=aw.KYIV)
    cs = [{"dt": kyiv(9, 0, day=18), "line": "Ворог атакував Київський район Харкова.", "src": "", "district": "Київський",
           "rep": {"key": "L1", "title": "Ворог атакував Київський район Харкова", "content_text": "Ворог атакував."},
           "approx": "", "injured": False, "dead": False}]
    aw.build_chronicle_article("kharkiv-primary", "kharkiv", d0.date(), cs, [], d0, start, "Хроніка.", None)
    assert prompts and "18 грудня повідомили" in prompts[0] and "17 грудня" not in prompts[0]


# ------------------------------------------------------------------ fail-closed fact-check
def test_fallback_is_fact_checked_against_attack_and_news_sources(tmp_path):
    c = _conn(tmp_path, "f")
    seen = []

    def checker(kind, title, body, sources):
        seen.append((kind, title, sources))
        return {"pass": False, "issues": ["змішані факти"]}

    aw.set_fact_checker(checker)
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 10)) is None
    assert seen and all(k == "daily" for k, _t, _s in seen)
    all_srcs = "\n".join(src for _k, _t, src in seen)
    assert "Київський район Харкова" in all_srcs  # attack raw post checked
    for _i, t, _x, _f, _hm in NEWS:
        assert t in all_srcs  # every included news raw post checked per block
    aw.set_fact_checker(lambda *a: {"pass": True, "issues": []})
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 10)) is not None


def test_news_only_digest_fails_closed(tmp_path):
    c = _conn(tmp_path, "fo", attacks=False)
    aw.set_fact_checker(lambda *a: "not json at all")
    assert aw.chronicle_item("odesa-primary", "odesa", _pool(c), kyiv(20, 10)) is None


def _ai_json(title, n, lead="Основні новини доби на Одещині: підозри, ремонт водогону, зміни транспорту і вирок."):
    blocks = [{"id": f"b{i+1}", "h2": NEWS[i][1], "paragraphs": [NEWS[i][2]], "anchor_hint": ""} for i in range(n)]
    return json.dumps({"blocks": blocks, "title": title, "lead": lead}, ensure_ascii=False)


def test_ai_digest_passes_and_is_used(tmp_path, monkeypatch):
    monkeypatch.setenv("CHRONICLE_AI_TEST", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    calls = []
    ai_title = "Головне за день в Одесі 17 грудня: підозра, ремонт водогону, нові маршрути і вирок"
    monkeypatch.setattr(aw, "_chron_ai_call", lambda p: calls.append(p) or _ai_json(ai_title, 4))
    kinds = []
    aw.set_fact_checker(lambda kind, t, b, s: kinds.append(kind) or {"pass": True, "issues": []})
    c = _conn(tmp_path, "ai", attacks=False)
    it = aw.chronicle_item("odesa-primary", "odesa", _pool(c), kyiv(20, 10))
    assert it["title"] == aw.daily_title_prefix("odesa", kyiv(12, 0).date()) + "підозра, ремонт водогону, нові маршрути і вирок"
    assert it["content_html"].startswith("<p>Основні новини доби на Одещині:")
    assert kinds == ["daily"] * 5 and len(calls) == 2


def test_ai_digest_rejected_twice_then_fallback_rejected_drops_item(tmp_path, monkeypatch):
    monkeypatch.setenv("CHRONICLE_AI_TEST", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    calls = []
    ai_title = "Головне за день у Харкові 17 грудня: підозра, ремонт водогону, нові маршрути і вирок"
    monkeypatch.setattr(aw, "_chron_ai_call", lambda p: calls.append(p) or _ai_json(ai_title, 4))
    aw.set_fact_checker(lambda *a: {"pass": False, "issues": ["вигадана сума"]})
    c = _conn(tmp_path, "rej", attacks=False)
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", _pool(c), kyiv(20, 10)) is None
    assert len(calls) == 5 and all("ЗАУВАЖЕННЯ ФАКТЧЕКЕРА" in c_ for c_ in calls[1:])


def test_ai_non_regional_excluded_from_wave_and_chronicle():
    t = "Зеленський доручив прискорити постачання засобів для збиття реактивних «шахедів» і ракет"
    body = "Президент провів ставку щодо захисту українських міст від ворожих дронів."
    assert not aw.is_wave_incident(t, body, "not_news", "not_news:ai_non_regional")
    assert not aw.is_chronicle_incident(t, body, "not_news", "not_news:ai_non_regional")
    d = {"feed_id": "tg-city", "extraction_status": "not_news", "skip_reason": "not_news:ai_non_regional",
         "title": t, "content_text": body}
    assert not aw._chron_short_official(d)
    assert not aw._chron_official_terror(d)


def test_chron_terror_line_never_hardcodes_odesa_and_rejects_past_arrests():
    lyceum = {
        "feed_id": "tg-city", "published_at": "2026-12-18T12:38:01+00:00",
        "title": "Пошкоджено 152 вікна та 30 дверей: у Дніпрі відновлюють ліцей № 33 після атаки рф",
        "content_text": "У Дніпрі триває ліквідація наслідків атаки російських терористів. Через вибухову хвилю вибито вікна.",
    }
    assert not aw._chron_official_terror(lyceum)
    line, _ = aw._chron_terror_line(lyceum)
    assert "Одеси" not in line
    assert "СБУ кваліфікувала" not in line

    past_arrest = {
        "feed_id": "tg-natpolice", "published_at": "2026-12-18T16:30:01+00:00",
        "title": "Встановив вибухівку до автівки: поліцейські викрили особу, причетну до теракту в Одесі",
        "content_text": "Поліція затримала зловмисника. Йому загрожує 12 років. Вранці 16 грудня в Київському районі Одеси стався вибух автомобіля.",
    }
    assert not aw._chron_official_terror(past_arrest)
    assert aw.chron_offtopic_reason(past_arrest["title"], past_arrest["content_text"], datetime(2026, 12, 18).date())


def test_crimea_excluded_from_regional_attacks():
    crimea = {"title": "Сили оборони масовано атакували т. о. Крим",
              "content_text": "Під ударом були, зокрема, й залишки Кримського мосту."}
    assert not aw._chron_region_ok(crimea, "kharkiv")
    assert not aw._chron_region_ok(crimea, "odesa")
    assert not aw._chron_region_ok(crimea, "dnipro")


def test_events_only_fallback_when_attacks_block_fails_fact_check(tmp_path, monkeypatch):
    c = _conn(tmp_path, "kharkiv")
    pool = _pool(c)
    monkeypatch.setattr(aw, "fact_check_active", lambda: True)
    monkeypatch.setattr(aw, "build_chronicle_article", lambda *a, **kw: None)
    monkeypatch.setattr(aw, "build_daily_article", lambda *a, **kw: None)
    calls = []

    def fake_fc(kind, title, body, sources):
        calls.append(title)
        # Reject any chronicle that includes the attacks block; accept events-only fallback
        if "бпла" in body.lower() or "обстріл" in body.lower() or "обстріли" in title.lower():
            return False, ["bad attack date"]
        return True, []

    monkeypatch.setattr(aw, "run_fact_check", fake_fc)
    it = aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(20, 10))
    assert it is not None
    assert "бпла" not in it["content_html"].lower()
    assert "обстріли" not in it["title"].lower()
    assert len(calls) >= 2
