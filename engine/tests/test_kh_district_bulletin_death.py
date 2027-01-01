"""2026-12-22: t.me/kupyansk_rva/51543 «Оперативна інформація по Куп'янському району станом на
10:00 22 грудня 2026 року» (11:39 Kyiv) reported a civilian man killed by an FPV drone near
Hrushivka, but was dropped as not_news:kh_daily_recap (and would also be dropped by volume
control as not_news:operational_info). Dumka published it at 12:28 from the same RVA.

A district / community bulletin in kharkiv-primary is now kept when its body reports a person
killed by an attack. Bulletins without deaths, DSNS oblast summaries, front-line daily reports
and dnipro-primary are unchanged."""

from newsfeed.primary_filter import is_kh_district_bulletin_with_death, kharkiv_routine_reason as kr
from newsfeed.volume_control import drop_reason

KUPIANSK_TITLE = "Оперативна інформація по Куп’янському району станом на 10:00 22 грудня 2026 року"
KUPIANSK_BODY = (
    KUPIANSK_TITLE + "\n\n21 грудня 17:06 на дорозі біля с. Грушівка, Кіндрашівська громада, внаслідок "
    "ворожого обстрілу із застосуванням FPV дрону загинув цивільний чоловік 45-50 років. Інформація "
    "уточнюється.\n\n21 грудня 07:15 с. Просянка, Кіндрашівська громада, внаслідок ворожого обстрілу із "
    "застосуванням FPV дрону пошкоджено автомобіль екстреної медичної допомоги. Без постраждалих.\n\n"
    "21 грудня 14:22 с. Гнилиця Перша, Великобурлуцька громада, під час проведення евакуації внаслідок "
    "ворожого обстрілу (тип озброєння встановлюється), зазнав поранень цивільний чоловік."
)
IZIUM_TITLE = "Оперативна інформація по Ізюмському району станом на 07:00 21 грудня 2026 року"
IZIUM_BODY = (
    IZIUM_TITLE + ".\nПротягом минулої доби внаслідок обстрілів пошкоджено об'єкти цивільної "
    "інфраструктури:\nУ місті Барвінкове в результаті атаки із застосуванням БпЛА пошкоджено складську "
    "будівлю цивільного підприємства. Інформація щодо постраждалих не надходила.\nУ селі Бугаївка "
    "Куньєвської сільської територіальної громади ворожий FPV-дрон атакував цивільне авто. На жаль, "
    "загинув один мирний житель. Висловлюємо глибоке співчуття родині загиблого."
)
BOROVA_TITLE = "Ситуація в Борівській громаді станом на 21 грудня 2026 року"
BOROVA_BODY = (
    BOROVA_TITLE + "\n20 грудня у селі Гаврилівка Підвисочанського старостинського округу виявили тіло "
    "цивільного чоловіка 1972 року народження. За попередньою інформацією, він загинув унаслідок "
    "влучання ворожого FPV-дрона, ймовірно, напередодні."
)
KUPIANSK_CALM_TITLE = "Оперативна інформація по Куп’янському району станом на 10:00 21 грудня 2026 року"
KUPIANSK_CALM_BODY = (
    KUPIANSK_CALM_TITLE + "\n20 грудня с. Просянка, Кіндрашівська громада, внаслідок ворожого обстрілу "
    "із застосуванням FPV дрону пошкоджено автомобіль. Без постраждалих.\nНа Куп’янському напрямку "
    "відбулося дві атаки ворога поблизу Петропавлівки."
)


def _vc(title, text, region="kharkiv-primary"):
    return drop_reason({"title": title, "content_text": text, "feed_id": "kupyansk_rva"}, region)


def test_district_bulletin_reporting_a_death_is_kept():
    for title, body in ((KUPIANSK_TITLE, KUPIANSK_BODY), (IZIUM_TITLE, IZIUM_BODY), (BOROVA_TITLE, BOROVA_BODY)):
        assert is_kh_district_bulletin_with_death(title, body), title
        assert kr(title, body, "kharkiv-primary") == "", title
        assert _vc(title, body) == "", title


def test_district_bulletin_without_deaths_stays_dropped():
    assert not is_kh_district_bulletin_with_death(KUPIANSK_CALM_TITLE, KUPIANSK_CALM_BODY)
    assert kr(KUPIANSK_CALM_TITLE, KUPIANSK_CALM_BODY, "kharkiv-primary") == "not_news:kh_daily_recap"
    assert _vc(KUPIANSK_CALM_TITLE, KUPIANSK_CALM_BODY) == "not_news:operational_info"
    # injuries alone do not rescue a bulletin
    injured = KUPIANSK_CALM_BODY + "\nВнаслідок обстрілу поранено цивільного чоловіка."
    assert kr(KUPIANSK_CALM_TITLE, injured, "kharkiv-primary") == "not_news:kh_daily_recap"


def test_negated_deaths_do_not_rescue():
    body = KUPIANSK_CALM_BODY + "\nВнаслідок ворожого обстрілу ніхто не загинув."
    assert not is_kh_district_bulletin_with_death(KUPIANSK_CALM_TITLE, body)


def test_dsns_oblast_summary_and_front_report_stay_dropped():
    dsns = "Харківська область: оперативна інформація станом на 07:00 17 грудня 2026 року"
    dsns_body = dsns + "\nУ Харкові внаслідок масованої російської атаки виникли пожежі, 3 особи загинуло."
    assert kr(dsns, dsns_body, "kharkiv-primary") == "not_news:kh_daily_recap"
    front = "У Харківській області відбулося вісім боєзіткнень за минулу добу"
    assert kr(front, front + " Загинув окупант.", "kharkiv-primary") == "not_news:kh_daily_recap"


def test_dnipro_primary_unchanged():
    assert kr(KUPIANSK_TITLE, KUPIANSK_BODY, "dnipro-primary") == "not_news:kh_daily_recap"
    assert _vc(KUPIANSK_TITLE, KUPIANSK_BODY, "dnipro-primary") == "not_news:operational_info"
