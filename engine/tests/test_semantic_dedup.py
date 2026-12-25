"""Rule tests for the semantic duplicate check (no model needed: embeddings are injected)."""

import numpy as np

from newsfeed import semantic_dedup as sd


def _doc(key, title, text, pub, src, emb):
    d = sd.make_doc(key, title, text, pub, src)
    v = np.array(emb, dtype="float32")
    d.emb = v / np.linalg.norm(v)
    return d


def _emb_with_cos(c):
    return [c, (1 - c * c) ** 0.5]


BASE = ("Проєкт бюджету передбачає 830 млн грн на підтримку військових частин ЗСУ. "
        "Міський голова Ігор Терехов подякував військовим під час громадських слухань щодо бюджету. ") * 3
OTHER = ("Наступного року Харків планує виділити на Сили Оборони 830 мільйонів гривень. "
         "Громадські слухання щодо бюджету та Статуту провів Ігор Терехов, військові дякували. ") * 3
FILLER = [("Новина %d про погоду у Сумах, мороз і сніг, синоптик Петренко%d" % (i, i)) * 5 for i in range(20)]


def _idf(*docs):
    extra = [sd.make_doc(None, "", t, None) for t in FILLER]
    return sd.Idf(list(docs) + extra)


def test_anchor_rule_catches_shared_rare_number():
    a = _doc(1, "Харків планує спрямувати 830 млн грн на підтримку військових", BASE, "2026-11-26 15:24:00", "infocity", [1, 0])
    b = _doc(2, "Перші громадські слухання у Харкові", OTHER, "2026-11-26 15:44:00", "2day", _emb_with_cos(0.88))
    sc = sd.score_pair(b, a, _idf(a, b), sd.settings({}))
    assert "#830" in sc["anchors"]
    assert sc["duplicate"] and sc["rule"] == "anchor"


def test_same_source_and_date_vetoes():
    a = _doc(1, "Генштаб: за добу три штурми", "За 24 листопада відбили три штурми біля Охрімівки. " * 5,
             "2026-11-25 07:30:00", "x", [1, 0])
    b = _doc(2, "Генштаб: за добу два штурми", "За 25 листопада відбили два штурми біля Охрімівки. " * 5,
             "2026-11-26 07:30:00", "y", _emb_with_cos(0.99))
    s = sd.settings({})
    sc = sd.score_pair(b, a, _idf(a, b), s)
    assert not sc["duplicate"] and sc["veto"] == "date_conflict"
    b.source = "x"
    assert sd.score_pair(b, a, _idf(a, b), s)["veto"] == "same_source"


def test_far_apart_and_low_embedding_not_duplicate():
    a = _doc(1, "A", BASE, "2026-11-25 07:30:00", "x", [1, 0])
    b = _doc(2, "B", OTHER, "2026-11-26 07:30:00", "y", _emb_with_cos(0.99))
    assert sd.score_pair(b, a, _idf(a, b), sd.settings({}))["veto"] == "too_far_apart"
    b.published_at = "2026-11-25 08:00:00"
    b.emb = np.array(_emb_with_cos(0.80), dtype="float32")
    assert not sd.score_pair(b, a, _idf(a, b), sd.settings({}))["duplicate"]


def test_entities_skip_years_phones_and_dates():
    ents = sd.extract_entities("Тест", "26 листопада 2027 року телефон 0800500335, сума 830 млн, Ігор Терехов сказав.")
    assert "#830" in ents and "@терех" in ents
    assert "#26" not in ents
    assert sd.extract_dates("26 листопада і 3 грудня") == {(26, 11), (3, 12)}


# --- incident rule (short attack reports of the same strike) ---------------

LANCET_A = ("27 листопада з 9:30 до 9:45 у Харкові пролунала серія вибухів. Один із прильотів припав "
            "на багатоповерхівку в Київському районі. У будівлю влучив російський безпілотник «Ланцет».")
