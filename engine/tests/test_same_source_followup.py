import numpy as np
from newsfeed.semantic_dedup import make_doc, same_source_followup

R = "Нагадаємо, у Київському районі міста зафіксували удар ворожого дрона. Постраждали двоє людей."


def _pair(ta, tb, emb=0.95):
    a = make_doc(1, "a", ta, "2026-12-15 15:45:55", "dumka")
    b = make_doc(2, "b", tb, "2026-12-15 15:59:13", "dumka")
    a.emb = np.array([1.0, 0.0]); b.emb = np.array([emb, (1 - emb * emb) ** 0.5])
    return a, b


def test_shared_recap_sentence_is_followup():
    a, b = _pair("У Харкові дитина зазнала гострої реакції на стрес. " + R,
                 "Дрон влучив у дерево поблизу дороги. " + R)
    assert same_source_followup(a, b, {}, 0.22)


def test_no_shared_recap_or_far_apart():
    a, b = _pair("У Харкові дитина зазнала гострої реакції на стрес.", "Дрон влучив у дерево. " + R)
    assert not same_source_followup(a, b, {}, 0.22)
    a, b = _pair("Текст один. " + R, "Текст два. " + R)
    assert not same_source_followup(a, b, {}, 12)
    a, b = _pair("Текст один. " + R, "Текст два. " + R, emb=0.5)
    assert not same_source_followup(a, b, {}, 1)
