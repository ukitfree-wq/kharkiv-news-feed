"""2026-12-22: t.me/synegubov/28845 «Протягом минулої доби ворожих ударів зазнали 9 населених
пунктів Харківської області» (08:26 Kyiv, photos) was dropped as not_news:kh_daily_recap, so
kharkiv-primary missed the morning strike summary that Dumka published at 08:31.

The governor's morning strike summary is now kept in kharkiv-primary; district / DSNS
«Оперативна інформація» bulletins stay dropped. Each day's summary has the same headline
template, so the title check must not treat a new day's summary as a duplicate of an older
day's copy, while same-day reposts by district channels stay duplicates."""

from newsfeed.dedup import normalize_title
from newsfeed.main import _choose_existing_match
from newsfeed.primary_filter import is_kh_governor_daily_strikes, kharkiv_routine_reason as kr

TODAY = "Протягом минулої доби ворожих ударів зазнали 9 населених пунктів Харківської області"
BODY = (
    TODAY + ". Внаслідок обстрілу в с. Артемівка Печенізької громади 65-річна жінка отримала "
    "гостру реакцію на стрес. У Куп’янському районі пошкоджено автомобіль екстреної медичної "
    "допомоги (с. Просянка)."
)


def test_governor_morning_strike_summary_is_kept():
    for title in (
        TODAY,
        "Протягом минулої доби ворожих ударів зазнали м. Харків і 9 населених пунктів Харківської області",
        "Протягом минулої доби ворожих ударів зазнали 4 населені пункти Харківської області",
    ):
        assert is_kh_governor_daily_strikes(title), title
        assert kr(title, BODY, "kharkiv-primary") == "", title


def test_routine_operational_bulletins_stay_dropped():
    for title in (
        "Оперативна інформація по Ізюмському району станом на 07:00 10 грудня 2026 року",
        "Харківська область: оперативна інформація станом на 07:00 22 грудня 2026 року",
        "Оперативна інформація по Куп’янському району станом на 10:00 21 грудня 2026 року",
        "Ситуація в Борівській громаді станом на 21 грудня 2026 року",
        "На Харківщині протягом минулої доби українські захисники відбили дві атаки",
    ):
        assert kr(title, title, "kharkiv-primary") == "not_news:kh_daily_recap", title


def test_dnipro_primary_unchanged():
    assert kr(TODAY, BODY, "dnipro-primary") == "not_news:kh_daily_recap"


def _item(title, published_at, text=""):
    return {
        "title": title,
        "title_norm": normalize_title(title),
        "published_at": published_at,
        "content_text": text,
        "url_hash": "",
    }


def test_next_day_summary_is_not_title_duplicate_of_older_day():
    old = _item(
        "Протягом минулої доби ворожих ударів зазнали м. Харків і 7 населених пунктів Харківської області",
        "2026-12-10 06:55:05",
    )
    old["id"] = 187
    new = _item(TODAY, "2026-12-22 06:26:41", BODY)
    assert _choose_existing_match(new, [old], 87, 0.58) == (None, "")
    yesterday = _item(
        "Протягом минулої доби ворожих ударів зазнали м. Харків і 9 населених пунктів Харківської області",
        "2026-12-21 06:17:20",
    )
    assert _choose_existing_match(new, [yesterday], 87, 0.58) == (None, "")


def test_same_day_repost_is_still_title_duplicate():
    original = _item(TODAY, "2026-12-22 06:26:41", BODY)
    repost = _item(TODAY, "2026-12-22 06:43:01", BODY)
    match, reason = _choose_existing_match(repost, [original], 87, 0.58)
    assert reason == "duplicate_title" and match is original