LANCET_B = ("Зранку 27 листопада, близько 9:30, російські військові завдали удару по Київському району Харкова. "
            "Зафіксовано влучання в багатоквартирний будинок. Росіяни били дроном типу \"ланцет\". "
            "Як писав сайт, перед цим зранку атакували Шевченківський район, пошкоджена автозаправка.")
AZS = ("27 листопада о 7:45 росіяни атакували 2 райони Харкова: Шевченківський та Київський. "
       "У Шевченківському районі приліт був по автозаправній станції.")
ROUNDUP = ("Внаслідок обстрілів Харкова загинули четверо людей. Удари були по Новобаварському, Слобідському "
           "та Індустріальному районах, пошкоджено багатоповерхівку, АЗС і школу.")
ONE_STRIKE = "Вранці безпілотник влучив у багатоповерхівку в Новобаварському районі Харкова, загинули двоє."


def _slots(title, text):
    return sd.incident_slots(title, sd.clean_text(text))


def test_incident_same_strike_matches():
    a = _slots("Росіяни вдарили «Ланцетом» по багатоповерхівці в Харкові", LANCET_A)
    b = _slots("Російська армія атакувала будинок у Харкові \"ланцетом\"", LANCET_B)
    assert "lancet" in a["weapons"] and "lancet" in b["weapons"]
    # The background recap (AZS strike) must not leak into the slots.
    assert "fuel" not in b["targets"] and "шевченків" not in b["places"]
    ok, why = sd.incident_match(a, b, sd.settings({}))
    assert ok and "time" in why and "weapon" in why


def test_incident_different_strikes_same_day_do_not_match():
    s = sd.settings({})
    lancet = _slots("Росіяни вдарили «Ланцетом» по багатоповерхівці в Харкові", LANCET_A)
    azs = _slots("Вранці росіяни вдарили по АЗС у Харкові", AZS)
    ok, why = sd.incident_match(lancet, azs, s)
    assert not ok and why in {"target_conflict", "time_conflict", "place_mismatch"}


def test_incident_roundup_vs_single_strike_and_non_attack_title():
    s = sd.settings({})
    one = _slots("Російський дрон влучив у багатоповерхівку", ONE_STRIKE)
    roundup = _slots("Через обстріли загинули четверо людей", ROUNDUP)
    assert sd.incident_match(one, roundup, s) == (False, "place_mismatch")
    outage = _slots("Частина Харкова залишилась без світла", ONE_STRIKE)
    assert sd.incident_match(one, outage, s) == (False, "not_attack")


def test_incident_rule_in_score_pair_respects_window():
    a = _doc(1, "Росіяни вдарили «Ланцетом» по багатоповерхівці в Харкові", LANCET_A * 2,
             "2026-11-27 07:59:00", "status-quo", [1, 0])
    b = _doc(2, "Російська армія атакувала будинок у Харкові \"ланцетом\"", LANCET_B * 2,
             "2026-11-27 08:00:00", "2day", _emb_with_cos(0.89))
    # Tiny test corpus makes every shared word "rare"; switch the anchor rule off here.
    s = sd.settings({"anchor_emb_min": 0.99})
    sc = sd.score_pair(b, a, _idf(a, b), s)
    assert sc["duplicate"] and sc["rule"].startswith("incident:")
    b.published_at = "2026-11-27 12:00:00"  # 4h later: outside incident_max_hours
    assert not sd.score_pair(b, a, _idf(a, b), s)["rule"].startswith("incident")


# 30 Nov 2026: three reports of one AZS strike; two recap the previous day without
# a "Нагадаємо" marker ("Вчора, 29 листопада, …", "Напередодні …").
AZS_OBJ = ("Перший вибух у Харкові пролунав близько 07:33. Міський голова Ігор Терехов уточнив: "
           "прилетіло по АЗС у Київському районі. Відомо, що ворог випустив по місту дрон.\n"
           "Нагадаємо, що цілий день 29 листопада Харків був під атакою росіян. «Прильоти» були у "
           "трьох районах: Немишлянському, Київському та Шевченківському.")
