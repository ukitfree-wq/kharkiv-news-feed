"""Attack-wave clustering and the 20:00 daily incident chronicle (feed side).

Attack wave (decisions 16.12.2026): incident items of a region (all districts, Telegram and
media, main and primary feeds; short held posts included) with no gap longer than 20 minutes
form one wave. Thin steps (<300 chars) are never emitted on their own and published items are
not changed. After 20 min of quiet (or 120 min after the start of a very long wave) ONE
structured summary item is emitted, only in the primary feed (kharkiv-primary, odesa-primary,
dnipro-primary; Lviv: its only feed). Its link/guid is derived from region + Kyiv time of the
earliest incident, so main and primary feeds compute the same id. No nf:story_id, no plugin change.

Daily chronicle: at 20:00 Kyiv each primary feed (kharkiv-primary, odesa-primary,
dnipro-primary) emits one synthetic item with that day's incident reports
(00:00-20:00), short held ones included, deduplicated across mirror channels.
It stays in the feed for at least 6 hours. No LLM.

Everything here is recomputed from the state DB on every run, so re-runs are
idempotent. Synthetic items are never written to the articles table.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from zoneinfo import ZoneInfo

from newsfeed.min_length import INCIDENT_MIN_CHARS, body_length, is_incident_report

log = logging.getLogger(__name__)
KYIV = ZoneInfo("Europe/Kyiv")

FAMILIES = {
    "kharkiv": "kharkiv", "kharkiv-primary": "kharkiv",
    "odesa": "odesa", "odesa-primary": "odesa",
    "dnipro": "dnipro", "dnipro-primary": "dnipro",
    "lviv": "lviv",
}
CHRONICLE_FEEDS = {"kharkiv-primary", "odesa-primary", "dnipro-primary"}
CHRONICLE_REGION = {"kharkiv-primary": "Харківщини", "odesa-primary": "Одещини",
                    "dnipro-primary": "Дніпропетровщини"}
MONTHS_GEN = ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня",
              "серпня", "вересня", "жовтня", "листопада", "грудня"]
WAVE_GAP = timedelta(minutes=60)
WAVE_KEEP = timedelta(hours=3)          # wave item stays in the feed this long after its last item
CHRONICLE_KEEP = timedelta(hours=6)
SITE = "https://ukitfree-wq.github.io/kharkiv-news-feed"

_ATTACK_RE = re.compile(
    r"ворож\w*\s+(?:\w+\s+)?(?:удар|атак|обстріл|дрон|бпла)\w*|ворог\w*\s+(?:\w+\s+){0,3}?(?:завда|атакува|обстріля|вдари|атакува)\w*"
    r"|росі[йя]\w*\s+(?:\w+\s+)?(?:атак|удар|обстріл)\w*|атак\w*\s+(?:ворога|росіян|рф|росії)"
    r"|обстріл\w*|\bудар(?:у|ом|ів|и|ах)?\b|влучанн\w*|влучи\w*|поцілив|прильот\w*|приліт\w*"
    r"|\b(?:шахед|геран[ьі]|бпла|fpv|фпв|каб|ракет)\w*|атакува\w*|атакують|під\s+завал",
    re.I,
)
# Not a fresh strike: daily summaries, consequences shown later, air-raid alerts, front-line reports.
_NOT_WAVE_RE = re.compile(
    r"за\s+добу|минулої\s+доби|протягом\s+доби|оперативна\s+інформація|вчора|позавчора|відбили|відбив\w*"
    r"|повітрян\w*\s+тривог|загроза\s+ворожої|відбій|компенсац|попроща|ппо\b|знешкод"
    r"|наслідк|показали\s+руйнуванн|комунальн\w*\s+(?:служб|працівник)|усува\w*\s+наслідк|пуск\w*\s+каб|каб\w*\s+не\s+фіксу"
    r"|загроза\s+(?:\w+\s+){0,2}(?:бпла|удар)"
    r"|за\s+тиждень|підсумки\s+тижня|укренерго|графік\w*\s+погодинн|як\s+триває\s+евакуац|вечірн\w*\s+атак|минула\s+доба",
    re.I,
)
_SKIP_REASONS = ("recap", "alert", "forward:", "empty_article", "filtered_keyword", "too_old", "off_region", "greeting", "protocol",
                 "link_menu", "kh_event", "kh_feature", "advertorial")
_BAD_STATUS = {"filtered_keyword", "too_old", "advertorial", "attachment_only", "empty_article"}

KH_DISTRICTS = {
    "Індустріальний": r"індустріальн", "Немишлянський": r"немишлянськ", "Салтівський": r"салтівськ|салтівц",
    "Київський": r"київськ\w*\s+район|київському\s+районі", "Шевченківський": r"шевченківськ\w*\s+район",
    "Слобідський": r"слобідськ\w*\s+район", "Основ'янський": r"основ['’ʼ]?янськ",
    "Новобаварський": r"новобаварськ", "Холодногірський": r"холодногірськ",
}


def _dt(v) -> datetime | None:
    if not v:
        return None
    s = str(v).strip().replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        try:
            d = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _norm(s: str) -> str:
    s = (s or "").lower().replace("’", "'").replace("ʼ", "'")
    s = re.sub(r"[^\w\s']", " ", s)
    return " ".join(s.split())


def _clean_text(title: str, text: str) -> str:
    t = " ".join((text or "").split())
    if not t:
        t = " ".join((title or "").split())
    # Telegram footers / channel signatures.
    t = re.sub(r"\s*(Підписатися|Підписуйтесь|Надіслати новину)\b.*$", "", t, flags=re.I)
    return t.strip()


def is_wave_incident(title: str, text: str, status: str = "", skip_reason: str = "") -> bool:
    """Fresh attack / strike / casualty report (not a recap, alert or front-line item)."""
    st = (status or "").lower()
    sr = (skip_reason or "").lower()
    if st in _BAD_STATUS or any(k in sr for k in _SKIP_REASONS):
        return False
    t = title or ""
    if _NOT_WAVE_RE.search(t):
        return False
    blob = t + " " + (text or "")[:300]
    if not _ATTACK_RE.search(blob):
        return False
    return is_incident_report(t, text or "") or bool(_ATTACK_RE.search(t))


def is_chronicle_incident(title: str, text: str, status: str = "", skip_reason: str = "") -> bool:
    st = (status or "").lower()
    sr = (skip_reason or "").lower()
    if st in _BAD_STATUS or any(k in sr for k in ("alert", "filtered_keyword", "too_old", "off_region",
                                                   "greeting", "protocol", "link_menu", "advertorial")):
        return False
    if re.search(r"повітрян\w*\s+тривог|загроза\s+ворожої|відбій", title or "", re.I):
        return False
    return is_incident_report(title or "", text or "")


# ------------------------------------------------------------------ loading
_COLS = ("id, feed_id, title, canonical_url, source_url, publisher, published_at, fetched_at, "
         "extraction_status, skip_reason, content_html, content_text, content_len, lead_image, "
         "images_json, dup_of, COALESCE(ever_published,0) AS ever_published")


def load_local(conn, since: datetime) -> list[dict]:
    rows = conn.execute(
        f"SELECT {_COLS} FROM articles WHERE datetime(COALESCE(published_at, fetched_at)) >= datetime(?)",
        (since.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["key"] = f"L{d['id']}"
        out.append(d)
    return out


def peer_files(cfg: dict, repo_root: Path) -> list[tuple[str, Path]]:
    cd = cfg.get("cross_dedup") or {}
    res = []
    for peer in cd.get("peers") or []:
        p = Path(peer.get("file") or "")
        if not p.is_absolute():
            p = repo_root / p
        res.append((str(peer.get("name") or "peer"), p))
    return res


def load_peer_incidents(cfg: dict, repo_root: Path) -> list[dict]:
    out = []
    for name, p in peer_files(cfg, repo_root):
        if not p.is_file():
            continue
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("wave: unreadable peer file %s: %s", p, exc)
            continue
        for e in payload.get("incidents") or []:
            if not isinstance(e, dict):
                continue
            d = dict(e)
            d["key"] = f"P:{name}:{e.get('id')}"
            d["peer"] = name
            d["content_html"] = ""
            out.append(d)
    return out


def incidents_export(conn, hours: float = 30, now: datetime | None = None) -> list[dict]:
    """Incident rows (short held ones included) for the peer feed's wave / chronicle."""
    since = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
    out = []
    for d in load_local(conn, since):
        t, txt = d.get("title") or "", d.get("content_text") or ""
        if not (is_wave_incident(t, txt, d.get("extraction_status"), d.get("skip_reason"))
                or is_chronicle_incident(t, txt, d.get("extraction_status"), d.get("skip_reason"))):
            continue
        html_ = d.get("content_html") or ""
        out.append({
            "id": int(d["id"]), "feed_id": d.get("feed_id") or "", "title": t,
            "url": d.get("canonical_url") or d.get("source_url") or "",
            "publisher": d.get("publisher") or "", "published_at": d.get("published_at") or d.get("fetched_at") or "",
            "extraction_status": d.get("extraction_status") or "", "skip_reason": d.get("skip_reason") or "",
            "content_text": txt[:3000], "body_len": body_length(html_, txt) if (html_ or txt) else 0,
            "lead_image": d.get("lead_image") or "", "ever_published": int(d.get("ever_published") or 0),
        })
    return out


