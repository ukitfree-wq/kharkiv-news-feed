"""Generic, non-local topics in regional feeds (user, 10.12.2026).

Example: the Kharkiv regional police channel (@police_kh_region) posted a national
interview «Як штучний інтелект змінює кіберзлочинність: начальник Департаменту
кіберполіції …» with fraud-prevention advice and no Kharkiv angle; 1svobodnyi.kh.ua
published it as «Кіберполіція розповіла, як шахраї використовують ШІ та дипфейки».

An item is dropped (``not_news:generic_topic``) only when BOTH hold:
  * no signal of the feed's region in the title or the lead (first ~600 characters):
    a place / institution from the region's title-keyword list, or a regional demonym;
  * the title or lead is a generic advisory topic: fraud / cyber-fraud warnings and
    explainers, safety reminders and advice («нагадуємо», «як захиститися», «поради»,
    «правила безпеки», «пам'ятка»), national programs / payments explained as how-to.
A local place anywhere in the title or lead keeps the item (local fraud case, local
outage, local service). Operational summaries always stay.
"""
from __future__ import annotations

import logging
import os
import re

log = logging.getLogger(__name__)

_I = re.IGNORECASE

LEAD_CHARS = 600

FRAUD_RE = re.compile(
    r"шахра(?:й|ї|їв|ям|ями|йств|йськ)\w*|кіберполіц\w*|кіберзлочин\w*|кібершахрай\w*|фішинг\w*|"
    r"д[іи]пфейк\w*|шахрайськ\w* (?:схем|дзвінк|повідомленн)\w*",
    _I,
)
ADVISORY_RE = re.compile(
    r"\bяк\s+(?:захиститис|уберегтис|вберегтис|розпізнати|не\s+стати\s+жертв|діяти|поводитис|уникнути)\w*|"
    r"щоб\s+не\s+стати\s+жертв\w*|нагадує\w*|нагадали|рад(?:имо|ять|ить)\b|рекоменд(?:уємо|ують|аці)\w*|"
    r"порад(?:а|и|у|ою|ам|ами)\b|правил\w*\s+(?:\w+\s+)?(?:безпек|поведінк)|"
    r"застереж\w*|будьте\s+(?:обережн|пильн)\w*|що\s+робити,?\s+(?:якщо|коли)|"
    r"не\s+(?:повідомляйте|передавайте|переказуйте)|"
    r"розпов(?:ів|іла|іли)\w*,?\s+як\b|нов\w*\s+(?:загроз|схем)\w*|інтерв['’ʼ]?ю",
    _I,
)
NATIONAL_PROGRAM_RE = re.compile(
    r"\bяк\s+(?:отримати|оформити|подати|зареєструватис)\w*|"
    r"(?:державн|урядов|національн)\w*\s+програм\w*|програм\w*\s+(?:державної\s+)?підтримки",
    _I,
)
# National awareness / prevention campaigns reposted by local councils (11.12.2026): teens lured
# into crimes / sabotage online, «легкі гроші», where to report to the SBU hotline, criminal
# liability by age. Two distinct markers = a generic prevention post.
PREVENTION_MARKERS = (
    re.compile(r"втягу\w*|втягн\w*|залуча\w*|вербу\w*|завербова\w*|вербувальник\w*", _I),
    re.compile(r"підлітк\w*|неповнолітн\w*|школяр\w*|молод\w*|діт(?:ей|и|ям|ьми)\b", _I),
    re.compile(r"диверс\w*|теракт\w*|протиправн\w*\s+діяльн\w*|злочин\w*", _I),
    re.compile(r"легк\w*\s+гроші|швидк\w*\s+(?:заробіт\w*|гроші)|легк\w*\s+заробіт\w*|заробіт\w*\s+в\s+інтернет\w*", _I),
    re.compile(r"кримінальн\w*\s+відповідальн\w*|відповідальн\w*\s+(?:настає|наступає)|незнання\b[^.]{0,80}не\s+звільня\w*", _I),
    re.compile(r"гаряч\w*\s+лінія\s+(?:сбу\s+)?1516|spaly_fsb_bot|чат-?бот\s+@?\w*fsb\w*|1516\b", _I),
    re.compile(r"телеграм-?канал\w*[^.]{0,80}(?:заробіт|роботу|робота)|шукаєте\s+(?:легк|швидк)", _I),
)
# Platforms / programs / campaigns of national scope (Дія.Освіта series, all-Ukrainian online
# courses) promoted by a local administration without a local event.
NATIONAL_PLATFORM_RE = re.compile(
    r"дія\.освіт\w*|освітн\w*\s+серіал\w*|всеукраїнськ\w*\s+(?:онлайн|курс|конкурс|акці|кампані|марафон|вікторин|освітн)\w*"
    r"|національн\w*\s+(?:онлайн|платформ|кампані)\w*|платформ\w*\s+[«\"]?дія\.?\w*|онлайн-курс\w*|відеоурок\w*|безкоштовн\w*\s+(?:онлайн-)?курс\w*",
    _I,
)
# National statistics digests posted by a regional office («256 457 проваджень щодо злочинів
# військових рф в Україні», 11.12.2026): all-Ukraine counts, no region data.
STATS_MARKER_RE = re.compile(
    r"з\s+початку\s+(?:повномасштабн\w*\s+)?(?:вторгнен\w*|війни|агресії)|станом\s+на\s+\d|за\s+(?:весь\s+)?період\s+(?:повномасштабн|війни)"
    r"|(?:загальна\s+)?кількість\s+[^.]{0,50}(?:в\s+Україні|по\s+Україні)|вчинен\w*\s+військов\w*\s+(?:рф|росі)",
    _I,
)
STATS_SCOPE_RE = re.compile(r"в\s+Україні|по\s+Україні|на\s+території\s+України|в\s+Україну|по\s+всій\s+(?:країні|території\s+України)|у\s+всіх\s+регіонах|загальнонаціональн\w*", _I)
BIG_NUMBER_RE = re.compile(r"(?<!\d)\d{1,3}(?:[\u00a0\u202f ]\d{3})+(?!\d)")
# Generic educational / explainer posts of national services (DSNS «Цивільний захист: просто про
# безпеку», «Мобільні укриття: як вони працюють…», 11.12.2026) reposted by local councils.
EXPLAINER_RE = re.compile(
    r"цивільн\w*\s+захист\w*\s*:?\s*просто|рубриц\w*\s+[«\"]|ви\s+дізнаєтес\w*|дізнайтес\w*,?\s+(?:як|що|де)"
    r"|як\s+(?:\w+\s+){0,2}працю\w*\s+та\s+(?:від\s+чого|як)|просто\s+про\s+(?:безпеку|важливе)"
    r"|що\s+таке\s+(?:мобільн\w*\s+)?укритт\w*|як\s+правильно\s+(?:користуватис|поводитис|діяти)\w*",
    _I,
)
OPSUMMARY_RE = re.compile(r"оперативн\w* (?:інформаці|зведенн|дані)", _I)

