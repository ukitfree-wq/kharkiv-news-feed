"""Region scope of primary-source feeds: national channels, other-oblast posts, generic campaigns."""
from __future__ import annotations

import pytest

from newsfeed import generic_topics as g
from newsfeed import primary_filter as pf
from newsfeed import region_scope as rs

SBU_TITLE = "СБУ запобігла серії терактів на Львівщині та у Києві: затримано агентурну пару рф"
SBU_TEXT = SBU_TITLE + "\n" + (
    "Контррозвідка Служби безпеки запобігла серії терактів проти Сил оборони України у Львівській області та в місті Києві.\n"
    "За результатами дій на випередження на Львівщині співробітники СБУ затримали двох агентів рф. Зловмисники готували "
    "підриви адмінбудівель та авто українських військових і правоохоронців.\n"
    "Як встановило розслідування, підготовкою терактів займалися завербовані ворогом співмешканці, уродженці Харківської "
    "та Запорізької областей, які тимчасово проживали в Яворівському районі Львівщини.")
SBU_RE = "харків|харков|ізюм|куп['’ʼ]?янськ|чугу|вовчанськ|лозов|балакл|богодух"
SBU_KH_TEXT = ("СБУ затримала в Харкові агента рф, який коригував удари по місту\n"
               "Контррозвідка СБУ у Харківській області викрила агента, який передавав координати ППО.\n"
               "Зловмисника затримали в одному з районів Харкова, повідомили в пресслужбі СБУ.")
KIND_TITLE = "«Легкі гроші» в інтернеті можуть коштувати занадто дорого!"
KIND_TEXT = KIND_TITLE + "\n" + (
    "Зловмисники часто намагаються втягнути підлітків у протиправну діяльність, обіцяючи швидкий заробіток.\n"
    "Пам’ятайте: незнання кінцевої мети «замовників» не звільняє від покарання.\n"
    "Що варто знати про відповідальність:\n"
    "- За шахрайство кримінальна відповідальність настає з 16 років, а за диверсію — вже з 14 років.\n"
    "- За правопорушення, вчинені дітьми до 14 років, відповідають батьки або опікуни.\n"
    "Потрібна допомога чи помітили підозрілу активність? Звертайтеся негайно:\n"
    "- СБУ: гаряча лінія 1516 або чат-бот @Spaly_FSB_bot\n"
    "- Національна поліція: 102 або 112")
DIIA_TITLE = "Освітній серіал про права дітей на платформі Дія.Освіта"
DIIA_TEXT = DIIA_TITLE + "\n" + (
    "Як знати свої права та вміти користуватися ними в повсякденному житті? Освітній серіал «Права дитини: як ними "
    "користуватися» допоможе дітям і підліткам розібратися в цьому просто, зрозуміло та на конкретних прикладах.\n"
    "У відеоуроках розглядаються важливі теми:\nособисті межі та право на безпеку;\nправо на якісну освіту;\n"
    "Серіал створено Офісом дітей та молоді «ДІйМО» для платформи Дія.Освіта.\nПерегляд безкоштовний.\n"
    "Балаклійська міська військова адміністрація\nTelegram Facebook Instagram Website")