def add_incidents_to_export(conn, path: Path, now: datetime | None = None) -> None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        payload["incidents"] = incidents_export(conn, now=now)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:
        log.error("wave: incidents export failed: %s", exc)


# ------------------------------------------------------------------ helpers
def _item_dt(d: dict) -> datetime | None:
    return _dt(d.get("published_at")) or _dt(d.get("fetched_at"))


def _len(d: dict) -> int:
    if d.get("body_len") is not None and not d.get("content_html"):
        try:
            return int(d["body_len"])
        except (TypeError, ValueError):
            pass
    h, t = d.get("content_html") or "", d.get("content_text") or ""
    if not h and not t:
        return int(d.get("content_len") or 0)
    return body_length(h, t)


def _url(d: dict) -> str:
    return d.get("canonical_url") or d.get("url") or d.get("source_url") or ""


def _is_tg(d: dict) -> bool:
    return bool(re.match(r"https?://(?:www\.)?t\.me/", _url(d)))


def _same_report(a: dict, b: dict) -> bool:
    ta, tb = _norm(a.get("title")), _norm(b.get("title"))
    if ta and ta == tb:
        return True
    xa = _norm(_clean_text(a.get("title"), a.get("content_text")))[:600]
    xb = _norm(_clean_text(b.get("title"), b.get("content_text")))[:600]
    if xa and xb:
        sm = SequenceMatcher(None, xa, xb)
        if sm.real_quick_ratio() >= 0.85 and sm.quick_ratio() >= 0.85 and sm.ratio() >= 0.85:
            return True
    if ta and tb:
        sm = SequenceMatcher(None, ta, tb)
        if sm.real_quick_ratio() >= 0.9 and sm.quick_ratio() >= 0.9 and sm.ratio() >= 0.9:
            return True
    return False


def _rank_safe(d: dict) -> int:
    try:
        return _rank(d)
    except NameError:
        return 1


def dedupe_reports(items: list[dict]) -> list[dict]:
    """Mirror copies (same text on several channels / media rewrites of the same flash) -> one."""
    groups: list[list[dict]] = []
    for it in sorted(items, key=lambda d: (_item_dt(d) or datetime.min.replace(tzinfo=timezone.utc), str(d["key"]))):
        for g in groups:
            if any(_same_report(it, m) for m in g):
                g.append(it)
                break
        else:
            groups.append([it])
    out = []
    for g in groups:
        # Prefer an official (Telegram) copy, then the longer text, then the earliest.
        best = sorted(g, key=lambda d: (_rank_safe(d), -_len(d),
                                        _item_dt(d) or datetime.min.replace(tzinfo=timezone.utc)))[0]
        best = dict(best)
        best["_first_dt"] = min(_item_dt(m) for m in g if _item_dt(m))
        best["_members"] = g
        out.append(best)
    out.sort(key=lambda d: d["_first_dt"])
    return out


def cluster_waves(items: list[dict], gap: timedelta = WAVE_GAP) -> list[list[dict]]:
    waves: list[list[dict]] = []
    for it in sorted(items, key=lambda d: d["_first_dt"]):
        if waves and it["_first_dt"] - waves[-1][-1]["_first_dt"] <= gap:
            waves[-1].append(it)
        else:
            waves.append([it])
    return waves


def story_id_for(family: str, wave: list[dict]) -> str:
    start = wave[0]["_first_dt"].astimezone(KYIV)
    h = hashlib.sha1(f"{family}|{start.strftime('%Y-%m-%dT%H:%M')}".encode()).hexdigest()[:6]
    return f"{family}-wave-{start.strftime('%Y%m%d-%H%M')}-{h}"


def _qualifies(d: dict, emitted_keys: set[str], emitted_urls: set[str]) -> bool:
    if _len(d) < INCIDENT_MIN_CHARS:
        return False
    for m in d.get("_members", [d]):
        if str(m["key"]) in emitted_keys or _url(m) in emitted_urls:
            return True
        if int(m.get("ever_published") or 0):
            return True
    return False


# ------------------------------------------------------------------ text building
def _districts(texts: list[str]) -> list[str]:
    found = []
    blob = " ".join(texts).lower()
    for name, rx in KH_DISTRICTS.items():
        if re.search(rx, blob):
            found.append(name)
    return found


_NUMWORD = {2: "двох", 3: "трьох", 4: "чотирьох", 5: "п'яти", 6: "шести", 7: "семи", 8: "восьми", 9: "дев'яти"}


