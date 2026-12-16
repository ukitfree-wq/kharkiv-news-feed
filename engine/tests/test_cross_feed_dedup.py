"""2026-12-15: stories that reached 1svobodnyi.kh.ua from both Kharkiv feeds (primary sources + media).

The peer feed's stories carry a "peer:" source. A rewrite of the same event is far less close than the
in-feed thresholds (other headline and words, up to a day later), so the cross-feed rule takes a lower
embedding bar but needs shared words and mostly the same names/numbers. Real pair texts in
data/cross_feed_pairs.json; the embedding similarity is set to the production value of each pair.
"""

import json
from pathlib import Path

import numpy as np

from newsfeed import semantic_dedup as sd

FIX = json.loads((Path(__file__).parent / "data" / "cross_feed_pairs.json").read_text(encoding="utf-8"))
FILLER = [("Новина %d про погоду у Сумах, мороз і сніг, синоптик Петренко%d. " % (i, i)) * 6 for i in range(40)]


def _doc(uid, emb):
    f = FIX[uid]
    d = sd.make_doc(uid, f["title"], f["text"], f["pub"], f["src"])
    d.emb = np.array([emb, (1 - emb * emb) ** 0.5], dtype="float32")
    return d


def _score(old, new, **kw):
    fill = [sd.make_doc(None, "", t, None) for t in FILLER]
    idf = sd.Idf([old, new] + fill)
    s = {"topic_enabled": True, "cross_enabled": True}
    s.update(kw)
    return sd.score_pair(new, old, idf, sd.settings(s), story_idf=idf)


def _pair(peer, own, emb_peer=1.0, emb_own=0.9, **kw):
    return _score(_doc(peer, emb_peer), _doc(own, emb_own), **kw)


def test_vinnik_primary_post_then_media_copy_next_morning_is_one_story():
    # primary TG post 14.12 18:10, Slobidskyi krai rewrite 15.12 09:55 (15.75 h later); production emb 0.9156
    sc = _pair("P1647", "K5691", emb_own=0.9156)
    assert sc["duplicate"] and sc["rule"].startswith("cross:"), sc
    # the old rules alone did not catch it (this is the bug)
    assert not _pair("P1647", "K5691", emb_own=0.9156, cross_enabled=False)["duplicate"]


def test_works_in_both_directions():
    # media story first, the primary post arrives later (the run order does not matter)
    old, new = _doc("K5691", 1.0), _doc("P1647", 0.9156)
    fill = [sd.make_doc(None, "", t, None) for t in FILLER]
    idf = sd.Idf([old, new] + fill)
    s = sd.settings({"topic_enabled": True, "cross_enabled": True})
    sc = sd.score_pair(new, old, idf, s, story_idf=idf)
    assert sc["duplicate"] and sc["rule"].startswith("cross:")


def test_todays_other_cross_pairs_are_caught():
    for peer, own, emb in [("P1812", "K5665", 0.948), ("P1464", "K5460", 0.937), ("P1445", "K5441", 0.908)]:
        sc = _pair(peer, own, emb_own=emb)
        assert sc["duplicate"], (peer, own, sc)


def test_off_by_default_and_never_between_two_stories_of_one_feed():
    assert not sd.settings({})["cross_enabled"]
    # no "peer:" source on either side: not a cross pair, the cross rule never applies
    a, b = _doc("K5691", 1.0), _doc("K5665", 0.95)
    assert not sd.is_cross_pair(a, b)
    assert sd.is_cross_pair(_doc("P1647", 1.0), a)


def test_different_stories_about_one_topic_are_not_merged():
    # Chornobyl liquidators: the oblast council's post vs another outlet's story with other facts
    # (production: ent 0.31 < 0.5 on the real corpus idf)
    s = sd.settings({"cross_enabled": True})
    assert sd.cross_match(_doc("K5440", 0.9507), _doc("P1383", 1.0), s, 0.9507, 0.2826, 0.3108, 2.64) == ""
    assert sd.cross_match(_doc("K5554", 0.9248), _doc("P1573", 1.0), s, 0.9248, 0.364, 0.3843, 2.34) == ""


def test_window_and_headline_vetoes():
    # more than cross_max_hours apart
    late = _doc("K5691", 0.9156)
    late.published_at = "2026-12-16 18:00:00"
    sc = _score(_doc("P1647", 1.0), late)
    assert not sc["duplicate"]
    # conflicting numbers in the headlines
    a, b = _doc("P1647", 1.0), _doc("K5691", 0.9156)
    a.title, b.title = "Указ 1211 про звання 5 генералів", "Указ про звання 7 генералів"
    s = sd.settings({"cross_enabled": True})
    assert sd.cross_match(b, a, s, 0.92, 0.5, 1.0, 1.0) == ""


def test_train_delay_notices_are_one_story_by_topic_rule():
    import yaml

    cfg = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text(encoding="utf-8"))
    rules = cfg["dedup"]["semantic"]["topic_rules"]
    a, b = _doc("K5684", 1.0), _doc("K5696", 0.9008)
    b.source = "dumka"
    a.source = "atn"
    fill = [sd.make_doc(None, "", t, None) for t in FILLER]
    idf = sd.Idf([a, b] + fill)
    s = sd.settings({"topic_rules": rules})
    assert sd.topic_match(a, b, 0.52, s) == "topic:rail_delays"
    assert sd.score_pair(b, a, idf, s)["duplicate"]
    # a delay story is not tied to an unrelated headline
    b.title = "Укрзалізниця запускає новий рейс до Львова"
    assert sd.topic_match(a, b, 0.5, s) == ""


def test_option_is_on_for_kharkiv_and_odesa_feed_pairs_only():
    import yaml

    root = Path(__file__).parent.parent
    for rel, on in [("config.yaml", True), ("regions/kharkiv-primary/config.yaml", True),
                    ("regions/odesa/config.yaml", True), ("regions/odesa-primary/config.yaml", True),
                    ("regions/dnipro/config.yaml", True), ("regions/dnipro-primary/config.yaml", True),
                    ("regions/lviv/config.yaml", False)]:
        cfg = yaml.safe_load((root / rel).read_text(encoding="utf-8"))
        assert bool(cfg["dedup"]["semantic"].get("cross_enabled")) is on, rel
