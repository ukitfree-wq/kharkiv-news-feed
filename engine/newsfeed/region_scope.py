"""Region-scope rules for primary-source feeds (official Telegram channels), 11.12.2026.

Two failure modes seen on 1svobodnyi.kh.ua (kharkiv-primary):
  * a NATIONAL channel read with a text filter (@SBUkr, `require_text_re`) passed a
    Lviv / Kyiv story because «Харківської» appeared once, deep in the body («уродженці
    Харківської та Запорізької областей»);
  * a local council / MVA reposted a post that is not about its region at all.

Rules (all conservative: a post that names the feed's own region or one of its places
is never dropped by ``other_region_reason``):

``national_scope_ok``  for channels with ``require_text_re`` / ``require_region_places``:
    the region signal must stand in the title or the opening ~300 characters. A signal
    only deeper in the body counts when the title and lead name no other oblast / big city.
``other_region_reason``  for every primary feed: the title or lead names another oblast /
    big city and the whole post (title + body) has no place or demonym of this region
    -> ``not_news:other_region``.
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

_I = re.IGNORECASE | re.UNICODE

HEAD_CHARS = 300  # title + opening of the post
LEAD_CHARS = 600

# Other oblasts / big cities. Occupied / front-line oblasts (Донеччина, Луганщина, Крим) are left
# out on purpose: regional shelling summaries name them next to the home region.
_OTHER = {
    "kyiv": r"(?<!\w)київ(?!\w)|києв\w*|київщин\w*|київськ\w*\s+област\w*",
    "lviv": r"львівщин\w*|львівськ\w*\s+област\w*|(?<!\w)львів(?!\w)|львов\w*|львівськ\w*\s+(?:міськ\w*\s+)?рад\w*",
    "odesa": r"одещин\w*|одеськ\w*\s+област\w*|(?<!\w)одес[аиіуо]\w?(?!\w)|одеськ\w*\s+міськ\w*",
    "kharkiv": r"харківщин\w*|харківськ\w*\s+област\w*|(?<!\w)харків(?!\w)|харков\w*|харківськ\w*\s+міськ\w*",
    "dnipro": r"дніпропетровщин\w*|дніпропетровськ\w*\s+област\w*|дніпровськ\w*\s+(?:міськ|област)\w*|(?<!\w)дніпр[оау](?!\w)|дніпрі",
    "zaporizhzhia": r"запоріжж\w*|запорізьк\w*",
    "mykolaiv": r"миколаївщин\w*|миколаївськ\w*\s+област\w*|(?:м\.|місто|у|в|до|із|з|біля)\s*микола[їє]в(?:і|а|у)?(?!\w)",
    "poltava": r"полтавщин\w*|полтавськ\w*\s+област\w*|(?:м\.|місто|у|в|до|із|з|біля)\s*полтав[аиіу](?!\w)",
    "sumy": r"сумщин\w*|сумськ\w*\s+област\w*|(?:м\.|місто|у|в|до|із|з|біля)\s*суми?(?:ах)?(?!\w)(?<!\bсум)",
    "chernihiv": r"чернігівщин\w*|чернігівськ\w*\s+област\w*|(?<!\w)чернігов\w*|(?<!\w)чернігів(?!\w)",
    "kherson": r"херсонщин\w*|херсонськ\w*\s+област\w*|(?<!\w)херсон\w*",
    "vinnytsia": r"вінниччин\w*|вінницьк\w*\s+област\w*|(?<!\w)вінниц\w*",
    "zhytomyr": r"житомирщин\w*|житомирськ\w*\s+област\w*|(?<!\w)житомир\w*",
    "cherkasy": r"черкащин\w*|черкаськ\w*\s+област\w*|(?<!\w)черкас\w*",
    "rivne": r"рівненщин\w*|рівненськ\w*\s+област\w*",
    "volyn": r"волин[іь]\w*|волинськ\w*\s+област\w*|(?<!\w)луцьк\w*",
    "ternopil": r"тернопільщин\w*|тернопільськ\w*\s+област\w*|(?<!\w)тернопіл\w*",
    "khmelnytskyi": r"хмельниччин\w*|хмельницьк\w*\s+област\w*",
    "ivano": r"івано-франківщин\w*|івано-франківськ\w*|прикарпатт\w*",
    "zakarpattia": r"закарпатт\w*|закарпатськ\w*\s+област\w*|ужгород\w*",
    "chernivtsi": r"буковин\w*|чернівецьк\w*\s+област\w*|(?<!\w)чернівц\w*",
    "kirovohrad": r"кіровоградщин\w*|кіровоградськ\w*\s+област\w*|кропивницьк\w*",
}

# Which entries of _OTHER are the region itself, by feed family.
_OWN = {"kharkiv": {"kharkiv"}, "odesa": {"odesa"}, "dnipro": {"dnipro"}, "lviv": {"lviv"}}

# Cities of other oblasts (Kyiv satellite towns, industrial centres...). Left out: names that
# double as Kharkiv / Odesa villages or common words (Павлоград, Коростень, Вознесенськ...).
_OTHER_CITIES = {
    "kyiv": r"бровар\w*|борисп[іо]л\w*|біл\w*\s+церкв\w*|білоцерків\w*|ірпін\w*|ірпен\w*|(?<!\w)буч[аіу](?!\w)|васильк[іо]в\w*|обух[іо]в\w*|фастів\w*|вишгород\w*|бо(?:ро)?дянк?\w*|боярк?\w*|переяслав\w*",
    "lviv": r"дрогобич\w*|стрий\w*|самбір\w*|червоноград\w*|трускав\w*",
    "dnipro": r"крив\w*\s+р[іо]г\w*|криворіз\w*|кам['’ʼ]?янськ\w*|(?<!\w)нікопол\w*",
    "zaporizhzhia": r"мелітопол\w*|бердянськ\w*|енергодар\w*",
    "poltava": r"кременчу\w*|лубн\w*|миргород\w*",
    "chernihiv": r"(?<!\w)ніжин\w*|прилук\w*",
    "cherkasy": r"(?<!\w)уман[іьюя]\w*",
    "zakarpattia": r"мукачев\w*|берегов(?:е|ого|ому|им|ім)(?!\w)",
    "donetsk": r"маріупол\w*|краматорськ\w*|слов['’ʼ]?янськ\w*|бахмут\w*",
    "luhansk": r"сєвєродонецьк\w*|лисичанськ\w*",
}

_COMPILED: dict[str, re.Pattern] = {}


def _others_re(family: str) -> re.Pattern:
    if family not in _COMPILED:
        own = _OWN.get(family, set())
        pats = [p for k, p in _OTHER.items() if k not in own] + [p for k, p in _OTHER_CITIES.items() if k not in own]
        _COMPILED[family] = re.compile("|".join(f"(?:{p})" for p in pats), _I)
    return _COMPILED[family]


def other_regions_named(text: str, family: str) -> list[str]:
    return sorted({m.group(0).lower() for m in _others_re(family).finditer(text or "")})


def _lines_after_title(title: str, text: str) -> str:
    from newsfeed.generic_topics import lead_of

    return lead_of(title, text)


def head_of(title: str, text: str, chars: int = HEAD_CHARS) -> str:
    return f"{title or ''}\n{_lines_after_title(title, text)[:chars]}"


def has_own_signal(text: str, region_id: str | None = None) -> bool:
    """A place / institution / demonym of the feed's region anywhere in ``text``."""
    from newsfeed.generic_topics import DEMONYMS, _region_id, region_family
    from newsfeed.primary_filter import mentions_region_place

    if mentions_region_place(text):
        return True
    dem = DEMONYMS.get(region_family(region_id or _region_id()))
    return bool(dem and re.search(rf"(?<!\w)(?:{dem})", text or "", _I))