def wave_title(family: str, reports: list[dict], story: dict) -> str:
    texts = [(r.get("title") or "") + " " + (r.get("content_text") or "") for r in reports]
    blob = " ".join(texts).lower()
    if len(reports) <= 1:
        return story.get("title") or ""
    weapon = "Шахеди" if re.search(r"шахед|бпла|дрон", blob) else ("Ракети" if "ракет" in blob else "Ворог")
    verb = "вдарили" if weapon != "Ворог" else "атакував"
    city = {"kharkiv": "Харкова", "odesa": "Одеси", "dnipro": "Дніпра", "lviv": "Львова"}.get(family, "")
    oblast = {"kharkiv": "Харківщині", "odesa": "Одещині", "dnipro": "Дніпропетровщині", "lviv": "Львівщині"}.get(family, "")
    ds = _districts(texts) if family == "kharkiv" else []
    in_city = bool(re.search(city.lower()[:-1] if city else "$^", blob)) or bool(ds)
    if len(ds) >= 2:
        where = f"по {_NUMWORD.get(len(ds), str(len(ds)))} районах {city}"
    elif len(ds) == 1:
        where = f"по {ds[0]}у району {city}" if ds[0].endswith("ий") else f"по {ds[0]} району {city}"
        where = where.replace("ськийу", "ському").replace("цькийу", "цькому")
    elif in_city:
        where = f"по {city}"
    else:
        where = f"по {oblast}"
    facts = []
    if re.search(r"загин\w*|загиб\w*|вбит\w*", blob):
        facts.append("є загиблі")
    if re.search(r"поранен\w*|постраждал\w*|травмован\w*", blob):
        facts.append("є поранені")
    if re.search(r"обвал\w*|обруш\w*|зруйнов\w*", blob):
        facts.append("обвал")
    if re.search(r"пожеж\w*|горить|горять|займанн", blob):
        facts.append("пожежа")
    title = f"{weapon} {verb} {where}"
    if facts:
        joiner = " і " if len(facts) == 2 else ", "
        tail = joiner.join(facts[:3]) if len(facts) < 3 else ", ".join(facts[:2]) + " і " + facts[2]
        title += ": " + tail
    return title


def _paragraph(d: dict) -> str:
    t = d["_first_dt"].astimezone(KYIV).strftime("%H:%M")
    body = _clean_text(d.get("title"), d.get("content_text"))
    if len(body) > 700:
        cut = body[:700]
        k = max(cut.rfind(". "), cut.rfind("! "))
        body = (cut[:k + 1] if k > 250 else cut.rstrip() + "…")
    src = d.get("publisher") or d.get("feed_id") or ""
    src = re.sub(r"^tg-", "", src)
    return f"<p><strong>{t}</strong> — {html.escape(body)}" + (f" <em>({html.escape(src)})</em>" if src else "") + "</p>"


def wave_body(reports: list[dict], story: dict) -> str:
    parts = []
    base = story.get("content_html") or ""
    if base and len(reports) <= 1:
        return base
    if base:
        parts.append(base)
        rest = [r for r in reports if r is not story and not any(m is story or m.get("key") == story.get("key") for m in r.get("_members", []))]
        if rest:
            parts.append("<p><strong>Оновлення:</strong></p>")
            parts.extend(_paragraph(r) for r in rest)
        return "\n".join(parts)
    # Peer story without HTML: chronological list.
    parts.append("<p>Хронологія атаки:</p>")
    parts.extend(_paragraph(r) for r in reports)
    return "\n".join(parts)


def _synthetic_row(title: str, link: str, pub: datetime, body_html: str, text: str, lead: str,
                   publisher: str, story_id: str, revision: int, priority: str, kind: str) -> dict:
    return {
        "id": None, "title": title, "canonical_url": link, "source_url": link, "publisher": publisher,
        "category": "", "extraction_status": "ok", "published_at": _iso(pub), "content_html": body_html,
        "content_text": text, "lead_image": lead or "", "images_json": json.dumps([lead] if lead else []),
        "feed_id": kind, "nf_story_id": story_id, "nf_revision": revision, "nf_priority": priority,
        "synthetic": kind,
    }


def _best_image(reports: list[dict]) -> str:
    cands = sorted(reports, key=lambda d: (0 if re.search(r"загин|поранен|постражд", (d.get("title") or "") + (d.get("content_text") or ""), re.I) else 1,
                                          -_len(d)))
    for d in cands:
        if d.get("lead_image"):
            return d["lead_image"]
        for m in d.get("_members", []):
            if m.get("lead_image"):
                return m["lead_image"]
    return ""





# ------------------------------------------------------------------ waves (decisions 16.12.2026, 12:57)
# A wave = incident items of the region (all districts, TG + media, main + primary) with no gap
# longer than 20 min. Thin steps (<300 chars) are never emitted; they only feed the summary.
# The summary is emitted once per wave, only in the primary feed (Lviv: its only feed),
# after 20 min of quiet, or at 120 min after the start for a very long wave.
WAVE_QUIET = timedelta(minutes=20)
WAVE_CEILING = timedelta(minutes=120)
SUMMARY_KEEP = timedelta(hours=6)
SUMMARY_FEEDS = {"kharkiv-primary", "odesa-primary", "dnipro-primary", "lviv"}

_REPOSTER_IDS: set[str] = set()
_PRIMARY_IDS: set[str] = set()
try:
    from newsfeed.source_preference import PRIMARY_SOURCES as _PS, REPOSTERS as _RP

    for _v in _RP.values():
        _REPOSTER_IDS |= set(_v)
    for _v in _PS.values():
        _PRIMARY_IDS |= set(_v)
except Exception:  # pragma: no cover
    pass


def _rank(d: dict) -> int:
    fid = (d.get("feed_id") or "").split(":")[-1]
    if fid in _PRIMARY_IDS:
        return 0
    if fid in _REPOSTER_IDS:
        return 2
    return 1


def split_waves(reports: list[dict], quiet: timedelta = WAVE_QUIET) -> list[list[dict]]:
    """New wave when more than the quiet period passed since the previous incident item."""
    waves: list[list[dict]] = []
    for it in sorted(reports, key=lambda d: d["_first_dt"]):
        if waves and it["_first_dt"] - waves[-1][-1]["_first_dt"] <= quiet:
            waves[-1].append(it)
        else:
            waves.append([it])
    return waves


def wave_id_for(family: str, wave: list[dict]) -> str:
    dts = [_item_dt(m) for r in wave for m in r.get("_members", [r])]
    dts = [d for d in dts if d]
    start = (min(dts) if dts else wave[0]["_first_dt"]).astimezone(KYIV).replace(second=0, microsecond=0)
    h = hashlib.sha1(f"{family}|{start.strftime('%Y-%m-%dT%H:%M')}".encode()).hexdigest()[:6]
    return f"{family}-wave-{start.strftime('%Y%m%d-%H%M')}-{h}"


def summary_schedule(wave: list[dict]) -> list[tuple[datetime, list[dict], int]]:
    """(emit_time, steps covered, index) for the summaries of one wave."""
    out = []
    start = wave[0]["_first_dt"]
    last = wave[-1]["_first_dt"]
    ceiling = start + WAVE_CEILING
    covered_until = start - timedelta(seconds=1)
    idx = 0
    if last > ceiling:
        part = [r for r in wave if r["_first_dt"] <= ceiling]
        if len(part) >= 3:
            idx += 1
            out.append((ceiling, part, idx))
        covered_until = ceiling
    new_steps = [r for r in wave if r["_first_dt"] > covered_until]
    if len(new_steps) >= 3:
        idx += 1
        out.append((last + WAVE_QUIET, list(wave), idx))
    return out


# ------------------------------------------------------------------ structured summary
DISTRICTS = {
    "kharkiv": [
        ("Індустріальний", r"індустріальн"), ("Немишлянський", r"немишлянськ|немишлянськоиу"),
        ("Салтівський", r"салтівськ|салтівц"), ("Київський", r"київськ\w*\s+район"),
        ("Шевченківський", r"шевченківськ\w*\s+район"), ("Слобідський", r"слобідськ\w*\s+район"),
        ("Основ'янський", r"основ['’ʼ]?янськ"), ("Новобаварський", r"новобаварськ"),
        ("Холодногірський", r"холодногірськ"),
    ],
}
CITY_ACC = {"kharkiv": "Харків", "odesa": "Одесу", "dnipro": "Дніпро", "lviv": "Львів"}
CITY_GEN = {"kharkiv": "Харкова", "odesa": "Одеси", "dnipro": "Дніпра", "lviv": "Львова"}

