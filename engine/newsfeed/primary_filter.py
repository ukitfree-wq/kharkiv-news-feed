"""Non-news filter for primary-source posts (official Telegram channels).

Official channels publish a lot that is not a news story to rewrite: greetings,
commemorations, motivational lines, "subscribe" self-promo, recruiting, routine
announcements (citizen reception hours, hotlines, live streams), bare air-raid
alerts, and one-line posts with no facts. Incidents, shelling consequences,
fires, police cases, outages, decisions and official statements are kept;
shelling reports are never dropped for their topic, only when the post is a
bare alert line without facts (the fuller follow-up post is kept instead).

``primary_skip_reason`` returns "" (keep) or a reason:
  too_short:<chars>         -> status ``too_short`` (not in the feed, not a dedup reference)
  not_news:<rule>           -> status ``not_news`` (same)
  off_region                -> status ``not_news`` (national channel, not about the region)
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

NOT_NEWS_STATUS = "not_news"
MIN_TEXT_CHARS = 180
# A short post with hard incident facts (a strike, casualties, a fire) is breaking
# news from the official source itself (mayor / OVA one-liners): kept from this length.
MIN_INCIDENT_CHARS = 60

_I = re.IGNORECASE | re.UNICODE

GREETING_RE = re.compile(
    r"\b(?:щиро |сердечно |від щирого серця |від імені [^.!?]{0,80})?(?:вітаю|вітаємо|поздоровляю|поздоровляємо)\b"
    r"|зі святом|із святом|з професійним святом|з днем народження|з днем ангела|з новим роком|з різдвом"
    r"|^\s*(?:з|із) днем\b|^\s*привітання\b|день заснування|день народження (?:бригади|частини|підрозділу)",
    _I,
)
_CAPTIVITY_RETURN_RE = re.compile(
    r"з\s+полону|обмін\w*\s+(?:\S+\s+){0,2}?полон|полоненими|звільнен\w*\s+(?:\S+\s+){0,2}?з\s+полону",
    _I,
)
COMMEMORATION_RE = re.compile(
    r"хвилин\w* мовчання|вшанува\w* пам['’ʼ]?ят|вшанували пам|день пам['’ʼ]?яті|річниц\w* (?:загибелі|смерті)"
    r"|світл\w* пам['’ʼ]?ят|вічна пам['’ʼ]?ять|в останню путь|провели в останню|вшануємо|згадаємо (?:всіх|українців|загиблих)"
    # Daily 09:00 minute of silence in all its wordings (11.12.2026).
    r"|(?:щодня|щоранку|щоденно)\s+(?:о|об)\s+0?9[:.]?00[^.\n]{0,120}(?:пам['’ʼ]?ят|вшан|мовчан|загибл|полегл|схиляєм)|схиляєм\w*\s+голови|загальнонаціональн\w*\s+хвилин\w*"
    r"|(?:в|у)\s+пам['’ʼ]?ять\s+про\s+(?:всіх\s+)?(?:загиблих|полеглих)|^\s*пам['’ʼ]?яті\s+(?:людей|всіх|загиблих|полеглих)\b",
    _I,
)
MOTIVATIONAL_RE = re.compile(
    r"^(?:разом (?:до|ми) перемог\w*|слава україні|ми (?:вистоїмо|переможемо)|все буде україна|тримаємось|бережіть себе)",
    _I,
)
SELFPROMO_RE = re.compile(
    r"підпис(?:уйтесь|уйтеся|уйся|атися) на (?:наш|канал|сторінк)|приєднуйтес\w* до нашого"
    r"|голосуйте за (?:нас|наш)|поширте (?:цей )?пост",
    _I,
)
RECRUITING_RE = re.compile(
    r"вакансі|запрошу\w* на (?:службу|роботу)|рекрутинг|долучайс\w* до (?:лав|команди)"
    r"|приєднуйс\w* до (?:лав|команди)|контракт 18-24|набір (?:до|на) (?:лав|службу)|відкрито набір",
    _I,
)
ROUTINE_RE = re.compile(
    r"(?:особистий |виїзний )?прийом громадян|графік прийому|пряма (?:телефонна )?лінія|прямий ефір|онлайн-зустріч"
    r"|запрошуємо (?:взяти участь|долучитис\w*|на (?:захід|концерт|виставк\w*|майстер-клас\w*|фестиваль|змагання))"
    r"|пройдіть опитування|взяти участь (?:в|у) опитуванні|розклад роботи",
    _I,
)
ALERT_RE = re.compile(
    r"повітрян\w* тривог|відбій|загроз\w* (?:застосування|удару|ракетн|балістичн|авіа|каб|бпла|шахед)"
    r"|рух (?:ворожих )?(?:бпла|ракет|шахед)|в укриття|залишайтес\w* в укритт|перебуват\w* в (?:безпечних місцях|укритт)"
    r"|ворог атакує|під (?:ворожим )?обстрілом|чути вибух|лунають вибух",
    _I,
)
# Hard incident facts that make a short post a story: casualties, damage, strikes.
INCIDENT_RE = re.compile(
    r"загин|загибл|поранен|постражда|травмован|пошкоджен|зруйнован|пожеж|влучан|приліт|прильот|удар\w* по"
    r"|атакован|знеструмлен|затриман|вибух|евакуйов"
    # Police / court reports: a short "detained / suspicion / murder" post is news.
    r"|затрима(?:ли|в|ла|но)|повідомил\w* про підозр|підозрю|вбивств|ДТП|збит\w* пішоход|шахрай|пограбуван"
    # Outages: a short "no power / no water" notice is news (kept from MIN_INCIDENT_CHARS).
    r"|відсутн\w* (?:напруг|електро|світл|водо|газо)|без світла|без електропостачанн|без водопостачанн"
    r"|відключен\w* (?:світл|електро|водо|газо)|аварійн\w* відключенн"
    # Street lists of road works / water delivery points are short but useful local notices.
    r"|дорожн\w* робот|ремонт\w* доріг|підвіз\w* води|автоцистерн",
    _I,
)


# ---------------------------------------------------------------------------
# News-value check (v1.4.x follow-up): link menus / pinned resource lists,
# directories of contacts and office hours, generic how-to and reminders.
# ---------------------------------------------------------------------------

# Reference / menu / directory posts: a list of links, contacts or services.
REFERENCE_TITLE_RE = re.compile(
    r"інформаційн\w* ресурс|цифров\w* послуг|корисн\w* (?:контакт|посиланн|ресурс|номер|телефон)|довідник"
    r"|наш[іи] ресурс|контактн\w* (?:дан|інформац|телефон)|телефон\w* довіри|гаряч\w* ліні\w*\s*$"
    r"|корисна інформація|важлива інформація для|корисні посилання",
    _I,
)
# "Subscribe / follow us / our channels" self-promo, anywhere in the post.
PROMO_RE = re.compile(
    r"підпис(?:уйтесь|уйтеся|уйся|атися)\b|слідкуйте за (?:нами|нашими)|стежте за (?:нами|нашими)"
    r"|наш[іи] (?:соціальн\w* мереж|канал\w*|ресурс)|читайте нас|будьте з нами в",
    _I,
)
# Generic how-to / reminder / safety-advice posts (no event).
HOWTO_RE = re.compile(
    r"нагадуємо,? (?:як|про (?:правил|необхідн|важлив))|як (?:отримати|оформити|розпізнати|уберегти|захистити|діяти|поводитис|користуватис|правильно)"
    r"|правил\w* (?:безпечн|поведінк|користуванн)|порад(?:а|и|у|ою|ам|ами|ах)\b|рекомендаці\w*|пам['’ʼ]?ятк(?:а|у|ою)\b|що робити,? (?:якщо|коли)"
    r"|як попередити|як запобігти|прост[іи] правил",
    _I,
)
# How-to titles and generic-advice markers.
HOWTO_TITLE_RE = re.compile(
    r"як (?:розпізнати|правильно|захистити|уберегти|поводитис|діяти|користуватис|отримати|оформити|підготуватис)"
    r"|правильно та безпечно|прост[іи] правил|правил\w* (?:безпечн|поведінк|користуванн)|у кілька кроків|в кілька кроків"
    r"|порад(?:а|и|у)|рекомендаці\w*|що робити",
    _I,
)
ADVICE_RE = re.compile(
    r"що таке|основні ознаки|ознаки:|пам['’ʼ]?ятайте|зберігайте|надсилайте цей|поділіться|подбайте|дотримуйтес"
    r"|перемістіть|викликайте|зверніться|не (?:використовуйте|залишайте|торкайтеся)|рекомендуємо|радимо",
    _I,
)
IMPERATIVE_RE = re.compile(
    r"^(?:не\s+)?[а-яіїєґ'’ʼ]+(?:йте|іть|іте|ите)\b",
    _I,
)
# Numbered steps: lines that START with "1 …" and "2 …" (not "1 901 пацієнт" inside a sentence).
STEP_RE = re.compile(r"^\s*1[.)]?\s+[^\d\s][^\n]{4,}\n[\s\S]*?^\s*2[.)]?\s+[^\d\s]", _I | re.M)
CONCRETE_EVENT_RE = re.compile(
    r"загин|загибл|поранен|постраждал(?:и|о|их)\b|травмован|пошкоджен|зруйнован|пожеж|займанн|влучан|приліт|прильот"
    r"|удар\w* по|атакован|обстріл|вибух|затриман|евакуйов|евакуюв|ухвали|зруйнув",
    _I,
)


# Planned-outage notice that carries no schedule (11.12.2026): «будуть знеструмлені населені
# пункти та вулиці громади (див. графік)» with the real schedule only in a picture / on a site.
OUTAGE_NOTICE_RE = re.compile(
    r"знеструмлен\w*|відключен\w*\s+(?:електро|світл)\w*|відключат\w*|без\s+електропостач\w*"
    r"|(?:відсутн|припин)\w*\s+електропостач\w*|електропостач\w*\s+(?:буде|будуть)|графік\w*\s+(?:погодинн|аварійн|відключен|стабілізаційн)\w*",
    _I,
)
PLANNED_OUTAGE_RE = re.compile(r"планов\w*|ремонтн\w*|див\.?\s*графік|графік\w*\s+(?:за\s+посиланням|у\s+(?:додатку|вкладенні)|на\s+(?:сайті|фото|зображенні))|за\s+посиланням|слідкуйте", _I)
SCHEDULE_DETAIL_RE = re.compile(r"\b\d{1,2}[:.]\d{2}\b|\b(?:з|до|о|об|між|з\s+\d{1,2}\s+до)\s+\d{1,2}\s*(?:год|:)|\b\d{1,2}\s*(?:год|годин)\b", _I)
STRIKE_RE = re.compile(r"загин|загибл|поранен|постраждал|пошкоджен|зруйнован|пожеж|влучан|приліт|обстріл|атак", _I)


def outage_notice_without_schedule(title: str, text: str) -> bool:
    """A planned power-outage notice with no hours / addresses in the text itself."""
    head = f"{title or ''}\n{' '.join((text or '').split())[:400]}"
    if not OUTAGE_NOTICE_RE.search(head):
        return False
    body = f"{title or ''}\n{text or ''}"
    if not PLANNED_OUTAGE_RE.search(body) or STRIKE_RE.search(body):
        return False
    if SCHEDULE_DETAIL_RE.search(body):
        return False
    return len([l for l in (text or "").split("\n") if l.strip()]) <= 6


# Job-vacancy posts (11.12.2026): «„Газмережі“ шукають слюсарів (частина ІІ)» — a nationwide list of
# vacancies by branch (Запорізька, Київська… Бровари, Бориспіль), with the Kharkiv branch only one
# section among many. The old recruiting rule only looked for «вакансія» in the first 300 chars.
JOB_TITLE_RE = re.compile(
    r"(?<!\w)шука\w*\s+(?:\w+\s+){0,2}(?:працівник|співробітник|фахівц|спеціаліст|слюсар|електр|вод[іі]я|воді\w*|"
    r"інженер|майстр|охорон\w*|прибиральн|медсест|лікар|вчител|виховат|бухгалтер|кухар|двірник|робітник|"
    r"оператор|слюсар|зварювальн|тракторист|механік|електрозварник|кадрів|команд)\w*"
    r"|запрошу\w*\s+(?:\w+\s+){0,3}(?:на\s+роботу|до\s+команди|до\s+своєї\s+команди)"
    r"|потрібн[іи]\s+(?:\w+\s+){0,2}(?:працівник|фахівц|спеціаліст|слюсар|вод[іі]\w*|робітник)\w*"
    r"|вакансі\w*|працевлаштуванн\w*|резюме\s+(?:надсилайте|надсилати)",
    _I,
)
JOB_BODY_RE = re.compile(
    r"вакансі\w*|(?<!\w)шука\w*\s+(?:\w+\s+){0,2}(?:працівник|слюсар|фахівц|спеціаліст)\w*|"
    r"запрошу\w*\s+(?:\w+\s+){0,3}на\s+роботу|резюме",
    _I,
)


def vacancy_reason(title: str, text: str) -> str:
    """'' to keep, else not_news:recruiting for job-vacancy posts."""
    title = title or ""
    body = text or ""
    if JOB_TITLE_RE.search(title):
        return "not_news:recruiting"
    # a vacancy list: the post talks about vacancies / job search and lists contacts
    if JOB_BODY_RE.search(body) and len(_PHONE_RE.findall(body)) >= 3 and not CONCRETE_EVENT_RE.search(title):
        return "not_news:recruiting"
    return ""


def _concrete_event(body: str) -> bool:
    return bool(CONCRETE_EVENT_RE.search(body))


# Routine office hours / reception schedules.
OFFICE_RE = re.compile(
    r"графік роботи|години прийому|прийом\w* (?:громадян|спеціаліст|лікар)|вестимуть прийом|ведуть прийом|прийомні дні"
    r"|режим роботи",
    _I,
)
# Concrete facts of an event / decision. Wider than INCIDENT_RE: outages, schedules, decisions.
EVENT_RE = re.compile(
    r"загин|загибл|поранен|постражда|травмован|пошкоджен|зруйнован|пожеж|займанн|влучан|приліт|прильот|удар\w* по"
    r"|атакован|атакував|обстріл|знеструмлен|без світла|без електро|відключен|припинен\w* (?:електро|водо|газо|рух)"
    r"|відсутн\w* (?:напруг|електро|водо|газо)|затриман|вибух|евакуйов|евакуюв|ухвали|ухвалил|прийня\w* рішенн"
    r"|рішенн\w* (?:сесі|ради|уряду|кабміну)|змін\w* (?:графік|маршрут|рух|розклад)|змінено|перекри\w*|аварі"
    r"|ремонтн\w* робот|знешкод|розмінуван|повідоми\w* про|за (?:інформацією|даними)",
    _I,
)
# Daily operational summaries about shelling must always stay.
OPSUMMARY_RE = re.compile(r"оперативн\w* (?:інформаці|зведенн|дані)", _I)

_URL_RE = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:gov\.ua|com\.ua|org\.ua|ua|com|org|net)\b\S*", _I)
_PHONE_RE = re.compile(r"(?:\+?\d[\d\s\-()]{6,}\d)")
_BULLET_RE = re.compile(r"^[\s\-–—•▪▫◦‣·*▪️●○◆◇▶►✓✔☑✅➤➢»🔸🔹🔺🔻⚡📌📍]+")
_SENT_END_RE = re.compile(r"[.!?…][\"»”)]?\s*$")
_DATE_RE = re.compile(
    r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b|\b\d{1,2}\s+(?:січня|лютого|березня|квітня|травня|червня|липня|серпня"
    r"|вересня|жовтня|листопада|грудня)\b|\b(?:сьогодні|завтра|вчора|цієї ночі|минулої доби)\b",
    _I,
)


def _lines(text: str) -> list[str]:
    out = []
    for l in (text or "").split("\n"):
        l = _BULLET_RE.sub("", " ".join(l.split())).strip()
        if l and re.search(r"\w", l):
            out.append(l)
    return out


def _is_sentence(line: str) -> bool:
    """A complete sentence: at least 6 words and ends with . ! ? …"""
    return len(line.split()) >= 6 and bool(_SENT_END_RE.search(line))


def _all_caps(s: str) -> bool:
    letters = [c for c in s if c.isalpha()]
    return len(letters) >= 8 and sum(c.isupper() for c in letters) / len(letters) >= 0.8


def visible_len(text: str, link_texts: list[str] | None = None) -> int:
    """Length of the visible text without URLs, phone numbers and (inline) link texts."""
    t = _URL_RE.sub(" ", text or "")
    t = _PHONE_RE.sub(" ", t)
    for lt in link_texts or []:
        lt = " ".join((lt or "").split())
        if len(lt) >= 3:
            t = t.replace(lt, " ", 1)
    return len(" ".join(t.split()))


# Trailing "follow us" footer of a post: «Офіційні новини Одеси / YouTube-канал / Офіційний сайт»,
# «Telegram Facebook Instagram Website». It says nothing about the post: it is cut off before
# the structure checks (a one-paragraph story plus three footer links is not a link menu).
FOOTER_LINE_RE = re.compile(
    r"^(?:(?:telegram|facebook|instagram|youtube|tiktok|website|viber|twitter|x)\b[\s|•·,/-]*)+$"
    r"|^(?:офіційн\w*\s+(?:сайт|новини|канал)|youtube[- ]канал|наш\w*\s+(?:сайт|канал|сторінк)|читайте\s+також)\b",
    _I,
)


def _strip_footer(lines: list[str], link_texts: list[str] | None):
    """Drop the trailing footer-link lines (only when a real paragraph precedes them)."""
    cut = len(lines)
    lt = {" ".join((t or "").split()).lower() for t in (link_texts or [])}
    while cut > 1 and (FOOTER_LINE_RE.search(lines[cut - 1]) or (lines[cut - 1].lower() in lt and len(lines[cut - 1].split()) <= 4 and cut > 2)):
        cut -= 1
    if cut == len(lines) or not any(len(l) >= 60 for l in lines[:cut]):
        return lines, link_texts
    kept_links = [t for t in (link_texts or []) if " ".join((t or "").split()) in lines[:cut] or not any(" ".join((t or "").split()).lower() == f.lower() for f in lines[cut:])]
    return lines[:cut], kept_links


def value_skip_reason(title: str, text: str, link_texts: list[str] | None = None,
                      n_buttons: int = 0) -> str:
    """'' to keep, else not_news:<rule>. Only called for posts the base rules keep."""
    lines = _lines(text)
    lines, link_texts = _strip_footer(lines, link_texts)
    if not lines:
        return ""
    body = " ".join(lines)
    if OPSUMMARY_RE.search(title) or OPSUMMARY_RE.search(lines[0]):
        return ""
    # Commemoration posts stored before a rule was widened (daily minute of silence, 09:00).
    # Only when the title is the commemoration or the whole post is short: a long report that
    # merely opens an event with a minute of silence stays.
    if COMMEMORATION_RE.search(title or "") or (len(body) < 600 and COMMEMORATION_RE.search(" ".join(body.split())[:300])):
        return "not_news:commemoration"
    n = len(lines)
    sentences = [l for l in lines if _is_sentence(l)]
    labels = [l for l in lines if len(l.split()) <= 6]
    label_share = len(labels) / n
    link_chars = sum(len(" ".join(t.split())) for t in (link_texts or []))
    link_share = link_chars / max(1, len(body))
    event_sentences = [l for l in sentences if EVENT_RE.search(l)]
    # Outage schedules and street lists are lists of labels under one intro line: an event
    # word anywhere in the post (outage, damage, repair works) keeps the post.
    event_anywhere = bool(EVENT_RE.search(body)) or bool(EVENT_RE.search(title))
    has_event = bool(event_sentences) or event_anywhere
    head = " ".join(lines[:3])

    # 1. Link menus / lists of short labels with no sentence about an event.
    if n >= 4 and label_share >= 0.6 and len(sentences) <= 1 and not event_anywhere:
        return "not_news:link_menu"
    if n >= 3 and (link_share >= 0.5 or n_buttons >= 2) and len(sentences) <= 1 and not event_anywhere:
        return "not_news:link_menu"
    # 2. All-caps title of a service / menu / reference post.
    if _all_caps(title) and REFERENCE_TITLE_RE.search(title) and not has_event:
        return "not_news:reference"
    # 3. Useful contacts, hotlines, directories.
    if REFERENCE_TITLE_RE.search(title) and not event_sentences and (label_share >= 0.4 or len(sentences) <= 2):
        return "not_news:reference"
    phones = len(_PHONE_RE.findall(body))
    if phones >= 3 and label_share >= 0.5 and not event_sentences:
        return "not_news:contacts"
    # 4. Subscribe / our resources.
    if PROMO_RE.search(body) and len(sentences) <= 2 and not event_sentences and visible_len(text, link_texts) < 600:
        return "not_news:selfpromo"
    # 5. Routine office hours without an event.
    if OFFICE_RE.search(head) and not event_sentences and not EVENT_RE.search(title):
        return "not_news:office_hours"
    # 5b. Planned outage notice without the schedule itself.
    if outage_notice_without_schedule(title, text):
        return "not_news:outage_no_schedule"
    # 5c. Job vacancies.
    vac = vacancy_reason(title, text)
    if vac:
        return vac
    # 6. Generic how-to / reminder without an event.
    if HOWTO_RE.search(title + " " + head) and not has_event:
        return "not_news:howto"
    # 7. A how-to title ("як розпізнати", "правильно користуєтеся", "у кілька кроків")
    #    with generic advice in the body (imperatives, "що таке", "основні ознаки",
    #    "поділіться / зберігайте") is a reminder even if it mentions outages or victims
    #    in general terms. A concrete event (casualties, damage, strikes, a dated decision
    #    with numbers) keeps the post.
    if HOWTO_TITLE_RE.search(title) and not _concrete_event(body):
        advice = sum(len(ADVICE_RE.findall(l)) for l in lines)
        imperatives = sum(1 for l in lines if IMPERATIVE_RE.search(l))
        if advice >= 1 or imperatives >= 2:
            return "not_news:howto"
    # 8. Step-by-step instructions (numbered steps) without an event.
    if STEP_RE.search(body) and not _concrete_event(body) and not OPSUMMARY_RE.search(body):
        return "not_news:howto"
    return ""


# ---------------------------------------------------------------------------
# DSNS daily summary stub: «Харківська область: оперативна інформація станом на 07:00 …» followed
# only by the count of call-outs («здійснили 22 оперативні виїзди: 10 – на ліквідацію пожеж …»)
# and «Детальніше на нашому сайті: <short link>». The details are on the DSNS site, which the
# media outlets rewrite, so the stub is not published and the fuller media story wins.
# A daily summary that also describes incidents (a fire in a named district, people rescued)
# is kept. Only the Kharkiv and Odesa primary feeds.
DSNS_STUB_REGIONS = {"kharkiv-primary", "odesa-primary", "dnipro-primary"}
DSNS_STUB_HEAD_RE = re.compile(
    r"^\s*(?:Харківська|Одеська|Дніпропетровська)\s+область\s*:\s*оперативна\s+інформація\s+станом\s+на", re.IGNORECASE
)
DSNS_STUB_DROP_RE = re.compile(
    r"^(?:детальніше\b|джерело\s*:|https?://|шановн\w*\b.*(?:тривог|укритт)|.*не\s+ігноруйте\s+сигнал)",
    re.IGNORECASE,
)
DSNS_STUB_TRIPS_RE = re.compile(r"виїзд", re.IGNORECASE)
DSNS_STUB_COUNT_LINE_RE = re.compile(r"^\d{1,3}\s*[–—-]\s*\S")
DSNS_STUB_DEMINE_RE = re.compile(r"піротехніч\w*.*(?:знешкодж|вилучен)", re.IGNORECASE)
# A named place or a concrete incident: the summary then has details and stays.
DSNS_STUB_DETAIL_RE = re.compile(
    r"\bрайон\w*|\bміст[оіа]\b|\bсел[оіа]\b|\bселищ\w*|\bсмт\b|\bвулиц\w*|\bвул\.|\bгромад\w*|"
    r"\bХарков[іа]\b|\bОдес[іа]\b|\bДніпр[іа]\b|\bКривому\s+Розі\b|\bНікопол\w*|\bПавлоград\w*|\bКам[’'ʼ]?янськ\w*|\bІзюм\w*|\bЛозов\w*|\bКуп[’'ʼ]?янськ\w*|"
    r"квартир\w*|будин\w*|гараж\w*|поверх\w*|врятува\w*|загин\w*|тіл[оа]\b|постраждал\w*|"
    r"евакуюва\w*|вивели|травмован\w*|поранен\w*|горіл\w*|палал\w*",
    re.IGNORECASE,
)


def dsns_stub_reason(title: str, text: str, region_id: str | None = None) -> str:
    """Return '' to keep, else 'not_news:dsns_stub' for a counts-only DSNS daily summary."""
    if region_id is None:
        from newsfeed.generic_topics import _region_id

        region_id = _region_id()
    if (region_id or "").lower() not in DSNS_STUB_REGIONS:
        return ""
    lines = _lines(text)
    head = (title or "").strip() or (lines[0] if lines else "")
    if not DSNS_STUB_HEAD_RE.search(head) and not (lines and DSNS_STUB_HEAD_RE.search(lines[0])):
        return ""
    body = []
    for l in lines:
        if DSNS_STUB_HEAD_RE.search(l) or DSNS_STUB_DROP_RE.search(l):
            continue
        l = re.sub(r"https?://\S+", "", l).strip()
        if l:
            body.append(l)
    if not body or not any(DSNS_STUB_TRIPS_RE.search(l) for l in body):
        return ""
    for l in body:
        if DSNS_STUB_DETAIL_RE.search(l):
            return ""
        if DSNS_STUB_TRIPS_RE.search(l) or DSNS_STUB_COUNT_LINE_RE.search(l) or DSNS_STUB_DEMINE_RE.search(l):
            continue
        return ""  # something else is told here: keep
    return "not_news:dsns_stub"


def primary_skip_reason(title: str, text: str, n_images: int = 0, require_re: str = "",
                        min_chars: int = MIN_TEXT_CHARS, link_texts: list[str] | None = None,
                        n_buttons: int = 0, require_region_places: bool = False) -> str:
    body = " ".join((text or "").split())
    head = body[:300]
    # National channel: keep only posts about the region. The region signal (a place from the
    # region's full place list, or `require_text_re`) must stand in the title / opening of the
    # post; a mention deeper in the body counts only when the lead names no other oblast / city
    # (an SBU story about Lviv with «уродженці Харківської області» is not Kharkiv news).
    if require_region_places or require_re:
        from newsfeed.region_scope import national_scope_ok

        if not national_scope_ok(title, text, require_re, require_region_places):
            return "off_region"
    if body:
        from newsfeed.region_scope import other_region_reason

        other = other_region_reason(title, text)
        if other:
            return other
    if not body:
        return "too_short:0"
    if GREETING_RE.search(head):
        # «51 житель Харківщини повернувся додому з полону … Вітаємо наших людей вдома!» is news.
        if not _CAPTIVITY_RETURN_RE.search(body[:400]):
            return "not_news:greeting"
    if COMMEMORATION_RE.search(head):
        return "not_news:commemoration"
    if SELFPROMO_RE.search(body):
        return "not_news:selfpromo"
    if RECRUITING_RE.search(head):
        return "not_news:recruiting"
    if ROUTINE_RE.search(head):
        return "not_news:routine"
    if len(body) < 400 and MOTIVATIONAL_RE.search(body):
        return "not_news:motivational"
    if len(body) < 350 and ALERT_RE.search(body) and not re.search(
        r"загин|поранен|постражда|травмован|пошкоджен|зруйнован|пожеж", body, _I
    ):
        return "not_news:alert"
    # Length thresholds count the visible text without URLs, phones and link texts.
    vis = visible_len(text, link_texts)
    if vis < min_chars and not (vis >= MIN_INCIDENT_CHARS and INCIDENT_RE.search(body)):
        return f"too_short:{vis}"
    return value_skip_reason(title, text, link_texts, n_buttons)


# ---------------------------------------------------------------------------
# Forwarded posts (middle rule, 10.12.2026).
# A forward is kept only when it mentions the region / a place of the region
# (the region's title-keyword list) OR carries an incident / local-service signal.
# Generic weather forecasts and national-leadership posts are dropped even when
# they name the region in passing.
# ---------------------------------------------------------------------------
FORWARD_SIGNAL_RE = re.compile(
    r"удар|атак|обстріл|пожеж|вибух|евакуац|відключен|аварійн|водопостач|підвіз\w* води"
    r"|ремонт\w* доріг|дорожн\w* робот|перекритт\w* руху|графік|затрим|підозр",
    _I,
)
FORWARD_WEATHER_RE = re.compile(
    r"прогноз\w* погоди|погод\w*\s+умов|метеорологічн|гідрометцентр",
    _I,
)
FORWARD_LEADERSHIP_RE = re.compile(
    r"провів\w*\s+(?:селектор|нараду|ставку)|поспілкувал\w*\s+з\s+медіа"
    r"|зверненн\w*\s+президента|зі\s+звернення\s+президента|^\s*наживо\.",
    _I,
)

_PLACES_CACHE: dict[str, object] = {}


def _forward_places():
    """Compiled place keywords of the active region (forward_places_files in config)."""
    import os

    key = os.environ.get("NEWSFEED_CONFIG", "")
    if key in _PLACES_CACHE:
        return _PLACES_CACHE[key]
    compiled = None
    try:
        from newsfeed.config import ROOT, load_config
        from newsfeed.keywords import compile_keywords, load_title_guards, load_title_keywords

        cfg = load_config()
        fp = cfg.get("forward_places") or {}
        kws: list[str] = []
        guards: list[str] = []
        for f in fp.get("keywords_files") or []:
            p = ROOT / f
            if p.is_file():
                kws.extend(load_title_keywords(p))
        for f in fp.get("guards_files") or []:
            p = ROOT / f
            if p.is_file():
                guards.extend(load_title_guards(p))
        if kws:
            compiled = compile_keywords(kws, guards)
    except Exception as exc:  # noqa: BLE001
        log.warning("forward place list unavailable: %s", exc)
    _PLACES_CACHE[key] = compiled
    return compiled


def mentions_region_place(text: str) -> bool:
    from newsfeed.keywords import apply_guards, normalize_match_text

    comp = _forward_places()
    if not comp:
        return False
    norm = normalize_match_text(text)
    norm, _ = apply_guards(norm, comp)
    return any(rx.search(norm) for _kw, rx in comp)


def forward_skip_reason(title: str, text: str) -> str:
    """'' to keep a forwarded post, else 'forward:<why>'."""
    head = " ".join(((title or "") + " " + (text or "")[:300]).split())
    if FORWARD_WEATHER_RE.search(head):
        return "forward:weather"
    if FORWARD_LEADERSHIP_RE.search(head):
        return "forward:leadership"
    full = f"{title or ''}\n{text or ''}"
    if mentions_region_place(full) or FORWARD_SIGNAL_RE.search(full):
        return ""
    return "forward:no_region_signal"


def status_for(reason: str) -> str:
    from newsfeed.exclusions import TOO_SHORT_STATUS

    return TOO_SHORT_STATUS if reason.startswith("too_short") else NOT_NEWS_STATUS


def output_freshness_reason(published_at, now, tz, max_age_minutes: int | None = None,
                            same_calendar_day: bool = False) -> str:
    """'' if a stored row may stay in the output feed, else the reason to leave it out.

    ``published_at`` is the stored original post time (naive UTC or ISO). A row with no
    parseable date is dropped when any strict rule is on. ``max_age_minutes`` drops posts
    older than that window; ``same_calendar_day`` drops posts not from today's calendar
    date in ``tz`` (Europe/Kiev).
    """
    from datetime import datetime, timedelta, timezone

    from newsfeed.dates import parse_datetime

    if not max_age_minutes and not same_calendar_day:
        return ""
    raw = published_at
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    else:
        raw = str(raw or "").strip()
        if not raw:
            return "no_date"
        dt = parse_datetime(raw.replace(" ", "T", 1) if " " in raw and "T" not in raw else raw, timezone.utc)
    if dt is None:
        return "no_date"
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if max_age_minutes and dt < now - timedelta(minutes=int(max_age_minutes)):
        return "too_old"
    if same_calendar_day and dt.astimezone(tz).date() != now.astimezone(tz).date():
        return "not_today"
    return ""


def backfill_primary_value(conn, rows) -> int:
    """Re-apply the primary-source news-value rules to stored feed candidates.

    Rows that the current rules reject become ``not_news`` (with the rule as
    ``skip_reason``) and leave the output feed. Returns how many rows changed.
    """
    from bs4 import BeautifulSoup

    from newsfeed.store import update_article

    changed = 0
    for r in rows:
        keys = r.keys()
        title = (r["title"] if "title" in keys else "") or ""
        text = (r["content_text"] if "content_text" in keys else "") or ""
        html = (r["content_html"] if "content_html" in keys else "") or ""
        link_texts: list[str] = []
        if html:
            soup = BeautifulSoup(html, "lxml")
            for a in soup.find_all("a"):
                t = " ".join(a.get_text(" ", strip=True).split())
                href = a.get("href") or ""
                # The "Джерело:" attribution line is ours, not part of the post.
                if t and not t.startswith("Telegram-канал") and "t.me/" not in href:
                    link_texts.append(t)
        reason = value_skip_reason(title, text, link_texts)
        if not reason:
            reason = kharkiv_routine_reason(title, text, feed_id=(r["feed_id"] if "feed_id" in keys else None))
        if not reason:
            # Stored rows too: utility billing / customer-service posts (khm_grmu/1867, 18.12.2026).
            reason = utility_billing_reason(title, text)
        if not reason:
            # Stored rows too: generic national PSAs without a local signal (16.12.2026).
            reason = generic_psa_reason(title, text)
        if not reason:
            continue
        update_article(conn, int(r["id"]), {"extraction_status": NOT_NEWS_STATUS, "skip_reason": reason})
        changed += 1
        log.info("primary value re-check: %s left out: %s", reason, title[:80])
    if changed:
        conn.commit()
    return changed


# ---------------------------------------------------------------------------
# Kharkiv primary: trim routine official posts (15.12.2026).
# Since the Telegram primary feed started (10.12) it published 35-72 posts a day, many of
# them templated official posts: morning "Оперативна інформація" recaps of РВА / DSNS,
# greetings, awards, protocol meetings and visits, event announcements, safety tips,
# municipal PR features and police "good deed" stories. Only the Kharkiv primary feed.
# Kept: attacks and their consequences, fires / rescues, evacuation, emergency outages,
# water / heat / gas / transport notices, decisions and sessions of councils, crime news.
# ---------------------------------------------------------------------------
KH_ROUTINE_REGIONS = {"kharkiv-primary", "dnipro-primary"}  # Dnipro primary added 16.12.2026

_KH_DAILY_RE = re.compile(
    r"оперативн\w*\s+(?:інформаці|зведенн|дані)|(?:протягом|за)\s+минул\w+\s+доб\w*"
    r"|ситуація\s+в\s+.{0,60}?станом\s+на",
    _I,
)
# Governor's morning strike summary (22.12.2026). t.me/synegubov/28845 «Протягом минулої доби
# ворожих ударів зазнали 9 населених пунктів Харківської області» (with photos; reposted by the
# district / community channels) is the region's daily report of overnight strikes, casualties and
# damage that media (Dumka 08:31) publish as news. It is NOT a routine district / DSNS «Оперативна
# інформація» bulletin, so in the Kharkiv primary feed it is kept (one copy per day: same-day
# reposts are title duplicates). District «Оперативна інформація … станом на» and DSNS summaries
# stay dropped.
_KH_GOVERNOR_DAILY_STRIKES_RE = re.compile(
    r"^\W*(?:протягом|упродовж|за)\s+минул\w+\s+доб\w*\s+ворож\w*\s+удар\w*\s+зазнал",
    _I,
)


def is_kh_governor_daily_strikes(title: str) -> bool:
    return bool(_KH_GOVERNOR_DAILY_STRIKES_RE.search(" ".join((title or "").split())))



# District / community bulletins that report a death (22.12.2026). t.me/kupyansk_rva/51543
# «Оперативна інформація по Куп'янському району станом на 10:00 22 грудня 2026 року» (11:39 Kyiv)
# reported that a civilian man was killed by an FPV drone near Hrushivka, but was dropped as
# not_news:kh_daily_recap; Dumka published the story at 12:28 from the same RVA. The same happened
# with t.me/izyumrda/62844 (21.12, Buhaivka) and t.me/borova_gromada/16697 (21.12, Havrylivka).
# In kharkiv-primary such a district / community bulletin («Оперативна інформація по … району»,
# «Ситуація в … громаді станом на») is kept when its body reports a person killed by an attack.
# Bulletins without deaths, DSNS oblast summaries and front-line daily reports stay dropped.
_KH_DISTRICT_BULLETIN_RE = re.compile(
    r"^\W*(?:оперативн\w*\s+(?:інформаці|зведенн)\w*\s+(?:по|у|в|щодо)\s+.{0,60}?(?:район|громад)"
    r"|ситуація\s+в\s+.{0,60}?(?:район|громад)\w*\s+станом\s+на)",
    _I,
)
_KH_KILLED_RE = re.compile(
    r"\bзагин(?:ув|ула|ули|уло)\b|\bзагибл(?:ий|а|ого|ої)\b|\bпогиб\w*|(?:виявил|знайшл)\w*\s+тіл\w*\s+"
    r"(?:\S+\s+){0,3}?(?:цивільн|чоловік|жінк|людин|місцев|мешкан)",
    _I,
)
_KH_NOT_KILLED_RE = re.compile(
    r"(?:ніхто|ніхто\s+з\s+\S+)\s+не\s+(?:загин|постражд)|без\s+загибл\w*|немає\s+загибл\w*", _I)
_KH_ATTACK_WORD_RE = re.compile(
    r"обстріл|атак|дрон|бпла|безпілот|fpv|фпв|удар|влучан|приліт|прильот|\bкаб\w*|ракет|ворож|російськ|окупант",
    _I,
)


def is_kh_district_bulletin_with_death(title: str, text: str) -> bool:
    """A district / community «Оперативна інформація» / «Ситуація в … станом на» bulletin whose
    body reports a person killed (by an enemy attack)."""
    t = " ".join((title or "").split())
    if not _KH_DISTRICT_BULLETIN_RE.search(t):
        return False
    body = " ".join((text or "").split())
    for m in _KH_KILLED_RE.finditer(body):
        window = body[max(0, m.start() - 160): m.end() + 160]
        if _KH_NOT_KILLED_RE.search(window):
            continue
        if _KH_ATTACK_WORD_RE.search(window):
            return True
    return False


_KH_GPV_RE = re.compile(r"\bгпв\b|графік\w*\s+погодинн\w*\s+відключен|погодинн\w*\s+відключен|орієнтовні\s+години\s+відсутності", _I)
_KH_WEEKLY_ATTACK_RE = re.compile(
    r"(?:минул\w+\s+тиж(?:день|ня)|(?:протягом|упродовж|за)\s+тижн\w*).{0,80}(?:атак|обстріл|удар)"
    r"|(?:атак|обстріл|удар)\w*.{0,60}(?:минул\w+\s+тиж|за\s+тиждень)",
    _I,
)
_KH_INCIDENT_RE = re.compile(
    r"загин|загибл|поранен\w|травмован|пошкоджен|зруйнован|влучан|приліт|прильот"
    r"|ворог\w*\s+(?:\S+\s+){0,3}?(?:завдав|атакував|обстріляв|ударив)|ворож\w*\s+(?:удар|атак|обстріл|дрон|бпла)"
    r"|удар\w*\s+(?:по|із|з\s)|атак\w*\s+(?:по|на)\s|обстріл\w*\s+(?:по|міста|громад)|внаслідок\s+(?:ворож|обстріл|атак|удар|російськ)"
    r"|пожеж|займанн|евакуюв|евакуйов|евакуац|розмінув|знешкод|вибухонебезпечн",
    _I,
)
_KH_CRIME_RE = re.compile(
    r"підозр|затрим\w*\s+(?:чоловік|жінк|особ|зловмис)|затриман|вбивств|вбив|убив|суд(?:итимуть|итиме)|засудж|вирок"
    r"|шахрай|крадіж|викрал|пограбув|розбій|наркот|конопл|хабар|збро[яїєю]|гранат|боєприпас\w*\s+вилуч|вилучил"
    r"|насильств|ДТП|зникл\w*\s+(?:дит|хлоп|дівч|підліт|неповноліт)|розшук|труп|тіло|смерт\w*\s+(?:людин|чоловік|жінк)",
    _I,
)
_KH_SERVICE_RE = re.compile(
    r"водопостач|водопров|водовідвед|каналізац|опаленн|теплопостач|котел|котельн|газопостач|газопровід|без\s+газ"
    r"|електропостач|електроенерг|світл\w*\s+не\s+буде|без\s+світла|знеструмл|відключенн\w*\s+(?:електро|світл)"
    r"|аварійн\w*\s+(?:ситуац|відключ|ремонт)|маршрут|рух\s+(?:транспорт|громадськ)|перекри\w*\s+рух|курсуватим"
    r"|змін\w*\s+(?:графік|розклад)\w*\s+руху",
    _I,
)
_KH_DECISION_RE = re.compile(
    r"сесі[яї]\w*\s+.{0,40}рад|ухвалил|прийнял\w*\s+рішенн|рішення\s+(?:уряду|кабміну|рнбо)|затверд\w*\s+(?:механізм|порядок|програм)"
    r"|компенсац|виплат|допомог\w*\s+(?:впо|переселенц)|тариф|бюджет|комендантськ",
    _I,
)
_KH_POLICE_RE = re.compile(r"поліц|поліцейськ|патрульн|правоохорон", _I)
_KH_POLICE_PR_RE = re.compile(
    r"допомог|надав\w*\s+допомогу|надали\s+допомогу|врятува|поверну\w*\s+(?:дит|загублен|власник|господар)|знайшл"
    r"|привіта|подякува|профілактичн|рейд|бесід|лекці|заняття|урок|каністерап|кінолог|акці[яїю]\s*«|застеріга"
    r"|заклика|вдосконалюють\s+навички|вчилися|тренінг|долучил|навчанн|стало\s+зле|відзначи",
    _I,
)
_KH_CAMPAIGN_RE = re.compile(r"\d+\s+днів\s+проти|проти\s+насильства|акці[яїю]\s*«|тренінг|флешмоб", _I)
_KH_TIP_RE = re.compile(
    r"кожен\s+перехід|може\s+бути\s+небезпечн|готуємося\s+до\s+свят|якщо\s+у\s+вашій\s+оселі\s+зникла|порад|нагадуємо|пам['’ʼ]?ятк", _I)
_KH_SOFT_FEATURE_RE = re.compile(
    r"харківміськліфт|застряганн\w*\s+пасажир|зі\s+збірною|має\s+особливу\s+магію|карпат|провели\s+громадські\s+слухання"
    r"|хочеш\s+побачити|звістки\s+з\s+передової|про\s+життя\s+громади|заради\s+майбутнього\s+дітей|опікуватися\s+дітьми"
    r"|відпрацьовувалися\s+дії|правила\s+продажу|аварійні\s+бригади|комунальні\s+служби\s+працюють|комунальник", _I)
_KH_DROP_RULES: list[tuple[str, re.Pattern]] = [
    ("greeting", re.compile(
        r"привіта|вітаємо|вітаю|поздоров|з\s+днем|із\s+днем|(?:^|\d\s)(?:грудня|листопада|січня)?\s*[—–-]\s*(?:міжнародний\s+|всесвітній\s+)?день\s"
        r"|день\s+(?:збройних|сухопутних|благодійн|прав\s+тварин|працівник|судової|місцевого)|відзнача\w*\s+(?:день|своє)|ювілей"
        r"|сухопутні\s+війська\s+[—–-]|шановні\s+(?:працівник|військовослужбов|ліквідатор|захисник|воїн)", _I)),
    ("memory", re.compile(
        r"попрощалас|простилас|вшанув|пам['’ʼ]?ят[ьі]|пам['’ʼ]?ятаємо|скорбот|втрат[аи]\s+для|перестало\s+битися|роковини"
        r"|чорнобил|ліквідатор|навіки|герої\s+живуть|в\s+останню\s+путь", _I)),
    ("award", re.compile(
        r"відзначи|відзнак|нагород|почесн\w*\s+(?:званн|грамот)|присвої\w*\s+.{0,40}званн|подякува|подяк|вдячн|пишаюся", _I)),
    ("protocol", re.compile(
        r"зустрі|відвіда|візит|форум|взя(?:в|ла|ли)\s+участь|долучил|асоціаці\w*\s+прифронтових|провів|провели|провела"
        r"|відбул\w*ся\s+(?:засіданн|зустріч|нарад)|засіданн\w*\s+(?:робочої|комісі|ради\s+оборони|викон)|нарад[аіу]\b"
        r"|обговорил|обговоренн|підбили\s+підсумки|підбила\s+підсумки|робоч\w*\s+поїздк|обмін\w*\s+досвідом|обмінюється\s+досвідом"
        r"|тренінг|навчанн|учили|вчилися|вдосконалюють\s+навички|семінар|конференц|підсумковий\s+захід|брифінг"
        r"|стратегі\w*\s+майбутнього|молодіжна\s+рада|засідання\s+виконавчого", _I)),
    ("event", re.compile(
        r"запрошу|оголошуємо\s+(?:конкурс|набір)|конкурс|олімпіад|змаганн|матч|ліг[аи]\b|суперліг|турнір|свято|святков"
        r"|миколай|ялинк|новорічн\w*\s+(?:декорац|подарунк)|різдвяно-новорічн|подарунк|тизер|документальн\w*\s+фільм"
        r"|карпатськ\w*\s+змін|відпочива|екскурс|благодійн\w*\s+акці|збір\s+на|опитуванн|ваша\s+думка|громадськ\w*\s+обговоренн"
        r"|день\s+відкритих\s+дверей|арена\s+сили|майстер-клас", _I)),
    ("safety_tips", re.compile(
        r"небезпек|обережн|правил\w*\s+безпек|пам['’ʼ]?ятк|як\s+(?:отримати|діяти|захистити|поводити)|чи\s+можна|порад"
        r"|нагадуємо|застеріга|готуємося|^\s*а\s+ви\s|попередження\s+про\s+небезпечні|чутлива\s+комунікація|зарядна\s+станція"
        r"|піротехнік|тривога\s+[—–-]\s+не\s+формальність|зупинись|зимові\s+прогулянки|плануєте", _I)),
    ("appeal", re.compile(
        r"^\s*шановн|зверненн\w*\s+.{0,40}з\s+нагоди|з\s+нагоди|звертаюся|^\s*до\s+уваги|втратили\s+житло|проханням", _I)),
    ("feature", re.compile(
        r"комунальник|сніг|ожеледиц|зеленбуд|шляха?рембуд|зимов\w*\s+утриманн|розчищенн|ліфт|терцентр|соціальн\w*\s+послуг"
        r"|гуманітарн|благодійн|волонтер|продуктові\s+набори|видач\w*\s+набор|психолог|стійкост|\bспорт|гирьов|поза\s+професією"
        r"|культур|діт(?:и|ей)\s+з\s+харківщини|народилося|народжувал|лідер|цифров|харківміськліфт|декорац|хаб\s+єдності"
        r"|вони\s+їдуть|урн|майданчик|гарний\s+настрій|красиво|комп['’ʼ]?ютер\s+з\s+0|екранного\s+доступу|прогулянку"
        r"|наукові\s+дослідження|оптика|сімейні\s+лікарі|оплата\s+за\s+розподіл|рахунок\s+за\s+розподіл|реєстру\s+територіальної"
        r"|працює\s+сайт|консультації\s+для\s+підприємців|власників\s+великої\s+рогатої|аграрі|щен\s+проти\s+сказу|щеплення"
        r"|на\s+варті\s+тепла|енергетичну\s+незалежність|повернення\s+до\s+цивільного\s+життя|дрон\s*-\s*це|платформа"
        r"|учасниці\s+заходу|є\s+біль|цивільного\s+життя|стабільна\s+робота|справедливість,\s+повага|вебінар|дотаці", _I)),
]


# Medical procedures (21.12.2026). t.me/synegubov/28825 «В Обласній клінічній лікарні провели
# важливу й складну операцію…» (organ retrieval for transplantation at Kharkiv Regional Clinical
# Hospital, ~40 medics) was dropped as not_news:kh_protocol only because the protocol rule lists
# «провели» (intended for «провели нараду / зустріч / засідання»). A headline whose only protocol
# word is «провів / провела / провели / проведено» and that names a medical procedure (операція in
# a hospital / by surgeons / medics, transplantation, organ retrieval) is real local news: keep.
# Visits, meetings and briefings about hospitals («відвідав обласні лікарні») still match their
# own protocol words and stay dropped.
_KH_CONDUCTED_RE = re.compile(r"пров(?:ів|ела|ели|едено)", _I)
_KH_MEDICAL_PROCEDURE_RE = re.compile(
    r"трансплант\w*|пересадк\w*\s+(?:\w+\s+){0,2}?(?:орган|серц|нирк|печінк|леген)|забір\w*\s+(?:\w+\s+){0,2}?(?:орган|анатомічн)"
    r"|(?:лікарн|кліні[кцч]|госпітал|пологов|медзаклад|медцентр|кардіоцентр|онкоцентр|нейрохірург|хірург|кардіохірург|медик|лікар)\w*"
    r"(?:\s+\S+){0,8}?\s+операці(?:я|ї|ю|єю|й)\b"
    r"|операці(?:я|ї|ю|єю|й)\b(?:\s+\S+){0,8}?\s+(?:лікарн|кліні[кцч]|госпітал|пологов|медзаклад|медцентр|нейрохірург|хірург|кардіохірург|медик|лікар)\w*",
    _I,
)


_DP_CALENDAR_RE = re.compile(
    r"^\s*(?:що|які\s+свята)\s+(?:відзнача\w*|святку\w*)|^\s*(?:цей|сьогоднішній)\s+день\s+в\s+історії"
    r"|^\s*(?:народний|церковний)\s+календар|\bвідзнача\w*\s+(?:в|у)\s+україні\s+та\s+світі"
    r"|^\s*\d{1,2}\s+\w+\s+(?:відзнача\w*|святку\w*)|відзнача\w*\s+(?:щороку|щороку\s+)?\d{1,2}\s+\w+",
    _I,
)
_DP_INFORM_RE = re.compile(r"\bінформу(?:є|ють)\s*[.!]?\s*$", _I)
_DP_EMERG_NOTICE_RE = re.compile(
    r"атак|обстріл|удар|вибух|пожеж|евакуац|тривог|без\s+(?:води|світла|газу|тепла)|відключ|припинен|перекри", _I)


def is_emergency_notice(text: str) -> bool:
    return bool(_DP_EMERG_NOTICE_RE.search(text or ""))


def _kh_medical_procedure_only_conducted(title: str) -> bool:
    """True when every protocol-rule hit in the headline is «провів/провела/провели/проведено»
    and the headline names a medical procedure (synegubov/28825, 21.12.2026)."""
    rx = dict(_KH_DROP_RULES)["protocol"]
    hits = [m.group(0) for m in rx.finditer(title or "")]
    if not hits or not all(_KH_CONDUCTED_RE.fullmatch(h.strip()) for h in hits):
        return False
    return bool(_KH_MEDICAL_PROCEDURE_RE.search(title or ""))


# Official leadership appointments (22.12.2026). t.me/synegubov/28858 (also reposted by
# t.me/bogodukhiv_rda/37709) «Представив виконувача обов’язків ректора Харківської державної
# академії фізичної культури» and t.me/kharkivoda/33995 «Олег Синєгубов представив виконувача
# обов’язків ректора …» are personnel news, but the feature rule lists «культур», which matched
# the academy name «фізичної культури» -> not_news:kh_feature. A headline that presents /
# appoints / names an acting or new head of an institution, enterprise, department etc.
# (представили / призначили в.о. ректора, нового директора, керівника, начальника, голову …;
# «очолив … академію»; «призначено на посаду») is not dropped by the feature rule (title rule
# or soft feature words in the lead). Greeting / award / protocol / event rules still apply.
_KH_LEADER_ROLE = (
    r"(?:ректор|директор|керівник|начальник|голов(?:а|и|у|ою)|очільник|командувач|керуюч\w*|"
    r"завідувач|головн\w*\s+лікар|прокурор)\w*"
)
_KH_APPOINT_VERB = (
    r"(?:представ(?:ив|ила|или|лено)|признач(?:ив|ила|или|ено|ений|ена|ені|ення|енні))"
)
_KH_ACTING_OR_NEW = (
    r"(?:(?:в\.\s?о\.?|т\.\s?в\.\s?о\.?)\s+|виконувач\w*\s+обов['’ʼ\x60]?язк\w*\s+|"
    r"тимчасов\w*\s+виконувач\w*\s+обов['’ʼ\x60]?язк\w*\s+|нов(?:ий|ого|ому|им|а|у|ою)\s+)"
)
_KH_APPOINTMENT_RE = re.compile(
    # «Представив виконувача обов’язків ректора», «призначили нового директора», «призначено начальника»
    _KH_APPOINT_VERB + r"(?:\s+\S+){0,6}?\s+(?:" + _KH_ACTING_OR_NEW + r")?" + _KH_LEADER_ROLE
    # «призначено на посаду …»
    + r"|признач\w*\s+(?:\S+\s+){0,3}?на\s+посад\w*"
    # «очолив Харківську державну академію …»
    + r"|\bочол(?:ив|ила|ить|ює)\s+(?:\S+\s+){0,4}?(?:академі|університет|інститут|коледж|лікарн|департамент|"
    r"управлінн|адміністраці|підприємств|заклад|установ|служб|поліці|громад)\w*"
    # «Новий директор …» / «В.о. ректора …» as the headline subject
    + r"|^\W*" + _KH_ACTING_OR_NEW + _KH_LEADER_ROLE,
    _I,
)


def is_kh_leadership_appointment(title: str) -> bool:
    return bool(_KH_APPOINTMENT_RE.search(" ".join((title or "").split())))


# City culture / holiday events of the Kharkiv city council channel @citykharkivua
# (31.12.2026). Real public events - performances, concerts at named venues (metro stations,
# theatres), the holiday locations / ice town in Shevchenko Garden - were dropped as
# not_news:kh_event / kh_feature / kh_protocol because those rules list «святков», «культур»,
# «відвідав». Only these are kept; ceremonies, greetings, gift handouts, school / social-centre
# events and officials' visits or meetings stay dropped.
CITY_CULTURE_FEED_IDS = {"tg-cityrada"}
_CC_EVENT_RE = re.compile(
    r"концерт|вистав|прем'єр|прем’єр|перформанс|фестивал|святков\w*\s+локаці|новорічн\w*\s+локаці"
    r"|різдвян\w*\s+локаці|крижан\w*\s+(?:палац|містечк)|льодов\w*\s+містечк|святков\w*\s+містечк"
    r"|ковзанк|інсталяці",
    _I,
)
_CC_VENUE_RE = re.compile(
    r"ст\.\s*м\.?\s*«|станці\w*\s+(?:метро|м\.)|метрополітен|\bметро\b|театр|філармон|оперн|опера\s+та\s+балет"
    r"|палац\w*\s+культур|будин\w*\s+культур|сад\w*\s+(?:ім\.\s*|імені\s+)?шевченка|парк\w*\s+горького"
    r"|центральн\w*\s+парк|лопанськ\w*\s+набережн|площ\w*\s+конституці|пл\.\s*конституці|майдан\w*\s+свобод"
    r"|сквер|набережн|галере|музей|цир[ку]|планетар|ляльок",
    _I,
)
_CC_NOT_RE = re.compile(
    r"діт|учн|вихованц|школяр|дошкільн|садочк|дитяч\w*\s+сад|терцентр|соціальн\w*\s+послуг|денного\s+перебування"
    r"|гуртожит|переміщен|подарунк|привіта|вітаємо|поздоров|нагород|відзначи|церемоні|поклада|вшанув|пам'ят"
    r"|зустріч\w*\s+з|провів|провела|нарад|засіданн|візит|делегац|конкурс|запрош|майстер-клас"
    r"|працівник\w*\s+(?:скп|кп)|комунальник",
    _I,
)


def is_city_culture_event(title: str, text: str = "", feed_id: str | None = None) -> bool:
    "Public city culture / holiday event posted by @citykharkivua (tg-cityrada)."
    if feed_id is None or str(feed_id) not in CITY_CULTURE_FEED_IDS:
        return False
    t = " ".join((title or "").split())
    lead = " ".join((text or "").split())[:400]
    if not t or _CC_NOT_RE.search(t):
        return False
    if not _CC_EVENT_RE.search(t):
        return False
    return bool(_CC_VENUE_RE.search(t) or _CC_VENUE_RE.search(lead)
                or re.search(r"святков\w*\s+локаці|крижан\w*\s+палац|містечк", t, _I))



def kharkiv_routine_reason(title: str, text: str, region_id: str | None = None,
                           feed_id: str | None = None) -> str:
    """'' to keep, else 'not_news:kh_<rule>' for routine official posts of the Kharkiv primary feed."""
    if region_id is None:
        from newsfeed.generic_topics import _region_id

        region_id = _region_id()
    if (region_id or "").lower() not in KH_ROUTINE_REGIONS:
        return ""
    t = " ".join((title or "").split())
    body = " ".join((text or "").split())
    if not t:
        t = body[:160]
    lead = body[:300]
    # Routine morning recaps (РВА / DSNS «Оперативна інформація», «протягом минулої доби»).
    if _KH_DAILY_RE.search(t) or (not title and _KH_DAILY_RE.search(body[:120])):
        if not ((region_id or "").lower() == "kharkiv-primary" and (
                is_kh_governor_daily_strikes(t) or is_kh_district_bulletin_with_death(t, body))):
            return "not_news:kh_daily_recap"
    # Weekly summaries of attacks (OVA / mayor) are real news: keep.
    if _KH_WEEKLY_ATTACK_RE.search(t):
        return ""
    if (region_id or "").lower() == "dnipro-primary":
        if _DP_CALENDAR_RE.search(t):
            return "not_news:dp_calendar"
        if _DP_INFORM_RE.search(t) and not (
            _KH_INCIDENT_RE.search(t) or _KH_CRIME_RE.search(t) or _KH_SERVICE_RE.search(t + " " + lead)
            or _KH_DECISION_RE.search(t) or is_emergency_notice(t + " " + lead)
        ):
            return "not_news:dp_inform_notice"
    crime = bool(_KH_CRIME_RE.search(t))
    # Routine ГПВ timetables (Oblenergo and community reposts) stay dropped.
    if _KH_GPV_RE.search(t + " " + lead) and not re.search(r"аварійн|гав|сгав|екстрен", t, _I):
        return "not_news:kh_gpv"
    # Police / officials PR "good deed" stories and prevention events.
    if _KH_POLICE_RE.search(t) and _KH_POLICE_PR_RE.search(t) and not crime:
        return "not_news:kh_police_pr"
    incident = bool(_KH_INCIDENT_RE.search(t))
    service = bool(_KH_SERVICE_RE.search(t) or (_KH_SERVICE_RE.search(lead) and re.search(
        r"аварі|тимчасов|не\s+(?:буде|здійсню)|припинен|відключ|відсутн|змін", t + " " + lead, _I)))
    decision = bool(_KH_DECISION_RE.search(t))
    for name, rx in _KH_DROP_RULES:
        if not rx.search(t):
            continue
        # Memory / greeting / award posts win over an incident word («солдат … який загинув»).
        if name in ("greeting", "memory", "award"):
            if service and name == "greeting":
                continue
            return f"not_news:kh_{name}"
        if incident or decision or (crime and not _KH_CAMPAIGN_RE.search(t)):
            return ""
        if service and name in ("appeal", "safety_tips", "feature", "event"):
            return ""
        # Official leadership appointments are news (synegubov/28858, 22.12.2026).
        if name == "feature" and is_kh_leadership_appointment(t):
            continue
        if name == "protocol" and _kh_medical_procedure_only_conducted(t):
            continue
        # Metro stoppage announced as «Шановні пасажири! … рух поїздів … зупинено» (31.12.2026).
        if name == "appeal" and (region_id or "").lower() == "kharkiv-primary":
            from newsfeed.min_length import is_metro_service_notice

            if is_metro_service_notice(t, body):
                continue
        if name in ("appeal", "event", "feature", "protocol") and (region_id or "").lower() == "kharkiv-primary" \
                and is_city_culture_event(t, body, feed_id):
            continue
        return f"not_news:kh_{name}"
    if _KH_CAMPAIGN_RE.search(t) and not _KH_INCIDENT_RE.search(t):
        return "not_news:kh_protocol"
    if _KH_TIP_RE.search(t) and not crime:
        return "not_news:kh_safety_tips"
    if (_KH_SOFT_FEATURE_RE.search(t + " " + lead[:160]) and not crime and not _KH_INCIDENT_RE.search(t)
            and not is_kh_leadership_appointment(t)):
        return "not_news:kh_feature"
    return ""



# Utility customer-service posts (18.12.2026).
# t.me/khm_grmu/1867 «У новий рік без боргів: подбайте про оплату розподілу газу вже сьогодні!» is a
# billing reminder of the Kharkiv city gas distribution company («Газмережі»): pay for gas
# distribution by the 20th, how to pay (КУБ app, personal cabinet). The same class: bills /
# receipts online (khgas_naftogaz/2174, khm_grmu/1866), payment methods (khgas_naftogaz/2189),
# meter readings (khm_grmu/1843, 1854), personal cabinet how-tos. The routine rule only knew
# the wording «оплата за розподіл», so other wordings («оплату розподілу», «рахунок за розподіл»,
# «квитанція за розподіл») passed. Dropped in the Kharkiv / Odesa / Dnipro primary feeds as
# not_news:utility_billing; incidents, outages, repairs, tariff changes, subsidies and debt
# cut-offs are kept.
UTILITY_BILLING_REGIONS = {"kharkiv-primary", "odesa-primary", "dnipro-primary"}

_UB_SERVICE_RE = re.compile(
    r"розподіл\w*\s+(?:природного\s+)?газу"
    r"|(?:оплат|сплат|рахунк|квитанц|платіжк)\w*\s+за\s+(?:розподіл|доставк|постачанн)\w*\s+(?:природного\s+)?газу"
    r"|показанн\w*\s+(?:\w+\s+){0,2}?(?:газов\w*\s+)?лічильник\w*|лічильник\w*\s+(?:\w+\s+){0,2}?показанн"
    r"|(?:особист\w*|особов\w*)\s+кабінет\w*\s+(?:«|\")?(?:газмереж|нафтогаз|облгаз|водоканал|обленерго|оператор\w*\s+грм)"
    r"|(?:застосун\w*|додат\w*|мобільн\w*\s+додат\w*)\s+(?:«|\")?куб\b",
    _I,
)
_UB_BILLING_RE = re.compile(
    r"оплат|сплат|сплач|платіж|платіжк|квитанц|рахун(?:ок|к)|борг|заборгован|показанн"
    r"|особист\w*\s+кабінет|особов\w*\s+кабінет|застосун\w*\s+(?:«|\")?куб",
    _I,
)
_UB_KEEP_RE = re.compile(
    r"обстріл|удар\w*\s+(?:по|рф|росі)|атак|влучан|пошкоджен|зруйнован|аварі|витік|вибух|пожеж|поранен|загин"
    r"|без\s+(?:газу|води|світла|тепла)|не\s+буде\s+(?:газу|води|світла)|припинен\w*\s+(?:газо|водо|електро|тепло)"
    r"|відключ\w*\s+(?:\w+\s+){0,2}?(?:боржник|абонент|споживач)|обмежу\w*\s+наданн|припиня\w*\s+наданн"
    r"|відремонт|ремонт\w*\s+(?:\w+\s+){0,2}?газопров|віднов\w*\s+(?:\w+\s+){0,2}?газопостач"
    r"|тариф|подорожч|здоровч|зрост\w*\s+(?:\w+\s+){0,2}?(?:цін|вартіст)|цін\w*\s+на\s+(?:газ|розподіл)"
    r"|субсид|пільг|допомог\w*\s+(?:\w+\s+){0,3}?оплат|компенсац|перерах|змін\w*\s+(?:\w+\s+){0,2}?платіжк"
    r"|млрд|млн\s+грн",
    _I,
)


def utility_billing_reason(title: str, text: str, region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:utility_billing' for a utility billing / customer-service post."""
    if region_id is None:
        from newsfeed.generic_topics import _region_id

        region_id = _region_id()
    if (region_id or "").lower() not in UTILITY_BILLING_REGIONS:
        return ""
    t = " ".join((title or "").split())
    body = " ".join((text or "").split())
    if not t:
        t = body[:160]
    if not t:
        return ""
    head = t + " " + body[:400]
    if not (_UB_SERVICE_RE.search(head) and _UB_BILLING_RE.search(t)):
        return ""
    if _UB_KEEP_RE.search(head):
        return ""
    return "not_news:utility_billing"