AZS_SQ = ("30 листопада о 7:33 росіяни вдарили по АЗС у Київському районі Харкова. За даними мера "
          "Ігоря Терехова, зафіксовано влучення по автозаправці.\nВчора, 29 листопада, російські "
          "FPV-дрони атакували три райони Харкова: Київський, Салтівський, Немишлянський.")
AZS_2DAY = ("Вранці 30 листопада росіяни атакували Харків.\nЯк повідомив міський голова Ігор Терехов, "
            "ворожий дрон влучив у заправку в Київському районі міста.\nНапередодні\nросіяни увесь день "
            "тероризували місто обстрілами. У місті пошкоджені п'ять багатоквартирних будинків, десять "
            "автомобілів, два магазини, аптека та медичний заклад.")


def test_prior_day_recap_does_not_leak_into_incident_slots():
    s = sd.settings({})
    obj = sd.incident_slots("Ранок у Харкові розпочався з вибухів: атакована АЗС", AZS_OBJ, None,
                            "2026-11-30 05:40:14")
    sq = sd.incident_slots("Вранці 30 листопада росіяни вдарили по АЗС у Харкові", AZS_SQ, None,
                           "2026-11-30 06:17:00")
    day2 = sd.incident_slots("Ворог вдарив дроном по заправці в Харкові", AZS_2DAY, None,
                             "2026-11-30 08:06:00")
    assert sq["places"] == {"київськ"} and day2["targets"] == {"fuel"}
    assert sd.incident_match(sq, obj, s)[0]
    assert sd.incident_match(day2, obj, s)[0]


def test_recap_dates_do_not_trigger_date_veto():
    a = _doc(1, "Ранок у Харкові розпочався з вибухів: атакована АЗС", AZS_OBJ,
             "2026-11-30 05:40:14", "objectiv", [1, 0])
    b = _doc(2, "Ворог вдарив дроном по заправці в Харкові", AZS_2DAY,
             "2026-11-30 08:06:00", "2day", _emb_with_cos(0.93))
    assert a.dates == set() and a.all_dates == {(29, 11)} and b.dates == {(30, 11)}
    sc = sd.score_pair(b, a, _idf(a, b), sd.settings({"anchor_emb_min": 0.99}))
    assert sc["veto"] == "" and sc["rule"].startswith("incident:")


def test_first_sentence_about_yesterday_is_kept():
    # A morning report about last evening's strike opens with "Вчора ввечері" - that is the news.
    lead = sd.incident_lead("Удар по Харкову", "Вчора ввечері дрон влучив у школу. Інше речення.",
                            published_at="2026-11-30 06:00:00")
    assert "школу" in lead
    # Different days' stories that only name dates in the body still get the date veto.
    a = _doc(1, "Графік відключень", "Ключове: 29 листопада діятимуть відключення. " * 10,
             "2026-11-28 21:00:00", "a", [1, 0])
    b = _doc(2, "Графік відключень", "Ключове: 28 листопада діятимуть відключення. " * 10,
             "2026-11-28 09:00:00", "b", [1, 0])
    assert sd.score_pair(a, b, _idf(a, b), sd.settings({}))["veto"] == "date_conflict"


# 30 Nov 2026: one rabies case reported by Інфосіті (hromada in the headline) and
# Суспільне (village in the headline); neither headline is a strike.
RABIES_INFOCITY = ("26 листопада в селі Козіївка загинула домашня кішка. Власниця звернулася до "
                   "Краснокутської дільниці ветеринарної медицини. На території села Козіївка "
                   "Краснокутської громади введено карантинні обмеження.")
RABIES_SUSPILNE = ("У Краснокутській громаді зафіксували випадок сказу у домашнього кота. У селі ввели "
                   "карантин. На території села Козіївка Краснокутської громади введено карантинні обмеження.")
RABIES_OTHER = ("У селі Пісочин Харківської громади собака покусала дитину, у тварини підтвердили сказ. "
                "На території села Пісочин введено карантинні обмеження.")


# Tiny test corpus makes every shared word "rare": isolate the rule under test.
NO_SCORE_RULES = {"anchor_emb_min": 0.99, "score_threshold": 9, "emb_strong": 0.999}