ATTRIB = {
    "tg-cityrada": "за даними Харківської міськради",
    "tg-terekhov": "повідомив Харківський міський голова Ігор Терехов",
    "tg-synegubov": "повідомив начальник Харківської ОВА Олег Синєгубов",
    "tg-kharkivoda": "за даними Харківської ОВА",
    "tg-police": "за даними поліції Харківщини",
    "tg-prokuratura": "за даними Харківської обласної прокуратури",
    "tg-dsns": "за даними ДСНС",
}
MEDIA_NAME = {"dumka": "«Думка»", "atn": "АТН", "status-quo": "Status Quo", "2day": "KHARKIV Today",
              "nakypilo": "Накипіло", "slk": "Слобідський край", "objectiv": "Об'єктив", "mykharkov": "Mykharkov",
              "infocity": "Інфосіті", "gwaramedia": "Gwara Media"}


def _attrib(m: dict) -> str:
    fid = (m.get("feed_id") or "").split(":")[-1]
    if fid in ATTRIB:
        return ATTRIB[fid]
    if fid in MEDIA_NAME:
        return f"повідомляє {MEDIA_NAME[fid]}"
    pub = (m.get("publisher") or "").replace("Telegram-канал ", "").strip()
    return f"повідомляє {pub}" if pub else ""


_ABBR_RE = re.compile(r"\b(?:м|вул|просп|обл|р-н|ім|тис|грн|ст|с|смт|пл|пров|кв)\.$", re.I)


def _sentences(text: str) -> list[str]:
    text = " ".join((text or "").split())
    text = re.sub(r"([.!?])\s*[»\"]\s*[,.]?\s*(?=[А-ЯІЇЄҐA-Z])", r"\1 ", text)
    text = re.sub(r"([.!?»\"])\s+(?:[«\"][^«»\"]{0,0})", r"\1 ", text)
    raw = re.split(r"(?<=[.!?])\s+(?![»\"“”\)])|(?<=[.!?][»\"“”)])\s+", text)
    out: list[str] = []
    for p in raw:
        if out and (_ABBR_RE.search(out[-1]) or re.search(r"\d\.$", out[-1])):
            out[-1] += " " + p
        else:
            out.append(p)
    res: list[str] = []
    for p in out:
        if res and re.match(r"^[»\"“”,–—-]", p):
            res[-1] += " " + p
        else:
            res.append(p)
    return [p.strip() for p in res if p.strip()]


_BACKGROUND_RE = re.compile(r"нагадаємо|як раніше|^\s*раніше|упродовж доби|за добу", re.I)
_META_RE = re.compile(r"передає\b|^\s*джерело|підписатися|читайте також|^\s*фото|нових подробиці", re.I)
_PAST_RE = re.compile(r"\bвночі\b|у\s+ніч\s+(?:на|проти)|ніч\s+проти|увечері|ввечері|вчора|учора|близько\s+2[01]:\d\d|близько\s+1[6-9]:\d\d", re.I)
_OFFTOPIC_RE = re.compile(r"водій|лозов|дергач|обійшлося без постраждалих|черговий вибух|на цей раз|кримінальн\w*\s+провадженн", re.I)
_DANGLING_RE = re.compile(r"^(?:написав|додав|зазначив|повідомив|уточнив|розповів|каже|сказав)\b", re.I)


def _districts_in(text: str, family: str) -> list[str]:
    low = (text or "").lower()
    return [name for name, rx in DISTRICTS.get(family, []) if re.search(rx, low)]


def _item_district(m: dict, family: str) -> str:
    """District of an item only if the item names exactly one district."""
    ds = _districts_in(m.get("title") or "", family)
    if len(ds) == 1:
        return ds[0]
    if not ds:
        body = m.get("content_text") or ""
        cut = re.search(r"нагадаємо|як раніше|раніше повідомля", body, re.I)
        ds2 = _districts_in(body[:cut.start()] if cut else body, family)
        if len(ds2) == 1:
            return ds2[0]
    return ""


def _report_district(rep: dict, family: str) -> str:
    counts: dict[str, int] = {}
    for m in rep.get("_members", [rep]):
        d = _item_district(m, family)
        if d:
            counts[d] = counts.get(d, 0) + 1
    if not counts:
        return ""
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def _stem_tokens(s: str) -> set[str]:
    return {w[:5] for w in _norm(s).split() if len(w) > 3}


