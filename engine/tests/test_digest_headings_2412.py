"""24.12.2026: daily digest <h2> headings off topic / duplicated («Підсумки дня на Харківщині, 24 грудня»).

Live digest had: «Суди та правоохоронці» (murder plot near court, OK), «Надзвичайні події та ДТП» (a local fire brigade
opened in Spivakivka — not an emergency), «Суди та правоохоронці» again (Derhachi council handed equipment to the 239th
ZSU training centre — «інтерактивні» contains «теракт»), «Відновлення та будівництво» (єВідновлення)."""
from datetime import date

from newsfeed import attack_wave as aw

DAY = date(2026, 12, 24)

COURT = {
    "title": "У Харкові попередили вбивство біля суду через помсту: підозрюваного взято під варту",
    "content_text": "У Харкові попередили вбивство біля суду через помсту: підозрюваного взято під варту. "
                    "43-річний громадянин Азербайджану, який мешкає у Харкові, планував застрелити свого кривдника, "
                    "щойно той вийде з-під варти після оголошення вироку.",
    "feed_id": "tg-prokuratura", "published_at": "2026-12-24 11:29:54",
}
FIRE_UNIT = {
    "title": "Посилення цивільного захисту Ізюмщини: у Співаківці розпочав роботу підрозділ МПО",
    "content_text": "Посилення цивільного захисту Ізюмщини: у Співаківці розпочав роботу підрозділ МПО. "
                    "У селі Співаківка Оскільської сільської територіальної громади відбулася важлива подія – розпочав "
                    "функціонувати підрозділ місцевої пожежної охорони (МПО), який обслуговуватиме навколишні населені "
                    "пункти громади.",
    "feed_id": "tg-izium-rva", "published_at": "2026-12-24 12:24:36",
}
ZSU_AID = {
    "title": "Продовжуємо зміцнювати матеріально-технічну базу Збройних сил України",
    "content_text": "Продовжуємо зміцнювати матеріально-технічну базу Збройних сил України. Дергачівська міська рада "
                    "передала на потреби 239-го Центру підготовки підрозділів СВ ЗСУ дві інтерактивні панелі, "
                    "10 планшетів та 5 ноутбуків. Усю техніку загальною вартістю понад 640 000 гривень придбано коштом "
                    "місцевого бюджету.",
    "feed_id": "tg-derhachi-mva", "published_at": "2026-12-24 13:19:36",
}
EVIDNOVLENNYA = {
    "title": "«Понад 54 тисячі мешканців Харківщини отримали кошти на ремонт пошкодженого житла», – Олег Синєгубов",
    "content_text": "«Понад 54 тисячі мешканців Харківщини отримали кошти на ремонт пошкодженого житла», – Олег Синєгубов. "
                    "У Харківській області триває реалізація державної програми «єВідновлення». Компенсації на ремонт "
                    "пошкодженого житла вже отримали 54 297 заявників на загальну суму 5,5 мільярда гривень.",
    "feed_id": "tg-kharkivoda", "published_at": "2026-12-24 13:49:18",
}

BODY = "\n".join([
    "<p>У Харкові взяли під варту чоловіка, якого підозрюють у підготовці вбивства біля суду. На Ізюмщині запрацювала "
    "місцева пожежна охорона, а на Харківщині виплати на ремонт житла за програмою «єВідновлення» отримали 54 297 заявників.</p>",
    "<p>43-річного громадянина Азербайджану підозрюють у підготовці вбивства біля суду в Харкові. Його взяли під варту, "
    "повідомили 24 грудня в Харківській обласній прокуратурі.</p>",
    "<p>У Співаківці Оскільської сільської територіальної громади почав працювати підрозділ місцевої пожежної охорони. "
    "Він обслуговуватиме і навколишні населені пункти громади, поінформували в Ізюмській районній військовій адміністрації.</p>",
    "<p>Дві інтерактивні панелі, 10 планшетів і п’ять ноутбуків отримав 239-й Центр підготовки підрозділів Сухопутних військ "
    "ЗСУ від Дергачівської міської ради. Техніку вартістю понад 640 тисяч гривень придбали за кошти місцевого бюджету.</p>",
    "<p>На Харківщині 54 297 заявників отримали за програмою «єВідновлення» загалом 5,5 мільярда гривень на ремонт житла.</p>",
])


def _heads(body):
    return [aw._daily_plain(b) for b in aw._daily_split_blocks(body) if aw._daily_is_section_block(b)]


def _section_of(body, needle):
    cur = ""
    for b in aw._daily_split_blocks(body):
        if aw._daily_is_section_block(b):
            cur = aw._daily_plain(b)
        elif needle in aw._daily_plain(b):
            return cur
    raise AssertionError(needle)