def test_event_rule_same_rabies_case_matches():
    s = sd.settings({})
    a = sd.incident_slots("У Краснокутській громаді на Харківщині запровадили карантин через сказ у кішки",
                          RABIES_INFOCITY)
    b = sd.incident_slots("Сказ у домашнього кота на Харківщині: у селі Козіївці ввели карантин",
                          RABIES_SUSPILNE)
    assert a["events"] == b["events"] == {"rabies"}
    assert sd.event_match(a, b, s) == (True, "rabies+place")
    da = _doc(1, "У Краснокутській громаді на Харківщині запровадили карантин через сказ у кішки",
              RABIES_INFOCITY * 2, "2026-11-30 11:38:00", "infocity", [1, 0])
    db = _doc(2, "Сказ у домашнього кота на Харківщині: у селі Козіївці ввели карантин",
              RABIES_SUSPILNE * 2, "2026-11-30 12:02:02", "suspilne", _emb_with_cos(0.945))
    sc = sd.score_pair(db, da, _idf(da, db), sd.settings(NO_SCORE_RULES))
    assert sc["duplicate"] and sc["rule"] == "event:rabies+place"
    db.published_at = "2026-12-01 08:00:00"  # 20h later: outside event_max_hours
    assert not sd.score_pair(db, da, _idf(da, db), sd.settings(NO_SCORE_RULES))["duplicate"]


def test_event_rule_different_outbreaks_and_roundups_do_not_match():
    s = sd.settings({})
    a = sd.incident_slots("У Краснокутській громаді запровадили карантин через сказ у кішки", RABIES_INFOCITY)
    other = sd.incident_slots("На Харківщині через сказ у собаки ввели карантин", RABIES_OTHER)
    assert sd.event_match(a, other, s)[0] is False
    stats = sd.incident_slots("За рік на Харківщині зафіксували 44 випадки сказу", RABIES_INFOCITY)
    assert sd.event_match(a, stats, s) == (False, "roundup")
    vacc = sd.incident_slots("На Харківщині триває вакцинація домашніх тварин проти сказу", RABIES_INFOCITY)
    assert sd.event_match(a, vacc, s) == (False, "roundup")
    # "сказав" is not rabies.
    assert sd.event_types("Терехов сказав, що карантину не буде") == set()
    # Same hromada, different village: different outbreak.
    v2 = sd.incident_slots("Сказ у кота: у селі Мурафа ввели карантин",
                           "На території села Мурафа Краснокутської громади введено карантинні обмеження.")
    assert sd.event_match(a, v2, s)[0] is False


# 1 Dec 2026: one police release (theft from a car at a Lyubotyn cemetery) rewritten
# with synonyms; ATN names only "Харківщина" in its headline, Обʼєктив omits the 45k total.
THEFT_ATN = ("На Харківщині чоловік обікрав припарковане на кладовищі авто. Зловмисника затримано. "
             "Інцидент стався 13 листопада на території кладовища у місті Люботин. Загальна сума збитків "
             "перевищила 45 тисяч гривень. Під час обшуку у чоловіка вилучили 400 доларів та 1700 гривень, "
             "а ще 500 євро він уже встиг витратити. Йому повідомили про підозру за ч. 4 ст. 185 ККУ.")
THEFT_OBJ = ("Подія сталася ще 13 листопада у Люботині, пишуть у поліції. Злодій помітив припарковане авто "
             "на території цвинтаря та вирішив вкрасти з нього гроші. Правоохоронці вилучили у нього 400 "
             "доларів та 1700 гривень. Ще 500 євро порушник встиг витратити. Підозра за ч. 4 ст. 185 ККУ.")
THEFT_OTHER = ("У Люботині чоловік викрав велосипед з під'їзду. Подія сталася 29 листопада. Вартість "
               "велосипеда - 12 000 гривень. Йому повідомили про підозру за ч. 4 ст. 185 ККУ.")


