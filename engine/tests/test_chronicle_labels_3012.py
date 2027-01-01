from pathlib import Path

import pytest
import yaml

from newsfeed import attack_wave as aw

REG = Path(__file__).resolve().parents[1] / "regions"


def _feeds(region):
    data = yaml.safe_load((REG / f"{region}-primary" / "feeds.yaml").read_text(encoding="utf-8"))
    rows = data.get("feeds") or data.get("sources") if isinstance(data, dict) else data
    return {f["id"] for f in rows}


@pytest.mark.parametrize("region,fid,label", [
    ("kharkiv", "tg-derhachi-mva", "начальник Дергачівської МВА В'ячеслав Задоренко"),
    ("kharkiv", "tg-chuhuiv-mva", "начальниця Чугуївської МВА Галина Мінаєва"),
    ("kharkiv", "tg-lozova-head", "голова Лозівської громади Сергій Зеленський"),
    ("kharkiv", "tg-zlatopil-head", "Златопільський міський голова Микола Бакшеєв"),
    ("odesa", "tg-koval", "в.о. міського голови Одеси Ігор Коваль"),
    ("dnipro", "tg-vilkul", "начальник Криворізької МВА Олександр Вілкул"),
    ("dnipro", "tg-kamianske", "міський голова Кам'янського Андрій Білоусов"),
    ("dnipro", "tg-nikopol-mayor", "міський голова Нікополя Олександр Саюк"),
    ("dnipro", "tg-lukashuk", "голова Дніпропетровської обласної ради Микола Лукашук"),
])
def test_named_officials_are_nominative(region, fid, label):
    assert fid in _feeds(region)
    # the label also passes through nominative_label(), which must leave it unchanged
    assert aw.nominative_label(aw._CHRON_SRC_LABEL[region][fid]) == label


def test_daypart_is_not_repeated():
    f = aw.drop_daypart_echo
    assert f("<p><strong>Увечері:</strong> Увечері в Київському районі дрон</p>") == \
        "<p><strong>Увечері:</strong> В Київському районі дрон</p>"
    keep = "<p><strong>Увечері:</strong> Удень дрон влучив</p>"
    assert f(keep) == keep
    assert f("<p>Увечері в місті</p>") == "<p>Увечері в місті</p>"