# ---------------------------------------------------------------------------
# Generic national PSAs in the official-channel feeds (16.12.2026).
# t.me/izyumrda/62504 «Тонкий лід — не місце для розваг!» is a national DSNS ice-safety
# poster copied by the Izium district administration without Telegram's "forwarded from"
# marker, so the forward rule (forward:no_region_signal) never saw it; the identical forward
# t.me/izyum_official/51008 was dropped. A post of the Kharkiv / Odesa / Dnipro primary feeds
# is dropped as not_news:generic_psa when it carries no local signal anywhere in the text
# (a place / institution / demonym of the region, a local official, a local community) and is
# generic advice / awareness material. Incidents, crime reports and service notices are never
# dropped.
# ---------------------------------------------------------------------------
GENERIC_PSA_REGIONS = {"kharkiv-primary", "odesa-primary", "dnipro-primary"}

_PSA_MARKER_RE = re.compile(
    r"дснс\s+україни\s+(?:розповіда|нагаду|радить|заклика|поясню|рекоменду|попереджа)\w*"
    r"|за\s+матеріалами\s+(?:дснс|мвс|нацполіц|міністерств)\w*"
    r"|поясніть\s+дітям|проговор\w*\s+з\s+дітьми|обговоріть\s+(?:\w+\s+){0,2}з\s+дітьми|нагадайте\s+(?:їм|дітям)"
    r"|пам[!'’ʼ]?ятайте|пам['’ʼ]?ятка\b"
    r"|bezpeka\.dsns\.gov\.ua|простір\s+безпеки\s+для\s+дітей|національн\w*\s+(?:веб)?платформ\w*"
    r"|не\s+місце\s+для\s+(?:розваг|ігор|прогулянок)"
    r"|як\s+(?:діяти|поводитис|правильно)\w*|що\s+робити,?\s+(?:якщо|коли|після)"
    r"|правил\w*\s+(?:\w+\s+){0,2}?(?:безпек|поведінк)|основні\s+правила|головні\s+правила|простих\s+правил|дотриманн\w*\s+(?:\w+\s+){0,2}правил"
    r"|нагадуємо|нагадує\b|застеріга\w*|будьте\s+(?:обережн|пильн|уважн)\w*|порад\w*\b"
    r"|не\s+(?:виходьте|виходь|заходьте|підходьте|торкайтеся|ризикуйте)\b",
    _I,
)
# Incidents, crime reports, rescues and service notices are news even without a place name.
_PSA_KEEP_RE = re.compile(
    r"загин|загибл|поранен|постражда|травмован|пошкоджен(?!\w*\s+(?:шкір|слизов))|зруйнован|влучан|приліт|прильот"
    r"|обстріл\w*\s+(?:по|міст|громад)|внаслідок\s+(?:ворож|обстріл|атак|удар|російськ)|пожеж|займанн"
    r"|евакуюв|евакуйов|евакуац|розмінув|знешкод|вибух|врятув|врятован|врятувал|потону|провалив\w*\s+під\s+лід"
    r"|підозр(?:а|у|и|ою)\b|повідом\w*\s+про\s+підозр|затрим|вбивств|суд(?:итимуть|итиме)|засудж|вирок|дтп|автопригод|розшук"
    r"|протокол|правопоруш|порушник|виявил\w*\s+(?:\w+\s+){0,3}воді"
    r"|рейс|розклад\w*\s+руху"
    r"|припинен\w*\s+(?:електро|водо|газо|тепло)|тимчасов\w*\s+(?:припинен|відсутн|не\s+буде)|відключенн\w*\s+(?:електро|світл|вод)"
    r"|без\s+(?:світла|води|газу|тепла|опалення)|не\s+буде\s+(?:світла|води|газу|електро)|аварійн\w*\s+(?:ситуац|відключ|ремонт)",
    _I,
)
# Local officials and local self-reference that the place lists may not contain.
_PSA_LOCAL_OFFICIALS = {
    "kharkiv": r"синєгубов\w*|терехов\w*|гололобов\w*|харківськ\w*\s+ова|начальник\w*\s+харківськ",
    "odesa": r"лисак\w*|одеськ\w*\s+ова",
    "dnipro": r"лисак\w*|філатов\w*|дніпропетровськ\w*\s+ова",
}
_PSA_LOCAL_COMMUNITY_RE = re.compile(
    r"(?:наш\w*|місцев\w*)\s+громад\w*|\w+\s+громади\b|громадо\b|шановн\w*\s+(?:мешканц|громад)\w*"
    r"|мешканц\w*\s+(?:наш\w*\s+)?громад\w*|жителі\w*\s+громад\w*",
    _I,
)


def generic_psa_reason(title: str, text: str, region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:generic_psa' for a generic national PSA with no local signal."""
    from newsfeed.generic_topics import _region_id, region_family
    from newsfeed.region_scope import has_own_signal

    rid = (region_id or _region_id() or "").lower()
    if rid not in GENERIC_PSA_REGIONS:
        return ""
    if not (title or text):
        return ""
    full = f"{title or ''}\n{text or ''}"
    if not _PSA_MARKER_RE.search(full):
        return ""
    if _PSA_KEEP_RE.search(full):
        return ""
    if has_own_signal(full, rid):
        return ""
    off = _PSA_LOCAL_OFFICIALS.get(region_family(rid))
    if off and re.search(rf"(?<!\w)(?:{off})", full, _I):
        return ""
    if _PSA_LOCAL_COMMUNITY_RE.search(full):
        return ""
    return "not_news:generic_psa"