def _crime_docs(text_b, title_b="У Люботині чоловік украв гроші із припаркованого на цвинтарі авто",
                pub_b="2026-12-01 09:07:39"):
    a = _doc(1, "Викрав понад 45 тис. грн із машини на кладовищі: на Харківщині затримано зловмисника",
             THEFT_ATN, "2026-12-01 09:05:17", "atn", [1, 0])
    b = _doc(2, title_b, text_b, pub_b, "objectiv", _emb_with_cos(0.948))
    return a, b


def test_crime_rule_same_case_matches():
    a, b = _crime_docs(THEFT_OBJ)
    assert a.slots["crimes"] == b.slots["crimes"] == {"theft"}
    assert a.slots["places"] == b.slots["places"] == {"люботин"}
    sc = sd.score_pair(b, a, _idf(a, b), sd.settings(NO_SCORE_RULES))
    assert sc["duplicate"] and sc["rule"].startswith("crime:theft+place+")
    # The criminal-code article (ст. 185) is not a case fact; amounts and the crime date are.
    facts = sd.crime_facts(a, b, _idf(a, b), sd.settings({}))
    assert "#185" not in facts and "#1700" in facts and "date:13.11" in facts


def test_crime_rule_different_case_digest_and_window():
    s = sd.settings(NO_SCORE_RULES)
    # Same town and crime type, different case: no shared amounts or date.
    a, b = _crime_docs(THEFT_OTHER, "У Люботині чоловік украв велосипед")
    assert sd.crime_match(a, b, _idf(a, b), s) == (False, "few_facts")
    # A police digest with several thefts.
    a, b = _crime_docs(THEFT_OBJ + " У Мерефі викрали телефон. У Зміїві - гаманець.",
                       "За тиждень поліція Харківщини розкрила кілька крадіжок")
    assert sd.crime_match(a, b, _idf(a, b), s)[1] in {"roundup", "place_mismatch"}
    # Not a crime headline.
    a, b = _crime_docs(THEFT_OBJ, "У Люботині відкрили новий сквер")
    assert sd.crime_match(a, b, _idf(a, b), s) == (False, "no_shared_crime")
    # Outside crime_max_hours.
    a, b = _crime_docs(THEFT_OBJ, pub_b="2026-12-02 06:00:00")
    assert not sd.score_pair(b, a, _idf(a, b), s)["duplicate"]


def test_crime_types_headlines():
    assert sd.crime_types("Викрав понад 45 тис. грн із машини") == {"theft"}
    assert sd.crime_types("У Люботині чоловік украв гроші") == {"theft"}
    assert sd.crime_types("Терехов розповів про кладовище") == set()
    assert sd.CRIME_ROUNDUP_RE.search("за добу поліція затримала 5 осіб".casefold())


# --- recap rule (a later story retells an earlier one in a "Раніше …" sentence) ---

