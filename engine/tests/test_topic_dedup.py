"""Same-story ("topic") dedup rule: one event told twice within ~24 h (no model needed:
embeddings are injected)."""

import json
from pathlib import Path

import numpy as np

from newsfeed import semantic_dedup as sd

FIX = json.loads((Path(__file__).parent / "data" / "topic_dedup_pairs.json").read_text(encoding="utf-8"))


def _vec(c):
    return np.array([c, (1 - c * c) ** 0.5], dtype="float32")


def _doc(uid, emb=None, src=None):
    f = FIX[uid]
    d = sd.make_doc(uid, f["title"], f["text"], f["pub"], src or f["src"])
    d.emb = np.array([1.0, 0.0], dtype="float32") if emb is None else _vec(emb)
    return d


FILLER = [("Новина %d про погоду у Сумах, мороз і сніг, синоптик Петренко%d. " % (i, i)) * 6 for i in range(30)]
# Eight copies of one daily summary that names the same village (as the oblast summary does).
SUMMARY = ("Протягом минулої доби ворог обстрілював Харківщину. У Куп’янському районі пошкоджено медичний заклад "
           "(с. Гнилиця Перша, Великобурлуцька громада). Також в Ізюмі пошкоджено два будинки, а у Шевченківській "
           "громаді Куп’янського району виявлено дрон. Було 17 обстрілів, 30 поранених, 13 грудня. ") * 4


# Names that every regional story mentions (so they are not rare facts).
# Clock times ending in ":00" are everywhere in real feeds (df of "#00" is ~290), as are
# the years; the filler must reflect that so they are not mistaken for rare facts.
TIMES = [("Зустріч о %02d:00, нагадування о %02d:00 та о %02d:00, звіт за 2026 рік, пункт %d. "
          % (6 + i % 12, 8 + i % 10, 10 + i % 8, 40 + i)) * 3 for i in range(14)]
COMMON = [("Росіяни атакували Харків, Ізюм, Куп’янськ, Чугуїв, Балаклію та Лозову, а також Сумську, Донецьку, "
           "Дніпропетровську, Запорізьку, Рівненську та Чернігівську області. Новина %d, Євген%d Іваненко. " % (i, i)) * 3
          for i in range(14)]


def _idfs(*stories, copies=0):
    fill = [sd.make_doc(None, "", t, None) for t in FILLER + COMMON + TIMES]
    summ = [sd.make_doc(None, "Протягом минулої доби", SUMMARY, None) for _ in range(copies)]
    story_idf = sd.Idf(list(stories) + fill + summ[:1])
    all_idf = sd.Idf(list(stories) + fill + summ)
    return all_idf, story_idf


def _settings(**kw):
    s = {"topic_enabled": True}
    s.update(kw)
    return sd.settings(s)


def _score(a, b, copies=0, title_cos=None, **kw):
    idf, story_idf = _idfs(a, b, copies=copies)

    def tv(doc):
        if title_cos is None:
            return None
        return np.array([1.0, 0.0], dtype="float32") if doc is a else _vec(title_cos)

    return sd.score_pair(b, a, idf, _settings(**kw), story_idf=story_idf, title_vec=tv)


# --- the Гнилиця pair of 2026-12-14 ----------------------------------------


def test_hnylytsia_pair_is_one_story_with_rare_names_counted_per_story():
    # Kupiansk district administration's operative report vs a media rewrite of it.
    a, b = _doc("P1427"), _doc("K5421", emb=0.933)
    # Without the rule: the village is named in many copies of the daily summary, so it is not
    # a rare anchor, and wording / embedding alone stay below every threshold.
    old = _score(a, b, copies=8, topic_enabled=False)
    assert not old["duplicate"]
    new = _score(a, b, copies=8)
    assert new["duplicate"] and new["rule"].startswith("samestory:B:"), new
    assert "@гнили" in new["rule"] and "@гроза" in new["rule"]