def _near_dup(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na in nb or nb in na:
        return True
    sm = SequenceMatcher(None, na, nb)
    if sm.real_quick_ratio() >= 0.7 and sm.quick_ratio() >= 0.7 and sm.ratio() >= 0.7:
        return True
    ta, tb = _stem_tokens(a), _stem_tokens(b)
    if ta and tb and len(ta & tb) / min(len(ta), len(tb)) >= 0.6:
        return True
    return False


_SYN = [(r"обруш\w*", "обвалилися"), (r"обвален\w*", "обвалилися"), (r"спалахн\w*|сталас\w*|розпочал\w*", "виникла"),
        (r"горішн\w*", "верхні"), (r"багатоповерхов\w*\s+(?:житлов\w*\s+)?будин\w*", "багатоповерхівка"),
        (r"«?шахед\w*»?", "шахед"), (r"безпілотник\w*|бпла|дрон\w*", "дрон")]


def _syn(s: str) -> str:
    low = (s or "").lower()
    for rx, rp in _SYN:
        low = re.sub(rx, rp, low)
    return low


def _loose_dup(a: str, b: str) -> bool:
    ta, tb = _stem_tokens(_syn(a)), _stem_tokens(_syn(b))
    if len(ta) >= 4 and len(tb) >= 4 and len(ta & tb) / min(len(ta), len(tb)) >= 0.5:
        return True
    return _near_dup(a, b)


def _tidy(s: str) -> str:
    s = s.replace("“", '"').replace("”", '"').replace(chr(96), "'")
    s = s.replace("З місяця удару", "З місця удару").replace("з місяця удару", "з місця удару")
    s = re.sub(r"немишлянськоиу", lambda m: "Немишлянському" if m.group(0)[0].isupper() else "немишлянському", s, flags=re.I)
    s = re.sub(r"\s+([,.])", r"\1", s)
    if s[:1] in "«\"" and s[-1:] in "»\"" and s.count("«") + s.count("»") + s.count('"') <= 2:
        s = s.strip("«»\"").strip()
    s = re.sub(r"[«»\"]", "", s) if s.count('"') % 2 == 1 else s
    # a quotation that is itself a sentence: drop the quote marks
    m = re.fullmatch(r"[«\"](.+[.!?])[»\"]", s)
    if m:
        s = m.group(1)
    s = re.sub(r"^(?:за даними (?:мера|терехова)|про це повідомляє[^.]*)\s*[:,]?\s*", "", s, flags=re.I)
    # dangling attribution without its quote: «Їхня кількість…, – написав мер.»
    s = re.sub(r",?\s*[–—-]\s*(?:написав|додав|зазначив|повідомив|уточнив|наголосив)\w*\s+[^.]{0,40}\.\s*$", ".", s, flags=re.I)
    s = re.sub(r"[«\"]", "", s) if (s.count("«") != s.count("»")) else s
    if s.count('"') % 2 == 1:
        s = s.replace('"', "")
    s = re.sub(r"\s+", " ", s).strip()
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    return s


def _is_fragment(s: str) -> bool:
    t = s.strip()
    if len(t) < 20:
        return True
    if _DANGLING_RE.search(t) or re.match(r"^[,–—-]", t):
        return True
    if t.count("«") != t.count("»"):
        return True
    if re.match(r"(?:Ігоря|Олега|Терехова|Синєгубова|Синегубова)\b", t):
        return True
    if _PRONOUN_RE.search(t) or _META_SENT_RE.search(t):
        return True
    if re.search(r"уточню|з[ʼ'’]?ясову|перевіряємо інформацію|доповнюватиметься|зазначимо|моніторингов|повітрян\w*\s+сил|ракетна загроза|їхн\w*\s+кількість", t, re.I):
        return True
    if not re.search(r"[.!?»\"]$", t):
        return True
    return False


_PRONOUN_RE = re.compile(r"^(?:за\s+(?:його|її|їхніми)\s+(?:словами|даними)|він|вона|вони|їм|їх|йому|їхн\w*|серед\s+них|там\s)\b", re.I)
_META_SENT_RE = re.compile(r"^(?:про це (?:пише|повідомляє|повідомив|розповів)|як (?:пише|повідомляє)|джерело\s*:)", re.I)


def _quotes(text: str) -> list[str]:
    out = []
    for m in list(re.finditer(r"«([^«»]{25,400})»", text or "")) + list(re.finditer(r'"([^"]{25,400})"', text or "")):
        q = " ".join(m.group(1).split()).strip()
        if len(q) < 25 or not q[0].isupper():
            continue
        if not re.search(r"[.!?]$", q):
            continue  # cut-off quote
        if "передає" in q or "повідомив" in q:
            continue
        out.append(q)
    return out


_WEAPON = [("«Шахеди»", r"шахед"), ("реактивні дрони", r"реактивн\w*\s+(?:дрон|безпілотн)"),
           ("БпЛА", r"бпла|безпілотн|дрон"), ("ракети", r"ракет"), ("КАБи", r"\bкаб(?:и|ів|ами|ах)?\b")]


def _weapons(blob: str) -> list[str]:
    low = blob.lower()
    out = []
    for name, rx in _WEAPON:
        if re.search(rx, low):
            if name == "БпЛА" and out:
                continue
            out.append(name)
    return out


def _loc(d: str) -> str:
    return d[:-2] + "ому" if d.endswith("ий") else d


_NUMW = {"двоє": 2, "двох": 2, "два": 2, "дві": 2, "троє": 3, "трьох": 3, "три": 3, "четверо": 4, "чотирьох": 4,
         "п'ятеро": 5, "шестеро": 6, "семеро": 7, "восьмеро": 8, "дев'ятеро": 9, "десятеро": 10}
_COLLECTIVE = {2: "двоє", 3: "троє", 4: "четверо", 5: "п'ятеро", 6: "шестеро", 7: "семеро", 8: "восьмеро",
               9: "дев'ятеро", 10: "десятеро"}


def _people(n: int) -> str:
    if n == 1:
        return "одна людина"
    if 2 <= n <= 4:
        return f"{n} людини"
    return f"{n} людей"


def _casualties(items: list[tuple[datetime, str]]) -> tuple[int | None, int | None]:
    """Largest explicitly reported counts (duplicates of the same figure are not added)."""
    wounded = killed = None
    for _, s in sorted(items, key=lambda x: x[0]):
        low = s.lower().replace("’", "'").replace("ʼ", "'")
        if re.search(r"постраждал|поранен", low) and not re.search(r"без постраждалих", low):
            n = None
            for rx in (r"(\d+|двоє|троє|четверо|п'ятеро|шестеро|семеро|восьмеро)\s+(?:людей|людини|осіб|особи|місцян\w*|громадян\w*)",
                       r"постраждал\w*\s+(?:ще\s+)?(\d+|двоє|троє|четверо)\b",
                       r"(\d+|двоє|троє|четверо)\s+(?:\w+\s+)?(?:дістали поранень|постраждал|поранен)"):
                m = re.search(rx, low)
                if m:
                    tok = m.group(1)
                    n = int(tok) if tok.isdigit() else _NUMW.get(tok)
                    if n:
                        break
            if n is None and re.search(r"(?:одного|один|одна)\s+постраждал|постражда(?:ла|в)\s+(?:одна|один)|є постраждал(?:ий|а)\b", low):
                n = 1
            if n and n < 100:
                wounded = max(wounded or 0, n)
        if re.search(r"загин|загиб", low) and not re.search(r"можуть|під завалами шукають", low):
            m2 = re.search(r"(\d+)\s+(?:люд|особ)", low)
            if m2:
                killed = max(killed or 0, int(m2.group(1)))
            elif re.search(r"одна людина загинула|загинула одна|загинула людина|загинув один|один загиблий|одного загиблого", low):
                killed = max(killed or 0, 1)
    return wounded, killed


def _collect(family: str, wave: list[dict]) -> tuple[list[dict], dict, list[tuple[str, str]]]:
    reps_info = [(rep, _report_district(rep, family)) for rep in wave]
    corrected: dict[str, str] = {}
    for i, (rep, d) in enumerate(reps_info):
        blob = " ".join((m.get("title") or "") for m in rep.get("_members", [rep])).lower()
        if "уточнен" in blob and "влучання сталося" in blob:
            new_d = (_districts_in(blob, family) or [""])[0]
            cands = [(prev, pd) for prev, pd in reps_info[:i]
                     if pd and new_d and pd != new_d and rep["_first_dt"] - prev["_first_dt"] <= timedelta(minutes=20)]
            pick = [c for c in cands if any("ще один" in (m.get("title") or "").lower() for m in c[0].get("_members", [c[0]]))]
            pick = pick or cands
            if pick:
                corrected[pick[-1][1]] = new_d
    sents: list[dict] = []
    quotes: list[tuple[str, str]] = []
    for rep, d in reps_info:
        members = rep.get("_members", [rep])
        use = [m for m in members if _rank(m) < 2] or members
        heads = " ".join(" ".join(_sentences(m.get("content_text") or "")[:2]) for m in use)
        if re.search(r"\bвранці\b|\bвночі\b|вчора|увечері|ввечері", heads, re.I) \
                and rep["_first_dt"].astimezone(KYIV).hour >= 11:
            continue  # a later report about the morning / night attack
        district = corrected.get(d, d)
        for m in use:
            txt = _clean_text(m.get("title"), m.get("content_text"))
            title = (m.get("title") or "").strip()
            bg = False
            pieces = _sentences(txt)
            if pieces and _norm(pieces[0]) == _norm(title) and not _is_tg(m):
                pieces = pieces[1:] if len(pieces) > 1 else pieces
            for s0 in pieces:
                if _BACKGROUND_RE.search(s0):
                    bg = True
                if bg or _META_RE.search(s0) or _PAST_RE.search(s0) or _OFFTOPIC_RE.search(s0):
                    continue
                s = _tidy(s0)
                if _is_fragment(s):
                    continue
                sd = _districts_in(s, family)
                if len(sd) > 1:
                    dd = ""
                elif len(sd) == 1:
                    dd = corrected.get(sd[0], sd[0])
                else:
                    dd = district
                sents.append({"dt": rep["_first_dt"], "s": s, "m": m, "district": dd})
            for q in _quotes(m.get("content_text") or ""):
                if _PAST_RE.search(q) or _BACKGROUND_RE.search(q):
                    continue
                if not any(_near_dup(q, q2) for q2, _ in quotes):
                    quotes.append((q, _attrib(m)))
    return sents, corrected, quotes


def _dedupe_sentences(sents: list[dict]) -> list[dict]:
    """Sentence-level dedupe: keep the most complete version, remember all sources."""
    kept: list[dict] = []
    for x in sorted(sents, key=lambda x: (x["dt"], -len(x["s"]))):
        hit = next((k for k in kept if _near_dup(x["s"], k["s"])), None)
        a = _attrib(x["m"])
        if hit is None:
            kept.append(dict(x, srcs=[a] if a else []))
            continue
        if a and a not in hit["srcs"]:
            hit["srcs"].append(a)
        if x["district"] and hit["district"] and x["district"] != hit["district"]:
            kept.append(dict(x, srcs=[a] if a else []))
            continue
        if len(x["s"]) > len(hit["s"]) * 1.15:
            if x["district"] and x["district"] != hit["district"]:
                hit["dt"] = x["dt"]
            hit["s"] = x["s"]
            hit["district"] = x["district"] or hit["district"]
        elif x["district"] and not hit["district"]:
            hit["district"] = x["district"]
            hit["dt"] = x["dt"]
    return kept


def _select(bits: list[str], budget: int) -> list[str]:
    uniq: list[str] = []
    for b in bits:
        if b and not any(_near_dup(b, k) for k in uniq):
            uniq.append(b)

    def score(b: str) -> int:
        sc = min(len(_stem_tokens(b)), 12)
        if re.search(r"\d|двоє|троє|річн", b):
            sc += 6
        if re.search(r"постражд|поранен|загин|обвал|обруш|пожеж|госпітал|поверх", b, re.I):
            sc += 4
        return sc

    chosen: list[str] = []
    seen: set[str] = set()
    total = 0
    for b in sorted(uniq, key=lambda b: -score(b)):
        toks = _stem_tokens(b)
        if toks and len(toks - seen) / len(toks) < 0.3:
            continue
        if total + len(b) > budget and chosen:
            continue
        chosen.append(b)
        seen |= toks
        total += len(b) + 1
    return [b for b in uniq if b in chosen]


def _join_uk(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " та " + items[-1]


_TYPO_RE = re.compile(r"\bвдари\s+по\b|уточним\b|удпр|росыйськ|булои|цівільн|\bдвої\b|рятувальня|\bнанесли\b", re.I)
_UNCERTAIN_RE = re.compile(
    r"перевіря|уточню|з[ʼ'’]?ясову|немає\s+постраждал|постраждалих\s+немає|без\s+постраждал|кількість\s+(?:і|та)\s+стан"
    r"|встановлю|обставин|повітрян\w*\s+тривог|загроза\s+для|^як\s+(?:писав|повідомляв|пише)"
    r"|інформаці\w*\s+(?:про|щодо)\s+(?:можлив\w*\s+)?(?:постраждал|руйнуван)|можуть\s+(?:бути|перебувати|знаходитися)", re.I)
_CAS_RE = re.compile(r"постражд|поранен|загин|загибл|травм", re.I)
_SERVICE_RE = re.compile(r"рятувальн|екстрен\w*\s+служб|дснс|медик|госпіталіз|деблок|розбира|пошуково|ліквідац\w*\s+наслідк", re.I)
_ATTR_QUOTE_RE = re.compile(r"[«\"][^«»\"]{20,}[»\"]\s*,?\s*[–—-]\s*(?:зазначив|написав|додав|наголосив|повідомив|сказав|уточнив)\w*\s+[А-ЯІЇЄҐ]")
_OFFICIAL = {"tg-terekhov", "tg-synegubov", "tg-cityrada", "tg-kharkivoda", "tg-police", "tg-dsns", "tg-prokuratura"}
_NUM_RE = re.compile(r"\d|\bодн\w*\b|двоє|троє|четверо|п'ятеро|шестеро|семеро|восьмеро|\bдвох\b|\bтрьох\b|\bдві\b|\bдва\b", re.I)


def _unquote(s: str) -> str:
    """Quotes stay only for a real attributed direct quote; otherwise the quote marks go."""
    t = s.strip()
    if _ATTR_QUOTE_RE.search(t):
        return t
    if t[:1] in "«\"":
        t = t[1:].lstrip()
        t = re.sub(r"\s*[»\"]\s*([.!?]?)\s*$", lambda m: m.group(1) or ".", t)
    t = t.replace('"', "")
    t = re.sub(r"«([^«»]+)»", lambda m: m.group(1) if len(m.group(1).split()) > 3 else m.group(0), t)
    if t.count("«") != t.count("»"):
        t = t.replace("«", "").replace("»", "")
    t = re.sub(r"\s+", " ", t).strip()
    if t and not re.search(r"[.!?»\"]$", t):
        t += "."
    return t


# Casualty details and live-blog phrasing never go into district paragraphs on their own.
_DETAIL_RE = re.compile(r"допомог|лікарн|госпіталіз|\bщойно\b|\bзараз\b", re.I)


def _is_official(x: dict) -> bool:
    return (x["m"].get("feed_id") or "").split(":")[-1] in _OFFICIAL


def build_summary(family: str, wave: list[dict]) -> tuple[str, str]:
    city_acc = CITY_ACC.get(family, "")
    city_gen = CITY_GEN.get(family, "")
    sents, corrected, _quotes_unused = _collect(family, wave)
    clean = []
    for x in sents:
        if _TYPO_RE.search(x["s"]):
            continue
        t = _unquote(x["s"])
        if _is_fragment(t):
            continue
        clean.append(dict(x, s=t))
    if corrected:
        clean = [x for x in clean if not set(_districts_in(x["s"], family)) & set(corrected)]
    kept = _dedupe_sentences(clean)
    dist_time: dict[str, datetime] = {}
    for rep in wave:
        d = _report_district(rep, family)
        d = corrected.get(d, d)
        if d:
            dist_time[d] = min(dist_time.get(d, rep["_first_dt"]), rep["_first_dt"])
    names = {x["district"] for x in kept if x["district"]}
    # A district reported only by a thin post (title = whole text): its title is the sentence.
    for rep in wave:
        d = corrected.get(_report_district(rep, family), _report_district(rep, family))
        if not d or d in names:
            continue
        t = _unquote(_tidy(rep.get("title") or ""))
        if _is_fragment(t) or _TYPO_RE.search(t):
            continue
        a_ = _attrib(rep)
        kept.append({"dt": rep["_first_dt"], "s": t, "m": rep, "district": d, "srcs": [a_] if a_ else []})
        names.add(d)
    order = sorted(names, key=lambda d: dist_time.get(d) or min(x["dt"] for x in kept if x["district"] == d))

    # Casualties: per district the largest reported figure; one sentence = the latest report.
    per_w: dict[str, int] = {}
    per_k: dict[str, int] = {}
    cas_sent: dict[str, dict] = {}
    unknown_d: dict[str, dict] = {}
    for d in order + [""]:
        xs = [x for x in kept if (x["district"] or "") == d and _CAS_RE.search(x["s"])]
        sure = [x for x in xs if not _UNCERTAIN_RE.search(x["s"])]
        w_, k_ = _casualties([(x["dt"], x["s"]) for x in sure])
        if w_:
            per_w[d] = w_
        if k_:
            per_k[d] = k_
        good = [x for x in sure if _NUM_RE.search(x["s"])]
        if d and good:
            last = max(x["dt"] for x in good)
            recent = [x for x in good if last - x["dt"] <= timedelta(minutes=10)]
            kill = [x for x in good if re.search(r"загин|загибл", x["s"], re.I)] if per_k.get(d) else []
            pool_ = [x for x in recent if re.search(r"загин|загибл", x["s"], re.I)] if kill else recent
            if kill and not pool_:
                pool_ = [max(kill, key=lambda x: x["dt"])]
            cas_sent[d] = max(pool_, key=lambda x: (bool(re.search(r"загин", x["s"], re.I)), _is_official(x),
                                                     bool(re.search(r"постражд|поранен", x["s"], re.I)), len(x["s"])))
        elif d:
            unk = [x for x in xs if re.search(r"надходить\s+інформац\w*\s+про\s+постраждал", x["s"], re.I)]
            if unk:
                unknown_d[d] = max(unk, key=lambda x: (x["dt"], len(x["s"])))
    named_w = sum(v for d, v in per_w.items() if d)
    named_k = sum(v for d, v in per_k.items() if d)
    wounded = max(named_w, per_w.get("", 0)) or None
    killed = max(named_k, per_k.get("", 0)) or None
    if len(order) <= 1:
        wounded = max(per_w.values()) if per_w else None
        killed = max(per_k.values()) if per_k else None
    unknown = bool(unknown_d)

    start = wave[0]["_first_dt"].astimezone(KYIV)
    end = wave[-1]["_first_dt"].astimezone(KYIV)
    span = f"з {start.strftime('%H:%M')} до {end.strftime('%H:%M')}" if end - start >= timedelta(minutes=2) \
        else f"близько {start.strftime('%H:%M')}"
    blob = " ".join(x["s"] for x in kept) + " " + " ".join((r.get("title") or "") for r in wave)
    weapons = _weapons(blob)
    if len(order) >= 2:
        where = f"{city_acc}: удари зафіксовано у " + _join_uk([_loc(d) for d in order]) + " районах"
    elif len(order) == 1:
        where = f"{order[0]} район {city_gen}"
    else:
        where = city_acc
    lead = f"{start.strftime('%d.%m.%Y')} {span} російські війська атакували {where}"
    if weapons:
        lead += " (" + ", ".join(weapons) + ")"
    lead += "."
    cons = []
    if killed:
        cons.append(f"загинули {_people(killed)}" if killed > 1 else "загинула одна людина")
    if wounded:
        if wounded == 1 and not unknown:
            cons.append("постраждала одна людина")
        elif unknown:
            cons.append("постраждали щонайменше " + (_COLLECTIVE.get(wounded) or str(wounded)) + " людей"
                        if wounded > 1 else "є постраждалі")
        else:
            cons.append(f"постраждали {_people(wounded)}")
    elif unknown:
        cons.append("є інформація про постраждалих")
    collapse = bool(re.search(r"обвал|обруш", blob, re.I))
    if collapse:
        cons.append("в одному з будинків обвалилися верхні поверхи" if len(order) > 1 else "обвалилися верхні поверхи")
    fire_d = [d for d in order if any(re.search(r"пожеж", x["s"], re.I) for x in kept if x["district"] == d)]
    if re.search(r"пожеж", blob, re.I):
        cons.append("виникли пожежі" if len(fire_d) > 1 else "виникла пожежа")
    if cons:
        lead += " За останніми даними, " + _join_uk(cons) + "."

    def district_paras(budget: int) -> tuple[list[str], set[int]]:
        out, used = [], set()
        for d in order:
            xs = sorted([x for x in kept if x["district"] == d], key=lambda x: x["dt"])
            base = [x for x in xs if not _CAS_RE.search(x["s"]) and not _UNCERTAIN_RE.search(x["s"])
                    and not _SERVICE_RE.search(x["s"]) and not _DETAIL_RE.search(x["s"])]
            picked: list[dict] = []
            for x in sorted(base, key=lambda x: (not _is_official(x), x["dt"])):
                if any(_loose_dup(x["s"], q["s"]) for q in picked):
                    continue
                if picked and sum(len(q["s"]) for q in picked) + len(x["s"]) > budget:
                    continue
                picked.append(x)
            extra = cas_sent.get(d) or unknown_d.get(d)
            if extra is not None and not any(_loose_dup(extra["s"], q["s"]) for q in picked):
                picked.append(extra)
            if not picked:
                continue
            picked.sort(key=lambda x: x["dt"])
            used |= {id(q) for q in picked}
            t = (dist_time.get(d) or picked[0]["dt"]).astimezone(KYIV).strftime("%H:%M")
            para = f"{d} район, близько {t}. " + " ".join(q["s"] for q in picked)
            frm = [k for k, v in corrected.items() if v == d]
            if frm:
                para += f" Спочатку повідомлялося про влучання в {_loc(frm[0])} районі, згодом місце удару уточнили."
            srcs: list[str] = []
            for q in picked:
                for a_ in q.get("srcs", []):
                    if a_ not in srcs:
                        srcs.append(a_)
            if srcs:
                para += " (" + "; ".join(srcs[:3]) + ")"
            out.append(f"<p>{html.escape(para)}</p>")
        return out, used

    def aftermath(used: set[int]) -> str:
        cands = [x for x in kept if _SERVICE_RE.search(x["s"]) and not _CAS_RE.search(x["s"])
                 and not _UNCERTAIN_RE.search(x["s"]) and id(x) not in used]
        pick: list[dict] = []
        for x in sorted(cands, key=lambda x: (not _is_official(x), x["dt"])):
            if any(_loose_dup(x["s"], q["s"]) for q in pick):
                continue
            pick.append(x)
            if len(pick) >= 3:
                break
        if not pick:
            return ""
        pick.sort(key=lambda x: x["dt"])
        return "<p>Наслідки та робота служб. " + html.escape(" ".join(q["s"] for q in pick)) + "</p>"

    def plain(parts: list[str]) -> int:
        return len(html.unescape(re.sub(r"<[^>]+>", "", "".join(parts))))

    n = max(1, len(order))
    parts: list[str] = []
    for budget in (int(1300 / n), int(1900 / n), int(2600 / n)):
        budget = max(budget, 380)
        dp, used = district_paras(budget)
        parts = [f"<p>{html.escape(lead)}</p>"] + dp
        af = aftermath(used)
        if af:
            parts.append(af)
        if plain(parts) >= 1200:
            break
    if plain(parts) > 2500:
        dp, used = district_paras(max(300, int(1700 / n)))
        parts = [f"<p>{html.escape(lead)}</p>"] + dp + ([aftermath(used)] if aftermath(used) else [])

    wt = "«Шахеди»" if "«Шахеди»" in weapons else ("Ракети" if "ракети" in weapons and "реактивні дрони" not in weapons
                                                else ("БпЛА" if any(w in ("БпЛА", "реактивні дрони") for w in weapons)
                                                      else ("КАБи" if "КАБи" in weapons else "Ворог")))
    verb = "атакував" if wt == "Ворог" else "вдарили"
    if len(order) >= 2:
        place = f"по {_NUMWORD.get(len(order), str(len(order)))} районах {city_gen}"
    elif len(order) == 1:
        place = f"по {_loc(order[0])} району {city_gen}"
    else:
        place = f"по {city_gen}"
    facts = []
    if killed:
        facts.append("є загиблі" if killed > 1 else "є загиблий")
    if wounded or unknown:
        facts.append("є поранені")
    if collapse:
        facts.append("обвал")
    if re.search(r"пожеж", blob, re.I):
        facts.append("пожежі" if len(fire_d) > 1 else "пожежа")
    title = f"Підсумок атаки: {wt} {verb} {place}"
    if facts:
        title += ": " + _join_uk(facts)
    return title, "\n".join(p_ for p_ in parts if p_)


# ------------------------------------------------------------------ chronicle
def chronicle_item(region: str, family: str, pool: list[dict], now: datetime) -> dict | None:
    loc = now.astimezone(KYIV)
    day = loc.date()
    start = datetime(day.year, day.month, day.day, 20, 0, tzinfo=KYIV)
    if loc < start:
        if loc.hour < 2:
            day = day - timedelta(days=1)
            start = datetime(day.year, day.month, day.day, 20, 0, tzinfo=KYIV)
        else:
            return None
    if loc >= start + CHRONICLE_KEEP:
        return None
    d0 = datetime(day.year, day.month, day.day, 0, 0, tzinfo=KYIV)
    items = []
    for d in pool:
        dt = _item_dt(d)
        if dt is None or not (d0 <= dt.astimezone(KYIV) < start):
            continue
        if is_chronicle_incident(d.get("title") or "", d.get("content_text") or "", d.get("extraction_status"), d.get("skip_reason")):
            items.append(d)
    if not items:
        return None
    items = [d for d in items if not is_later_recap(d)]
    if not items:
        return None
    reps = dedupe_reports(items)
    lines: list[tuple[datetime, str, str]] = []
    for r in reps:
        line = _chron_line(r)
        if not line:
            continue
        if any(_near_dup(line, l2) or _loose_dup(line, l2) for _, l2, _s in lines[-6:]):
            continue
        lines.append((r["_first_dt"], line, _chron_src(r)))
    if not lines:
        return None
    title = f"Обстріли {CHRONICLE_REGION[region]} {day.day} {MONTHS_GEN[day.month - 1]}: хроніка дня"
    body = [f"<p>Хроніка обстрілів та надзвичайних подій за {day.day} {MONTHS_GEN[day.month - 1]} (00:00–20:00).</p>"]
    body += [f"<p><strong>{t.astimezone(KYIV).strftime('%H:%M')}</strong> — {html.escape(l)}"
             + (f" <em>({html.escape(src)})</em>" if src else "") + "</p>" for t, l, src in lines[:80]]
    b = "\n".join(body)
    link = f"{SITE}/{region}/chronicle/{day.isoformat()}"
    text = " ".join(re.sub(r"<[^>]+>", " ", b).split())
    return _synthetic_row(title, link, start, b, text, _best_image(reps), "", "", 0, "high", "chronicle")


def _chron_src(r: dict) -> str:
    members = r.get("_members", [r])
    best = sorted(members, key=lambda m: _rank_safe(m))[0]
    a = _attrib(best)
    return re.sub(r"^(?:повідомляє|повідомив|за даними)\s+", "", a)


def _chron_line(r: dict) -> str:
    """One short line: the first one or two sentences of the best copy (max ~260 chars)."""
    members = r.get("_members", [r])
    best = sorted(members, key=lambda m: (_rank_safe(m), -_len(m)))[0]
    out = ""
    for sen in _sentences(_clean_text(best.get("title"), best.get("content_text"))):
        t = _unquote(_tidy(sen))
        if _is_fragment(t) or _TYPO_RE.search(t) or _META_SENT_RE.search(t) or _BACKGROUND_RE.search(t):
            continue
        if out and (len(out) + len(t) > 260 or _near_dup(out, t)):
            break
        out = (out + " " + t).strip()
        if len(out) > 160:
            break
    if not out:
        out = _unquote(_tidy(best.get("title") or ""))
    return out


# ------------------------------------------------------------------ main entry
_LATER_RECAP_RE = re.compile(r"\bвранці\b|\bвночі\b|у\s+ніч\s+(?:на|проти)|ніч\s+проти|\bвчора\b|вчорашн|увечері|ввечері", re.I)


def is_later_recap(d: dict) -> bool:
    """A report published later about an earlier (morning / night / yesterday) attack is not a new step."""
    dt = _item_dt(d)
    if dt is None:
        return False
    head = (d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:2])
    loc0 = dt.astimezone(KYIV)
    for dm in re.finditer(r"\b(\d{1,2})\s+(" + "|".join(MONTHS_GEN) + r")\b", head.lower()):
        if MONTHS_GEN.index(dm.group(2)) + 1 == loc0.month and int(dm.group(1)) < loc0.day:
            return True  # about an earlier day
    if re.search(r"\bучора\b", head, re.I):
        return True
    if not _LATER_RECAP_RE.search(head):
        return False
    loc = dt.astimezone(KYIV)
    if re.search(r"\bвранці\b", head, re.I):
        return loc.hour >= 11
    return True


def wave_pool(local: list[dict], peer: list[dict]) -> list[dict]:
    pool = []
    for d in local + peer:
        if not is_wave_incident(d.get("title") or "", d.get("content_text") or "", d.get("extraction_status"), d.get("skip_reason")):
            continue
        if _item_dt(d) is None or is_later_recap(d):
            continue
        pool.append(d)
    return pool


def summaries_for(family: str, region: str, waves: list[list[dict]], now: datetime) -> list[dict]:
    rows = []
    if region not in SUMMARY_FEEDS:
        return rows
    for w in waves:
        wid = wave_id_for(family, w)
        for emit_at, part, idx in summary_schedule(w):
            if now < emit_at or now - emit_at > SUMMARY_KEEP:
                continue
            title, body = build_summary(family, part)
            text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())
            link = f"{SITE}/wave/{wid}/summary" + ("" if idx == 1 else f"-{idx}")
            rows.append(_synthetic_row(title, link, emit_at, body, text, _best_image(part), "", "", 0, "high", "summary"))
    return rows


def apply_waves_and_chronicle(conn, cfg: dict, repo_root: Path, rows: list, now: datetime) -> tuple[list, dict]:
    region = str(cfg.get("region_id") or "").lower()
    family = FAMILIES.get(region)
    stats: dict = {}
    if not family:
        return rows, stats
    local = load_local(conn, now - timedelta(hours=16))
    peer = load_peer_incidents(cfg, repo_root)
    out = list(rows)
    pool = [d for d in wave_pool(local, peer) if _item_dt(d) <= now + timedelta(minutes=5)]
    waves = split_waves(dedupe_reports(pool))
    front = summaries_for(family, region, waves, now)
    if front:
        stats["wave_summaries"] = len(front)
    if region in CHRONICLE_FEEDS:
        ch = chronicle_item(region, family, local + peer, now)
        if ch:
            front.append(ch)
            stats["chronicle_item"] = 1
    return front + out, stats