NET_LOCAL_TITLE = "У передмісті Харкова через негоду впала антидронова сітка: рух на одній із доріг ускладнений"
NET_LOCAL = "Антидронова сітка впала на дорогу на Харківщині / Фото: Олександр Гололобов\nНа Харківщині виникли серйозні проблеми з рухом на дорозі між Дергачами та Малою Данилівкою. На ділянці працюють відповідні служби, а водіїв закликають не намагатися проїхати через місце проведення робіт.\nПро це\nповідомив\nголова Малоданилівської громади Олександр Гололобов, передає Слобідський край.\nНаразі рух на автомобільній дорозі державного значення між Малою Данилівкою та Дергачами фактично паралізований. На місці працюють відповідні служби, які займаються вирішенням ситуації.\nВодіям, які прямують із Дергачів у напрямку Малої Данилівки або у зворотному напрямку, рекомендують їхати в об'їзд через селище Лужок, село Караван та Малоданилівський ліцей із виїздом на залізничний переїзд поблизу станції Лозовенька.\nУ громаді закликають не намагатися проїхати через місце проведення робіт, оскільки це заважає фахівцям і затримує усунення проблеми.\nТакож водіїв просять не їхати через мікрорайон «Поле чудес», а користуватися альтернативним маршрутом через населені пункти Малоданилівської громади.\nНагадаємо, що\nна Харківщині очікуються мокрий сніг,\nслабкий туман та ожеледиця на дорогах. Через налипання мокрого снігу в регіоні оголосили I рівень небезпечності — жовтий."
NET_ROUNDUP_TITLE = "Антидронові сітки не витримали ваги снігу: дорожники відновлюють рух трасами Харківщини"
NET_ROUNDUP = "На Харківщині на кількох автомобільних дорогах державного значення зафіксували пошкодження та провисання антидронових сіток під вагою снігу. Проблеми виникли також майже по всій протяжності кільцевої дороги Харкова. Про це повідомили у Службі відновлення та розвитку інфраструктури у Харківській області. Протягом доби пошкодження та провисання антидронових сіток усували на окремих ділянках таких автомобільних доріг: Р-46 Харків – Охтирка; Н-26 Чугуїв – Мілове; М-03 Київ – Харків – Довжанський; Т-21-03 Харків – Золочів – КПП «Олександрівка». Провисання антидронових сіток спостерігалося також майже по всій протяжності кільцевої дороги Харкова. За інформацією Служби відновлення, затримок руху вдалося уникнути. Раніше голова Малоданилівської громади Олександр Гололобов повідомляв, що рух між Малою Данилівкою та Дергачами був паралізований. На оприлюдненому ним фото видно, що під вагою снігу антидронова сітка провисла та місцями опустилася на проїжджу частину. Водіїв закликали користуватися альтернативним маршрутом та не намагатися проїхати через місце проведення робіт."
POWER_TITLE = "Удари рф по енергетиці залишили без світла частину Харківщини"
POWER = "Станом на ранок 13 грудня через російські удари по енергетичній інфраструктурі частина споживачів Харківщини та ще восьми областей залишається без електропостачання. Повторні атаки та повітряні тривоги ускладнюють відновлення подачі електроенергії. Про це повідомили в Міненерго. Внаслідок російських обстрілів знеструмлено частину споживачів у Вінницькій, Донецькій, Житомирській, Запорізькій, Миколаївській, Рівненській, Сумській, Харківській та Чернігівській областях. Повторні удари по енергетичній інфраструктурі та постійні повітряні тривоги збільшують час, необхідний для проведення ремонтних робіт. Раніше голова Малоданилівської громади Олександр Гололобов повідомив, що відсутність електроенергії в громаді пов’язана з технологічними проблемами, спричиненими негодою. Влучань та обривів ліній електропередачі не зафіксовано. Енергетики найближчим часом мають розпочати відновлювальні роботи, повернути світло планують орієнтовно до обіду."
ADVANCE_OLD_TITLE = "Росіяни просунулися на півночі від Харкова біля Козачої Лопані – DeepState"
ADVANCE_OLD = "12 листопада автори проекту Deep State\nоновили\nкарти бойових дій, вказавши на просуванні противника на півночі Харківської області.\nЗгідно з картами Deep State, ворог окупував нові території на півночі від Харкова. Так, під контроль росіян перейшли землі поблизу Козачої Лопані.\nНагадаємо, востаннє аналітики проекту DeepState\nоновлювали карту бойових дій\nу районі Козачої Лопані 4 листопада. Тоді проект повідомляв про просування російських військ. У той же день начальник Дергачівської ГВА Вячеслав Задоренко\nпрокоментував ситуацію в Козачій Лопані\nта дані DeepState про просування російських військ. За його словами, інформація “трохи не відповідає дійсності”."
ADVANCE_NEW_TITLE = "На півночі від Харкова зафіксували просування ворога"
ADVANCE_NEW = "Аналітики зафіксували просування ворога в районі Козачої Лопані Дергачівської громади.\nЗміни на лінії зіткнення відбулися на південно-східних околицях прикордонного селища, що на північ від Харкова. Такі дані були зафіксовані\n\"Ворог просунувся поблизу Козачої Лопані. Розширилась сіра зона поблизу Вільного, Кучерева Яру та Красноподілля\", розповіли аналітики ресурсу\nDeepState\n.\nРаніше керівник Дергачівської СВА В'ячеслав Задоренк повідомляв, що на цій прикордонній ділянці вже тривалий час діє тактика інфільтрації малих російських груп, які українські захисники постійно виявляють та знищують, не даючи розширити лінію фронту в бік Харкова.\nВодночас у Генеральному штабі\nповідомили\nпро відсутність бойових дій минулої доби.\n\"На Південно-Слобожанському напрямку минулої доби ворог штурмових дій не проводив. На Куп’янському напрямку активних дій ворога не зафіксовано\", йдеться в повідомленні.\nЯк писав KHARKIV Today,\n\"Знову пішла шизофренія\". У ЗСУ спростували заяви росіян про просування на Харківщині\n. В Угрупування об'єднаних сил кажуть про оперативну паузу на східному фронті."
DNIPRO_FIRE_TITLE = "У Дніпрі 10 грудня пролунали вибухи: зайнялася пожежа у багатоповерхівці"
DNIPRO_FIRE = "Ввечері 10 грудня у Дніпрі пролунали вибухи. Мешканці повідомляли у соцмережах про гучні звуки, пише «Наше місто».\nГолова Дніпропетровської ОВА Олександр Ганжа\nповідомив\n, що внаслідок ворожого удару у Дніпрі, попередньо, зайнялася пожежа у багатоповерхівці.\nНа місце виїхали всі екстрені служби.\nІнформація про постраждалих встановлюється.\nНагадаємо:\nСвітло, вода та медикаменти: як у Дніпрі забезпечують автономну роботу лікарень."
DNIPRO_CORRECTION_TITLE = "Пожежа в багатоповерхівці не підтвердилась: в Дніпрі уточнили, що пошкоджено натомість"
DNIPRO_CORRECTION = "В ОВА уточнили інформацію про обстріл. Фото умовне\nУвечері 10 грудня російські війська завдали ракетного удару по Дніпру. Внаслідок атаки пошкоджень зазнало одне з підприємств міста.\nПісля удару з’явилася попередня інформація про можливе займання у багатоповерхівці. Однак під час обстеження місць влучання фахівці її не підтвердили.\nНа місцях працювали екстрені служби. Інформація про можливих постраждалих уточнюється.\nРаніше начальник Дніпропетровської ОВА Олександр Ганжа повідомляв про атаку на місто та закликав мешканців перебувати в укриттях. Голова Дніпропетровської обласної ради Микола Лукашук також інформував про вибухи в Дніпрі та можливість повторних ударів.\nДо цього Повітряні сили попереджали про загрозу балістичного удару по Дніпру."


