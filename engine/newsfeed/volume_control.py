"""Volume control for the Kharkiv feeds (main + kharkiv-primary), 16.12.2026.

Goal: ~60 posts/day on weekdays and ~30 on weekends across both Kharkiv feeds
(competitors publish 20-50/day), without ever delaying or dropping breaking
(high-priority) news.

1. Drop filters (both Kharkiv feeds; the community rules only for Telegram items):
   * not_news:operational_info - templated "Оперативна інформація ... станом на ..." recaps;
   * not_news:community_pr     - service / PR posts of Telegram channels
                                 (consultations, awards, invitations, thank-yous,
                                 congratulations, commemorations);
   * not_news:allcaps_post     - ALL-CAPS headline posts («УВАГА! ОГОЛОШЕННЯ», «ЗАПРОШУЄМО…»).
   Emergency / attack / casualty / evacuation posts are always kept.
2. Per-channel cap: small community Telegram channels at most N items per Kyiv day
   (channel_cap:community). Top official channels are uncapped. High-priority posts
   are never capped.
3. Daily cap with priority (running budget): every item gets high / mid / low.
   high always passes. mid passes while the combined count of both feeds for the Kyiv
   day is below the pro-rated pace (+ margin). low passes only while well under pace.
   Items held back are held_cap (skip_reason daily_cap:mid / daily_cap:low) and are
   reconsidered on every run; they become terminal not_news / daily_cap_expired:*
   once they can no longer enter the feed.
4. priority_of feeds the <nf:priority> element of every RSS item.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

# Feed pairs (media + primary) under volume control. Dnipro added 16.12.2026 (same model as Kharkiv).
# Odesa added 16.12.2026 (same model; priority calibrated on Odesa competitors, see odesa_priority).
# 31.12.2026: Kharkiv city news get priority inside the daily cap (not Dnipro / Odesa).
CITY_PRIORITY_REGIONS = {"kharkiv", "kharkiv-primary"}
KH_REGIONS = {"kharkiv", "kharkiv-primary", "dnipro", "dnipro-primary", "odesa", "odesa-primary"}


def is_primary_region(region_id: str) -> bool:
    return (region_id or "").lower().endswith("-primary")
HELD_STATUS = "held_cap"
KYIV = ZoneInfo("Europe/Kiev")
_I = re.IGNORECASE

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "weekday_cap": 60,
    "weekend_cap": 30,
    "mid_margin": 2,
    "low_pace_share": 0.6,
    "pace_start_hour": 6,
    "community_channel_cap": 2,
    # 31.12.2026: the Kharkiv metro channel posts several short service notices a day
    # (exit closures, line stoppages); allow up to 4.
    "channel_caps": {},
    "uncapped_channels": [
        "tg-terekhov", "tg-kharkivoda", "tg-synegubov", "tg-police", "tg-patrol",
        "tg-dsns", "tg-cityrada",
    ],
    "peer_file": "",
}

_ATTACK_RE = re.compile(
    r"удар|вдари|обстріл|атак|атакув|дрон|бпла|безпілот|\bкаб(?:и|ів|ами|ах)?\b|ракет|приліт|прильот|влучан|вибух"
    r"|шахед|фпв|fpv|бомб|скинул|ворог\w*\s+(?:\S+\s+){0,2}?(?:б.є|атакує|обстрілює|нищить)", _I)
_CASUALTY_RE = re.compile(
    r"загин|загибл|загибел|погиб|поранен|порани|травмован|постражд|жертв|\bтіло\b|труп|(?<!по)смерт|помер"
    r"|місцеперебуванн\w*\s+.{0,30}(?:дит|діт|люд|особ)|розшуку\w*\s+.{0,30}(?:дит|діт)"
    r"|поліг|полягл|поляже|на\s+щиті", _I)
_DAMAGE_RE = re.compile(r"пошкодж|зруйнов|руйнув|знищен|понівеч|вигор", _I)
_EMERGENCY_RE = re.compile(
    r"пожеж|займанн|рятувальник|евакуац|евакуюв|евакуйов|надзвичайн|аварійн\w*\s+відключ|\bгав\b|\bсгав\b"
    r"|без\s+світла|знеструмл|світла\s+не\s+буде|електропостачанн|зникл\w*\s+(?:безвісти|дит|хлоп|дівч)"
    r"|без\s+води|водопостачанн|водогон|водопров|відключать\s+воду"
    # 16.12.2026 (Dnipro replay): «Відключення води у Кривому Розі: де проводять аварійні роботи».
    r"|відключенн\w*\s+(?:води|газу|тепла|опаленн)|аварійн\w*\s+(?:робот|ремонт)", _I)
_TERM_YEARS = (r"(?:\d{1,2}(?:[.,]\d)?|півтора|два|дві|три|чотири|п['’ʼ]?ять|шість|сім|семи|вісім|восьми"
               r"|дев['’ʼ]?ять|дев['’ʼ]?яти|десять|десяти)\s+рок\w*")
_CRIME_RE = re.compile(
    r"підозр|затриман|затримал|вбивств|убив|вбив|\bсуд(?:итимуть|итиме|у|ом)?\b|засудж|вирок|шахрай|викрал|пограбув"
    r"|розбій|наркот|хабар|зґвалт|згвалт|насильств|\bдтп\b|ножем|стріля|підірв|колаборант|привласни|фейков\w*\s+збір"
    r"|\bвикри(?:в|ла|ли|ло)\b"
    # 18.12.2026: «засудж» misses the past tense «засудили / засудив / засудила / засудило», so verdicts
    # such as t.me/prokuratura_kharkiv/31715 «… на Харківщині засудили чоловіка» were mid and held by
    # daily_cap:mid while competitors published them. Verdicts phrased without «засудили»
    # («отримав сім років ув'язнення», «15 років тюрми отримала …», «суд призначив 7 років») are covered
    # only together with a prison term, so «отримав грант» / «два роки вважався зниклим» stay mid.
    r"|\bзасуди(?:в|ла|ло|ли)\b"
    r"|(?:\bотрима(?:в|ла|ло|ли)|призначи(?:в|ла|ли)|\bда(?:в|ла|ли)|винесли|виніс)\s+(?:\S+\s+){0,2}?" + _TERM_YEARS +
    r"\s*(?:ув['’ʼ]?язненн|позбавленн\w*\s+вол|тюрм|за\s+[ґг]рат|невол)"
    r"|" + _TERM_YEARS + r"\s*(?:ув['’ʼ]?язненн|позбавленн\w*\s+вол|тюрм\w*|за\s+[ґг]рат\w*|невол\w*)\s+(?:\S+\s+){0,3}?"
    r"отрима(?:в|ла|ло|ли)\b"
    r"|\bотрима(?:в|ла|ли)\s+довічн", _I)
_DECISION_RE = re.compile(
    r"(?:міськрад|міська\s+рада|облрад|обласна\s+рада|терехов|філатов|ганж[аіу]|вілкул|білоусов|мер(?:ія)?\b|ова\b|мва\b|уряд|кабмін)"
    r".{0,80}(?:ухвали|затверди|вирішил|запровад|встанов|змінил|прийня|підвищ|знизи|скасув|дозволи|заборони)"
    r"|(?:ухвали|затверди|запровад|скасув)\w*.{0,60}(?:міськрад|облрад|терехов|філатов|ганж[аіу]|вілкул|мерія|ова)"
    r"|тариф|(?<!за\s)(?<!рахунок\s)(?<!кошти\s)(?<!коштів\s)(?<!коштом\s)(?<!місцевих\s)(?<!місцевого\s)бюджет(?!н\w*\s+місц)|безоплатн\w*\s+проїзд|безкоштовн\w*\s+проїзд|безплатн\w*\s+проїзд", _I)
_COMMUNITY_PR_RE = re.compile(
    r"^\s*запрошу|запрошу(?:ємо|є|ють)\b|консультац|нагород|грамот|подяк|дякує"
    r"|вдячн|вітає|вітаємо|привіта|поздоров|^\s*шановн|з\s+нагоди|вшанову|вшануванн"
    r"|тренінг|вебінар|майстер-клас", _I)
_OPER_RE = re.compile(
    r"оперативн\w*\s+(?:інформаці|зведенн|дані)|ситуація\s+в\s+.{0,60}?станом\s+на", _I)
_UTILITY_RE = re.compile(
    r"без\s+води|водопостачанн|водогон|водопров|електроенерг|електропостачанн|світл|опаленн|газопостачанн", _I)
_ANNOUNCE_RE = re.compile(
    r"запрошу|анонс|відбудеться|пройд[еу]|нагадує|нагадуємо|конкурс|графік\s+роботи|прийом\s+громадян"
    r"|оголошенн|увага!|до\s+уваги", _I)


# --- priority additions 16.12.2026 (competitor priority check 14-16.12) ---
_EXCHANGE_RE = re.compile(
    r"обмін\w*\s+(?:\S+\s+){0,2}?полон|полоненими|з\s+(?:російськ\w+\s+|ворож\w+\s+)?полону|у\s+полоні|повернен\w*\s+з\s+полону"
    r"|поверну\w*\s+(?:\S+\s+){0,4}?(?:з\s+полону|додому\s+з\s+полону)|визвол\w*\s+(?:\S+\s+){0,3}?з\s+полону", _I)
_LIBERATION_RE = re.compile(
    r"звільн\w*\s+(?:\S+\s+){0,3}?(?:сел|село|селищ|населен|місто|міст[аеу]\b)|(?:сел[оаі]|селищ\w*|населен\w*\s+пункт\w*)\s+(?:\S+\s+){0,4}?звільн"
    r"|деокупов|деокупув|вибили\s+(?:\S+\s+){0,2}?з\s+(?:села|селища|населеного)"
    r"|(?:ворог|росіян\w*|окупант\w*|противник\w*)\s+(?:\S+\s+){0,2}?актив[іи]зув|актив[іи]зув\w*\s+(?:\S+\s+){0,3}?(?:на\s+фронт|штурм|наступ)"
    r"|пожвавленн\w*\s+(?:\S+\s+){0,2}?(?:на\s+фронт|після\s+паузи)|перегруп\w*\s+сил", _I)
_ACCIDENT_RE = re.compile(
    r"(?:швидк\w*|ambulance)[^.]{0,50}?(?:вріза|протаран|зіткн|перекину|дтп|наїха)"
    r"|(?:вріза|протаран|зіткн|наїха)\w*[^.]{0,40}?швидк"
    r"|(?:дтп|аварі\w*|зіткнен\w*|зіткнул\w*)[^.]{0,60}?(?:загин|постражд|поранен|травмован|смерт)"
    r"|(?:загин|постражд|поранен|травмован)\w*[^.]{0,60}?(?:\bдтп\b|автотрощ|зіткнен)", _I)
_HEALTH_RE = re.compile(
    r"\bсказ\b|\bсказу\b|скажен\w*\s+(?:лис|собак|тварин|кіт)|карантин|епідем|епідемічн|спалах\w*\s+(?:\S+\s+){0,2}?(?:хвороб|інфекц|кору|гепатит)"
    r"|отруєн\w*\s+(?:\S+\s+){0,3}?(?:люд|діт|учнів)|масов\w*\s+отруєн", _I)
_POWER_STATEMENT_RE = re.compile(
    r"ситуаці\w*\s+(?:зі|із|з|щодо)\s+(?:\S+\s+){0,2}?(?:світл|електропостачанн|електроенерг|енергетик|опаленн)"
    r"|(?:терехов|синєгубов|синегубов|філатов|ганж[аіу]|вілкул|\bова\b|мері\w*|обленерго|дтек)\b[^.]{0,80}?(?:ситуаці\w*[^.]{0,20}світл|світл\w*\s+(?:не\s+)?буде|графік\w*\s+відключ|відключен\w*\s+світл)"
    r"|(?:опалювальн\w*\s+сезон|опаленн\w*)\s+(?:\S+\s+){0,3}?(?:почал|стартув|зрив|перенес|відключ)", _I)
_CITY_DECISION_RE = re.compile(
    r"(?:безкоштовн|безоплатн|безплатн)\w*\s+(?:\S+\s+){0,2}?(?:проїзд|перевезенн|транспорт|маршрут)"
    r"|проїзд\w*\s+(?:\S+\s+){0,10}?(?:стає|буде|стане|зроблять)\s+(?:безкоштовн|безоплатн|безплатн)"
    r"|(?:проїзд|транспорт|маршрут)\w*\s+(?:\S+\s+){0,6}?(?:став|стали|стане|стануть|буде|будуть)\s+(?:безкоштовн|безоплатн|безплатн)"
    r"|(?:маршрут|транспорт)\w*\s+(?:\S+\s+){0,3}?без\s+оплати|без\s+оплати\s+(?:\S+\s+){0,3}?(?:проїзд|маршрут|транспорт)"
    r"|програм\w*\s+(?:\S+\s+){0,2}?громадського\s+транспорту|державні\s+маршрути\s+підтримки"
    r"|(?:тролейбус|трамва)\w*\s+(?:\S+\s+){0,3}?(?:змін\w*\s+маршрут|не\s+ходитимуть|не\s+курсуватимуть)", _I)
# Route changes: high in Kharkiv; in Dnipro a minor route change is mid (16.12.2026).
_ROUTE_CHANGE_RE = re.compile(
    r"(?:змін\w*|змінять|не\s+ходитимуть|не\s+курсуватимуть|перекри\w*|обмеж\w*\s+рух)\s+(?:\S+\s+){0,3}?(?:маршрут|рух\s+транспорт|тролейбус|трамва)", _I)
ROUTE_CHANGE_MID_REGIONS = {"dnipro", "dnipro-primary"}
_PRICE_RE = re.compile(
    r"\bціни\b|\bцін\b|\bцінах\b|подорожч|подешевш|здоровч|тариф|вартіст\w*\s+(?:проїзду|комунал|опаленн)", _I)
_CALM_DAY_RE = re.compile(r"\bдоба\b|\bдобу\b|минул\w*\s+(?:\S+\s+){0,2}?без|за\s+добу", _I)
# Mobilisation / ТЦК / reservation (бронювання) news: competitor priority.
_MOBIL_RE = re.compile(
    r"(?<!де)мобіліз|\bтцк\b|\bсп\b.{0,20}тцк|заброньован|бронюванн|бронюв|\bброн[іюяеї]\b|відстрочк\w*\s+від\s+мобіліз", _I)
_NO_CASUALTY_RE = re.compile(
    r"(?:без|немає|не\s+було)\s+(?:\S+\s+){0,1}?(?:постраждал|загибл|поранен|жертв)\w*|ніхто\s+не\s+(?:постраждав|поранен)", _I)


# --- Front-line combat footage (16.12.2026, kharkiv-primary): «Окупанта, який … гуляв … Куп'янськом,
# виявили оператори дронів». Military-unit videos of destroyed / spotted occupiers are mid, unless
# they report civilian casualties, an evacuation or a strike on a settlement.
_FRONT_FOOTAGE_RE = re.compile(
    r"(?:оператор\w*\s+(?:\S+\s+){0,2}?(?:дрон|бпла|безпілот|ударн|fpv|фпв)|дронар\w*|пілот\w*\s+(?:\S+\s+)?(?:дрон|бпла|fpv|фпв)"
    r"|прикордонник\w*|бійц\w*|десантник\w*|морпіх\w*|нацгвардійц\w*|штурмовик\w*\s+(?:\d+|бригад|полк)|сил\w*\s+оборони"
    r"|угрупованн\w*|бригад\w*|підрозділ\w*)"
    r"[^.!?]{0,100}?(?:знищ\w*|виявил\w*|уразил\w*|ліквідув\w*|відмінусув\w*|полюва\w*|приземлил\w*|спалил\w*|накрил\w*|розбил\w*|зупинил\w*|взял\w*\s+в\s+полон)"
    r"|(?:окупант\w*|загарбник\w*|рашист\w*|\bорк\w*|ворож\w*\s+(?:піхот\w*|солдат\w*|штурмовик\w*|техні\w*|танк\w*|позиці\w*|бліндаж\w*))"
    r"[^.!?]{0,100}?(?:виявил\w*|знищил\w*|знищен\w*|ліквідув\w*|уразил\w*|відмінусув\w*|спалил\w*|накрил\w*)", _I)
_CIVILIAN_IMPACT_RE = re.compile(
    r"цивільн|мирн\w*\s+(?:жител|мешкан|насел)|мешкан|\bжител|\bдіт|дитин|евакуац|евакуюв|евакуйов"
    r"|(?:обстріл|удар|атак)\w*\s+(?:\S+\s+){0,2}?(?:міст|сел[оаі]|селищ|громад|житлов|будин|багатоповерх|лікарн|школ)"
    r"|(?:загин|загибл|поранен|постражд|травмован)\w*\s+(?:\S+\s+){0,2}?(?:жінк|чоловік|люд|цивіл|пенсіонер)", _I)


def is_front_footage(title: str, text: str = "") -> bool:
    """A front-line combat-footage post without civilian impact (mid, not high)."""
    t = " ".join((title or "").split())
    if not _FRONT_FOOTAGE_RE.search(t):
        return False
    if _EXCHANGE_RE.search(t) or _LIBERATION_RE.search(t):
        return False
    lead = " ".join((text or "").split())[:300]
    return not (_CIVILIAN_IMPACT_RE.search(t) or _CIVILIAN_IMPACT_RE.search(lead))


# --- Odesa calibration (16.12.2026, competitor analysis 14-16.12: 048.ua, odessa-life, odessa.online,
# on.od.ua, grad, usionline, Бессарабія INFORM, od-news, dumskaya, and ukr.net/news/odessa.html cluster
# leaders). Odesa media lead with city politics and municipal decisions (council sessions, deputies,
# Кіпер / Лисак decisions, transport passes, heating bills, ARMA sales of seized goods) and with
# address-level outage notices; national SBU / police cases without an Odesa link, weekly recaps,
# morning digests, explainers and award ceremonies are buried or skipped. Odesa feeds only.
_OD_PLACE_RE = re.compile(
    r"одес|одещин|ізмаїл|білгород|аккерман|чорноморськ|(?<!\w)южн(?:е|ого|ому|ий|ій)\b|(?<!\w)рені\b|ренійськ|болград"
    r"|(?<!\w)кілі[ійяю]\b|кілійськ|арциз|татарбунар|подільськ|роздільн|березівськ|бессараб|заток|дуна[йюї]"
    r"|біляїв|овідіопол|лиманськ|таїров|маяк|вилков|савран|балт[аиі]\b|ананьїв|саф.янів|сергіїв|фонтанськ"
    r"|пересип|хаджибей|приморськ\w*\s+район|київськ\w*\s+район|малинівськ|суворовськ", _I)
_OD_HIGH_RE = re.compile(
    r"кіпер|лисак|\bомва\b|сесі\w*\s+(?:\S+\s+){0,2}?(?:міськ|облрад|обласн|ради)|скликали\s+на\s+сесі|депутат\w*"
    r"|проїзн\w*\s+(?:\S+\s+){0,2}?(?:квит|діят|продовж)|продовжил\w*\s+(?:\S+\s+){0,3}?проїзн"
    r"|(?:відключать|вимкнуть|відключат\w*|вимикатимуть|не\s+буде)\s+(?:\S+\s+){0,2}?(?:світл|вод|газ|тепл|опаленн)"
    r"|(?:світл\w*|вод[аиу]|газ\w*|опаленн\w*)\s+(?:\S+\s+){0,3}?(?:відключать|вимкнуть|вимикатимуть|не\s+буде)"
    r"|відсутн\w*\s+водопостачанн|\bарма\b|арештован\w*\s+(?:\S+\s+){0,3}?(?:товар|майн|нерухом|готел)"
    r"|товар\w*[^.]{0,30}?арештован|не\s+платитимуть|перерахун\w*|укритт\w*|підпал\w*|визнал\w*\s+провину"
    r"|(?:безкоштовн|безоплатн|безплатн)\w*\s+(?:\S+\s+){0,2}?\w*(?:транспорт|проїзд)"
    r"|очолит\w*|відставк\w*|звільнил\w*\s+(?:\S+\s+){0,2}?з\s+посади|призначил\w*\s+(?:\S+\s+){0,2}?(?:директор|начальник|керівник)", _I)
_OD_DIGEST_RE = re.compile(
    r"головн\w*\s+(?:\S+\s+){0,2}?(?:на\s+ранок|за\s+день|за\s+тиждень|події)|що\s+відомо\s+на\s+ранок"
    r"|хроніка\s+подій|\d+-й\s+день\s+війни", _I)
_OD_WEEKLY_RE = re.compile(r"(?:упродовж|протягом|за)\s+минул\w+\s+тиж|минул\w+\s+тиж(?:день|ня|ні)|за\s+тиждень", _I)
_OD_EXPLAINER_RE = re.compile(
    r"у\s+яких\s+випадках|роз.ясненн|роз.ясню|як\s+перевірити|що\s+треба\s+знати|куди\s+звертатися|чи\s+можна", _I)
_OD_CEREMONY_RE = re.compile(r"нагородил|нагороджен|відзначил\w*\s+(?!учнів)|вшанувал|почесн\w*\s+знак", _I)

def odesa_priority(title: str, text: str, base: str) -> str:
    """Odesa adjustment of the shared priority (see the calibration note above)."""
    t = " ".join((title or "").split())
    lead = " ".join((text or "").split())[:300]
    casualty = bool(_CASUALTY_RE.search(_title_for_casualty(t)))
    hard = bool(casualty or _EMERGENCY_RE.search(t) or (_ATTACK_RE.search(t) and _OD_PLACE_RE.search(t + " " + lead)))
    if base == "high":
        # Digests, weekly recaps, explainers and ceremonies are not leads (unless someone died / was hurt).
        if not casualty and (_OD_DIGEST_RE.search(t) or _OD_WEEKLY_RE.search(t) or _OD_EXPLAINER_RE.search(t)
                             or _OD_CEREMONY_RE.search(t)):
            return "mid"
        if not hard and not _OD_PLACE_RE.search(t + " " + lead) and not _OD_HIGH_RE.search(t):
            # A national case (SBU, Нацполіція, ДТЕК) with no Odesa link: not a local lead.
            return "mid"
        return base
    if _OD_HIGH_RE.search(t) and not (_OD_DIGEST_RE.search(t) or _OD_WEEKLY_RE.search(t)
                                      or is_all_caps(t) or _COMMUNITY_PR_RE.search(t)):
        return "high"
    return base


def _g(row: Any, key: str, default: Any = "") -> Any:
    try:
        v = row[key]
    except (KeyError, IndexError, TypeError):
        v = row.get(key, default) if isinstance(row, dict) else default
    return default if v is None else v


def is_telegram(row: Any) -> bool:
    url = str(_g(row, "canonical_url") or _g(row, "source_url") or "")
    return "t.me/" in url or str(_g(row, "feed_id")).startswith("tg-")


def is_all_caps(title: str) -> bool:
    letters = [ch for ch in (title or "") if ch.isalpha()]
    if len(letters) < 10:
        return False
    return sum(1 for ch in letters if ch.isupper()) / len(letters) >= 0.85


def is_emergency(title: str, text: str = "") -> bool:
    t = title or ""
    return bool(_ATTACK_RE.search(t) or _CASUALTY_RE.search(t) or _EMERGENCY_RE.search(t))


# Human death / owner death in animal stories («після смерті господаря залишилися … 50 кіз»):
# «смерт» counts only when it is not a death of an animal's owner followed by animals.
_OWNER_DEATH_RE = re.compile(
    r"смерт\w*\s+(?:\S+\s+){0,2}?(?:господар|власник|хазя)\w*(?=.*(?:кіз|коз|собак|кот|тварин|кошен|цуцен|коней|коня))", _I)


def _title_for_casualty(t: str) -> str:
    """Drop negated casualty phrases («без постраждалих», «минула без жертв»)."""
    t = _NO_CASUALTY_RE.sub(" ", t)
    if _OWNER_DEATH_RE.search(t) and not re.search(r"загин|поранен|постражд|жертв|\bтіло\b|труп", t, _I):
        t = re.sub(r"смерт\w*", " ", t, flags=_I)
    return t


def is_cap_exempt(title: str, text: str = "") -> bool:
    """Mid-priority items that the daily / channel caps must not hold: prices and tariffs."""
    t = " ".join((title or "").split())
    return _base_priority(t, text) == "mid" and bool(_PRICE_RE.search(t))


def _current_region() -> str:
    try:
        from newsfeed.config import load_config

        cfg = load_config()
        rid = str(cfg.get("region_id") or "")
        if not rid and "regions/" not in str(cfg.get("feeds_file") or ""):
            rid = "kharkiv"
        return rid
    except Exception:  # noqa: BLE001
        return ""


def priority_of(title: str, text: str = "", region_id: str | None = None) -> str:
    """'high' | 'mid' | 'low' for an item. region_id: default the configured one."""
    base = _base_priority(title, text, region_id)
    rid = (region_id if region_id is not None else _current_region()).lower()
    if rid.startswith("odesa"):
        return odesa_priority(title, text, base)
    return base


def _base_priority(title: str, text: str = "", region_id: str | None = None) -> str:
    t = " ".join((title or "").split())
    lead = " ".join((text or "").split())[:300]
    tc = _title_for_casualty(t)
    if _PRICE_RE.search(t) and not (_ATTACK_RE.search(t) or _CASUALTY_RE.search(tc)):
        # Prices / tariffs: mid, but exempt from the caps (is_cap_exempt).
        if is_all_caps(t):
            return "low"
        return "mid"
    if is_front_footage(t, text):
        return "mid"
    if _CASUALTY_RE.search(tc) or _EMERGENCY_RE.search(t) or _CRIME_RE.search(t):
        return "high"
    if _ATTACK_RE.search(t):
        # calm-day recap with negated casualties -> not breaking
        if _NO_CASUALTY_RE.search(t) and _CALM_DAY_RE.search(t) and not _DAMAGE_RE.search(t):
            return "mid"
        return "high"
    if _DECISION_RE.search(t):
        return "high"
    if (_EXCHANGE_RE.search(t) or _LIBERATION_RE.search(t) or _ACCIDENT_RE.search(t)
            or _HEALTH_RE.search(t) or _POWER_STATEMENT_RE.search(t) or _CITY_DECISION_RE.search(t)
            or (_ROUTE_CHANGE_RE.search(t) and (region_id or _current_region()).lower() not in ROUTE_CHANGE_MID_REGIONS)
            or _MOBIL_RE.search(t)):
        return "high"
    lead_c = _title_for_casualty(lead)
    if _ATTACK_RE.search(lead) and (_CASUALTY_RE.search(lead_c) or _DAMAGE_RE.search(lead)):
        return "high"
    if is_all_caps(t) or _ANNOUNCE_RE.search(t) or _COMMUNITY_PR_RE.search(t):
        return "low"
    return "mid"


# 16.12.2026: official channels often write real news with an ALL-CAPS headline
# (t.me/valkygromada/12389, a hromada confirming the death of a soldier missing for three years).
# For official channels the ALL-CAPS headline alone no longer drops the post: the headline is
# read case-insensitively by the other filters, which decide. The drop stays for community
# channels (volume_control.community_channels) and for rows without a channel id.
_COMMUNITY_CHANNELS: dict[str, set[str]] = {}


def community_channels(region_id: str) -> set[str]:
    rid = (region_id or "").lower()
    if rid not in _COMMUNITY_CHANNELS:
        ids: set[str] = set()
        try:
            from newsfeed.config import load_config

            cfg = load_config()
            if str(cfg.get("region_id") or "").lower() == rid:
                ids = {str(x) for x in (settings(cfg).get("community_channels") or [])}
                for f in cfg.get("feeds") or []:
                    if isinstance(f, dict) and f.get("community"):
                        ids.add(str(f.get("id")))
        except Exception as exc:  # config unavailable: keep the old behaviour
            log.warning("community channel list unavailable: %s", exc)
            ids = set()
        _COMMUNITY_CHANNELS[rid] = ids
    return _COMMUNITY_CHANNELS[rid]


def allcaps_drop_applies(row: Any, region_id: str) -> bool:
    if (region_id or "").lower() != "kharkiv-primary":
        return True
    fid = str(_g(row, "feed_id") or "")
    if not fid:
        return True
    return fid in community_channels(region_id)


def drop_reason(row: Any, region_id: str) -> str:
    """'' to keep, else a not_news:* skip reason."""
    if (region_id or "").lower() not in KH_REGIONS:
        return ""
    title = " ".join(str(_g(row, "title")).split())
    text = str(_g(row, "content_text"))
    if _OPER_RE.search(title):
        if _CASUALTY_RE.search(title) and not re.search(r"без\s+постраждал|немає\s+постраждал", title, _I):
            return ""
        # 22.12.2026: kharkiv-primary keeps a district / community bulletin that reports a death
        # in its body (t.me/kupyansk_rva/51543, FPV drone killed a man near Hrushivka).
        if (region_id or "").lower() == "kharkiv-primary":
            from newsfeed.primary_filter import is_kh_district_bulletin_with_death

            if is_kh_district_bulletin_with_death(title, text):
                return ""
        return "not_news:operational_info"
    if not is_telegram(row):
        return ""
    if is_emergency(title, text):
        return ""
    if is_all_caps(title) and allcaps_drop_applies(row, region_id):
        return "not_news:allcaps_post"
    if _COMMUNITY_PR_RE.search(title):
        if _CRIME_RE.search(title) or _DECISION_RE.search(title):
            return ""
        # "Шановні споживачі! …" utility notices: keep when the post is about supply.
        if _UTILITY_RE.search(title + " " + text[:300]):
            return ""
        return "not_news:community_pr"
    return ""


def _parse(ts: Any) -> datetime | None:
    if not ts:
        return None
    s = str(ts).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def kyiv_day(ts: Any) -> str:
    dt = _parse(ts)
    return dt.astimezone(KYIV).strftime("%Y-%m-%d") if dt else ""


def settings(cfg: dict) -> dict[str, Any]:
    out = dict(DEFAULTS)
    out.update(cfg.get("volume_control") or {})
    return out


def day_cap(vc: dict, day: datetime) -> int:
    return int(vc["weekend_cap"] if day.weekday() >= 5 else vc["weekday_cap"])


def pace(vc: dict, now_kyiv: datetime) -> float:
    cap = day_cap(vc, now_kyiv)
    start = float(vc.get("pace_start_hour", 6))
    h = now_kyiv.hour + now_kyiv.minute / 60
    frac = (h - start) / max(1.0, 24 - start)
    frac = min(1.0, max(0.08, frac))
    return cap * frac


def _kh_rows(conn, where: str = "") -> list:
    return conn.execute(
        "SELECT id, feed_id, title, content_text, canonical_url, source_url, published_at, "
        "extraction_status, skip_reason, COALESCE(ever_published, 0) AS ever_published "
        "FROM articles WHERE datetime(published_at) >= datetime('now', '-3 days') " + where
    ).fetchall()


def apply_drop_filters(conn, region_id: str) -> int:
    if (region_id or "").lower() not in KH_REGIONS:
        return 0
    changed = 0
    for r in _kh_rows(conn, "AND extraction_status IN ('ok', 'partial', 'failed')"):
        why = drop_reason(r, region_id)
        if why:
            conn.execute("UPDATE articles SET extraction_status = 'not_news', skip_reason = ? WHERE id = ?",
                         (why, int(r["id"])))
            changed += 1
            log.info("volume control: %s left out: %s", why, str(r["title"])[:80])
    if changed:
        conn.commit()
    return changed


def restore_held(conn) -> int:
    cur = conn.execute(
        "UPDATE articles SET extraction_status = 'ok' WHERE extraction_status = ?", (HELD_STATUS,))
    conn.commit()
    return cur.rowcount


def _peer_published_today(vc: dict, repo_root: Path, today: str) -> tuple[int, dict[str, int]]:
    p = str(vc.get("peer_file") or "")
    if not p:
        return 0, {}
    path = Path(p)
    if not path.is_absolute():
        path = repo_root / p
    if not path.is_file():
        return 0, {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("volume control: unreadable peer file %s: %s", path, exc)
        return 0, {}
    pub = payload.get("published_today") or {}
    if pub.get("day") != today:
        return 0, {}
    chans = {str(k): int(v) for k, v in (pub.get("channels") or {}).items()}
    return int(pub.get("count") or 0), chans


def own_published_today(conn, today: str) -> tuple[int, dict[str, int]]:
    n = 0
    chans: dict[str, int] = {}
    for r in conn.execute(
        "SELECT feed_id, published_at FROM articles WHERE COALESCE(ever_published, 0) = 1 "
        "AND datetime(published_at) >= datetime('now', '-2 days')"
    ):
        if kyiv_day(r["published_at"]) == today:
            n += 1
            fid = str(r["feed_id"] or "")
            chans[fid] = chans.get(fid, 0) + 1
    return n, chans


def write_published_today(conn, path: str | Path, now: datetime | None = None) -> None:
    """Add today's published count (own feed) to this feed's fingerprint export."""
    p = Path(path)
    if not p.is_file():
        return
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(KYIV).strftime("%Y-%m-%d")
    n, chans = own_published_today(conn, today)
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
        payload["published_today"] = {"day": today, "count": n, "channels": chans}
        if _RUN_STATE.get("last_emit"):
            payload["last_emit"] = _RUN_STATE["last_emit"]
        if _RUN_STATE.get("last_dead_air_release"):
            payload["last_dead_air_release"] = _RUN_STATE["last_dead_air_release"]
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(p)
    except Exception as exc:
        log.warning("volume control: could not add published_today to %s: %s", p, exc)


def _still_exportable(row, region_id: str, now: datetime, retention: dict) -> bool:
    if is_primary_region(region_id):
        from newsfeed.primary_filter import output_freshness_reason

        return not output_freshness_reason(
            row["published_at"], now, KYIV,
            max_age_minutes=retention.get("max_age_minutes"),
            same_calendar_day=bool(retention.get("same_calendar_day")),
        )
    dt = _parse(row["published_at"])
    return dt is None or dt >= now - timedelta(hours=30)


def apply_caps(conn, rows: list, cfg: dict, repo_root: Path, now: datetime, retention: dict) -> tuple[list, dict]:
    """Filter output rows by the channel cap and the daily priority budget."""
    region_id = str(cfg.get("region_id") or "")
    vc = settings(cfg)
    stats: dict[str, int] = {}
    if region_id.lower() not in KH_REGIONS or not vc.get("enabled", True):
        return rows, stats
    today = now.astimezone(KYIV).strftime("%Y-%m-%d")
    own_n, own_ch = own_published_today(conn, today)
    peer_n, _peer_ch = _peer_published_today(vc, repo_root, today)
    count = own_n + peer_n
    p = pace(vc, now.astimezone(KYIV))
    uncapped = set(vc.get("uncapped_channels") or [])
    chan_cap = int(vc.get("community_channel_cap") or 0)
    stats["vc_count_today"] = count
    stats["vc_pace"] = round(p, 1)

    def bump(k: str) -> None:
        stats[k] = stats.get(k, 0) + 1

    def hold(row, reason: str) -> None:
        if _still_exportable(row, region_id, now, retention):
            conn.execute("UPDATE articles SET extraction_status = ?, skip_reason = ? WHERE id = ?",
                         (HELD_STATUS, reason, int(row["id"])))
        else:
            conn.execute("UPDATE articles SET extraction_status = 'not_news', skip_reason = ? WHERE id = ?",
                         ("daily_cap_expired:" + reason.split(":", 1)[-1], int(row["id"])))

    def clear_hold_reason(row) -> None:
        if str(_g(row, "skip_reason")).startswith("daily_cap"):
            conn.execute("UPDATE articles SET skip_reason = '' WHERE id = ?", (int(row["id"]),))

    in_output = {int(r["id"]) for r in rows}
    for r in _kh_rows(conn, "AND extraction_status IN ('ok', 'partial', 'failed') AND skip_reason LIKE 'daily_cap:%'"):
        if int(r["id"]) not in in_output and not int(r["ever_published"]):
            if kyiv_day(r["published_at"]) != today or not _still_exportable(r, region_id, now, retention):
                conn.execute("UPDATE articles SET extraction_status = 'not_news', skip_reason = ? WHERE id = ?",
                             ("daily_cap_expired:" + str(r["skip_reason"]).split(":", 1)[-1], int(r["id"])))

    kept_ids: set[int] = set()
    held_mid: list = []
    city_first = region_id.lower() in CITY_PRIORITY_REGIONS

    def is_city(row) -> bool:
        from newsfeed.city_geo import city_scope

        return city_scope(str(_g(row, "title")), str(_g(row, "content_text") or ""),
                          str(_g(row, "feed_id"))) == "city"

    def order_key(row):
        pub = str(_g(row, "published_at"))
        if not city_first or int(_g(row, "ever_published", 0) or 0) or kyiv_day(_g(row, "published_at")) != today:
            return (0, pub)
        title = str(_g(row, "title"))
        text = str(_g(row, "content_text") or "")
        pr_ = priority_of(title, text, region_id)
        if pr_ == "high" or is_cap_exempt(title, text):
            return (0, pub)
        if pr_ == "mid":
            return (1 if is_city(row) else 3, pub)
        return (2, pub)

    for row in sorted(rows, key=order_key):
        rid = int(row["id"])
        title = str(_g(row, "title"))
        pr = priority_of(title, str(_g(row, "content_text")), region_id)
        held_before = str(_g(row, "skip_reason")).startswith("daily_cap")
        if not int(_g(row, "ever_published", 0) or 0) and held_before and kyiv_day(_g(row, "published_at")) != today:
            # Held on an earlier Kyiv day and never published: do not release it later.
            conn.execute("UPDATE articles SET extraction_status = 'not_news', skip_reason = ? WHERE id = ?",
                         ("daily_cap_expired:" + str(_g(row, "skip_reason")).split(":", 1)[-1], rid))
            continue
        if int(_g(row, "ever_published", 0) or 0) or kyiv_day(_g(row, "published_at")) != today:
            kept_ids.add(rid)
            clear_hold_reason(row)
            continue
        fid = str(_g(row, "feed_id"))
        if pr == "high" or is_cap_exempt(title, str(_g(row, "content_text"))):
            kept_ids.add(rid)
            count += 1
            own_ch[fid] = own_ch.get(fid, 0) + 1
            clear_hold_reason(row)
            continue
        tg_small = is_primary_region(region_id) and fid.startswith("tg-") and fid not in uncapped
        fid_cap = int((vc.get("channel_caps") or {}).get(fid, chan_cap) or 0)
        if tg_small and fid_cap > 0 and own_ch.get(fid, 0) >= fid_cap:
            conn.execute("UPDATE articles SET extraction_status = 'not_news', skip_reason = 'channel_cap:community' "
                         "WHERE id = ?", (rid,))
            bump("vc_channel_cap")
            log.info("volume control: channel_cap:community (%s): %s", fid, title[:80])
            continue
        if pr == "mid":
            ok = count < p + float(vc.get("mid_margin", 2))
            if city_first and ok and not is_city(row):
                # Non-city mid items get no margin: they pass only while the day is under pace.
                ok = count < p
        else:
            ok = count < p * float(vc.get("low_pace_share", 0.6))
        if ok:
            kept_ids.add(rid)
            count += 1
            own_ch[fid] = own_ch.get(fid, 0) + 1
            clear_hold_reason(row)
        else:
            hold(row, "daily_cap:" + pr)
            if pr == "mid":
                held_mid.append(row)
            bump("vc_daily_cap_" + pr)
            log.info("volume control: daily_cap:%s held (count %d, pace %.1f): %s", pr, count, p, title[:80])
    # Held items older than 3.5 h can no longer be accepted by the sites: expire them.
    now_utc = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    for r in _kh_rows(conn, "AND skip_reason LIKE 'daily_cap:%' AND extraction_status IN ('ok', 'partial', 'failed', 'held_cap')"):
        if not int(r["ever_published"]) and int(r["id"]) not in kept_ids and _older_than_release_age(r, now_utc):
            conn.execute("UPDATE articles SET extraction_status = 'not_news', skip_reason = ? WHERE id = ?",
                         ("daily_cap_expired:" + str(r["skip_reason"]).split(":", 1)[-1], int(r["id"])))
            held_mid = [h for h in held_mid if int(h["id"]) != int(r["id"])]
            stats["vc_dead_air_expired"] = stats.get("vc_dead_air_expired", 0) + 1
    try:
        rel, state = _dead_air_release(conn, rows, kept_ids, held_mid, region_id, vc, repo_root, now)
        _RUN_STATE.clear()
        _RUN_STATE.update({k: v for k, v in state.items() if v})
        if rel is not None:
            kept_ids.add(int(rel["id"]))
            conn.execute("UPDATE articles SET extraction_status = 'ok', skip_reason = '' WHERE id = ?", (int(rel["id"]),))
            stats["vc_dead_air_release"] = 1
            log.info("volume control: dead-air release of held daily_cap:mid: %s", str(_g(rel, "title"))[:80])
    except Exception as exc:  # never stop the feed
        log.error("dead-air release failed: %s", exc)
    # Restored held items that are not in this output list (e.g. outside the newest N)
    # must not stay "ok", or they would be exported / marked published without a decision.
    for r in _kh_rows(conn, "AND extraction_status IN ('ok', 'partial', 'failed') AND skip_reason LIKE 'daily_cap:%'"):
        if int(r["id"]) not in kept_ids and not int(r["ever_published"]):
            hold(r, str(r["skip_reason"]))
    conn.commit()
    return [row for row in rows if int(row["id"]) in kept_ids], stats


_PEER_OF_RE = re.compile(r"of=peer:([\w-]+):(\d+)")


def _is_recap(title: str, reason: str = "") -> bool:
    from newsfeed.cross_dedup import RECAP_REASONS, is_recap_title

    return (reason or "") in RECAP_REASONS or is_recap_title(title or "")


def _dt_utc(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "").replace("T", " ")[:19])
    except Exception:
        return None
    return dt.replace(tzinfo=timezone.utc)


def _channel_min_chars_for(cfg: dict, repo_root: Path, tg_min: int) -> dict:
    """feed_id -> per-channel Telegram minimum (feeds.yaml tg_min_chars)."""
    try:
        import yaml

        from newsfeed.min_length import channel_min_chars

        feeds_file = (cfg or {}).get("feeds_file") or "feeds.yaml"
        path = Path(feeds_file)
        if not path.is_absolute():
            for base in (Path(__file__).resolve().parent.parent, repo_root, repo_root / "engine"):
                if (base / path).exists():
                    path = base / path
                    break
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        feeds = data.get("feeds") if isinstance(data, dict) else data
        return channel_min_chars(feeds or [], tg_min)
    except Exception as exc:  # default threshold only
        log.debug("per-channel Telegram minimum unavailable: %s", exc)
        return {}


def restore_orphaned_duplicates(conn, cfg: dict, repo_root: Path, now: datetime) -> int:
    """Duplicates whose canonical story was dropped (not_news / volume filters) and was
    never really published as a story become eligible again; the best one per group is
    restored to ok. Duplicates of stories that did go out are never republished."""
    from newsfeed.cross_dedup import peer_dropped

    dropped_peers = peer_dropped(cfg, repo_root)
    rows = conn.execute(
        """
        SELECT id, title, content_len, published_at, dup_of, skip_reason, extraction_status,
               COALESCE(ever_published, 0) AS ever_published, source_url, canonical_url, feed_id,
               content_html, content_text
        FROM articles
        WHERE extraction_status LIKE 'duplicate_%'
          AND datetime(published_at) >= datetime('now', '-3 days')
        """
    ).fetchall()
    by_id = {}

    def local(i):
        if i not in by_id:
            by_id[i] = conn.execute(
                "SELECT id, title, dup_of, skip_reason, extraction_status, COALESCE(ever_published, 0) AS ever_published "
                "FROM articles WHERE id = ?", (int(i),)).fetchone()
        return by_id[i]

    def target_of(r):
        if r["dup_of"]:
            return ("local", int(r["dup_of"]))
        sr = r["skip_reason"] or ""
        m = _PEER_OF_RE.search(sr)
        if m:
            return ("peer", m.group(1), int(m.group(2)))
        m2 = re.search(r"of=(\d+)", sr)
        if m2:
            return ("local", int(m2.group(1)))
        return None

    groups: dict = {}
    for d in rows:
        if int(d["ever_published"] or 0):
            continue
        cur = target_of(d)
        seen = set()
        canon = None
        while cur is not None and len(seen) < 8:
            if cur[0] == "peer":
                e = dropped_peers.get((cur[1], cur[2]))
                canon = ("peer", e)
                break
            if cur[1] in seen:
                break
            seen.add(cur[1])
            c = local(cur[1])
            if c is None:
                break
            st = c["extraction_status"] or ""
            if st.startswith("duplicate_"):
                nxt = target_of(c)
                if nxt is None:
                    canon = ("local", c)
                    break
                cur = nxt
                continue
            canon = ("local", c)
            break
        if canon is None:
            continue
        kind, c = canon
        if c is None:
            continue
        status = (c["status"] if kind == "peer" else c["extraction_status"]) or ""
        reason = (c["skip_reason"] or "")
        title = c["title"] or ""
        if status != "not_news":
            continue
        recap = _is_recap(title, reason)
        if int(c["ever_published"] or 0) and not recap:
            continue  # the canonical story did go out
        if _is_recap(d["title"] or ""):
            continue
        key = (kind, int(c["id"]))
        groups.setdefault(key, []).append(d)
    # 16.12.2026: a duplicate is restored only if it passes the minimum-length rules itself.
    # The canonical copy of an ultra-short post is dropped as not_news:too_short after the
    # length check; restoring its mirror copy here put that short post into the feed for one
    # run (t.me/kupyansk_rva/51214, 108 chars; t.me/citykharkivua/99288, 147 chars).
    out_cfg = (cfg or {}).get("output") or {}
    min_body = int(out_cfg.get("min_body_chars") or 0)
    tg_min = int(out_cfg.get("telegram_min_body_chars") or 0)
    tg_by_feed = None
    if tg_min > 0:
        tg_by_feed = _channel_min_chars_for(cfg, repo_root, tg_min)
    region = str((cfg or {}).get("region_id") or "").lower()

    def passes_length(d) -> bool:
        if min_body <= 0 and tg_min <= 0:
            return True
        from newsfeed.min_length import (body_length, is_telegram_row, min_length_reason,
                                         row_min_chars, telegram_min_length_reason)
        full = conn.execute("SELECT * FROM articles WHERE id = ?", (int(d["id"]),)).fetchone()
        if full is None:
            return False
        full = dict(full)
        html, text = full.get("content_html"), full.get("content_text")
        if html is None and not text:
            return int(full.get("content_len") or 0) >= max(min_body, 1)  # body pruned: raw length
        html, text = html or "", text or ""
        if min_body > 0 and min_length_reason(full.get("title") or "", html, text, min_body):
            return False
        if tg_min > 0 and is_telegram_row(full):
            limit = row_min_chars(full, tg_min, tg_by_feed)
            if telegram_min_length_reason(full.get("title") or "", html, text, limit, min_body):
                return False
        return True

    def rank(d):
        from newsfeed.source_preference import source_rank

        return source_rank(region, d["feed_id"] or "")

    # Only items that could still be output now (same freshness rule as the XML), so an old
    # duplicate never comes back into the feed.
    ret = (cfg or {}).get("feed_retention") or (cfg or {}).get("output") or {}
    fr_minutes = ret.get("max_age_minutes")
    fr_same_day = bool(ret.get("same_calendar_day"))
    fr_days = ret.get("max_age_days")
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(str((cfg or {}).get("default_timezone") or "Europe/Kiev"))

    def is_fresh(d) -> bool:
        from newsfeed.primary_filter import output_freshness_reason

        pub = d["published_at"]
        if fr_minutes or fr_same_day:
            return not output_freshness_reason(pub, now, tz, max_age_minutes=fr_minutes,
                                               same_calendar_day=fr_same_day)
        if fr_days:
            dt = _dt_utc(pub)
            if dt is None:
                return False
            ref = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
            return dt >= ref - timedelta(days=float(fr_days))
        return True

    restored = 0
    for key, members in groups.items():
        members = [m for m in members if is_fresh(m) and passes_length(m)]
        if not members:
            continue
        # Prefer the primary source (OVA / its head / mayor / city council) over district
        # re-posters, then the longest copy.
        best = max(members, key=lambda r: (-rank(r), int(r["content_len"] or 0), -int(r["id"])))
        conn.execute(
            "UPDATE articles SET extraction_status = 'ok', skip_reason = '', dup_of = NULL WHERE id = ?",
            (int(best["id"]),))
        restored += 1
        for m in members:
            if int(m["id"]) != int(best["id"]):
                conn.execute("UPDATE articles SET dup_of = ? WHERE id = ?", (int(best["id"]), int(m["id"])))
        log.info("volume control: restored orphaned duplicate %s: %s", best["id"], str(best["title"])[:80])
    if restored:
        conn.commit()
    return restored


# ------------------------------------------------------------------ dead-air release
# 16.12.2026: if neither feed of a pair (media + primary) has emitted a new item for
# 20 minutes, release the best held daily_cap:mid item of this feed. At most one
# release per 20 minutes per pair (the release time is shared through fp/*.json).
DEAD_AIR = timedelta(minutes=20)
# Sites accept items up to 4 h old: a held item older than 3.5 h is never released.
RELEASE_MAX_AGE = timedelta(hours=3.5)


def _older_than_release_age(row, now: datetime) -> bool:
    dt = _parse(_g(row, "published_at"))
    return dt is not None and now - dt > RELEASE_MAX_AGE
_RUN_STATE: dict[str, Any] = {}
_FEED_XML = {
    "kharkiv": "news_feed.xml",
    "kharkiv-primary": "kharkiv-primary/news_feed.xml",
    "odesa": "odesa/news_feed.xml",
    "odesa-primary": "odesa-primary/news_feed.xml",
    "dnipro": "dnipro/news_feed.xml",
    "dnipro-primary": "dnipro-primary/news_feed.xml",
}


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except Exception:
        return {}


def _feed_last_build(repo_root: Path, region_id: str) -> datetime | None:
    """Bootstrap only: newest <pubDate> in the previously published feed of this region."""
    rel = _FEED_XML.get(region_id)
    if not rel:
        return None
    path = repo_root / rel
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    best = None
    from email.utils import parsedate_to_datetime

    for m in re.finditer(r"<pubDate>([^<]+)</pubDate>", text):
        try:
            d = parsedate_to_datetime(m.group(1).strip())
        except Exception:
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        best = d if best is None or d > best else best
    return best


def _peer_region(region_id: str) -> str:
    r = region_id.lower()
    return r[: -len("-primary")] if r.endswith("-primary") else r + "-primary"


def _last_emit_of(payload: dict, repo_root: Path, region_id: str) -> datetime | None:
    d = _parse(payload.get("last_emit"))
    if d:
        return d
    return _feed_last_build(repo_root, region_id)


def _dead_air_release(conn, rows, kept_ids, held_mid: list, region_id: str, vc: dict,
                      repo_root: Path, now: datetime) -> tuple[Any, dict]:
    """Return (row to release or None, state to persist)."""
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    own_prev = _read_json(repo_root / "fp" / f"{region_id}.json")
    peer_file = str(vc.get("peer_file") or "") or f"fp/{_peer_region(region_id)}.json"
    pp = Path(peer_file)
    if not pp.is_absolute():
        pp = repo_root / pp
    peer_prev = _read_json(pp)
    prev_emit = _parse(own_prev.get("last_emit"))
    new_now = any(int(r["id"]) in kept_ids and not int(_g(r, "ever_published", 0) or 0) for r in rows)
    state = {
        "last_emit": _iso_utc(now) if new_now else (own_prev.get("last_emit") or (prev_emit and _iso_utc(prev_emit))),
        "last_dead_air_release": own_prev.get("last_dead_air_release"),
    }
    if not state["last_emit"]:
        boot = _feed_last_build(repo_root, region_id)
        state["last_emit"] = _iso_utc(boot) if boot else None
    if new_now or not held_mid:
        return None, state
    own_emit = _parse(state["last_emit"])
    peer_emit = _last_emit_of(peer_prev, repo_root, _peer_region(region_id))
    for d in (own_emit, peer_emit):
        if d is not None and now - d < DEAD_AIR:
            return None, state
    releases = [_parse(x) for x in (own_prev.get("last_dead_air_release"), peer_prev.get("last_dead_air_release"))]
    releases = [d for d in releases if d]
    if releases and now - max(releases) < DEAD_AIR:
        return None, state
    fresh = [r for r in held_mid if not _older_than_release_age(r, now)]
    if not fresh:
        return None, state
    best = sorted(fresh, key=lambda r: (str(_g(r, "published_at")), int(_g(r, "content_len", 0) or 0)), reverse=True)[0]
    state["last_emit"] = _iso_utc(now)
    state["last_dead_air_release"] = _iso_utc(now)
    return best, state