# Demonyms and regional adjective forms missing from the keyword lists (e.g. «одеських патрульних»).
DEMONYMS = {
    "kharkiv": r"харків['’ʼ]?ян\w*|харківц\w*|слобожан\w*|харківськ\w*",
    "odesa": r"одесит\w*|одеситк\w*|одесц\w*|одеськ\w*",
    "dnipro": r"дніпр['’ʼ]?ян\w*|дніпрян\w*|дніпровськ\w*|дніпропетровськ\w*"
              # adjective forms of oblast places (16.12.2026): «Криворізькі гвардійці…»
              r"|криворіз[ьк]\w*|нікопольськ\w*|павлоградськ\w*|кам['’ʼ]?янськ\w*|марганецьк\w*|синельниківськ\w*|самарівськ\w*",
    "lviv": r"львів['’ʼ]?ян\w*|львівц\w*|львівськ\w*",
}

_PLACES: dict[str, object] = {}


def _region_id() -> str:
    try:
        from newsfeed.config import load_config

        cfg = load_config()
        return str(cfg.get("region_id") or "kharkiv")
    except Exception:  # noqa: BLE001
        return "kharkiv"


def region_family(region_id: str) -> str:
    rid = (region_id or "").lower()
    for fam in DEMONYMS:
        if rid.startswith(fam):
            return fam
    return ""


def _places():
    key = os.environ.get("NEWSFEED_CONFIG", "")
    if key in _PLACES:
        return _PLACES[key]
    compiled = None
    try:
        from newsfeed.config import ROOT, load_config
        from newsfeed.keywords import compile_keywords, load_title_guards, load_title_keywords

        cfg = load_config()
        files: list[str] = []
        guards: list[str] = []
        fp = cfg.get("forward_places") or {}
        files += list(fp.get("keywords_files") or [])
        guards += list(fp.get("guards_files") or [])
        if not files and cfg.get("title_keywords_file"):
            files.append(cfg["title_keywords_file"])
            if cfg.get("title_keyword_guards_file"):
                guards.append(cfg["title_keyword_guards_file"])
        kws: list[str] = []
        gs: list[str] = []
        for f in files:
            p = ROOT / f
            if p.is_file():
                kws.extend(load_title_keywords(p))
        for f in guards:
            p = ROOT / f
            if p.is_file():
                gs.extend(load_title_guards(p))
        if kws:
            compiled = compile_keywords(kws, gs)
    except Exception:  # noqa: BLE001
        compiled = None
    _PLACES[key] = compiled
    return compiled


def _keyword_hit(text: str) -> bool:
    from newsfeed.keywords import apply_guards, normalize_match_text

    comp = _places()
    if not comp or not text:
        return False
    norm = normalize_match_text(text)
    norm, _ = apply_guards(norm, comp)
    return any(rx.search(norm) for _kw, rx in comp)


_FOOTER_LINE_RE = re.compile(r"^(?:(?:telegram|facebook|instagram|youtube|tiktok|website|viber|twitter|x)\b[\s|•·,/-]*)+$", _I)
_SIGNATURE_RE = re.compile(r"адміністраці|міськ\w*\s+рад|сільськ\w*\s+рад|селищн\w*\s+рад|громад|управлінн|департамент|відділ", _I)


def _strip_signature(lines: list[str]) -> list[str]:
    """Drop the trailing «Telegram Facebook …» footer and a one-line organisation signature
    («Балаклійська міська військова адміністрація»): the sender is not what the post is about."""
    out = list(lines)
    while len(out) > 2 and _FOOTER_LINE_RE.match(out[-1]):
        out.pop()
    if len(out) > 2 and len(out[-1].split()) <= 8 and not re.search(r"[.!?:;…]$", out[-1]) and _SIGNATURE_RE.search(out[-1]):
        out.pop()
    return out


def lead_of(title: str, text: str) -> str:
    lines = _strip_signature([l.strip() for l in (text or "").splitlines() if l.strip()])
    t = " ".join((title or "").split())
    if lines and " ".join(lines[0].split()).rstrip(" .:") == t.rstrip(" .:"):
        lines = lines[1:]
    return " ".join(lines)[:LEAD_CHARS]


def has_region_signal(title: str, text: str, region_id: str | None = None) -> bool:
    head = f"{title or ''}\n{lead_of(title, text)}"
    if _keyword_hit(head):
        return True
    fam = region_family(region_id or _region_id())
    dem = DEMONYMS.get(fam)
    return bool(dem and re.search(rf"(?<!\w)(?:{dem})", head, _I))