def _idf_realistic(*docs):
    # The recap rule needs a corpus the size of the real IDF window (hundreds of
    # stories), so that a fact word used by only the two stories is rare (idf >= 4).
    # Common news vocabulary (officials, communities, "російський") appears in a third of
    # the corpus, as in the real one, so only genuinely distinctive fact words are rare.
    common = "Начальник обласної військової адміністрації повідомив, що російські війська атакували громаду, голова громади розповів про ситуацію."
    extra = []
    for i in range(400):
        t = "Новина %d про погоду у Сумах, мороз і сніг, синоптик Петренко%d" % (i, i)
        if i % 3 == 0:
            t += " " + common
        extra.append(sd.make_doc(None, "", t, None))
    return sd.Idf(list(docs) + extra)


def _pair(title_a, text_a, pub_a, src_a, title_b, text_b, pub_b, src_b, cos=0.93):
    a = _doc(1, title_a, text_a, pub_a, src_a, [1, 0])
    b = _doc(2, title_b, text_b, pub_b, src_b, _emb_with_cos(cos))
    return a, b


def test_recap_rule_catches_roundup_retelling_fallen_antidrone_net():
    # 13.12.2026: SLK on the net that fell between Mala Danylivka and Dergachi, then ATN's
    # round-up of sagging nets that retells it ("Раніше … Гололобов повідомляв … паралізований").
    a, b = _pair(NET_LOCAL_TITLE, NET_LOCAL, "2026-12-13 07:52:00", "slk",
                 NET_ROUNDUP_TITLE, NET_ROUNDUP, "2026-12-13 08:38:40", "atn", cos=0.937)
    assert b.recaps and b.recaps[0].startswith("Раніше голова Малоданилівської")
    sc = sd.score_pair(b, a, _idf_realistic(a, b), sd.settings({}))
    assert sc["duplicate"] and sc["rule"].startswith("recap:")
    assert "парал" in sc["rule"]
    # Argument order does not matter: direction comes from the publish time.
    assert sd.score_pair(a, b, _idf_realistic(a, b), sd.settings({}))["rule"].startswith("recap:")


