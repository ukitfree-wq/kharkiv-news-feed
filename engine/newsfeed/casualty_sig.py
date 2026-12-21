
"""Cross-feed duplicate: same strike, same district, same casualty figures (20.12.2026).

On 20.12 the Kharkiv media feed published the police photo report «Поліція оприлюднила фото
з місця нічної атаки на Харків» (a daily police round-up whose text says «Внаслідок ранкових
обстрілів Основ'янського району міста постраждали 12 людей, серед яких п'ятеро дітей»).
About 1.5 h later the primary feed published the prosecutor's post «12 постраждалих, серед
них п’ятеро дітей: російські військові атакували Харків» about the same strike on the
Osnovianskyi district. cross_match missed it (kw 0.29 < 0.30, ent 0.35 < 0.50: the police
round-up also covers other places), and victim_signature_match skips daily summaries and
needs a shared victim age.

Signature: both stories are strike reports, published within casualty_sig_max_hours, embedding
>= casualty_sig_emb_min, and both tie the same Kharkiv city district to the same number of
injured (>= 3) and the same number of injured children (>= 2). A daily round-up counts only
through the sentence that names the district next to those figures, so its regional totals
(«постраждали 14 людей, зокрема 6 дітей») are never used.
"""
from __future__ import annotations

import re

NUM_WORDS = {
    "двоє": 2, "два": 2, "дві": 2, "двох": 2, "троє": 3, "три": 3, "трьох": 3,
    "четверо": 4, "чотири": 4, "чотирьох": 4, "п’ятеро": 5, "п'ятеро": 5, "пʼятеро": 5, "п’ять": 5, "п'ять": 5, "пʼять": 5,
    "п’ятьох": 5, "п'ятьох": 5, "шестеро": 6, "шість": 6, "шістьох": 6, "семеро": 7, "сім": 7, "сімох": 7,
    "восьмеро": 8, "вісім": 8, "дев’ятеро": 9, "дев'ятеро": 9, "дев'ять": 9, "дев’ять": 9,
    "десятеро": 10, "десять": 10, "одинадцятеро": 11, "одинадцять": 11, "дванадцятеро": 12, "дванадцять": 12,
    "тринадцятеро": 13, "тринадцять": 13, "чотирнадцятеро": 14, "чотирнадцять": 14, "п’ятнадцятеро": 15,
    "п'ятнадцятеро": 15, "п’ятнадцять": 15, "п'ятнадцять": 15, "двадцятеро": 20, "двадцять": 20,
}
_NUM = r"(\d{1,3}|" + "|".join(sorted((re.escape(w) for w in NUM_WORDS), key=len, reverse=True)) + r")"
_PEOPLE = r"(?:людей|людини|осіб|особи|жителів|мешканців|мирних\s+жителів|цивільних)"

# "12 постраждалих", "постраждали 12 людей", "постраждало 14 людей", "кількість постраждалих … до 12"
INJURED_RES = [
    re.compile(r"(?<![\w’'ʼ])" + _NUM + r"\s+постраждал\w*", re.I),
    re.compile(r"постраждал\w*\s+(?:вже\s+|щонайменше\s+|загалом\s+)?" + _NUM + r"\s+" + _PEOPLE, re.I),
    re.compile(r"постраждал\w*[^.\n]{0,40}?\bдо\s+" + _NUM + r"(?![\w])", re.I),
    re.compile(r"(?<![\w’'ʼ])" + _NUM + r"\s+" + _PEOPLE + r"\s+постраждал\w*", re.I),
    re.compile(r"медичну\s+допомогу\s+(?:надали|отримали)\s+" + _NUM + r"\s+" + _PEOPLE, re.I),
]
# "серед них п’ятеро дітей", "серед яких п'ятеро дітей", "зокрема 6 дітей", "з них 4 дитини"
CHILDREN_RE = re.compile(
    r"(?:серед\s+(?:них|яких)|зокрема|у\s+тому\s+числі|в\s+тому\s+числі|з\s+них|з-поміж\s+(?:них|яких)|включаючи)"
    r"\s*[-–—,]?\s*" + _NUM + r"\s+(?:діт\w*|дити\w*|неповнолітн\w*|дитин\w*)",
    re.I,
)
DISTRICT_RE = re.compile(
    r"\b(київськ|шевченківськ|салтівськ|немишлянськ|слобідськ|основ['’ʼ]?янськ|холодногірськ|індустріальн|новобаварськ)\w*\s+район",
    re.I,
)
STRIKE_RE = re.compile(
    r"обстріл|удар|вдарил|атак|атакув|шахед|дрон|безпілот|бпла|ракет|\bкаб|бомб|вибух|прильот|приліт|влучан",
    re.I,
)


def _num(tok: str) -> int | None:
    tok = tok.casefold()
    if tok.isdigit():
        return int(tok)
    return NUM_WORDS.get(tok)


def _districts(text: str) -> set[str]:
    return {re.sub(r"['’ʼ]", "", m.group(1).casefold())[:6] for m in DISTRICT_RE.finditer(text or "")}


def _sentences(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"(?<=[.!?…])\s+|\n+", text or "") if p.strip()]


def casualty_signatures(title: str, text: str) -> set[tuple[str, int, int]]:
    """{(district, injured, children)} stated by the story."""
    title = title or ""
    text = text or ""
    out: set[tuple[str, int, int]] = set()
    sents = [title] + _sentences(text)
    doc_districts = _districts(title + "\n" + text)
    for i, sent in enumerate(sents):
        injured = None
        for rx in INJURED_RES:
            m = rx.search(sent)
            if m:
                injured = _num(m.group(1))
                break
        if injured is None:
            continue
        mc = CHILDREN_RE.search(sent)
        if not mc:
            continue
        children = _num(mc.group(1))
        if children is None:
            continue
        here = _districts(sent)
        if not here and i == 0:
            # headline figures: the district is usually named in the lead sentences
            lead = " ".join(sents[1:3])
            here = _districts(lead) or (doc_districts if len(doc_districts) == 1 else set())
        if len(here) != 1:
            continue
        out.add((next(iter(here)), injured, children))
    return out


def casualty_signature_match(a, b, s: dict, emb: float, hours: float | None) -> str:
    from newsfeed.semantic_dedup import is_cross_pair

    if not s.get("casualty_sig_enabled") or not is_cross_pair(a, b):
        return ""
    if hours is None or hours > float(s.get("casualty_sig_max_hours", 18)):
        return ""
    if emb < float(s.get("casualty_sig_emb_min", 0.88)):
        return ""
    ta = (a.title or "") + "\n" + (a.text or "")
    tb = (b.title or "") + "\n" + (b.text or "")
    if not (STRIKE_RE.search(ta) and STRIKE_RE.search(tb)):
        return ""
    shared = casualty_signatures(a.title, a.text) & casualty_signatures(b.title, b.text)
    shared = {x for x in shared if x[1] >= 3 and x[2] >= 2}
    if not shared:
        return ""
    d, n, c = sorted(shared)[0]
    return f"casualty_sig:{d}+{n}inj+{c}ch"
