"""Kharkiv city vs oblast detection for the daily-cap city priority (31.12.2026).

Used by volume_control.apply_caps for the Kharkiv feeds only: city mid items are
ranked ahead of non-city mid items when the daily budget is filled.
Suburbs (Pisochyn, Kulynychi, ...) count as oblast unless the item is clearly
about Kharkiv city itself.
"""
import re
_I = re.IGNORECASE

def _norm(s):
    s = (s or '').lower()
    for c in "’ʼ‘`":
        s = s.replace(c, "'")
    return s

OBLAST_CHANNELS = {"tg-izium-mva", "tg-izium-rva", "tg-kupiansk-mva", "tg-kupiansk-rva", "tg-chuhuiv-mva",
                   "tg-chuhuiv-rva", "tg-chuhuiv-rada", "tg-bohodukhiv-rva", "tg-bohodukhiv-rada", "tg-lozova-rva",
                   "tg-lozova-head", "tg-berestyn-rva", "tg-balakliia-mva", "tg-derhachi-mva", "tg-borova",
                   "tg-kurylivka", "tg-liubotyn", "tg-donetska-rada", "tg-kindrashivka", "tg-pisochyn",
                   "tg-oleksiivka", "tg-zlatopil-head", "tg-valky", "tg-zolochiv", "tg-oblrada",
                   "tg-kharkivoda", "tg-synegubov"}
CITY_CHANNELS = {"tg-metro", "tg-cityrada", "tg-terekhov", "tg-gas-city", "tg-vodokanal",
                 "tg-teploseti", "tg-park", "tg-zoo", "city-culture"}

_OBL = re.compile(
    r"харківщин|харьковщин|харківськ(?:ий|ого|ому|а|ої|ій|у|им)\s+(?:обл|ова|ода|рва|район)|обласн|област(?!ун)|облрад|облдержадмін"
    r"|\b(?:вовчан|волчан|куп'ян|купян|ізюм|изюм|чугу|чуго|лозов|лозів|люботин|мереф|дергач|богоду|златоп|балакл|берестин|красноград"
    r"|зміїв|змієв|змиев|барвінк|валк|водолаз|водолаг|сахновщ|кегич|зачепил|печеніг|печенег|дворіч|борів|боров|золочів|золочев|липц|липець"
    r"|циркун|пісочин|песочин|безлюдів|покотил|коротич|солониців|кулинич|роган|козач\w*\s+лопан|приколот|коломак|есхар|кочеток"
    r"|близнюк|велик\w*\s+бурлук|старий\s+салтів|малоданилів|височан|баба[їя]|руські\s+тишки|черкаськ\w*\s+лозов)"
    r"|громад[аиіуою]?(?![а-яіїєґ])|громадах|громадам|передміст|сільськ\w*\s+рад|селищн\w*\s+рад|\bрва\b|\bова\b|синєгуб|синегуб",
    _I)

_CITY = re.compile(
    r"\bхарків(?![а-яіїєґ])|\bхаркова\b|\bхаркові\b|\bхарковом\b|\bхаркову\b|\bхарьков(?:а|е|у|ом)?\b"
    r"|\bметро(?!політен\w*\s+міст)|терехов|салтів|салтов|\bхтз\b|\bхтрз\b"
    r"|олексіївк|холодногір|холодн(?:а|ій|у|ої)\s+гор|немишлян|основ'ян|основян|нов(?:а|ій|у|ої)\s+баварі|новобавар"
    r"|шевченківськ\w*\s+район|київськ\w*\s+район|слобідськ\w*\s+район|індустріальн\w*\s+район"
    r"|журавл|павлов\w*\s+пол|клочків|пушкінськ|майдан\w*\s+свободи|сад\w*\s+шевченка|парк\w*\s+горького"
    r"|держпром|госпром|харківтепломереж|харківводоканал|харківелектротранс|металіст(?!ич)|каразін"
    r"|тролейбус|трамва|п'ятихатк|(?<![а-яіїєґ])лопанськ|сумськ(?:а|ій|ою|у|ої)(?![а-яіїєґ])(?!\s+(?:обл|напрям|кордон))",
    _I)
_ADJ = re.compile(r"харківськ|харків'ян|харківян", _I)
_NEAR = re.compile(r"(?:під|біля|поблизу|навколо|околицях|передмісті)\s+харков\w*", _I)

def city_scope(title, text="", feed_id=""):
    """'city' | 'oblast' | 'other'. Title decides; lead only if the title has no marker."""
    t = _NEAR.sub(" nearby ", _norm(title))
    t = re.sub(r"громадськ\w*", " public ", t)
    t = re.sub(r"облашт\w*", " arrange ", t)
    fid = str(feed_id or "")
    obl = bool(_OBL.search(t))
    rest = _OBL.sub(" ", t)
    city = bool(_CITY.search(rest))
    if obl and not city:
        return "oblast"
    if city:
        return "city"
    if _ADJ.search(t) and not obl:
        return "city"
    if fid in OBLAST_CHANNELS and not re.search(r"\b(?:у|в)\s+харкові\b|\bм\.\s*харк", t):
        return "oblast"
    lead = _NEAR.sub(" nearby ", _norm(" ".join((text or "").split())[:300]))
    lead = re.sub(r"громадськ\w*", " public ", lead)
    obl_l = bool(_OBL.search(lead))
    city_l = bool(_CITY.search(_OBL.sub(" ", lead)))
    if obl_l and not city_l:
        return "oblast"
    if city_l:
        return "city"
    if fid in CITY_CHANNELS:
        return "city"
    return "other"
