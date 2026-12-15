import numpy as np
from newsfeed.semantic_dedup import make_doc, score_pair, Idf, settings

S = settings({"victim_sig_enabled": True, "cross_enabled": True, "skip_same_source": True})

POLICE_T = "У Харкові внаслідок ворожого удару постраждали двоє людей, серед них дитина: поліцейські документують наслідки збройної агресії рф"
POLICE_X = ("Ввечері 15 грудня війська рф завдали удару безпілотником по Київському району міста. "
            "Внаслідок атаки постраждала 38-річна жінка та її 10-річна донька. У постраждалих діагностовано гостру реакцію на стрес. "
            "На місці події працювали поліцейські. Слідчі відкрили кримінальне провадження за ст. 438 КК України.")
DUMKA_T = "Внаслідок удару по Харкову 10-річна дитина зазнала гострої реакції на стрес"
DUMKA_X = ("У Харкові внаслідок ворожої атаки 10-річна дитина зазнала гострої реакції на стрес. Про це повідомив начальник "
           "Харківської ОВА Олег Синєгубов. Внаслідок удару російського безпілотника по Київському району постраждала 10-річна дитина.")


def _score(ta, xa, tb, xb, sa="tg-police", sb="peer:kharkiv:dumka", emb=0.94, pa="2026-12-15 19:56:48", pb="2026-12-15 15:45:55", s=S):
    a = make_doc(1, ta, xa, pa, sa)
    b = make_doc(2, tb, xb, pb, sb)
    a.emb = np.array([1.0, 0.0]); b.emb = np.array([emb, (1 - emb * emb) ** 0.5])
    idf = Idf([a, b])
    return score_pair(a, b, idf, s)


def test_police_followup_matches_dumka_across_feeds():
    r = _score(POLICE_T, POLICE_X, DUMKA_T, DUMKA_X)
    assert r["duplicate"] and r["rule"].startswith("victim_sig"), r


def test_not_within_one_feed_and_off_by_default():
    r = _score(POLICE_T, POLICE_X, DUMKA_T, DUMKA_X, sb="dumka")
    assert not r["rule"].startswith("victim_sig")
    r = _score(POLICE_T, POLICE_X, DUMKA_T, DUMKA_X, s=settings({"cross_enabled": True}))
    assert not r["rule"].startswith("victim_sig")


def test_other_district_or_other_age_not_merged():
    other = DUMKA_X.replace("Київському", "Салтівському")
    assert not _score(POLICE_T, POLICE_X, DUMKA_T, other)["rule"].startswith("victim_sig")
    other = DUMKA_X.replace("10-річна", "14-річна"); ot = DUMKA_T.replace("10-річна", "14-річна")
    assert not _score(POLICE_T, POLICE_X, ot, other)["rule"].startswith("victim_sig")


def test_roundup_and_far_apart_not_merged():
    rt = "рф атакувала Харків та область: п’ятеро постраждалих, серед них – десятирічна дівчинка"
    rx = "Увечері російський безпілотник вдарив по Київському району Харкова. 38-річна жінка та 10-річна дівчинка зазнали гострої реакції на стрес."
    assert not _score(POLICE_T, POLICE_X, rt, rx)["rule"].startswith("victim_sig")
    assert not _score(POLICE_T, POLICE_X, DUMKA_T, DUMKA_X, pa="2026-12-16 09:00:00")["rule"].startswith("victim_sig")