def test_interactive_panels_is_not_a_terror_attack():
    assert aw._daily_categories("передала дві інтерактивні панелі")[0] == []
    assert "crime" in aw._daily_categories("СБУ запобігла теракту в Харкові")[0]
    assert "crime" in aw._daily_categories("Теракт біля відділення поліції")[0]


def test_2412_four_stories_get_their_proper_sections():
    assert aw.daily_event_section(COURT) == "crime"
    assert aw.daily_event_section(FIRE_UNIT) != "emergency"
    assert aw.daily_event_section(FIRE_UNIT) == "community"
    assert aw.daily_event_section(ZSU_AID) == "defense"
    assert aw.daily_event_section(EVIDNOVLENNYA) == "infra"


def test_real_fire_and_accident_stay_emergency():
    assert aw.daily_event_section({"title": "У Харкові горіла квартира: рятувальники евакуювали мешканців",
                                   "content_text": "Пожежа сталася у п’ятиповерхівці."}) == "emergency"
    assert aw.daily_event_section({"title": "Пожежники загасили пожежу в приватному будинку на Ізюмщині",
                                   "content_text": "Місцева пожежна охорона ліквідувала займання."}) == "emergency"
    assert aw.daily_event_section({"title": "ДТП на окружній Харкова: перекинувся автобус",
                                   "content_text": "Постраждали троє людей."}) == "emergency"


def test_2412_digest_headings_are_on_topic_and_unique():
    news = [COURT, FIRE_UNIT, ZSU_AID, EVIDNOVLENNYA]
    out = aw._daily_strip_marks(aw.structure_daily_body(BODY, news, "kharkiv", DAY, False))
    heads = _heads(out)
    assert len(heads) == len(set(heads)), heads
    assert heads.count("Суди та правоохоронці") == 1
    assert "Надзвичайні події та ДТП" not in heads
    assert _section_of(out, "громадянина Азербайджану") == "Суди та правоохоронці"
    assert _section_of(out, "Співаківці") == "Громади області"
    assert _section_of(out, "239-й Центр") == "Допомога ЗСУ та оборона"
    assert _section_of(out, "загалом 5,5 мільярда") == "Відновлення та будівництво"
    paras = [b for b in aw._daily_split_blocks(BODY) if b.startswith("<p")]
    assert sorted(b for b in aw._daily_split_blocks(out) if b.startswith("<p")) == sorted(paras)


def test_city_and_oblast_same_theme_share_one_heading():
    oblast_court = {
        "title": "На Ізюмщині поліція затримала чоловіка, підозрюваного у крадіжці",
        "content_text": "Поліцейські Ізюмського району затримали чоловіка, якого підозрюють у крадіжці.",
        "feed_id": "tg-police", "published_at": "2026-12-24 15:00:00",
    }
    news = [COURT, oblast_court, EVIDNOVLENNYA]
    body = "\n".join([
        "<p>У Харкові взяли під варту чоловіка, підозрюваного у підготовці вбивства, а на Ізюмщині затримали крадія.</p>",
        "<p>43-річного громадянина Азербайджану підозрюють у підготовці вбивства біля суду в Харкові.</p>",
        "<p>На Ізюмщині поліція затримала чоловіка, підозрюваного у крадіжці з будинку.</p>",
        "<p>На Харківщині 54 297 заявників отримали за програмою «єВідновлення» кошти на ремонт житла.</p>",
    ])
    assert aw.daily_event_scope(COURT, "kharkiv") == "city"
    assert aw.daily_event_scope(oblast_court, "kharkiv") == "oblast"
    out = aw._daily_strip_marks(aw.structure_daily_body(body, news, "kharkiv", DAY, False))
    heads = _heads(out)
    assert len(heads) == len(set(heads)), heads
    assert heads.count("Суди та правоохоронці") == 1
    assert _section_of(out, "Азербайджану") == "Суди та правоохоронці"
    assert _section_of(out, "крадіжці") == "Суди та правоохоронці"
    # city story stays before the oblast story of the same theme
    assert out.index("Азербайджану") < out.index("крадіжці")
    again = aw._daily_strip_marks(aw.structure_daily_body(out, news, "kharkiv", DAY, False))
    assert again == out


def test_merge_duplicate_headings_helper():
    blocks = ["<p>Лід.</p>", "<h2>Суди та правоохоронці</h2>", "<p>А</p>", "<h2>Транспорт</h2>", "<p>Б</p>",
              "<h2>Суди та правоохоронці</h2>", "<p>В</p>"]
    assert aw._daily_merge_duplicate_headings(blocks) == [
        "<p>Лід.</p>", "<h2>Суди та правоохоронці</h2>", "<p>А</p>", "<p>В</p>", "<h2>Транспорт</h2>", "<p>Б</p>"]
    nodup = blocks[:5]
    assert aw._daily_merge_duplicate_headings(nodup) == nodup
