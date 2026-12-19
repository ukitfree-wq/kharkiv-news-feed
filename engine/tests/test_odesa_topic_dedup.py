"""Same-story dedup on Odesa stories (no model needed: embeddings are injected)."""

import json
from pathlib import Path

import numpy as np

from newsfeed import semantic_dedup as sd

FIX = json.loads((Path(__file__).parent / "data" / "odesa_topic_dedup_pairs.json").read_text(encoding="utf-8"))


def _vec(c):
    return np.array([c, (1 - c * c) ** 0.5], dtype="float32")


def _doc(uid, emb=1.0):
    f = FIX[uid]
    d = sd.make_doc(uid, f["title"], f["text"], f["pub"], f["src"])
    d.emb = _vec(emb)
    return d


# Background corpus: regional names and clock times that are common in real feeds.
FILLER = [("Новина %d про погоду в Одесі та області, синоптик Петренко%d. " % (i, i)) * 6 for i in range(30)]
COMMON = [("Росіяни атакували Одесу, Чорноморськ, Ізмаїл та Одеську область, а також Миколаївську й Херсонську "
           "області. Зустріч о %02d:00, звіт за 2026 рік. " % (6 + i % 12)) * 3 for i in range(14)]


def _score(a, b, title_cos, enabled=True):
    docs = [a, b] + [sd.make_doc(None, "", t, None) for t in FILLER + COMMON]
    idf = sd.Idf(docs)
    story_idf = sd.Idf(docs)

    def tv(doc):
        return np.array([1.0, 0.0], dtype="float32") if doc is a else _vec(title_cos)

    return sd.score_pair(b, a, idf, sd.settings({"topic_enabled": enabled}), story_idf=story_idf, title_vec=tv)


def test_odesa_burning_cars_pair_is_one_story():
    # odessa-life and on-od, 27 seconds apart: cars set on fire by the same Russian attack.
    a, b = _doc("O4448"), _doc("O4449", emb=0.9425)
    # Without the topic rule the older rules did not flag the pair; since the city-level
    # strike rule (incident:centre) it is caught by that rule instead.
    off = _score(a, b, 0.973, enabled=False)
    assert not str(off["rule"]).startswith("samestory")
    assert off["duplicate"] and str(off["rule"]).startswith("incident:centre"), off
    sc = _score(a, b, 0.973)
    # The incident rule runs before the topic rule, so the pair is now merged as incident:centre.
    assert sc["duplicate"] and sc["rule"].startswith(("samestory:A:", "incident:centre")), sc


def test_odesa_night_attack_and_morning_attack_are_different_events():
    # 13.12: "Вночі 13 грудня ворог атакував Одесу" (a private house) vs the morning attack
    # that damaged a multi-storey new building. Real headline similarity is 0.910.
    night, morning = _doc("O4819"), _doc("O4832", emb=0.936)
    assert not _score(night, morning, 0.910)["duplicate"]
    # Even with the older rules' thresholds unchanged, nothing else flags the pair either.
    assert not _score(night, morning, 0.910, enabled=False)["duplicate"]