def test_recap_rule_ignores_same_official_quoted_about_another_event():
    # The power-cut story quotes the same hromada head in its "Раніше …" sentence, but
    # about electricity, not the blocked road.
    a, b = _pair(NET_LOCAL_TITLE, NET_LOCAL, "2026-12-13 07:52:00", "slk",
                 POWER_TITLE, POWER, "2026-12-13 09:11:32", "atn", cos=0.93)
    assert not sd.score_pair(b, a, _idf_realistic(a, b), sd.settings({}))["rule"].startswith("recap:")


def test_recap_rule_names_alone_are_not_enough():
    # Both about an advance near Kozacha Lopan, but the recap only names the official
    # who commented earlier; no fact of the earlier story is retold.
    a, b = _pair(ADVANCE_OLD_TITLE, ADVANCE_OLD, "2026-12-12 06:11:01", "objectiv",
                 ADVANCE_NEW_TITLE, ADVANCE_NEW, "2026-12-12 10:23:14", "2day", cos=0.936)
    assert not sd.score_pair(b, a, _idf_realistic(a, b), sd.settings({}))["rule"].startswith("recap:")


def test_recap_rule_keeps_corrections_and_respects_window_and_same_source():
    a, b = _pair(DNIPRO_FIRE_TITLE, DNIPRO_FIRE, "2026-12-10 18:45:43", "nashemisto",
                 DNIPRO_CORRECTION_TITLE, DNIPRO_CORRECTION, "2026-12-10 19:18:54", "dnepr-info", cos=0.95)
    assert not sd.recap_match(b, a, _idf_realistic(a, b), sd.settings({}), 0.95, 0.5, 0.55)
    # Outside recap_max_hours.
    a, b = _pair(NET_LOCAL_TITLE, NET_LOCAL, "2026-12-13 07:52:00", "slk",
                 NET_ROUNDUP_TITLE, NET_ROUNDUP, "2026-12-13 15:00:00", "atn", cos=0.937)
    assert sd.recap_match(b, a, _idf_realistic(a, b), sd.settings({}), 0.937, 0.5, 7.1) == ""
    # Same outlet: follow-ups stay governed by the same-source veto.
    a, b = _pair(NET_LOCAL_TITLE, NET_LOCAL, "2026-12-13 07:52:00", "slk",
                 NET_ROUNDUP_TITLE, NET_ROUNDUP, "2026-12-13 08:38:40", "slk", cos=0.937)
    sc = sd.score_pair(b, a, _idf_realistic(a, b), sd.settings({}))
    assert not sc["duplicate"] and sc["veto"] == "same_source"


# 23.12 Odesa: two duplicate strike stories passed because «атак» (genitive plural) and
# «житловий будинок» were not recognised.
def test_genitive_plural_atak_and_zhytlovyi_budynok():
    t = "В Одесі внаслідок ворожих атак пошкоджено інфраструктуру та житловий будинок"
    assert sd.ATTACK_RE.search(t)
    assert sd.TARGET_RES["house"].search(t.casefold())
    assert sd.TARGET_RES["house"].search("пошкоджено кілька житлових будинків")
    assert not sd.ATTACK_RE.search("У місті відкрили нову бібліотеку")
    assert not sd.WEAPON_RES["missile"].search("тенісна ракетка")
    assert sd.WEAPON_RES["missile"].search("удар ракетою")