@pytest.fixture
def kharkiv_primary(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/kharkiv-primary/config.yaml")
    g._PLACES.clear()
    pf._PLACES_CACHE.clear()
    yield
    g._PLACES.clear()
    pf._PLACES_CACHE.clear()


@pytest.fixture
def odesa_primary(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/odesa-primary/config.yaml")
    g._PLACES.clear()
    pf._PLACES_CACHE.clear()
    yield
    g._PLACES.clear()
    pf._PLACES_CACHE.clear()


def test_sbu_lviv_story_with_incidental_kharkiv_mention_dropped(kharkiv_primary):
    assert pf.primary_skip_reason(SBU_TITLE, SBU_TEXT, require_re=SBU_RE) == "off_region"
    assert not rs.national_scope_ok(SBU_TITLE, SBU_TEXT, SBU_RE)


def test_sbu_kharkiv_story_kept(kharkiv_primary):
    title = SBU_KH_TEXT.splitlines()[0]
    assert rs.national_scope_ok(title, SBU_KH_TEXT, SBU_RE)
    assert pf.primary_skip_reason(title, SBU_KH_TEXT, require_re=SBU_RE) == ""


def test_national_late_mention_kept_when_lead_names_no_other_region(kharkiv_primary):
    title = "СБУ затримала агента рф, який коригував удари по ППО"
    text = (title + "\nКонтррозвідка СБУ викрила агента ворожої розвідки.\n"
            "Він збирав дані про позиції Сил оборони та передавав їх куратору.\n"
            "Зловмисник мешкав у м. Чугуїв та працював у місцевій компанії. Йому повідомили про підозру.")
    assert rs.national_scope_ok(title, text, SBU_RE)


def test_other_region_post_from_local_channel_dropped(kharkiv_primary):
    title = "На Львівщині відкрили новий центр допомоги переселенцям"
    text = title + "\nУ Львові та області запрацювали нові хаби для людей, які втратили житло. Про це повідомили в ОВА."
    assert rs.other_region_reason(title, text) == "not_news:other_region"


def test_local_post_naming_kyiv_kept(kharkiv_primary):
    title = "Харків представив на форумі в Києві першочергові потреби міста"
    text = title + "\nМіська делегація Харкова взяла участь у форумі в Києві."
    assert rs.other_region_reason(title, text) == ""
    # a local post with no city at all is never touched by the scope rule
    assert rs.other_region_reason("Мобільна аптека працюватиме в селах", "Мобільна аптека працюватиме в селах громади.") == ""


def test_odesa_sbu_repost_of_national_story_dropped(odesa_primary):
    assert rs.other_region_reason(SBU_TITLE, SBU_TEXT) == "not_news:other_region"
    title = "СБУ затримала в Одесі агента, який коригував удари"
    assert rs.other_region_reason(title, title + "\nУ Києві та Одесі проводили спецоперацію.") == ""


def test_odesa_other_oblast_only_in_lead_with_odesa_elsewhere_kept(odesa_primary):
    title = "Рятувальники з Одещини допомагають на Київщині"
    assert rs.other_region_reason(title, title + "\nБригада ДСНС з Одеської області працює у Київській області.") == ""


def test_teen_recruitment_awareness_repost_dropped(kharkiv_primary):
    assert g.generic_topic_reason(KIND_TITLE, KIND_TEXT) == "not_news:generic_topic"


def test_local_teen_recruitment_case_kept(kharkiv_primary):
    title = "У Харкові затримали підлітка, якого вербували для підпалів"
    text = title + "\nПоліцейські Харківщини затримали 16-річного юнака, якого завербували через Телеграм обіцянкою легких грошей."
    assert g.generic_topic_reason(title, text) == ""


def test_diia_osvita_national_series_dropped(kharkiv_primary):
    assert g.generic_topic_reason(DIIA_TITLE, DIIA_TEXT) == "not_news:generic_topic"


def test_local_education_post_kept(kharkiv_primary):
    title = "У Харкові запустили онлайн-курс для вчителів"
    assert g.generic_topic_reason(title, title + "\nХарківський департамент освіти запустив онлайн-курс.") == ""


# --- out-of-oblast visits and outage notices without a schedule (11.12.2026) ---
LVIV_TITLE = "Очільники Курилівської громади зустрілися з представниками Сихівської районної адміністрації Львівської міської ради"
LVIV_TEXT = LVIV_TITLE + "\n" + (
    "Щире та відкрите спілкування — саме так зароджуються дружні стосунки. Знайомство з представниками Сихівської районної "
    "адміністрації розпочалося ще восени під час Форуму муніципальних інновацій Франція – Україна. Тепер тепла зустріч пройшла вже у Львові.\n"
    "Начальник Курилівської СВА Олександр Баулін подарував голові Сихівської районної адміністрації ляльку-мотанку.")


def test_kurylivka_meeting_in_lviv_dropped(kharkiv_primary):
    assert rs.other_region_reason(LVIV_TITLE, LVIV_TEXT) == "not_news:out_of_region_event"
    assert pf.primary_skip_reason(LVIV_TITLE, LVIV_TEXT) == "not_news:out_of_region_event"


def test_visit_to_other_oblast_naming_kharkiv_kept(kharkiv_primary):
    title = "Харків представив на форумі в Києві першочергові потреби міста"
    assert rs.other_region_reason(title, title + "\nМіська делегація Харкова взяла участь у форумі в Києві.") == ""


def test_delegation_from_lviv_visiting_kharkiv_oblast_kept(kharkiv_primary):
    title = "Делегація зі Львова відвідала Курилівську громаду"
    text = title + "\nСуботня зустріч відбулася у громаді на Харківщині. Гості зі Львова привезли допомогу."
    assert rs.other_region_reason(title, text) == ""


OUTAGE_TITLE = "Богодухівський район електричних мереж АТ“Харківобленерго” повідомляє, що у зв’язку з виконанням планових ремонтних робіт будуть знеструмлені населені..."
OUTAGE_TEXT = ("Богодухівський район електричних мереж АТ“Харківобленерго” повідомляє, що у зв’язку з виконанням планових ремонтних "
               "робіт будуть знеструмлені населені пункти та вулиці громади (див. графік).\n"
               "В графіку відключень можуть бути доповнення чи зміни, слідкуйте за нашими публікаціями.\n"
               "https://gromada.org.ua/gromada/bogoduhivska/news/")


def test_outage_notice_without_schedule_dropped():
    assert pf.outage_notice_without_schedule(OUTAGE_TITLE, OUTAGE_TEXT)
    assert pf.value_skip_reason(OUTAGE_TITLE, OUTAGE_TEXT) == "not_news:outage_no_schedule"


def test_outage_with_hours_or_strike_kept():
    t = "Планові ремонтні роботи: відключення світла у Богодухові"
    assert not pf.outage_notice_without_schedule(t, t + "\nЗ 09:00 до 17:00 без електропостачання вул. Шевченка, 1-25.")
    t2 = "Внаслідок обстрілу знеструмлені населені пункти громади"
    assert not pf.outage_notice_without_schedule(t2, t2 + "\nЕнергетики працюють над відновленням, планові роботи відкладено.")


# --- national statistics digest from a regional office (odesa-primary, 11.12.2026) ---
STATS_TITLE = "Злочини, вчинені військовими рф під час повномасштабного вторгнення в Україну (станом на 11.12.2026)"
STATS_TEXT = STATS_TITLE + "\n" + (
    "З початку повномасштабного вторгнення росії в Україну слідчі Національної поліції України розпочали 256 457 кримінальних "
    "проваджень за фактами вчинення на території України злочинів військовослужбовцями збройних сил російської федерації.\n"
    "З них:\n239 192 – за ст. 438 Кримінального кодексу України (Воєнні злочини)\n9 419 – за ст. 110 Кримінального кодексу України")


def test_national_statistics_digest_dropped_in_odesa(odesa_primary):
    assert g.generic_topic_reason(STATS_TITLE, STATS_TEXT) == "not_news:generic_topic"


def test_national_statistics_digest_dropped_in_kharkiv(kharkiv_primary):
    assert g.generic_topic_reason(STATS_TITLE, STATS_TEXT) == "not_news:generic_topic"


def test_regional_statistics_kept(odesa_primary):
    title = "На Одещині з початку вторгнення розпочато 12 345 проваджень про воєнні злочини"
    text = title + "\nУ 2026 році слідчі поліції Одеської області розпочали 3 210 проваджень, у тому числі 1 120 за ст. 438."
    assert g.generic_topic_reason(title, text) == ""


# --- daily minute of silence (odesa-primary, 11.12.2026) ---
SILENCE_TITLE = "Пам’яті людей, яких за ці страшні місяці забрала війна"
SILENCE_TEXT = SILENCE_TITLE + ". Поліцейських, військових та цивільних.\n" + (
    "Пам’яті людей, яких вбила російська загарбницька армія. Жорстоко, цинічно та підступно.\n"
    "Схиляємо голови щодня о 9:00 в пам’ять про всіх загиблих внаслідок російського вторгнення в Україну.\n"
    "Спочивайте спокійно… А ворог нехай не сумнівається — час розплати близько.\nНе забудемо і не пробачимо…")


@pytest.mark.parametrize("title,text", [
    (SILENCE_TITLE, SILENCE_TEXT),
    ("Щоранку о 9:00 ми вшановуємо пам'ять всіх загиблих внаслідок цинічного російського вторгнення",
     "Щоранку о 9:00 ми вшановуємо пам'ять всіх загиблих внаслідок цинічного російського вторгнення. " * 3),
    ("Загальнонаціональна хвилина мовчання", "Загальнонаціональна хвилина мовчання\nЩодня о 9:00 Україна завмирає. " * 4),
])
def test_minute_of_silence_posts_dropped(odesa_primary, title, text):
    assert pf.primary_skip_reason(title, text).startswith("not_news:commemoration")
    assert pf.value_skip_reason(title, text) == "not_news:commemoration"


def test_local_attack_report_mentioning_morning_kept(odesa_primary):
    title = "Уночі ворог атакував Одесу дронами, пошкоджено житлові будинки"
    text = title + "\nО 09:00 рятувальники завершили роботи на місці, постраждалих немає. Пожежу ліквідовано."
    assert pf.value_skip_reason(title, text) == ""


def test_daily_9am_service_notice_kept(odesa_primary):
    title = "Пункт обігріву в Одесі працює щодня"
    text = title + "\nЩодня о 9:00 відчиняється пункт обігріву на вул. Дерибасівській, де видають гарячий чай і ковдри для мешканців міста."
    assert pf.value_skip_reason(title, text) == ""


def test_event_report_with_minute_of_silence_inside_kept(kharkiv_primary):
    title = "Начальник поліції Харківщини відзначив роботу працівників аналітичного підрозділу"
    text = title + "\n" + ("З нагоди професійного свята начальник ГУНП в Харківській області зустрівся з особовим складом та нагородив кращих "
                           "співробітників. Захід розпочався з хвилини мовчання в пам’ять про загиблих захисників України. ") + "Очільник поліції подякував правоохоронцям. " * 12
    assert pf.value_skip_reason(title, text) == ""


@pytest.mark.parametrize("place", ["Бровари", "у Борисполі", "Біла Церква", "Васильків", "Обухів", "Фастів",
                                   "Кременчук", "Маріуполь", "Кривий Ріг", "м. Берегове"])
def test_other_oblast_cities_recognised_for_kharkiv(kharkiv_primary, place):
    assert rs.other_regions_named(place, "kharkiv")


def test_berehova_street_is_not_berehove(kharkiv_primary):
    assert rs.other_regions_named("вул. Берегова, вул. Успенська", "kharkiv") == []


def test_lviv_stryi_is_own_region_for_lviv(monkeypatch):
    assert rs.other_regions_named("у Стрию", "lviv") == []


# --- Kyiv's «Подільський районний суд» is not Odesa-oblast Подільськ (pgo_gov_ua/41738, 18.12.2026) ---
ODESA_PGO_RE = ("одес|одещин|ізмаїл|білгород-дністров|чорноморськ(?:у|ом|а)?(?!\\w)|(?<!\\w)рені(?!\\w)|подільськ|"
                "южн\\w*\\s+(?:міськ|громад)|татарбунар|роздільнян|арциз|вилков|бессараб|овідіопол|біляївк|"
                "лиманськ\\w*\\s+(?:громад|район)")
VIENNA_TITLE = "Вбивство українця у Відні: розслідування завершено, справу скеровано до суду"
VIENNA_TEXT = VIENNA_TITLE + "\n" + (
    "Прокурори Офісу Генерального прокурора 14 грудня скерували до суду обвинувальний акт стосовно двох громадян "
    "України, яких обвинувачують у вбивстві 21-річного українця у столиці Австрії з особливою жорстокістю та "
    "заволодінні його майном і криптовалютними активами.\n"
    "У підземному паркінгу одного з готелів Відня вони напали на чоловіка та, застосовуючи насильство, змусили "
    "його переказати криптовалюту.\n"
    "Обидва обвинувачені перебувають під вартою.\n"
    "Справу розглядатиме Подільський районний суд міста Києва.")


def test_kyiv_podilskyi_court_is_not_odesa_signal(odesa_primary):
    assert not rs.national_scope_ok(VIENNA_TITLE, VIENNA_TEXT, ODESA_PGO_RE)
    assert pf.primary_skip_reason(VIENNA_TITLE, VIENNA_TEXT, 4, ODESA_PGO_RE) == "off_region"
    assert not rs.has_own_signal(VIENNA_TITLE + "\n" + VIENNA_TEXT)


LOCAL_PODILSK = [
    "У Подільську відкрили нову школу",
    "Подільський міськрайонний суд Одеської області виніс вирок",
    "Поліцейські відправили на лаву підсудних жителя Подільського району за побиття донечки",
    "У Подільському районі рятувальники витягнули шкільний автобус",
]


LOCAL_PODILSK_BODIES = [
    "Місцеві депутати підтримали проєкт.",
    "Суддю притягнули до дисциплінарної відповідальності.",
    "Справу розглядатиме Подільський міськрайонний суд.",
    "Автобус відбуксирували.",
]


@pytest.mark.parametrize("title,body", list(zip(LOCAL_PODILSK, LOCAL_PODILSK_BODIES)))
def test_odesa_podilsk_still_passes_national_filter(odesa_primary, title, body):
    assert rs.national_scope_ok(title, title + "\n" + body, ODESA_PGO_RE)
    assert pf.primary_skip_reason(title, title + "\n" + body, 1, ODESA_PGO_RE) != "off_region"


def test_kyiv_court_plus_real_odesa_mention_kept(odesa_primary):
    title = "Жителя Одеси обвинувачують у шахрайстві"
    text = title + "\nСправу розглядатиме Подільський районний суд міста Києва."
    assert rs.national_scope_ok(title, text, ODESA_PGO_RE)
