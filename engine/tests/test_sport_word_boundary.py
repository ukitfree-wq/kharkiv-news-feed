"""16.12.2026: the kh_feature rule matched «спорт» inside «транспорт» («службовий транспорт»),
so transport / incident posts could be dropped as not_news:kh_feature. «спорт» now needs a word start."""

from newsfeed.primary_filter import _KH_DROP_RULES

FEATURE_RE = dict(_KH_DROP_RULES)["feature"]


def test_transport_is_not_sport():
    for text in (
        "Поруч перебував службовий транспорт Daewoo Sens.",
        "У Харкові змінився рух транспорту на Московському проспекті",
        "Біля службового транспорту сталася ДТП у Золочівській громаді",
    ):
        assert not FEATURE_RE.search(text), text


def test_sport_posts_are_still_features():
    for text in (
        "Спортсмени Харківщини здобули нагороди",
        "У Харкові відкрили новий спортивний майданчик для дітей",
        "Змагання з гирьового спорту",
    ):
        assert FEATURE_RE.search(text), text
