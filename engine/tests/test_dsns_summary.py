"""2026-12-15: the rescue service's daily summary in the primary feed («22 оперативні виїзди») and the
Objectiv story built on it (same total, plus the Lozova and Saltivka incidents) both reached the site.
"""

import json
from pathlib import Path

import numpy as np

from newsfeed import semantic_dedup as sd

FIX = json.loads((Path(__file__).parent / "data" / "dsns_summary_pairs.json").read_text(encoding="utf-8"))
FILLER = [("Новина %d про погоду у Сумах, мороз і сніг, синоптик Петренко%d. " % (i, i)) * 6 for i in range(30)]


def _doc(uid, emb, pub=None):
    f = FIX[uid]
    d = sd.make_doc(uid, f["title"], f["text"], pub or f["pub"], f["src"])
    d.emb = np.array([emb, (1 - emb * emb) ** 0.5], dtype="float32")
    return d


def _score(old, new, **kw):
    fill = [sd.make_doc(None, "", t, None) for t in FILLER]
    idf = sd.Idf([old, new] + fill)
    s = {"topic_enabled": False}
    s.update(kw)
    return sd.score_pair(new, old, idf, sd.settings(s), story_idf=idf)


def _dm(old, new, **kw):
    """The summary rule alone (a synthetic idf would let other rules fire first)."""
    s = sd.settings(dict({"dsns_summary_enabled": True}, **kw))
    emb = float((old.emb * new.emb).sum())
    return sd.dsns_summary_match(new, old, s, emb, sd._hours_between(old.published_at, new.published_at))


def test_summary_and_story_built_on_it_are_one_story_in_both_orders():
    # production similarity of the pair: emb 0.900
    old, new = _doc("P1702", 1.0), _doc("K5597", 0.90)
    assert _dm(old, new) == "dsns_summary:22"
    assert not _score(old, new)["rule"].startswith("dsns_summary")  # off by default
    assert _score(old, new, dsns_summary_enabled=True)["rule"] in ("dsns_summary:22", "anchor")
    assert _dm(_doc("K5597", 1.0), _doc("P1702", 0.90)) == "dsns_summary:22"
    assert _dm(old, _doc("K5597", 0.80)) == ""  # not similar enough


def test_same_total_told_by_a_site_the_next_morning_matches():
    old, new = _doc("P1154", 1.0), _doc("K5225", 0.90)
    assert old.published_at[:10] == "2026-12-13"
    assert _dm(old, new) == "dsns_summary:21"


def test_other_total_other_day_or_a_single_incident_story_do_not_match():
    # yesterday's summary (23 trips) vs today's story (22 trips)
    assert _dm(_doc("P1339", 1.0), _doc("K5597", 0.92)) == ""
    # same total, but a day apart
    assert _dm(_doc("P1702", 1.0), _doc("K5597", 0.90, pub="2026-12-16 05:34:45")) == ""
    # an outlet's story about the single Lozova fire shares one line with the summary, not its total
    assert sd.rescue_trips_total(_doc("K5601", 1.0)) is None
    assert _dm(_doc("P1702", 1.0), _doc("K5601", 0.93)) == ""
    assert sd.rescue_trips_total(_doc("P1702", 1.0)) == 22


def test_option_is_on_for_kharkiv_and_odesa_feeds_only():
    import yaml

    root = Path(__file__).parent.parent
    assert not sd.settings({})["dsns_summary_enabled"]
    for rel, on in [("config.yaml", True), ("regions/kharkiv-primary/config.yaml", True),
                    ("regions/odesa/config.yaml", True), ("regions/odesa-primary/config.yaml", True),
                    ("regions/dnipro/config.yaml", True), ("regions/dnipro-primary/config.yaml", True),
                    ("regions/lviv/config.yaml", False)]:
        sem = yaml.safe_load((root / rel).read_text(encoding="utf-8"))["dedup"]["semantic"]
        assert bool(sem.get("dsns_summary_enabled")) is on, rel
