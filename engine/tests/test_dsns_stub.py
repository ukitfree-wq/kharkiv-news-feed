
"""2026-12-15: the counts-only DSNS daily summary in the Kharkiv primary feed («22 оперативні виїзди …
Детальніше на нашому сайті») was published at 08:32 and the fuller Objectiv story at 08:34 was the
duplicate on the site. The stub is now not published, so the media story stays."""

import json
from pathlib import Path

import numpy as np

from newsfeed import cross_dedup
from newsfeed import semantic_dedup as sd
from newsfeed.primary_filter import dsns_stub_reason
from newsfeed.store import connect

FIX = json.loads((Path(__file__).parent / "data" / "dsns_stub_posts.json").read_text(encoding="utf-8"))


def _reason(uid, region="kharkiv-primary"):
    f = FIX[uid]
    return dsns_stub_reason(f["title"], f["text"], region)


def test_counts_only_daily_summaries_are_stubs():
    assert _reason("P1702") == "not_news:dsns_stub"
    assert _reason("P916") == "not_news:dsns_stub"  # counts + demining total + air-raid reminder, no place


def test_daily_summaries_with_incident_details_and_incident_posts_stay():
    assert _reason("P1339") == ""  # fire in the Slobidskyi district of Kharkiv, three people rescued
    assert _reason("P1154") == ""  # household fire in Izium
    assert _reason("P974") == ""  # separate post about a fire in Saltivka
    assert _reason("P254") == ""  # separate post about fires after a drone attack


def test_rule_only_for_kharkiv_and_odesa_primary():
    assert _reason("P1702", "odesa-primary") == "not_news:dsns_stub"
    for region in ("kharkiv", "odesa", "dnipro", "lviv"):
        assert _reason("P1702", region) == "", region


def test_filtered_stub_is_not_exported_for_cross_feed_dedup(tmp_path):
    from tests.test_ever_published import _add, _export

    db = connect(tmp_path / "kp.db")
    stub = FIX["P1702"]
    _add(db, "https://t.me/DSNS_Kharkiv/27936", stub["title"], stub["text"], status="ok")
    fp = tmp_path / "fp.json"
    # operational recaps are never cross-feed anchors (2026-12-16)
    assert len(_export(db, fp)["items"]) == 0
    # filtered before it was ever published
    db.execute("UPDATE articles SET extraction_status='not_news', skip_reason='not_news:dsns_stub'")
    db.commit()
    db.execute("UPDATE articles SET ever_published=0")
    db.commit()
    assert _export(db, fp)["items"] == []
    # even a stub that had been published once and is later filtered out stays out of the export
    db.execute("UPDATE articles SET ever_published=1")
    db.commit()
    assert _export(db, fp)["items"] == []
    db.close()


def test_objectiv_story_is_not_a_duplicate_once_the_stub_is_not_a_reference():
    # With the stub filtered it is not among the dedup references (not_news is never a reference),
    # so the Objectiv story has nothing to be a duplicate of. Sanity: the pair itself did match.
    fill = [sd.make_doc(None, "", "Новина %d про погоду у Сумах, мороз і сніг. " % i * 6, None) for i in range(30)]
    docs = {}
    for uid, emb in (("P1702", 1.0), ("K5597", 0.90)):
        f = FIX[uid]
        d = sd.make_doc(uid, f["title"], f["text"], f["pub"], f["src"])
        d.emb = np.array([emb, (1 - emb * emb) ** 0.5], dtype="float32")
        docs[uid] = d
    idf = sd.Idf(list(docs.values()) + fill)
    sc = sd.score_pair(docs["K5597"], docs["P1702"], idf, sd.settings({"dsns_summary_enabled": True}), story_idf=idf)
    assert sc["duplicate"]
