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

import re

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
    r"|атакован|знеструмлен|затриман|вибух|евакуйов",
    _I,
)


def primary_skip_reason(title: str, text: str, n_images: int = 0, require_re: str = "",
                        min_chars: int = MIN_TEXT_CHARS) -> str:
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
    if len(body) < min_chars and not (len(body) >= MIN_INCIDENT_CHARS and INCIDENT_RE.search(body)):
        return f"too_short:{len(body)}"
    return ""


def status_for(reason: str) -> str:
    from newsfeed.exclusions import TOO_SHORT_STATUS

    return TOO_SHORT_STATUS if reason.startswith("too_short") else NOT_NEWS_STATUS