def generic_topic_reason(title: str, text: str, region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:generic_topic'."""
    title = title or ""
    if OPSUMMARY_RE.search(title):
        return ""
    head = f"{title}\n{lead_of(title, text)}"
    fraud = bool(FRAUD_RE.search(head))
    advisory = bool(ADVISORY_RE.search(head))
    program = bool(NATIONAL_PROGRAM_RE.search(title))
    prevention = sum(1 for rx in PREVENTION_MARKERS if rx.search(head)) >= 3 and bool(
        PREVENTION_MARKERS[0].search(head) or PREVENTION_MARKERS[3].search(head) or PREVENTION_MARKERS[5].search(head))
    platform = bool(NATIONAL_PLATFORM_RE.search(head))
    stats = bool(STATS_MARKER_RE.search(head) and STATS_SCOPE_RE.search(head) and len(BIG_NUMBER_RE.findall(head)) >= 2)
    explainer = bool(EXPLAINER_RE.search(head))
    generic = prevention or platform or stats or explainer or (fraud and advisory) or (advisory and bool(re.search(r"безпек|правил|порад|пам['’ʼ]?ятк|нагадує", head, _I))) \
        or program
    if not generic:
        return ""
    if has_region_signal(title, text, region_id):
        return ""
    return "not_news:generic_topic"


# Recurring entertainment rubrics («Пісня неділі на «Одеса News»: …», «Пісня тижня …»,
# «Недільна пісня в Odessa News: …»), 13.12.2026: a weekly song / clip / poem pick with an
# embedded video, not news. The outlet's name in the headline is a region signal, so this
# check runs before (and independently of) the region check. Only the headline label at the
# start of the title counts, so news about songs, concerts or releases stays.
_PERIOD = (r"(?:неділ[ія]|недел[ия]|воскресенья|дня|тижня|недели|місяця|месяца|суботи|субботы|"
           r"понеділка|понедельника|ранку|утра|вечора|вечера|п['’ʼ]?ятниц[іи]|вихідних|выходных)")
_MEDIA = r"(?:пісн[яію]|песн[яию]|кліп|клип|трек|хіт|хит|відеокліп|вірш|стихотворение|композиці[яї])"
_LABEL_SEP = r"\s*[»”\"\]]?\s*(?:[:：—–\-|(«\"]|\s+(?:на|в|у|від|от|з|с)\s|$)"
RUBRIC_TITLE_RE = re.compile(
    rf"^\s*[«\"\[]?\s*(?:"
    rf"{_MEDIA}\s+{_PERIOD}"
    rf"|(?:недільн|воскресн|суботн)\w*\s+{_MEDIA}"
    rf"|(?:музичн|музыкальн)\w*\s+рубрик\w*"
    rf"|рубрик\w*\s+[«\"]?\s*{_MEDIA}"
    rf"|(?:song|track|video)\s+of\s+the\s+(?:day|week)"
    rf"){_LABEL_SEP}",
    _I,
)
# Source URL slugs of the same on.od.ua rubric (older posts used other headline wording).
RUBRIC_URL_RE = re.compile(
    r"/(?:pisnya|pesnya|pisni)-(?:nedili|nedeli|voskresenya|voskreseniya|dnya|tyzhnya|tyzhden)(?:-|/|$)",
    _I,
)


def entertainment_rubric_reason(title: str, url: str = "") -> str:
    """'' to keep, else 'not_news:entertainment_rubric'."""
    if RUBRIC_TITLE_RE.search(title or ""):
        return "not_news:entertainment_rubric"
    if url and RUBRIC_URL_RE.search(url):
        return "not_news:entertainment_rubric"
    return ""



# Routine daily scheduled power-outage timetables (ГПВ / графіки погодинних відключень),
# 13.12.2026. Each site builds its own daily outage-schedule article every morning, so the
# daily ГПВ posts (Oblenergo Telegram channels, e.g. @kharkivenergy «За вказівкою НЕК
# "Укренерго" … будуть діяти графіки погодинних відключень (ГПВ)» + queues 1.1–6.2, their
# community reposts, and media rewrites «Графік відключень світла … на 13 грудня») are
# dropped (``not_news:scheduled_outage``). Kept: emergency / unplanned outages (ГАВ, аварійні,
# екстрені, стабілізаційні відключення), outages from strikes, weather or equipment
# failures, planned repair works with address lists, restoration news, digests and explainers
# about the schedules.
# Emergency / unplanned / repair outages in the headline: always kept.
EMERGENCY_TITLE_RE = re.compile(
    r"\bс?гав\b|аварійн\w*|аварийн\w*|екстрен\w*|экстренн\w*|стабілізаційн\w*|стабилизационн\w*"
    r"|ремонт\w*|негод\w*|ожелед\w*|буреві\w*|через\s+(?:сніг|погод\w*|вітер|вітру)"
    r"|\d[\d\s]*\s+адрес|адрес\w*\s+будинк|графік\w*\s+(?:\S+\s+){0,3}?не\s+ді(?:ють|ятимуть|ятиме)",
    _I)
# Stories about the schedules as a topic (explainers, digests, trends), not the timetable.
META_TITLE_RE = re.compile(
    r"чому|поясн\w*|хто\s+(?:встановлює|складає)|плутанин\w*|гумор|як\s+працює|версій\s+графіка|скаржаться"
    r"|google|гугл\w*|пошуков\w*\s+тренд|підсумк\w*|повертаємось|повертаються|правил\w*\s+відключен"
    r"|систем\w*\s+сповіщен|нагадуванн\w*|сповіщенн\w*|не\s+за\s+графіком|куди\s+(?:скаржитись|скаржитися|звертатися)",
    _I)
DIGEST_TITLE_RE = re.compile(
    r"^\s*(?:одеса|харків|дніпро|львів|кам.янське|кривий\s+ріг)\s+(?:сьогодні|\d{1,2}\s+\w+)\s*[:,]", _I)

_SCHED = r"(?:графік|график)\w*"
_OUT = r"(?:відключен|вимкнен|отключен|знеструмлен)\w*"
_POW = r"(?:світл\w*|електроенерг\w*|електрик\w*|електропостачан\w*|електрики)"
_ELEC_CTX = r"світл|електроенерг|електрик|електропостач|відключ|вимкнен|знеструм|гпв|черг|підчерг|обленерго|дтек|цек|yasno"
_NON_ELEC = r"\bвод[аиуою]\b|водопостач|водовідвед|\bгаз\b|газу|газопостач|опаленн|автобус|трамва|тролейбус|поїзд|маршрут|руху|робот|прийом|канікул"

TITLE_SCHEDULE_RE = re.compile(
    rf"{_SCHED}\s+(?:погодинн\w*\s+|почасов\w*\s+|індивідуальн\w*\s+)?{_OUT}"
    rf"|{_SCHED}\s+{_POW}"
    rf"|\bгпв\b"
    rf"|(?:погодинн|почасов)\w*\s+(?:відключен|вимкнен)\w*"
    rf"|(?:як|коли|де|чи|які)\s+(?:\S+\s+){{0,7}}?(?:вимикатимуть|відключатимуть|вимикатиметься|відключатиметься|не\s+буде|вимкнуть|відключать|діють)\s+(?:\S+\s+){{0,3}}?(?:світло|електроенергі\w*|електрик\w*|графік\w*)"
    rf"|коли\s+не\s+буде\s+світла|світло\s+(?:\S+\s+){{0,6}}?за\s+графік\w*|без\s+світла\s+(?:до|більше)\s+[\d,]+\s+годин"
    rf"|до\s+[\d,]+\s+годин\s+без\s+(?:світла|електрики)"
    rf"|(?:світло|електроенергі\w*)\s+(?:\S+\s+){{0,4}}?(?:\d{{1,2}}\s+\w+|сьогодні|завтра)\s*:\s*(?:розклад|графік)"
    rf"|розклад\s+(?:цек|дтек)|які\s+черги\s+відключень"
    rf"|(?:відключенн|вимкненн)\w*\s+{_POW}\s+(?:\S+\s+){{0,6}}?(?:графік|розклад)\w*"
    rf"|оновленн\w*\s+графіка\s+(?:\S+\s+){{0,2}}?(?:від\s+)?(?:\S*обленерго|дтек|цек)"
    rf"|без\s+світла:\s+(?:\S+\s+){{0,4}}?графік\w*"
    rf"|обленерго\s+(?:\S+\s+){{0,3}}?(?:оновил|змінил|скоригувал|опублікувал|оприлюднил)\w*\s+{_SCHED}"
    rf"|(?:оновлен|оновлення|змін\w*|скоригован|уточнен)\w*\s+(?:\S+\s+){{0,2}}?{_SCHED}\w*(?:\s+\S+){{0,4}}?\s+(?:відключ|світл|електроенерг|вимкнен)",
    _I)

BODY_GPV_RE = re.compile(
    r"графік\w*\s+погодинн\w*\s+(?:відключен|вимкнен)\w*|\bгпв\b|погодинн\w*\s+(?:відключен|вимкнен)\w*\s+(?:електроенерг\w*|світла)",
    _I)
QUEUE_RE = re.compile(r"(?<!\d)[1-6]\.[12](?!\d)")
EMERGENCY_BODY_RE = re.compile(
    r"аварійн\w*\s+(?:відключ|вимкн|знеструм|графік)|графік\w*\s+аварійн|екстрен\w*\s+(?:відключ|вимкн|знеструм)|\bс?гав\b|стабілізаційн\w*",
    _I)


# 16.12.2026: routine timetables worded without «графік» («До трьох періодів без світла:
# відключення ДТЕК і ЦЕК на 16 грудня для Кам'янського», «які черги будуть без світла»).
PERIODS_SCHEDULE_RE = re.compile(
    r"(?:до\s+)?(?:\d+|двох|трьох|чотирьох|п['’ʼ]?яти|шести)\s+період\w*\s+без\s+(?:світла|електроенерг\w*|електрики)"
    r"|(?:відключенн|вимкненн)\w*\s+(?:\S+\s+){0,2}?(?:дтек|цек|обленерго|yasno)\b(?:\s+(?:і|та|й)\s+(?:дтек|цек|обленерго|yasno)\b)?"
    r"\s+(?:\S+\s+){0,2}?(?:на\s+)?(?:\d{1,2}\s+\w+|сьогодні|завтра)"
    r"|(?:які|чий)\s+черг\w*\s+(?:\S+\s+){0,4}?без\s+(?:світла|електроенерг\w*)"
    r"|черг\w*\s+(?:\S+\s+){0,3}?(?:будуть|буде|залишаться)\s+без\s+(?:світла|електроенерг\w*)",
    _I)


def scheduled_outage_reason(title: str, text: str = "", url: str = "") -> str:
    title = (title or "").strip()
    text = text or ""
    if PERIODS_SCHEDULE_RE.search(title) and not (
        EMERGENCY_TITLE_RE.search(title) or META_TITLE_RE.search(title) or DIGEST_TITLE_RE.search(title)
        or re.search(r"поверн\w*\s+(?:світл|електро)|віднов\w*\s+(?:світл|електропостач)|атак|обстріл|удар", title, _I)
    ):
        return "not_news:scheduled_outage"
    if EMERGENCY_TITLE_RE.search(title) or META_TITLE_RE.search(title) or DIGEST_TITLE_RE.search(title):
        return ""
    if TITLE_SCHEDULE_RE.search(title):
        if re.search(_ELEC_CTX, title, _I) or re.search(r"blackout|vidkl|grafik|hrafik", url or "", _I):
            if re.search(_NON_ELEC, title, _I) and (not re.search(_POW, title, _I) or not re.search(r"графік|график|черг|погодинн|розклад", title, _I)):
                return ""
            return "not_news:scheduled_outage"
    head = text[:1500]
    if BODY_GPV_RE.search(head) and len(set(QUEUE_RE.findall(text))) >= 6 and not EMERGENCY_BODY_RE.search(text[:400]):
        return "not_news:scheduled_outage"
    return ""


def multi_region_reason_safe(title: str, text: str) -> str:
    from newsfeed.region_scope import multi_region_reason

    return multi_region_reason(title, text)


def backfill_generic_topics(conn, rows) -> int:
    """Re-apply the generic-topic, entertainment-rubric and routine outage-schedule rules to
    stored feed candidates (all regional feeds)."""
    from newsfeed.store import update_article

    changed = 0
    for r in rows:
        keys = r.keys()
        title = (r["title"] if "title" in keys else "") or ""
        text = (r["content_text"] if "content_text" in keys else "") or ""
        url = " ".join(str(r[k] or "") for k in ("source_url", "canonical_url") if k in keys)
        reason = (entertainment_rubric_reason(title, url) or scheduled_outage_reason(title, text, url)
                  or generic_topic_reason(title, text)
                  or multi_region_reason_safe(title, text) or legal_explainer_reason(title, text)
                  or origin_only_reason(title, text)
                  or national_results_reason(title, text)
                  or national_decision_reason(title, text)
                  or mental_health_psa_reason(title, text)
                  or national_non_local_reason(title, text, html=(r["content_html"] if "content_html" in keys else "") or ""))
        if not reason:
            continue
        update_article(conn, int(r["id"]), {"extraction_status": "not_news", "skip_reason": reason})
        changed += 1
        log.info("generic topic: left out: %s", title[:90])
    if changed:
        conn.commit()
    return changed


# ---------------------------------------------------------------------------
# General / national news in the Kharkiv and Odesa feeds (14.12.2026)
# ---------------------------------------------------------------------------
# (a) National legal explainers of the service centres of the Ministry of Interior:
#     «Чи можна отримати або обміняти посвідчення водія за довіреністю: роз'яснення Головного
#     сервісного центру МВС» (odesa-primary, web-gunp-odesa id 1066). Dropped when the TITLE is
#     such an explainer (ГСЦ / сервісний центр МВС, or «роз'яснення» / «чи можна…» about
#     documents, licences, registration) and neither the title nor the text names a local event.
# (b) Origin-only tie: «Аккерманець Василь Ломаченко повертається на ринг…» (odesa,
#     bessarabiainform id 4946). The TITLE starts with a demonym of the region («Аккерманець»,
#     «Одесит», «Харків'янин»…) or «Уродженець X», the event is outside the region (no local
#     place / located-in-region phrase elsewhere in the title), and the story is not local
#     crime / court / fallen-soldier / resident news.
# Both run only when region_scope.general_rules_enabled() (Kharkiv, Odesa).

LEGAL_EXPLAINER_TITLE_RE = re.compile(
    r"(?:головн\w*\s+)?сервісн\w*\s+центр\w*\s+мвс|\bгсц\s+мвс\b|\bгсц\b",
    _I,
)
LEGAL_QUESTION_TITLE_RE = re.compile(r"роз['’ʼ]?ясненн\w*|^\s*[«\"]?чи\s+(?:можна|потрібно|треба)\b", _I)
LEGAL_TOPIC_RE = re.compile(
    r"посвідченн\w*\s+воді\w*|водійськ\w*\s+посвідченн\w*|права\s+воді\w*|техпаспорт\w*"
    r"|реєстраці\w*\s+(?:транспортн|авто|автомоб|тз)\w*|перереєстраці\w*|номерн\w*\s+знак\w*"
    r"|законодавств\w*|порядок\s+(?:оформленн|отриманн|видач)\w*|довіреніст\w*|за\s+довіреністю"
    r"|документ\w*|субсиді\w*|пенсі\w*|паспорт\w*",
    _I,
)
LOCAL_EVENT_RE = re.compile(
    r"відкри\w*|запрацю\w*|працю\w*|графік\s+робот\w*|черг\w*|ремонт\w*|переїха\w*|віднов\w*"
    r"|затрима\w*|викрил\w*|обшук\w*|підозр\w*|суд\w*|хабар\w*|дтп|аварі\w*|пожеж\w*|обстріл\w*|атак\w*",
    _I,
)


def legal_explainer_reason(title: str, text: str, region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:legal_explainer'."""
    from newsfeed.region_scope import general_rules_enabled

    if not general_rules_enabled(region_id):
        return ""
    title = title or ""
    if not (LEGAL_EXPLAINER_TITLE_RE.search(title)
            or (LEGAL_QUESTION_TITLE_RE.search(title)
                and re.search(r"посвідченн\w*\s+воді\w*|водійськ\w*\s+посвідченн\w*|техпаспорт\w*|номерн\w*\s+знак\w*|"
                              r"реєстраці\w*\s+(?:транспортн\w*|авто\w*)|перереєстраці\w*\s+(?:транспортн\w*|авто\w*)", title, _I))):
        return ""
    full = f"{title}\n{text or ''}"
    if not LEGAL_TOPIC_RE.search(full):
        return ""
    # A local event (a service centre opened / works / was searched in the region) keeps the item.
    if has_region_signal(title, text, region_id) and LOCAL_EVENT_RE.search(full):
        return ""
    if has_region_signal(title, "", region_id) and not re.search(r"роз['’ʼ]?ясненн|чи\s+можна", title, _I):
        return ""
    return "not_news:legal_explainer"


_ORIGIN_DEMONYM = {
    "kharkiv": r"харків['’ʼ]?ян(?:ин|ка|ці|ець)\w*|харківчан\w*|ізюмч\w*|лозівч\w*|чугуїв\w*|куп['’ʼ]?янч\w*|богодухів\w*",
    "odesa": r"одесит\w*|одеситк\w*|аккерман(?:ець|ц\w*|к\w*)|ізмаїльч\w*|ізмаїл(?:ець|ьц)\w*|болград\w*ець|чорномор(?:ець|ц)\w*|"
             r"білгород-дністров\w*|южнен\w*|подільчан\w*|роздільнян\w*|бессараб(?:ець|ц)\w*",
    # adjective forms (криворізьк…) are local, not "origin only" (16.12.2026)
    "dnipro": r"дніпрян(?:ин|ка|и|ець)\w*|дніпрянц\w*|криворіж(?:ець|ц|анк)\w*|нікопольц\w*|нікопольчан\w*|"
              r"павлоградц\w*|павлоградк\w*|кам['’ʼ]?янчан\w*|марганч\w*|самарівц\w*",
}
ORIGIN_PREFIX_RE = re.compile(
    r"^\s*[«\"]?(?:уроджен(?:ець|ка|ці)|уродженн\w*|родом\s+з|земляк\w*|наш\w*\s+земляк\w*)\b", _I)
OUTSIDE_EVENT_RE = re.compile(
    r"ринг\w*|бо(?:й|ю|ї|єм)\b|поєдин\w*|матч\w*|турнір\w*|чемпіонат\w*|суперник\w*|концерт\w*|"
    r"прем['’ʼ]?єр\w*|шоу\b|фільм\w*|серіал\w*|лас-вегас\w*|за\s+кордоном|у\s+сша|у\s+європі",
    _I,
)
LOCAL_STORY_RE = re.compile(
    r"засудж?\w*|суд\w*|вирок\w*|підозр\w*|затрим\w*|звинувач\w*|кримінальн\w*|шахрай\w*|вбив\w*|убив\w*|"
    r"загин\w*|поліг\w*|поліг|на\s+щиті|полегли\w*|геро(?:й|я|єві|ї)\b|захисник\w*|військов\w*|боєць|бійц\w*|"
    r"поранен\w*|постражда\w*|врятува\w*|допомож\w*|зник\w*|помер\w*|похова\w*|вшанув\w*|пам['’ʼ]?ят\w*",
    _I,
)
_LOCATED_OWN = {
    "kharkiv": r"(?:у|в|на|до)\s+(?:місті\s+)?харк\w*",
    "odesa": r"(?:у|в|на|до)\s+(?:місті\s+)?(?:одес\w*|одещин\w*|аккерман\w*|ізмаїл\w*|болград\w*|чорноморськ\w*|бессараб\w*)",
    "dnipro": r"(?:у|в|на|до)\s+(?:місті\s+)?(?:дніпр\w*|дніпропетровщин\w*|кривом\w*\s+роз\w*|кривий\s+ріг|нікопол\w*|павлоград\w*|кам['’ʼ]?янськ\w*|марганц\w*|самар\w*)",
}


def origin_only_reason(title: str, text: str, region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:origin_only'."""
    from newsfeed.region_scope import general_rules_enabled

    if not general_rules_enabled(region_id):
        return ""
    from newsfeed.keywords import normalize_match_text

    fam = region_family(region_id or _region_id())
    dem = _ORIGIN_DEMONYM.get(fam)
    if not dem:
        return ""
    t = " ".join((title or "").split())
    m = re.match(rf"^\s*[«\"]?(?:{dem})(?!\w)", t, _I)
    if not m:
        om = ORIGIN_PREFIX_RE.match(t)
        if not om:
            return ""
        # «Уродженець Ізмаїла …»: the origin place must be local
        if not has_region_signal(t[: om.end() + 40].split(":")[0], "", region_id) and not re.search(dem, t[:om.end() + 40], _I):
            return ""
        m = om
    rest = t[m.end():]
    if LOCAL_STORY_RE.search(t):
        return ""
    # Any other local place / located-in-region phrase in the rest of the title = local event.
    if has_region_signal(rest, "", region_id):
        return ""
    if not OUTSIDE_EVENT_RE.search(f"{rest}\n{lead_of(title, text)}"):
        return ""
    return "not_news:origin_only"


# National company / agency leadership results (14.12.2026, Kharkiv + Odesa only).
# «Людмила Кіндер підбила підсумки 100 днів на чолі «Газорозподільних мереж України»»
# (kharkiv-primary, tg-gas-oblast id 1476): a national company's results, reposted by the Kharkiv
# branch channel; the only local word is the source line «Харківської філії». Dropped when the
# TITLE names a national organisation and a results / strategy / leadership summary, and the
# title names no place of the region. Local events of those companies keep a local place in the
# title («Харківська філія…», «у Харкові…») and stay.
NATIONAL_ORG_TITLE_RE = re.compile(
    r"мереж\w*\s+україни|нафтогаз\w*|укренерго|укрзалізниц\w*|укргідроенерго|енергоатом\w*|укргазвидобуванн\w*"
    r"|оператор\w*\s+(?:газотранспортн\w*\s+систем\w*|гтс)|укрпошт\w*|укравтодор\w*|агентств\w*\s+відновлення"
    r"|держмолодьжитл\w*|пенсійного\s+фонду\s+україни|податков\w*\s+служб\w*\s+україни|\bгрму\b",
    _I,
)
NATIONAL_RESULTS_TITLE_RE = re.compile(
    r"підсумк\w*|підби(?:в|ла|ли)\b|\d+\s+дн(?:ів|і)\b|результат\w*\s+(?:робот|діяльност)\w*|звіт\w*"
    r"|стратегі\w*|трансформаці\w*|пріоритет\w*|плани\s+(?:компані|на)\w*|на\s+чолі",
    _I,
)

def national_results_reason(title: str, text: str = "", region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:national_results'. Title-only."""
    from newsfeed.region_scope import general_rules_enabled

    if not general_rules_enabled(region_id):
        return ""
    title = title or ""
    if not (NATIONAL_ORG_TITLE_RE.search(title) and NATIONAL_RESULTS_TITLE_RE.search(title)):
        return ""
    if has_region_signal(title, "", region_id):
        return ""
    return "not_news:national_results"


# National-authority decisions (14.12.2026, Kharkiv + Odesa only).
# «На виконання рішення РНБО Уряд затвердив механізм реалізації програми «Державні маршрути
# підтримки»» (kharkiv-primary, tg-berestyn-rva id 1652): a Cabinet decision for 29 cities in ten
# regions, reposted by local administrations. Dropped when the TITLE is a decision of a national
# authority (Уряд / Кабмін / КМУ / Верховна Рада / РНБО / Президент / Зеленський / a ministry +
# затвердив / ухвалив / підписав / присвоїв / указ / постанова / закон / програма ...), or the title
# or the lead's first sentence counts cities / regions («29 міст», «десяти регіонах», N >= 2),
# AND neither the title nor the lead's first sentence names a place of the region. A local place
# anywhere in the title keeps the item, so «... нашому землякові з села Шийківка ...» stays, as do
# local officials' items («ОВА / Синєгубов / Терехов ...») that name the region.
NATIONAL_AUTHORITY_RE = re.compile(
    r"(?<!\w)(?:уряд\w*|кабмін\w*|кму|верховн\w*\s+рад\w*|рнбо|президент\w*|зеленськ\w*|мін(?:істр|істерств)\w*|"
    r"мінекономік\w*|мінсоц\w*|міносвіт\w*|мінфін\w*|міненерго|міноборон\w*|мінрозвитк\w*|мінцифр\w*)(?!\w)",
    _I,
)
NATIONAL_DECISION_RE = re.compile(
    r"затверд\w*|ухвал\w*|підпис\w*|присво\w*|постанов\w*|указ\w*|закон\w*|рішенн\w*|програм\w*|"
    r"запровад\w*|ввів|ввела|ввели|схвал\w*|дозволив\w*|виділ\w*|направ\w*|спрям\w*",
    _I,
)
_CNT = (r"(?:[2-9]|[1-9]\d|дв(?:ох|а)|три|трьох|чотири|чотирьох|п['’ʼ]ят(?:ь|и)|шість|шести|сім|семи|вісім|восьми|"
        r"дев['’ʼ]ят(?:ь|и)|десят(?:ь|и))")
MANY_PLACES_RE = re.compile(
    rf"(?<!\w){_CNT}\s+(?:\w+\s+)?(?:міст|містах|містам|регіон(?:ів|ах|и)|област(?:ей|ях|і))(?!\w)", _I)
LOCAL_OFFICIAL_RE = re.compile(
    r"(?<!\w)(?:ова|мва|рва|синєгубов\w*|терехов\w*|ли(?:ис|с)ак\w*|голова\s+(?:ова|мва|обласн\w*)|"
    r"міськ\w*\s+голов\w*|обласн\w*\s+(?:рад\w*|військов\w*\s+адміністрац\w*))(?!\w)", _I)


def _first_sentence(title: str, text: str) -> str:
    lead = lead_of(title, text)
    m = re.search(r"[.!?](?:\s|$)", lead)
    return lead[: m.end()] if m else lead[:200]


def national_decision_reason(title: str, text: str = "", region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:national_decision'."""
    from newsfeed.region_scope import general_rules_enabled

    if not general_rules_enabled(region_id):
        return ""
    title = " ".join((title or "").split())
    first = _first_sentence(title, text)
    decision = bool(NATIONAL_AUTHORITY_RE.search(title) and NATIONAL_DECISION_RE.search(title))
    many = bool(MANY_PLACES_RE.search(title) or MANY_PLACES_RE.search(first))
    if not (decision or many):
        return ""
    if LOCAL_OFFICIAL_RE.search(title):
        return ""
    if has_region_signal(title, "", region_id) or has_region_signal(first, "", region_id):
        return ""
    return "not_news:national_decision"


# ---------------------------------------------------------------------------
# National «Ти як?» mental-health PSA cards (17.12.2026).
# t.me/odesaoda/18299 «Календар каже: ще працювати й працювати, а внутрішній стан вимагає
# мандаринів…» is a seasonal wellness card of the all-Ukrainian mental health programme
# «Ти як?» (first lady's initiative, Coordination Centre of the Cabinet / Mental Health UA),
# posted by the Odesa OVA as its own post (no forward label), with 441 chars of body, above
# the channel's 400-char Telegram minimum. The Odesa OVA's own channel name in the
# «Джерело:» line is not a local signal. Dropped (not_news:mental_health_psa) in the Kharkiv,
# Odesa and Dnipro feeds (media and primary) when the post carries the campaign branding and
# no place / institution / official of the feed's region. Local events held under the
# programme (e.g. t.me/od_mva/5577, a training supported by the Odesa MVA) name the region
# and stay. Lviv is exempt, like the other generic-non-local rules.
# ---------------------------------------------------------------------------
MENTAL_PSA_FAMILIES = {"kharkiv", "odesa", "dnipro"}

_MH_BRAND_RE = re.compile(
    r"mental\s*health\s*ua"
    r"|супровід\s+розробк\w*\s+та\s+впровадженн\w*\s+всеукраїнськ\w*\s+програм\w*\s+ментальн\w*\s+здоров"
    r"|всеукраїнськ\w*\s+програм\w*\s+ментальн\w*\s+здоров[\u02bc'’`]?\w*\s*[«\"“]?\s*ти\s+як"
    r"|(?:^|[\n.!?…]\s*)ти\s+як\s*[?？]",
    _I | re.MULTILINE,
)
_MH_SOURCE_LINE_RE = re.compile(r"(?:^|\s)джерело\s*:.*$", _I | re.MULTILINE)
_MH_LOCAL_OFFICIALS = {
    "kharkiv": r"синєгубов\w*|терехов\w*|гололобов\w*",
    "odesa": r"кіпер\w*|лисак\w*",
    "dnipro": r"ганж\w*|філатов\w*|вілкул\w*|лукашук\w*",
}


def mental_health_psa_reason(title: str, text: str, region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:mental_health_psa' for a generic national «Ти як?» PSA card."""
    from newsfeed.region_scope import has_own_signal

    # The Lviv and world configs have no region_id and fall back to "kharkiv": tell them
    # apart by their config path.
    cfg_path = os.environ.get("NEWSFEED_CONFIG", "").replace("\\", "/").lower()
    if "regions/lviv/" in cfg_path or "regions/world/" in cfg_path:
        return ""
    rid = (region_id or _region_id() or "").lower()
    fam = region_family(rid)
    if fam not in MENTAL_PSA_FAMILIES:
        return ""
    full = f"{title or ''}\n{text or ''}"
    if not _MH_BRAND_RE.search(full):
        return ""
    body = _MH_SOURCE_LINE_RE.sub(" ", full)
    if has_own_signal(body, rid) or has_region_signal(title or "", body, rid):
        return ""
    off = _MH_LOCAL_OFFICIALS.get(fam)
    if off and re.search(rf"(?<!\w)(?:{off})", body, _I):
        return ""
    return "not_news:mental_health_psa"


# ---------------------------------------------------------------------------
# National government / ministry decisions with no local angle (17.12.2026).
# t.me/kharkivoda/33894 «Уряд удосконалив порядок бронювання військовозобов'язаних»
# (Kharkiv primary) is a national Cabinet decision reposted by the Kharkiv OVA; the
# older national_decision rule missed it because «удосконалив» is not a decision verb
# and it only reads the title. Dropped (not_news:national_non_local) in the Kharkiv,
# Odesa and Dnipro PRIMARY feeds when the post is about a national authority
# (government, parliament, president, a ministry, Дія) or links a national
# ministry domain, and neither the title nor the body names a place / institution /
# official of the feed's region (only the «Джерело:» footer is ignored; a trailing
# local administration signature such as «Балаклійська міська військова адміністрація» counts). Air-raid alerts, strikes and local emergencies are never
# touched. Lviv and world are exempt; the media feeds keep their title keyword filter.
# ---------------------------------------------------------------------------
NATIONAL_NON_LOCAL_FAMILIES = {"kharkiv", "odesa", "dnipro"}

_NNL_AUTHORITY_RE = re.compile(
    r"(?<!\w)(?:уряд(?:у|ом|і|ові)?|кабмін\w*|кабінет\w*\s+міністрів|кму|"
    r"верховн\w*\s+рад\w*|парламент\w*|президент\w*|зеленськ\w*|"
    r"міністерств\w*|міністр\w*|мінекономік\w*|мінекономрозвитк\w*|моз|мон|мінсоц\w*|мінветеранів|"
    r"мінфін\w*|мін['’ʼ`]?юст\w*|мінцифр\w*|міненерго|міноборони|мінрозвитк\w*|мвс|рнабо|рнбо|"
    r"держ(?:авн\w*\s+)?служб\w*\s+\w+\s+україни"
    # National agencies syndicated by regional police / DSNS / SBU / prosecutor sites and
    # channels (17.12.2026: od.npu.gov.ua reposted the Lviv meeting of the Головне слідче
    # управління Нацполіції, «У Нацполіції визначили пріоритети…»).
    r"|нацполіці\w*|національн\w*\s+поліці\w*|головн\w*\s+слідч\w*\s+управлінн\w*"
    r"|дснс\s+україни|державн\w*\s+служб\w*\s+(?:україни\s+)?з\s+надзвичайн\w*\s+ситуац\w*"
    r"|(?:офіс\w*\s+)?генеральн\w*\s+прокурор\w*|офіс\w*\s+генпрокурор\w*"
    r"|служб\w*\s+безпеки\s+україни|сбу)(?!\w)"
    r"|(?<!\w)(?:портал\w*|застосун\w*|застосунок|додат(?:ок|ку)|сервіс\w*|у|на|через|в)\s+[«\"]?дія(?!\w)"
    r"|(?<!\w)дія\s*[.\n]"
    r"|\b(?:me|kmu|moz|mon|rada|president|msp|mva|thedigital|diia|mvs|mod|minjust|mof|minvet|mil)\.gov\.ua\b",
    _I | re.MULTILINE,
)
_NNL_DOMAIN_RE = re.compile(
    r"\b(?:me|kmu|moz|mon|rada|president|msp|mva|thedigital|diia|mvs|mod|minjust|mof|minvet)\.gov\.ua\b", _I)

# Urgent alerts / strikes / emergencies: never dropped by this rule.
_NNL_EMERGENCY_RE = re.compile(
    r"повітрян\w*\s+тривог|відбій\s+тривог|\bвідбій\b|загроз\w*\s+(?:застосуванн|удару|ракетн|балістичн|авіа|каб|бпла|шахед)|"
    r"рух\s+(?:ворожих\s+)?(?:бпла|ракет|шахед)|в\s+укриття|укритт\w*|вибух\w*|влучан\w*|приліт\w*|прильот\w*|"
    r"обстріл\w*|артобстріл|шахед\w*|\bбпла\b|\bкаб(?:и|ів|ами)?\b|ракетн\w*\s+(?:удар|небезпек|атак)\w*|"
    r"балістик\w*|атак\w*\s+(?:ворог|рф|росі)|ворож\w*\s+(?:атак|удар|дрон)\w*|"
    r"надзвичайн\w*\s+ситуац|евакуац\w*|рятувальник\w*\s+(?:працю|ліквід)\w*",
    _I,
)

_NNL_SOURCE_LINE_RE = re.compile(r"(?:^|\s)джерело\s*:.*$", _I | re.MULTILINE)

_NNL_LOCAL_OFFICIALS = {
    "kharkiv": r"синєгубов\w*|терехов\w*|гололобов\w*",
    "odesa": r"кіпер\w*|лисак\w*",
    "dnipro": r"ганж\w*|філатов\w*|вілкул\w*|лукашук\w*",
}
# Locative / genitive forms of oblast places that the keyword lists spell differently
# (the Kharkiv list has «Золочові», posts write «у Золочеві»).
_NNL_LOCAL_EXTRA = {
    "kharkiv": r"золочев\w*|золочів\w*",
    # Odesa primary channels of hromadas missing from the 539-word Odesa list:
    # «Таїрівської громади» / «Таїровської», «Маяківській громаді», «с. Маяки».
    "odesa": r"таїр(?:ов|ів)\w*|маяківськ\w*|маяк(?:и|ах|ами|ам)?",
    "dnipro": r"",
}


def _nnl_strip_footer(text: str) -> str:
    # Only the «Джерело: …» attribution is ignored: a trailing organisation signature such as
    # «Балаклійська міська військова адміністрація» marks a local administration's own notice
    # (balakleyamer/42138, the hromada registry outage) and counts as a local signal.
    return _NNL_SOURCE_LINE_RE.sub(" ", text or "")


def national_non_local_reason(title: str, text: str, region_id: str | None = None,
                             html: str = "") -> str:
    """'' to keep, else 'not_news:national_non_local'."""
    from newsfeed.region_scope import has_own_signal

    cfg_path = os.environ.get("NEWSFEED_CONFIG", "").replace("\\", "/").lower()
    if "regions/lviv/" in cfg_path or "regions/world/" in cfg_path:
        return ""
    rid = (region_id or _region_id() or "").lower()
    # Primary feeds only (kharkiv-primary, odesa-primary, dnipro-primary).
    if "primary" not in rid and "primary" not in cfg_path:
        return ""
    fam = region_family(rid)
    if fam not in NATIONAL_NON_LOCAL_FAMILIES:
        return ""
    title = title or ""
    body = _nnl_strip_footer(text or "")
    full = f"{title}\n{body}"
    links = " ".join(re.findall(r"href=[\"']([^\"']+)", html or ""))
    national = bool(_NNL_AUTHORITY_RE.search(full) or _NNL_DOMAIN_RE.search(full)
                    or _NNL_DOMAIN_RE.search(links) or _NNL_DOMAIN_RE.search(text or ""))
    # An event explicitly set in another oblast / big city («у Львові», «на Волині») in the
    # title or lead, on any primary source (web / RSS included), with no local signal.
    other_place = False
    if not national:
        from newsfeed.region_scope import _located_in_other

        other_place = bool(_located_in_other(fam).search(f"{title}\n{lead_of(title, body)}"))
    if not national and not other_place:
        return ""
    if _NNL_EMERGENCY_RE.search(title) or OPSUMMARY_RE.search(title):
        return ""
    # Alerts often have no title of their own: check the first lines of the body.
    if _NNL_EMERGENCY_RE.search(body[:200]) and re.search(
            r"тривог|укритт|вибух|загроз|увага|\bвідбій", body[:200], _I):
        return ""
    if has_own_signal(full, rid) or has_region_signal(title, body, rid):
        return ""
    off = _NNL_LOCAL_OFFICIALS.get(fam)
    if off and re.search(rf"(?<!\w)(?:{off})", full, _I):
        return ""
    extra = _NNL_LOCAL_EXTRA.get(fam)
    if extra and re.search(rf"(?<!\w)(?:{extra})", full, _I):
        return ""
    return "not_news:national_non_local"
