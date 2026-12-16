import json
from pathlib import Path
import numpy as np
from newsfeed.semantic_dedup import make_doc, score_pair, Idf, settings
from newsfeed.config import load_config

FX = json.loads((Path(__file__).parent / "late_same_event_fixtures.json").read_text(encoding="utf-8"))
S = settings({"late_enabled": True, "topic_enabled": True, "cross_enabled": True, "skip_same_source": True})


def _score(ta, xa, tb, xb, pa, pb, sa="src-a", sb="src-b", emb=0.97, s=S):
    a = make_doc(1, ta, xa, pa, sa)
    b = make_doc(2, tb, xb, pb, sb)
    a.emb = np.array([1.0, 0.0]); b.emb = np.array([emb, (1 - emb * emb) ** 0.5])
    return score_pair(a, b, Idf([a, b]), s)


def _balakliia(**kw):
    a, b = FX["kp1929"], FX["kp716"]
    return _score(a["title"], a["text"], b["title"], b["text"], a["published_at"], b["published_at"],
                  a["source"], b["source"], emb=0.98, **kw)


def test_balakliia_pair_101h_is_late_duplicate():
    r = _balakliia()
    assert r["duplicate"] and r["rule"].startswith("late:"), r


def test_late_rule_off_by_default_and_bounded():
    assert not _balakliia(s=settings({"topic_enabled": True}))["duplicate"]
    a, b = FX["kp1929"], FX["kp716"]
    # Beyond late_max_hours (108 h) the pair is not merged.
    r = _score(a["title"], a["text"], b["title"], b["text"], "2026-12-16 09:00:00", b["published_at"], emb=0.98)
    assert not r["rule"].startswith("late"), r


def test_same_source_late_repost_still_vetoed():
    r = _balakliia_same = None
    a, b = FX["kp1929"], FX["kp716"]
    r = _score(a["title"], a["text"], b["title"], b["text"], a["published_at"], b["published_at"],
               "tg-x", "tg-x", emb=0.98)
    assert not r["duplicate"], r


STRIKE1_T = "Російський дрон влучив у житловий будинок у Київському районі Харкова"
STRIKE1_X = ("Увечері російський безпілотник влучив у багатоповерхівку в Київському районі Харкова. "
             "Пошкоджено квартири та вікна, на місці працюють рятувальники ДСНС і комунальники. "
             "Міський голова Ігор Терехов повідомив, що інформація про постраждалих уточнюється.")
STRIKE2_T = "Удар дрона по Київському району Харкова: пошкоджена багатоповерхівка"
STRIKE2_X = ("Російський безпілотник влучив у багатоповерховий житловий будинок у Київському районі Харкова. "
             "Пошкоджені квартири й вікна, на місці працюють рятувальники ДСНС та комунальні служби. "
             "За словами міського голови Ігоря Терехова, дані про постраждалих уточнюються.")


def test_two_different_strikes_same_district_two_days_apart_not_merged():
    r = _score(STRIKE2_T, STRIKE2_X, STRIKE1_T, STRIKE1_X, "2026-12-15 20:00:00", "2026-12-13 20:00:00", emb=0.98)
    assert not r["duplicate"], r
    # Within the old window the existing rules still decide (no change there).
    r = _score(STRIKE2_T, STRIKE2_X, STRIKE1_T, STRIKE1_X, "2026-12-13 23:00:00", "2026-12-13 20:00:00", emb=0.98)
    assert not r["rule"].startswith("late"), r


def test_daily_outage_and_weather_titles_not_merged_late():
    t1, x1 = "Графіки відключення світла у Харківській області на 14 грудня", STRIKE1_X.replace("безпілотник", "").replace("удар", "")
    r = _score("Графіки відключення світла у Харківській області на 12 грудня", x1, t1, x1,
               "2026-12-14 08:00:00", "2026-12-12 08:00:00", emb=0.99)
    assert not r["rule"].startswith("late"), r


def test_regions_enable_late_rule_and_keep_108h_history():
    root = Path(__file__).resolve().parents[1]
    for rel in ("config.yaml", "regions/kharkiv-primary/config.yaml", "regions/odesa/config.yaml",
                "regions/odesa-primary/config.yaml", "regions/dnipro/config.yaml", "regions/dnipro-primary/config.yaml"):
        cfg = load_config(root / rel)
        sem = cfg["dedup"]["semantic"]
        assert sem.get("late_enabled") is True, rel
        assert float(sem["lookback_hours"]) >= 108, rel
        cd = cfg["cross_dedup"]
        assert float(cd.get("export_hours") or cd["hours"]) >= 108, rel
        assert float(cd["hours"]) >= 108, rel
    for rel in ("regions/lviv/config.yaml",):
        sem = load_config(root / rel)["dedup"]["semantic"]
        assert not sem.get("late_enabled"), rel
        assert float(sem["lookback_hours"]) == 48, rel