def test_rule_is_off_by_default():
    a, b = _doc("P1427"), _doc("K5421", emb=0.933)
    idf, story_idf = _idfs(a, b, copies=8)
    sc = sd.score_pair(b, a, idf, sd.settings({}), story_idf=story_idf)
    assert not sc["duplicate"]


# --- not the same story ----------------------------------------------------


def test_izium_strike_and_daily_operative_report_are_not_duplicates():
    strike, daily = _doc("P1321"), _doc("P1388", emb=0.95)
    # 0.908 is the real headline similarity of this pair (multilingual-e5-small); a daily
    # operative report is not the 05:50 strike, so even a similar-looking headline is checked.
    for title_cos in (None, 0.908):
        sc = _score(strike, daily, copies=0, title_cos=title_cos)
        assert not sc["duplicate"], sc


def test_round_up_headline_never_matches_a_specific_report():
    a, b = _doc("K4558"), _doc("K4567", emb=0.944)
    a.title = "Харківщина за добу: двоє енергетиків постраждали внаслідок російської атаки"
    assert not _score(a, b, title_cos=0.97)["duplicate"]


def test_templated_series_for_other_places_is_not_matched():
    a, b = _doc("P1388"), _doc("P1427", emb=0.95)
    sc = _score(a, b, title_cos=0.97)
    assert not sc["duplicate"], sc


def test_recurring_outage_news_a_day_apart_are_two_events():
    a, b = _doc("K3285"), _doc("K3455", emb=0.93)
    sc = _score(a, b, title_cos=0.963)
    assert sc["hours"] > 6 and not sc["duplicate"], sc


def test_conflicting_numbers_or_places_in_headlines_block_the_match():
    a, b = _doc("K4558"), _doc("K4567", emb=0.944)
    a.title = "Росіяни атакували Харків і 4 населені пункти області, двоє енергетиків постраждали"
    b.title = "Росіяни атакували Харків і 7 населених пунктів області, двоє енергетиків поранені"
    assert not _score(a, b, title_cos=0.97)["duplicate"]
    a.title = "У Ізюмі двоє енергетиків постраждали внаслідок атаки"
    b.title = "У Чугуєві двоє енергетиків постраждали внаслідок атаки"
    assert not _score(a, b, title_cos=0.97)["duplicate"]


# --- tier A: the headlines say the same -------------------------------------


def test_same_headline_meaning_within_a_day_is_a_duplicate():
    a, b = _doc("K4558"), _doc("K4567", emb=0.944)
    sc = _score(a, b, title_cos=0.971)
    assert sc["duplicate"] and sc["rule"].startswith("samestory:A:"), sc


def test_headline_tier_needs_the_title_embedding_and_body_agreement():
    a, b = _doc("K4558"), _doc("K4567", emb=0.944)
    assert not _score(a, b, title_cos=0.90)["duplicate"]
    assert not _score(a, b, title_cos=None)["duplicate"]
    low = _doc("K4567", emb=0.90)
    assert not _score(a, low, title_cos=0.97)["duplicate"]


def test_same_source_is_still_vetoed():
    a, b = _doc("K4558"), _doc("K4567", emb=0.944, src="atn")
    assert _score(a, b, title_cos=0.971)["veto"] == "same_source"


# --- reference bookkeeping --------------------------------------------------


def test_story_frequencies_count_distinct_stories_only():
    ded = sd.SemanticDeduper({"topic_enabled": True}, ".")
    ded.embedder.embed = lambda texts: [np.array([1.0, 0.0], dtype="float32") for _ in texts]
    ded.load_reference([], [], story_rows=[{"title": "x", "content_text": FILLER[0]}])
    assert ded.story_idf.n == 1
    story = {"id": 1, "title": "Т", "content_text": FILLER[1], "published_at": "2026-12-14 08:00:00", "feed_id": "a"}
    ded.add(story)
    assert ded.story_idf.n == 2
    ded.add(dict(story, id=2), story=False)  # a copy of an earlier story
    assert ded.story_idf.n == 2 and len(ded.docs) == 2

