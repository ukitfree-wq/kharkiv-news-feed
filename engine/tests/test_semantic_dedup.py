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