# A visit / meeting / delegation held in another oblast (11.12.2026: the Kurylivka community
# officials met the Sykhiv district administration in Lviv). Kept when the post names the region
# itself (oblast / city level), so «Харків представив на форумі в Києві» and the oblast head
# negotiating in Kyiv for Kharkiv stay.
VISIT_RE = re.compile(
    r"зустр[іи]\w*|візит\w*|відрядж\w*|делегац\w*|форум\w*|конференц\w*|стажуван\w*|обмін\w*\s+досвід\w*"
    r"|побратим\w*|знайомств\w*|співпрац\w*|меморандум\w*|поїздк\w*|робоч\w*\s+візит|навчальн\w*\s+(?:тур|візит)",
    _I,
)
# Region-level names (oblast / big city) of the feed's own region, by family.
_OWN_LEVEL = {
    "kharkiv": r"харків\w*|харков\w*|слобожан\w*",
    "odesa": r"одес\w*|одещин\w*|бессараб\w*",
    "dnipro": r"дніпр\w*|дніпропетровщин\w*",
    "lviv": r"льв[іо]в\w*",
}
_LOC_CACHE: dict[str, re.Pattern] = {}


def _located_in_other(family: str) -> re.Pattern:
    if family not in _LOC_CACHE:
        own = _OWN.get(family, set())
        pats = "|".join(f"(?:{p})" for d in (_OTHER, _OTHER_CITIES) for k, p in d.items() if k not in own)
        _LOC_CACHE[family] = re.compile(rf"(?<!\w)(?:у|в|до|по|на|під)\s+(?:місті\s+|м\.\s*)?(?:{pats})", _I)
    return _LOC_CACHE[family]


