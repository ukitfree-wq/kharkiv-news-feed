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
COMMEMORATION_RE = re.compile(
    r"хвилин\w* мовчання|вшанува\w* пам['’ʼ]?ят|вшанували пам|день пам['’ʼ]?яті|річниц\w* (?:загибелі|смерті)"
    r"|світл\w* пам['’ʼ]?ят|вічна пам['’ʼ]?ять|в останню путь|провели в останню|вшануємо|згадаємо (?:всіх|українців|загиблих)",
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
    r"|відключен\w* (?:світл|електро|водо|газо)|аварійн\w* відключенн",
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


def primary_skip_reason(title: str, text: str, n_images: int = 0, require_re: str = "",
                        min_chars: int = MIN_TEXT_CHARS, link_texts: list[str] | None = None,
                        n_buttons: int = 0) -> str:
    body = " ".join((text or "").split())
    head = body[:300]
    if require_re:
        try:
            if not re.search(require_re, f"{title}\n{body}", _I):
                return "off_region"
        except re.error:
            pass
    if not body:
        return "too_short:0"
    if GREETING_RE.search(head):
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
            continue
        update_article(conn, int(r["id"]), {"extraction_status": NOT_NEWS_STATUS, "skip_reason": reason})
        changed += 1
        log.info("primary value re-check: %s left out: %s", reason, title[:80])
    if changed:
        conn.commit()
    return changed
