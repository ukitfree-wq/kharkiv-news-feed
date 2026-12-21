
"""2026-12-20: the same strike on the Osnovianskyi district of Kharkiv reached 1svobodnyi.kh.ua twice.

Media feed 09:51 Kyiv: DUMKA «Поліція оприлюднила фото з місця нічної атаки на Харків», a daily police
round-up whose text says «Внаслідок ранкових обстрілів Основ'янського району міста постраждали 12 людей,
серед яких п'ятеро дітей» (with photos). Primary feed 11:19 Kyiv: the prosecutor's post «12 постраждалих,
серед них п’ятеро дітей: російські військові атакували Харків». cross_match missed the pair (production
emb 0.924, kw 0.288 < 0.30, ent 0.349 < 0.50) and victim_signature_match skips daily summaries.
"""

import numpy as np

from newsfeed.casualty_sig import casualty_signatures
from newsfeed.semantic_dedup import make_doc, score_pair, Idf, settings

S = settings({"casualty_sig_enabled": True, "cross_enabled": True, "victim_sig_enabled": True,
              "topic_enabled": True, "skip_same_source": True})

POLICE_T = "Поліція оприлюднила фото з місця нічної атаки на Харків"
POLICE_X = (
    "Поліцейські задокументували наслідки ворожих обстрілів на Харківщині за добу. Як перелдає \"Думка”, про це "
    "повідомила пресслужба ГУНП України в Харківській області. За інформацією правоохоронців, упродовж доби "
    "окупанти завдавали ударів по місту Харків та населених пунктах Харківського та Ізюмського районів. Проти "
    "цивільного населення росіяни застосовували керовану авіацію та безпілотні літальні апарати різних типів. "
    "У Київському районі пошкоджено приватне домоволодіння . Гостру реакцію на стрес отримала 12-річна дівчина. "
    "Внаслідок ранкових обстрілів Основ'янського району міста постраждали 12 людей, серед яких п'ятеро дітей. "
    "Пошкоджено приватні будинки, господарчі споруди, гараж, автомобілі, залізнична інфраструктура. У селищі "
    "Бірки Харківського району пошкоджено складські приміщення. Через ворожий удар у Дергачівській громаді "
    "зазнав пошкоджень приватний будинок. Постраждав чоловік. Військовослужбовці рф здійснили обстріл "
    "Барвінківської громади Ізюмського району. Пошкоджено приватні будинки та автомобілі."
)
PROS_T = "12 постраждалих, серед них п’ятеро дітей: російські військові атакували Харків"
PROS_X = (
    "12 постраждалих, серед них п’ятеро дітей: російські військові атакували Харків\n"
    "За даними слідства, 20 грудня близько 04:20 російські військові завдали ударів чотирма безпілотниками, "
    "за попередніми даними типу «Герань-2», по Основ’янському району Харкова.\n"
    "Пошкоджено приватні житлові будинки, господарські споруди, автомобілі, дроти міського освітлення.\n"
    "Постраждали 12 людей, серед них п’ятеро дітей.\n"
    "За процесуального керівництва прокурорів розпочато досудові розслідування за фактами вчинення воєнних "
    "злочинів (ч. 1 ст. 438 КК України)."
)
DSNS_T = "На Харківщині рятувальники за добу ліквідували 14 пожеж – ДСНС 20.12.2026"
DSNS_X = (
    "На Харківщині рятувальники ДСНС залучалися до ліквідації 2 пожежі, спричинених ворожими обстрілами у м. "
    "Харкові та Харківському районі області.\nВночі ударний безпілотник влучив у приватний сектор міста Харкова. "
    "Унаслідок атаки виникла пожежа.\nЗагалом постраждало 9 людей, з них 4 дитини.\nПід час ліквідації побутової "
    "пожежі в Київському районі Харкова рятувальники виявили тіло чоловіка."
)


def _score(new_t, new_x, old_t, old_x, new_src="tg-prokuratura", old_src="peer:kharkiv:dumka", emb=0.9243,
           new_pub="2026-12-20 09:15:07", old_pub="2026-12-20 07:48:19", s=S):
    new = make_doc(1, new_t, new_x, new_pub, new_src)
    old = make_doc(2, old_t, old_x, old_pub, old_src)
    new.emb = np.array([emb, (1 - emb * emb) ** 0.5], dtype="float32")
    old.emb = np.array([1.0, 0.0], dtype="float32")
    return score_pair(new, old, Idf([new, old]), s, story_idf=Idf([new, old]))