def out_of_region_event(title: str, text: str, region_id: str | None = None) -> bool:
    from newsfeed.generic_topics import _region_id, region_family

    fam = region_family(region_id or _region_id())
    level = _OWN_LEVEL.get(fam)
    if not level:
        return False
    head = f"{title or ''}\n{_lines_after_title(title, text)[:LEAD_CHARS]}"
    full = f"{title or ''}\n{text or ''}"
    if not (VISIT_RE.search(head) and _located_in_other(fam).search(head)):
        return False
    return not re.search(rf"(?<!\w)(?:{level})", full, _I)


def other_region_reason(title: str, text: str, region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:other_region' / 'not_news:out_of_region_event'."""
    from newsfeed.generic_topics import _region_id, region_family

    rid = region_id or _region_id()
    fam = region_family(rid)
    head = f"{title or ''}\n{_lines_after_title(title, text)[:LEAD_CHARS]}"
    if not other_regions_named(head, fam):
        return ""
    if has_own_signal(f"{title or ''}\n{text or ''}", rid):
        return "not_news:out_of_region_event" if out_of_region_event(title, text, rid) else ""
    return "not_news:other_region"


def _mask_region_guards(s: str) -> str:
    """Blank the region's exclusion-guard phrases (e.g. «Подільський районний суд міста Києва»
    is not Odesa-oblast Подільськ) before a national channel's ``require_text_re`` is matched.
    18.12.2026: pgo_gov_ua/41738 (Vienna murder, tried by Kyiv's Podilskyi district court)
    reached the Odesa primary feed through the bare ``подільськ`` alternative."""
    try:
        from newsfeed.keywords import apply_guards, normalize_match_text
        from newsfeed.primary_filter import _forward_places

        comp = _forward_places()
        if not comp or not getattr(comp, "guards", None):
            return s or ""
        masked, _ = apply_guards(normalize_match_text(s or ""), comp)
        return masked
    except Exception:  # noqa: BLE001
        return s or ""


def national_scope_ok(title: str, text: str, require_re: str = "", region_places: bool = False,
                      region_id: str | None = None) -> bool:
    """For national channels: does the region signal belong to what the post is about?"""
    from newsfeed.generic_topics import _region_id, region_family
    from newsfeed.primary_filter import mentions_region_place

    def hit(s: str) -> bool:
        ok = False
        if region_places:
            ok = mentions_region_place(s)
        if not ok and require_re:
            try:
                ok = bool(re.search(require_re, _mask_region_guards(s), _I))
            except re.error:
                ok = True
        return ok

    full = f"{title or ''}\n{text or ''}"
    if not hit(full):
        return False
    if hit(head_of(title, text)):
        return True
    fam = region_family(region_id or _region_id())
    head = f"{title or ''}\n{_lines_after_title(title, text)[:LEAD_CHARS]}"
    return not other_regions_named(head, fam)


def backfill_region_scope(conn, rows, feeds: list[dict], region_id: str | None = None) -> int:
    """Re-apply the scope rules to stored feed candidates; rejects become ``not_news``."""
    from newsfeed.store import update_article

    by_id = {f.get("id"): f for f in feeds if (f.get("type") or "") == "telegram"}
    changed = 0
    for r in rows:
        keys = r.keys()
        feed = by_id.get(r["feed_id"] if "feed_id" in keys else None)
        if feed is None:
            continue
        title = (r["title"] if "title" in keys else "") or ""
        text = (r["content_text"] if "content_text" in keys else "") or ""
        reason = ""
        req = feed.get("require_text_re") or ""
        rp = bool(feed.get("require_region_places"))
        if (req or rp) and not national_scope_ok(title, text, req, rp, region_id):
            reason = "off_region"
        if not reason:
            reason = other_region_reason(title, text, region_id)
        if not reason:
            continue
        update_article(conn, int(r["id"]), {"extraction_status": "not_news", "skip_reason": reason})
        changed += 1
        log.info("region scope: %s: %s", reason, title[:90])
    if changed:
        conn.commit()
    return changed


# ---------------------------------------------------------------------------
# Multi-region roundups in the TITLE (14.12.2026), Kharkiv and Odesa feeds only
# ---------------------------------------------------------------------------
# «Харківщина серед семи областей, де через обстріли немає світла» (nakypilo, state id 5441) is a
# nationwide summary, not a Kharkiv story. Only the TITLE is checked, and only for a counted
# roundup phrase: «серед N областей», «та ще в N областях», «у N областях / регіонах»
# (N >= 2), «в ряді областей». Lead text is not matched (it produced false positives such as
# «серед трьох східних регіонів», «в трьох областях»). Titles that list oblasts by name
# («Аварійні відключення … у Сумській, Полтавській та Харківській областях») stay.
# Dnipro / Lviv: not enabled (planned 17.12.2026).
_NUM = (r"(?:[2-9]|1\d|двох|трьох|чотирьох|п['’ʼ]яти|шести|семи|восьми|дев['’ʼ]яти|десяти|"
        r"одинадцяти|дванадцяти)")
_ADJ = r"(?:\w*(?:них|ніх|них|нiх)\s+)?"
_REG = rf"{_ADJ}(?:област(?:ей|ях|і|ь)|регіон(?:ів|ах|и))"
MULTI_REGION_TITLE_RE = re.compile(
    rf"(?<!\w)серед\s+(?:ще\s+)?{_NUM}\s+(?:інших\s+)?{_REG}(?!\w)"
    rf"|(?<!\w)(?:та|і|й)\s+ще\s+(?:(?:в|у)\s+)?{_NUM}\s+(?:інших\s+)?{_REG}(?!\w)"
    rf"|(?<!\w)(?:в|у)\s+{_NUM}\s+(?:інших\s+)?{_REG}(?!\w)"
    rf"|(?<!\w)(?:в|у)\s+ряді\s+(?:інших\s+)?(?:областей|регіонів)(?!\w)",
    _I,
)


def general_rules_enabled(region_id: str | None = None) -> bool:
    """The 14.12.2026 general-news rules run only for Kharkiv and Odesa (incl. *-primary)."""
    import os

    from newsfeed.generic_topics import region_family

    if region_id is None:
        # Read the configured region_id WITHOUT the "kharkiv" fallback: Dnipro and Lviv configs
        # have no region_id and must stay unaffected.
        try:
            from newsfeed.config import load_config

            region_id = str(load_config().get("region_id") or "")
        except Exception:  # noqa: BLE001
            region_id = ""
        if not region_id and not os.environ.get("NEWSFEED_CONFIG"):
            region_id = "kharkiv"  # default config (engine/config.yaml) is the Kharkiv feed
    return region_family(region_id) in ("kharkiv", "odesa", "dnipro")


def multi_region_reason(title: str, text: str = "", region_id: str | None = None) -> str:
    """'' to keep, else 'not_news:multi_region'."""
    if not general_rules_enabled(region_id):
        return ""
    return "not_news:multi_region" if MULTI_REGION_TITLE_RE.search(title or "") else ""
