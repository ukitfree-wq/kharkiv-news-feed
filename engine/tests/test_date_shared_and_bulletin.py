"""2026-12-14 duplicates that the same-story rules missed (1svobodnyi.kh.ua / ukr.net feed):

* the deputy mayor's verdict, told by two outlets: one text names the crash date (28.05) in its
  report, the other in a «Нагадаємо» sentence, and the dates of the reports (14.12 / 11.12) differ,
  so the date veto rejected the pair;
* the Hnylytsia strike: a media story vs one line of the district operational bulletin.
"""

import json
from pathlib import Path

import numpy as np

from newsfeed import semantic_dedup as sd

DATA = Path(__file__).parent / "data"
FIX = json.loads((DATA / "topic_dedup_pairs.json").read_text(encoding="utf-8"))
FIX.update(json.loads((DATA / "date_shared_pairs.json").read_text(encoding="utf-8")))

FILLER = [("Новина %d про погоду у Сумах, мороз і сніг, синоптик Петренко%d. " % (i, i)) * 6 for i in range(30)]


def _vec(c):
    return np.array([c, (1 - c * c) ** 0.5], dtype="float32")


def _doc(uid, emb):
    f = FIX[uid]
    d = sd.make_doc(uid, f["title"], f["text"], f["pub"], f["src"])
    d.emb = _vec(emb)
    return d


def _score(old, new, **kw):
    """new is the story being checked, old the one already published."""
    fill = [sd.make_doc(None, "", t, None) for t in FILLER]
    idf = sd.Idf([old, new] + fill)
    s = {"topic_enabled": False}
    s.update(kw)
    return sd.score_pair(new, old, idf, sd.settings(s), story_idf=idf)


# --- date veto ---------------------------------------------------------------


def test_verdict_pair_is_vetoed_by_default_and_matched_when_shared_dates_are_allowed():
    old, new = _doc("K5557", 1.0), _doc("K5562", 0.965)
    assert old.dates == {(14, 12), (28, 5)} and new.dates == {(11, 12)}
    assert (28, 5) in new.all_dates
    assert _score(old, new)["veto"] == "date_conflict"
    sc = _score(old, new, date_shared_ok=True)
    assert sc["veto"] == "" and sc["duplicate"] and sc["rule"] == "strong_embedding", sc


def test_shared_recent_date_keeps_the_veto():
    # Two chronicles of consecutive days: the later one recaps the earlier day. The shared date is
    # recent, so the pair stays vetoed (here: a recap of 13.12 in a 14.12 story).
    a = sd.make_doc("a", "Обстріли Харківщини 13 грудня", "13 грудня росіяни обстріляли Харків. Пошкоджено будинки.",
                    "2026-12-13 18:00:00", "x")
    b = sd.make_doc("b", "Обстріли Харківщини 14 грудня", "14 грудня росіяни обстріляли Харків. Нагадаємо, 13 грудня були удари.",
                    "2026-12-14 18:00:00", "y")
    assert sd._date_conflict(a, b) and not sd._shares_background_date(a, b, 2)


def test_chornobyl_angles_are_not_merged():
    # Dumka's «скільки ліквідаторів» vs Nakypilo's «як підтримують»: other dates in the second text
    # (1 July, …) and only the publish day shared -> still vetoed, and below every threshold.
    old, new = _doc("K5440", 1.0), _doc("K5554", 0.937)
    sc = _score(old, new, date_shared_ok=True)
    assert sc["veto"] == "date_conflict" and not sc["duplicate"], sc
    old, new = _doc("P1383", 1.0), _doc("K5554", 0.942)
    assert not _score(old, new, date_shared_ok=True)["duplicate"]


# --- bulletin rule -----------------------------------------------------------


def _bm(old, new, **kw):
    """The bulletin rule alone (the production similarity of this pair is 0.931 / kw 0.389, below
    every other rule; a synthetic idf here would let other rules fire first)."""
    s = sd.settings(dict({"bulletin_enabled": True}, **kw))
    emb = float((old.emb * new.emb).sum())
    return sd.bulletin_match(new, old, s, emb, sd._hours_between(old.published_at, new.published_at))


def test_hnylytsia_story_duplicates_a_published_bulletin_line():
    old, new = _doc("P1427", 1.0), _doc("K5421", 0.931)
    assert not _score(old, new, topic_enabled=False)["rule"].startswith("bulletin")  # off by default
    assert _bm(old, new).startswith("bulletin:гнилиця+medical+13.12")
    sc = _score(old, new, bulletin_enabled=True)
    assert sc["duplicate"], sc


def test_bulletin_is_never_dropped_for_a_line_a_story_already_told():
    old, new = _doc("K5421", 1.0), _doc("P1427", 0.931)
    assert _bm(old, new) == ""


def test_bulletin_line_needs_the_same_village_target_and_time():
    old = _doc("P1427", 1.0)
    new = _doc("K5421", 0.931)
    new.ents = set(new.ents) - {"@гнили"}  # another village
    assert _bm(old, new) == ""
    new = _doc("K5421", 0.931)
    new.slots["targets"] = {"school"}  # another target type
    assert _bm(old, new) == ""
    new = _doc("K5421", 0.931)
    new.text = new.text.replace("13:00", "21:30")  # the strike at another time
    assert _bm(old, new) == ""
    new = _doc("K5421", 0.86)  # not the same text
    assert _bm(old, new) == ""
    new = _doc("K5421", 0.931)
    new.all_dates = {(12, 12)}  # another day
    assert _bm(old, new) == ""


def test_izium_strike_and_daily_bulletin_stay_separate_in_both_orders():
    strike, daily = _doc("P1321", 1.0), _doc("P1388", 0.94)
    assert _bm(strike, daily) == ""
    assert not _score(strike, daily, bulletin_enabled=True, date_shared_ok=True)["rule"].startswith("bulletin")
    strike, daily = _doc("P1321", 0.94), _doc("P1388", 1.0)
    assert _bm(daily, strike) == ""
    assert not _score(daily, strike, bulletin_enabled=True, date_shared_ok=True)["rule"].startswith("bulletin")


def test_both_options_are_off_by_default_and_in_the_regions_that_have_same_story_dedup_only():
    s = sd.settings({})
    assert not s["date_shared_ok"] and not s["bulletin_enabled"]
    import yaml

    root = Path(__file__).parent.parent
    for rel, on in [("config.yaml", True), ("regions/kharkiv-primary/config.yaml", True),
                    ("regions/odesa/config.yaml", True), ("regions/odesa-primary/config.yaml", True),
                    ("regions/dnipro/config.yaml", True), ("regions/dnipro-primary/config.yaml", True),
                    ("regions/lviv/config.yaml", False)]:
        sem = yaml.safe_load((root / rel).read_text(encoding="utf-8"))["dedup"]["semantic"]
        assert bool(sem.get("date_shared_ok")) is on and bool(sem.get("bulletin_enabled")) is on, rel