def test_signatures_of_the_real_pair():
    assert casualty_signatures(POLICE_T, POLICE_X) == {("основя", 12, 5)}
    assert casualty_signatures(PROS_T, PROS_X) == {("основя", 12, 5)}


def test_prosecutor_post_after_police_photo_roundup_is_duplicate():
    r = _score(PROS_T, PROS_X, POLICE_T, POLICE_X)
    assert r["duplicate"] and r["rule"] == "casualty_sig:основя+12inj+5ch", r


def test_old_rules_missed_the_pair():
    # production scores of the pair: emb 0.9243 >= 0.90, but kw 0.2882 < 0.30 and ent 0.3488 < 0.50
    from newsfeed.semantic_dedup import cross_match
    old = make_doc(2, POLICE_T, POLICE_X, "2026-12-20 07:48:19", "peer:kharkiv:dumka")
    new = make_doc(1, PROS_T, PROS_X, "2026-12-20 09:15:07", "tg-prokuratura")
    assert cross_match(new, old, S, 0.9243, 0.2882, 0.3488, 1.45) == ""
    r = _score(PROS_T, PROS_X, POLICE_T, POLICE_X, s=settings({k: v for k, v in S.items() if k != "casualty_sig_enabled"}))
    assert not r["rule"].startswith("casualty_sig"), r


def test_other_direction_media_copy_after_primary_post():
    r = _score(POLICE_T, POLICE_X, PROS_T, PROS_X, new_src="dumka", old_src="peer:kharkiv-primary:tg-prokuratura",
               new_pub="2026-12-20 09:30:00", old_pub="2026-12-20 09:15:07")
    assert r["duplicate"] and r["rule"].startswith("casualty_sig"), r


def test_only_across_feeds_and_off_by_default():
    assert not settings({}).get("casualty_sig_enabled")
    r = _score(PROS_T, PROS_X, POLICE_T, POLICE_X, old_src="dumka")
    assert not r["rule"].startswith("casualty_sig")
    r = _score(PROS_T, PROS_X, POLICE_T, POLICE_X, s=settings({"cross_enabled": True, "victim_sig_enabled": True}))
    assert not r["rule"].startswith("casualty_sig")


def test_other_district_or_other_figures_not_merged():
    other = PROS_X.replace("Основ’янському", "Салтівському")
    assert not _score(PROS_T, other, POLICE_T, POLICE_X)["rule"].startswith("casualty_sig")
    fewer_t = PROS_T.replace("12 постраждалих", "8 постраждалих").replace("п’ятеро", "четверо")
    fewer_x = PROS_X.replace("Постраждали 12 людей, серед них п’ятеро дітей", "Постраждали 8 людей, серед них четверо дітей")
    r = _score(fewer_t, fewer_x, POLICE_T, POLICE_X)
    assert not r["rule"].startswith("casualty_sig"), r


def test_far_apart_or_low_similarity_not_merged():
    assert not _score(PROS_T, PROS_X, POLICE_T, POLICE_X, old_pub="2026-12-19 07:48:19")["rule"].startswith("casualty_sig")
    assert not _score(PROS_T, PROS_X, POLICE_T, POLICE_X, emb=0.80)["rule"].startswith("casualty_sig")


def test_district_of_an_unrelated_neighbour_sentence_is_not_borrowed():
    # the DSNS daily summary: «9 людей, з них 4 дитини» is followed by a household fire in the Kyivskyi district
    assert casualty_signatures(DSNS_T, DSNS_X) == set()


def test_regional_total_is_not_tied_to_a_district():
    t = "У Харківській області від ворожих атак постраждало 14 людей: що відомо про наслідки"
    x = ("Протягом минулої доби ворожих ударів зазнали м. Харків і 7 населених пунктів Харківської області. "
         "За його даними, внаслідок обстрілів постраждали 14 людей, зокрема 6 дітей. "
         "У Салтівському районі пошкоджено будинки.")
    assert casualty_signatures(t, x) == set()
