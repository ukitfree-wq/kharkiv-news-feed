"""Odesa morning-strike duplicate: media credit «Бессарабія INFORM» and city-level strike reports."""
from pathlib import Path

import pytest

from newsfeed import config as C
from newsfeed import semantic_dedup as sd

ENGINE = Path(__file__).resolve().parents[1]

# bessarabiainform, 19.12.2026 07:43
BESS_TITLE = "росіяни вранці завдали серії ударів по Одесі та передмістю"
BESS_TEXT = (
    "Сьогодні вранці російські терористи атакували цивільну інфраструктуру в Одесі та передмісті. "
    "У результаті ударів пошкоджено будинок та складська будівля. На щастя, обійшлося без постраждалих. "
    "Про це повідомив голова Одеської ОВА Олег Кіпер, передає “Бессарабія INFORM”. "
    "На місцях влучань виникли пожежі. Вони вже ліквідовані рятувальниками. Попередньо, постраждалих немає. "
    "На місцях працюють відповідні служби та ліквідовують наслідки атак."
)
# 048.ua, 19.12.2026 07:45
UA048_TITLE = "Російська атака на Одесу та передмістя: пошкоджено житло і складську будівлю - ФОТО"
UA048_TEXT = (
    "Зранку російські війська атакували цивільну інфраструктуру Одеси та передмістя. Внаслідок ударів "
    "пошкоджено приватний житловий будинок і складську будівлю. На місцях виникли пожежі. "
    "За інформацією Одеської обласної військової адміністрації, внаслідок російської атаки пошкоджень зазнали "
    "приватний будинок та складська будівля. На обох об'єктах виникли пожежі. Рятувальники вже ліквідували "
    "займання. За попередніми даними, постраждалих немає."
)


@pytest.fixture
def odesa_settings():
    cfg = C.load_config(ENGINE / "regions" / "odesa" / "config.yaml")
    s = sd.settings(cfg["dedup"]["semantic"])
    sd.configure_region(s)
    yield s
    sd.configure_region()


def test_strip_media_credit_keeps_real_bessarabia_mention():
    assert "бессараб" not in sd.strip_media_credits("передає “Бессарабія INFORM”.").casefold()
    assert "бессараб" not in sd.strip_media_credits('як пише «Бессарабія Інформ»').casefold()
    real = "На Бессарабії внаслідок атаки пошкоджено склад у Болграді."
    assert sd.strip_media_credits(real) == real


def test_media_credit_does_not_become_a_place(odesa_settings):
    slots = sd.incident_slots(BESS_TITLE, sd.clean_text(BESS_TEXT))
    assert not any(p.startswith("бессараб") for p in slots["places"]), slots["places"]
    # A real mention of the region still counts as a place.
    real = sd.incident_slots(
        "Росіяни вдарили по складу на Бессарабії",
        sd.clean_text("Внаслідок російського удару на Бессарабії пошкоджено склад. Передає “Бессарабія INFORM”."),
    )
    assert any(p.startswith("бессараб") for p in real["places"]), real["places"]


def test_city_level_strike_reports_match_on_shared_damage(odesa_settings):
    s = odesa_settings
    a = sd.incident_slots(BESS_TITLE, sd.clean_text(BESS_TEXT))
    b = sd.incident_slots(UA048_TITLE, sd.clean_text(UA048_TEXT))
    assert a["places"] == set() and b["places"] == set()
    assert a["targets"] & b["targets"]
    ok, why = sd.incident_match(a, b, s, 0.936)
    assert ok and why.startswith("centre"), why


def test_city_level_match_needs_close_similarity(odesa_settings):
    s = odesa_settings
    a = sd.incident_slots(BESS_TITLE, sd.clean_text(BESS_TEXT))
    b = sd.incident_slots(UA048_TITLE, sd.clean_text(UA048_TEXT))
    assert sd.incident_match(a, b, s, 0.89) == (False, "centre_low_similarity")


def test_city_level_strike_pair_in_score_pair_within_3h(odesa_settings):
    s = odesa_settings
    a = sd.make_doc(5810, BESS_TITLE, BESS_TEXT, "2026-12-19 07:43:13", "bessarabiainform")
    b = sd.make_doc(5811, UA048_TITLE, UA048_TEXT, "2026-12-19 07:45:00", "048")
    filler = [sd.make_doc(None, "", ("Новина %d про погоду в Одесі, туман і вітер %d" % (i, i)) * 5, None)
              for i in range(20)]
    idf = sd.Idf([a, b] + filler)
    import numpy as np

    def set_emb(doc, c):
        v = np.array([c, (1 - c * c) ** 0.5], dtype="float32")
        doc.emb = v / np.linalg.norm(v)

    set_emb(a, 1.0)
    set_emb(b, 0.936)
    sc = sd.score_pair(b, a, idf, s, story_idf=idf)
    assert sc["duplicate"] and sc["rule"].startswith("incident:centre"), sc
    b.published_at = "2026-12-19 12:00:00"  # more than 3 h later
    sc = sd.score_pair(b, a, idf, s, story_idf=idf)
    assert not str(sc["rule"]).startswith("incident:centre"), sc
