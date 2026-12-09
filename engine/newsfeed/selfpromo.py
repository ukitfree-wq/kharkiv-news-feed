"""Keep an outlet's promotion of itself (quizzes / subscription appeals) out of the feed.

odessa-life.od.ua published «Ви знаєте все про Одесу? А про «Одеське життя»?
Перевіримо!»: an H5P quiz about the newspaper itself, ending with «Підтримайте
нас — передплатіть газету «Одеське життя» на 2027 рік!» and a link tagged
``utm_medium=quiz_ol``. It sat in the regular "Місто / Статті" rubric, so no
ad marker caught it, and the Odesa feed passed it on to times.od.ua.

Two kinds of signal:

* **quiz / self-test**: a quiz word (вікторина, квіз, quiz) in the text, a quiz
  widget (``h5p-content``) or a quiz-tagged link (``utm_*=…quiz…``) in the
  stored HTML, a quiz invitation in the headline («перевірмо», «перевіримо»,
  «перевірте себе», «пройдіть тест», «чи знаєте ви …?», «… Тест» at the end).
* **the outlet itself**: the source's own name in the headline («А про
  «Одеське життя»?»), a quiz "about" the outlet in the text, or a
  self-promotion call: «підтримайте нас», «передплатіть газету …», «дякуємо,
  що ви з …», «ми — не лише друкована газета, а й сайт …».

A story is self-promo only when it has at least one signal of each kind.
Quizzes that are news (a quiz at a street action, a student quiz for veterans)
and headlines that merely name the outlet (awards, "recommended media") stay.

Shared by every region: the checks run inside ``advertorial_reason`` (new
items, the late page scan and ``apply_advertorial_rescan`` for stored rows),
so a match gets the terminal status ``advertorial``.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

_APOS = str.maketrans({"’": "'", "ʼ": "'", "`": "'", "´": "'"})


def _norm(s: str) -> str:
    return (s or "").translate(_APOS).lower().replace("ё", "е")


_B = re.IGNORECASE | re.UNICODE

# --- quiz / self-test signals -------------------------------------------------
_QUIZ_WORD = re.compile(r"(?<!\w)(?:вікторин\w*|викторин\w*|quiz\w*|квіз\w*)(?!\w)", _B)
_QUIZ_HTML = re.compile(
    r"class=[\"'][^\"']*\bh5p-content\b|[?&]utm_(?:medium|campaign|source|content)=[^\"'&\s]*(?:quiz|viktorin)",
    _B,
)
_TITLE_INVITE = re.compile(
    r"(?<!\w)(?:перевірмо|перевіримо|перевірте\s+себе|проверьте\s+себя|"
    r"пройд(?:іть|ите)\s+(?:тест|вікторину|викторину)|"
    r"чи\s+(?:все\s+)?(?:ви|вы)\s+знаєте|(?:ви|вы)\s+знаєте\s+все\s+про|"
    r"чи\s+добре\s+(?:ви|вы)\s+знаєте|насколько\s+хорошо\s+вы\s+знаете)|"
    r"(?:вікторина|викторина|quiz|квіз|тест)\s*[!?»\"]?\s*$",
    _B,
)

# --- the outlet itself --------------------------------------------------------
_SELF_PROMO = [
    ("support_us", re.compile(r"(?<!\w)(?:підтримайте|поддержите)\s+(?:нас|наш\w*|редакці\w*|редакци\w*)(?!\w)", _B)),
    ("subscribe_outlet", re.compile(
        r"(?<!\w)(?:передплат(?:іть|ити|ьте)|оформ(?:іть|ити)\s+передплату|"
        r"подпиш(?:итесь|итесь)|подписаться|оформ(?:ите|ить)\s+подписку)\s+(?:на\s+)?"
        r"(?:газет\w*|видання|издани\w*|журнал\w*)", _B)),
    ("thanks_with_us", re.compile(
        r"(?<!\w)(?:дякуємо|спасибо),?\s+(?:що|что)\s+(?:ви\s+|вы\s+)?(?:з\s+нами|с\s+нами|з\s+«|с\s+«|читаєте\s+нас|читаете\s+нас)", _B)),
    ("subscribe_social", re.compile(
        r"(?<!\w)(?:підписуйтесь|подписывайтесь|підпишіться|подпишитесь)\s+на\s+(?:наш\w*|нас)(?!\w)", _B)),
    ("outlet_channels", re.compile(
        r"(?<!\w)(?:не\s+лише|не\s+тільки|не\s+только)\s+(?:друкована\s+|печатная\s+)?(?:газета|видання|издание|журнал)", _B)),
]
_QUIZ_ABOUT = r"(?:про|щодо|о|об)\s+(?:саме\s+)?[«\"']?\s*"
_ABOUT = re.compile(r"(?<!\w)(?:про|о)\s+(?:саме\s+)?[«\"']\s*", _B)

# Words in outlet names / domains that are places or generic and say nothing
# about the outlet ("Одеса News", "Харків Тудей", "Львівський портал").
_GENERIC = {
    "news", "новини", "новости", "інформатор", "informator", "com", "net", "info", "org", "press", "media", "inform", "online",
    "сьогодні", "сегодня", "одессы", "одессе", "последних", "останніх", "онлайн", "лента", "today", "the", "сайт", "міста", "города", "портал", "газета",
    "телеканал", "інформаційна", "служба", "інформаційне", "агентство", "україна", "украина",
    "одеса", "одеси", "одессе", "одесса", "харків", "харкова", "харьков", "дніпро", "днепр",
    "дніпра", "львів", "львова", "львов", "львівський", "україни", "кривого", "рогу", "кривий", "ріг",
    "дніпро", "чорноморськ", "чорноморська", "чорноморський", "чорноморської", "чорноморську",
    "чорноморське", "кам'янське", "кам'янського", "ізмаїл", "ізмаїлі", "ізмаїльська", "болград",
    "болграді", "рені", "бессарабія", "бессарабії", "україни", "ukraine", "odesa", "odessa",
    "kharkiv", "kharkov", "dnipro", "dnepr", "lviv", "kyiv", "kiev", "kryvyirih",
}


def _domain_label(url: str) -> str:
    host = urlparse(url or "").netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 3 and parts[-2] in {"com", "net", "org", "od", "dp", "kh", "in", "co"}:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else host


def outlet_brands(publisher: str, url: str) -> set[str]:
    """Distinctive names of the source outlet (publisher name, domain label)."""
    pub = _norm(publisher)
    # Google-News style "Channel - tagline" and "A | B" publisher strings.
    segments = [x for x in re.split(r"\s+-\s+|\s+\|\s+", pub) if x.strip()]
    pub = min(segments, key=len) if segments else pub
    words = [w for w in re.findall(r"[\w']+", pub) if w not in _GENERIC and len(w) >= 3]
    out: set[str] = set()
    if words:
        out.add(" ".join(words))
    label = _domain_label(url)
    if len(label) >= 5 and label not in _GENERIC:
        out.add(label)
    return {v for v in out if len(v.replace(" ", "")) >= 5}


def _brand_rx(brands: set[str]):
    if not brands:
        return None
    alts = [r"[\s\-]*".join(re.escape(w) for w in v.split()) for v in sorted(brands)]
    return re.compile(r"(?<!\w)(?:" + "|".join(alts) + r")", _B)


def selfpromo_signals(item: dict) -> tuple[list[str], list[str]]:
    """(quiz signals, outlet-itself signals) found in the story."""
    title = _norm(item.get("title") or "")
    text = _norm(item.get("content_text") or "")
    html = item.get("content_html") or ""
    url = item.get("canonical_url") or item.get("source_url") or ""
    brand = _brand_rx(outlet_brands(item.get("publisher") or "", url))

    quiz: list[str] = []
    if _TITLE_INVITE.search(title):
        quiz.append("title_quiz_invite")
    if _QUIZ_WORD.search(text) or _QUIZ_WORD.search(title):
        quiz.append("quiz_word")
    if _QUIZ_HTML.search(html):
        quiz.append("quiz_widget_or_utm")

    itself: list[str] = []
    if brand is not None:
        if brand.search(title):
            itself.append("outlet_in_title")
        for m in _QUIZ_WORD.finditer(text + " \n " + title):
            tail = (text + " \n " + title)[m.end():m.end() + 80]
            if re.match(_QUIZ_ABOUT, tail, _B) and brand.search(tail[:80]):
                itself.append("quiz_about_outlet")
                break
    # «про "outlet"» anywhere in the text (not only next to a quiz word).
    if brand is not None and "quiz_about_outlet" not in itself:
        for m in _ABOUT.finditer(text + " \n " + title):
            if brand.search((text + " \n " + title)[m.end():m.end() + 40]):
                itself.append("about_outlet")
                break
    body = text + " \n " + _norm(re.sub(r"<[^>]+>", " ", html))
    for name, rx in _SELF_PROMO:
        if rx.search(body):
            itself.append(name)
    return quiz, itself


def selfpromo_reason(item: dict) -> str:
    """Non-empty reason when the story promotes the source outlet itself."""
    quiz, itself = selfpromo_signals(item)
    if quiz and itself:
        return "selfpromo:" + "+".join(quiz) + ";" + "+".join(itself)
    # No quiz: the outlet named (headline or «про "outlet"») plus at least two
    # distinct self-promotion calls (support us, subscribe to the paper, ...).
    named = [x for x in itself if x in ("outlet_in_title", "about_outlet", "quiz_about_outlet")]
    calls = [x for x in itself if x not in named]
    if named and len(set(calls)) >= 2:
        return "selfpromo:no_quiz;" + "+".join(named) + ";" + "+".join(calls)
    return ""
