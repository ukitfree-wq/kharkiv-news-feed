"""Attack-wave clustering and the 20:00 daily incident chronicle (feed side).

Attack wave (decisions 16.12.2026): incident items of a region (all districts, Telegram and
media, main and primary feeds; short held posts included) with no gap longer than 20 minutes
form one wave. Thin steps (<300 chars) are never emitted on their own and published items are
not changed. After 20 min of quiet (or 120 min after the start of a very long wave) ONE
structured summary item is emitted, only in the primary feed (kharkiv-primary, odesa-primary,
dnipro-primary; Lviv: its only feed). Its link/guid is derived from region + Kyiv time of the
earliest incident, so main and primary feeds compute the same id. No nf:story_id, no plugin change.

Daily chronicle: at 20:00 Kyiv each primary feed (kharkiv-primary, odesa-primary,
dnipro-primary) emits one synthetic item «Головне за день у <місті> <D місяця>: …» (17.12):
the day's attacks (00:00-20:00, short held ones included, deduplicated across mirror channels)
plus 3-5 other top local events, or a news-only digest on days without attacks.
It stays in the feed for at least 6 hours. AI text, strict fail-closed AI fact-check.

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
from newsfeed import chronicle_services as _svc
from newsfeed import chronicle_attacks as _atk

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
    # КАБ only as a whole word: «кабелю», «кабінет», «кабмін» are not guided bombs (20.12 Odesa DTEK repair)
    r"|\b(?:шахед|геран[ьі]|бпла|fpv|фпв|ракет(?!к))\w*|(?<![а-яіїєґa-z])каб(?:ами|ів|ах|ом|и|у)?(?![а-яіїєґa-z])"
    r"|атакува\w*|атакують|під\s+завал"
    # 23.12 Odesa: «Ворог продовжив терор Одеси» is a strike report too
    r"|(?:ворог|росі)\w*\s+[^.!?]{0,30}?терор",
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
                 "link_menu", "kh_event", "kh_feature", "advertorial", "ai_non_regional", "other_region", "national_non_local", "allcaps_post")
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
                                                   "greeting", "protocol", "link_menu", "advertorial",
                                                   "ai_non_regional", "other_region", "national_non_local", "allcaps_post")):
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


def _district_conflict(a: dict, b: dict) -> bool:
    """Two reports that each name exactly one (different) city district are different strikes, even if the
    wording is nearly identical («Ворог атакував БпЛА Київський район» vs «… Салтівський район»)."""
    for fam in DISTRICTS:
        da = _districts_in(a.get("title") or "", fam)
        db_ = _districts_in(b.get("title") or "", fam)
        if len(da) == 1 and len(db_) == 1 and da[0] != db_[0]:
            return True
    return False


def _same_report(a: dict, b: dict) -> bool:
    ta, tb = _norm(a.get("title")), _norm(b.get("title"))
    if ta and ta == tb:
        return True
    if _district_conflict(a, b):
        return False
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


# ------------------------------------------------------------------ 17.12.2026: retellings of one incident are one report
# kharkiv-wave-20261217-1355-efd81d: the prosecutor post t.me/prokuratura_kharkiv/31707 (drone hit a civilian
# car in the village Плоске, Куп'янський район; 86-year-old killed, 66-year-old wounded) plus 4 media rewrites of
# it (dumka, atn, 2day, status-quo) were counted as 5 reports -> a "wave". Media retellings of the same single
# incident (same settlement / same victims' ages / same quoted source, no new strike) collapse into one report.
_SETTLEMENT_RE = re.compile(
    r"\b(?:сел[оіі]|селі|селищ[еі]|смт)\s+([А-ЯІЇЄҐ][\w'’ʼ-]+(?:\s+[А-ЯІЇЄҐ][\w'’ʼ-]+)?)"
    r"|\b(?:міста|місті|місто|селища|селищі)\s+([А-ЯІЇЄҐ][\w'’ʼ-]+)",
)
_AGE_RE = re.compile(r"\b(\d{1,3})[-\s]?(?:річн\w*|рок(?:и|ів)\b)", re.I)
_NEW_STRIKE_TITLE_RE = re.compile(
    r"ще\s+один|ще\s+одна|ще\s+одне|повторн|знову|вдруге|втретє|чергов\w*\s+(?:удар|атак|влучанн)|нов\w*\s+(?:удар|атак|влучанн)",
    re.I,
)
_CITY_MENTION = {
    "kharkiv": r"\bхарк(?:ів|ові|ова|ову|овом|івськ\w*\s+район)\b",
    "odesa": r"\bодес(?:а|і|у|ою)\b",
    "dnipro": r"\bдніпр(?:о|і|а|ом)\b(?!опетровщ)",
    "lviv": r"\bльв(?:ів|ові|ова|ову)\b",
}


def _retell_blob(r: dict) -> str:
    return " ".join((m.get("title") or "") + ". " + (m.get("content_text") or "") for m in r.get("_members", [r]))


def _settlements(blob: str) -> set[str]:
    out = set()
    for m in _SETTLEMENT_RE.finditer(blob or ""):
        name = (m.group(1) or m.group(2) or "").lower().replace("’", "'").replace("ʼ", "'")
        if name:
            out.add(name[:6])
    return out


def _ages(blob: str) -> set[str]:
    return {m.group(1) for m in _AGE_RE.finditer(blob or "")}


def _quoted_sources(blob: str) -> set[str]:
    low = (blob or "").lower()
    out = set()
    for key, rx in (("prok", r"прокуратур"), ("dsns", r"\bдснс|рятувальник"), ("police", r"поліц"),
                    ("ova", r"\bова\b|синєгубов|кіпер|ганж|голова\s+обл"), ("mayor", r"міськ\w*\s+голов|мер\b")):
        if re.search(rx, low):
            out.add(key)
    return out


def _is_media_report(r: dict) -> bool:
    return not any(_is_tg(m) for m in r.get("_members", [r]))


def _same_single_incident(a: dict, b: dict, family: str = "") -> bool:
    """Media retelling of the same single incident as an earlier report."""
    if not (_is_media_report(a) or _is_media_report(b)):
        return False  # official channels post new steps / updates: keep them apart
    for r in (a, b):
        if _NEW_STRIKE_TITLE_RE.search(r.get("title") or ""):
            return False
    ta, tb = _item_dt(a), _item_dt(b)
    fa = min([d for d in (a.get("_first_dt"), ta) if d] or [ta])
    fb = min([d for d in (b.get("_first_dt"), tb) if d] or [tb])
    if fa and fb and abs(fa - fb) > timedelta(hours=3):
        return False
    ba, bb = _retell_blob(a), _retell_blob(b)
    sa, sb = _settlements(ba), _settlements(bb)
    if sa and sb and not (sa & sb):
        return False
    aa, ab = _ages(ba), _ages(bb)
    if sa & sb:
        # same village / town: same victims, or both about the same kind of target and no conflicting ages
        if aa & ab:
            return True
        return not (aa and ab) and bool(re.search(r"авто|автівк", ba, re.I) and re.search(r"авто|автівк", bb, re.I))
    # no settlement named in one of them: same victims' ages (two or more) and a shared quoted source
    if len(aa & ab) >= 2 and (_quoted_sources(ba) & _quoted_sources(bb)):
        return True
    return False


def collapse_retellings(reports: list[dict], family: str = "") -> list[dict]:
    """Merge media retellings of one single incident into the earliest / official report."""
    groups: list[list[dict]] = []
    for it in sorted(reports, key=lambda d: d["_first_dt"]):
        for g in groups:
            if any(_same_single_incident(it, m, family) for m in g):
                g.append(it)
                break
        else:
            groups.append([it])
    out = []
    for g in groups:
        if len(g) == 1:
            out.append(g[0])
            continue
        best = sorted(g, key=lambda d: (_rank_safe(d), -_len(d), d["_first_dt"]))[0]
        best = dict(best)
        members = []
        for d in g:
            members.extend(d.get("_members", [d]))
        best["_members"] = members
        best["_first_dt"] = min(d["_first_dt"] for d in g)
        best["_retellings"] = len(g)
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
    weapon = "Шахеди" if re.search(r"шахед|бпла|дрон", blob) else ("Ракети" if re.search(r"ракет(?!к)", blob) else "Ворог")
    verb = "вдарили" if weapon != "Ворог" else "атакував"
    city = {"kharkiv": "Харкова", "odesa": "Одеси", "dnipro": "Дніпра", "lviv": "Львова"}.get(family, "")
    city_dat = CITY_DAT.get(family, city)
    oblast = {"kharkiv": "Харківщині", "odesa": "Одещині", "dnipro": "Дніпропетровщині", "lviv": "Львівщині"}.get(family, "")
    ds = _districts(texts) if family == "kharkiv" else []
    in_city = bool(re.search(city.lower()[:-1] if city else "$^", blob)) or bool(ds)
    if len(ds) >= 2:
        where = f"по {_NUMWORD.get(len(ds), str(len(ds)))} районах {city}"
    elif len(ds) == 1:
        where = f"по {ds[0]}у району {city}" if ds[0].endswith("ий") else f"по {ds[0]} району {city}"
        where = where.replace("ськийу", "ському").replace("цькийу", "цькому")
    elif in_city:
        where = f"по {city_dat}"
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







def _finish_row(row: dict, reports: list[dict], cfg: dict, region: str) -> dict:
    """Photos (mirrored, 1-3), no media-outlet names, brand line at the end."""
    paras = row["content_html"].split("\n")
    cleaned = []
    for para in paras:
        m = re.match(r"^<p>(.*)</p>$", para, re.S)
        if not m:
            cleaned.append(para)
            continue
        inner = m.group(1)
        em = re.search(r"\s*<em>\((.*?)\)</em>\s*$", inner)
        tail = ""
        if em:
            tail = em.group(0)
            if _MEDIA_NAMES_RE.search(html.unescape(em.group(1))):
                tail = ""
            inner = inner[:em.start()]
        if re.fullmatch(r"<strong>[^<>]{3,80}</strong>", inner.strip()):
            cleaned.append(para)  # block header («Інші головні події дня»)
            continue
        prefix = ""
        pm = re.match(r"^(<strong>(?:\d\d:\d\d|О \d\d:\d\d повідомили|Уранці|Зранку|Вранці|Удень|Вдень|Увечері|Ввечері)(?::</strong> |</strong> — ))", inner)
        if pm:
            prefix, inner = pm.group(1), inner[pm.end():]
        if row.get("_objectiv_chronicle") and "<a " in inner and "</a>" in inner:
            cleaned.append("<p>" + prefix + inner + tail + "</p>")
            continue
        inner = strip_media_attribution(html.unescape(inner))
        if not inner:
            continue
        cleaned.append("<p>" + prefix + html.escape(inner, quote=False) + tail + "</p>")
    # No sign-off (user decision 16.12 16:15): the site plugin adds its own attribution.
    row["content_html"] = strip_signoff("\n".join(cleaned))
    row["content_text"] = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", row["content_html"])).split())
    row["title"] = strip_media_attribution(row["title"]) or row["title"]
    imgs = _mirror_images(reports)
    row["lead_image"] = imgs[0] if imgs else ""
    row["images_json"] = json.dumps(imgs)
    row["images"] = list(imgs)
    if row.get("synthetic") == "chronicle":
        return row  # photos are placed inline under their events by apply_chronicle_photos()
    # extra photos go into the body: the feed writer collects images from the HTML
    if len(imgs) > 1:
        row["content_html"] += "\n" + "\n".join(
            f'<p><img src="{html.escape(u, quote=True)}" alt=""/></p>' for u in imgs[1:])
    return row

# ------------------------------------------------------------------ photos, media names, branding (16.12 14:12)
_MIRROR = None  # set per run by main via set_mirror()

BRAND_DEFAULT = {
    # genitive form, as used after «редакція»
    "kharkiv": "Першого Вільного", "kharkiv-primary": "Першого Вільного",
    "dnipro": "ДніпроБлогера", "dnipro-primary": "ДніпроБлогера",
    "odesa": "Таймс Одеса", "odesa-primary": "Таймс Одеса",
}


def set_mirror(mirror) -> None:
    global _MIRROR
    _MIRROR = mirror
    try:
        from newsfeed import image_dedup

        if mirror is not None:
            image_dedup.set_roots([Path(mirror.staging), Path(mirror.public_dir)])
    except Exception:
        pass


_SIGNOFF_RE = re.compile(r"\s*<p>\s*(?:<em>)?\s*(?:Зведення|Хроніку(?:\s+подій)?)\s+підготувала\s+редакція\b.*?</p>", re.S | re.I)


def strip_signoff(body: str) -> str:
    return _SIGNOFF_RE.sub("", body or "").strip()


def brand_line(cfg: dict, region: str, kind: str = "summary") -> str:
    brand = ((cfg.get("wave_summary") or {}).get("brand") or BRAND_DEFAULT.get(region) or "").strip()
    if not brand:
        return ""
    lead = "Хроніку подій підготувала редакція" if kind == "chronicle" else "Зведення підготувала редакція"
    return f"{lead} «{brand}»."


_AP = "['’ʼ" + chr(96) + "]"
_MEDIA_NAMES_RE = re.compile(
    "(?:«|\")?(?:Думк\\w*|DUMKA(?:\\.MEDIA)?|KHARKIV\\s*Today|Харків\\s*Тудей|Накипіло|Об" + _AP + "?єктив|"
    "Суспільн\\w*(?:\\s+(?:Харків\\w*|Харков\\w*|Одес\\w*|Дніпр\\w*|Львів\\w*|Львов\\w*|Новини))?|АТН|Status\\s*Quo|Слобідськ\\w*\\s+кра\\w+|Ґвар\\w*|Гвар\\w*|Gwara(?:\\s*Media)?|Mykharkov|Мій\\s+Харків|"
    "Інфосіті|Укрінформ|Українська\\s+правда|\\bУП\\b|РБК(?:-Україна)?|Лівий\\s+берег|Бабель|Радіо\\s+Свобода|Depo\\.\\w+|Вечірній\\s+Харків|Главком|ТСН|УНІАН|Цензор\\.НЕТ|Медіа[-\\s]?центр|24\\s*(?:tv|канал)|24tv\\.ua|Kharkiv\\s*Today|Objectiv|Объектив|Наше\\s+Місто|Дніпро\\s+Оперативний|Dnepr\\.info|Пушкінська|Інтент|Intent|048\\.ua|Одеське\\s+життя|Думська|ZAXID\\.NET|Твоє\\s+місто|Львівський\\s+портал)(?:»|\")?",
    re.I,
)
_MEDIA_WORD = "(?:" + _MEDIA_NAMES_RE.pattern + ")"
_MEDIA_VERB = r"(?:повідомил[оаи]|повідомлял[оаи]|повідомляють|повідомляє|пишуть|пише|написа\w+|зазначил[оаи]|передають|передає|інформують|інформує|уточнил[оаи]|дода\w+)"


def _singular_verb(v: str) -> str:
    low = v.lower()
    for pl, sg in (("повідомляють", "повідомляє"), ("пишуть", "пише"), ("передають", "передає"),
                   ("інформують", "інформує"), ("повідомили", "повідомив")):
        if low == pl:
            return sg
    return v


_OFFICIAL_WORD_RE = re.compile(r"мер|голов|ова\b|хова|рва|дснс|поліц|прокурат|рад[аи]|терехов|синєгубов|начальник|ситуаційн", re.I)


def _is_media_part(x: str) -> bool:
    return bool(_MEDIA_NAMES_RE.search(x)) and not _OFFICIAL_WORD_RE.search(x)


_SOURCEISH_RE = re.compile(
    r"мер|голов|ова\b|хова|рва|дснс|поліц|прокурат|рад[аи]|начальник|ситуаційн|служб|речник|прес|мініст|генштаб|штаб|"
    r"терехов|синєгубов|зеленськ|військов|адміністрац|комунальн|рятувальник|медик", re.I)


def _strip_media_lists(t: str) -> str:
    """Attribution naming several sources: drop media outlets, keep official ones.
    "повідомляють KHARKIV Today та Харківська ОВА" -> "повідомляє Харківська ОВА";
    if only media are named, the whole attribution clause is removed."""
    pat = re.compile(r"(,?\s*)(?:як\s+)?(" + _MEDIA_VERB + r"|за\s+даними|за\s+інформацією)\s+"
                     r"(?:видання\s+|журналістів\s+)?([^.;!?]*?(?:,|\sта\s|\sі\s|\sй\s)[^.;!?]*?)(?=\s*[.,;!?]|$)", re.I)

    def fix(m):
        sep, v, lst = m.group(1), m.group(2), m.group(3)
        parts = [x.strip() for x in re.split(r"\s*(?:,|\sта\s|\sі\s|\sй\s)\s*", lst) if x.strip()]
        if len(parts) < 2 or not any(_is_media_part(x) for x in parts):
            return m.group(0)
        if any((not _is_media_part(x)) and not _SOURCEISH_RE.search(x) for x in parts):
            return m.group(0)
        if False:
            return m.group(0)
        keep = [x for x in parts if not _is_media_part(x)]
        if not keep:
            return ""
        joined = keep[0] if len(keep) == 1 else ", ".join(keep[:-1]) + " та " + keep[-1]
        vv = _singular_verb(v) if len(keep) == 1 and not v.lower().startswith("за") else v
        lead = ", " if sep.strip().startswith(",") else (" " if sep else "")
        return f"{lead}{vv} {joined}"
    return pat.sub(fix, t)



_MEDIA_ONLY_SENT_RE = re.compile(
    r"^\s*(?:про\s+це|як\s+(?:про\s+це\s+)?повідомля\w*)\s*,?\s*(?:повідомля\w*|пише|пишуть|передає|передають|інформу\w*|повідомил\w*)\s+"
    + _MEDIA_WORD + r"\s*[.!]?\s*$", re.I)


def strip_media_attribution(text: str) -> str:
    # Remove attributions to media outlets; keep official sources.
    # A sentence that is only "Про це повідомляє <media>." carries no fact: drop it.
    text = " ".join(x for x in _sentences(text) if not _MEDIA_ONLY_SENT_RE.match(x.strip()))
    t = _strip_media_clauses(text)
    t = _strip_media_lists(t)

    def paren(m):
        parts = [x.strip() for x in m.group(1).split(";") if x.strip()]
        keep = [x for x in parts if not _MEDIA_NAMES_RE.search(x)]
        return " (" + "; ".join(keep) + ")" if keep else ""
    t = re.sub(r"\s*\(((?:[^()]*(?:повідомляє|за даними|передає)[^()]*))\)", paren, t)
    t = re.sub(r"\s*\[[^\]]*\]", lambda m: "" if _MEDIA_NAMES_RE.search(m.group(0)) else m.group(0), t)
    t = re.sub(r"\s*(?:Як|Про це)\s+(?:передавал\w+|передає|повідомлял\w+|повідомляє|писал\w+|пише|інформувал\w+|інформує)\s+" + _MEDIA_WORD + r"\s*,\s*", " ", t, flags=re.I)
    t = re.sub(r"(?:За|Як)\s+(?:" + _MEDIA_VERB + r"|даними|інформацією|повідомленням)\s+(?:видання\s+|журналісти\s+)?" + _MEDIA_WORD + r"\s*,\s*(\w)",
               lambda m: m.group(1).upper(), t, flags=re.I)
    t = re.sub(r"(?:За|Як)\s+" + _MEDIA_VERB + r"\s+(?:видання\s+|журналісти\s+)?" + _MEDIA_WORD + r"\s*,\s*(\w)",
               lambda m: m.group(1).upper(), t, flags=re.I)

    def lead_media(m):
        rest = m.group(1)
        return rest[:1].upper() + rest[1:]
    t = re.sub(r"(?:^|(?<=[.!?]\s))(?:Видання|Журналісти|Сайт)?\s*" + _MEDIA_WORD + r"\s+" + _MEDIA_VERB +
               r"\s*,?\s*(?:що\s+)?(\w.*)", lead_media, t, flags=re.I)
    t = re.sub(r",?\s*(?:як\s+)?" + _MEDIA_VERB + r"\s+(?:видання\s+|журналістам\s+|сайту\s+)?" + _MEDIA_WORD +
               r"\b(?:\s+о\s+\d\d:\d\d)?", "", t, flags=re.I)
    t = re.sub(r",?\s*(?:за\s+інформацією|за\s+даними|за\s+повідомленням|за\s+словами)\s+(?:видання\s+|журналістів\s+)?"
               + _MEDIA_WORD + r"\b", "", t, flags=re.I)
    t = re.sub(r",?\s*(?:передає|повідомляє|пише|інформує)\s+" + _MEDIA_WORD + r"\b", "", t, flags=re.I)
    t = t.strip()
    t = re.sub(r"(^|(?<=[.!?]\s))(?:Як\s+)?(?:передає|повідомляє|пише|інформує|повідомило|повідомили)\s+(?=про це\b)",
               lambda m: m.group(1), t, flags=re.I)
    if t != text:
        t = re.sub(r"(^|(?<=[.!?]\s))про це\s+", lambda m: m.group(1), t, flags=re.I)
    t = re.sub(r"(^|(?<=[.!?]\s))(\w)", lambda m: m.group(1) + m.group(2).upper(), t)
    t = re.sub(r"^[,;:]\s*(\w)", lambda m: m.group(1).upper(), t)
    t = re.sub(r"\s{2,}", " ", t)
    t = re.sub(r"\s+([.,;:!?])", r"\1", t)
    t = re.sub(r",\s*\.", ".", t)
    t = re.sub(r"\(\s*\)", "", t)
    t = _strip_media_clauses(t.strip())
    t = _strip_media_inline(t.strip())
    t = _strip_media_clauses(t.strip())
    if media_mention(t):
        kept = [x for x in _sentences(t) if not media_mention(x)]
        t = " ".join(kept)
    t = re.sub(r"\s{2,}", " ", t).strip(" ,;:")
    if t and t[0].islower():
        t = t[0].upper() + t[1:]
    return t.strip()



_MEDIA_SAY = (r"(?:повідоми(?:в|ла|ло|ли)|повідомлял[оаи]|повідомля[єю]ть|писал[оаи]|пише|пишуть|написал[оаи]|зазначил[оаи]|уточнил[оаи]|"
              r"передал[оаи]|передає|передають|інформу[єю]ть|інформувал[оаи]|розповіл[оаи]|розповіда[єю]ть|навел[оаи]|наводить|"
              r"опублікувал[оаи]|показал[оаи]|дода(?:ло|ли|є|ють)|дізнал\w+|з['’ʼ]ясувал[оаи])")
_MEDIA_GENERIC = r"(?:видання|медіа|ЗМІ|телеканал|інтернет-видання)"
_MEDIA_REF = r"(?:(?:«|\")?" + _MEDIA_WORD + r"|(?:" + _MEDIA_GENERIC + r")\s+(?:«|\")?" + _MEDIA_WORD + r"|" + _MEDIA_WORD + r"|" + _MEDIA_GENERIC + r")(?:»|\")?(?![\w-])"


def _strip_media_inline(t: str) -> str:
    """Media attributions in any position (LLM summaries):
    "О 08:37 видання Думка повідомило, що, за попередніми даними, X" -> "О 08:37, за попередніми даними, X"
    "…, яку навело видання KHARKIV Today, удар …" -> "…, удар …"
    "О 09:06 видання також повідомило, що Y" -> "О 09:06 стало відомо, що Y"."""
    flags = re.I
    # relative clause: ", яку/яке/які навело видання X,"
    t = re.sub(r",?\s*(?:яку|яке|який|які|що)\s+(?:навел[ои]|наводить|оприлюднил[ои]|поширил[ои]|опублікувал[ои]|переда[єло]+)\s+"
               + _MEDIA_REF + r"(?=\s*[,.;])", "", t, flags=flags)
    # "з посиланням на видання X"
    t = re.sub(r",?\s*(?:з|із)\s+посиланням\s+на\s+" + _MEDIA_REF, "", t, flags=flags)
    # subject before verb: "[О 08:37] видання Думка [також] повідомило, [що] ..."
    def subj(m):
        lead = m.group(1) or ""
        comma_after = m.group(2) or ""
        rest = m.group(3) or ""
        if rest[:2].lower() == "що" and rest[2:3] in (" ", ","):
            rest = rest[3:].lstrip()
        if lead.strip():
            return lead.rstrip().rstrip(",") + " " + rest
        return rest[:1].upper() + rest[1:]
    t = re.sub(r"(?:(?<=^)|(?<=[.!?]\s)|(?<=\s))"
               r"((?:О\s+\d\d[:.]\d\d|Близько\s+\d\d[:.]\d\d|Згодом|Пізніше|Раніше|Невдовзі|Також),?\s+)?"
               + _MEDIA_REF + r"\s+(?:також\s+|пізніше\s+|згодом\s+)?" + _MEDIA_SAY +
               r"(?:\s+з\s+посиланням\s+на\s+[^,]{3,60})?\s*(,)?\s*(що\s+)?",
               lambda m: subj(m), t, flags=flags)
    # trailing / middle: ", як повідомляє видання X" / ", повідомляє X" / "— пише X"
    t = re.sub(r"\s*[,–—-]?\s*(?:як\s+|про\s+що\s+)?" + _MEDIA_SAY + r"\s+(?:журналіст\w+\s+)?" + _MEDIA_REF +
               r"(?=\s*[,.;:!?]|\s*$)", "", t, flags=flags)
    # "за даними / за інформацією / за повідомленням [видання] X"
    def za(m):
        if _MEDIA_NAMES_RE.search(m.group(1)) or re.match(_MEDIA_GENERIC + r"$", m.group(1).strip("«»\""), re.I):
            return ""
        return m.group(0)
    t = re.sub(r"(?:^|(?<=\s)|(?<=,))(?:за|згідно\s+з)\s+(?:даними|інформацією|повідомленням|версією|словами)\s+(" + _MEDIA_REF + r")\s*,?\s*",
               lambda m: za(m), t, flags=flags)
    # bare generic "видання також повідомило, що"
    t = re.sub(r"(?:^|(?<=\s))" + _MEDIA_GENERIC + r"\s+(?:також\s+)?" + _MEDIA_SAY + r"\s*,?\s*(що\s+)?",
               lambda m: "стало відомо, " + (m.group(1) or ""), t, flags=flags)
    t = re.sub(r"((?:^|(?<=[.!?]\s))(?:О|Близько)\s+\d\d[:.]\d\d),?\s+що,?\s+", r"\1 ", t, flags=flags)
    t = re.sub(r"\s*»", lambda m: "" if t.count("«") < t.count("»") else m.group(0), t)
    t = re.sub(r"\s{2,}", " ", t)
    t = re.sub(r"\s+([.,;:!?])", r"\1", t)
    t = re.sub(r",\s*,", ",", t)
    t = re.sub(r"(^|(?<=[.!?]\s)),\s*", r"\1", t)
    t = re.sub(r"^(\w)", lambda m: m.group(1).upper(), t.strip())
    return t.strip()


_MEDIA_NAME_FULL = r"(?:«|\")?(?:" + _MEDIA_NAMES_RE.pattern + r"|Ґвара(?:\s+Медіа)?)(?:\s+Медіа)?(?:»|\")?"
_MEDIA_SUBJ = r"(?:(?:видання|медіа|телеканал|інтернет-видання)\s+)?" + _MEDIA_NAME_FULL


def _strip_media_clauses(t: str) -> str:
    """Drop a whole media attribution clause, keeping the fact:
    "Як повідомляє медіа «Ґвара Медіа», є поранені." -> "Є поранені."
    "За даними «Думки», рятувальники працювали." -> "Рятувальники працювали."
    "Ґвара Медіа повідомила про пожежу." -> "Повідомили про пожежу." (fact kept, no name)."""
    flags = re.I
    start = r"(?:(?<=^)|(?<=[.!?]\s))"
    verb = _MEDIA_SAY

    def cap_rest(prefix_len_text):
        return prefix_len_text[:1].upper() + prefix_len_text[1:]

    # leading "Як повідомляє [медіа] X, ..." / "[медіа] X повідомило, що ..." is handled below
    t = re.sub(start + r"(?:як\s+|про\s+це\s+)?(?:повідомля\w*|пише|пишуть|писал\w+|передає|передають|передавал\w+|інформу\w+|зазнача\w+)\s+"
               + _MEDIA_SUBJ + r"\s*,\s*(\w.*)$", lambda m: cap_rest(m.group(1)), t, flags=flags)
    # leading "За даними [видання] X, ..." only when no official is in the same clause
    def za(m):
        clause = m.group(1)
        if _SOURCEISH_RE.search(clause):
            return m.group(0)
        return cap_rest(m.group(2))
    t = re.sub(start + r"((?:за|згідно\s+з)\s+(?:даними|інформацією|повідомленням|версією)\s+(?:видання\s+|медіа\s+)?[^,]{1,60}?)\s*,\s*(\w.*)$",
               za, t, flags=flags)
    # leading "[видання] X повідомило/повідомила [про] ..."
    def lead(m):
        rest = m.group(1)
        if rest.lower().startswith("що "):
            rest = rest[3:]
            return cap_rest(rest)
        if rest.lower().startswith("про "):
            return "Повідомлялося " + rest
        return cap_rest(rest)
    t = re.sub(start + _MEDIA_SUBJ + r"\s+(?:також\s+)?" + verb + r"\s*,?\s*(\w.*)$", lead, t, flags=flags)
    # middle "..., як повідомляє [медіа] X, ..." / "..., повідомляє X."
    t = re.sub(r",\s*(?:як\s+)?" + verb + r"\s+" + _MEDIA_SUBJ + r"\s*(?=[,.])", "", t, flags=flags)
    return t


# 29.12.2026: «АТН» matched inside «приватного» (27.12 chronicles rejected with «media name: атн», and sentences
# about private houses were deleted from the facts). A media name must start and end at a word boundary; Ukrainian
# inflection endings stay allowed («Думки», «Суспільним», «Ґварі»).
_MEDIA_BOUNDED_NAMES = (_MEDIA_NAMES_RE.pattern.replace(r"\bУП\b", "УП")
                        .replace("Ґвар\\w*|Гвар\\w*", r"Ґвар[аиіуюєю]\w*|Гвар[аиіуюєю]\w*"))
_MEDIA_NAMES_BOUNDED_RE = re.compile(
    r"(?<![\w])(?:" + _MEDIA_BOUNDED_NAMES + r")(?!(?-i:[а-яіїєґa-z]))", re.I)


def media_mention(text: str) -> str:
    """The first media-outlet mention (name or generic «видання …» / «медіа») in text, or ''."""
    t = text or ""
    m = _MEDIA_NAMES_BOUNDED_RE.search(t)
    if m:
        return m.group(0)
    m = re.search(r"\b(?:видання|медіа|ЗМІ)\b(?:\s+«[^»]+»)?", t, re.I)
    return m.group(0) if m else ""


_ALERT_BANNER_RE = re.compile(r"alert|tryvoh|tryvog|trivog|тривог|тревог|povitryan", re.I)
_BANNER_DIM_RE = re.compile(r"(?<!\d)(\d{2,4})\s?[xх×]\s?(\d{2,4})(?!\d)", re.I)


def is_alert_banner(u: str) -> bool:
    """Generic alert banners (e.g. Alert-1024x324.png) or extreme banner aspect ratios known from the file name."""
    from urllib.parse import unquote, urlparse

    try:
        name = unquote(urlparse(u or "").path.rsplit("/", 1)[-1]).lower()
    except Exception:
        name = (u or "").lower()
    if _ALERT_BANNER_RE.search(name):
        return True
    for m in _BANNER_DIM_RE.finditer(name):
        w, h = int(m.group(1)), int(m.group(2))
        if w >= 100 and h >= 20 and (w / h >= 2.4 or h / w >= 2.4):
            return True
    return False


def _mirror_images(reports: list[dict], limit: int = 3) -> list[str]:
    # Best 1-3 photos from the source posts, copied into the region's img/ via the shared mirror.
    # Only URLs whose file exists (staged or published) are returned.
    urls: list[str] = []
    cands = sorted(reports, key=lambda d: (0 if re.search(r"загин|поранен|постражд", (d.get("title") or "") + (d.get("content_text") or ""), re.I) else 1,
                                          -_len(d)))
    for d in cands:
        for m in [d] + list(d.get("_members", [])):
            pool = [m.get("lead_image") or ""]
            try:
                pool += [u for u in json.loads(m.get("images_json") or "[]") if isinstance(u, str)]
            except Exception:
                pass
            for u in pool:
                if u and u not in urls and not is_alert_banner(u):
                    urls.append(u)
    def _stale(u: str) -> bool:
        m = re.search(r"/(20\d\d)/(\d\d)/", u) or re.search(r"(20\d\d)-(\d\d)-\d\d", u)
        if not m:
            return False
        y, mo = int(m.group(1)), int(m.group(2))
        now = datetime.now(KYIV)
        return (y, mo) < (now.year, now.month) or "alert" in u.lower() or "logo" in u.lower()
    fresh = [u for u in urls if not _stale(u)]
    urls = fresh + [u for u in urls if _stale(u)] if len(fresh) >= 1 else []
    from newsfeed import image_dedup

    mirrored_all: list[str] = []
    for u in urls:
        mirrored = _mirror_one(u)
        if mirrored and mirrored not in mirrored_all:
            mirrored_all.append(mirrored)
    # collapse near-identical photos (same picture re-encoded by different channels), largest version kept
    return image_dedup.dedupe_images(mirrored_all)[:limit]


def _mirror_one(u: str) -> str:
    from urllib.parse import urlparse

    mir = _MIRROR
    host = (urlparse(u).hostname or "").lower()
    if mir is None:
        return u if host == "ukitfree-wq.github.io" else ""
    if host == "ukitfree-wq.github.io":
        name = Path(urlparse(u).path).name
        if (mir.public_dir / name).is_file() or (mir.staging / name).is_file():
            return u
        return ""
    try:
        if mir._wanted(u):
            new = mir.mirror_url(u)
            return new if new != u else ""
        stem = mir._name_stem(u)
        found = mir._existing(stem)
        if found is None:
            found = mir._download(u, stem, "")
        return mir.base_url + found.name if found is not None else ""
    except Exception as exc:
        log.warning("wave image mirror failed: %s", type(exc).__name__)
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
# dative / locative, as used after «по»
CITY_DAT = {"kharkiv": "Харкову", "odesa": "Одесі", "dnipro": "Дніпру", "lviv": "Львову"}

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
    if _district_channel_repost(m, "kharkiv"):
        if _chron_feed(m).startswith(("tg-kupiansk-", "tg-kupyansk-", "web-kupiansk-")):
            return ATTRIB["tg-synegubov"]
        return ""
    fid = (m.get("feed_id") or "").split(":")[-1]
    if fid in ATTRIB:
        return ATTRIB[fid]
    if fid in MEDIA_NAME:
        return f"повідомляє {MEDIA_NAME[fid]}"
    pub = (m.get("publisher") or "").replace("Telegram-канал ", "").strip()
    return f"повідомляє {pub}" if pub else ""


_ABBR_RE = re.compile(r"\b(?:м|вул|просп|обл|р-н|ім|тис|грн|ст|с|смт|пл|пров|кв|ч|п|пп|абз|розд)\.$", re.I)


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


_TYPO_FIX = [
    (r"\bза офіційно інформацією", "за офіційною інформацією"),
    (r"\bдеклокувал", "деблокувал"), (r"\bвнасоідок", "внаслідок"), (r"\bКиєвському", "Київському"),
    (r"\bушпитал", "госпіталіз"), (r"\bприйшовся\b", "припав"),
]


def _tidy(s: str) -> str:
    s = s.replace("“", '"').replace("”", '"').replace(chr(96), "'")
    s = s.replace("З місяця удару", "З місця удару").replace("з місяця удару", "з місця удару")
    s = re.sub(r"немишлянськоиу", lambda m: "Немишлянському" if m.group(0)[0].isupper() else "немишлянському", s, flags=re.I)
    s = re.sub(r"\s+([,.])", r"\1", s)
    for rx, rp in _TYPO_FIX:
        s = re.sub(rx, rp, s, flags=re.I)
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
           ("БпЛА", r"бпла|безпілотн|дрон"), ("ракети", r"ракет(?!к)"), ("КАБи", r"\bкаб(?:и|ів|ами|ах)?\b")]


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



# ------------------------------------------------------------------ casualty totals (16.12, fix of the "40 injured" bug)
_NUMWORD_ALL = {
    "одна": 1, "один": 1, "одну": 1, "одного": 1, "однієї": 1, "одної": 1,
    "двоє": 2, "двох": 2, "два": 2, "дві": 2,
    "троє": 3, "трьох": 3, "три": 3,
    "четверо": 4, "чотирьох": 4, "чотири": 4,
    "п'ятеро": 5, "п'ятьох": 5, "п'яти": 5, "п'ять": 5,
    "шестеро": 6, "шістьох": 6, "шести": 6, "шість": 6,
    "семеро": 7, "сімох": 7, "семи": 7, "сім": 7,
    "восьмеро": 8, "вісьмох": 8, "восьми": 8, "вісім": 8,
    "дев'ятеро": 9, "дев'ятьох": 9, "дев'яти": 9, "дев'ять": 9,
    "десятеро": 10, "десятьох": 10, "десяти": 10, "десять": 10,
}
_NUMTOK = r"(?<![:.\d])\b(\d{1,3}|" + "|".join(sorted((re.escape(k) for k in _NUMWORD_ALL), key=len, reverse=True)) + r")"
_NOT_AGE = (r"(?!\s*-?\s*річн|\s*рок|\s+(?:січня|лютого|березня|квітня|травня|червня|липня|серпня|вересня|"
            r"жовтня|листопада|грудня)\b|\s*[:.]\d)")
_PERSON = r"(?:люд\w*|особ\w*|осіб|місцян\w*|громадян\w*|мешкан\w*|харків\w*|доросл\w*|діт\w*|дитин\w*|жін\w*|чоловік\w*|підліт\w*)"
_INJ_WORD = r"(?:постраждал\w*|поране\w*|дістал\w*\s+поранен\w*|зазнал\w*\s+поранен\w*|госпіталізован\w*)"
_DEAD_WORD = r"(?:загин\w*|загибл\w*)"


def _numval(tok: str) -> int | None:
    tok = (tok or "").lower().replace("’", "'").replace("ʼ", "'")
    if tok.isdigit():
        return int(tok)
    return _NUMWORD_ALL.get(tok)


def _cas_numbers(s: str) -> tuple[int | None, int | None]:
    """(injured, dead) explicitly stated in one sentence; ages («40-річна», «40 років») are never counts."""
    low = " ".join((s or "").lower().replace("’", "'").replace("ʼ", "'").split())
    inj = dead = None
    if re.search(r"постраждал|поранен|госпіталіз", low) and not re.search(
            r"без постраждалих|ніхто не постраждав|ніхто не постраждали|постраждалих немає|немає постраждалих|"
            r"інформаці\w* про постраждалих|можуть|уточнюється|з'ясовується|житло постраждал|постраждал\w*\s+(?:будин|осел|кварт)", low):
        pats = [
            _NUMTOK + _NOT_AGE + r"\s+(?:\w+\s+){0,2}?" + _INJ_WORD,
            r"постраждал\w*\s+(?:ще\s+|загалом\s+|наразі\s+)?" + _NUMTOK + _NOT_AGE + r"\b",
            r"(?:серед|кількість)\s+постраждалих\s*[-–—:]?\s*(?:ще\s+)?" + _NUMTOK + _NOT_AGE + r"\b",
            r"поранен\w*\s+(?:дістали|отримали|зазнали)\s+" + _NUMTOK + _NOT_AGE + r"\b",
        ]
        for rx in pats:
            for m in re.finditer(rx, low):
                n = _numval(m.group(1))
                if n and n < 200:
                    inj = max(inj or 0, n)
            if inj:
                break
        if inj is None and re.search(
                r"(?:одна людина|один чоловік|одна жінка|одна особа)\s+постраждал|постражда(?:ла|в)\s+(?:одна|один)\b|"
                r"є постраждал(?:ий|а)\b|одного постраждалого|одну постраждалу|ще одна людина постраждала",
                low):
            inj = 1
    if re.search(r"загин|загиб", low) and not re.search(
            r"можуть\s+(?:бути|знаходитись|перебувати)|під завалами (?:шукають|можуть)|ніхто не загин|загиблих немає",
            low):
        pats = [
            _NUMTOK + _NOT_AGE + r"\s+(?:\w+\s+){0,1}?" + _DEAD_WORD,
            _DEAD_WORD + r"\s+(?:ще\s+)?" + _NUMTOK + _NOT_AGE + r"\s+" + _PERSON,
            r"загину(?:ло|ли)\s+(?:ще\s+)?" + _NUMTOK + _NOT_AGE + r"\b",
        ]
        for rx in pats:
            for m in re.finditer(rx, low):
                n = _numval(m.group(1))
                if n and n < 100:
                    dead = max(dead or 0, n)
            if dead:
                break
        if dead is None and re.search(
                r"загинул[аи]\s+(?:одна|один)\b|(?:одна людина|один чоловік|одна жінка)\s+загинул|"
                r"(?:один|одного)\s+загибл|загибл[уа]\s+людин|виявили загибл|тіло\s+(?:\w+\s+){0,2}?(?:жінки|чоловіка|людини)|"
                r"є загибл(?:ий|а)\b",
                low):
            dead = 1
    return inj, dead


_CAS_EARLIER_RE = re.compile(
    r"^(?:станом\s+на|близько|о)\s+\d\d[:.]\d\d|повідомлял\w*\s+про|\bраніше|\bспочатку|на\s+той\s+(?:час|момент)|\bпізніше", re.I)

_CUMUL_RE = re.compile(
    r"загалом|наразі\s+відомо|станом\s+на|на\s+цю\s+хвилину|вже\s+відомо|кількість\s+(?:постраждалих|загиблих|поранених)|"
    r"внаслідок\s+(?:сьогоднішнього\s+|ворожого\s+|російського\s+|масованого\s+)*(?:обстрілу|атаки|ударів)\s+(?:харкова|одеси|дніпра|міста)|"
    r"унаслідок\s+(?:сьогоднішнього\s+|ворожого\s+|російського\s+|масованого\s+)*(?:обстрілу|атаки|ударів)\s+(?:харкова|одеси|дніпра|міста)|"
    r"відомо\s+про\s+(?:\d+|двох|трьох|трьох)\s+загиблих",
    re.I)

# Official priority for totals: OVA / its head, then the mayor / city council, then DSNS, then police / prosecutor.
_CAS_TIER = {
    "tg-synegubov": 0, "tg-kharkivoda": 0, "tg-oda": 0, "tg-kiper": 0, "tg-lukashuk": 0,
    "tg-terekhov": 1, "tg-cityrada": 1, "tg-omva": 1, "tg-omva-lysak": 1, "tg-koval": 1,
    "tg-filatov": 1, "tg-city": 1,
    "tg-dsns": 2,
    "tg-police": 3, "tg-prokuratura": 3, "tg-patrol": 3, "tg-natpolice": 3,
}
_QUOTE_TIER = [
    (0, re.compile(r"синєгубов|синегубов|кіпер|ганж\w*|\bова\b|хова\b|обласн\w*\s+(?:військов\w*\s+)?адміністрац", re.I)),
    (1, re.compile(r"терехов|філатов|лисак|коваль|міськ\w*\s+голов|мер\b|мера\b|міськрад|міської ради|ситуаційн\w*\s+центр", re.I)),
    (2, re.compile(r"дснс|рятувальник", re.I)),
    (3, re.compile(r"поліц|прокурат", re.I)),
]


def _cas_tier(m: dict, text: str) -> int | None:
    fid = (m.get("feed_id") or "").split(":")[-1]
    if fid in _CAS_TIER:
        return _CAS_TIER[fid]
    direct = fid.startswith("tg-") and fid not in _REPOSTER_IDS
    for tier, rx in _QUOTE_TIER:
        if rx.search(text):
            return tier if direct else tier + 0.5  # a media report quoting an official ranks just below that official
    return None


def wave_casualty_totals(family: str, wave: list[dict]) -> tuple[int | None, int | None]:
    """(injured, dead) for the summary lead.

    Figures are read from every source text of the wave BEFORE sentence dedup (dedup could drop or
    overwrite an official casualty sentence). For each metric the latest statement of the
    highest-priority official source wins (OVA/head, mayor, DSNS, police/prosecutor); cumulative
    ("загалом", "наразі відомо") statements beat per-district ones. Media figures only fill in
    when no official statement exists, and then the latest one is used (never the maximum)."""
    recs: list[dict] = []  # {dt, tier, cum, inj, dead, official}
    for rep in wave:
        members = rep.get("_members", [rep])
        for m in members:
            title = (m.get("title") or "").strip()
            txt = _clean_text(title, m.get("content_text"))
            pieces = _sentences(txt)
            if title and title not in txt:
                pieces = [title] + pieces
            whole = title + " " + txt
            tier = _cas_tier(m, whole)
            post_cum = bool(_CUMUL_RE.search(title))
            bg = False
            for s0 in pieces:
                if _BACKGROUND_RE.search(s0):
                    bg = True
                if bg or _PAST_RE.search(s0) or _META_RE.search(s0) or _CAS_EARLIER_RE.search(s0):
                    continue
                inj, dead = _cas_numbers(s0)
                if inj is None and dead is None:
                    continue
                cum = post_cum or bool(_CUMUL_RE.search(s0))
                district = bool(_districts_in(s0, family)) and not cum
                recs.append({"dt": _item_dt(m) or rep["_first_dt"], "tier": tier, "cum": cum,
                             "district": district, "inj": inj, "dead": dead})
    def pick(metric: str) -> int | None:
        xs = [r for r in recs if r[metric] is not None]
        if not xs:
            return None
        official = [r for r in xs if r["tier"] is not None]
        pool = official or xs
        if official:
            best = min(r["tier"] for r in pool)
            pool = [r for r in pool if r["tier"] == best]
        cum = [r for r in pool if r["cum"]]
        if not cum:
            return max(pool, key=lambda r: r["dt"])[metric]
        chosen = max(cum, key=lambda r: r["dt"])
        # a later update from the same source that is not tied to one district and does not lower
        # the cumulative figure replaces it (e.g. OVA 09:42 "6 постраждалих" -> 10:18 "Постраждали 8 людей")
        later = [r for r in pool if not r["cum"] and r["dt"] > chosen["dt"] and not r["district"]
                 and r[metric] >= chosen[metric]]
        if later:
            chosen = max(later, key=lambda r: r["dt"])
        return chosen[metric]
    return pick("inj"), pick("dead")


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


# ------------------------------------------------------------------ LLM composition (gpt-6.1-terra) + post-check
LLM_MODEL = "gpt-6.1-terra"
SUMMARY_MIN, SUMMARY_MAX = 1200, 2500
_LLM_CACHE: dict[str, tuple[str, str] | None] = {}


def _cache_get(conn, key: str):
    if conn is None:
        return None
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS wave_summaries (key TEXT PRIMARY KEY, title TEXT, body TEXT, created_at TEXT)")
        r = conn.execute("SELECT title, body FROM wave_summaries WHERE key = ?", (key,)).fetchone()
        return (r[0], r[1]) if r else None
    except Exception:
        return None


def _cache_put(conn, key: str, title: str, body: str) -> None:
    if conn is None:
        return
    try:
        conn.execute("INSERT OR REPLACE INTO wave_summaries (key, title, body, created_at) VALUES (?, ?, ?, ?)",
                     (key, title, body, datetime.now(timezone.utc).isoformat()))
        conn.commit()
    except Exception as exc:
        log.warning("wave summary cache write failed: %s", exc)


# ------------------------------------------------------------------ 17.12.2026 (late): per-day frozen chronicle + failure backoff
# Root cause of the repeated OpenAI calls on 17.12 evening: the AI chronicle / daily caches were keyed by a hash of the
# source text, which changes whenever the evening pool changes, so every run missed the cache and regenerated +
# fact-checked the chronicle again; failures were never cached at all, so a rejected chronicle was retried every run.
CHRONICLE_MAX_ATTEMPTS = 3
CHRONICLE_RETRY_COOLDOWN = timedelta(minutes=30)
WAVE_MAX_ATTEMPTS = 3
WAVE_RETRY_COOLDOWN = timedelta(minutes=30)
_CHRON_OUTCOME: dict = {}  # per chronicle_item call: {"failed": bool, "auth": bool, "attempted": bool}
_AI_AUTH_FAILED = False


def _note_ai_exception(exc: BaseException) -> None:
    """401/403 from OpenAI (revoked / invalid key) => stop retrying for the rest of the day."""
    global _AI_AUTH_FAILED
    if getattr(exc, "code", None) in (401, 403):
        _AI_AUTH_FAILED = True


def _cache_latest_prefix(conn, prefix: str):
    if conn is None:
        return None
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS wave_summaries (key TEXT PRIMARY KEY, title TEXT, body TEXT, created_at TEXT)")
        r = conn.execute("SELECT key, body FROM wave_summaries WHERE key LIKE ? ORDER BY created_at DESC LIMIT 1",
                         (prefix + "%",)).fetchone()
        return (r[0], r[1]) if r else None
    except Exception:
        return None


def _chron_frozen_key(region: str, day) -> str:
    return f"chron-frozen:{region}:{day.isoformat()}"


def _chron_fail_key(region: str, day) -> str:
    return f"chron-fail-v2:{region}:{day.isoformat()}"


def _chron_frozen_get(conn, region: str, day) -> dict | None:
    got = _cache_get(conn, _chron_frozen_key(region, day))
    if not got or not got[1]:
        return None
    try:
        row = json.loads(got[1])
        return row if isinstance(row, dict) and row.get("title") else None
    except Exception:
        return None


def _chron_frozen_put(conn, region: str, day, row: dict) -> None:
    if conn is None:
        return
    _cache_put(conn, _chron_frozen_key(region, day), "chron-frozen", json.dumps(row, ensure_ascii=False, default=str))


def _fail_state(conn, key: str) -> dict:
    got = _cache_get(conn, key)
    if got and got[1]:
        try:
            d = json.loads(got[1])
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def _retry_blocked(conn, key: str, now: datetime, max_attempts: int, cooldown: timedelta) -> str:
    """'' when a new AI attempt is allowed, else the reason it is blocked."""
    if conn is None:
        return ""
    st = _fail_state(conn, key)
    if not st:
        return ""
    if st.get("auth"):
        return "OpenAI auth error (401/403) or missing key earlier today"
    if int(st.get("attempts") or 0) >= max_attempts:
        return f"daily attempt cap reached ({st.get('attempts')}/{max_attempts})"
    last = _dt(st.get("last"))
    if last is not None and now - last < cooldown:
        return f"cooldown after failed attempt ({int((now - last).total_seconds() // 60)} min ago)"
    return ""


def _record_failure(conn, key: str, now: datetime, auth: bool) -> None:
    if conn is None:
        return
    st = _fail_state(conn, key)
    st = {"attempts": int(st.get("attempts") or 0) + 1, "last": _iso(now), "auth": bool(auth or st.get("auth"))}
    _cache_put(conn, key, "fail", json.dumps(st))


def _legacy_daily_ai(conn, region: str, day) -> tuple[str, str] | None:
    """Newest fact-checked AI daily article stored earlier today under the old content-hash keys."""
    got = _cache_latest_prefix(conn, f"fc1-daily-ai:{region}:{day.isoformat()}:")
    if not got or not got[1]:
        return None
    try:
        t_, b_ = json.loads(got[1])
        return (t_, b_) if t_ and b_ else None
    except Exception:
        return None


def summary_signature(family: str, wave: list[dict]) -> tuple[frozenset, tuple]:
    """(districts, casualty figures) of a wave part, to decide whether a second summary is justified."""
    districts = set()
    for rep in wave:
        d = _report_district(rep, family)
        if d:
            districts.add(d)
    sents, corrected, _q = _collect(family, wave)
    districts = {corrected.get(d, d) for d in districts}
    figs = []
    for d in sorted(districts | {""}):
        xs = [x for x in sents if corrected.get(x["district"], x["district"]) == d and not _UNCERTAIN_RE.search(x["s"])]
        w_, k_ = _casualties([(x["dt"], x["s"]) for x in xs])
        figs.append((d, w_ or 0, k_ or 0))
    return frozenset(districts), tuple(figs)


def _plain(body: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", body or ""))


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[:.]\d+)?", text or ""))


_PLACE_RE = re.compile(r"\b([А-ЯІЇЄҐ][а-яіїєґ'’ʼ-]{2,}(?:щин|ськ|зьк|цьк|ів|ин|ов|ев|піль|пілл|град)\w*)\b")


def _place_stem(w: str) -> str:
    return w.lower().replace("’", "'").replace("ʼ", "'")[:6]


def _numbers(text: str) -> set[str]:
    out = set()
    for x in re.findall(r"\d+(?:[:.]\d+)?", text or ""):
        out.add(x)
        for part in re.split(r"[:.]", x):
            out.add(part.lstrip("0") or "0")
        out.add(x.lstrip("0") or "0")
    return out


_PLACE_SUFFIX = re.compile(r"(?:щина|щини|щині|щину|ський|ського|ському|ським|ська|ської|ську|зьк\w+|цьк\w+|"
                           r"івка|івці|ове|еве|пілля|град)\b", re.I)
_CAP_WORD_RE = re.compile(r"\b[А-ЯІЇЄҐ][а-яіїєґ'’ʼ-]{3,}\b")


def _places(text: str) -> set[str]:
    return {_place_stem(w) for w in _CAP_WORD_RE.findall(text or "") if _PLACE_SUFFIX.search(w)}


def summary_postcheck(body: str, source: str, min_len: int = SUMMARY_MIN,
                      totals: tuple[int | None, int | None] | None = None) -> list[str]:
    """Deterministic checks: numbers and place names must come from the input, length, no repeated sentences."""
    text = _plain(body)
    problems = []
    n = len(text.strip())
    if not (min_len <= n <= SUMMARY_MAX):
        problems.append(f"length {n}")
    src_nums = _numbers(source)
    bad_nums = sorted(x for x in _numbers(text) if x not in src_nums and (x.lstrip("0") or "0") not in src_nums)
    if bad_nums:
        problems.append("numbers not in input: " + ", ".join(bad_nums))
    src_places = _places(source) | {_place_stem(w) for w in re.findall(r"[А-ЯІЇЄҐа-яіїєґ'’-]+", source)}
    bad_places = sorted(w for w in {w for w in _CAP_WORD_RE.findall(text) if _PLACE_SUFFIX.search(w)}
                        if _place_stem(w) not in src_places)
    if bad_places:
        problems.append("places not in input: " + ", ".join(bad_places))
    sents = []
    for x in _sentences(text):
        x = re.sub(r"^[^,]{3,30} район, близько \d\d:\d\d\.\s*", "", x)
        if len(x) >= 45:
            sents.append(x)
    for i, a in enumerate(sents):
        for b in sents[i + 1:]:
            if _norm(a) == _norm(b) or _tok_overlap(a, b) >= 0.85:
                problems.append("repeated sentence: " + a[:60])
                break
    if re.search(r"[<>]|\*\*|^#", text):
        problems.append("markup")
    mm = media_mention(text)
    if mm:
        problems.append("media name: " + mm)
    if totals is not None:
        paras_ = [x for x in re.split(r"\n+", text) if x.strip()]
        lead_txt = paras_[0] if paras_ else text
        li, lk = _lead_counts(lead_txt)
        wi, ki = totals
        if (li or 0) != (wi or 0):
            problems.append(f"lead injured {li} != {wi}")
        if (lk or 0) != (ki or 0):
            problems.append(f"lead dead {lk} != {ki}")
    return problems


def _strip_media_body(body: str) -> str:
    out = []
    for para in (body or "").split("\n"):
        m = re.match(r"^<p>(.*)</p>$", para, re.S)
        if not m:
            out.append(para)
            continue
        inner = strip_media_attribution(html.unescape(m.group(1)))
        if inner:
            out.append("<p>" + html.escape(inner, quote=False) + "</p>")
    return "\n".join(out)


def _lead_counts(lead: str) -> tuple[int | None, int | None]:
    """(injured, dead) as stated in the lead sentence «За останніми даними, …»."""
    m = re.search(r"За останніми даними,(.*)$", lead)
    seg = m.group(1) if m else lead
    inj = dead = None
    num = r"(\d+|одн\w*|двоє|двох|троє|трьох|четверо|чотирьох|п'ятеро|шестеро|семеро|восьмеро)"
    mi = re.search(r"постраждал\w*\s+(?:щонайменше\s+)?" + num, seg.replace("’", "'").replace("ʼ", "'"), re.I)
    if mi:
        inj = _numval(mi.group(1)) or (1 if mi.group(1).lower().startswith("одн") else None)
    elif re.search(r"є постраждалі|є інформація про постраждалих", seg, re.I):
        inj = 1
    md = re.search(r"загинул\w*\s+" + num, seg.replace("’", "'").replace("ʼ", "'"), re.I)
    if md:
        dead = _numval(md.group(1)) or (1 if md.group(1).lower().startswith("одн") else None)
    return inj, dead


def _llm_summary(title: str, lead: str, facts: list[tuple[str, list[str]]], aftermath: list[str],
                 source: str, cache_key: str, min_len: int = SUMMARY_MIN,
                 totals: tuple[int | None, int | None] | None = None, last_try: bool = False,
                 feedback: str = "") -> tuple[str, str] | None:
    """Ask gpt-6.1-terra to compose the summary; return None when unavailable or post-check fails."""
    import os

    if (os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("WAVE_LLM_TEST")) \
            or os.environ.get("WAVE_LLM", "1") == "0":
        return None
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        log.warning("wave summary: OPENAI_API_KEY is not set; using deterministic text")
        return None
    if feedback:
        cache_key = cache_key + ":fix:" + hashlib.sha1(feedback.encode()).hexdigest()[:10]
    if cache_key in _LLM_CACHE:
        return _LLM_CACHE[cache_key]
    blocks = [f"ЗАГОЛОВОК (залиш як є): {title}", f"ВСТУП (можна трохи переформулювати, факти не змінюй): {lead}"]
    for d, lines in facts:
        blocks.append(f"ФАКТИ — {d}:\n" + "\n".join("- " + x for x in lines))
    if aftermath:
        blocks.append("НАСЛІДКИ ТА РОБОТА СЛУЖБ:\n" + "\n".join("- " + x for x in aftermath))
    prompt = (
        "Ти редактор новин. Склади українською мовою структурований підсумок атаки лише з наведених фактів.\n"
        "Вимоги:\n"
        "1. Перший абзац — вступ (можна трохи переформулювати, факти й цифри не змінюй).\n"
        "2. Далі по одному зв'язному абзацу на кожен район у тому порядку, як подано; кожен починається з назви району "
        "і часу, як у заголовку блоку фактів. Жоден факт не повторюй двічі й не переказуй той самий удар кількома реченнями.\n"
        "3. Цифри постраждалих і загиблих — лише останні. Якщо ранні повідомлення про постраждалих суперечать пізнішим "
        "офіційним, ранні не згадуй зовсім — ні кількість, ні деталі (наприклад, раннє «одному постраждалому надали "
        "допомогу на місці», якщо пізніше названо інших поранених).\n"
        "4. Джерело вказуй простим текстом у реченні («повідомив мер Ігор Терехов», «за даними ОВА»), без дужок зі списком джерел.\n"
        "5. Лапки — лише для справжніх прямих цитат із названим автором.\n"
        "6. Нічого не вигадуй: жодних нових чисел, часу, місць, імен чи наслідків. Не додавай власних оцінок.\n"
        "7. Наслідки та роботу служб подай окремим останнім абзацом, який починається словами «Наслідки та робота служб.».\n"
        "8. Загальна довжина тексту — від 1400 до 2200 символів: розкрий факти з блоків окремими реченнями з деталями, "
        "але без повторів і без вигадок. Останнім може бути короткий абзац про наслідки та роботу служб.\n"
        "9. Виправ очевидні одруківки джерел.\n"
        "10. НЕ називай жодних медіа, видань, сайтів чи телеканалів і не пиши «видання», «медіа», «ЗМІ». "
        "Джерелом можуть бути лише офіційні особи та служби (ОВА, мер, міськрада, ДСНС, поліція, прокуратура). "
        "Факти без офіційного джерела подавай без атрибуції.\n"
        "11. Числа загиблих і постраждалих у вступі не змінюй.\n"
        "Поверни лише текст: заголовок першим рядком, далі абзаци, розділені порожнім рядком. Без markdown.\n\n"
        + "\n\n".join(blocks)
        + (("\n\nФАКТЧЕКІНГ ВІДХИЛИВ ПОПЕРЕДНІЙ ВАРІАНТ. Виправ ці проблеми і пиши лише те, що прямо є у фактах "
            "та джерелах, із точною прив'язкою жертв до місця: " + feedback[:800]) if feedback else "")
    )
    result = None
    try:
        import urllib.request

        payload = json.dumps({"model": LLM_MODEL, "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=payload, method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode())
        except Exception as exc:
            _note_ai_exception(exc)
            raise
        out = (data["choices"][0]["message"]["content"] or "").strip()
        lines = [x.strip() for x in out.split("\n") if x.strip()]
        if len(lines) >= 2:
            new_title = lines[0].lstrip("# ").strip()
            paras = lines[1:]
            body = "\n".join(f"<p>{html.escape(x)}</p>" for x in paras)
            if last_try and media_mention(_plain(body)):
                body = _strip_media_body(body)
            problems = summary_postcheck(body, source + " " + lead + " " + title, min_len, totals)
            if new_title and not new_title.startswith("Підсумок"):
                problems.append("title")
            if problems:
                log.warning("wave summary: LLM output rejected (%s); using deterministic text", "; ".join(problems)[:300])
            else:
                result = (new_title, body)
    except Exception as exc:  # network, quota, format: fall back cleanly
        log.warning("wave summary: LLM unavailable (%s); using deterministic text", type(exc).__name__)
    _LLM_CACHE[cache_key] = result
    return result


_CLARIFY_SENT_RE = re.compile(r"^\s*Спочатку\s+(?:повідомлял|повідомля)\w*", re.I)
_PAREN_ATTR_RE = re.compile(r"\s*\((?=[^()]*(?:повідом|за\s+даними|передає|пише|інформує|уточн))[^()]*\)", re.I)
_INLINE_ATTR_RE = re.compile(
    r"(?:,\s*|\s+)(?:як\s+)?(?:повідоми(?:в|ла|ли)|повідомляє|повідомляють|уточни(?:в|ла|ли)|зазначи(?:в|ла|ли)|"
    r"розпові(?:в|ла|ли)|написа(?:в|ла|ли)|за\s+словами|за\s+даними|за\s+інформацією)\s+[^,.]*"
    r"(?:мер|голов|Терехов|Синєгубов|ОВА|ХОВА|рад[аи]|ДСНС|поліц|адміністрац|центр)\w*[^,.]*", re.I)


_BUILDING_TYPES = (
    ("highrise", r"багатоповерх|багатоквартирн|поверх"),
    ("private", r"приватн\w*\s+(?:будин|осел)"),
    ("enterprise", r"підприємств|промзон|промислов"),
    ("kindergarten", r"дитсад|дошкільн"),
    ("school", r"школ|навчальн\w*\s+заклад"),
    ("hospital", r"лікарн|медичн\w*\s+заклад"),
)


def _fact_tags(t: str) -> set[str]:
    tags = set()
    for name, rx in (("hit", r"влуч|удар|атакув|вдари"), ("fire", r"пожеж|горит|горі|зайнял"),
                     ("collapse", r"обвал|обруш|верхн\w*\s+поверх"), ("casualty", r"постражд|поранен|загин|загибл"),
                     ("building", r"будин|багатоповерх|багатоквартир")):
        if re.search(rx, t, re.I):
            tags.add(name)
    return tags


def clean_fallback_body(body: str, family: str) -> str:
    """Deterministic fallback without repetition: per district at most 3 distinct facts, no
    clarification sentences, no parenthetical attributions, at most one short attribution per paragraph."""
    out = []
    for para in body.split("\n"):
        m = re.match(r"^<p>(.*)</p>$", para, re.S)
        if not m:
            out.append(para)
            continue
        text = html.unescape(m.group(1))
        text = _PAREN_ATTR_RE.sub("", text)
        sents = _sentences(text)
        head = ""
        hm = re.match(r"^([^,]{3,30} район, близько \d\d:\d\d\.)\s*", text)
        if hm:
            head = hm.group(1)
            rest = text[hm.end():]
            sents = _sentences(rest)
        kept: list[str] = []
        attr_used = False
        for x in sents:
            x = x.strip()
            if (not x or _CLARIFY_SENT_RE.search(x) or re.search(r"згодом\s+місце\s+удару\s+уточнили", x, re.I)
                    or (head and kept and re.match(r"^\s*(?:за\s+)?уточнен\w*\s+інформац", x, re.I))):
                continue
            has_attr = bool(_INLINE_ATTR_RE.search(x))
            core = _INLINE_ATTR_RE.sub("", x).strip()
            if has_attr and attr_used:
                x = core if core.endswith((".", "!", "?")) else core.rstrip(",;:") + "."
                has_attr = False
            if len(re.sub(r"\W", "", x)) < 12:
                continue
            dup = False
            for y in kept:
                if _tok_overlap(x, y) >= 0.5 or _loose_dup(x, y):
                    dup = True
                    break
                tx, ty = _fact_tags(x), _fact_tags(y)
                if tx and tx <= ty and not re.search(r"\d", x):
                    dup = True
                    break
                if head and tx and ty and len(tx & ty) / len(tx | ty) >= 0.5 and _tok_overlap(x, y) >= 0.25:
                    dup = True
                    break
                bx = {b for b, rx in _BUILDING_TYPES if re.search(rx, x, re.I)}
                by = {b for b, rx in _BUILDING_TYPES if re.search(rx, y, re.I)}
                if head and (bx & by or ("collapse" in ty and bx)) and not re.search(
                        r"\d|постражд|поранен|загин|загибл|пожеж", x, re.I) \
                        and not re.search(r"ще\s+один|ще\s+одне|повторн|знову|друг\w*\s+удар", x, re.I):
                    dup = True  # same hit on the same kind of building, already described
                    break
                if head and tx and ty and "hit" in tx and "hit" in ty and not (tx - ty - {"hit", "building"}) \
                        and not re.search(r"\d|пожеж|обвал|обруш|постражд|поранен|загин", x, re.I):
                    dup = True
                    break
            if dup:
                continue
            if has_attr:
                attr_used = True
            kept.append(x)
            if head and len(kept) >= 3:
                break
            if not head and len(kept) >= 4:
                break
        if not kept and not head:
            continue
        new = (head + " " if head else "") + " ".join(kept)
        new = re.sub(r"\s{2,}", " ", new).strip()
        out.append("<p>" + html.escape(new, quote=False) + "</p>")
    return "\n".join(out)


# ------------------------------------------------------------------ mandatory AI fact-check gate (17.12.2026)
# Every new wave summary (LLM or deterministic) and every AI-written 20:00 chronicle must pass an independent
# gpt-6.1-terra fact-check against the raw source posts before it is published/frozen. Fail closed: a rejection,
# an API error or invalid JSON means the wave summary is not published at all (no unverified fallback).
_FACT_CHECKER = None  # injectable hook for tests: fn(kind, title, body, sources_text) -> dict | str
_FC_MEM: dict[str, tuple[bool, list[str]]] = {}
_FILLER_RE = re.compile(
    r"у\s+наведених\s+даних\s+немає|інформації\s+про\s+роботу\s+служб[^.]*немає|дані\s+відсутні"
    r"|інформація\s+(?:уточнюється|відсутня)|деталі\s+уточнюються|подробиці\s+уточнюються"
    r"|інформація\s+про\s+(?:постраждалих|наслідки)\s+(?:уточнюється|відсутня)", re.I)


def set_fact_checker(fn) -> None:
    """Tests: install a fake fact-checker (None restores the default)."""
    global _FACT_CHECKER
    _FACT_CHECKER = fn
    _FC_MEM.clear()


def fact_check_active() -> bool:
    """Strict AI fact-checking is on in production/CI (outside pytest) or when a test hook / WAVE_FACTCHECK_TEST is set.
    WAVE_FACTCHECK=0 disables it explicitly."""
    import os

    if _FACT_CHECKER is not None or os.environ.get("WAVE_FACTCHECK_TEST"):
        return True
    if os.environ.get("WAVE_FACTCHECK", "1") == "0":
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return True  # production / CI: always strict (a missing key or API error => nothing unverified is published)


def summary_filler_reason(title: str, body: str) -> str:
    t = (title or "") + " " + _plain(body)
    m = _FILLER_RE.search(t)
    return m.group(0) if m else ""


def _source_posts_text(items: list[dict], limit: int = 40) -> str:
    out, seen = [], set()
    for r in items:
        for m in [r] + list(r.get("_members", []) or []):
            k = m.get("canonical_url") or m.get("source_url") or m.get("key") or id(m)
            if k in seen:
                continue
            seen.add(k)
            dt = _item_dt(m) or _item_dt(r)
            ts = dt.astimezone(KYIV).strftime("%d.%m.%Y %H:%M") if dt else (m.get("published_at") or "")
            pub = m.get("publisher") or m.get("feed_id") or r.get("feed_id") or ""
            txt = " ".join((m.get("content_text") or "").split())[:2500]
            out.append(f"[{len(out) + 1}] канал/видання: {pub} | час публікації: {ts} (Київ)\n"
                       f"Заголовок: {' '.join((m.get('title') or '').split())}\nТекст: {txt}")
            if len(out) >= limit:
                return "\n\n".join(out)
    return "\n\n".join(out)


def _parse_factcheck(raw) -> tuple[bool, list[str]] | None:
    if isinstance(raw, dict):
        data = raw
    else:
        s = (raw or "").strip()
        fence = chr(96) * 3
        if s.startswith(fence):
            s = s[len(fence):]
            s = re.sub(r"^json\s*", "", s, flags=re.I)
        if s.endswith(fence):
            s = s[:-len(fence)]
        s = s.strip()
        try:
            data = json.loads(s)
        except Exception:
            m = re.search(r"\{.*\}", s, re.S)
            if not m:
                return None
            try:
                data = json.loads(m.group(0))
            except Exception:
                return None
    if not isinstance(data, dict) or not isinstance(data.get("pass"), bool):
        return None
    issues = data.get("issues") or []
    if isinstance(issues, str):
        issues = [issues]
    if not isinstance(issues, list):
        return None
    ok = data["pass"] and not issues
    return ok, [str(x) for x in issues]


def _factcheck_call(prompt: str) -> str:
    import os
    import urllib.request

    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("OPENAI_API_KEY is not set")
    payload = json.dumps({"model": LLM_MODEL,
                          "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=payload, method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode())
    except Exception as exc:
        _note_ai_exception(exc)
        raise
    return (data["choices"][0]["message"]["content"] or "").strip()


_FC_RULES = (
    "Ти суворий фактчекер новин. Перевір текст нижче ЛИШЕ за наведеними сирими постами-джерелами.\n"
    "Відхили текст (pass=false), якщо є хоча б одна з проблем:\n"
    "a) Неправильна прив'язка до місця: кожна кількість загиблих/поранених/постраждалих і кожна деталь удару має "
    "стосуватися саме того місця, яке вказане в джерелах. Не можна приписувати жертв з області/району області "
    "(наприклад, с. Плоске, Куп'янський район) району міста (наприклад, Київський район Харкова) чи навпаки, "
    "або називати обласний удар ударом по місту.\n"
    "b) Вигадані або непідтверджені факти: кожен район, вулиця, населений пункт, тип зброї, час, кількість жертв і "
    "наслідок у заголовку й тексті мають прямо підтверджуватися джерелами.\n"
    "c) Порожні фрази-заповнювачі («Інформації про роботу служб у наведених даних немає», «деталі уточнюються», "
    "«інформація уточнюється» тощо), або текст ні про що / обрубок, або це не справжня хвиля атаки з кількох повідомлень "
    "про удари (а переказ наслідків, ремонту, попередньої доби тощо).\n"
    "d) Змішані в один текст непов'язані інциденти (різні події в різних місцях, подані як одна атака зі спільними жертвами).\n"
    "Перефразування допустиме, якщо зміст не змінено. Назви офіційних осіб не є проблемою.\n"
    "Відповідай ЛИШЕ JSON без markdown: {\"pass\": true|false, \"issues\": [\"короткий опис кожної проблеми\"]}. "
    "Якщо проблем немає: {\"pass\": true, \"issues\": []}.\n\n"
)

_FC_RULES_DAILY = (
    "Ти суворий фактчекер новин. Перевір підсумок дня (заголовок і текст) ЛИШЕ за наведеними сирими постами-джерелами.\n"
    "Підсумок може мати блок про обстріли і блок «Інші головні події дня» з не пов'язаними з атаками місцевими новинами "
    "(кримінал, комуналка, транспорт, рішення влади тощо) або лише такі новини — це нормально, а не помилка.\n"
    "Відхили текст (pass=false), якщо є хоча б одна з проблем:\n"
    "a) Неправильна прив'язка до місця: кожна кількість загиблих/поранених і кожна деталь події має стосуватися саме "
    "того місця (міста, району, громади), яке вказане в джерелах; обласну подію не можна видавати за міську чи навпаки.\n"
    "b) Вигадані або непідтверджені факти: кожен населений пункт, район, вулиця, тип зброї, час, дата, кількість, сума, "
    "термін покарання, посада, ім'я і наслідок у заголовку й тексті мають прямо підтверджуватися джерелами.\n"
    "c) Неправильна дата: подію з джерела про інший день (наприклад, попередня доба чи давня дата) подано як подію "
    "цього дня. Формулювання «<дата> повідомили, що…» для події без дати в джерелі — допустиме.\n"
    "d) Змішані в один текст непов'язані події або місцева новина подана як наслідок обстрілу (чи навпаки).\n"
    "e) Заголовок підсумовує щось, чого немає в тексті, або перебільшує зміст. Початок заголовка — назва рубрики підсумку дня "
    "(«Головне за день у Харкові / у Дніпрі / в Одесі <дата>:», «Підсумки дня на Харківщині, <дата>:», «Хроніка дня у Харкові / "
    "в Одесі / у Дніпрі …:», «Чим жила Одещина <дата>:», «Вечірнє зведення з Дніпропетровщини, <дата>:», «Що сталося в … / на … "
    "<дата>:», «Головні події дня …», «… за день, <дата>:») для всієї області, а не твердження, що всі події сталися в місті; "
    "перевіряй лише частину після двокрапки. Підзаголовки розділів (<h2>, <h3>) — лише рубрикація, не факти.\n"
    "f) Порожні фрази-заповнювачі («інформація уточнюється», «деталі уточнюються» тощо) або текст-обрубок.\n"
    "Допустимо: добова хроніка включає атаки попереднього вечора та ночі й сьогоднішні повідомлення прокуратури чи влади про них. Не відхиляй заголовок або текст лише тому, що головна атака сталася попереднього вечора чи ночі, якщо дата вказана правильно." + "\n"
    "Перефразування й узагальнення в заголовку допустимі, якщо зміст не змінено. Назви офіційних осіб не є проблемою.\n"
    "Відповідай ЛИШЕ JSON без markdown: {\"pass\": true|false, \"issues\": [\"короткий опис кожної проблеми\"]}. "
    "Якщо проблем немає: {\"pass\": true, \"issues\": []}.\n\n"
)


def run_fact_check(kind: str, title: str, body: str, sources_text: str) -> tuple[bool, list[str]]:
    """(passed, issues). Fail closed: any exception / invalid JSON => (False, [...])."""
    fill = summary_filler_reason(title, body)
    if fill:
        return False, ["фраза-заповнювач: " + fill]
    ck = kind + ":" + hashlib.sha1((title + body + sources_text).encode()).hexdigest()
    if ck in _FC_MEM:
        return _FC_MEM[ck]
    label = ("ЗВЕДЕННЯ ХВИЛІ АТАКИ" if kind == "wave" else
             "ПІДСУМОК ДНЯ (20:00): ОБСТРІЛИ ТА/АБО ІНШІ ГОЛОВНІ МІСЦЕВІ ПОДІЇ" if kind == "daily" else "ХРОНІКА ДНЯ (20:00)")
    rules = _FC_RULES_DAILY if kind == "daily" else _FC_RULES
    sources_text = _svc.add_fact_context(kind, sources_text)
    if kind != "wave" and _svc.MARK in sources_text:
        rules = rules + _svc.FACT_RULES
        issues = _svc.body_problems(title, body)
        if issues:
            return False, issues
    prompt = (rules + f"{label}\nЗАГОЛОВОК: {title}\nТЕКСТ:\n{_plain(body)}\n\n"
              "СИРІ ПОСТИ-ДЖЕРЕЛА:\n" + sources_text)
    try:
        raw = _FACT_CHECKER(kind, title, body, sources_text) if _FACT_CHECKER is not None else _factcheck_call(prompt)
        parsed = _parse_factcheck(raw)
    except Exception as exc:
        log.warning("%s fact-check: unavailable (%s); fail closed", kind, type(exc).__name__)
        return False, ["fact-check unavailable: " + type(exc).__name__]
    if parsed is None:
        log.warning("%s fact-check: invalid JSON; fail closed", kind)
        return False, ["fact-check invalid JSON"]
    ok, issues = parsed
    if not ok and not issues:
        issues = ["fact-check rejected"]
    if ok:
        _FC_MEM[ck] = (ok, issues)  # cache passes only; failures are retried on the next run
    return ok, issues


def fact_check_wave_summary(title: str, body: str, wave: list[dict]) -> tuple[bool, list[str]]:
    return run_fact_check("wave", title, body, _source_posts_text(wave))

def build_summary(family: str, wave: list[dict], conn=None) -> tuple[str, str] | None:
    """(title, body) or None when the mandatory AI fact-check failed / was unavailable (do not publish)."""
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
    legacy_w = max(sum(v for d, v in per_w.items() if d), per_w.get("", 0)) or None
    legacy_k = max(sum(v for d, v in per_k.items() if d), per_k.get("", 0)) or None
    if len(order) <= 1:
        legacy_w = max(per_w.values()) if per_w else None
        legacy_k = max(per_k.values()) if per_k else None
    # Totals: latest official figure by priority, read before sentence dedup (see wave_casualty_totals).
    wounded, killed = wave_casualty_totals(family, wave)
    if wounded is None and killed is None:
        wounded, killed = legacy_w, legacy_k
    casualty_totals = (wounded, killed)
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
    scope, loc_acc, loc_po = wave_location(family, wave, order)
    if not order and scope == "oblast":
        where = loc_acc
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
                if any(_loose_dup(x["s"], q["s"]) or _tok_overlap(x["s"], q["s"]) >= 0.5 for q in picked):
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
        place = loc_po if scope == "oblast" else f"по {CITY_DAT.get(family, city_gen)}"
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
    det_title, det_body = title, clean_fallback_body("\n".join(p_ for p_ in parts if p_), family)
    if not order or len(_text_paragraphs(det_body)) < 2 or \
            len(" ".join(html.unescape(re.sub(r"<[^>]+>", " ", det_body)).split())) < 700:
        # No Kharkiv-city districts (oblast strikes, Odesa / Dnipro): add one detail paragraph per distinct
        # report, otherwise the summary is just the lead sentence (17.12.2026 stub of 140 chars).
        extra = _oblast_detail_paragraphs(family, wave)
        if extra and order:
            have = " ".join(_text_paragraphs(det_body))
            # keep only sentences that are not already in the summary
            have_s = _sentences(have)
            trimmed = []
            for e in extra:
                txt = aw_plain_para(e)
                m = re.match(r"^([^,]{3,40}, близько \d\d:\d\d\.|Близько \d\d:\d\d\.)\s*", txt)
                head = m.group(1) if m else ""
                rest = txt[m.end():] if m else txt
                keep = [x for x in _sentences(rest)
                        if not any(_loose_dup(x, h) or _tok_overlap(x, h) >= 0.5 for h in have_s)]
                if keep and sum(len(x) for x in keep) >= 60:
                    para = (head + " " if head else "") + " ".join(keep)
                    trimmed.append("<p>" + html.escape(para, quote=False) + "</p>")
                    have_s.extend(keep)
            extra = trimmed
        if extra:
            det_parts = det_body.split("\n")
            det_body = "\n".join(det_parts[:1] + extra + det_parts[1:])

    facts: list[tuple[str, list[str]]] = []
    for d in order:
        xs = sorted([x for x in kept if x["district"] == d], key=lambda x: x["dt"])
        lines: list[str] = []
        for x in xs:
            if _UNCERTAIN_RE.search(x["s"]) and not re.search(r"надходить\s+інформац", x["s"], re.I):
                continue
            if any(_tok_overlap(x["s"], y) >= 0.5 for y in lines):
                continue
            src = (x.get("srcs") or [""])[0]
            if src and media_mention(src):
                src = ""  # never label a fact with a media outlet name
            lines.append(f"{x['dt'].astimezone(KYIV).strftime('%H:%M')} {strip_media_attribution(x['s'])}" + (f" [{src}]" if src else ""))
        if lines:
            t0 = (dist_time.get(d) or xs[0]["dt"]).astimezone(KYIV).strftime("%H:%M")
            facts.append((f"{d} район, близько {t0}", lines[:14]))
    aft: list[str] = []
    for x in sorted([x for x in kept if _SERVICE_RE.search(x["s"]) and not x["district"]], key=lambda x: x["dt"]):
        if not any(_tok_overlap(x["s"], y) >= 0.5 for y in aft):
            aft.append(strip_media_attribution(x["s"]))
    source = " ".join(x["s"] for x in kept) + " " + " ".join(
        (m.get("title") or "") + " " + (m.get("content_text") or "") for r in wave for m in r.get("_members", [r]))
    source += " " + _plain(det_body) + " " + " ".join(l for _d, ls in facts for l in ls) + " " + lead
    key = hashlib.sha1((det_title + det_body + source[:20000]).encode()).hexdigest()
    stable_key = "wave:" + wave_id_for(family, wave) + ":" + wave[-1]["_first_dt"].isoformat()
    strict = fact_check_active()
    if strict:
        stable_key = "fc1:" + stable_key  # only summaries that passed the AI fact-check are stored under this key
    cached = _cache_get(conn, stable_key)
    if cached:
        return cached
    min_len = 800 if len(facts) <= 2 else SUMMARY_MIN  # small waves are naturally shorter
    if len(order) <= 1 and len(wave) <= 3:
        min_len = 450  # one district and at most 3 reports: ~450 characters is enough
    lead_txt = _plain(parts[0]) if parts else ""
    got = None
    for attempt in range(3):  # up to 3 attempts; the last one strips remaining media names
        got = _llm_summary(det_title, lead_txt, facts, aft[:5], source, key, min_len, casualty_totals,
                           last_try=(attempt == 2))
        if got:
            break
        if _LLM_CACHE.get(key, "missing") is None:
            _LLM_CACHE.pop(key, None)
    cand = got if got else (det_title, det_body)
    if strict:
        ok, issues = fact_check_wave_summary(cand[0], cand[1], wave)
        if not ok:
            log.warning("wave summary %s: AI fact-check rejected (%s); regenerating once",
                        stable_key, "; ".join(issues)[:300])
            regen = _llm_summary(det_title, lead_txt, facts, aft[:5], source, key, min_len, casualty_totals,
                                 last_try=True, feedback="; ".join(issues) or "fact-check rejected")
            ok = False
            if regen:
                ok, issues = fact_check_wave_summary(regen[0], regen[1], wave)
                if ok:
                    cand = regen
            if not ok:
                log.warning("wave summary %s: dropped, failed AI fact-check (%s)", stable_key, "; ".join(issues)[:300])
                return None
    if got or strict:
        _cache_put(conn, stable_key, cand[0], cand[1])
    return cand


# ------------------------------------------------------------------ 17.12.2026: oblast vs city, detail paragraphs, stub guard
OBLAST_ACC = {"kharkiv": "Харківщину", "odesa": "Одещину", "dnipro": "Дніпропетровщину", "lviv": "Львівщину"}
OBLAST_LOC = {"kharkiv": "Харківщині", "odesa": "Одещині", "dnipro": "Дніпропетровщині", "lviv": "Львівщині"}
# oblast areas: (stem regex, accusative «атакували …», locative «по …»)
OBLAST_AREAS = {
    "kharkiv": [
        (r"куп['’ʼ]?янщ|куп['’ʼ]?янськ\w*\s+(?:район|громад)|\bкуп['’ʼ]?янськ(?:у|а|ом)?\b", "Куп'янщину", "Куп'янщині"),
        (r"ізюмщин|ізюмськ\w*\s+(?:район|громад)|\bізюм(?:і|а|ом)?\b", "Ізюмщину", "Ізюмщині"),
        (r"чугуївщин|чугуївськ\w*\s+(?:район|громад)|\bчугуєв|\bчугуїв\b", "Чугуївщину", "Чугуївщині"),
        (r"лозівщин|лозівськ\w*\s+(?:район|громад)", "Лозівщину", "Лозівщині"),
        (r"богодухівщин|богодухівськ\w*\s+(?:район|громад)|\bбогодухів\b|\bбогодухові\b", "Богодухівщину", "Богодухівщині"),
        (r"харківськ\w*\s+район", "Харківський район", "Харківському району"),
    ],
    "odesa": [
        (r"ізмаїльщин|ізмаїльськ\w*\s+район|\bізмаїл", "Ізмаїльщину", "Ізмаїльщині"),
        (r"білгород-дністровщ|білгород-дністровськ\w*\s+район|білгород-дністровськ", "Білгород-Дністровщину", "Білгород-Дністровщині"),
        (r"болградщин|болградськ\w*\s+район|\bболград", "Болградщину", "Болградщині"),
        (r"подільськ\w*\s+район|\bподільськ\b", "Подільський район", "Подільському району"),
        (r"розділя?нщин|роздільнянськ\w*\s+район|\bроздільн", "Роздільнянщину", "Роздільнянщині"),
        (r"бессараб(?!і[яїює]\s+(?:inform|інформ|информ))", "Бессарабію", "Бессарабії"),
        (r"одеськ\w*\s+район", "Одеський район", "Одеському району"),
    ],
    "dnipro": [
        (r"нікопольщин|нікопольськ\w*\s+район|\bнікопол(?:і|я|ем)?\b", "Нікопольщину", "Нікопольщині"),
        (r"криворіжж|криворізьк\w*\s+район|\bкрив(?:ий|ому|ого)\s+р(?:іг|озі|огу)", "Криворіжжя", "Криворіжжі"),
        (r"марганец|марганецьк", "Марганеччину", "Марганеччині"),
        (r"павлоградщин|павлоградськ\w*\s+район|\bпавлоград", "Павлоградщину", "Павлоградщині"),
        (r"синельниківщин|синельниківськ\w*\s+район|\bсинельников", "Синельниківщину", "Синельниківщині"),
        (r"самарівськ\w*\s+район", "Самарівський район", "Самарівському району"),
        (r"кам['’ʼ]?янськ\w*\s+район", "Кам'янський район", "Кам'янському району"),
    ],
}
_CITY_LOC_RE = {
    "kharkiv": re.compile(r"\b(?:у|в)\s+харкові\b|\bпо\s+харкову\b|\bхарків\s+атак|\bміст[оаі]\s+харк|район\w*\s+харкова\b"
                          r"", re.I),
    "odesa": re.compile(r"\b(?:у|в|по)\s+одесі\b|\bпо\s+одесі\b|\bміст[оаі]\s+одес|\bодесу\b", re.I),
    "dnipro": re.compile(r"\b(?:у|в|по)\s+дніпрі\b|\bміст[оаі]\s+дніпр|\bдніпра\b(?!етровщ)", re.I),
    "lviv": re.compile(r"\b(?:у|в|по)\s+львові\b|\bміст[оаі]\s+льв", re.I),
}
_OBLAST_MENTION_RE = {
    "kharkiv": re.compile(r"харківщин|харківськ\w*\s+област", re.I),
    "odesa": re.compile(r"одещин|одеськ\w*\s+област", re.I),
    "dnipro": re.compile(r"дніпропетровщин|дніпропетровськ\w*\s+област", re.I),
    "lviv": re.compile(r"львівщин|львівськ\w*\s+област", re.I),
}


def _wave_blob(wave: list[dict]) -> str:
    """Report texts without «Раніше …» background tails (they may mention other places / days)."""
    out = []
    for r in wave:
        for m in r.get("_members", [r]):
            txt = (m.get("title") or "") + ". " + (m.get("content_text") or "")
            cut = re.search(r"(?:^|[.!?]\s*|\n)\s*(?:Раніше|Нагадаємо|Як\s+раніше|Як\s+писав)\b", txt)
            out.append(txt[:cut.start()] if cut else txt)
    return " ".join(out)


def wave_location(family: str, wave: list[dict], city_districts: list[str]) -> tuple[str, str, str]:
    """(scope, accusative, «по» + dative/locative) of the attacked place.
    scope: 'city' or 'oblast'. Kharkiv city districts => city. Otherwise an oblast area
    (Куп'янщина, Ізюмщина, Нікопольщина …) without a mention of the regional capital => that area;
    oblast mentions without the capital => the oblast; else the city."""
    city_acc = CITY_ACC.get(family, "")
    city = ("city", city_acc, "по " + CITY_DAT.get(family, city_acc))
    if city_districts:
        return city
    blob = _wave_blob(wave)
    city_re = _CITY_LOC_RE.get(family)
    city_hit = bool(city_re and city_re.search(blob))
    areas = []
    for rx, acc, loc in OBLAST_AREAS.get(family, []):
        if re.search(rx, blob, re.I):
            areas.append((acc, loc))
    if city_hit:
        return city
    if len(areas) == 1:
        return ("oblast", areas[0][0], "по " + areas[0][1])
    obl = _OBLAST_MENTION_RE.get(family)
    if areas or (obl and obl.search(blob)):
        return ("oblast", OBLAST_ACC.get(family, city_acc), "по " + OBLAST_LOC.get(family, city_acc))
    return city


SUMMARY_FLOOR = 450  # never publish a wave summary shorter than this (17.12.2026 stub: 140 chars)


def _text_paragraphs(body: str) -> list[str]:
    out = []
    for p_ in re.findall(r"<p[^>]*>(.*?)</p>", body or "", re.S):
        if "<img" in p_:
            continue
        t = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", p_)).split())
        if t:
            out.append(t)
    return out


def summary_stub_reason(body: str) -> str:
    """'' if the summary body is rich enough to publish, else why it is a stub."""
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body or "")).split())
    if len(text) < SUMMARY_FLOOR:
        return f"short:{len(text)}"
    if len(_text_paragraphs(body)) < 2:
        return "no_detail_paragraphs"
    return ""


_DETAIL_SKIP_RE = re.compile(
    r"досудов\w*\s+розслідуванн|кримінальн\w*\s+провадженн|ст\.\s*\d+\s*кк|процесуальн\w*\s+керівництв"
    r"|підпис|читайте|джерело|передає|нагадаємо|як\s+раніше|^\s*раніше"
    r"|^\s*(?:про\s+це|про\s+це\s+повідом\w*|як\s+повідом\w*|за\s+даними\s+(?:\w+\s+){0,3}повідом\w*)[\s,:]*(?:[\w'’ʼ-]+[\s,:]*){0,10}[.!]?$",
    re.I,
)


def _detail_sentences(txt: str) -> list[str]:
    """Sentences for detail paragraphs; «ч. 2 ст. 438» is not split."""
    t = re.sub(r"\bч\.\s*(?=\d)", "ч ", txt or "")
    return _sentences(t)


def aw_plain_para(e: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", e or "")).split())


def _oblast_detail_paragraphs(family: str, wave: list[dict], budget: int = 2200) -> list[str]:
    """Detail paragraphs for a wave without Kharkiv-city districts: one paragraph per distinct report
    (retellings already collapsed), grouped by oblast area when the report names one."""
    out: list[str] = []
    used: list[str] = []
    total = 0
    for rep in sorted(wave, key=lambda d: d["_first_dt"]):
        members = [rep] + [m for m in rep.get("_members", []) if m is not rep]
        use = sorted(members, key=lambda m: (_rank(m), -_len(m)))
        sents: list[str] = []
        for m in use:
            txt = _clean_text(m.get("title"), m.get("content_text"))
            title = (m.get("title") or "").strip()
            pieces = _detail_sentences(txt)
            if pieces and _norm(pieces[0]) == _norm(title) and len(pieces) > 1 and len(title) < 40 and _is_tg(m):
                pieces = pieces[1:]
            elif pieces and len(pieces) > 1 and _norm(txt).startswith(_norm(title)) and _norm(pieces[0]) != _norm(title) \
                    and _norm(pieces[0]).startswith(_norm(title)) and not re.search(r"[.!?]$\s*$", title):
                # Telegram post: the title line is glued to the first body sentence (no final punctuation)
                pieces = [title] + [pieces[0][len(title):].strip() if pieces[0].startswith(title) else pieces[0]] + pieces[1:]
            if pieces and _norm(pieces[0]) == _norm(title) and _is_tg(m) and len(pieces) > 1 and len(title) < 40:
                pieces = pieces[1:]  # bare rubric title («Дніпропетровщина. 17 грудня»)
            bg = False
            for s0 in pieces:
                if _BACKGROUND_RE.search(s0):
                    bg = True
                if bg or _META_RE.search(s0) or _DETAIL_SKIP_RE.search(s0) or _TYPO_RE.search(s0):
                    continue
                s1 = strip_media_attribution(_unquote(_tidy(s0)))
                if _is_fragment(s1) or len(s1) < 25:
                    continue
                if any(_loose_dup(s1, q) or _tok_overlap(s1, q) >= 0.5 for q in used + sents):
                    continue
                sents.append(s1)
            if sents:
                break  # the best copy of this report is enough
        if not sents:
            continue
        blob = _retell_blob(rep).lower()
        label = ""
        for rx, acc, loc in OBLAST_AREAS.get(family, []):
            if re.search(rx, blob, re.I):
                label = loc[3:] if loc.startswith("по ") else loc
                label = {"Куп'янщині": "Куп'янщина", "Ізюмщині": "Ізюмщина", "Чугуївщині": "Чугуївщина",
                         "Лозівщині": "Лозівщина", "Богодухівщині": "Богодухівщина", "Нікопольщині": "Нікопольщина",
                         "Криворіжжі": "Криворіжжя", "Марганеччині": "Марганеччина", "Павлоградщині": "Павлоградщина",
                         "Синельниківщині": "Синельниківщина", "Ізмаїльщині": "Ізмаїльщина",
                         "Білгород-Дністровщині": "Білгород-Дністровщина", "Болградщині": "Болградщина",
                         "Роздільнянщині": "Роздільнянщина", "Бессарабії": "Бессарабія",
                         "Харківському району": "Харківський район", "Подільському району": "Подільський район",
                         "Одеському району": "Одеський район", "Самарівському району": "Самарівський район",
                         "Кам'янському району": "Кам'янський район"}.get(label, label)
                break
        if not label:
            d = _report_district(rep, family)
            label = f"{d} район" if d else ""
        t = rep["_first_dt"].astimezone(KYIV).strftime("%H:%M")
        picked: list[str] = []
        for s1 in sents:
            if picked and sum(len(x) for x in picked) + len(s1) > 650:
                break
            picked.append(s1)
            if len(picked) >= 6:
                break
        head = f"{label}, близько {t}. " if label else f"Близько {t}. "
        para = head + " ".join(picked)
        if total + len(para) > budget and out:
            break
        total += len(para)
        used.extend(picked)
        out.append(f"<p>{html.escape(para, quote=False)}</p>")
    return out


def _tok_overlap(a: str, b: str) -> float:
    ta, tb = _stem_tokens(_syn(a)), _stem_tokens(_syn(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


# ------------------------------------------------------------------ chronicle
_CHRON_EXCLUDE_RE = re.compile(
    r"\bгпв\b|графік\w*\s+(?:погодинн\w*\s+)?відключен|погодинн\w*\s+відключен|укренерго|електроенерг"
    r"|оперативна\s+інформація|минулої\s+доби|протягом\s+доби|за\s+добу|минула\s+доба|оперативн\w*\s+зведенн"
    r"|бойових\s+зіткнен|відбили|відбив\w*|повітрян\w*\s+тривог|відбій"
    r"|побутов\w*\s+пожеж|пожеж\w*\s+у\s+житлов\w*\s+сектор|під\s+час\s+пожежі"
    r"|загибл\w*\s+захисник|попроща|на\s+щиті|вікн\w*\s+замін|замінил\w*\s+вікн|благодійн|гуманітарн\w*\s+допомог"
    r"|компенсац|відновленн\w*\s+(?:житл|будинк)|ремонт|евакуац|усува\w*\s+наслідк|наслідки\s+(?:ворож|обстріл|атак)"
    r"|прибира\w*|комунальник|комунальн\w*\s+служб|ліквіду\w*\s+наслідк|Getty"
    r"|із\s+самого\s+ранку|з\s+самого\s+ранку|від\s+самого\s+ранку|масован\w*\s+\w*удар",
    re.I,
)
_CHRON_ATTACK_RE = re.compile(
    r"удар|обстріл|атак|ракет(?!к)|бпла|безпілотн|дрон|(?<![а-яіїєґa-z])каб(?:ами|ів|ах|ом|и|у)?(?![а-яіїєґa-z])|авіабомб|шахед|вибух|влучи|влучан|приліт|прильот|постраждал|поранен|загин",
    re.I,
)


def _chron_about_past(d: dict) -> bool:
    """Reports about an attack of the previous day or night (dated, or 'нічний обстріл' hours later)."""
    dt = _item_dt(d)
    if dt is None:
        return False
    loc = dt.astimezone(KYIV)
    head = (d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:3])
    # Published today (after 00:00 Kyiv) -> belongs to today's chronicle, even if the text dates the
    # strike to the previous evening. Only items published before 00:00 are outside the day window.
    full = (d.get("title") or "") + " " + (d.get("content_text") or "")
    prev = loc.day - 1
    if prev >= 1 and re.search(r"\b" + str(prev) + r"\s+(?:" + MONTHS_GEN[loc.month - 1] + r")\b", full, re.I):
        return True  # describes an event of the previous day (before 00:00 today)
    head5 = (d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:5])
    if _chron_other_date(head5, loc.date()):
        return True  # describes an event of an earlier calendar day (e.g. 16 December)
    if re.search(r"\b(?:учора|вчора)\s+(?:увечері|ввечері|уночі|вночі)|(?:увечері|ввечері|пізно\s+ввечері)\s+(?:учора|вчора)\b", full, re.I):
        return True
    if re.search(r"\bминулого\s+тижня\b|за\s+минулий\s+тиждень|протягом\s+минулого\s+тижня", head, re.I):
        return True
    if re.search(r"нічн\w*\s+(?:обстріл|атак|удар)", head, re.I) and loc.hour >= 6:
        return True
    return False


def _chron_allowed(d: dict) -> bool:
    title = d.get("title") or ""
    head = title + " " + " ".join(_sentences(d.get("content_text") or "")[:2])
    if _CHRON_EXCLUDE_RE.search(title) or _CHRON_EXCLUDE_RE.search(" ".join(_sentences(d.get("content_text") or "")[:1])):
        return False
    return bool(_CHRON_ATTACK_RE.search(head))


_PUB_SHORT = [
    (r"районн\w*\s+військов\w*\s+адміністрац", None),
]


_CHRON_DEAD_RE = re.compile(r"загин|загибл", re.I)


_CHRON_NEW_HIT_RE = re.compile(r"ще\s+один|ще\s+одне|повторн|знову\s+вдар|чергов\w*\s+влучанн", re.I)
_CHRON_COLLAPSE_RE = re.compile(r"обвал|обвали|обруш|верхн\w*\s+поверх", re.I)


def _rename_district(line: str, wrong: str, right: str) -> str:
    stem_w, stem_r = wrong.lower()[:-2], right.lower()[:-2]  # індустріальн / немишлянськ
    if len(stem_w) < 4 or not stem_r:
        return line
    def sub(m):
        w = m.group(0)
        new = stem_r + w[len(stem_w):]
        return new[:1].upper() + new[1:] if w[:1].isupper() else new
    return re.sub(r"\b" + re.escape(stem_w) + r"\w*", sub, line, flags=re.I)



_CHRON_DAYTOTAL_RE = re.compile(r"^(?:вже\s+)?(?:відомо|станом\s+на)\s+про\s+\d+\s+постраждал|загалом\s+\d+\s+постраждал", re.I)
_CHRON_CLARIFY_RE = re.compile(r"^\s*(?:за\s+)?уточнен\w*\s+інформац\w*|влучання\s+сталося\s+в", re.I)


def aw_casualty_only(line: str) -> bool:
    return bool(re.search(r"постраждал|поранен|загин|загибл", line, re.I))


def _chron_injured(line: str) -> bool:
    return bool(re.search(r"постраждал|поранен", line, re.I))


def _nominative_src(src: str) -> str:
    s = (src or "").strip()
    s = re.sub(r"^(?:повідомляє|повідомив|повідомила|за даними)\s+", "", s)
    m = re.match(r"^(.+?)(?:ої|ого)\s+районної\s+військової\s+адміністрації$", s, re.I)
    if m:
        base = m.group(1)
        adj = base + ("а" if s.lower().split()[0].endswith("ої") else "ий")
        return f"{adj[:1].upper()}{adj[1:]} районна військова адміністрація"
    s = re.sub(r"ської\s+обласної\s+військової\s+адміністрації", "ська обласна військова адміністрація", s)
    s = re.sub(r"ської\s+міської\s+військової\s+адміністрації", "ська міська військова адміністрація", s)
    s = re.sub(r"міської\s+ради$", "міська рада", s)
    return _SRC_NAMES.get(s.lower(), s)


_SRC_NAMES = {"харківської міськради": "Харківська міська рада", "dumka.media": "Думка", "атн": "АТН", "харків тудей": "KHARKIV Today", "мг «обʼєктив»": "Об'єктив",
              "мг «об'єктив»": "Об'єктив", "слобідський край": "Слобідський край"}


_CHRON_FILLER_RE = re.compile(
    r"^(?:уранці|вранці|зранку|сьогодні|у\s+середу|увечері|ввечері)?\s*,?\s*(?:\d{1,2}\s+(?:" + "|".join(MONTHS_GEN) + r"))?\s*(?:року)?\s*,?\s*",
    re.I)
_CHRON_FILLER2_RE = re.compile(
    r"^(?:за\s+попередньою\s+інформацією|за\s+попередніми\s+даними|попередньо|наразі|станом\s+на\s+зараз|на\s+жаль|"
    r"за\s+даними\s+[^,]{3,60}|як\s+повідом\w+[^,]{0,60}|черговий|на\s+цей\s+раз)\s*[,:]?\s*", re.I)
_CHRON_RECAP2_RE = re.compile(
    r"загалом\s+(?:наразі\s+)?відомо|наразі\s+відомо\s+про\s+\d+|станом\s+на\s+\S+\s+відомо|перші\s+влучання\s+зафіксували|"
    r"$^", re.I)


_CHRON_DETAIL_SENT_RE = re.compile(r"пошкодж|зруйнов|руйнув|загин|загибл|поранен|постраждал|пожеж|загорів|горі", re.I)
_CHRON_VAGUE_SENT_RE = re.compile(r"уточню|з'ясов|з’ясов|встановлю|оновлю", re.I)


def _chron_fallback_sentence(line: str) -> str:
    """Deterministic chronicle line: the first sentence only, without date/lead-in fillers."""
    # split also after a time like "11:25." (the generic splitter keeps "12. " style abbreviations together)
    sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=[А-ЯІЇЄҐA-Z«\"])", " ".join(line.split())) if x.strip()]
    t = sents[0] if sents else line.strip()
    for nxt in sents[1:3]:
        if _CHRON_DETAIL_SENT_RE.search(nxt) and not _CHRON_VAGUE_SENT_RE.search(nxt) and len(t) + len(nxt) < 240:
            t = t.rstrip(".!") + ". " + nxt  # keep «Пошкоджений житловий будинок.» after a short first sentence
    t = re.sub(r"^На\s+цей\s+раз\s+", "", t, flags=re.I)
    months = "|".join(MONTHS_GEN)
    for _ in range(3):
        t2 = _CHRON_FILLER2_RE.sub("", t)
        if t2 == t:
            break
        t = t2
    # "вранці 16 грудня", "уранці", "увечері 16 грудня", "у середу, 16 грудня" anywhere in the sentence
    t = re.sub(r"(,?\s+)(?:уранці|вранці|зранку|увечері|ввечері|сьогодні|у\s+(?:понеділок|вівторок|середу|четвер|п'ятницю|п’ятницю|суботу|неділю))"
               r"(?:\s*,?\s*\d{1,2}\s+(?:" + months + r"))?(?=\s|[,.])", "", t, flags=re.I)
    t = re.sub(r"^(?:уранці|вранці|зранку|увечері|ввечері|сьогодні|у\s+(?:понеділок|вівторок|середу|четвер|п'ятницю|п’ятницю|суботу|неділю))"
               r"\s*,?\s*(?:\d{1,2}\s+(?:" + months + r")\s*,?\s*)?", "", t, flags=re.I)
    t = re.sub(r"\s+,", ",", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    if t:
        t = t[0].upper() + t[1:]
    if t and t[-1] not in ".!?":
        t += "."
    return t


def _chron_numbers(t: str) -> set[str]:
    return {x.lstrip("0") or "0" for x in re.findall(r"\d+", t)}


def _chron_llm_polish(lines: list[dict], family: str) -> list[str] | None:
    """One batched gpt-6.1-terra call: rewrite each chronicle line as one concise sentence.
    Returns polished sentences aligned with lines, or None. Per-line post-check falls back individually."""
    import os
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("WAVE_LLM", "1") == "0":
        return None
    key = os.environ.get("OPENAI_API_KEY")
    if not key or not lines:
        if not key:
            log.warning("chronicle: OPENAI_API_KEY is not set; using deterministic lines")
        return None
    src = "\n".join(f"{i + 1}. {c.get('approx') or c['dt'].astimezone(KYIV).strftime('%H:%M')} — {c['line']}" for i, c in enumerate(lines))
    prompt = (
        "Ти редактор новин. Перепиши кожен рядок хроніки одним стислим реченням українською: що сталося, де, які наслідки. "
        "Не додавай час на початку, не додавай джерело в дужках, нічого не вигадуй і не змінюй числа, час чи район. "
        "Не додавай у текст час за годинником (наприклад «о 08:00»), якщо його немає в самому рядку; "
        "якщо точний час невідомий, можна лише «уранці», «вдень» або «увечері». "
        "Прибери вступні слова на кшталт «Уранці 16 грудня», «За попередньою інформацією». "
        "Поверни рівно стільки рядків, скільки подано, у форматі «N. речення», без markdown.\n\n" + src
    )
    try:
        import urllib.request
        payload = json.dumps({"model": LLM_MODEL, "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=payload, method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode())
        except Exception as exc:
            _note_ai_exception(exc)
            raise
        out = (data["choices"][0]["message"]["content"] or "").strip()
    except Exception as exc:
        log.warning("chronicle: LLM unavailable (%s); using deterministic lines", type(exc).__name__)
        return None
    got: dict[int, str] = {}
    for ln in out.split("\n"):
        m = re.match(r"^\s*(\d+)[.)]\s*(.+)$", ln.strip())
        if m:
            got[int(m.group(1))] = m.group(2).strip()
    res = []
    for i, c in enumerate(lines):
        cand = got.get(i + 1, "")
        fb = _chron_fallback_sentence(c["line"])
        ok = bool(cand) and len(_sentences(cand)) == 1 and len(cand) <= max(260, len(c["line"]))
        if ok:
            allowed = _chron_numbers(c["line"]) | {c["dt"].astimezone(KYIV).strftime("%H"), c["dt"].astimezone(KYIV).strftime("%M")}
            if not _chron_numbers(cand) <= {a.lstrip("0") or "0" for a in allowed}:
                ok = False
            ds_src = set(_districts_in(c["line"], family))
            ds_new = set(_districts_in(cand, family))
            if not ds_new <= ds_src:
                ok = False
            if ds_src and not ds_new:
                ok = False
        if not ok and cand:
            log.warning("chronicle: LLM line %d rejected; using deterministic sentence", i + 1)
        if ok and cand and _CHRON_DETAIL_SENT_RE.search(c["line"]):
            for stem in ("пошкодж", "зруйнов", "загин", "загибл", "поранен", "постраждал", "пожеж"):
                if stem in c["line"].lower() and not re.search(
                        {"пошкодж": "пошкодж", "зруйнов": "зруйнов|руйнув", "загин": "загин|загибл|жертв|помер",
                         "загибл": "загин|загибл|жертв|помер", "поранен": "поранен|постраждал",
                         "постраждал": "постраждал|поранен", "пожеж": "пожеж|загорів|горі"}[stem], cand, re.I):
                    ok = False  # the rewrite dropped a damage/casualty detail
                    break
        if ok and cand:
            src_times = set(re.findall(r"\b\d{1,2}[:.]\d{2}\b", c["line"]))
            if not set(re.findall(r"\b\d{1,2}[:.]\d{2}\b", cand)) <= src_times:
                ok = False  # the rewrite added a clock time that is not in the facts
        res.append(cand if ok else fb)
    return res


_CHRON_PREV_EVENING_RE = re.compile(
    r"(?:увечері|ввечері)\s+(?:учора|вчора)|(?:учора|вчора)\s+(?:увечері|ввечері)|"
    r"(?:учорашн|вчорашн)\w*\s+вечірн|вечірн\w*\s+(?:учорашн|вчорашн)|"
    r"вечірнь\w*\s+(?:російськ\w*\s+|ворож\w*\s+)?(?:атак|удар|обстріл)\w*\s+(?:\w+\s+){0,3}?\d{1,2}\s+(?:" + "|".join(MONTHS_GEN) + r")|"
    r"\d{1,2}\s+(?:" + "|".join(MONTHS_GEN) + r")\s+(?:увечері|ввечері)", re.I)


_CHRON_DEATH_RE = re.compile(r"загин|загибл|жертв", re.I)


_CHRON_CITY_PLACE_RE = re.compile(
    r"\b(дніпр[оаіу]\b(?!етровщ)|кам'?янськ|кам’янськ|крив\w*\s+ріг|криворі|нікопол|харків(?!щин)|ізюм|лозов|куп'?янськ|одес(?!щин))", re.I)


def _chron_city_places(text: str) -> set[str]:
    out = set()
    for m in _CHRON_CITY_PLACE_RE.finditer(text or ""):
        w = m.group(0).lower().replace("’", "'")
        out.add("kryvyi" if w.startswith("крив") else w[:4])
    return out


def _chron_prev_evening_places(pool: list[dict], d0: datetime) -> set[str]:
    """Places where a death is reported as caused by the previous evening's attack."""
    places: set[str] = set()
    for o in pool:
        odt = _item_dt(o)
        if odt is None or odt.astimezone(KYIV) < d0:
            continue
        blob = (o.get("title") or "") + ". " + (o.get("content_text") or "")
        if not _CHRON_PREV_EVENING_RE.search(blob):
            continue
        sens = _sentences(blob)
        cur: set[str] = set()
        for i, sen in enumerate(sens):
            own = _chron_city_places(sen)
            tail = [m for m in _CHRON_CITY_PLACE_RE.finditer(sen) if m.end() >= len(sen.rstrip(". :")) - 1]
            if tail:
                cur = _chron_city_places(tail[-1].group(0))  # «… поранені Дніпро. Вчора ввечері …»
            if _CHRON_PREV_EVENING_RE.search(sen) and any(_CHRON_DEATH_RE.search(x) for x in sens[i:i + 2]):
                places |= own or cur or _chron_city_places((o.get("title") or ""))
    return places


def _chron_counts_prev_evening_death(pool: list[dict], blob: str, dt: datetime) -> bool:
    d0 = dt.astimezone(KYIV).replace(hour=0, minute=0, second=0, microsecond=0)
    fam = ""
    for fam_name, words in _CHRON_REGION_WORDS.items():
        if re.search(words, blob[:300], re.I):
            fam = fam_name
            break
    prev = _chron_prev_evening_places(pool, d0)
    if not prev:
        return False
    return bool(prev & _chron_city_places(blob[:1500]))


_CHRON_ONE_DEAD_RE = re.compile(
    r"загинул[аи]\s+(?:одна\s+|один\s+)?(?:людина|чоловік|жінка|місцев\w*|мешкан\w*|цивільн\w*)\b|"
    r"(?:людина|чоловік|жінка)\s+загинул|дістав\w*\s+смертельн\w*\s+травм|загин(?:ув|ула)\b|помер(?:ла)?\b",
    re.I)
_CHRON_ONE_INJ_RE = re.compile(
    r"постражда(?:в|ла)\b|травмовано\s+(?:жінку|чоловіка)|поранено\s+(?:жінку|чоловіка|людину)|є\s+поранен\w*"
    r"|(?:ще\s+)?(?:одна|один)\s+(?:людина|чоловік|жінка)?\s*(?:дістал\w*|дістав|зазнал\w*|отримал\w*)\s+поранен"
    r"|поранення\s+дістав|дістав\w*\s+поранення\b",
    re.I)


def _chron_no_explicit_count(sen: str) -> bool:
    """No casualty count in the sentence (dates «17 грудня», clock times «12:00» and ages are not counts)."""
    t = re.sub(r"\b\d{1,2}[:.]\d{2}\b", " ", sen or "")
    t = re.sub(r"\b\d{1,2}\s+(?:" + "|".join(MONTHS_GEN) + r")\b", " ", t, flags=re.I)
    t = re.sub(r"\b\d{1,3}[-\s]?річн\w*|\b\d{1,3}\s+рок\w*", " ", t, flags=re.I)
    t = re.sub(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b", " ", t)
    return not re.search(r"\b(?:двоє|троє|четверо|п'ятеро|п’ятеро|\d+)\b", t, re.I)


def _chron_line_casualties(lines: list[dict]) -> tuple[int, int]:
    """(dead, injured) stated by the listed events themselves."""
    dead = inj = 0
    for c in lines:
        bd = bi = 0
        for sen in _sentences(c.get("line") or ""):
            n_i, n_d = _cas_numbers(sen)
            if _CHRON_DEATH_RE.search(sen) or re.search(r"смертельн\w*\s+травм", sen, re.I):
                if n_d:
                    bd = max(bd, n_d)
                elif _CHRON_ONE_DEAD_RE.search(sen) and _chron_no_explicit_count(sen):
                    bd = max(bd, 1)
                elif re.search(r"смертельн\w*\s+травм", sen, re.I) and _chron_no_explicit_count(sen):
                    bd = max(bd, 1)
            if re.search(r"постраждал|поранен|травмов", sen, re.I):
                if n_i:
                    bi = max(bi, n_i)
                elif _CHRON_ONE_INJ_RE.search(sen):
                    bi = max(bi, 1)
        dead += bd
        inj += bi
    return dead, inj


def _chron_lines_total(lines: list[dict]) -> str:
    """No official day total: figures stated by the listed events (dead and injured together)."""
    dead, inj = _chron_line_casualties(lines)
    parts = []
    if dead:
        coll = {2: "двоє", 3: "троє", 4: "четверо", 5: "п'ятеро", 6: "шестеро", 7: "семеро"}.get(dead)
        parts.append("загинула одна людина" if dead == 1 else "загинули " + (coll + " людей" if coll else f"{dead} людей"))
    if inj:
        parts.append(f"{inj} {_people_word(inj)} дістали поранень" if inj > 1 else "одна людина дістала поранення")
    if not parts:
        return "Підсумок дня: інформації про постраждалих від сьогоднішніх атак офіційно не надходило."
    return "Підсумок дня: " + ", ".join(parts) + "."


def _chron_lines_death_total(lines: list[dict]) -> str:
    """No usable official day total: deaths stated by the listed events themselves."""
    dead, _inj = _chron_line_casualties(lines)
    if not dead:
        return ""
    coll = {2: "двоє", 3: "троє", 4: "четверо", 5: "п'ятеро", 6: "шестеро", 7: "семеро"}.get(dead)
    return "Підсумок дня: " + ("загинула одна людина" if dead == 1 else "загинули " + (coll + " людей" if coll else f"{dead} людей")) + "."


# ---- inserted before _chron_day_total ----
_CHRON_DT_CUM_RE = re.compile(
    r"загалом|наразі\s+відомо|станом\s+на|на\s+цю\s+хвилину|вже\s+відомо|кількість\s+(?:постраждалих|загиблих|поранених)|"
    r"внаслідок\s+(?:сьогоднішніх\s+|ворожих\s+|російських\s+|масованих\s+)*(?:обстрілів|атак|ударів)\b|"
    r"унаслідок\s+(?:сьогоднішніх\s+|ворожих\s+|російських\s+|масованих\s+)*(?:обстрілів|атак|ударів)\b|"
    r"через\s+(?:ворожі\s+|російські\s+)?(?:обстріли|атаки|удари)\b|"
    r"(?:поранень|поранення)\b[^.]{0,80}?\b(?:отримали|зазнали|дістали)\s+(?:щонайменше\s+)?\d+",
    re.I)
_CHRON_DT_PLACE_RE = {
    "kharkiv": (r"\b(?:в|у)\s+харкові\b|\bхаркова\b(?!\s+та)|\bпо\s+місту\b|\bрайони\s+міста\b", r"харківщин|област"),
    "odesa": (r"\b(?:в|у)\s+одесі\b|\bодеси\b", r"одещин|област"),
    "dnipro": (r"\b(?:в|у)\s+дніпрі\b|\bдніпра\b(?!етровщ)", r"дніпропетровщин|област"),
}
_CHRON_INJ_EXTRA_RE = re.compile(
    r"(?:поранень|травм)\b[^.]{0,60}?\b(?:отримали|зазнали|дістали)\s+(?:щонайменше\s+)?(\d+|двоє|троє|четверо)\s+(?:людей|осіб|людини)", re.I)
_CHRON_CHILD_WORDS = {"двоє": 2, "двох": 2, "троє": 3, "трьох": 3, "четверо": 4, "п'ятеро": 5, "одна": 1, "одну": 1, "один": 1}


def _chron_children(sen: str, blob: str) -> int:
    low = (sen or "").lower().replace("’", "'")
    m = re.search(r"серед\s+(?:них|яких|поранених|постраждалих)\s*[-–—,]*\s*(\d+|двоє|двох|троє|трьох|четверо|п'ятеро)\s+(?:\w+\s+){0,1}?діт",
                  low)
    if m:
        return _numval(m.group(1)) or _CHRON_CHILD_WORDS.get(m.group(1), 0)
    if re.search(r"серед\s+(?:них|яких|поранених|постраждалих)\s*[-–—]\s*(?:одна\s+)?дитин|серед\s+них\s*[-–—,]?\s*\d*\s*діт|зокрема\s+(?:\w+\s+){0,2}діт|зокрема\s+дитин",
                 low):
        return 1
    return 0


def _chron_scope(text: str, family: str) -> str:
    city, obl = _CHRON_DT_PLACE_RE.get(family, (r"$^", r"$^"))
    t = text or ""
    if re.search(city, t, re.I):
        return "city"
    if re.search(obl, t, re.I):
        return "oblast"
    return ""


def _chron_total_records(pool: list[dict], d0: datetime, start: datetime, family: str) -> list[dict]:
    """Official cumulative day-total statements (dead / injured) made today, with source tier and scope."""
    recs = []
    for d in pool:
        dt = _item_dt(d)
        if dt is None or not (d0 <= dt.astimezone(KYIV) < start + CHRONICLE_KEEP):
            continue
        blob = (d.get("title") or "") + ". " + (d.get("content_text") or "")
        if re.search(r"минулої\s+доби|протягом\s+доби|за\s+добу", blob, re.I):
            continue
        if _CHRON_PREV_EVENING_RE.search(blob):
            continue
        if _chron_counts_prev_evening_death(pool, blob, dt):
            continue
        head_ = (d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:3])
        own_ = _CHRON_REGION_WORDS.get(family)
        if own_ and not re.search(own_, head_, re.I):
            continue  # national channels: only statements that name this region
        if not _chron_is_official(d) or not _chron_region_ok(d, family):
            continue  # official channels of this region only (peer/media copies may be other regions)
        tier = _cas_tier(d, blob)
        if tier is None or tier != int(tier):
            continue  # official statements only
        loc_ = dt.astimezone(KYIV)
        prev_day = (loc_.date() - timedelta(days=1))
        if re.search(r"\b" + str(prev_day.day) + r"\s+(?:" + MONTHS_GEN[prev_day.month - 1] + r")\b", (d.get("title") or ""), re.I):
            continue  # a recap of the previous day
        title = d.get("title") or ""
        bg = False
        sents_ = _sentences(blob)
        for si_, sen in enumerate(sents_):
            if _BACKGROUND_RE.search(sen):
                bg = True
            if bg or _CAS_EARLIER_RE.search(sen):
                continue
            if not (_CHRON_DT_CUM_RE.search(sen) or _CHRON_DT_CUM_RE.search(title)):
                continue
            inj, dead = _cas_numbers(sen)
            if inj is None:
                m_ = _CHRON_INJ_EXTRA_RE.search(sen)
                if m_:
                    inj = _numval(m_.group(1))
            if inj is None and dead is None:
                continue
            cum = bool(_CUMUL_RE.search(sen) or _CUMUL_RE.search(title) or _CHRON_DT_CUM_RE.search(sen))
            if _districts_in(sen, family) and not re.search(r"загалом|наразі\s+відомо|станом\s+на", sen, re.I):
                continue  # per-district figure, not a day total
            if _CHRON_OTHER_REGION_RE.search(sen) and not re.search(_CHRON_REGION_WORDS.get(family, r"$^"), sen, re.I):
                continue
            child_n = _chron_children(sen, blob)
            if not child_n and si_ + 1 < len(sents_) and re.match(r"\s*серед\s+(?:них|яких)", sents_[si_ + 1], re.I):
                child_n = _chron_children(sen + " " + sents_[si_ + 1], blob) or (1 if re.search(r"дитин|діт", sents_[si_ + 1], re.I) else 0)
            recs.append({"dt": dt.astimezone(KYIV), "tier": tier, "inj": inj, "dead": dead, "cum": cum,
                         "child": child_n, "scope": _chron_scope(sen, family) or _chron_scope(title, family),
                         "src": _chron_src({"_members": [d]}, family), "sen": sen})
    return recs


def _chron_pick_total(recs: list[dict], metric: str) -> dict | None:
    """Latest official cumulative statement of the metric; a later statement of a lower-priority
    official source replaces an older one only when it does not lower the figure (casualty counts
    only grow during the day)."""
    xs = [r for r in recs if r[metric] is not None]
    if not xs:
        return None
    top = [r for r in xs if r["tier"] < 1]
    chosen = max(top, key=lambda r: r["dt"]) if top else None
    for r in sorted(xs, key=lambda r: r["dt"]):
        if chosen is None:
            chosen = r
        elif r["dt"] > chosen["dt"] and r[metric] >= chosen[metric] and (r["tier"] < 1 or r["cum"]):
            chosen = r
    return chosen


def chronicle_totals(pool: list[dict], d0: datetime, start: datetime, family: str) -> dict:
    recs = _chron_total_records(pool, d0, start, family)
    ri = _chron_pick_total(recs, "inj")
    rd = _chron_pick_total(recs, "dead")
    return {"inj": ri["inj"] if ri else None, "dead": rd["dead"] if rd else None,
            "child": (ri or {}).get("child", 0), "inj_src": (ri or {}).get("src", ""),
            "dead_src": (rd or {}).get("src", ""), "scope": (ri or {}).get("scope", ""),
            "inj_sen": (ri or {}).get("sen", ""), "recs": recs}


_CHRON_PREVDAY_ANY_RE = re.compile(
    r"\b(?:учора|вчора)\b|учорашн|вчорашн|\b(?:учора|вчора)шн|минулої\s+доби|через\s+добу\s+після",
    re.I)


def _chron_day_total(pool: list[dict], d0: datetime, start: datetime, family: str = "") -> str:
    """Latest day totals (dead / injured) reported by officials today."""
    best = None
    for d in pool:
        dt = _item_dt(d)
        if dt is None or not (d0 <= dt.astimezone(KYIV) < start + CHRONICLE_KEEP):
            continue
        blob = (d.get("title") or "") + ". " + (d.get("content_text") or "")
        if re.search(r"минулої\s+доби|протягом\s+доби|за\s+добу", blob, re.I):
            continue  # daily recap of the previous day
        if _CHRON_PREV_EVENING_RE.search(blob):
            continue  # includes deaths from the previous evening's attack
        if _chron_counts_prev_evening_death(pool, blob, dt):
            continue  # its death toll counts a person killed in the previous evening's attack
        if not _chron_is_official(d) or str(d.get("key") or "").startswith("P:"):
            continue  # 17.12: media follow-ups about the previous day's strike ("вчорашнього обстрілу") leaked 4 dead / 25 injured
        if _CHRON_PREVDAY_ANY_RE.search(blob):
            continue  # follow-up about an attack of a previous day
        bg = False
        for sen in _sentences(blob):
            if _BACKGROUND_RE.search(sen):
                bg = True
            if bg:
                continue
            if not re.search(r"загалом|внаслідок\s+(?:російського\s+|ворожого\s+)?(?:обстріл|атак)|наразі\s+відомо|кількість\s+(?:постраждалих|загиблих)", sen, re.I):
                continue
            inj, dead = _cas_numbers(sen)  # age-safe parser: «загинула 85-річна харків'янка» is not 8 dead
            tier = _cas_tier(d, blob)
            if tier is None or tier >= 1:
                continue  # day totals only from the OVA / its head (latest official cumulative figures)
            if dead is None and inj is None:
                continue
            child = bool(re.search(r"серед\s+них\s*[-–—]\s*дитин|серед\s+поранених\s*[-–—]?\s*дитин", sen, re.I))
            if best is not None:
                dead = dead if dead is not None else best[1]
                if best[1] is not None and dead is not None:
                    dead = max(dead, best[1])
                inj = inj if inj is not None else best[2]
                if best[2] is not None and inj is not None:
                    inj = max(inj, best[2])
                child = child or best[3]
            if best is None or dt >= best[0]:
                best = (dt, dead, inj, child)
            else:
                best = (best[0], dead, inj, child)
    tot = chronicle_totals(pool, d0, start, family) if family else None
    if tot is not None and (tot["inj"] or tot["dead"]):
        best = (None, tot["dead"], tot["inj"], False)
        child_n = tot["child"]
        approx = "щонайменше " if "щонайменше" in (tot["inj_sen"] or "").lower() else ""
    else:
        child_n, approx = 0, ""
    if not best:
        return ""
    _dt, dead, inj, child = best
    parts = []
    if dead:
        coll = {2: "двоє", 3: "троє", 4: "четверо", 5: "п'ятеро", 6: "шестеро", 7: "семеро"}.get(dead)
        parts.append("загинула одна людина" if dead == 1 else "загинули " + (coll + " людей" if coll else f"{dead} людей"))
    if inj:
        _inj_sen = (tot.get("inj_sen") or "").lower() if tot else ""
        _affected_only = ("постражда" in _inj_sen) and not re.search(r"\b\d+\s+поранен|поранен\w*\s+\d+|дістал\w*\s+поранен", _inj_sen)
        if _affected_only:
            parts.append(f"{approx}{inj} {_people_word(inj)} постраждали" if inj > 1 else "одна людина постраждала")
        else:
            parts.append(f"{approx}{inj} {_people_word(inj)} дістали поранень" if inj > 1 else "одна людина дістала поранення")
    if not parts:
        return ""
    t = "Підсумок дня: " + ", ".join(parts)
    if inj and child_n >= 2:
        cw = {2: "двоє", 3: "троє", 4: "четверо"}.get(child_n, str(child_n))
        t += f", серед них — {cw} дітей" if child_n < 5 else f", серед них — {child_n} дітей"
    elif inj and (child or child_n == 1):
        t += ", серед них — дитина"
    return t + "."


def _people_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "людина"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "людини"
    return "людей"



# ---- chronicle relevance / official sources (16.12) ----
_CHRON_REGION_WORDS = {
    "kharkiv": r"харк[іо]в|харківщин|ізюм|куп'?янськ|куп’янськ|лозов|чугу",
    "odesa": r"одес|одещин|ізмаїл|чорноморськ|білгород-дністров",
    "dnipro": r"дніпр|дніпропетровщин|крив|нікопол|кам'?янськ|кам’янськ|павлоград|самар",
}
_CHRON_OTHER_REGION_RE = re.compile(
    r"сумщин|\bсуми\b|\bсумах\b|київщин|\bкиєв|\bкиїв\b|\bкиєві\b|запоріз|\bзапоріжжі|кіровоград|кропивницьк|миколаїв|полтав|черніг|"
    r"херсон|донеччин|\bдонецьк|луганщин|житомир|вінниц|черкас|львів|рівнен|воли[ні]|тернопіл|хмельниц|закарпат|прикарпат|буковин|"
    r"\bкрим\b|\bкриму\b|\bкримом\b|кримськ\w*|севастопол\w*",
    re.I)
_CHRON_NONATTACK_RE = re.compile(
    r"хвилин\w*\s+мовчання|вшанов|вшанув|пам'?ят|пам’ят|посмертно|нагород|відзначил|"
    r"приїхав|приїзд|візит|посол|посольств|делегаці|"
    r"засудж|вирок|підозр|ножов|під\s+час\s+сварки|вбивств|убивств|"
    r"на\s+фронті\s+загин|на\s+війні\s+загин|захищав\s+країну|захисник\w*\s+з\s|"
    r"без\s+обстрілів|минула\s+без|вікн\w*\s+отри|отримали\s+нов\w*\s+вікн|енергозберіга|"
    r"заняття\s+для|чотирилап",
    re.I)
_CHRON_TERROR_RE = re.compile(r"теракт|терористичн\w*\s+акт", re.I)
_CHRON_EXPLOSION_RE = re.compile(r"вибух", re.I)
_CHRON_BLAST_RE = re.compile(r"вибух(?!отехн|онебезпеч|ів[кц]|ов\w*\s+хвил)\w*|підірва\w*|детонац", re.I)
_CHRON_STRIKE_RE = re.compile(r"удар|обстріл|атак|ракет(?!к)|бпла|безпілотн|дрон|(?<![а-яіїєґa-z])каб(?:ами|ів|ах|ом|и|у)?(?![а-яіїєґa-z])|авіабомб|шахед|влучи|влучан|приліт|прильот", re.I)
_CHRON_OFFICIAL_FEED_RE = re.compile(
    r"^(?:tg|web)-(?:.*(?:oda|ova|rva|mva|rada|city|dsns|police|prokurat|sbu|ssu|pgo|patrol|guard|terekhov|synegubov|kiper|"
    r"filatov|lukashuk|vilkul|lysak|koval|vodokanal|gas|uz|dtek|npu|gunp|omva).*)$", re.I)
_CHRON_OFFICIAL_LABEL_RE = re.compile(
    r"ова\b|хова|адміністрац|військов\w*\s+адміністрац|міськрад|міськ\w*\s+рад|обласн\w*\s+рад|міська\s+рада|рада\b|"
    r"\bмер|голов|дснс|рятувальник|поліц|прокуратур|сбу|служба\s+безпеки|терехов|синєгубов|філатов|кіпер|ганж|лисак",
    re.I)


def _chron_feed(d: dict) -> str:
    return (d.get("feed_id") or "").split(":")[-1]


def _chron_is_official(d: dict) -> bool:
    fid = _chron_feed(d)
    if str(d.get("key") or "").startswith("P:"):
        return False
    if fid in _OFFICIAL:
        return True
    pub = (d.get("publisher") or "")
    if fid.startswith(("tg-", "web-")) and not _MEDIA_NAMES_RE.search(pub):
        return bool(_CHRON_OFFICIAL_FEED_RE.match(fid) or _CHRON_OFFICIAL_LABEL_RE.search(pub) or "офіційно" in pub.lower())
    return False


def _chron_region_ok(d: dict, family: str) -> bool:
    """The item is about this region and not about another one."""
    head = (d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:2])
    own = _CHRON_REGION_WORDS.get(family)
    if _CHRON_OTHER_REGION_RE.search(d.get("title") or ""):
        return False
    if own and not re.search(own, head, re.I) and _CHRON_OTHER_REGION_RE.search(head):
        return False
    return True


def _chron_terror_confirmed(d: dict, pool: list[dict], family: str) -> bool:
    """A non-attack explosion stays only if an official source calls it a terror act / attack."""
    blob = (d.get("title") or "") + " " + (d.get("content_text") or "")
    if _CHRON_TERROR_RE.search(blob):
        return True
    dt = _item_dt(d)
    keys = set(re.findall(r"люстдорф\w*|bmw|автомобіл\w*|автівк\w*", blob, re.I))
    for o in pool:
        if not _chron_is_official(o):
            continue
        ob = (o.get("title") or "") + " " + (o.get("content_text") or "")
        if not _CHRON_TERROR_RE.search(ob) or "вибух" not in ob.lower():
            continue
        odt = _item_dt(o)
        if dt and odt and abs((odt - dt).total_seconds()) > 12 * 3600:
            continue
        if not keys or any(re.search(re.escape(k[:6]), ob, re.I) for k in keys):
            return True
    return False


def _chron_relevant(d: dict, pool: list[dict], family: str) -> bool:
    title = d.get("title") or ""
    head = title + " " + " ".join(_sentences(d.get("content_text") or "")[:2])
    if _CHRON_NONATTACK_RE.search(title) or _CHRON_NONATTACK_RE.search(head):
        return False
    if not _chron_region_ok(d, family):
        return False
    blob = title + " " + (d.get("content_text") or "")
    if _CHRON_EXPLOSION_RE.search(head) and not _CHRON_STRIKE_RE.search(blob) and not _chron_terror_confirmed(d, pool, family):
        return False
    return True


def _chron_short_official(d: dict) -> bool:
    """Short official strike posts dropped by the feed as empty/too short still belong in the chronicle."""
    st = (d.get("extraction_status") or "").lower()
    sr = (d.get("skip_reason") or "").lower()
    if any(k in sr for k in ("ai_non_regional", "off_region", "other_region", "national_non_local",
                             "allcaps_post", "protocol", "alert", "advertorial", "greeting", "link_menu")):
        return False
    if not (st in ("empty_article", "too_short", "not_news") or "too_short" in sr):
        return False
    if st == "not_news" and not ("too_short" in sr or _CHRON_TERROR_RE.search((d.get("title") or "") + " " + (d.get("content_text") or ""))):
        return False
    if not _chron_is_official(d):
        return False
    title = d.get("title") or ""
    if re.search(r"повітрян\w*\s+тривог|відбій|загроза", title, re.I):
        return False
    return bool(_CHRON_STRIKE_RE.search(title + " " + (d.get("content_text") or "")))



_CHRON_NONEVENT_LINE_RE = re.compile(
    r"пуск\w*\s+каб|каб\w*\s+(?:не\s+)?фіксу|увага\s*каб|загроз\w*\s+(?:застосуванн\w*\s+)?каб|каб\w*\s+у\s+напрямку|"
    r"зеленбуд|працюють\s+на\s+місц|працює\s+на\s+місц|комунальник|прибира\w*|"
    r"оприлюднил\w*\s+(?:відео|кадри|фото)|показал\w*\s+(?:відео|кадри)|на\s+кадрах|"
    r"тривають\s+(?:пошуково-рятувальні|аварійно-рятувальні|рятувальні)\s+роботи|триває\s+(?:пошукова|рятувальна)\s+операція|"
    r"під\s+завалами\s+(?:\w+\s+){0,4}?(?:можуть|може)\s+(?:залишатися|перебувати|бути)|пошук\w*\s+(?:\w+\s+){0,3}під\s+завалами\s+трива|"
    r"ліквідаці\w*\s+наслідків|вечірнь\w*\s+(?:російськ\w*\s+)?атак|вчора\s+ввечері|учора\s+ввечері|вчорашн",
    re.I)
_CHRON_NEWVICTIM_RE = re.compile(r"врятувал|врятован|деблокувал|деблокован|дістал\w*\s+(?:з-під|тіло)|знайшли\s+тіл|виявил\w*\s+тіл", re.I)
_CHRON_RECAP_CAS_RE = re.compile(
    r"^(?:унаслідок|внаслідок|загалом|станом\s+на|наразі|вже\s+відомо|відомо|за\s+даними|у\s+\w+(?:ській|цькій)\s+області|на\s+\w+щині|"
    r"через\s+російські\s+удари|\d{1,2}\s+грудня\s+внаслідок|росіяни\s+атакували\s+\w+\s+вранці|унаслідок\s+ранкової)",
    re.I)


def _chron_nonevent_line(line: str) -> bool:
    if re.match(r"^\s*інформація\s+(?:щодо|про)\s+(?:ворож\w*\s+)?обстріл", line or "", re.I) and not re.search(
            r"влучи|влучан|поцілив|пошкодж|зруйнов|постражда|поранен|загин|пожеж|вибух", line or "", re.I):
        return True
    if _CHRON_NONEVENT_LINE_RE.search(line):
        if re.search(r"тривають\s+(?:пошуково-рятувальні|аварійно-рятувальні|рятувальні)\s+роботи|триває\s+(?:пошукова|рятувальна)\s+операція", line, re.I) \
                and _CHRON_NEWVICTIM_RE.search(line):
            return False
        return True
    return False


def _chron_casualty_recap(line: str) -> bool:
    """A line that only restates cumulative dead/injured totals, without a new strike."""
    if not re.search(r"загин|загибл|постраждал|поранен", line, re.I):
        return False
    if _NEW_STRIKE_RE.search(line) or re.search(r"влучи|влучан|поцілив|удару\s+(?:ворожого\s+|російського\s+)?(?:бпла|дрон|безпілотн|шахед)|завдав\w*\s+удар|атакував\w*\s+(?:\w+\s+){0,2}район|приліт|прильот", line, re.I):
        # a concrete strike is described; keep unless it is explicitly a cumulative recap
        if not re.search(r"загалом|серії\s+(?:\w+\s+){0,2}ударів|унаслідок\s+(?:російських\s+)?ударів\s+по\s+\w+\s+\d", line, re.I):
            return False
    # only multi-event day / overnight totals are recaps; a single incident with victims is an event
    if re.search(r"загалом|серії\s+(?:\w+\s+){0,2}ударів|цієї\s+ночі|уночі\s+та\s+вранці|вночі\s+та\s+вранці|"
                 r"протягом\s+(?:ночі|доби|дня)|за\s+(?:ніч|добу|день)|унаслідок\s+(?:російських\s+|ворожих\s+)?ударів|"
                 r"внаслідок\s+(?:російських\s+|ворожих\s+)?ударів|через\s+(?:російські\s+|ворожі\s+)?удари", line, re.I):
        return True
    if re.search(r"\b(?:унаслідок|внаслідок)\s+(?:\w+\s+){0,2}(?:російськ\w*|ворож\w*)?\s*(?:удару|обстрілу|атаки)\b|"
                 r"\b(?:під\s+час|унаслідок|внаслідок)\s+(?:\w+\s+){0,3}атаки\s+на\b", line, re.I):
        return False
    return bool(_CHRON_RECAP_CAS_RE.search(line))



_CHRON_OUTSIDE_RE = re.compile(r"ізюм|левківк|лозов|куп'?янськ|куп’янськ|чугу|мереф|затишш", re.I)


def _chron_place_key(line: str) -> str:
    m = _CHRON_OUTSIDE_RE.search(line or "")
    if not m:
        return ""
    w = m.group(0).lower()
    if w.startswith(("ізюм", "левківк")):
        return "izium"
    if "лозов" in w:
        return "lozova"
    return w[:5]



def _chron_late_morning_recap(c: dict) -> bool:
    """«Росіяни атакували Харків вранці … загинула одна людина» published hours later is a recap."""
    line = c["line"]
    if c["dt"].astimezone(KYIV).hour >= 10 and re.search(r"\b(?:вранці|зранку|уранці)\b", line, re.I) \
            and re.search(r"загин|загибл|постраждал|поранен", line, re.I):
        return True
    return False



def _chron_official_terror(d: dict) -> bool:
    """Official post (even one the feed rejected as not_news) calling a same-day explosion a terror act."""
    if not _chron_is_official(d):
        return False
    sr = (d.get("skip_reason") or "").lower()
    if re.search(r"alert|off_region|other_region|advertorial|national_non_local|ai_non_regional|allcaps_post|protocol|greeting", sr):
        return False
    title = d.get("title") or ""
    if re.search(r"викрил\w*|затрима\w*|повідомил\w*\s+про\s+підозр|підозрю\w*|судитимут|вирок|обвинувальн", title, re.I):
        return False
    if _chron_about_past(d):
        return False
    # 17.12: «запобігати терактам» + «вибухотехнічних підрозділах» in an NPU partnership release is not an explosion:
    # the terror qualification and the explosion must be in the same sentence (or the title)
    for part in [title] + _sentences(d.get("content_text") or ""):
        if _CHRON_TERROR_RE.search(part) and _CHRON_BLAST_RE.search(part):
            return True
    return bool(_CHRON_TERROR_RE.search(title) and _CHRON_BLAST_RE.search(d.get("content_text") or ""))


def _chron_terror_line(d: dict) -> tuple[str, str]:
    """Extract a faithful one-sentence description from the source post (never hardcode a city or SBU claim)."""
    line = _chron_line(d)
    if not line:
        line = _unquote(_tidy(" ".join((d.get("title") or "").split())))
    return line, ""


_CHRON_AFTERMATH_RE = re.compile(r"^\s*наслідки\s+(?:російськ|ворож|нічь?н|нічної|обстріл|атак|удар)", re.I)
_CHRON_NIGHT_SUMMARY_RE = re.compile(r"цієї\s+ночі|уночі\s+та\s+вранці|вночі\s+та\s+вранці|ніч\s+та\s+ранок", re.I)



_CHRON_QUOTED_LABEL_RE = re.compile(r"голова|очільник|секретар|начальник|СВА|громад|Укрзалізниц|мер\b", re.I)
_CHRON_AI_SKIP_RE = re.compile(
    r"безпеков\w*\s+ситуац|ситуаці\w*\s+(?:\w+\s+){0,3}?(?:залишається|є)\s+(?:стабільною|контрольованою)|"
    r"розповів\s+про\s+(?:\w+\s+){0,2}ситуац|про\s+ситуацію\s+в\s+регіоні|"
    r"(?:шахед|бпла|дрон\w*|безпілотник\w*|ракет(?!к)\w*)[\s«»]*\s*(?:\w+\s+){0,3}?(?:рухався|рухається|рухаються|рухався|летить|летять|прямує|прямують)|"
    r"(?:зафіксувал|фіксують|зафіксовано)\w*\s+(?:\w+\s+){0,4}?(?:біля|у\s+напрямку|в\s+напрямку)|"
    r"(?:у|в)\s+напрямку\s+[А-ЯІЇЄҐ]",
    re.I)


def _chron_ai_skip(c: dict) -> bool:
    """Not an attack event: general statements, movement/launch warnings, pure casualty recaps."""
    line = c.get("line") or ""
    title = (c.get("rep") or {}).get("title") or ""
    blob = line + " " + title
    if _CHRON_AI_SKIP_RE.search(blob) and not re.search(r"влучи|влучан|поцілив|приліт|вибух", line, re.I):
        return True
    if re.search(r"ситуаці\w*\s+(?:\w+\s+){0,3}?залишається|безпеков\w*\s+ситуац", blob, re.I):
        return True
    # day-total casualty recap without its own strike (figures go to «Підсумок дня»)
    if (c.get("injured") or c.get("dead")) and not _CHRON_STRIKE_RE.search(line) and re.search(
            r"щонайменше|загалом|наразі\s+відомо|поранень\s+та\s+гострої\s+реакції|обстріл\w*\s+(?:\w+\s+){0,2}?(?:є|зазнали)", line, re.I):
        return True
    return False


_CHRON_REGION_WORDS_ALL = r"харк|одес|дніпр|дніпропетров|одещин|харківщин"


def _quoted_official_same_event(c: dict) -> str:
    rep = c.get("rep") or {}
    line = (c.get("line") or "").lower()
    keys = [w[:6].lower() for w in re.findall(r"[А-ЯІЇЄҐ][а-яіїєґ'’-]+", c.get("line") or "")
            if len(w) >= 5 and not re.search(_CHRON_REGION_WORDS_ALL, w, re.I)]
    members = [rep] + list(rep.get("_members", []))
    good = []
    for m in members:
        blob = ((m.get("title") or "") + " " + (m.get("content_text") or "")).lower()
        if not keys or sum(1 for k in keys if k in blob) >= min(2, len(keys)):
            good.append(m)
    for m in good:
        q = _quoted_official({"title": m.get("title"), "content_text": m.get("content_text"), "_members": []})
        if q:
            return q
    return ""


_CHRON_KEY_STOP = re.compile(
    r"^(?:російськ|ворож|україн|област|район|унаслідок|внаслідок|сьогодні|близько|уранці|вранці|удень|увечері|ввечері|загалом|"
    r"попередньо|також|окрім|водночас|окупант|армія|військ|противник|після|через|відомо|наразі|пошкодж|постражд)", re.I)


def _chron_event_keys(line: str) -> list[str]:
    """Distinctive words of an event line: capitalised place names and long content words."""
    out = []
    for w in re.findall(r"[А-ЯІЇЄҐа-яіїєґ'’-]{6,}", line or ""):
        if _CHRON_KEY_STOP.search(w) or re.search(_CHRON_REGION_WORDS_ALL, w, re.I):
            continue
        if w[:6].lower() not in [x[:6].lower() for x in out]:
            out.append(w)
    caps = [w for w in out if w[:1].isupper()]
    return caps or out


def _quote_near_event(c: dict, blob: str, keys: list[str]) -> bool:
    """The sentence naming the official (or the one just before it) must mention the event's distinctive place."""
    sents = _sentences(blob)
    for i, sen in enumerate(sents):
        if not _QUOTED_OFFICIAL_RE.search(sen):
            continue
        ctx = " ".join(sents[max(0, i - 2): i + 1]).lower()
        if sum(1 for k in keys if k[:6].lower() in ctx) >= min(2, len(keys)) or \
                (len(keys) >= 1 and any(k[:6].lower() in ctx for k in keys) and _tok_overlap(c.get("line") or "", ctx) >= 0.2):
            return True
    return False


def _quoted_official_in_pool(c: dict, pool: list[dict]) -> str:
    """Look for a media report of the same event that names the official source."""
    line = c.get("line") or ""
    keys = _chron_event_keys(line)
    if not keys:
        return ""
    best = None
    for o in pool:
        odt = _item_dt(o)
        if odt is None or abs((odt - c["dt"]).total_seconds()) > 6 * 3600:
            continue
        blob = " ".join(((o.get("title") or "") + ". " + (o.get("content_text") or "")).split())
        low = blob.lower()
        hits = sum(1 for k in keys if k[:6].lower() in low)
        if hits < min(2, len(keys)):
            continue
        if _tok_overlap(line, blob) < 0.3:
            continue
        if not _quote_near_event(c, blob, keys):
            continue
        q = _quoted_official({"title": o.get("title"), "content_text": o.get("content_text"), "_members": []})
        if q and (best is None or hits > best[0]):
            best = (hits, q)
    return best[1] if best else ""


def _chron_lines_injured_total(lines: list[dict]) -> str:
    """No official day total: count injured stated by the listed events; always returns a summary line."""
    inj = 0
    for c in lines:
        best = 0
        for sen in _sentences(c.get("line") or ""):
            if re.search(r"постраждал|поранен|травмов", sen, re.I):
                n, _d = _cas_numbers(sen)
                if n:
                    best = max(best, n)
                elif re.search(r"постражда(?:в|ла)\b|травмовано\s+(?:жінку|чоловіка)|поранено\s+(?:жінку|чоловіка)", sen, re.I):
                    best = max(best, 1)
        inj += best
    if inj:
        return f"Підсумок дня: {inj} {_people_word(inj)} дістали поранень." if inj > 1 else "Підсумок дня: одна людина дістала поранення."
    return "Підсумок дня: інформації про постраждалих від сьогоднішніх атак офіційно не надходило."



# ------------------------------------------------------------------ 17.12.2026: non-attack items in the daily chronicle
# 20:00 chronicles listed a police blood donation (13:15), a dog evacuated from Kramatorsk (17:18), the reopening of
# Odesa maternity hospital No 5 hit on 28 March (09:32), a 15 December FPV strike (09:15), threat warnings and an
# ice rescue in Ovidiopol (14:06). None of these is an attack of the chronicle day.
_CHRON_OFFTOPIC_RE = re.compile(
    r"здач\w*\s+крові|донор\w*\s+кров|кров\w*\s+для\s+(?:поранених|військов|зашпитал|госпітал)|долучил\w*\s+до\s+(?:\w+\s+){0,2}?(?:акці|здач|збор)"
    r"|на\s+псевдо\b|кинувся\s+на\s+допомогу|допом\w+\s+(?:загасити|врятувати|евакуювати)"  # police hero features (17.12)
    r"|благодійн|благотворн|ярмарок|толок[аиу]\b|суботник|флешмоб|концерт|виставк|фестивал|нагородж|привіта\w*\s+з"
    r"|професійн\w+\s+свят|дн(?:ем|я)\s+енергетик|шановні\s+енергетик|люди,?\s+від\s+роботи\s+яких\s+залежить\s+світло"
    r"|ваша\s+(?:робота|праця)\s+(?:пов['’ʼ]?язана|завжди|—\s+це)"
    r"|(?:собак|пес\b|пса\b|цуцен|кошен|кот[аиу]\b|кішк|кіт\b|тварин|чотирилап)\w*"
    r"|(?:відкри\w*|віднови\w*|запрацюва\w*|відновил\w*)\s+(?:\w+\s+){0,4}?(?:після\s+(?:відновлення|ремонту|реконструкції|обстрілу|удару|влучання)|роботу\s+після)"
    r"|віднов\w*\s+роботу\s+після|після\s+відновлення\s+(?:відкри|запрацюва)|реконструкц|капітальн\w*\s+ремонт"
    r"|оголоси\w*\s+(?:\w+\s+){0,2}?загроз|існує\s+загроза|загроза\s+(?:\w+\s+){0,3}?(?:артобстріл|обстріл|бпла|дрон|безпілотн|атак|удар|ракет(?!к)|каб)|"
    r"загроз\w*\s+(?:застосування|повторного)"
    r"|ожелед|ожеледиц|замерзл\w*\s+водойм|тонк\w*\s+(?:лід|льоду|криг)|на\s+(?:льоду|кризі)\b|провали\w*\s+під\s+(?:лід|кригу)|"
    r"\bдтп\b|дорожньо-транспортн|автопригод|зіткнул\w*\s+(?:\w+\s+){0,2}?автомобіл"
    r"|не\s+втрача\w*\s+оптимізм|не\s+зупиня\w*\s+(?:\w+\s+)?підприємц|бізнес\w*\s+не\s+втрача"
    r"|відновлю\w*\s+(?:ліцей|школ|садок|дитсад|лікарн|корпус|будівл|заклад)|триває\s+ліквідація\s+наслідків"
    r"|перетворил\w*\s+на\s+мистецьк|мистецьк\w*\s+(?:панно|об['’ʼ]?єкт)|арт-об['’ʼ]?єкт"
    r"|^\s*що\s+робити,?\s+якщо\b|втрачен\w*\s+документ\w*\s+на\s+нерухомість",
    re.I,
)
_CHRON_ANIMAL_RE = re.compile(r"собак|цуцен|кошен|кішк|тварин|чотирилап|\bпса\b|\bпес\b", re.I)
_CHRON_HIT_RE = re.compile(r"влучи|влучан|поцілив|ударив|завдав\w*\s+удар|атакува|обстріля|пошкодж|зруйнов|поранен|загин|постражда",
                           re.I)


def _chron_other_date(text: str, day) -> bool:
    """The text dates its event to another calendar day («28 березня», «15 грудня»)."""
    months = "|".join(MONTHS_GEN)
    for m in re.finditer(r"\b(\d{1,2})\s+(" + months + r")\b", text or "", re.I):
        dnum = int(m.group(1))
        mon = MONTHS_GEN.index(m.group(2).lower()) + 1
        if mon != day.month or dnum != day.day:
            # «станом на 18:30 17 грудня» style is same day; anything else is another day
            return True
    return False


_CHRON_WAVE_EXCL = {"aftermath", "utility_repair", "earlier_strike_rescue"}
_CHRON_EVE_BEFORE_RE = re.compile(r"напередодні(?:\s+(?:увечері|ввечері|уночі|вночі|вранці|уранці))?\b", re.I)


def chron_offtopic_reason(title: str, text: str, day=None) -> str:
    """Why an item must not enter the daily attack chronicle ('' = may enter)."""
    title = title or ""
    sents = _sentences(text or "")
    head = title + " " + " ".join(sents[:2])
    if _CHRON_ANIMAL_RE.search(title) or (_CHRON_ANIMAL_RE.search(" ".join(sents[:1])) and not _CHRON_HIT_RE.search(title)):
        return "animal"
    m = _CHRON_OFFTOPIC_RE.search(head)
    if m:
        return "offtopic: " + m.group(0)
    head5 = title + " " + " ".join(sents[:5])
    if day is not None and _chron_other_date(head5, day):
        return "other date"
    return ""


_LOCAL_CONSEQ_RE = re.compile(
    r"(?:унаслідок|внаслідок|через)\s+(?:\w+\s+){0,3}(?:ворож\w*\s+|російськ\w*\s+|нічних\s+|масован\w*\s+)*(?:атак|удар|обстріл)\w*"
    r"[^.!?]{0,160}?(?:без\s+(?:світла|електропостачання|електроенергії|тепла|водопостачання|газу)|знеструмл|блекаут|"
    r"припинено\s+(?:електро|газо|водо)|пошкодж|зруйнов|постражда|поранен|загин|пожеж)",
    re.I)


def _chron_local_consequence(d: dict, family: str) -> bool:
    """Official post whose title is an alert/other line, but whose text reports local consequences of attacks."""
    if family not in ("kharkiv", "odesa", "dnipro") or not _chron_is_official(d):
        return False
    text = " ".join((d.get("content_text") or "").split())
    if not _LOCAL_CONSEQ_RE.search(text):
        return False
    probe = {"line": text[:600], "rep": d}
    return not _atk.junk_attack_reason(probe, family)


def _chron_consequence_sentence(d: dict) -> str:
    for sen in _sentences(_clean_text("", d.get("content_text") or "")):
        if _LOCAL_CONSEQ_RE.search(sen):
            return _unquote(_tidy(sen))
    return ""



def _chronicle_attacks(region: str, family: str, pool: list[dict], now: datetime, cfg: dict | None = None, conn=None,
                       thin_out: list | None = None) -> dict | None:
    """Block 1 of the 20:00 summary: same-day attack lines (a40b3029 cleanup), or None (< CHRONICLE_MIN_ATTACKS).
    thin_out, if given, receives the genuine same-day attack lines when there are fewer than CHRONICLE_MIN_ATTACKS,
    so a lone attack can still be listed among the day's events instead of being dropped."""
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
        short_official = _chron_short_official(d) or _chron_official_terror(d)
        local_conseq = (not short_official and not is_chronicle_incident(d.get("title") or "", d.get("content_text") or "", d.get("extraction_status"), d.get("skip_reason"))
                        and (d.get("extraction_status") or "").lower() in ("ok", "duplicate_title", "duplicate_semantic", "duplicate_content")
                        and _chron_local_consequence(d, family))
        if local_conseq:
            short_official = True
            d = dict(d)
            d["_local_conseq"] = True
        if not short_official and not is_chronicle_incident(d.get("title") or "", d.get("content_text") or "", d.get("extraction_status"), d.get("skip_reason")):
            continue
        terror_official = (_chron_is_official(d) and _CHRON_TERROR_RE.search((d.get("title") or "") + " " + (d.get("content_text") or ""))
                           and not _chron_about_past(d))
        if not short_official and not terror_official:
            if is_later_recap(d) or not _chron_allowed(d) or _chron_about_past(d):
                continue
        elif short_official and not d.get("_local_conseq") and (_CHRON_EXCLUDE_RE.search(d.get("title") or "") or _chron_about_past(d)):
            continue
        elif d.get("_local_conseq") and _chron_about_past(d):
            continue
        if not _chron_relevant(d, pool, family):
            continue
        if chron_offtopic_reason(d.get("title") or "", d.get("content_text") or "", day):
            continue
        if wave_exclusion_reason(d) in _CHRON_WAVE_EXCL:
            continue  # aftermath / rescue after an earlier strike, utility repairs, previous-day recaps
        if _CHRON_EVE_BEFORE_RE.search((d.get("title") or "") + " " + (d.get("content_text") or "")):
            continue  # «напередодні ввечері»
        items.append(d)
    if not items:
        return None
    reps = dedupe_reports(items)
    # District corrections: "За уточненою інформацією ..., влучання сталося в <district>"
    fixes = []  # (dt, wrong district, corrected district)
    infos = [(r, _report_district(r, family)) for r in reps]
    for i, (r, d) in enumerate(infos):
        blob = " ".join((m.get("title") or "") for m in r.get("_members", [r])).lower()
        if "уточнен" in blob and "влучання сталося" in blob:
            new_d = (_districts_in(blob, family) or [""])[0]
            prevs = [(p, pd) for p, pd in infos[:i]
                     if pd and new_d and pd != new_d and r["_first_dt"] - p["_first_dt"] <= timedelta(minutes=20)]
            pick = [c for c in prevs if any("ще один" in (m.get("title") or "").lower()
                                            for m in c[0].get("_members", [c[0]]))] or prevs
            if pick:
                fixes.append((r["_first_dt"], pick[-1][1], new_d))
    cands = []
    for r in reps:
        line = _chron_line(r)
        if any(m.get("_local_conseq") for m in r.get("_members", [r])):
            _cs = _chron_consequence_sentence(r) or next((_chron_consequence_sentence(m) for m in r.get("_members", []) if _chron_consequence_sentence(m)), "")
            if _cs:
                line = _cs
        _bt = " ".join(((r.get("title") or "")).split())
        if (line and _bt and (_headline_reports_strike(_bt) or _CHRON_STRIKE_RE.search(_bt)) and len(_bt) <= 240
                and not (_chron_place_words(line) & _chron_place_words(_bt)) and _chron_place_words(_bt)
                and not _chron_place_words(line)):
            # the chosen sentence describes consequences without naming the place: use the headline
            # (17.12 Izium: «Внаслідок влучання … пошкоджені …» -> «… удар по м. Ізюм …»)
            line = _unquote(_tidy(_bt))
        # the headline states casualties that the chosen body sentence dropped: keep them
        if line and _bt and re.search(r"загин|загибл|поранен|постражда", _bt, re.I) \
                and not re.search(r"загин|загибл|поранен|постражда", line, re.I) \
                and not re.search(r"без постраждал|ніхто не постражда", _bt, re.I) \
                and len(_bt) <= 240 and _bt.rstrip(".") not in line:
            base = line.rstrip()
            if base and base[-1] not in ".!?:":
                base += "."
            line = base + " " + _bt.rstrip(".") + "."
        terror = False
        t_members = [m for m in r.get("_members", [r]) if _chron_official_terror(m)]
        if t_members:
            line = _chron_terror_line(t_members[0])[0]
            terror = True
        elif _CHRON_EXPLOSION_RE.search(line) and not _CHRON_STRIKE_RE.search(line):
            # media report of a non-attack explosion: keep only the official terror qualification
            if any(_chron_official_terror(m) for m in items):
                continue
        if (not line or _CHRON_DAYTOTAL_RE.search(line) or _CHRON_CLARIFY_RE.search(line) or _CHRON_CLARIFY_RE.search(r.get("title") or "")
                or _CHRON_RECAP2_RE.search(line)):
            continue  # pure clarification: used only to correct districts
        rep_ref = r
        ds = _districts_in(line, family)
        d = ds[0] if len(ds) == 1 else (_report_district(r, family) or "")
        for fdt, wrong, right in fixes:
            if d == wrong and abs((r["_first_dt"] - fdt).total_seconds()) <= 45 * 60:
                d = right
                line = _rename_district(line, wrong, right)
        if not d and _CHRON_COLLAPSE_RE.search(line):
            near = [right for fdt, _w, right in fixes if timedelta(0) <= r["_first_dt"] - fdt <= timedelta(minutes=60)]
            if near:
                d = near[-1]
        if _chron_nonevent_line(line) or _chron_nonevent_line(r.get("title") or ""):
            continue
        recap_cas = _chron_casualty_recap(line)
        src_ = _chron_src(r, family)
        cdt = _chron_line_dt(r)
        if terror:
            src_ = _chron_src({"_members": t_members}, family) or "СБУ"
            blob_t = " ".join((m.get("content_text") or "") for m in t_members).lower()
            recap_cas = False
        approx = ""
        if terror:
            blob_t = " ".join((m.get("content_text") or "") for m in t_members).lower()
            if "вранці" in blob_t or "зранку" in blob_t or "уранці" in blob_t:
                approx = "Уранці"
            elif "удень" in blob_t or "вдень" in blob_t:
                approx = "Удень"
            elif "увечері" in blob_t or "ввечері" in blob_t:
                approx = "Увечері"
        cands.append({"approx": approx, "terror": terror, "recap_cas": recap_cas, "official": bool(src_), "dt": cdt, "line": line, "src": src_, "district": d,
                      "injured": _chron_injured(line), "dead": bool(_CHRON_DEAD_RE.search(line)), "rep": rep_ref,
                      "strike": bool(_NEW_STRIKE_RE.search(line)) or not (aw_casualty_only(line))})
    cands.sort(key=lambda c: c["dt"])

    def _item_place_key(item: dict) -> str:
        rep_ = item.get("rep") or {}
        return _chron_place_key((item.get("line") or "") + " " + (rep_.get("title") or "") + " " + (rep_.get("content_text") or "")[:300])

    def apply_casualty(k, c):
        if c.get("rep") is not None:
            k.setdefault("merged_reps", []).append(c["rep"])
        if c["injured"] or c["dead"]:
            if (c["injured"] and not k["injured"]) or (c["dead"] and not k["dead"]) or len(c["line"]) > len(k["line"]):
                if (c["line"] not in k["line"] and len(k["line"]) + len(c["line"]) <= 360
                        and _chron_src_key(c["src"]) == _chron_src_key(k["src"])
                        and not any(_tok_overlap(c["line"], x) >= 0.6 for x in _sentences(k["line"]))):
                    base = k["line"].rstrip()
                    if base and base[-1] not in ".!?»:":
                        base += "."
                    if (c["dt"] - k["dt"]) >= timedelta(minutes=5):
                        t_upd = c["dt"].astimezone(KYIV).strftime("%H:%M")
                        k["line"] = f"{base} Згодом (о {t_upd}) уточнили: {c['line']}"
                    else:
                        k["line"] = base + " " + c["line"]
                elif (len(c["line"]) > len(k["line"]) and len(k["line"]) < 60 and not _CHRON_BUILDING_RE.search(k["line"])
                      and (c["official"] or not k["official"]) and not c.get("recap_cas")):
                    k["line"], k["src"] = c["line"], c["src"]
                    k["dt"], k["rep"] = c["dt"], c["rep"]
                    k["official"] = c["official"]
            k["injured"] = k["injured"] or c["injured"]
            k["dead"] = k["dead"] or c["dead"]

    kept: list[dict] = []
    for c in cands:
        dup = False
        casualty_only = (c["injured"] or c["dead"]) and not _NEW_STRIKE_RE.search(c["line"])
        if casualty_only:
            # attach to the latest earlier event line (same district/place/source) within 90 min
            c_pk = _item_place_key(c)
            c_sk = _chron_src_key(c["src"])
            target = None
            for k in reversed(kept):
                gap = (c["dt"] - k["dt"]).total_seconds() / 60
                if gap > 90:
                    break
                if c["district"] and k["district"] and c["district"] != k["district"]:
                    continue
                k_pk = _item_place_key(k)
                if c_pk != k_pk:
                    continue
                # require at least one concrete link (same district, same non-empty place, or same source)
                if not (c["district"] and c["district"] == k["district"]) and not c_pk and not (c_sk and c_sk == _chron_src_key(k["src"])):
                    continue
                target = k
                break
            if target is not None:
                apply_casualty(target, c)
                continue
        for k in kept:
            gap = abs((c["dt"] - k["dt"]).total_seconds()) / 60
            same_place = c["district"] == k["district"]
            conflict = bool(c["district"] and k["district"] and c["district"] != k["district"])
            if _chron_place_key(c["line"] + " " + (c["rep"].get("title") or "")) != _chron_place_key(k["line"] + " " + (k["rep"].get("title") or "")):
                conflict = True
            ov = _tok_overlap(c["line"], k["line"])
            if (not conflict and gap <= 180
                    and not (_CHRON_NEW_HIT_RE.search(c["line"]) and not _CHRON_NEW_HIT_RE.search(k["line"]))
                    and (_near_dup(c["line"], k["line"]) or _loose_dup(c["line"], k["line"]) or ov >= 0.6)):
                dup = True  # similar wording hours apart is a different strike (16.12)
            elif (not conflict and gap <= 30 and same_place and ov >= 0.15 and not _CHRON_NEW_HIT_RE.search(c["line"])):
                dup = True
            elif not conflict and gap <= 30 and same_place and _CHRON_BUILDING_RE.search(c["line"]) and _CHRON_BUILDING_RE.search(k["line"]):
                dup = True
            elif (gap <= 90 and c["district"] and c["district"] == k["district"] and not casualty_only
                  and _CHRON_COLLAPSE_RE.search(c["line"]) and _CHRON_BUILDING_RE.search(k["line"])
                  and not _NEW_STRIKE_RE.search(c["line"])):
                dup = True
            elif not conflict and gap <= 20 and same_place and c["district"] and not casualty_only:
                dup = True
            elif (not conflict and gap <= 50 and same_place and c["district"] and not _CHRON_NEW_HIT_RE.search(c["line"])
                  and not casualty_only):
                dup = True
            elif gap <= 20 and not conflict and (c["injured"] and k["injured"] or c["dead"] and k["dead"]):
                dup = True
            if dup:
                if casualty_only:
                    apply_casualty(k, c)
                elif (len(k["line"]) < 70 and len(c["line"]) > len(k["line"]) * 1.3 and len(c["line"]) <= 300
                      and (c["dt"] - k["dt"]).total_seconds() <= 15 * 60
                      and not _CHRON_NEW_HIT_RE.search(c["line"]) and not re.search(r"повтор", c["line"], re.I)
                      and (c["official"] or not k["official"]) and not c.get("recap_cas")):
                    # the first line was too short to describe the event: use the fuller later copy
                    k.update(line=c["line"], src=c["src"], district=c["district"] or k["district"],
                             injured=c["injured"], dead=c["dead"], rep=c["rep"], official=c["official"])
                elif (c["official"] and not k["official"]
                      and (_tok_overlap(c["line"], k["line"]) >= 0.45 or _near_dup(c["line"], k["line"]))):
                    # official and media describe the same event: the official source wins
                    if len(c["line"]) >= 25:
                        k.update(line=c["line"], district=c["district"] or k["district"], rep=c["rep"], dt=c["dt"])
                    k["src"], k["official"] = c["src"], True
                break
        if not dup:
            kept.append(c)
    # casualty recaps are not events: the day total line carries the figures
    kept = [c for c in kept if not c.get("recap_cas") and not _chron_late_morning_recap(c)]
    # media retellings of events already listed from official sources
    _off = [k for k in kept if k.get("official")]
    def _retelling(c):
        if c.get("official"):
            return False
        for k in _off:
            gap = (c["dt"] - k["dt"]).total_seconds() / 60
            if gap < 45:
                continue
            same_d = (not c["district"] or not k["district"] or c["district"] == k["district"])
            if same_d and _chron_place_key(c["line"]) == _chron_place_key(k["line"]) and (
                    c["district"] or _tok_overlap(c["line"], k["line"]) >= 0.3 or gap > 0 and _chron_place_key(c["line"])):
                if c["district"] or _chron_place_key(c["line"]) or _tok_overlap(c["line"], k["line"]) >= 0.3:
                    return True
        return bool(re.match(r"^\s*(?:зокрема|водночас|також)\b", c["line"], re.I))
    kept = [c for c in kept if not _retelling(c)]
    kept = [c for c in kept if not _CHRON_AFTERMATH_RE.search(c["line"])
            and not (not c.get("official") and _CHRON_NIGHT_SUMMARY_RE.search(c["line"]))
            and not (re.search(r"попередньо", c["line"], re.I) and re.search(r"загин|загибл", c["line"], re.I)
                     and re.search(r"масован", c["line"], re.I))]
    kept = [c for c in kept if not chron_offtopic_reason(
        c["line"], " ".join(_sentences((c.get("rep") or {}).get("title") or "")[:1]), day)]
    kept.sort(key=lambda c: c["dt"])
    # media-only lines stay (without parentheses) only when they clearly describe an attack
    kept = [c for c in kept if c.get("official") or c.get("terror")
            or (_CHRON_STRIKE_RE.search(c["line"]) and not _CHRON_TERROR_RE.search(c["line"]))]
    if not kept:
        return None

    # Quality pass (16.12 evening): only attack events, official source where one exists, nominative labels,
    # clock time instead of «Уранці».
    kept = [c for c in kept if not _chron_ai_skip(c)]
    if family in ("kharkiv", "odesa", "dnipro"):
        kept = [c for c in kept if not _atk.non_attack_reason(c)]
    if family in ("kharkiv", "odesa", "dnipro"):
        kept = [c for c in kept if not _atk.junk_attack_reason(c, family)]
    if not kept:
        return None
    n_attacks = sum(1 for c in kept if c.get("terror") or _CHRON_STRIKE_RE.search(c["line"])
                    or _CHRON_STRIKE_RE.search((c.get("rep") or {}).get("title") or ""))
    if n_attacks < CHRONICLE_MIN_ATTACKS:
        log.info("chronicle %s %s: only %d same-day attack incident(s); not emitted", region, day.isoformat(), n_attacks)
        if thin_out is not None:
            thin_out.extend(kept)
        return None
    for c in kept:
        if not c.get("src"):
            q = _quoted_official_same_event(c) or _quoted_official_in_pool(c, pool)
            if q:
                c["src"], c["official"] = q, True
        if c.get("src"):
            c["src"] = nominative_label(c["src"])
        if c.get("approx") or (c.get("terror") and c["dt"].astimezone(KYIV).hour >= 10):  # use the earliest official report time of this event instead
            times = [c["dt"]]
            for m in [c.get("rep") or {}] + list((c.get("rep") or {}).get("_members", [])):
                md = _item_dt(m)
                if md is not None and _chron_is_official(m):
                    times.append(md)
            keys = [w[:6].lower() for w in re.findall(r"[А-ЯІЇЄҐ][а-яіїєґ'’-]+", c.get("line") or "")
                    if len(w) >= 6 and w.lower() not in ("стався", "сталася", "сталося", "уранці", "вранці", "зранку", "удень", "вдень", "увечері", "ввечері")
                    and not w.lower().startswith("постражд") and not re.search(_CHRON_REGION_WORDS_ALL, w, re.I)]
            if keys:
                for o in pool:
                    od = _item_dt(o)
                    if od is None or not _chron_is_official(o) or od.astimezone(KYIV).date() != c["dt"].astimezone(KYIV).date():
                        continue
                    blob = ((o.get("title") or "") + " " + (o.get("content_text") or "")).lower()
                    if all(k in blob for k in keys) and "вибух" in blob:
                        times.append(od)
            c["dt"] = min(times)
            c["approx"] = ""

    polished: dict[int, str] = {}

    def render(cs):
        body = [f"<p>Хроніка обстрілів та надзвичайних подій за {day.day} {MONTHS_GEN[day.month - 1]} (00:00–20:00). "
                "Час нижче — час публікації повідомлень джерел.</p>"]
        # city-first hierarchy: attacks in the regional centre come before oblast attacks; time order inside each group
        ordered = list(cs)
        if family in ("kharkiv", "odesa", "dnipro"):
            def _city(c):
                if family == "kharkiv" and c.get("district"):
                    return True
                probe = {"title": c.get("line") or "", "content_text": c.get("line") or ""}
                return daily_event_scope(probe, family) == "city"
            ordered = sorted(ordered, key=lambda c: 0 if _city(c) else 1)
        for c in ordered:
            line = polished.get(id(c)) or _chron_fallback_sentence(c["line"])
            service = _svc.get(c.get("rep"))
            if service:
                line = _svc.render(service)
            src = c["src"] if c["src"] and not _MEDIA_NAMES_RE.search(c["src"]) and (_CHRON_OFFICIAL_LABEL_RE.search(c["src"]) or _CHRON_QUOTED_LABEL_RE.search(c["src"])) else ""
            if family in ("kharkiv", "odesa", "dnipro") and c.get("_posts"):
                merged = _atk.merged_source_label(c, family)
                if merged:
                    # the merged label starts from the post published at the stated time, which may
                    # differ from the cluster's stored source (Odesa 09:41/13:00: OVA head, not the OVA channel)
                    src = merged
            tm = c["dt"].astimezone(KYIV)
            mark = c.get("approx") or (f"О {tm.strftime('%H:%M')}" if tm.hour != 0 or True else "")
            if not c.get("approx"):
                mark += " повідомили"
            body.append(f"<p><strong>{mark}:</strong> {html.escape(line)}"
                        + (f" <em>({html.escape(src)})</em>" if src else "") + "</p>")
        total = _chron_day_total(pool, d0, start, family)
        if total:
            body.append(f"<p>{html.escape(total)}</p>")
        b = "\n".join(body)
        return b, " ".join(re.sub(r"<[^>]+>", " ", b).split())

    if family in ("kharkiv", "odesa", "dnipro"):
        try:
            kept = _atk.reconcile(kept, pool, family, day, start)
            kept = [c for c in kept if not _atk.non_attack_reason(c)]
            kept = [c for c in kept if not _atk.junk_attack_reason(c, family)]
            for c in kept:
                c["line"] = _atk.drop_repeated_time(c.get("line") or "")
        except Exception as exc:  # never lose the attacks block because of update matching
            log.warning("chronicle %s %s: attack update merge failed (%s)", region, day.isoformat(), type(exc).__name__)
    cs = kept
    b, text = render(cs)
    if False:
        for c in cs:
            if len(text) >= 2600:
                break
            longer = _chron_line(c["rep"], two=True)
            if longer and len(longer) > len(c["line"]) and len(text) + len(longer) - len(c["line"]) <= 4400:
                c["line"] = longer
                b, text = render(cs)
    if len(text) > 4500:
        # thin out the shortest follow-up lines, keeping order
        order = sorted(range(len(cs)), key=lambda i: len(cs[i]["line"]))
        drop = set()
        for i in order:
            if len(text) <= 4500 or len(cs) - len(drop) <= 8:
                break
            drop.add(i)
            b, text = render([c for j, c in enumerate(cs) if j not in drop])
        cs = [c for j, c in enumerate(cs) if j not in drop]
    if any("повідомили:" in (c.get("line") or "") for c in cs):
        got = None
    else:
        got = _chron_llm_polish(cs, family)
    if got:
        for c, g in zip(cs, got):
            polished[id(c)] = g
        b, text = render(cs)
    return {"day": day, "d0": d0, "start": start, "cs": cs, "reps": reps, "b": b, "text": text}



_CHRON_SRC_PREF = ("tg-omva", "tg-oda", "tg-synegubov", "tg-kharkivoda")
_CHRON_SRC_LABEL = {
    "kharkiv": {"tg-prokuratura": "Харківська обласна прокуратура", "tg-police": "поліція Харківщини",
                "tg-derhachi-mva": "начальник Дергачівської МВА В'ячеслав Задоренко",
                "tg-chuhuiv-mva": "начальниця Чугуївської МВА Галина Мінаєва",
                "tg-lozova-head": "голова Лозівської громади Сергій Зеленський",
                "tg-zlatopil-head": "Златопільський міський голова Микола Бакшеєв"},
    "odesa": {"tg-omva-lysak": "начальник Одеської МВА Сергій Лисак", "tg-omva": "Одеська міська військова адміністрація",
              "tg-cityrada": "Одеська міська рада", "tg-oda": "Одеська обласна військова адміністрація",
              "tg-kiper": "начальник Одеської ОВА Олег Кіпер", "tg-ssu-odesa": "СБУ в Одеській області",
              "tg-sbu": "Служба безпеки України", "web-gunp-odesa": "поліція Одещини", "tg-prokuratura": "Одеська обласна прокуратура",
              "tg-dsns": "ДСНС", "tg-koval": "в.о. міського голови Одеси Ігор Коваль"},
    "dnipro": {"tg-oda": "начальник Дніпропетровської ОВА Олександр Ганжа", "tg-city": "Дніпровська міська рада",
               "tg-filatov": "Дніпровський міський голова Борис Філатов", "tg-prokuratura": "Дніпропетровська обласна прокуратура",
               "tg-police": "поліція Дніпропетровщини", "tg-dsns": "ДСНС",
               "tg-vilkul": "начальник Криворізької МВА Олександр Вілкул",
               "tg-kamianske": "міський голова Кам'янського Андрій Білоусов",
               "tg-nikopol-mayor": "міський голова Нікополя Олександр Саюк",
               "tg-lukashuk": "голова Дніпропетровської обласної ради Микола Лукашук"},
}

_KH_CITY_DISTRICT_RE = re.compile(
    r"(?:київськ|шевченківськ|салтівськ|немишлянськ|індустріальн|слобідськ|основ'?янськ|основ’янськ|"
    r"новобаварськ|холодногірськ)\w*\s+район", re.I)
_DISTRICT_CHANNEL_AREAS = {
    "kupiansk": r"куп'?янськ|куп’янськ", "kupyansk": r"куп'?янськ|куп’янськ",
    "izium": r"ізюм", "lozova": r"лозов", "chuhuiv": r"чугу", "bohodukhiv": r"богодухів",
    "berestyn": r"берестин|красноград", "balakliia": r"балаклі", "derhachi": r"дергач",
}


def _district_channel_repost(m: dict, family: str) -> bool:
    """A Kharkiv district-administration channel whose post is about a Kharkiv city district
    (e.g. kupyansk_rva forwarding Synegubov) is a repost, not that district's own report."""
    if family != "kharkiv":
        return False
    fid = _chron_feed(m)
    mm = re.match(r"^(?:tg|web)-([a-z]+)-(?:rva|mva|rada|head)$", fid)
    if not mm or mm.group(1) not in _DISTRICT_CHANNEL_AREAS:
        return False
    text = (m.get("title") or "") + " " + (m.get("content_text") or "")
    if not _KH_CITY_DISTRICT_RE.search(text):
        return False
    return not re.search(_DISTRICT_CHANNEL_AREAS[mm.group(1)], text, re.I)


def _chron_src(r: dict, family: str = "kharkiv") -> str:
    """Official source label for a chronicle line, or '' when the report has only media sources."""
    members = r.get("_members", [r])
    officials = [m for m in members if _chron_is_official(m)]
    reposts = [m for m in officials if _district_channel_repost(m, family)]
    if reposts:
        others = [m for m in officials if m not in reposts]
        if others:
            officials = others
        elif all(_chron_feed(m).startswith(("tg-kupiansk-", "tg-kupyansk-", "web-kupiansk-")) for m in reposts):
            return "начальник Харківської ОВА Олег Синєгубов"  # kupyansk_rva forwards Synegubov's posts
        else:
            return ""
    if not officials:
        return ""
    best = sorted(officials, key=lambda m: (0 if _chron_feed(m) in _CHRON_SRC_PREF else 1, _rank_safe(m)))[0]
    fid = _chron_feed(best)
    if fid in _CHRON_SRC_LABEL.get(family, {}):
        return _CHRON_SRC_LABEL[family][fid]
    if family == "kharkiv" and fid in ATTRIB:
        return _nominative_src(ATTRIB[fid])
    pub = (best.get("publisher") or "").replace("Telegram-канал ", "").strip()
    pub = re.sub(r"^(?:начальника|начальниці)\s+", lambda m: "Начальник " if m.group(0).lower().startswith("начальника") else "Начальниця ", pub)
    return _nominative_src(pub)


def _chron_src_key(src: str) -> str:
    s = (src or "").lower()
    for key, rx in (("ova", r"ова\b|хова|синєгубов|ганж|кіпер"), ("mayor", r"\bмер|міськ\w*\s+голов|терехов|філатов"),
                    ("rada", r"рад[аи]|міськрад"), ("dsns", r"дснс|рятувальник"), ("police", r"поліц"),
                    ("proc", r"прокуратур"), ("sbu", r"сбу|служб\w*\s+безпеки")):
        if re.search(rx, s):
            return key
    return s


def _chron_place_words(t: str) -> set[str]:
    """Capitalised place names (not sentence-initial words, not generic nouns)."""
    out = set()
    for m in re.finditer(r"(?<![.!?:]\s)(?<!^)\b([А-ЯІЇЄҐ][а-яіїєґ'’-]+(?:-[А-ЯІЇЄҐ][а-яіїєґ'’-]+)?)", t or ""):
        w = m.group(1)
        if re.match(r"^(?:Росі|Ворог|Унаслідок|Внаслідок|Харківськ\w*\s+міст|Пошкодж|Інформац)", w):
            continue
        out.add(w.lower()[:5])
    return out


def _chron_best_member(r: dict) -> dict:
    members = r.get("_members", [r])
    return sorted(members, key=lambda m: (_rank_safe(m), -_len(m)))[0]


def _chron_line_dt(r: dict) -> datetime:
    """Time of a chronicle line: the first report time, unless the copy whose text is used was published much
    later or explicitly calls the strike repeated («знову», «повторно», «ще один»)."""
    first = r["_first_dt"]
    best = _chron_best_member(r)
    best_dt = _item_dt(best)
    if best_dt is not None and best_dt - first > timedelta(hours=2):
        return best_dt
    if best_dt is not None and best_dt > first and re.search(r"знову\s+(?:завдав|вдар|атакув)|повторн|ще\s+один|чергов\w*\s+(?:удар|влучан)", best.get("title") or "", re.I):
        return best_dt
    return first


def _chron_line(r: dict, two: bool = False) -> str:
    """One event = one short line: the most informative sentence of the best copy (max ~220 chars)."""
    members = r.get("_members", [r])
    best = _chron_best_member(r)
    cands = []
    for i, sen in enumerate(_sentences(_clean_text(best.get("title"), best.get("content_text")))[:5]):
        t = _unquote(_tidy(sen))
        if len(t) < 35 or _is_fragment(t) or _TYPO_RE.search(t) or _META_SENT_RE.search(t) or _BACKGROUND_RE.search(t):
            continue
        if _CHRON_META_RE.search(t) or _CHRON_RECAP_LINE_RE.search(t) or not _CHRON_ATTACK_RE.search(t):
            continue
        score = min(len(t), 220) + (40 if re.search(r"\d", t) else 0) - i * 5
        cands.append((score, t))
    if not cands:
        t = _unquote(_tidy(best.get("title") or ""))
        return t
    t = max(cands, key=lambda x: x[0])[1]
    if two:
        for m in sorted(members, key=lambda m: (_rank_safe(m), -_len(m)))[1:4]:
            for sen in _sentences(_clean_text(m.get("title"), m.get("content_text")))[:5]:
                o = _unquote(_tidy(sen))
                if (len(o) >= 12 and not _CHRON_META_RE.search(o) and not re.search(r"наслідки уточн|уточнюємо|уточнюється", o, re.I)
                        and not (_near_dup(t, o) or _loose_dup(t, o) or _tok_overlap(t, o) >= 0.5)
                        and len(t) + len(o) <= 330):
                    t = t + " " + o
                    break
            if len(_sentences(t)) > 1:
                break
    if two:
        for _sc, o in sorted(cands, key=lambda x: -x[0])[1:]:
            if not (_near_dup(t, o) or _loose_dup(t, o) or _tok_overlap(t, o) >= 0.5) and len(t) + len(o) <= 330:
                t = t + " " + o
                break
    if len(t) > 240 and not two:
        cut = t[:240].rsplit(" ", 1)[0].rstrip(",;:–—-")
        t = cut + "."
    return t


_CHRON_BUILDING_RE = re.compile(r"багатоповерх|багатоквартир|будин|поверх", re.I)
_CHRON_RECAP_LINE_RE = re.compile(r"серія\s+ударів\s+\w*\s*розпочалася|повторно\s+випустив", re.I)


_CHRON_META_RE = re.compile(r"^(?:як\s+передає|про\s+це|як\s+писав|як\s+повідомля)\b|у\s+своєму\s+телеграм", re.I)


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


_FOLLOWUP_RE = re.compile(
    r"після\s+обстріл|лишаються\s+заблокован|залишаються\s+заблокован|намагаються\s+врятувати|рятувальн\w*\s+операц"
    r"|ліквідац\w*\s+наслідк|триває\s+ліквідац|поквартирн\w*\s+обход", re.I)
_NEW_STRIKE_RE = re.compile(r"\b(?:атакував|атакували|вдарив|вдарили|завдав\w*\s+удару|влучив|влучили|поцілив|скинув\w*)\b", re.I)


def _is_followup_report(r: dict) -> bool:
    """An update about the aftermath / casualties of a strike, not a report of a (new) strike."""
    title = r.get("title") or ""
    head = title + " " + " ".join(_sentences(r.get("content_text") or "")[:2])
    if _FOLLOWUP_RE.search(head):
        return True
    if re.search(r"постраждал|поранен|загин|загибл", title, re.I) and not _NEW_STRIKE_RE.search(title):
        return True
    return False



# ------------------------------------------------------------------ 17.12.2026: aftermath / rescue / utility posts are not strike reports
# Rubble clearing, deblocking, rescue / search operations, recovery of bodies, footage from the scene.
_AFTERMATH_TITLE_RE = re.compile(
    r"з-під\s+завал|з-під\s+ру[їі]н|під\s+завалами|під\s+бетон|під\s+уламк|деблок|врятува\w*|врятован|порятун\w*|рятувальн\w*\s+операц"
    r"|пошуково-рятувальн|аварійно-рятувальн|рятувальники\s+(?:дістал|знайшл|звільнил|вилучил)|тіл[оа]\s+(?:\w+\s+){0,2}загибл"
    r"|дістали\s+(?:\w+\s+){0,3}(?:тіло|з-під)|показал\w*\s+(?:кадри|фото|відео)|оприлюднил\w*\s+(?:кадри|фото|відео)"
    r"|кадри\s+з\s+місця|фоторепортаж|як\s+виглядає\s+місце",
    re.I,
)
# A strike reported as happening (in the title): such a post stays a strike report even if it also mentions rescue.
_STRIKE_TITLE_RE = re.compile(
    r"атакува\w*|атакують|(?:завда|завдав|завдали)\w*\s+(?:\w+\s+){0,2}удар|\bудар(?:у|ом|ів|и)?\b|влучи\w*|влучанн\w*|поціли\w*"
    r"|обстріля(?:в|ли|ла|ло)\b|приліт\w*|прильот\w*|скину\w*|вдари\w*|\bбили\b",
    re.I,
)
# Utility / infrastructure repair summaries (gas, power, water crews).
_UTILITY_REPAIR_RE = re.compile(
    r"локалізу\w*\s+(?:\w+\s+){0,2}аварі|аварійн\w*\s+ситуац|аварійник\w*|аварійно-відновлювальн|газовик\w*|газмереж"
    r"|ремонт\w*\s+(?:\w+\s+){0,2}(?:мереж|труб)|відновлю\w*\s+(?:\w+\s+){0,3}(?:газопостач|електропостач|водопостач|теплопостач)"
    r"|комунальник\w*\s+(?:\w+\s+){0,2}(?:прибира|лагод|ремонт|відновлю|закрива)|енергетик\w*\s+(?:\w+\s+){0,2}віднов",
    re.I,
)
_UTILITY_FEED_RE = re.compile(r"gas|gaz|naftogaz|oblenergo|vodokanal|teplomerezh|utility", re.I)
# Not an incident at all: psychological / health features, front-line daily reports, movement warnings.
_NONINCIDENT_RE = re.compile(
    r"безсоння|панічн\w*\s+атак|стрес\w*\s+від|до\s+лікаря|психолог\w*\s+(?:\w+\s+){0,2}(?:порад|поясн|розпов)"
    r"|бойов\w*\s+зіткнен|генштаб|зупинили\s+(?:\w+\s+){0,2}атак\w*\s+(?:росіян|противника|ворога|окупант)"
    r"|^\s*(?:\w+\s+){0,2}(?:каби|бпла|дрони|шахеди)\s+(?:на|в\s+напрямку|курсом)|курсом\s+на\b",
    re.I,
)
_PREV_PERIOD_RE = re.compile(
    r"протягом\s+минулої\s+доби|минулої\s+доби|упродовж\s+доби|за\s+минулу\s+добу|за\s+добу|напередодні|\bучора\b|\bвчора\b",
    re.I,
)
_LONG_UNDER_RUBBLE_RE = re.compile(
    r"(?:\d{1,3}|кілька|понад|більш\s+як|майже|близько|приблизно)\s*(?:\w+\s+){0,2}годин\w*\s+(?:\w+\s+){0,4}?(?:під\s+завал|під\s+бетон|під\s+уламк|під\s+руїн)"
    r"|(?:під\s+завалами|під\s+бетоном|під\s+уламками)\s+(?:\w+\s+){0,3}?(?:\d{1,3}|понад|більш)\s*(?:\w+\s+){0,2}годин"
    r"|(?:через|після)\s+(?:\w+\s+){0,2}(?:\d{1,3})\s*годин\w*\s+після\s+(?:обстріл|удар|атак)",
    re.I,
)
_BG_CUT_RE = re.compile(r"нагадаємо|як\s+писав|як\s+раніше|як\s+повідомлялося", re.I)


def _main_part(title: str, text: str) -> str:
    """Title + body without the «Нагадаємо …» background tail."""
    blob = (title or "") + ". " + " ".join((text or "").split())
    m = _BG_CUT_RE.search(blob, len(title or "") + 2)
    return blob[:m.start()] if m else blob


def _about_earlier_day(d: dict) -> bool:
    dt = _item_dt(d)
    if dt is None:
        return False
    loc = dt.astimezone(KYIV)
    main = _main_part(d.get("title") or "", d.get("content_text") or "").lower()
    for dm in re.finditer(r"\b(\d{1,2})\s+(" + "|".join(MONTHS_GEN) + r")\b", main):
        mon = MONTHS_GEN.index(dm.group(2)) + 1
        day = int(dm.group(1))
        if mon < loc.month or (mon == loc.month and day < loc.day):
            return True
    for dm in re.finditer(r"\b(\d{1,2})\.(\d{2})\.(\d{2,4})\b", main):
        day, mon = int(dm.group(1)), int(dm.group(2))
        if 1 <= mon <= 12 and 1 <= day <= 31 and (mon < loc.month or (mon == loc.month and day < loc.day)):
            return True
    return bool(_PREV_PERIOD_RE.search(main))


def _headline_reports_strike(title: str) -> bool:
    """«Чотири російські ракети на Харків: з-під завалів врятували людину»: the headline before «:» is the strike."""
    head = re.split(r"[:–—]", title or "", maxsplit=1)[0]
    if head == (title or "") or _AFTERMATH_TITLE_RE.search(head):
        return False
    return bool(re.search(r"атак\w*|ракет(?!к)\w*|\bудар\w*|обстріл\w*|бпла|дрон\w*|шахед\w*|(?<![а-яіїєґa-z])каб(?:ами|ів|ах|ом|и|у)?(?![а-яіїєґa-z])", head, re.I))


def _lead_recap_period(d: dict) -> bool:
    """A strike-titled post whose lead says it is about the previous day / previous 24 hours."""
    title = d.get("title") or ""
    lead = title + " " + " ".join(_sentences(d.get("content_text") or "")[:3])
    if re.search(r"\bсьогодні\b|\bщойно\b", title, re.I):
        return False
    if _PREV_PERIOD_RE.search(lead):
        return True
    dt = _item_dt(d)
    if dt is None:
        return False
    loc = dt.astimezone(KYIV)
    low = lead.lower()
    for dm in re.finditer(r"\b(\d{1,2})\s+("+ "|".join(MONTHS_GEN) + r")\b", low):
        mon = MONTHS_GEN.index(dm.group(2)) + 1
        if mon == loc.month and int(dm.group(1)) == loc.day:
            return False  # lead dates the event to today
    for dm in re.finditer(r"\b(\d{1,2})\s+("+ "|".join(MONTHS_GEN) + r")\b", low):
        mon = MONTHS_GEN.index(dm.group(2)) + 1
        if mon < loc.month or (mon == loc.month and int(dm.group(1)) < loc.day):
            return True
    return False


# Policy / funding / aid / programme posts that mention attacks only as background
# («в умовах постійних атак росії на … енергетичну інфраструктуру»): dumka 17.12.2026 14:03
# «Харківщина отримає від Кабміну додаткові кошти на резервне живлення для багатоповерхівок».
_POLICY_TITLE_RE = re.compile(
    r"\bкошт\w*|фінансуванн|\bмлн\b|\bмлрд\b|держбюджет|резервн\w*\s+фонд|субвенц|\bгрант\w*|кабмін|кабінет\s+міністр"
    r"|уряд\s+(?:\w+\s+){0,2}(?:виділ|спрям|ухвал|затверд)|виділ\w*\s+(?:\w+\s+){0,3}(?:грн|гривень|кошт)"
    r"|законопро|резервн\w*\s+живленн|незалежн\w*\s+джерел\w*\s+(?:електро)?енерг",
    re.I,
)


def wave_exclusion_reason(d: dict) -> str:
    """Why a post must not be a strike report of an attack wave ('' = it may be)."""
    title = d.get("title") or ""
    text = d.get("content_text") or ""
    fid = str(d.get("feed_id") or "")
    if _POLICY_TITLE_RE.search(title) and not _STRIKE_TITLE_RE.search(title) and not _headline_reports_strike(title):
        return "policy_funding"
    if _NONINCIDENT_RE.search(title):
        return "nonincident"
    if _UTILITY_REPAIR_RE.search(title) or (_UTILITY_FEED_RE.search(fid) and _UTILITY_REPAIR_RE.search(text[:400])
                                            and not _STRIKE_TITLE_RE.search(title)):
        return "utility_repair"
    head = title + " " + " ".join(_sentences(text)[:3])
    if "оперативна інформація" in head.lower() and re.search(r"зіткнен|напрямк|відбит", text, re.I):
        return "frontline"
    fresh_title = bool(_STRIKE_TITLE_RE.search(title))
    if _AFTERMATH_TITLE_RE.search(title) and not fresh_title and not _headline_reports_strike(title):
        return "aftermath"
    if not fresh_title and _about_earlier_day(d):
        return "earlier_day"
    if fresh_title and _lead_recap_period(d):
        return "earlier_day"
    if _LONG_UNDER_RUBBLE_RE.search(title + " " + text) and not fresh_title:
        return "earlier_strike_rescue"
    return ""


_WAVE_NONINCIDENT_RE = re.compile(r"від\s+самого\s+ранку|з\s+самого\s+ранку|благодійн|допомага\w*\s+харків|матеріальн\w*\s+допомог|гуманітарн|реєстраці\w*\s+мешкан", re.I)




def wave_pool(local: list[dict], peer: list[dict]) -> list[dict]:
    pool = []
    for d in local + peer:
        if not is_wave_incident(d.get("title") or "", d.get("content_text") or "", d.get("extraction_status"), d.get("skip_reason")):
            continue
        if _item_dt(d) is None or is_later_recap(d) or _WAVE_NONINCIDENT_RE.search(d.get("title") or ""):
            continue
        if wave_exclusion_reason(d):
            continue
        pool.append(d)
    return pool


SUMMARY_STALE = timedelta(hours=2)  # a summary older than this is not emitted again (sites' window)


def _published_summaries(repo_root: Path | None, region: str) -> dict[str, dict]:
    """Summary items already present in the published feed of this region, keyed by link.
    An emitted summary keeps exactly its published text (sites may already have imported it)."""
    out: dict[str, dict] = {}
    if repo_root is None:
        return out
    path = Path(repo_root) / region / "news_feed.xml"
    if not path.exists():
        return out
    try:
        import xml.etree.ElementTree as ET
        root = ET.parse(path).getroot()
    except Exception:
        return out
    for it in root.iter("item"):
        link = (it.findtext("link") or "").strip()
        if "/summary" not in link:
            continue
        body = it.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
        enc = it.find("enclosure")
        out[link] = {"title": it.findtext("title") or "", "body": body,
                     "lead": enc.get("url") if enc is not None else ""}
    return out


def summaries_for(family: str, region: str, waves: list[list[dict]], now: datetime, conn=None,
                  cfg: dict | None = None, repo_root: Path | None = None) -> list[dict]:
    """One summary per wave. A second one only if, after the first, the wave gained a new district
    or a new casualty / death figure. Links: .../summary and, only then, .../summary-2."""
    rows = []
    if region not in SUMMARY_FEEDS:
        return rows
    published = _published_summaries(repo_root, region)
    for w in waves:
        wid = wave_id_for(family, w)
        sched = summary_schedule(w)
        if not sched:
            continue
        emit1, part1, _ = sched[0]
        if sum(1 for r in part1 if not _is_followup_report(r)) < 3:
            continue  # mostly updates of an earlier wave: no separate summary
        chosen = [(emit1, part1, 1)]
        if len(sched) > 1:
            emit2, part2, _ = sched[1]
            d1, f1 = summary_signature(family, part1)
            d2, f2 = summary_signature(family, part2)
            grew = bool(d2 - d1) or any(
                (w2 > dict((d, (ww, kk)) for d, ww, kk in f1).get(d, (0, 0))[0])
                or (k2 > dict((d, (ww, kk)) for d, ww, kk in f1).get(d, (0, 0))[1])
                for d, w2, k2 in f2)
            if grew:
                chosen.append((emit2, part2, 2))
        for emit_at, part, idx in chosen:
            if now < emit_at or now - emit_at > min(SUMMARY_KEEP, SUMMARY_STALE):
                continue
            link = f"{SITE}/wave/{wid}/summary" + ("" if idx == 1 else "-2")
            prev = published.get(link)
            if prev and prev["body"] and summary_stub_reason(prev["body"]):
                log.info("wave summary %s: published stub dropped (%s)", link, summary_stub_reason(prev["body"]))
                continue
            if prev and prev["body"] and summary_filler_reason(prev["title"], prev["body"]):
                log.info("wave summary %s: published summary with filler dropped (%s)", link,
                         summary_filler_reason(prev["title"], prev["body"]))
                continue
            if prev and prev["body"]:
                prev_body = strip_signoff(prev["body"])
                text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", prev_body)).split())
                row = _synthetic_row(prev["title"], link, emit_at, prev_body, text, prev["lead"], "", "", 0,
                                     "high", "summary")
                imgs = []
                for u in ([prev["lead"]] if prev["lead"] else []) + re.findall(r'<img[^>]+src="([^"]+)"', prev_body):
                    if u not in imgs:
                        imgs.append(u)
                row["images_json"] = json.dumps(imgs)
                row["images"] = imgs
                row["frozen"] = True
                rows.append(row)
                continue
            fail_key = f"wave-fail:{wid}:{idx}"
            why_blocked = _retry_blocked(conn, fail_key, now, WAVE_MAX_ATTEMPTS, WAVE_RETRY_COOLDOWN)
            if why_blocked:
                log.info("wave summary %s: not retried, %s", link, why_blocked)
                continue
            global _AI_AUTH_FAILED
            _AI_AUTH_FAILED = False
            built = build_summary(family, part, conn)
            if built is None:
                import os
                _record_failure(conn, fail_key, now, _AI_AUTH_FAILED or not os.environ.get("OPENAI_API_KEY"))
                log.info("wave summary %s: not emitted, failed or unavailable AI fact-check", link)
                continue
            title, body = built
            why = summary_stub_reason(body)
            if why:
                log.info("wave summary %s: not emitted, stub (%s)", link, why)
                continue
            text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())
            row = _synthetic_row(title, link, emit_at, body, text, "", "", "", 0, "high", "summary")
            rows.append(_finish_row(row, part, cfg or {}, region))
    return rows


def drop_missing_synthetic_images(rows: list, mirror=None, repo_root: Path | None = None, region: str = "") -> int:
    """Summary/chronicle rows: drop <img> (and lead images) whose mirrored file is in neither the
    staging dir, the publish dir, nor the repo's region img dir. Local check only."""
    dirs: list[Path] = []
    if mirror is not None:
        dirs += [Path(mirror.staging), Path(mirror.public_dir)]
    if repo_root is not None and region:
        dirs.append(Path(repo_root) / region / "img")

    def ok(u: str) -> bool:
        if not u or "github.io" not in u or "/img/" not in u:
            return True  # not a mirrored file of ours
        name = u.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if any((d / name).is_file() for d in dirs):
            return True
        m = re.search(r"kharkiv-news-feed/(.*/img)/([^/?#]+)", u)
        return bool(m and repo_root is not None and (Path(repo_root) / m.group(1) / m.group(2)).is_file())

    dropped = 0
    for row in rows:
        if not (isinstance(row, dict) and row.get("synthetic")):
            continue
        body = row.get("content_html") or ""

        def repl(mm: re.Match) -> str:
            nonlocal dropped
            src = re.search(r"\bsrc=[\"']([^\"']+)[\"']", mm.group(0))
            if src and not ok(html.unescape(src.group(1))):
                dropped += 1
                return ""
            return mm.group(0)

        new_body = re.sub(r"<img\b[^>]*>", repl, body)
        new_body = re.sub(r"<(p|figure|div)>\s*</\1>", "", new_body)
        if new_body != body:
            row["content_html"] = new_body
        lead = row.get("lead_image") or ""
        try:
            imgs = [u for u in json.loads(row.get("images_json") or "[]") if isinstance(u, str)]
        except Exception:
            imgs = []
        keep = [u for u in imgs if ok(u)]
        if lead and not ok(lead):
            dropped += 1
            body_imgs = [html.unescape(u) for u in re.findall(r"<img\b[^>]*\bsrc=[\"']([^\"']+)", new_body)]
            lead = keep[0] if keep else (body_imgs[0] if body_imgs else "")
            if lead and lead not in keep:
                keep = [lead] + keep
            row["lead_image"] = lead
        if keep != imgs:
            row["images_json"] = json.dumps(keep)
            if isinstance(row.get("images"), list):
                row["images"] = keep
    if dropped:
        log.warning("wave/chronicle images: %d missing image reference(s) dropped", dropped)
    return dropped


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
    waves = split_waves(collapse_retellings(dedupe_reports(pool), family))
    front = summaries_for(family, region, waves, now, conn, cfg, repo_root)
    if front:
        stats["wave_summaries"] = len(front)
    if region in CHRONICLE_FEEDS:
        ch = _frozen_chronicle(region, now, repo_root)
        if ch is None:
            win = _chron_window(now)
            news_pool = None
            if win is not None:
                try:
                    news_pool = load_local(conn, win[1])  # the whole chronicle day (00:00 Kyiv), not only the last 16 h
                except Exception as exc:
                    log.warning("chronicle: day pool unavailable (%s)", type(exc).__name__)
            _adopt_existing_chronicle(conn, region, family, now, cfg, repo_root)
            ch = chronicle_item(region, family, local + peer, now, cfg, conn, news_pool=news_pool)
        if ch:
            front.append(ch)
            stats["chronicle_item"] = 1
    return front + out, stats


# ------------------------------------------------------------------ chronicle source labels (nominative) + quoted officials
_GEN_ADJ = [("цької", "цька"), ("ської", "ська"), ("зької", "зька"), ("цького", "цький"), ("ського", "ський"),
            ("зького", "зький")]
_GEN_NOUN = {"голови": "голова", "начальника": "начальник", "начальниці": "начальниця", "мера": "мер", "секретаря": "секретар",
             "очільника": "очільник", "очільниці": "очільниця", "заступника": "заступник", "керівника": "керівник",
             "речника": "речник", "речниці": "речниця", "міністра": "міністр", "прокурора": "прокурор", "голови": "голова"}


def _nom_adj(w: str) -> str:
    lw = w.lower()
    for g, n in _GEN_ADJ:
        if lw.endswith(g):
            return w[: len(w) - len(g)] + n
    return w


def _nom_first_name(w: str) -> str:
    if w in ("Ігоря",):
        return "Ігор"
    if w == "Петра":
        return "Петро"
    if w.endswith("а") and len(w) > 3 and not w.endswith(("ика", "лла", "ола")):
        return w[:-1]
    if re.search(r"ія$", w):
        return w[:-1] + "й"
    if re.search(r"(?:ола|дра|тра|сла|йла|ила|іла|ела)$", w) and w != "Микола":
        return w[:-1]
    if re.search(r"(?:ря|ля|ня)$", w):
        return w[:-1] + "ь"
    return w


def _nom_surname(w: str) -> str:
    if re.search(r"(?:ова|ева|єва|іна|ина|ська|цька|зька)$", w):
        return w[:-1]
    if re.search(r"енка$", w):
        return w[:-1] + "о"
    if re.search(r"(?:юка|ука|чука|ака|яка|ика|ка|ла|ша|ча|ха|ба|да|га|за|ма|на|ра|са|та|фа)$", w):
        return w[:-1]
    if w.endswith("ря"):
        return w[:-1]
    if re.search(r"[бвгджзклмнпрстфхцчшщ]я$", w):
        return w[:-1] + "ь"
    if re.search(r"ого$", w):
        return w[:-3] + "ий"
    return w


def nominative_label(src: str) -> str:
    """Source label in the nominative case («міського голови Нікополя Олександра Саюка» ->
    «міський голова Нікополя Олександр Саюк»)."""
    if (src or "").startswith("в.о. "):
        return src  # «в.о. міського голови …» governs the genitive
    s0 = (src or "").strip()
    # «начальник <institution in genitive> Name» keeps the genitive institution
    s = s0 if re.match(r"^(?:начальник|начальниця|заступник|керівник)\w*\s", s0, re.I) else _nominative_src(s0)
    s = re.sub(r"^(?:повідомляє|повідомив|повідомила|за даними)\s+", "", s)
    if not s:
        return s
    m = re.match(r"^(.+?(?:ої|ого))\s+(міська\s+рада|селищна\s+рада|сільська\s+рада|районна\s+рада|ОВА|РВА|МВА|СВА)$", s, re.I)
    if m:
        s = _nom_adj(m.group(1)) + " " + m.group(2)
    s = re.sub(r"^(\S+?)ої\s+ОВА$", r"а ОВА", s)
    words = s.split()
    role_at = None
    for k, w in enumerate(words):
        if w.lower() in _GEN_NOUN:
            role_at = k
            break
    if role_at is not None:
        for k in range(role_at):
            words[k] = _nom_adj(words[k])
        words[role_at] = _GEN_NOUN[words[role_at].lower()]
        tail = words[role_at + 1:]
        caps = [k for k, w in enumerate(tail) if w[:1].isupper()]
        if len(caps) >= 2:
            a, b = caps[-2], caps[-1]
            if b == a + 1:
                tail[a] = _nom_first_name(tail[a])
                tail[b] = _nom_surname(tail[b])
        words[role_at + 1:] = tail
    res = " ".join(words)
    if s0[:1].isupper():
        res = res[:1].upper() + res[1:]
    return res


_QUOTED_ROLE = (r"(?:начальник|начальниця|начальника|голова|голови|очільник|очільниця|секретар|секретаря|міський\s+голова|"
                r"міського\s+голови|селищний\s+голова|заступник\s+начальника)")
_QUOTED_OFFICIAL_RE = re.compile(
    r"(?:повідомив|повідомила|повідомили|розповів|розповіла|зазначив|зазначила|за\s+словами|за\s+даними|як\s+зазначив|як\s+повідомив|"
    r"посилаючись\s+на|з\s+посиланням\s+на)\s+"
    r"(" + _QUOTED_ROLE + r"\s+(?:правління\s+)?(?:[«\"][^«»\"]{2,40}[»\"]\s+)?(?:[А-ЯІЇЄҐ][\w'’-]+(?:\s+[\w'’«»\"-]+){0,4}?\s+)?"
    r"[А-ЯІЇЄҐ][а-яіїєґ'’-]+\s+[А-ЯІЇЄҐ][а-яіїєґ'’-]+)", re.U)


def _quoted_official(r: dict) -> str:
    """Official named as the source inside a media report («про це повідомив голова … Олександр …»)."""
    for m in [r] + list(r.get("_members", [])):
        blob = " ".join(((m.get("title") or "") + ". " + (m.get("content_text") or "")).split())
        mm = _QUOTED_OFFICIAL_RE.search(blob)
        if mm:
            lab = (mm.group(1) or "").strip(" ,.")
            lab = re.sub(r"\s+(?:передає|у|в)$", "", lab)
            if not media_mention(lab):
                return nominative_label(lab)
    return ""


# ------------------------------------------------------------------ AI chronicle article (gpt-6.1-terra)
CHRONICLE_MIN_ATTACKS = 2  # fewer genuine same-day attacks -> no thin «хроніка дня» stub
CHRONICLE_AI_MIN, CHRONICLE_AI_MAX = 1500, 3500
_CHRON_AI_MEM: dict[str, str | None] = {}
_CHRON_AI_FC_REJECTED: dict[tuple[str, str], bool] = {}  # (region, day) -> AI chronicle rejected twice by fact-check
_DAILY_FC_REJECT: dict[tuple[str, str], dict] = {}
_CHRON_CITY = {"kharkiv": ("Харкові", "Харківщини"), "odesa": ("Одесі", "Одещини"), "dnipro": ("Дніпрі", "Дніпропетровщини")}


def _chron_group(c: dict, family: str) -> str:
    if c.get("district"):
        return f"{c['district']} район"
    line = c.get("line") or ""
    m = re.search(r"([А-ЯІЇЄҐ][\w'’-]+(?:ської|цької|зької))\s+(?:міської\s+|селищної\s+)?(?:територіальної\s+)?громад", line)
    if m:
        return m.group(0)
    caps = [w for w in re.findall(r"[А-ЯІЇЄҐ][а-яіїєґ'’-]+(?:-[А-ЯІЇЄҐ][а-яіїєґ'’-]+)?", line)
            if not re.search(r"^(?:Російськ|Ворож|Унаслідок|Внаслідок|Сьогодні|Близько|Орієнтовно|Ще|Також|Починаючи|Honda|Уранці)$", w)]
    return caps[0] if caps else "область"


def _chron_ai_facts(cs: list[dict], family: str) -> tuple[str, list[str]]:
    if family in ("kharkiv", "odesa", "dnipro") and any(c.get("_facts") for c in cs or []):
        text = _atk.writer_facts(cs, family)
        return text, text.split("\n")
    lines = []
    for c in cs:
        t = c["dt"].astimezone(KYIV).strftime("%H:%M")
        line = _chron_fallback_sentence(c["line"])
        longer = _chron_line(c["rep"], two=True)
        if longer and len(longer) > len(c["line"]):
            line = line + " | " + _chron_fallback_sentence(longer)
        src = c.get("src") or ""
        if src and _MEDIA_NAMES_RE.search(src):
            src = ""
        rep = c.get("rep") or {}
        extra = " ".join(((m.get("content_text") or "")[:600]) for m in [rep] + list(rep.get("_members", []))[:3])
        extra = strip_media_attribution(" ".join(extra.split()))[:700]
        lines.append(f"- {t} | місце/група: {_chron_group(c, family)} | {strip_media_attribution(line)}"
                     + (f" | джерело: {src}" if src else " | джерело: офіційне не названо")
                     + (f"\n  деталі: {extra}" if extra else ""))
    return "\n".join(lines), lines


def _chron_totals_text(pool: list[dict], d0: datetime, start: datetime, family: str, cs: list[dict]) -> tuple[str, dict]:
    tot = chronicle_totals(pool, d0, start, family)
    line = _chron_day_total(pool, d0, start, family)
    return line, tot


def chronicle_ai_postcheck(body: str, source: str, totals_line: str, tot: dict, n_events: int) -> list[str]:
    text = _plain(body).strip()
    problems = []
    paras = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    n = len(text)
    min_len = CHRONICLE_AI_MIN if n_events >= 6 else (800 if n_events >= 3 else 450)
    if not (min_len <= n <= CHRONICLE_AI_MAX + 300):
        problems.append(f"length {n}")
    src_nums = _numbers(source)
    bad = sorted(x for x in _numbers(text) if x not in src_nums and (x.lstrip("0") or "0") not in src_nums)
    if bad:
        problems.append("numbers not in input: " + ", ".join(bad))
    # clock times must come from the input
    src_times = set(re.findall(r"\b\d{1,2}[:.]\d{2}\b", source))
    src_hm = {(int(a), int(b)) for a, b in (re.split(r"[:.]", t) for t in src_times)}
    for m in re.finditer(r"\b(?:о|об|близько|орієнтовно\s+о|приблизно\s+о)\s+(\d{1,2})[:.](\d{2})\b", text):
        if (int(m.group(1)), int(m.group(2))) not in src_hm:
            problems.append("invented time: " + m.group(0))
    for m in re.finditer(r"\b\d{1,2}:\d{2}\b", text):
        a, b_ = m.group(0).split(":")
        if (int(a), int(b_)) not in src_hm:
            problems.append("invented time: " + m.group(0))
    # the lead and closing «Підсумок дня» summarize the day by design: compare detail paragraphs only
    body_paras = paras[:-1] if paras and paras[-1].startswith("Підсумок дня") else paras
    detail_paras = body_paras[1:] if len(body_paras) > 2 else body_paras
    sents = [x for p in detail_paras for x in _sentences(p)]
    for i, a in enumerate(sents):
        for b2 in sents[i + 1:]:
            if len(a) > 30 and (_norm(a) == _norm(b2) or _tok_overlap(a, b2) >= 0.85):
                problems.append("repeated sentence: " + a[:60])
                break
    if re.search(r"[<>]|\*\*|^#", text):
        problems.append("markup")
    mm = media_mention(text)
    if mm:
        problems.append("media name: " + mm)
    if re.search(r"підготувала|передає\s+«", text, re.I):
        problems.append("sign-off")
    if not paras or not paras[-1].startswith("Підсумок дня"):
        problems.append("no closing Підсумок дня")
    if len(paras) < 3:
        problems.append("too few paragraphs")
    # lead and closing must carry the official totals
    inj, dead = tot.get("inj"), tot.get("dead")
    if inj is None and dead is None:
        m = re.search(r"(\d+)\s+люд", totals_line or "")
    lead = paras[0] if paras else ""
    tail = paras[-1] if paras else ""
    for label, val in (("injured", inj), ("dead", dead)):
        if val:
            for where, p in (("lead", lead), ("summary", tail)):
                nums = {int(x) for x in re.findall(r"\d+", p)}
                words = p.lower()
                word_ok = {1: "одн", 2: "дво", 3: "тро", 4: "четвер"}.get(val)
                if val not in nums and not (word_ok and word_ok in words):
                    problems.append(f"{where} missing {label} {val}")
    if tot.get("child", 0) >= 2:
        cw = {2: "дво", 3: "тро", 4: "четвер"}.get(tot["child"], str(tot["child"]))
        if cw not in lead.lower():
            problems.append("lead missing children count")
    return problems


def _chron_ai_call(prompt: str) -> str | None:
    import os
    import urllib.request

    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        return None
    payload = json.dumps({"model": LLM_MODEL, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=payload, method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
    except Exception as exc:
        _note_ai_exception(exc)
        raise
    return (data["choices"][0]["message"]["content"] or "").strip()


@_svc.scoped
def build_chronicle_article(region: str, family: str, day, cs: list[dict], pool: list[dict], d0: datetime,
                            start: datetime, template_text: str, conn=None) -> str | None:
    """AI news article for the daily chronicle, or None (caller keeps the line-list template)."""
    import os

    if os.environ.get("CHRONICLE_AI", "1") == "0":
        return None
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("CHRONICLE_AI_TEST"):
        return None
    _CHRON_AI_FC_REJECTED.pop((region, day.isoformat()), None)
    totals_line, tot = _chron_totals_text(pool, d0, start, family, cs)
    facts, _ = _chron_ai_facts(cs, family)
    updates = chronicle_later_updates(cs, [], pool, day)
    updates_txt = chronicle_updates_text(updates)
    total_unsafe = casualty_total_unsafe(cs, pool, day, updates) or not totals_line
    if total_unsafe:
        totals_line = ""
        tot = dict(tot or {})
        tot["inj"] = None
        tot["dead"] = None
    source = facts + " " + template_text + " " + totals_line + " " + " ".join(
        (c.get("src") or "") for c in cs) + (" " + updates_txt if updates_txt else "")
    strict = fact_check_active()
    # keyed ONLY by (region, day): the chronicle is frozen for the evening once generated
    base_key = ("fc1-" if strict else "") + "chronicle-ai:" + region + ":" + day.isoformat()
    key = _svc.cache_key(base_key, cs, [])
    service_context = _svc.context_text(cs, [])
    if service_context:
        source += " " + service_context
    if key in _CHRON_AI_MEM:
        return _CHRON_AI_MEM[key]
    cached = _cache_get(conn, key)
    if not (cached and cached[1]) and key == base_key:
        legacy = _cache_latest_prefix(conn, ("fc1-" if strict else "") + "chronicle-ai:" + region + ":" + day.isoformat() + ":")
        if legacy and legacy[1]:
            cached = ("chronicle-ai", legacy[1])
            _cache_put(conn, key, "chronicle-ai", legacy[1])
    if cached and cached[1]:
        _CHRON_AI_MEM[key] = cached[1]
        return cached[1]
    if not os.environ.get("OPENAI_API_KEY"):
        log.warning("chronicle AI: OPENAI_API_KEY is not set; using line-list template")
        return None
    city, obl = _CHRON_CITY.get(family, ("місті", "області"))
    scope = ""
    if tot.get("inj"):
        scope = f"у {city}" if tot.get("scope") == "city" else (f"на {obl}" if tot.get("scope") == "oblast" else "")
    child = tot.get("child") or 0
    totals_desc = totals_line or "офіційних підсумкових цифр немає"
    prompt_base = (
        "Ти редактор новин. Напиши українською мовою цілісну новину-хроніку обстрілів за день "
        f"({day.day} {MONTHS_GEN[day.month - 1]}, з 00:00 до 20:00) лише з наведених фактів.\n"
        "Структура:\n"
        "1. Перший абзац — лід: головний підсумок дня і офіційні цифри загиблих і поранених ТОЧНО як у блоці «ПІДСУМОК», "
        "із зазначенням, хто їх повідомив, якщо джерело вказане.\n"
        "2. Далі — абзаци по одному удару / події (сусідні за часом удари по одному місцю можна об'єднати в один абзац), "
        "у хронологічному порядку. Редакційна система потім сама розставить блоки: спочатку удари по місту, потім головна "
        "подія в області окремим підзаголовком, потім решта області та наслідки; всередині блоку — за часом. Пиши коротко й "
        "змістовно: абзаци по 1–3 речення, усі конкретні цифри постраждалих, місця й пошкодження, без води і повторів. "
        "Час подавай природно "
        "(«о 08:31», «близько 14:30»), лише той, що є у фактах. Кожну подію, де вказано офіційне джерело, атрибутуй "
        "за посадою та ім'ям у правильному відмінку («повідомив міський голова …», «за даними начальника ОВА …», «повідомила поліція …»). "
        "Якщо джерело «офіційне не названо», подавай факт без атрибуції.\n"
        + ("3. Не додавай абзац «Підсумок дня:» із загальними цифрами загиблих і поранених: наявні цифри стосуються попередньої доби, ночі або окремих ударів, а не підсумку цього дня.\n"
           if total_unsafe else
           "3. Останній абзац починається словами «Підсумок дня:» і повторює ті самі офіційні підсумкові цифри, що й лід.\n")
        + "Якщо офіційне уточнення відносить удар до попереднього дня (наприклад, «26 грудня орієнтовно о 22:10»), вкажи цю справжню дату й час; якщо дату підтвердити не можна, не подавай удар як подію цього дня.\n"
        "Вимоги:\n"
        "- Пиши лише про атаки/обстріли та їхні наслідки з переліку подій. Не додавай попереджень про рух дронів, заяв про загальну ситуацію.\n"
        "- Ранні проміжні цифри постраждалих (наприклад «відомо про 6 постраждалих») можна згадати лише як проміжні; підсумковими є цифри з блоку «ПІДСУМОК».\n"
        "- Нічого не вигадуй: жодних нових чисел, часу, місць, імен чи наслідків.\n"
        "- Якщо джерело не вказує, коли саме стався удар (наприклад, пише лише про наслідки удару по ліцею "
        f"чи об’єкту), НЕ стверджуй, що удар стався {day.day} {MONTHS_GEN[day.month - 1]}: пиши «{day.day} {MONTHS_GEN[day.month - 1]} повідомили про удар…», "
        "«стало відомо про атаку…», «повідомлялося про удар…». Час публікації повідомлення — не час удару.\n"
        "- Ніколи не пиши порожніх фраз на кшталт «наслідки уточнювали», «наслідки уточнюються», "
        "«інформація уточнюється». Якщо джерело називає конкретні пошкодження — назви їх; якщо ні — просто опиши сам удар.\n"
        "- Якщо підсумкові цифри загиблих і поранених взяті з повідомлень про окремі удари, а не із загального підсумку ОВА по області, "
        "не називай їх «офіційним підсумком дня»: пиши точно, звідки вони, наприклад «унаслідок удару по … загинула одна людина, одна людина дістала поранення» "
        "або «за наявними повідомленнями за день…». Ніколи не пиши, що повідомлень про постраждалих не надходило, якщо в подіях є загиблі чи поранені.\n"
        "- НЕ називай жодних медіа, видань, сайтів чи телеканалів. Без підпису редакції, без markdown, без заголовка.\n"
        f"- Обсяг: від {CHRONICLE_AI_MIN if len(cs) >= 6 else 800} до {CHRONICLE_AI_MAX} символів.\n"
        "Поверни лише абзаци, розділені порожнім рядком.\n\n"
        + (_atk.WRITER_RULES if family in ("kharkiv", "odesa", "dnipro") else "") +
        f"ПІДСУМОК (офіційні підсумкові цифри): {totals_desc}"
        + (f" ({'постраждалих' if ('постражда' in (tot.get('inj_sen') or '').lower() and not re.search(r'\b\d+\s+поранен|поранен\w*\s+\d+', (tot.get('inj_sen') or '').lower())) else 'поранених'} — {tot['inj']}{', ' + scope if scope else ''}{'; серед них дітей: ' + str(child) if child else ''})" if tot.get("inj") else "")
        + (f" (загиблих — {tot['dead']})" if tot.get("dead") else "")
        + (f"; підсумок повідомили: поранені — {tot.get('inj_src') or '—'}, загиблі — {tot.get('dead_src') or '—'}" if (tot.get("inj") or tot.get("dead")) else "")
        + "\n\nПОДІЇ (час публікації | місце | подія | джерело):\n" + facts
        + (f"\n\nОФІЦІЙНІ УТОЧНЕННЯ (пізніші повідомлення про ті самі події):\n{updates_txt}" if updates_txt else "")
    )
    if service_context:
        prompt_base += "\n\n" + service_context
    result = None
    feedback = ""
    for attempt in range(3):
        try:
            out = _chron_ai_call(prompt_base + feedback)
        except Exception as exc:
            log.warning("chronicle AI: LLM unavailable (%s)", type(exc).__name__)
            break
        if not out:
            break
        paras = [x.strip() for x in out.split("\n") if x.strip()]
        paras = [re.sub(r"^#+\s*", "", p).replace("**", "") for p in paras]
        body = "\n".join(f"<p>{html.escape(p, quote=False)}</p>" for p in paras)
        if attempt == 2 and media_mention(_plain(body)):
            body = _strip_media_body(body)
        problems = chronicle_ai_postcheck(body, source, totals_line, tot, len(cs))
        problems += _svc.body_problems("", body)
        if total_unsafe:
            problems = [x for x in problems if x != "no closing Підсумок дня"]
        if not problems:
            result = strip_casualty_total(body) if total_unsafe else body
            break
        log.warning("chronicle AI: attempt %d rejected (%s)", attempt + 1, "; ".join(problems)[:300])
        feedback = "\n\nПопередня спроба мала такі недоліки, виправ їх: " + "; ".join(problems)[:500]
    if result and strict:
        title = f"Обстріли {CHRONICLE_REGION.get(region, '')} {day.day} {MONTHS_GEN[day.month - 1]}: хроніка дня"
        srcs = _chronicle_fact_sources(cs, pool)
        ok, issues = run_fact_check("chronicle", title, result, srcs)
        if not ok:
            log.warning("chronicle AI: fact-check rejected (%s); regenerating once", "; ".join(issues)[:300])
            fixed = None
            try:
                out = _chron_ai_call(prompt_base + "\n\nФАКТЧЕКІНГ ВІДХИЛИВ ПОПЕРЕДНІЙ ВАРІАНТ. Виправ ці проблеми "
                                     "і пиши лише те, що прямо є у подіях та джерелах, із точною прив'язкою жертв "
                                     "до місця: " + ("; ".join(issues) or "fact-check rejected")[:800])
            except Exception as exc:
                log.warning("chronicle AI: LLM unavailable on fact-check retry (%s)", type(exc).__name__)
                out = None
            if out:
                paras = [x.strip() for x in out.split("\n") if x.strip()]
                paras = [re.sub(r"^#+\s*", "", p_).replace("**", "") for p_ in paras]
                body2 = "\n".join(f"<p>{html.escape(p_, quote=False)}</p>" for p_ in paras)
                if not (chronicle_ai_postcheck(body2, source, totals_line, tot, len(cs)) + _svc.body_problems("", body2)):
                    ok2, issues2 = run_fact_check("chronicle", title, body2, srcs)
                    if ok2:
                        fixed = body2
                    else:
                        issues = issues2
            if fixed is None:
                log.warning("chronicle AI: still failed fact-check (%s); using the line-list template",
                            "; ".join(issues)[:300])
                _CHRON_AI_FC_REJECTED[(region, day.isoformat())] = True
            result = fixed
    _CHRON_AI_MEM[key] = result
    if result:
        _cache_put(conn, key, "chronicle-ai", result)
    return result


def _fact_source_items(cs: list[dict], pool: list[dict], news: list[dict] | None = None, day=None) -> list[dict]:
    """Order raw source posts so every included item, merged follow-up, and same-day attack/casualty post
    fits inside the fact-checker window before older (previous-day) pool entries."""
    items: list[dict] = []
    seen: set[int] = set()
    def _add(d):
        if d is not None and id(d) not in seen:
            seen.add(id(d))
            items.append(d)
    for d in (news or []):
        _add(d)
    for c in (cs or []):
        rep = c.get("rep")
        _add(rep)
        for m in (c.get("merged_reps") or []):
            _add(m)
        if rep:
            for m in (rep.get("_members") or []):
                _add(m)
    if day is None:
        for x in items:
            dt_ = _item_dt(x)
            if dt_ is not None:
                day = dt_.astimezone(KYIV).date()
                break
    same_day_hi, same_day_lo, other_day = [], [], []
    for d in (pool or []):
        if id(d) in seen:
            continue
        dt_ = _item_dt(d)
        is_same = (day is None) or (dt_ is not None and dt_.astimezone(KYIV).date() == day)
        if is_same:
            blob = ((d.get("title") or "") + " " + (d.get("content_text") or "")[:300]).lower()
            if re.search(r"постражда|поранен|загин|удар|обстріл|атак|бпла|дрон|ракет(?!к)|каб|влучан", blob):
                same_day_hi.append(d)
            else:
                same_day_lo.append(d)
        else:
            other_day.append(d)
    # newest same-day attack/casualty updates first (they carry updated totals and follow-ups)
    same_day_hi.reverse()
    for bucket in (same_day_hi, same_day_lo, other_day):
        for d in bucket:
            _add(d)
    return items


def _chronicle_fact_sources(cs: list[dict], pool: list[dict]) -> str:
    _svc.register(cs, [])
    return _source_posts_text(_fact_source_items(cs, pool), limit=80)


# ------------------------------------------------------------------ 17.12.2026: «Головне за день» — attacks + other top local news
# User decision 17.12 (t475/t476): the 20:00 chronicle becomes the day's summary for the region: block 1 = same-day
# attacks (the a40b3029 cleanup is unchanged), block 2 = 3-5 other important same-day local events from the region's
# already-filtered primary pool. No attacks -> a news-only digest when >= 3 genuine local events exist, else nothing.
# Title (t47x): «Головне за день у Харкові 17 грудня: <коротко про зміст>». Everything emitted passes the strict
# fail-closed AI fact-check (kind "daily") against the raw posts of ALL included items.
DAILY_NEWS_MIN, DAILY_NEWS_MAX = 3, 5
# Quiet days (20.12.2026 Odesa Sunday: 1 attack + 2 local events -> nothing at 20:00): the 20:00 digest is still
# published when at least DAILY_NEWS_QUIET_MIN genuine events (a lone attack counts as one event) are available.
DAILY_NEWS_QUIET_MIN = 2
DAILY_TITLE_PREFIX = {"kharkiv": "Головне за день у Харкові", "dnipro": "Головне за день у Дніпрі",
                      "odesa": "Головне за день в Одесі"}
DAILY_OTHER_HEADER = "Інші головні події дня"
DAILY_TITLE_MIN, DAILY_TITLE_MAX = 60, 140

_DAILY_FLUFF_RE = re.compile(
    r"вітаю|вітаємо|привіта|з\s+днем\s|ювіле|фестивал|конкурс|виставк|турнір|чемпіонат|спортсмен|гімнаст|срібл|бронз|медал"
    r"|нагород|подяк|\bти\s+як\b|психолог|ментальн|донор|здач\w*\s+крові|благодійн|збір\s+коштів|зібрал\w*\s+(?:кошти|понад)"
    r"|\bпогод[аиі]\b|прогноз\w*\s+погод|ожеледиц|снігопад|синоптик|норовірус|інфекці|гаряч\w+\s+лін|\b1528\b|ваканс|шукаєте\s+роботу|запрошуємо"
    r"|долучайтес|нагадуван|нагадуємо|інформуємо\s+про|опитуван|обираємо|голосуйте|профорієнтац|перевірили\s+зір"
    r"|як\s+уникнути|правила\s+безпеки|пожежна\s+безпека\s+під\s+час|графік\w*\s+(?:погодинн|відключен|стабілізац)"
    r"|погодинн\w*\s+відключен|\bгпв\b|черг\w*\s+відключен|зоопарк|концерт|екскурс|майстер-клас|тренінг|семінар"
    r"|координаційн\w+\s+нарад|робоч\w+\s+нарад|форум|відзначил|вшанув|пам['’]ят|теплих\s+речей|впорядковув|кладовищ"
    r"|креативн|молодіжн|школ\w+\s+мистецтв|хоров|оркестр|митець|художник|книг|бібліотек|музе[йюя]|карпатськ\w+\s+змін"
    r"|ветеранськ\w+\s+лін|рекрут|контракт\w*\s+(?:з|на)\s+(?:сил|зсу)|вступай|служб\w+\s+за\s+контрактом|про\s+довбо"
    r"|вчасн\w*\s+оплат\w*\s+рахунк|оплачуйте\s+рахунк|технічн\w*\s+робіт\s+(?:на\s+сайт|для\s+посилення\s+стійкості\s+сайту)",
    re.I)
_DAILY_CATS = [
    ("crime", 3, re.compile(
        r"підозр|засуджен|вирок|ув['’]язненн|затрима|викри(?:л|ли|ла|то|в)|обвинувальн|лав\w*\s+підсудних|судитим|арешт"
        r"|шахра|хабар|розбі[йю]|розкрада|ухилен\w+\s+від\s+сплати|наркот|\bpvp\b|(?<!\w)теракт|«крот|кріт\b|підпал|вимага", re.I)),
    ("outage", 3, re.compile(r"аварійн\w*\s+відключ", re.I)),
    ("utility", 3, re.compile(
        r"водопостачан|газопостачан|електропостачан|теплопостачан|опаленн|без\s+(?:світла|води|газу|тепла)"
        r"|відключенн\w*\s+(?:води|газу|тепла|світла|електро)|аварійн\w+[\s-]+(?:ремонтн\w+\s+)?(?:робіт|роботи|відключ|ремонт)"
        r"|відсутн\w+\s+(?:водопостач|електроенерг|газ)|обмежуват\w*\s+наданн\w+\s+послуг|водоканал|каналізац|знеструм", re.I)),
    ("emergency", 3, re.compile(
        r"пожеж|загоран|\bдтп\b|автопригод|зіткнен|перекинул|наїха|наїзд|потонул|потонув|отруєн|вибух\w*\s+газу|обвал", re.I)),
    ("transport", 2, re.compile(
        r"маршрут|громадськ\w+\s+транспорт|тролейбус|трамва|автобус|метро|проїзд|рух\s+транспорт|перекрит", re.I)),
    ("municipal", 2, re.compile(
        r"ухвалил|ухвалено|рішенн\w*\s+(?:виконком|сесі|міськ|облас|щодо)|виконком|сесі\w*\s+(?:міськ|облас|ради)|депутат"
        r"|бюджет|компенсац|ваучер|запроваджу|тариф|безкоштовн", re.I)),
    ("pow", 2, re.compile(r"повернул\w*\s+(?:з|із)\s+(?:російського\s+)?полону|обмін\w*\s+полонен", re.I)),
    ("infra", 1, re.compile(r"відновлен|ремонт|будівництв|реконструкц|укритт", re.I)),
    ("civic", 2, re.compile(r"перейменуван|вулиц\w*\s+на\s+честь|на\s+честь\s+(?:корпус|бригад|захисник)", re.I)),
    ("liberation", 3, re.compile(
        r"(?:сили\s+оборони|зсу|deep\s*state).{0,40}звільнил|звільнил\w*\s+(?:\w+\s+){0,3}(?:сел|населен\w*\s+пункт)", re.I)),
]
_DAILY_CAT_PHRASE = {
    "crime": "кримінальні справи", "utility": "комунальні аварії",
    "emergency": "надзвичайні події", "transport": "зміни в роботі транспорту",
    "municipal": "рішення місцевої влади", "pow": "повернення полонених", "infra": "відновлювальні роботи",
}
_KABINET_RE = re.compile(r"кабінет\w*", re.I)
_DAILY_PROCEDURAL_RE = re.compile(r"підозр|засуджен|вирок|затрима|судитим|лав\w*\s+підсудних|обвинувальн|арешт", re.I)
_DAILY_PAST_WORDS_RE = re.compile(r"\bвчора\b|напередодні|минулого\s+тижня|минулої\s+доби", re.I)


def _chron_window(now: datetime):
    """(day, d0, start) of the chronicle visible at 'now', or None outside 20:00..02:00 Kyiv."""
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
    return day, datetime(day.year, day.month, day.day, 0, 0, tzinfo=KYIV), start


def _daily_past_date(text: str, day) -> bool:
    """The text dates its event to an earlier calendar day («28 березня», «15 грудня», «вчора»)."""
    if _DAILY_PAST_WORDS_RE.search(text or ""):
        return True
    months = "|".join(MONTHS_GEN)
    for m in re.finditer(r"\b(\d{1,2})\s+(" + months + r")\b", text or "", re.I):
        dnum, mon = int(m.group(1)), MONTHS_GEN.index(m.group(2).lower()) + 1
        if (mon, dnum) < (day.month, day.day) and day.month - mon <= 9:
            return True  # earlier this year («28 березня», «15 грудня» in December)
        if mon - day.month >= 3:
            return True  # «28 грудня» mentioned in January = previous year
    for m in re.finditer(r"\b(\d{1,2})\.(\d{1,2})\.(20\d\d)\b", text or ""):
        try:
            dd = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1))).date()
        except ValueError:
            continue
        if dd < day:
            return True
    return False


_MORNING_SUMMARY_RE = re.compile(
    r"протягом\s+минулої\s+доби|за\s+минулу\s+добу|минулої\s+доби", re.I)
_MORNING_STRIKE_RE = re.compile(r"удар|обстріл|атак", re.I)
_MORNING_CAS_RE = re.compile(r"постраждал|поранен|загин", re.I)


# Routine service notices that survive only as duplicates are not events of the day.
_ROUTINE_DUP_RE = re.compile(
    r"робот\w*\s+(?:електро|громадського\s+)?транспорт|графік\w*\s+робот|як\s+працюватим|розклад\s+руху",
    re.I,
)


def _morning_attack_summary(d: dict) -> bool:
    """Official morning summary of the previous day's strikes with casualties, published today.
    It is the day's first attack news, not a stale recap."""
    title = " ".join((d.get("title") or "").split())
    text = d.get("content_text") or ""
    dt = _item_dt(d)
    if dt is None or dt.astimezone(KYIV).hour >= 12:
        return False
    if not _MORNING_SUMMARY_RE.search(title):
        return False
    blob = title + " " + text[:700]
    if not (_MORNING_STRIKE_RE.search(blob) and _MORNING_CAS_RE.search(blob)):
        return False
    if re.search(r"підсумк\w*\s+(?:року|тижня|місяця)|за\s+рік", title, re.I):
        return False
    return True


def daily_news_reason(d: dict, day=None, region: str = "") -> str:
    """Why a local primary item must not enter «Інші головні події дня» ('' = may enter)."""
    title = " ".join((d.get("title") or "").split())
    text = d.get("content_text") or ""
    st = (d.get("extraction_status") or "ok").lower()
    # A same-day copy marked duplicate is often the only surviving text: the "original"
    # can be an older article with the same headline (19.12 / 24.12 emergency outages)
    # or a peer post from the previous day. Keep the copy when it has real text.
    dup_copy = st.startswith("duplicate") and len(text) >= 250 and not _ROUTINE_DUP_RE.search(title)
    if (st != "ok" and not dup_copy) or ((d.get("skip_reason") or "") and not dup_copy):
        return "not published"
    sents = _sentences(text)
    head = title + " " + " ".join(sents[:2])
    lead1 = _KABINET_RE.sub(" ", title + " " + " ".join(sents[:1]))  # «кабінет» is not a КАБ
    morning = _morning_attack_summary(d)
    if _ATTACK_RE.search(lead1) and not morning:
        return "attack"
    m = _DAILY_FLUFF_RE.search(title)
    if not m and _daily_categories(title)[1] < 3:
        m = _DAILY_FLUFF_RE.search(" ".join(sents[:1]))
    if m:
        return "fluff: " + m.group(0)
    # earlier events are stale, except a crime whose news today is the arrest / suspicion / verdict
    if day is not None and _daily_past_date(head, day) and not _DAILY_PROCEDURAL_RE.search(title) and not morning:
        return "past date"
    fid = _chron_feed(d)
    fam = FAMILIES.get(region, "")
    own = _CHRON_REGION_WORDS.get(fam)
    if fid in ("tg-sbu", "tg-natpolice", "tg-dsns", "tg-pgo", "tg-mvs") and own:
        if not re.search(own, title + " " + text[:1500], re.I):
            return "national_non_local"
    try:
        from newsfeed.generic_topics import mental_health_psa_reason, national_non_local_reason

        if national_non_local_reason(title, text, region_id=region or None):
            return "national_non_local"
        if mental_health_psa_reason(title, text, region_id=region or None):
            return "mental_health_psa"
    except Exception:
        pass
    if morning:
        return ""
    if _daily_categories(head)[1] < 2:
        return "not important"
    return ""


def _daily_categories(text: str) -> tuple[list[str], int]:
    cats = [(name, w) for name, w, rx in _DAILY_CATS if rx.search(text or "")]
    return [c for c, _w in sorted(cats, key=lambda x: -x[1])], max([w for _c, w in cats] or [0])


def _daily_score(d: dict) -> float:
    head = (d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:2])
    cats, top = _daily_categories(head)
    return (top + 0.5 * max(0, len(cats) - 1) + (0.5 if _chron_is_official(d) else 0)
            + (0.3 if d.get("lead_image") else 0) + min(len(d.get("content_text") or ""), 1500) / 3000)


_DAILY_PLACE_RE = re.compile(
    r"(?:(?<![\w])(?:м|с|смт)\.\s*|(?<![\w])(?:місті|місто|селі|село|селищі|селищ[еа])\s+)"
    r"([А-ЯІЇЄҐ][\w'’ʼ-]+(?:\s+[А-ЯІЇЄҐ][\w'’ʼ-]+)?)"
    r"|([А-ЯІЇЄҐ][\w'’ʼ-]+(?:ської|цької|зької|ської))\s+(?:міської\s+|селищної\s+|сільської\s+)?(?:територіальної\s+)?громад")


def _daily_places(d: dict) -> set[str]:
    blob = (d.get("title") or "") + " " + (d.get("content_text") or "")[:1500]
    out = set()
    for m in _DAILY_PLACE_RE.finditer(blob):
        w = (m.group(1) or m.group(2) or "").split()[0] if (m.group(1) or m.group(2)) else ""
        if len(w) >= 4:
            out.add(w.lower()[:5])
    return out


def _daily_same_event(a: dict, b: dict) -> bool:
    # 29.12.2026: the Izium and Balakliia power-outage posts (short, similar wording) were merged as one event.
    pa, pb = _daily_places(a), _daily_places(b)
    if pa and pb and not (pa & pb):
        return False
    ta, tb = a.get("title") or "", b.get("title") or ""
    if _tok_overlap(ta, tb) >= 0.5 or _near_dup(ta, tb):
        return True
    la = " ".join(_sentences(a.get("content_text") or "")[:2])
    lb = " ".join(_sentences(b.get("content_text") or "")[:2])
    return bool(la and lb and _tok_overlap(la, lb) >= 0.45)


def select_daily_news(pool: list[dict], day, d0: datetime, start: datetime, attack_cs: list[dict] | None = None,
                      region: str = "", limit: int = DAILY_NEWS_MAX) -> list[dict]:
    """3-5 genuinely important same-day local events (00:00-20:00 Kyiv) for «Інші головні події дня»,
    in chronological order. Attack items, fluff/PSA/national/routine-ГПВ/old-date posts are excluded."""
    attack_cs = attack_cs or []
    used = set()
    att_lines = []
    for c in attack_cs:
        rep = c.get("rep") or {}
        att_lines.append(c.get("line") or "")
        for m in [rep] + list(rep.get("_members", []) or []):
            for k in (m.get("key"), _url(m)):
                if k:
                    used.add(k)
    cands = []
    for d in pool or []:
        if d.get("peer") or str(d.get("key") or "L").startswith("P:"):
            continue  # the region's own primary pool only
        dt = _item_dt(d)
        if dt is None or not (d0 <= dt.astimezone(KYIV) < start):
            continue
        if d.get("key") in used or (_url(d) and _url(d) in used):
            continue
        why = daily_news_reason(d, day, region)
        if why:
            log.debug("daily news skip %s: %s", (d.get("title") or "")[:60], why)
            continue
        head = (d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:1])
        if any(ln and _tok_overlap(head, ln) >= 0.45 for ln in att_lines):
            continue  # already covered in the attacks block
        cands.append(d)
    cands.sort(key=lambda d: -_daily_score(d))
    kept: list[dict] = []
    for d in cands:
        if any(_daily_same_event(d, k) for k in kept):
            continue
        kept.append(d)
    # diversity: at most 2 items of one category first, then fill up
    picked, per = [], {}
    for d in kept:
        cat = (_daily_categories((d.get("title") or "") + " " + (d.get("content_text") or "")[:300])[0] or ["other"])[0]
        if per.get(cat, 0) >= 2:
            continue
        per[cat] = per.get(cat, 0) + 1
        picked.append(d)
        if len(picked) >= limit:
            break
    fill_to = min(limit, DAILY_NEWS_MIN + 1)
    if len(picked) < fill_to:
        for d in kept:
            if len(picked) >= fill_to:
                break
            if d not in picked:
                picked.append(d)
    picked.sort(key=lambda d: _item_dt(d))
    return picked


def _daily_src_label(d: dict, family: str) -> str:
    src = _chron_src(d, family) or ""
    if src and _MEDIA_NAMES_RE.search(src):
        src = ""
    return nominative_label(src) if src else ""


def _daily_news_facts(news: list[dict], family: str) -> str:
    out = []
    for i, d in enumerate(news, 1):
        t = _item_dt(d).astimezone(KYIV).strftime("%H:%M")
        src = _daily_src_label(d, family)
        body = strip_media_attribution(" ".join((d.get("content_text") or "").split()))[:1100]
        out.append(f"{i}. час публікації {t} | джерело: {src or 'офіційне не названо'}\n"
                   f"   заголовок: {strip_media_attribution(' '.join((d.get('title') or '').split()))}\n   текст: {body}")
    return "\n".join(out)


DAILY_TITLE_LINE_MIN = 30  # a shorter meaningful headline still names the event (20.12: 45-char tram headline)
_DAILY_WEAK_TITLE_RE = re.compile(
    r"^(?:увага|шановн|дорог[іа]\b|вітаємо|вітаю|доброго|добрий|друзі|любі|нагадуємо|"
    r"повідомляємо|інформуємо|оновлено|важливо|терміново)", re.I)


def _daily_title_usable(title: str) -> bool:
    """The headline itself can serve as the event line: long enough, not a greeting / appeal / first person."""
    if len(title) < DAILY_TITLE_LINE_MIN or title.endswith("?") or _DAILY_WEAK_TITLE_RE.search(title):
        return False
    if re.search(r"^(?:через\s+\S+\s+\S+\s+)?(?:змушені|запроваджуємо|інформуємо|повідомляємо)\b|\b(?:змушені|запроваджуємо)\b",
                 title, re.I):
        return False
    letters = [ch for ch in title if ch.isalpha()]
    if letters and sum(ch.isupper() for ch in letters) > 0.7 * len(letters):
        return False
    return len(re.findall(r"\w+", title)) >= 4


def _daily_news_line(d: dict) -> str:
    service = _svc.get(d)
    if service:
        return _svc.render(service)
    title = " ".join((d.get("title") or "").split()).rstrip(".!")
    sents = [s for s in _sentences(d.get("content_text") or "") if 50 <= len(s) <= 320]
    first_person = re.search(r"^(?:через\s+\S+\s+\S+\s+)?(?:змушені|запроваджуємо|інформуємо|повідомляємо)\b|\b(?:змушені|запроваджуємо)\b", title, re.I)
    if len(title) >= 60 and not first_person and not title.endswith("?"):
        line = title
    elif _daily_title_usable(title):
        # 20.12.2026 Odesa: the 45-char headline «21 грудня зміниться рух трамваїв No 1 та No 7» was replaced by a
        # body sentence about substation repairs, so the digest headline promised trams that were missing from the text.
        line = title
        det = next((x for x in sents if not _near_dup(x, title) and _tok_overlap(x, title) < 0.6
                    and not _DAILY_WEAK_TITLE_RE.search(x)), "")
        if det and len(title) + len(det) + 2 <= 300:
            line = title + ". " + det
    else:
        line = sents[0] if sents else title
    line = strip_media_attribution(line) or line
    if len(line) > 300:
        line = line[:300].rsplit(" ", 1)[0] + "…"
    return line if line[-1:] in ".!?…" else line + "."


# ------------------------------------------------------------------ 21.12.2026: digest framing, varied openers, thematic sections
# User 21.12 (t601): the published 20:00 digest looked like two unrelated events glued with a comma. The feed title
# always carried the fixed rubric «Головне за день у <місті> <дата>: …», but it was the same boilerplate every evening,
# and the body was a flat list of paragraphs. Now: (1) the rubric opener rotates day by day (deterministic per date,
# never the same opener on two consecutive days, offset per region), always a clear daily-roundup framing;
# (2) the body gets thematic <h2> sections (Суди та правоохоронці / Комунальні питання / …) for quiet and mixed days.
DAILY_TITLE_MAX_HARD = 160  # a longer opener may push the title a little past DAILY_TITLE_MAX
DAILY_OPENERS = {
    "kharkiv": [
        "Головне за день у Харкові {d}",
        "Підсумки дня на Харківщині, {d}",
        "Хроніка дня у Харкові та області, {d}",
        "Вечірнє зведення з Харківщини, {d}",
        "Що сталося в Харкові та області {d}",
        "Головні події дня у Харкові та області, {d}",
        "Чим жила Харківщина {d}",
    ],
    "odesa": [
        "Головне за день в Одесі {d}",
        "Підсумки дня на Одещині, {d}",
        "Хроніка дня в Одесі та області, {d}",
        "Вечірнє зведення з Одещини, {d}",
        "Що сталося в Одесі та області {d}",
        "Головні події дня в Одесі та області, {d}",
        "Чим жила Одещина {d}",
    ],
    "dnipro": [
        "Головне за день у Дніпрі {d}",
        "Підсумки дня на Дніпропетровщині, {d}",
        "Хроніка дня у Дніпрі та області, {d}",
        "Вечірнє зведення з Дніпропетровщини, {d}",
        "Що сталося у Дніпрі та області {d}",
        "Головні події дня у Дніпрі та області, {d}",
        "Чим жила Дніпропетровщина {d}",
    ],
}
_DAILY_OPENER_OFFSET = {"kharkiv": 0, "odesa": 2, "dnipro": 4}


def _daily_canon_prefix(family: str, day) -> str:
    return f"{DAILY_TITLE_PREFIX.get(family, 'Головне за день')} {day.day} {MONTHS_GEN[day.month - 1]}: "


def daily_title_prefix(family: str, day) -> str:
    """The day's roundup opener with colon, e.g. «Підсумки дня на Харківщині, 21 грудня: » (rotates by date)."""
    opts = DAILY_OPENERS.get(family)
    dstr = f"{day.day} {MONTHS_GEN[day.month - 1]}"
    if not opts:
        return _daily_canon_prefix(family, day)
    idx = (day.toordinal() + _DAILY_OPENER_OFFSET.get(family, 0)) % len(opts)
    return opts[idx].format(d=dstr) + ": "


def daily_title_prefixes(family: str, day) -> list[str]:
    dstr = f"{day.day} {MONTHS_GEN[day.month - 1]}"
    return [o.format(d=dstr) + ": " for o in DAILY_OPENERS.get(family, [])] or [_daily_canon_prefix(family, day)]


def apply_daily_title_variant(title: str, family: str, day) -> str:
    """Ensure the 20:00 chronicle title carries a varied daily-roundup marker before the concrete events.
    If the title uses the fixed canonical prefix, rotate it to the day's varied opener; if it already starts
    with a recognized varied roundup marker + colon, keep it; if it lacks a marker, prepend the day's opener."""
    t = " ".join((title or "").split())
    if not t:
        return t
    canon = _daily_canon_prefix(family, day)
    day_pref = daily_title_prefix(family, day)
    if t.startswith(canon) and len(t) > len(canon):
        out = day_pref + t[len(canon):]
    elif any(t.startswith(p) and len(t) > len(p) for p in daily_title_prefixes(family, day)):
        out = t
    elif ":" in t and _DAILY_RUBRIC_TITLE_RE.search(t.split(":", 1)[0]):
        out = t
    else:
        out = day_pref + _daily_lower_first(t)
    if len(out) > DAILY_TITLE_MAX_HARD:
        out = _atk.complete_headline(out, DAILY_TITLE_MAX_HARD)
    return out.replace("…", "").replace("...", "")


DAILY_SECTION_ORDER = ["attacks", "emergency", "crime", "utility", "transport", "municipal", "pow", "defense", "infra",
                       "community", "other"]
DAILY_SECTION_TITLES = {
    "attacks": "Обстріли та атаки",
    "emergency": "Надзвичайні події та ДТП",
    "crime": "Суди та правоохоронці",
    "utility": "Комунальні питання",
    "transport": "Транспорт",
    "municipal": "Рішення місцевої влади",
    "pow": "Повернення з полону",
    "defense": "Допомога ЗСУ та оборона",
    "infra": "Відновлення та будівництво",
    "community": "Громади області",
    "other": "Інші події дня",
}
_DAILY_COMMUNITY_RE = re.compile(
    r"пожежн\w+\s+(?:авто|машин)|спецтехнік|гуманітарн|громад[аи]\s+отримал|передал\w*\s+(?:громаді|лікарн)|отримал\w*\s+"
    r"(?:від|генератор)", re.I)
_DAILY_WATER_REPAIR_RE = re.compile(r"водогін|водопров|водопостач|без\s+води|відключ\w*\s+вод|вод[уи]\s+(?:відключ|вимкн)", re.I)
_DAILY_SECTION_BLOCK_RE = re.compile(r"^\s*<h2(?:\s[^>]*)?>.*?</h2>\s*$", re.S | re.I)
# 24.12.2026: digest <h2> headings off topic («Підсумки дня на Харківщині, 24 грудня»). «інтерактивні панелі» contains
# «теракт» -> crime (fixed with a left word boundary above); a newly opened local fire brigade («підрозділ місцевої
# пожежної охорони», МПО) is not a fire / emergency; equipment handed by a council to an army unit is not a court case.
_DAILY_FIRE_UNIT_RE = re.compile(
    r"пожежн\w+\s+(?:охорон|част|депо|команд)|\bмпо\b|пожежн\w+\s+(?:авто|машин)|пожежн\w+\s+безпек|"
    r"цивільн\w+\s+захист\w*\s+(?:ізюмщин|громад|район|област)", re.I)
_DAILY_INCIDENT_RE = re.compile(
    r"пожеж[аіуєю]\b|пожеж\s+(?:у|в|на)\b|загоран|займанн|горіл|згоріл|палал|загасил|гасил|ліквідув\w*\s+(?:пожеж|наслідк)|"
    r"\bдтп\b|автопригод|зіткнен|перекинул|наїха|наїзд|потонул|потонув|отруєн|вибух\w*\s+газу|обвал|загин|постражда|травм",
    re.I)
_DAILY_ARMY_RE = re.compile(
    r"\bзсу\b|збройн\w*\s+сил\w*|\bсв\s+зсу\b|сухопутн\w*\s+військ|\bтро\b|територіальн\w+\s+оборон|"
    r"військов\w+\s+частин|\w*бригад\w*|\w*батальйон\w*|захисник\w*|військовослужбовц\w*|центр\w*\s+підготовки\s+підрозділ",
    re.I)
_DAILY_AID_VERB_RE = re.compile(
    r"передал\w*|передан\w*|отриал\w*|отримал\w*|допомог\w*|підтрим\w*|зміцн\w*|матеріально-технічн|"
    r"закупил\w*|придбал\w*|вручил\w*|направил\w*|відправил\w*", re.I)
_DAILY_CRIME_CONTEXT_RE = re.compile(
    r"підозр|засудж|вирок|затрим|викри|обвинувач|шахра|хабар|розкрад|привласн|судит|кримінальн", re.I)
DAILY_STRUCTURE_MARK = "<!--nf:digest-sections-->"


def _daily_fire_unit_only(title: str, blob: str) -> bool:
    """Opening / developing a local fire brigade or civil-protection unit, without an actual fire or accident."""
    if not (_DAILY_FIRE_UNIT_RE.search(title) or _DAILY_FIRE_UNIT_RE.search(blob)):
        return False
    return not _DAILY_INCIDENT_RE.search(blob)


def _daily_defense_aid(title: str, blob: str) -> bool:
    """A community / authority handing equipment, vehicles or aid to the army (not a crime story)."""
    if _DAILY_CRIME_CONTEXT_RE.search(title):
        return False
    for probe in (title, blob):
        if _DAILY_ARMY_RE.search(probe) and _DAILY_AID_VERB_RE.search(probe):
            return True
    return False


def daily_event_section(d: dict) -> str:
    """Thematic section key of one digest event (by its own headline first, then the start of its text)."""
    title = " ".join((d.get("title") or "").split())
    text = (d.get("content_text") or "")[:400]
    blob = title + " " + text
    if d.get("_lone_attack"):
        return "attacks"
    figurative = re.compile(
        r"маршрут\w*\s+(?:зайнятост\w*|працевлашт\w*|підтримк\w*|реабілітац\w*|адаптац\w*|"
        r"інтеграц\w*|реінтеграц\w*|лікуванн\w*|навчанн\w*|допомог\w*|пацієнт\w*|ветеран\w*|успіх\w*)"
        r"|(?:індивідуальн\w*|кар['’]єрн\w*|освітн\w*|соціальн\w*|реабілітаційн\w*)\s+маршрут\w*", re.I)
    probe = title if _daily_categories(title)[0] else blob
    if figurative.search(probe):
        literal = re.sub(figurative, " ", probe)
        if not re.search(r"автобус|тролейбус|трамва|\bметро\b|маршрут|громадськ\w*\s+транспорт|проїзд|рух\s+транспорт", literal, re.I):
            remaining = _daily_categories(literal)[0]
            if remaining and remaining[0] in ("crime", "emergency"):
                return remaining[0]
            return "community"
    if _DAILY_COMMUNITY_RE.search(title):
        return "community"
    if _DAILY_WATER_REPAIR_RE.search(title):
        return "utility"
    cats = _daily_categories(title)[0] or _daily_categories(blob)[0]
    if _daily_defense_aid(title, blob) and (not cats or cats[0] in ("crime", "municipal", "infra", "other")):
        return "defense"
    if cats and cats[0] == "emergency" and _daily_fire_unit_only(title, blob):
        cats = [c for c in cats if c != "emergency"]
        if not cats:
            return "community"
    if cats:
        return cats[0] if cats[0] in DAILY_SECTION_TITLES else "other"
    return "other"


_DAILY_ANY_HEADING_RE = re.compile(r"^\s*<(h[23])(?:\s[^>]*)?>(.*?)</\1\s*>\s*$", re.S | re.I)


def _daily_merge_duplicate_headings(blocks: list[str]) -> list[str]:
    """24.12.2026: never emit the same <h2>/<h3> heading twice in one digest. On a quiet day the city-first layout builds
    thematic sections separately for the city block and for the oblast block, so e.g. «Суди та правоохоронці» could appear
    once for a Kharkiv story and again for an oblast story. Later repeats are folded into the first section with that
    heading (its events keep their order and are appended after the events already there)."""
    heads: list[tuple[str, str] | None] = []
    for b in blocks:
        m = _DAILY_ANY_HEADING_RE.match(b or "")
        heads.append((m.group(1).lower(), " ".join(html.unescape(re.sub(r"<[^>]+>", " ", m.group(2))).split()).casefold())
                     if m else None)
    seen: dict[tuple[str, str], int] = {}
    dup = False
    for h in heads:
        if h is None:
            continue
        if h in seen:
            dup = True
        seen.setdefault(h, 1)
    if not dup:
        return blocks
    # split into (heading_key or None, heading_block or None, content blocks)
    lead: list[str] = []
    secs: list[list] = []  # [key, heading_block, [content]]
    for b, h in zip(blocks, heads):
        if h is not None:
            secs.append([h, b, []])
        elif secs:
            secs[-1][2].append(b)
        else:
            lead.append(b)
    merged: list[list] = []
    first: dict[tuple[str, str], list] = {}
    for sec in secs:
        if sec[0] in first:
            first[sec[0]][2].extend(sec[2])
        else:
            first[sec[0]] = sec
            merged.append(sec)
    out = list(lead)
    for _k, hb, content in merged:
        if not content:
            continue
        out.append(hb)
        out.extend(content)
    # a heading that lost all its content is dropped; also drop a heading left right before another heading
    return [b for i, b in enumerate(out)
            if not (_DAILY_ANY_HEADING_RE.match(b) and (i + 1 >= len(out) or _DAILY_ANY_HEADING_RE.match(out[i + 1])))]


def _daily_is_section_block(b: str) -> bool:
    return bool(_DAILY_SECTION_BLOCK_RE.match(b or ""))


def _daily_split_blocks(body: str) -> list[str]:
    return [b.strip() for b in (body or "").split("\n") if b.strip()]


def _daily_plain(b: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", b or "")).split())


def _daily_match_events(paras: list[str], news: list[dict]) -> list[int]:
    """For each paragraph index, the index of the news event it tells (-1 if unknown)."""
    n = len(news)
    if len(paras) == n and all(re.match(r"^О \d\d:\d\d повідомили", _daily_plain(p)) for p in paras):
        return list(range(n))  # deterministic fallback: one line per event, same order
    src = [_chron_photo_tokens((d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:4]))
           for d in news]
    ptok = [_chron_photo_tokens(_daily_plain(p)) for p in paras]
    out = []
    for t in ptok:
        scores = [len(t & s) for s in src]
        best = max(scores) if scores else 0
        out.append(scores.index(best) if best > 0 and scores.count(best) == 1 else -1)
    if len(paras) == n and (any(x < 0 for x in out) or len(set(out)) != n):
        return list(range(n))  # same count, same order promised by the prompt
    return out


# ------------------------------------------------------------------ 22.12.2026: city-first hierarchy + chronology inside each block
# User 22.12 (t672-t674), model = Gromada Group «Росія атакувала Харків ракетами: пошкоджено підстанцію, кілька районів
# міста знеструмлено» (22.12, 16:53): a live news headline about the main event (no «Головне за день …» / «Хроніка дня»
# rubric), a 2-3 sentence lead, then the CITY block right after the lead (no heading), then the major oblast incident in
# its own <h2> (e.g. «Росіяни атакували Чугуїв: 11 постраждалих, серед них діти»), then the remaining oblast events and the
# consequences (other settlements, power cuts, transport limits, investigations) in their own <h2>. Inside every block the
# events go strictly by time, morning -> evening (event clock time from the source when it is given, else report time).
# Quiet days without attacks keep thematic <h2> sections, but city sections come first.
DAILY_HIER_MARK = "<!--nf:city-first-->"
DAILY_OBLAST_HEADER = {"kharkiv": "Події на Харківщині", "odesa": "Події на Одещині", "dnipro": "Події на Дніпропетровщині"}
DAILY_ATTACKS_OBLAST_HEADER = {"kharkiv": "Атаки на Харківщині", "odesa": "Атаки на Одещині",
                              "dnipro": "Атаки на Дніпропетровщині"}

_DL_CITY_RE = {
    "kharkiv": re.compile(
        r"(?<![\w'’ʼ-])(?:харків(?=-пасажирськ)|харків|харкова|харкову|харковом|харкові|харків['’ʼ]ян\w*|харків['’ʼ]янок|харків['’ʼ]янк\w*|"
        r"харківськ\w*\s+(?:міськ\w+\s+)?(?:міськрад\w*|міськ\w*\s+рад\w*|міський\s+голова|міського\s+голови|мер\b|мера\b|метрополітен\w*|"
        r"водоканал\w*|тепломереж\w*))(?![\w])"
        r"|(?:київськ|шевченківськ|салтівськ|немишлянськ|індустріальн|слобідськ|основ['’ʼ]?янськ|новобаварськ|холодногірськ)"
        r"\w*\s+район\w*(?:\s+харкова)?|\bсалтівк\w*|\bпавлов\w+\s+пол\w*|\bолексіївк\w*|\bжуравлівк\w*|\bмороховець\w*|\bнемишл\w*",
        re.I),
    "odesa": re.compile(
        r"(?<![\w'’ʼ-])(?:одеса|одеси|одесі|одесу|одесою|одесит\w*|одеськ\w*\s+(?:міськ\w+\s+)?(?:міськрад\w*|міськ\w*\s+рад\w*|міський\s+голова|"
        r"міського\s+голови|мер\b|мера\b))(?![\w-])"
        r"|(?:приморськ|київськ|хмельницьк|суворовськ|пересипськ|хаджибейськ)\w*\s+район\w*(?:\s+одеси)?", re.I),
    "dnipro": re.compile(
        r"(?<![\w'’ʼ-])(?:дніпро|дніпра|дніпру|дніпром|дніпрі|дніпрян\w*|дніпровськ\w*\s+(?:міськ\w+\s+)?(?:міськрад\w*|"
        r"міськ\w*\s+рад\w*|міський\s+голова|міського\s+голови|мер\b|мера\b))(?![\w-])"
        r"|(?:соборн|шевченківськ|центральн|чечелівськ|новокодацьк|амур-нижньодніпровськ|індустріальн|самарськ)\w*\s+район\w*"
        r"(?:\s+дніпра)?", re.I),
}
_DL_OBLAST_RE = {
    "kharkiv": re.compile(
        r"харківщин|харківськ\w*\s+(?:район|облас)|\bобласт[іию]\b|чугу|ізюм|куп['’ʼ]?ян|лозов|богодухів|балаклі|мереф|"
        r"дергач|люботин|вовчан|берестин|красноград|златопіл|зміїв|первомайськ|пісочин|писочин|високий|високому|безлюдівк|"
        r"золочів|борів|велик\w+\s+бурлук|кегичівк|близнюк|савин|шевченков|старий\s+салтів|малоданилівк|роган|"
        r"козач\w+\s+лопан|липці|барвінк|печеніг|артемівк|дворічн|коломак|валки|нова\s+водолага", re.I),
    "odesa": re.compile(
        r"одещин|одеськ\w*\s+(?:район|облас)|\bобласт[іию]\b|ізмаїл|білгород-дністров|чорноморськ|подільськ|південн|"
        r"болград|роздільн|арциз|татарбунар|кілі|рені|біляїв|теплодар|овідіопол|затока|сергіївк|"
        r"доброслав|березів|ширяєв|сарат|вилкове|балт|любашівк|ананьїв|усатов|фонтанк|крижанівк|авангард|нерубайськ", re.I),
    "dnipro": re.compile(
        r"дніпропетровщин|\bобласт[іию]\b|кривий\s+ріг|криворі|кам['’ʼ]?янськ|нікопол|павлоград|марганец|покров|синельников|"
        r"жовті\s+води|тернівк|вільногірськ|першотравенськ|верхньодніпровськ|підгородн|самар\b(?!ськ\w*\s+район)|новомосковськ|"
        r"апостолов|п['’ʼ]?ятихатк|межов|петриків|царичанка|солон|слобожанськ|васильківк|магдалинівк", re.I),
}
_DL_CONSEQUENCE_RE = re.compile(
    r"знеструм|без\s+(?:світла|електропостачання|електроенергії)"
    r"|перебо\w*\s+(?:в|з|із)\s+(?:електропостачанн|енергопостачанн)"
    r"|віднов\w*\s+(?:електро|енерго)постачанн"
    r"|електротранспорт\w*.{0,80}(?:обмеженн|не\s+курс)|(?:трамва|тролейбус)\w*.{0,80}(?:через\s+(?:перебої|відсутність|знеструмлення)|не\s+курсу)"
    r"|ліквід\w*\s+наслідк|усува\w*\s+наслідк|розбира\w*\s+завал"
    r"|досудов\w*\s+розслідуванн|розпочал\w*\s+(?:досудове\s+)?розслідуванн", re.I)
_DL_STRIKE_RE = re.compile(r"обстріл|атак|удар|влучан|бпла|безпілотник|дрон|шахед|герань|ракет(?!к)|\bкаб\b|авіабомб|фпв|fpv|вибух",
                           re.I)
_DL_DEAD_RE = re.compile(r"загин\w*|загибл\w*", re.I)
_DL_NUMWORDS = [("одн", 1), ("двоє", 2), ("двох", 2), ("дві", 2), ("два", 2), ("троє", 3), ("трьох", 3), ("три", 3),
                ("четверо", 4), ("чотирьох", 4), ("чотири", 4), ("п'ятеро", 5), ("п’ятеро", 5), ("п'ять", 5),
                ("п’ять", 5), ("шестеро", 6), ("шість", 6), ("семеро", 7), ("сім", 7), ("восьмеро", 8), ("вісім", 8),
                ("дев'ять", 9), ("дев’ять", 9), ("десять", 10)]
_DL_CLOCK_RE = re.compile(
    r"(?:\bо|\bоб|\bблизько|\bприблизно|\bорієнтовно)(?:\s+о)?\s+(\d{1,2})[:.](\d{2})\b", re.I)


def _dl_num(tok: str | None) -> int:
    if not tok:
        return 0
    if tok.isdigit():
        return int(tok)
    t = tok.lower()
    for w, n in _DL_NUMWORDS:
        if t.startswith(w):
            return n
    return 0


# regional institutions name the oblast even when the event is in the city: «поліція Харківщини», «Харківська обласна
# прокуратура», «начальник Харківської ОВА» — they do not place the event
_DL_INSTITUTION_RE = re.compile(
    r"(?:поліц\w*|гунп|прокуратур\w*|дснс|рятувальник\w*|начальник\w*|очільник\w*|голов\w*|речник\w*|речниц\w*|"
    r"синєгубов\w*|кіпер\w*)\s+(?:\w+\s+){0,2}?(?:харківщин\w*|одещин\w*|дніпропетровщин\w*|област\w*|"
    r"(?:харківськ|одеськ|дніпропетровськ)\w*\s+(?:обласн\w*\s+)?(?:військов\w*\s+)?(?:адміністрац\w*|прокуратур\w*))"
    r"|(?:харківськ\w*|одеськ\w*|дніпропетровськ\w*)\s+обласн\w*\s+(?:прокуратур\w*|військов\w*\s+адміністрац\w*|"
    r"військов\w*\s+адміністраці\w*|рад\w*)"
    r"|(?:гунп|гу\s+дснс)\s+(?:у|в)\s+\w+\s+област\w*",
    re.I)


_DL_CITY_FEEDS = {
    "kharkiv": {"tg-citykharkiv", "tg-terekhov", "tg-kharkiv_metro", "tg-kharkiv_vodokanal", "tg-kharkiv_teplo"},
    "odesa": {"tg-odesa_official"},
    "dnipro": {"tg-dniprorada", "tg-borys_filatov"},
}


def daily_event_scope(d: dict, family: str) -> str:
    """'city' when the event is in the regional centre, else 'oblast'. The headline decides first, then the text."""
    city_rx, obl_rx = _DL_CITY_RE.get(family), _DL_OBLAST_RE.get(family)
    if not city_rx:
        return "oblast"
    for part in (" ".join((d.get("title") or "").split()), " ".join((d.get("content_text") or "")[:600].split())):
        part = _DL_INSTITUTION_RE.sub(" ", part)
        if not part:
            continue
        c = city_rx.search(part)
        o = obl_rx.search(part) if obl_rx else None
        if c and not o:
            return "city"
        if o and not c:
            return "oblast"
        if c and o:
            return "city" if c.start() <= o.start() else "oblast"
    if (d.get("feed_id") or "") in _DL_CITY_FEEDS.get(family, ()):
        return "city"
    return "oblast"


def _dl_casualties(text: str) -> tuple[int, int]:
    """Rough (dead, injured/affected) counts stated in the text."""
    low = (text or "").lower()
    nw = r"\d+|" + "|".join(re.escape(w) + r"\w*" for w, _n in _DL_NUMWORDS)
    dead = inj = 0
    for m in re.finditer(r"(?:загин\w*|загибл\w*)\s+(?:щонайменше\s+)?(" + nw + r")|(" + nw +
                         r")\s+(?:\w+\s+){0,3}?(?:загин\w*|загибл\w*)", low):
        dead = max(dead, _dl_num(m.group(1) or m.group(2)))
    if not dead and _DL_DEAD_RE.search(low):
        dead = 1
    for m in re.finditer(r"(?:постраждал\w*|поранен\w*|травмован\w*)\s+(?:щонайменше\s+)?(" + nw + r")|(" + nw +
                         r")\s+(?:\w+\s+){0,3}?(?:постраждал\w*|дістал\w*\s+пораненн\w*|отриал\w*\s+пораненн\w*|"
                         r"отримали\s+пораненн\w*|поранен\w*|травмован\w*)", low):
        inj = max(inj, _dl_num(m.group(1) or m.group(2)))
    if not inj and re.search(r"постраждал|поранен|травмован", low):
        inj = 1
    return dead, inj


def daily_event_severity(d: dict) -> float:
    t = " ".join(((d.get("_line") or "") + " " + (d.get("title") or "") + " " + (d.get("content_text") or "")[:900]).split())
    dead, inj = _dl_casualties(t)
    s = dead * 10 + inj * 2
    if _DL_STRIKE_RE.search(t):
        s += 3
    if re.search(r"пожеж|зруйнован|пошкоджен", t, re.I):
        s += 1
    return float(s)


def _dl_pub_minutes(dt: datetime | None) -> float:
    if dt is None:
        return 24 * 60.0
    k = dt.astimezone(KYIV)
    return k.hour * 60 + k.minute + k.second / 60.0


def _dl_clock_minutes(text: str, pub: float) -> float | None:
    best = None
    for m in _DL_CLOCK_RE.finditer(text or ""):
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 23 or mi > 59:
            continue
        v = h * 60 + mi
        if v <= pub + 5:
            best = v if best is None else min(best, v)
    return float(best) if best is not None else None


def daily_event_minutes(d: dict) -> float:
    """Sort key inside a block: the event clock time stated by the source («близько 08:30», «о 15:12») when it is not
    later than the report, otherwise the report time."""
    if d.get("_attack_cluster"):
        c = d.get("_cluster") or {}
        pub = _dl_pub_minutes(c.get("dt") or _item_dt(d))
        txt = (c.get("line") or "") + " " + (d.get("title") or "") + " " + (d.get("content_text") or "")[:800]
    else:
        pub = _dl_pub_minutes(_item_dt(d))
        txt = " ".join(((d.get("title") or "") + " " + (d.get("content_text") or "")[:1200]).split())
    v = _dl_clock_minutes(txt, pub)
    return v if v is not None else pub


def _dl_attack_item(c: dict) -> dict:
    rep = dict(c.get("rep") or {})
    rep["_attack_cluster"] = True
    rep["_cluster"] = c
    if c.get("line"):
        rep["_line"] = c["line"]
    return rep


def _dl_scope_attack(d: dict, family: str) -> str:
    c = d.get("_cluster") or {}
    if c.get("district") and family == "kharkiv":
        return "city"
    probe = {"title": c.get("line") or d.get("title") or "", "content_text": d.get("content_text") or ""}
    return daily_event_scope(probe, family)


def _dl_heading_from(d: dict) -> str:
    service = _svc.get(d)
    if service:
        return _svc.cap(_svc.headline(service))
    t = " ".join((d.get("title") or d.get("_line") or "").split()).strip(" .!")
    t = strip_media_attribution(t) or t
    t = re.sub(r"^(?:увага!?|терміново!?|важливо!?|харківщина|одещина|дніпропетровщина)\s*[:!]?\s*", "", t, flags=re.I)
    # «Дніпропетровщина. 29 грудня» -> after dropping the region only «. 29 грудня» was left
    t = t.lstrip(" .,:;!?—–-")
    if re.fullmatch(r"\d{1,2}\s+(?:" + "|".join(MONTHS_GEN) + r")\.?", t, flags=re.I):
        t = ""
    if len(t) > 110:
        t = _atk.complete_headline(t, 110)
    t = t.replace("…", "").replace("...", "")
    return (t[:1].upper() + t[1:]) if t else ""


_DL_TIME_LINE_RE = re.compile(r"^(?:О|Об|Близько|Уранці|Зранку|Вранці|Удень|Вдень|Увечері|Ввечері|Вночі|Уночі)\b")


_DL_PLACE_GEN = {
    "чугу": "Чугуєва",
    "ізюм": "Ізюма",
    "куп": "Куп'янська",
    "лозов": "Лозової",
    "балакл": "Балаклії",
    "золоч": "Золочева",
    "мереф": "Мерефи",
    "богодух": "Богодухова",
    "вовчан": "Вовчанська",
    "дергач": "Дергачів",
}


def _heading_mixes_previous_day(heading: str, texts: list[str], day) -> bool:
    """27.12.2026: the DSNS heading «загинули троє людей» counted two deaths of the 26.12 Novopavlivka strike."""
    if not day or not re.search(r"загин|загибл|постражд|поранен", heading or "", re.I):
        return False
    prev = day - timedelta(days=1)
    prev_rx = re.compile(rf"\b{prev.day}\s+{MONTHS_GEN[prev.month - 1]}\b", re.I)
    if prev_rx.search(heading or ""):
        return False
    return any(prev_rx.search(t or "") for t in texts)


def _dl_major_heading(major: dict, major_group: list[dict], tail: list[str], family: str, day=None) -> str:
    """Heading for the major oblast incident <h2>: never freeze an earlier lower casualty count when later
    paragraphs in the same section (or the day total for that place) report higher official numbers."""
    raw = _dl_heading_from(major["item"])
    group_texts = [_daily_plain(p) for u in major_group for p in u["paras"]]
    m_pk = _chron_place_key(" ".join(group_texts) + " " + (major["item"].get("title") or ""))
    for tp in tail or []:
        pt = _daily_plain(tp)
        if m_pk and _chron_place_key(pt) == m_pk:
            group_texts.append(pt)
    h_dead, h_inj = _dl_casualties(raw)
    g_dead = g_inj = 0
    best_child_txt = ""
    for txt in group_texts:
        d_, i_ = _dl_casualties(txt)
        if d_ > g_dead:
            g_dead = d_
        if i_ > g_inj:
            g_inj = i_
            best_child_txt = txt
    stale = (h_inj and g_inj > h_inj) or (h_dead and g_dead > h_dead)
    if not stale and raw:
        if _heading_mixes_previous_day(raw, group_texts, day):
            return DAILY_ATTACKS_OBLAST_HEADER.get(family, "Події області")
        return raw
    place_gen = next((v for k, v in _DL_PLACE_GEN.items() if m_pk.startswith(k)), "") if m_pk else ""
    if place_gen:
        parts = []
        if g_dead:
            parts.append(f"{g_dead} загибл" + ("ий" if g_dead == 1 else "их"))
        if g_inj:
            parts.append(f"{g_inj} постраждал" + ("ий" if g_inj == 1 else "их"))
        cm = re.search(r"серед\s+(?:них|яких)\s*[—–-]?\s*((?:двоє|троє|четверо|п'ятеро|п’ятеро|\d+)\s+дітей|дитина)", best_child_txt, re.I)
        if cm and g_inj:
            parts[-1] += f", серед них {cm.group(1).lower()}"
        if parts:
            return f"Обстріл {place_gen}: " + ", ".join(parts)
        return f"Обстріл {place_gen} та наслідки атаки"
    res = raw or DAILY_ATTACKS_OBLAST_HEADER.get(family, "Події області")
    if _heading_mixes_previous_day(res, group_texts, day):
        return DAILY_ATTACKS_OBLAST_HEADER.get(family, "Події області")
    return res


def _dl_match_attack_paras(paras: list[str], items: list[dict], family: str = "") -> list[int]:
    n = len(items)
    # 29.12.2026: the line-list fallback is reordered city-first, so positional mapping put the
    # Sorokivka paragraph on the Kyivskyi cluster. Map by content instead.
    src = [_chron_photo_tokens((d.get("_line") or "") + " " + (d.get("title") or "") + " "
                              + " ".join(_sentences(d.get("content_text") or "")[:4])) for d in items]
    item_pk = [_chron_place_key((d.get("_line") or "") + " " + (d.get("title") or "") + " " + (d.get("content_text") or "")[:200]) for d in items]
    item_dist = [((d.get("_cluster") or {}).get("district") or "").lower() for d in items]
    item_scope = [_dl_scope_attack(d, family) if family else "" for d in items]
    out: list[int] = []
    p_scopes: list[str] = []
    for p in paras:
        pt = _daily_plain(p)
        ps = daily_event_scope({"title": pt, "content_text": pt}, family) if family else ""
        p_scopes.append(ps)
        t = _chron_photo_tokens(pt)
        p_pk = _chron_place_key(pt)
        p_dists = [x.lower() for x in _districts_in(pt, family)] if family else []
        scores = []
        for idx, s in enumerate(src):
            sc = len(t & s)
            if p_dists and item_dist[idx] and item_dist[idx] in p_dists:
                sc += 6
            elif p_dists and item_scope[idx] == "oblast":
                sc -= 4
            if p_pk and item_pk[idx] == p_pk:
                sc += 4
            elif p_pk and item_pk[idx] and item_pk[idx] != p_pk:
                sc -= 4
            scores.append(sc)
        best = max(scores) if scores else 0
        if best > 0:
            best_idxs = [idx for idx, sc in enumerate(scores) if sc == best]
            if len(best_idxs) == 1:
                out.append(best_idxs[0])
            else:
                same_sc = [idx for idx in best_idxs if not ps or item_scope[idx] == ps]
                out.append(same_sc[0] if len(same_sc) == 1 else best_idxs[0])
        else:
            out.append(-1)
    for i, k in enumerate(out):  # continuation paragraph -> previous event ONLY if same scope/place
        if k < 0 and i > 0 and out[i - 1] >= 0:
            prev_k = out[i - 1]
            if not p_scopes[i] or not item_scope[prev_k] or p_scopes[i] == item_scope[prev_k]:
                out[i] = prev_k
    return out


def _dl_thematic(units: list[dict], key) -> list[str]:
    groups: dict[str, list[dict]] = {}
    for u in units:
        groups.setdefault(daily_event_section(u["item"]), []).append(u)
    out: list[str] = []
    for sec in DAILY_SECTION_ORDER:
        if sec in groups:
            out.append(f"<h2>{html.escape(DAILY_SECTION_TITLES[sec])}</h2>")
            for u in sorted(groups[sec], key=key):
                out.extend(u["paras"])
    return out


def structure_daily_hierarchy(body: str, news: list[dict], family: str, day, attacks: list[dict] | None) -> str:
    """City-first hierarchy for the 20:00 chronicle (22.12.2026). Idempotent. Returns the body unchanged when the
    paragraphs cannot be mapped to the source events safely."""
    if not body or DAILY_HIER_MARK in body:
        return body
    blocks = [b for b in _daily_split_blocks(body) if not b.startswith("<!--")]
    if any("<figure" in b for b in blocks):
        return body
    attacks = [c for c in (attacks or []) if c.get("rep")]
    news = list(news or [])
    hdr_i = next((i for i, b in enumerate(blocks)
                  if DAILY_OTHER_HEADER in _daily_plain(b)
                  and (_chron_para_kind(b, i) == "header" or _daily_is_section_block(b))), None)
    if attacks and hdr_i is None and news:
        attacks = []  # attacks block was dropped earlier (events-only fallback)
    lead = ""
    att_paras: list[str] = []
    news_paras: list[str] = []
    tail: list[str] = []
    if attacks:
        att_blocks = [b for b in (blocks[:hdr_i] if hdr_i is not None else blocks) if not _daily_is_section_block(b)]
        rest = [b for b in (blocks[hdr_i + 1:] if hdr_i is not None else []) if not _daily_is_section_block(b)]
        if any(not b.startswith("<p") for b in att_blocks + rest):
            return body
        if att_blocks:
            first = _daily_plain(att_blocks[0])
            if first.startswith("Хроніка обстрілів"):
                att_blocks = att_blocks[1:]  # template intro line
            elif not _DL_TIME_LINE_RE.match(first):
                lead, att_blocks = att_blocks[0], att_blocks[1:]
                if att_blocks and _daily_plain(att_blocks[0]).startswith("Хроніка обстрілів"):
                    att_blocks = att_blocks[1:]  # template intro line after the daily lead
        for b in att_blocks:
            (tail if _daily_plain(b).startswith("Підсумок дня") else att_paras).append(b)
        news_paras = rest
    else:
        bl = [b for b in blocks if not _daily_is_section_block(b)]
        if any(not b.startswith("<p") for b in bl):
            return body
        if len(bl) > len(news):
            lead, news_paras = bl[0], bl[1:]
        elif len(bl) == len(news):
            news_paras = bl
        else:
            return body
    if not att_paras and not news_paras:
        return body

    units: list[dict] = []
    if attacks and att_paras:
        # Drop redundant attack-block overview lead when daily lead already summarizes the day
        if lead and len(att_paras) >= 2 and not _DL_TIME_LINE_RE.match(_daily_plain(att_paras[0])):
            p0 = _daily_plain(att_paras[0])
            is_overview = bool(re.match(r"^(?:\d{1,2}\s+\S+\s+(?:повідом\w*|унаслідок|внаслідок|російськ\w*)|протягом\s+(?:дня|доби)|за\s+день|упродовж\s+дня)", p0, re.I))
            if is_overview and ("інших населених пунктах" in p0.lower() or "населені пункти області" in p0.lower()
                                or _tok_overlap(p0, _daily_plain(lead)) >= 0.30
                                or any(_tok_overlap(p0, _daily_plain(tp)) >= 0.40 for tp in tail)):
                att_paras = att_paras[1:]
        items = [_dl_attack_item(c) for c in attacks]
        amap = _dl_match_attack_paras(att_paras, items, family=family)
        by: dict[int, list[str]] = {}
        for idx_p, (p, k) in enumerate(zip(att_paras, amap)):
            if 0 <= k < len(items):
                by.setdefault(k, []).append(p)
            else:
                if idx_p == 0 and lead and (_tok_overlap(_daily_plain(p), _daily_plain(lead)) >= 0.35
                                            or any(_tok_overlap(_daily_plain(p), _daily_plain(tp)) >= 0.45 for tp in tail)):
                    continue
                # unmatched paragraph that clearly describes a city attack stays in city block
                pt = _daily_plain(p)
                if daily_event_scope({"title": pt, "content_text": pt}, family) == "city" and _DL_STRIKE_RE.search(pt):
                    units.append({"paras": [p], "item": {"title": pt, "content_text": pt}, "attack": True,
                                  "scope": "city", "t": _dl_pub_minutes(None), "order": 50 + idx_p})
                    continue
                tail.append(p)  # unmatched (e.g. the day total line)
        for k, it in enumerate(items):
            if k in by:
                # split mixed-scope paragraphs so city paragraphs never leak into oblast blocks
                it_scope = _dl_scope_attack(it, family)
                city_ps, obl_ps = [], []
                for p_ in by[k]:
                    pt_ = _daily_plain(p_)
                    ps_ = daily_event_scope({"title": pt_, "content_text": pt_}, family)
                    if ps_ == "city" and not _chron_place_key(pt_):
                        city_ps.append(p_)
                    elif it_scope == "city" and not _chron_place_key(pt_):
                        city_ps.append(p_)
                    else:
                        obl_ps.append(p_)
                if city_ps:
                    units.append({"paras": city_ps, "item": it, "attack": True, "scope": "city",
                                  "t": daily_event_minutes(it), "order": k})
                if obl_ps:
                    units.append({"paras": obl_ps, "item": it, "attack": True, "scope": "oblast",
                                  "t": daily_event_minutes(it), "order": k})
    if news_paras:
        if len(news_paras) == len(news) and all(re.match(r"^О \d\d:\d\d повідомили", _daily_plain(p)) for p in news_paras):
            nmap = list(range(len(news)))
        else:
            nmap = _daily_match_events(news_paras, news)
            for i, k in enumerate(nmap):
                if k < 0 and i > 0:
                    nmap[i] = nmap[i - 1]
        if any(k < 0 for k in nmap):
            return body
        nby: dict[int, list[str]] = {}
        for p, k in zip(news_paras, nmap):
            nby.setdefault(k, []).append(p)
        for k, d in enumerate(news):
            if k in nby:
                it = _dl_attack_item({"rep": d, "line": d.get("title") or ""}) if d.get("_lone_attack") else d
                para_blob = " ".join(_daily_plain(p_) for p_ in nby[k])
                sc_ = _dl_scope_attack(it, family) if d.get("_lone_attack") else daily_event_scope(d, family)
                if sc_ != "city" and daily_event_scope({"title": para_blob, "content_text": para_blob}, family) == "city":
                    sc_ = "city"
                units.append({"paras": nby[k], "item": it, "attack": bool(d.get("_lone_attack")),
                              "scope": sc_, "t": daily_event_minutes(it), "order": 100 + k})
    if not units:
        return body

    strikes_day = any(u["attack"] for u in units)
    for u in units:
        txt = " ".join(_daily_plain(p) for p in u["paras"]) + " " + (u["item"].get("title") or "")
        u["conseq"] = strikes_day and not u["attack"] and bool(_DL_CONSEQUENCE_RE.search(txt))
        u["sev"] = daily_event_severity(u["item"]) if u["attack"] else 0.0

    key = lambda u: (u["t"], u["order"])
    city = sorted([u for u in units if u["scope"] == "city"], key=lambda u: (0 if u["attack"] else 1, u["t"], u["order"]))
    obl = [u for u in units if u["scope"] != "city" and not u["conseq"]]
    conseq = [u for u in units if u["scope"] != "city" and u["conseq"]]
    out: list[str] = [lead] if lead else []

    if not strikes_day:
        # quiet day: thematic <h2> sections, the city ones first
        if city and obl:
            out.extend(_dl_thematic(city, key))
            out.extend(_dl_thematic(obl, key))
        else:
            out.extend(_dl_thematic(units, key))
    else:
        # city attacks, then city news (top city block), then oblast attacks, then oblast news
        for u in city:
            if u["attack"]:
                out.extend(u["paras"])
        for u in sorted([u for u in city if not u["attack"]], key=key):
            out.extend(u["paras"])
        obl_strikes = [u for u in obl if u["attack"]]
        major = None
        major_group: list[dict] = []
        if obl_strikes:
            cand = max(obl_strikes, key=lambda u: (u["sev"], -u["t"]))
            others = len(obl) + len(conseq) - 1
            if cand["sev"] >= 7 or (cand["sev"] >= 4 and others >= 1) or (len(obl_strikes) >= 2 and others >= 1):
                major = cand
        if major is not None:
            m_pk = _chron_place_key(" ".join(_daily_plain(p) for p in major["paras"]) + " " + (major["item"].get("title") or ""))
            if m_pk:
                major_group = sorted([u for u in obl_strikes if _chron_place_key(" ".join(_daily_plain(p) for p in u["paras"]) + " " + (u["item"].get("title") or "")) == m_pk], key=key)
            else:
                major_group = [major]
            out.append(f"<h2>{html.escape(_dl_major_heading(major, major_group, tail, family, day))}</h2>")
            for u in major_group:
                out.extend(u["paras"])
        major_ids = {id(u) for u in major_group}
        rest_strikes = sorted([u for u in obl_strikes if id(u) not in major_ids], key=key)
        rest_other = sorted([u for u in obl if not u["attack"]] + conseq, key=key)
        if rest_strikes:
            hdr = DAILY_ATTACKS_OBLAST_HEADER.get(family, "Події області")
            if major is not None:
                hdr = "Інші " + hdr[:1].lower() + hdr[1:]
            out.append(f"<h2>{html.escape(hdr)}</h2>")
            for u in rest_strikes:
                out.extend(u["paras"])
        if rest_other:
            out.append(f"<h2>{html.escape(DAILY_OBLAST_HEADER.get(family, 'Інші події дня'))}</h2>")
            for u in rest_other:
                out.extend(u["paras"])
    out.extend(tail)
    cleaned = [b for i, b in enumerate(out)
               if not (b.startswith("<h2>") and (i + 1 >= len(out) or out[i + 1].startswith("<h2>")))]
    cleaned = _daily_merge_duplicate_headings(cleaned)
    return DAILY_HIER_MARK + "\n" + "\n".join(cleaned)


_DAYPART_ECHO_RE = re.compile(
    r"(<strong>(Уночі|Вночі|Уранці|Вранці|Зранку|Удень|Вдень|Увечері|Ввечері):</strong>\s*)"
    r"(?:Уночі|Вночі|Уранці|Вранці|Зранку|Удень|Вдень|Увечері|Ввечері)(?:,\s*|\s+)(\w)")


def drop_daypart_echo(body: str) -> str:
    """«<strong>Увечері:</strong> Увечері в…» -> «<strong>Увечері:</strong> В…» (same part of the day only)."""
    def fix(m):
        echo = m.group(0)[len(m.group(1)):].split()[0].strip(",").lower()
        if echo[1:] != m.group(2).lower()[1:]:
            return m.group(0)
        return m.group(1) + m.group(3).upper()
    return _DAYPART_ECHO_RE.sub(fix, body or "")


def structure_daily_body(body: str, news: list[dict], family: str, day, has_attacks: bool,
                         attacks: list[dict] | None = None) -> str:
    """22.12.2026: city-first hierarchy (lead -> city -> major oblast incident <h2> -> remaining oblast / consequences
    <h2>; quiet days: thematic <h2> with city sections first), events inside each block by time. Falls back to the
    21.12 thematic grouping only when the paragraphs cannot be mapped to the events."""
    body = drop_daypart_echo(body)
    if body and DAILY_HIER_MARK not in body:
        try:
            h = structure_daily_hierarchy(body, news, family, day, attacks if has_attacks else None)
        except Exception as exc:  # never lose the chronicle because of presentation
            log.warning("daily chronicle hierarchy failed (%s)", type(exc).__name__)
            h = body
        if DAILY_HIER_MARK in h:
            return h.replace(DAILY_HIER_MARK + "\n", "", 1)
    elif body:
        return body
    """Group the digest's event paragraphs under thematic <h2> sections; keep the lead first.

    Idempotent. Events whose paragraph cannot be matched keep their place in a trailing «Інші події дня»."""
    if not body or not news or DAILY_STRUCTURE_MARK in body:
        return body
    blocks = _daily_split_blocks(body)
    if any("<figure" in b for b in blocks):
        return body  # photos already placed: never reshuffle a finished body
    hdr_i = next((i for i, b in enumerate(blocks)
                  if DAILY_OTHER_HEADER in _daily_plain(b) and _chron_para_kind(b, i) == "header"), None)
    if has_attacks and hdr_i is None:
        return body  # attacks-only chronicle: nothing to group
    if hdr_i is not None:
        head, rest = blocks[:hdr_i + 1], blocks[hdr_i + 1:]
        head[hdr_i] = f"<h2>{html.escape(DAILY_OTHER_HEADER)}</h2>"
        htag = "h3"
    else:
        head, rest = [], blocks
        htag = "h2"
    rest = [b for b in rest if not _daily_is_section_block(b)]
    paras = [b for b in rest if b.startswith("<p")]
    if len(paras) > len(news):
        lead, events = paras[0], paras[1:]
    elif len(paras) == len(news):
        lead = "" if hdr_i is not None else f"<p>{html.escape(daily_fallback_lead(family, day), quote=False)}</p>"
        events = paras
    else:
        return body
    if len(rest) != len(paras):
        return body  # unexpected blocks
    if len(events) < 2:
        return body
    match = _daily_match_events(events, news)
    groups: dict[str, list[str]] = {}
    for p, k in zip(events, match):
        sec = daily_event_section(news[k]) if 0 <= k < len(news) else "other"
        groups.setdefault(sec, []).append(p)
    if len(groups) < 2 and hdr_i is None and len(events) < 3:
        return body
    out = list(head)
    if lead:
        out.append(lead)
    for sec in DAILY_SECTION_ORDER:
        if sec in groups:
            out.append(f"<{htag}>{html.escape(DAILY_SECTION_TITLES[sec])}</{htag}>")
            out.extend(groups[sec])
    return DAILY_STRUCTURE_MARK + "\n" + "\n".join(_daily_merge_duplicate_headings(out))


def _daily_headline_clean(t: str) -> str:
    t = " ".join((t or "").split()).strip(" .!")
    t = strip_media_attribution(t) or t
    t = re.sub(r"^(?:увага!?|терміново!?|важливо!?|оновлено:?|шановні[^!]{0,40}!)\s*[:!]?\s*", "", t, flags=re.I)
    return t


def _daily_lower_first(t: str) -> str:
    # keep names / abbreviations capitalised («КП», «Харків»), lowercase ordinary first words
    w = t.split(" ", 1)[0]
    if len(w) > 1 and w[1:].lower() != w[1:] and w.isupper():
        return t
    if w[:1].isupper() and not w[1:2].isupper() and not re.match(
            r"^(?:Харк|Одес|Дніпр|Куп|Ізюм|Чугу|Лозов|Богодух|Росі|Укра|ЗСУ|СБУ|ДСНС|Кабмін|Верховн|Президент|Златоп|Дергач|Мереф|"
            r"Балакл|Вовчан|Крив|Нікопол|Кам|Павлогр|Ізмаїл|Салт|Олексі|Журавл|Основ|Індустріальн|Київськ|Шевченківськ|Немишл|"
            r"Слобідськ|Холодногір|Новобаварськ|Поліц|Суд)", w):
        return t[:1].lower() + t[1:]
    return t


def daily_fallback_title(family: str, day, attack_cs: list[dict] | None, news: list[dict]) -> str:
    """Deterministic headline for the 20:00 chronicle: varied daily-roundup prefix + the main concrete event(s)
    of the day (the most severe attack when there were attacks, else the top-scored local event)."""
    prefix = daily_title_prefix(family, day)
    if _svc.strong(attack_cs, news):
        attack_cs = [c for c in (attack_cs or []) if not _svc.get(c.get("rep"))]
        news = [d for d in (news or []) if not _svc.get(d)]
    cands: list[tuple[float, str]] = []
    for c in attack_cs or []:
        service = _svc.get(c.get("rep"))
        if service:
            cands.append((_daily_score(c["rep"]), _svc.headline(service)))
            continue
        it = _dl_attack_item(c)
        t = _daily_headline_clean(c.get("line") or (c.get("rep") or {}).get("title") or "")
        if t:
            cands.append((100 + daily_event_severity(it), t))
    scored = []
    for d in news or []:
        service = _svc.get(d)
        if service:
            scored.append((_daily_score(d), _svc.headline(service)))
            continue
        t = _daily_headline_clean(d.get("title") or "")
        if not t or not _daily_title_usable(t) or t.endswith("?"):
            t = _daily_headline_clean(_daily_news_line(d))
        if not t:
            continue
        base = (100 + daily_event_severity(_dl_attack_item({"rep": d, "line": d.get("title") or ""}))) if d.get("_lone_attack") \
            else _daily_score(d)
        if daily_event_scope(d, family) == "city":
            base += 1.5
        scored.append((base, t))
    cands += scored
    if not cands:
        _city, obl = _CHRON_CITY.get(family, ("", "області"))
        return prefix + f"основні події {obl}"
    cands.sort(key=lambda x: -x[0])
    main = _daily_lower_first(cands[0][1])
    budget = DAILY_TITLE_MAX_HARD - len(prefix)
    if len(main) > budget:
        main = _atk.complete_headline(main, max(20, budget))
    title = prefix + main
    for _s, t2 in cands[1:]:
        if len(title) >= DAILY_TITLE_MAX_HARD - 25 or _near_dup(t2, cands[0][1]):
            break
        add = _daily_lower_first(t2)
        cand = f"{title}, а також {add}"
        if len(cand) <= DAILY_TITLE_MAX_HARD:
            title = cand
        break
    return title


_DAILY_RUBRIC_TITLE_RE = re.compile(
    r"^\s*(?:головне\s+за\s+(?:день|добу)|підсумки\s+дня|чим\s+жила|вечірнє\s+зведення|що\s+сталося\s+(?:в|у|на)|головні\s+події\s+дня|"
    r"(?:харківщина|одещина|дніпропетровщина)\s+за\s+день|хроніка\s+(?:дня|подій))",
    re.I)
_DAILY_OTHER_REGION_PREFIX = {
    "kharkiv": re.compile(r"одес|одещин|дніпр|дніпропетровщин", re.I),
    "odesa": re.compile(r"харк[іо]в|харківщин|дніпр|дніпропетровщин", re.I),
    "dnipro": re.compile(r"харк[іо]в|харківщин|одес|одещин", re.I),
}


def daily_title_problems(title: str, family: str, day, source: str) -> list[str]:
    """The chronicle title starts with a varied daily-roundup marker + colon, followed by the concrete top events."""
    probs = []
    t = (title or "").strip()
    if ":" not in t:
        probs.append("missing roundup prefix with colon")
    else:
        head, tail = t.split(":", 1)
        if not _DAILY_RUBRIC_TITLE_RE.search(head):
            probs.append("missing daily-roundup marker (e.g. Головне за день / Підсумки дня / Хроніка дня)")
        other_re = _DAILY_OTHER_REGION_PREFIX.get(family)
        if other_re and other_re.search(head):
            probs.append("wrong region in title prefix")
        tail = tail.strip()
        if len(tail) < 20 or re.fullmatch(r"хроніка\s+дня\.?", tail, re.I):
            probs.append("title tail too generic or short")
    if not (45 <= len(t) <= DAILY_TITLE_MAX_HARD) or len(t.split()) < 6:
        probs.append(f"title length {len(t)}")
    src_nums = _numbers(source) | {str(day.day)}
    bad = [x for x in _numbers(t) if x not in src_nums and (x.lstrip("0") or "0") not in src_nums]
    if bad:
        probs.append("title numbers not in input: " + ", ".join(bad))
    mm = media_mention(t)
    if mm:
        probs.append("title media name: " + mm)
    if re.search(r"[!?]|шок|сенсац|жах", t, re.I):
        probs.append("clickbait title")
    return probs


def daily_news_postcheck(paras: list[str], source: str, n_news: int) -> list[str]:
    probs = []
    text = "\n".join(paras)
    if len(paras) < min(n_news, DAILY_NEWS_MIN) or len(paras) > max(n_news + 1, 3 * n_news):
        probs.append(f"news paragraphs {len(paras)} for {n_news} events")
    src_nums = _numbers(source)
    bad = sorted(x for x in _numbers(text) if x not in src_nums and (x.lstrip("0") or "0") not in src_nums)
    if bad:
        probs.append("numbers not in input: " + ", ".join(bad))
    src_hm = {(int(a), int(b)) for a, b in (re.split(r"[:.]", t) for t in re.findall(r"\b\d{1,2}[:.]\d{2}\b", source))}
    for m in re.finditer(r"\b(\d{1,2}):(\d{2})\b", text):
        if (int(m.group(1)), int(m.group(2))) not in src_hm:
            probs.append("invented time: " + m.group(0))
    if re.search(r"[<>]|\*\*|^#", text, re.M):
        probs.append("markup")
    mm = media_mention(text)
    if mm:
        probs.append("media name: " + mm)
    fill = summary_filler_reason("", text)
    if fill:
        probs.append("filler: " + fill)
    if re.search(r"обстріл|атак|удар|шахед|дрон|ракет(?!к)", text, re.I) and not re.search(r"обстріл|атак|удар|шахед|дрон|ракет(?!к)", source, re.I):
        probs.append("attack wording in other news")
    return probs


def _daily_parse_json(out: str) -> dict | None:
    s = (out or "").strip()
    fence = chr(96) * 3
    if s.startswith(fence):
        s = re.sub(r"^json\s*", "", s[len(fence):], flags=re.I)
    if s.endswith(fence):
        s = s[:-len(fence)]
    try:
        data = json.loads(s.strip())
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except Exception:
            return None
    return data if isinstance(data, dict) else None


def _daily_paras_html(paras: list[str]) -> str:
    paras = [re.sub(r"^#+\s*", "", p.strip()).replace("**", "") for p in paras if p and p.strip()]
    return "\n".join(f"<p>{html.escape(p, quote=False)}</p>" for p in paras)


def compose_daily_body(attack_body: str | None, lead: str, news_html: str) -> str:
    parts = []
    if lead:
        parts.append(f"<p>{html.escape(lead.strip(), quote=False)}</p>")
    if attack_body:
        parts.append(attack_body.strip())
        if news_html:
            parts.append(f"<p><strong>{DAILY_OTHER_HEADER}</strong></p>")
    if news_html:
        parts.append(news_html.strip())
    return "\n".join(parts)


def daily_fallback_news_html(news: list[dict], family: str) -> str:
    out = []
    for d in news:
        tm = _item_dt(d).astimezone(KYIV).strftime("%H:%M")
        src = _daily_src_label(d, family)
        out.append(f"<p><strong>О {tm} повідомили:</strong> {html.escape(_daily_news_line(d), quote=False)}"
                   + (f" <em>({html.escape(src)})</em>" if src else "") + "</p>")
    return "\n".join(out)


def daily_fallback_lead(family: str, day) -> str:
    _city, obl = _CHRON_CITY.get(family, ("", "області"))
    return f"Головні місцеві новини {obl} за {day.day} {MONTHS_GEN[day.month - 1]} (00:00–20:00) за повідомленнями офіційних джерел."


def _daily_fact_sources(cs: list[dict], news: list[dict], pool: list[dict]) -> str:
    """Raw posts of ALL included items (attacks + merged follow-ups + other news) first, then same-day pool."""
    _svc.register(cs, news)
    return _source_posts_text(_fact_source_items(cs, pool if cs else [], news=news), limit=80)


def _daily_strip_marks(b: str) -> str:
    return (b or "").replace(DAILY_STRUCTURE_MARK + "\n", "", 1).replace(DAILY_HIER_MARK + "\n", "", 1)


def _daily_present(result, family: str, day, news: list[dict], has_att: bool, attacks: list[dict] | None = None):
    """Apply the 22.12 presentation (live headline + city-first hierarchy) to a (title, body) pair."""
    try:
        t, b = result
        t = apply_daily_title_variant(t, family, day)
        b2 = structure_daily_body(b, news, family, day, has_att, attacks)
        return t, _daily_strip_marks(b2)
    except Exception as exc:  # presentation must never lose the chronicle
        log.warning("daily digest presentation failed (%s)", type(exc).__name__)
        return tuple(result)



# ------------------------------------------------------------------ 29.12.2026: chronicle rescue (27.12: all three regions failed)
_CHRON_MONTHS_RE = None


def _chron_dates_in(text: str) -> set[tuple[int, int]]:
    months = "|".join(MONTHS_GEN)
    out = set()
    for m in re.finditer(r"\b(\d{1,2})\s+(" + months + r")\b", text or "", re.I):
        out.add((MONTHS_GEN.index(m.group(2).lower()) + 1, int(m.group(1))))
    for m in re.finditer(r"\b(\d{1,2})\.(\d{1,2})\.(20\d\d)\b", text or ""):
        out.add((int(m.group(2)), int(m.group(1))))
    return out


def _chron_event_places(cs: list[dict] | None, news: list[dict] | None) -> set[str]:
    places = set()
    for c in cs or []:
        rep = c.get("rep") or {}
        places |= _daily_places({"title": c.get("line") or "", "content_text": rep.get("content_text") or ""})
        for m in rep.get("_members") or []:
            places |= _daily_places(m)
    for d in news or []:
        places |= _daily_places(d)
    return {x for x in places if len(x) >= 4}


def chronicle_later_updates(cs: list[dict] | None, news: list[dict] | None, pool: list[dict] | None, day,
                            limit: int = 6) -> list[dict]:
    """Later official posts about the same events (any extraction status, e.g. a prosecutor's post marked duplicate)
    that date an event or add its circumstances. 27.12 Kharkiv: the prosecutor dated the Novopavlivka strike to
    26.12 ~22:10, but only the fact-checker saw that post."""
    places = _chron_event_places(cs, news)
    if not places or day is None:
        return []
    included = set()
    for d in news or []:
        included.add(id(d))
    for c in cs or []:
        rep = c.get("rep") or {}
        included.add(id(rep))
        for m in rep.get("_members") or []:
            included.add(id(m))
    out, seen = [], set()
    for d in pool or []:
        if id(d) in included:
            continue
        blob = " ".join(((d.get("title") or "") + " " + (d.get("content_text") or "")).split())
        low = blob.lower()
        if not any(pl in low for pl in places):
            continue
        if not (_chron_is_official(d) or "прокурат" in (d.get("publisher") or "").lower()):
            continue
        dates = _chron_dates_in(blob)
        prev = day - timedelta(days=1)
        # only the immediately preceding day/evening counts as an overnight clarification
        other_date = (prev.month, prev.day) in dates
        detail = re.search(r"за\s+даними\s+слідства|орієнтовно\s+о\s*\d|близько\s+\d{1,2}[:.]\d{2}", blob, re.I)
        if re.search(r"хвилин\w*\s+мовчання|вшануємо|бронюванн|світл\w*\s+пам", blob, re.I):
            continue
        if not re.search(r"удар|атак|обстріл|бпла|безпілот|влучи|влучан", blob, re.I):
            continue
        if re.search(r"постанов|кабінету\s+міністрів|допомог\w*\s+сім|зможуть\s+отримати", blob, re.I):
            continue
        if not (other_date or detail):
            continue
        k = blob[:160]
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    out.sort(key=lambda d: _item_dt(d) or datetime.min.replace(tzinfo=timezone.utc))
    return out[-limit:]


def chronicle_updates_text(updates: list[dict]) -> str:
    out = []
    for d in updates or []:
        dt = _item_dt(d)
        ts = dt.astimezone(KYIV).strftime("%d.%m %H:%M") if dt else ""
        txt = strip_media_attribution(" ".join((d.get("content_text") or d.get("title") or "").split()))[:1400]
        out.append(f"- опубліковано {ts} | {txt}")
    return "\n".join(out)


def casualty_total_unsafe(cs: list[dict] | None, pool: list[dict] | None, day, updates: list[dict] | None = None) -> bool:
    """True when the day's casualty total may include events of the previous day / night before 00:00 or figures for
    several regions: then the closing «Підсумок дня» with casualty figures is omitted."""
    if day is None:
        return False
    texts = []
    try:
        line_, tot_ = _chron_totals_text(pool or [], datetime(day.year, day.month, day.day, tzinfo=KYIV),
                                         datetime(day.year, day.month, day.day, 20, 0, tzinfo=KYIV), "", cs or [])
    except Exception:
        line_, tot_ = "", {}
    sen = (tot_ or {}).get("inj_sen") or ""
    if sen and (tot_ or {}).get("dead"):
        for d in pool or []:
            blob = " ".join((d.get("content_text") or "").split())
            if sen[:60] in blob:
                i = blob.find(sen[:60])
                ctx = blob[max(0, i - 700):i + 200].lower()
                if re.search(r"по\s+україні|в\s+україні|різних\s+регіон|кількох\s+регіон|по\s+всій\s+країні", ctx):
                    return True
                break
    for c in cs or []:
        rep = c.get("rep") or {}
        texts.append((c.get("line") or "") + " " + (rep.get("content_text") or ""))
        for m in rep.get("_members") or []:
            texts.append(m.get("content_text") or "")
    for d in updates or []:
        texts.append((d.get("title") or "") + " " + (d.get("content_text") or ""))
    places = _chron_event_places(cs, [])
    for t in texts:
        low = t.lower()
        if re.search(r"різних\s+регіон|кількох\s+регіон|по\s+україні|в\s+україні\s+загин|загалом\s+в\s+україні", low):
            return True
        for mo, dd in _chron_dates_in(t):
            if (mo, dd) != (day.month, day.day) and (mo < day.month or dd < day.day or mo > day.month):
                # an earlier date next to a strike/casualty statement
                if re.search(r"удар|атак|обстріл|загин|поран|постражд", low):
                    if not places or any(pl in low for pl in places):
                        return True
        if re.search(r"минулої\s+доби|протягом\s+доби|за\s+добу", low) and re.search(r"загин|поран|постражд", low):
            return True
    return False


def strip_casualty_total(body: str) -> str:
    """Drop closing «Підсумок дня: …» paragraphs that state casualty figures."""
    if not body or "Підсумок дня" not in body:
        return body
    def drop(m):
        plain = html.unescape(re.sub(r"<[^>]+>", " ", m.group(0)))
        if re.search(r"загин|поран|постражд|жертв", plain, re.I):
            return ""
        return m.group(0)
    return re.sub(r"<p>\s*(?:<strong>)?\s*Підсумок дня:.*?</p>\n?", drop, body, flags=re.S)


def _lr_drop_streets(text: str) -> str:
    """Cut street/address enumerations, keeping the communities and the time."""
    t = text or ""
    m = re.search(r",?\s*а\s+саме\s*:?", t, re.I)
    if m:
        head = t[:m.start()].rstrip(" ,;:")
        tail = t[m.end():]
        places = []
        for pm in re.finditer(r"(?:^|[\s;:])((?:с|м|смт)\.\s*[А-ЯІЇЄҐ][\w'’ʼ-]+(?:\s+[А-ЯІЇЄҐ][\w'’ʼ-]+)?)", tail):
            pl = " ".join(pm.group(1).split())
            if pl not in places:
                places.append(pl)
        t = head + ((" (" + ", ".join(places[:6]) + ")") if places else "") + "."
    # remaining "вул. X" fragments
    t = re.sub(r"(?:\s+(?:вул|пров|просп|бул|тупик|проїзд)\.?\s+[^.;:]+)+", "", t)
    t = re.sub(r"\s+([.,;:])", r"\1", t)
    return t.strip()


def _verbatim_sentences(d: dict, limit: int = 600) -> str:
    title = " ".join((d.get("title") or "").split()).strip(" .:-–—")
    text = " ".join((d.get("content_text") or "").split())
    if not text:
        text = title
    body = text
    if title and body.lower().startswith(title.lower()):
        body = body[len(title):].strip(" .:-–—") or body
    keep = []
    # open with the item's own headline when it names the event
    teaser = re.compile(r"^(?:ви\s+)?(?:прочитаєте|читайте|дивіться|деталі)\b.{0,40}(?:новинах|далі|нижче)", re.I)
    if title and len(title) >= 12 and not title.endswith("?") and not _DAILY_WEAK_TITLE_RE.search(title) \
            and not teaser.search(title):
        keep.append(title if title[-1:] in ".!?" else title + ".")
    for sen in _sentences(body):
        sen = strip_media_attribution(sen).strip(" .")
        if not sen or media_mention(sen):
            continue
        if re.search(r"підтрим|@\w|t\.me|https?://|надіслати\s+новину|підпис", sen, re.I):
            continue
        if keep and _near_dup(sen, keep[0]):
            continue
        # a teaser headline («Ви прочитаєте про це в новинах») is not the news
        if re.search(r"^(?:ви\s+)?(?:прочитаєте|читайте|дивіться|деталі)\b.{0,40}(?:новинах|далі|нижче)", sen, re.I):
            continue
        keep.append(sen if sen[-1:] in ".!?" else sen + ".")
        if len(" ".join(keep)) >= 260 or len(keep) >= 3:
            # do not stop on a sentence that announces an explanation («суть не в тому, що …»)
            if re.search(r"не в тому|полягає в|ось у чому", keep[-1], re.I) and len(keep) < 5:
                continue
            break
    out = _lr_drop_streets(" ".join(keep).strip())
    if len(out) > limit:
        cut = out[:limit]
        out = (cut.rsplit(". ", 1)[0] + ".") if ". " in cut else (keep[0] if keep else out)
        out = _lr_drop_streets(out)
    if out and out[0].islower():
        out = out[0].upper() + out[1:]
    return out


def _issue_named_items(issues: list[str], items: list[dict]) -> list[int]:
    blob = " ".join(issues or []).lower()
    hit = []
    for i, d in enumerate(items):
        if any(pl in blob for pl in _daily_places(d) if len(pl) >= 5):
            hit.append(i)
    return hit


def _lr_date_prefix(d: dict, updates: list[dict], day) -> str | None:
    """'' = event of this day; prefix = an official update dates this strike to the previous day;
    None = the text speaks of an earlier period and the date is not confirmed (leave the event out)."""
    own = " ".join(((d.get("title") or "") + " " + (d.get("content_text") or "")).split())
    low = own.lower()
    prev = day - timedelta(days=1)
    if re.search(r"минулої\s+доби|протягом\s+доби|упродовж\s+доби|за\s+добу|\bвчора\b", low):
        return None
    if (prev.month, prev.day) in _chron_dates_in(own) and re.search(r"удар|атак|обстріл|бпла|влучан", low):
        return None
    if re.search(r"удар|атак|обстріл|бпла|влучан", low):
        for u in updates or []:
            ub = " ".join(((u.get("title") or "") + " " + (u.get("content_text") or "")).split())
            if (prev.month, prev.day) not in _chron_dates_in(ub):
                continue
            names = [n.lower() for n in re.findall(r"(?:с\.|м\.|сел[оіуа]|міст[оіуа])\s*([А-ЯІЇЄҐ][\w'’-]+)", ub)]
            if any(n[:5] in low for n in names if len(n) >= 4):
                tm = re.search(r"(?:орієнтовно|близько)\s+о?\s*(\d{1,2}:\d{2})", ub)
                return f"{prev.day} {MONTHS_GEN[prev.month - 1]}" + (f", близько {tm.group(1)}" if tm else "")
    if re.search(r"минулої\s+доби|протягом\s+доби|упродовж\s+доби|за\s+добу|\bвчора\b", low):
        return None
    return ""


@_svc.scoped
def last_resort_chronicle(region: str, family: str, day, d0: datetime, start: datetime, src_pool: list[dict],
                          pool: list[dict], cs: list[dict] | None, issues: list[str] | None = None) -> tuple[str, str] | None:
    """Deterministic near-verbatim chronicle from the day's published local official events. Still fact-checked.
    Regular local events first; official attack posts only if fewer than two regular events."""
    regular, attacks = [], []
    for d in src_pool or []:
        if d.get("peer") or str(d.get("key") or "L").startswith("P:"):
            continue
        dt = _item_dt(d)
        if dt is None or not (d0 <= dt.astimezone(KYIV) < start):
            continue
        if not _chron_is_official(d):
            continue
        why = daily_news_reason(d, day, region)
        if why == "":
            regular.append(d)
        elif why == "attack":
            attacks.append(d)
    updates = chronicle_later_updates(cs, regular + attacks, pool, day)

    def pick(cands, limit):
        out = []
        for d in sorted(cands, key=lambda d: -_daily_score(d)):
            if len(_verbatim_sentences(d)) < 40:
                continue
            if _lr_date_prefix(d, updates, day) is None:
                continue
            if any(_daily_same_event(d, k) for k in out):
                continue
            out.append(d)
            if len(out) >= limit:
                break
        return out

    picked = pick(regular, 5)
    if len(picked) < 2:
        for d in pick(attacks, 3):
            if d not in picked and not any(_daily_same_event(d, k) for k in picked):
                picked.append(d)
    if issues:
        bad = set(_issue_named_items(issues, picked))
        if bad and len(picked) - len(bad) >= 1:
            log.warning("chronicle %s %s: dropping %d event(s) named by the fact-check", region, day.isoformat(), len(bad))
            picked = [d for i, d in enumerate(picked) if i not in bad]
    if not picked:
        log.warning("chronicle %s %s: last-resort chronicle has no safe local event; nothing emitted", region, day.isoformat())
        return None
    if not fact_check_active():
        return None
    picked.sort(key=lambda d: _item_dt(d))

    def render(items):
        paras = []
        for d in items:
            service = _svc.get(d)
            sen = _svc.render(service) if service else _verbatim_sentences(d)
            pre = _lr_date_prefix(d, updates, day)
            if pre and sen and not service:
                sen = f"{pre} " + sen[0].lower() + sen[1:]
            paras.append(sen)
        prefix = daily_title_prefix(family, day)
        if not any(daily_event_scope(d, family) == "city" for d in items):
            obl_name = {"kharkiv": "Харківщині", "odesa": "Одещині", "dnipro": "Дніпропетровщині"}.get(family)
            if obl_name:
                prefix = f"Підсумки дня на {obl_name}, {day.day} {MONTHS_GEN[day.month - 1]}: "
        base = next((d for d in items if daily_news_reason(d, day, region) == ""), items[0])
        if _svc.get(base) and _svc.strong([], items):
            base = max((d for d in items if not _svc.get(d)), key=_daily_score)
        if _svc.get(base):
            main = _svc.headline(_svc.get(base))
        else:
            main = _daily_lower_first((_daily_headline_clean(base.get("title") or "") or _verbatim_sentences(base)).rstrip(".!"))
        title = prefix + main
        if len(title) > DAILY_TITLE_MAX_HARD or "…" in title or "..." in title:
            title = _atk.repair_title(title, family, day, daily_title_prefix(family, day) + "основні події дня")
        if len(items) == 1:
            body = _daily_paras_html(paras)
        else:
            body = _daily_paras_html(paras)
        return title, _daily_strip_marks(structure_daily_body(body, items, family, day, False))

    up_txt = chronicle_updates_text(updates)
    title, body = render(picked)
    src = _daily_fact_sources(cs or [], picked, pool) + (("\n\nОФІЦІЙНІ УТОЧНЕННЯ:\n" + up_txt) if up_txt else "")
    ok, iss = run_fact_check("daily", title, body, src)
    if ok:
        log.info("chronicle %s %s: last-resort verbatim chronicle passed fact-check (%d events)",
                 region, day.isoformat(), len(picked))
        return title, body
    bad = set(_issue_named_items(iss, picked))
    if bad and len(picked) - len(bad) >= 1:
        rest = [d for i, d in enumerate(picked) if i not in bad]
        log.warning("chronicle %s %s: last-resort rejected (%s); retrying without %d named event(s)",
                    region, day.isoformat(), "; ".join(iss)[:200], len(bad))
        title2, body2 = render(rest)
        ok2, iss2 = run_fact_check("daily", title2, body2, _daily_fact_sources(cs or [], rest, pool))
        if ok2:
            return title2, body2
        iss = iss2
    log.warning("chronicle %s %s: last-resort chronicle failed AI fact-check (%s); nothing emitted",
                region, day.isoformat(), "; ".join(iss)[:300])
    return None


@_svc.scoped
def build_daily_article(region: str, family: str, day, cs: list[dict] | None, attack_body: str | None,
                        news: list[dict], pool: list[dict], conn=None) -> tuple[str, str] | None:
    """AI title + «Інші головні події дня» (or the news-only digest), checked by the post-check and the strict
    fail-closed AI fact-check (kind "daily") over the whole item. None -> the caller uses the deterministic fallback."""
    import os

    if os.environ.get("CHRONICLE_AI", "1") == "0":
        return None
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("CHRONICLE_AI_TEST"):
        return None
    dstr = f"{day.day} {MONTHS_GEN[day.month - 1]}"
    prefix = daily_title_prefix(family, day)
    city, obl = _CHRON_CITY.get(family, ("місті", "області"))
    news_facts = _daily_news_facts(news, family)
    attack_text = _plain(attack_body or "") if cs else ""
    updates = chronicle_later_updates(cs, news, pool, day)
    updates_txt = chronicle_updates_text(updates)
    source = news_facts + " " + attack_text + f" {dstr} {day.year}" + (" " + updates_txt if updates_txt else "")
    strict = fact_check_active()
    base_key = ("fc1-" if strict else "") + "daily-ai:" + region + ":" + day.isoformat()
    key = _svc.cache_key(base_key, cs, news)
    service_context = _svc.context_text(cs, news)
    if service_context:
        source += " " + service_context
    if key in _CHRON_AI_MEM and _CHRON_AI_MEM[key]:
        return _daily_present(tuple(json.loads(_CHRON_AI_MEM[key])), family, day, news, bool(cs and attack_body), cs)
    cached = _cache_get(conn, key)
    if not (cached and cached[1]) and strict and key == base_key:
        legacy = _cache_latest_prefix(conn, "fc1-daily-ai:" + region + ":" + day.isoformat() + ":")
        if legacy and legacy[1]:
            cached = ("daily-ai", legacy[1])
            _cache_put(conn, key, "daily-ai", legacy[1])
    if cached and cached[1]:
        try:
            t_, b_ = json.loads(cached[1])
            _CHRON_AI_MEM[key] = cached[1]
            return _daily_present((t_, b_), family, day, news, bool(cs and attack_body), cs)
        except Exception:
            pass
    if not os.environ.get("OPENAI_API_KEY"):
        log.warning("daily chronicle AI: OPENAI_API_KEY is not set; using the fallback")
        return None
    has_att = bool(cs and attack_body)
    prompt = (
        "Ти редактор регіональних новин. Склади українською мовою вечірню хроніку дня "
        f"({dstr}, з 00:00 до 20:00) для читачів {obl} СУВОРО лише з наведених фактів — як цілісну новину, "
        "а не як список чи рубрику.\n"
        + ("Блок про обстріли вже написано (див. «ОБСТРІЛИ ДНЯ» нижче) — його НЕ переписуй і НЕ повторюй; "
           "напиши лише заголовок, лід і абзаци про інші події.\n" if has_att else
           ("Серед подій дня є повідомлення про атаку — подай його як окрему подію за його джерелом; інших атак чи тривог не додавай.\n"
            if any(d.get("_lone_attack") for d in news) else
            "Обстрілів за цей день у підсумку немає — не згадуй атак, обстрілів чи тривог взагалі. Хроніку все одно склади "
            "зі звичайних місцевих подій дня.\n"))
        + "Поверни ЛИШЕ JSON без markdown: {\"title\": \"...\", \"lead\": \"...\", \"news\": [\"абзац 1\", ...]}\n"
        f"1. title — заголовок вечірнього підсумку дня з варіативним маркером рубрики на початку (почни з «{prefix}» "
        f"або іншого природного варіанту зі списку: «" + "», «".join(daily_title_prefixes(family, day)[:4]) + "»), "
        "а після двокрапки — конкретні головні події дня"
        + (" (якщо головне — обстріли міста чи області, назви саме їх і головний наслідок)" if has_att else "") +
        ", загалом 60–155 символів, без знаків оклику й питання, без клікбейту, лише факти з наведених даних. "
        "Подію поза обласним центром називай з її населеним пунктом. "
        f"Приклад стилю: «{prefix}обстріли міста та області, пошкодження інфраструктури та зміни руху транспорту».\n"
        f"2. lead — щільний вступний абзац із 2–3 речень, що дає головне за день у {city} та області: головна подія, "
        "де саме, ключові цифри (постраждалі, пошкодження) і найважливіші наслідки, без нових фактів і без загальних фраз.\n"
        + f"3. news — рівно {len(news)} абзаців, по одному на кожну подію з переліку «ІНШІ ПОДІЇ», у тому самому порядку "
        "(порядок і розділи потім розставить редакційна система: спочатку події в обласному центрі, потім головна подія "
        "в області, потім решта області та наслідки; всередині кожного блоку — за часом). "
        "Кожен абзац — 1–3 речення, але змістовно й повніше за телеграфний рядок: що сталося, де саме (місто/громада/район — "
        "точно як у джерелі), усі конкретні цифри, кількість постраждалих, пошкодження й наслідки, хто повідомив "
        "(атрибуція за посадою/назвою органу в правильному відмінку, якщо джерело вказане; якщо «офіційне не названо» — без атрибуції). "
        "Без води, повторів і оцінок.\n"
        "Правила точності:\n"
        "- Нічого не вигадуй: жодних нових чисел, дат, часу, місць, імен, сум, статей кодексу чи наслідків. Не змішуй різні події в одну.\n"
        f"- Якщо джерело не вказує, коли сталася подія, НЕ стверджуй, що вона сталася {dstr}: пиши «{dstr} повідомили, що…», "
        "«поліція повідомила…». Час публікації не є часом події. Якщо джерело прямо називає час події "
        "(«о 15:12», «близько 08:30»), подай його саме так.\n"
        "- Події з майбутньою датою (наприклад, зміни маршрутів чи відключення наступного дня) подавай як анонс із точною датою з джерела.\n"
        "- Якщо офіційне уточнення відносить подію до попереднього дня чи ночі (наприклад, «26 грудня орієнтовно о 22:10»), "
        "вкажи цю справжню дату й час. Якщо дату такої події підтвердити не можна, не подавай її як подію цього дня.\n"
        "- Не додавай загальний підсумок загиблих і поранених за день, якщо цифри стосуються попередньої доби, ночі перед цим днем або інших регіонів.\n"
        "- Для підозр і справ, де немає вироку, зберігай презумпцію невинуватості («підозрюють», «повідомили про підозру»).\n"
        "- Не пиши порожніх фраз («інформація уточнюється», «деталі уточнюються», «наслідки уточнюються», «наслідки уточнювали»).\n"
        "- НЕ називай медіа, видань, сайтів чи телеканалів; без підпису редакції.\n\n"
        + (f"ОБСТРІЛИ ДНЯ (вже написаний блок, для заголовка й ліда):\n{attack_text[:3500]}\n\n" if has_att else "")
        + f"ІНШІ ПОДІЇ ({len(news)}):\n{news_facts}"
        + (f"\n\nОФІЦІЙНІ УТОЧНЕННЯ (пізніші повідомлення про ті самі події, зокрема дата й час події):\n{updates_txt}" if updates_txt else "")
    )
    fc_sources = _daily_fact_sources(cs or [], news, pool)
    if updates_txt and updates_txt not in fc_sources:
        fc_sources = fc_sources + "\n\nОФІЦІЙНІ УТОЧНЕННЯ:\n" + updates_txt
    if service_context:
        prompt += "\n\n" + service_context
    feedback = ""
    result = None
    for attempt in range(3):
        try:
            out = _chron_ai_call(prompt + feedback)
        except Exception as exc:
            log.warning("daily chronicle AI: LLM unavailable (%s)", type(exc).__name__)
            break
        data = _daily_parse_json(out or "")
        if not data:
            feedback = "\n\nПопередня відповідь не була коректним JSON. Поверни лише JSON."
            continue
        title = " ".join(str(data.get("title") or "").split())
        lead = " ".join(str(data.get("lead") or "").split())
        paras = [" ".join(str(p).split()) for p in (data.get("news") or []) if str(p).strip()] if isinstance(data.get("news"), list) else []
        num_src = news_facts + f" {dstr} {day.year}" + (" " + updates_txt if updates_txt else "")  # «17 грудня повідомили…» is allowed
        probs = daily_title_problems(title, family, day, source) + daily_news_postcheck(paras, num_src, len(news))
        if service_context:
            num_src += " " + service_context
            probs = daily_title_problems(title, family, day, source) + daily_news_postcheck(paras, num_src, len(news))
            probs += _svc.problems(title, lead, paras, cs, news)
            if _svc.strong(cs, news):
                if _svc.starts_with_service(title.split(":", 1)[-1], cs, news):
                    title = daily_fallback_title(family, day, cs, news)
                    probs = [x for x in probs if not x.startswith("title ")]
                if _svc.starts_with_service(lead, cs, news):
                    probs.append("почни лід з важливішої реальної події, не із сервісного анонсу")
        lead_src = source if has_att else num_src
        if len(lead) < 40:
            probs.append("lead missing")
        probs += [p for p in daily_news_postcheck([lead], lead_src, 1) if not p.startswith("news paragraphs")]
        if probs:
            log.warning("daily chronicle AI: attempt %d rejected (%s)", attempt + 1, "; ".join(probs)[:300])
            feedback = "\n\nПопередня спроба мала такі недоліки, виправ їх: " + "; ".join(probs)[:600]
            continue
        body = compose_daily_body(attack_body if has_att else None, lead, _daily_paras_html(paras))
        if strict:
            ok, issues = run_fact_check("daily", title, body, fc_sources)
            if not ok:
                log.warning("daily chronicle AI: fact-check rejected attempt %d (%s)", attempt + 1, "; ".join(issues)[:300])
                _DAILY_FC_REJECT[(region, day.isoformat())] = {"issues": list(issues), "title": title, "body": body}
                feedback = ("\n\nФАКТЧЕКІНГ ВІДХИЛИВ ПОПЕРЕДНІЙ ВАРІАНТ. Виправ ці проблеми і пиши лише те, що прямо є в "
                            "джерелах: " + ("; ".join(issues) or "fact-check rejected")[:800])
                if attempt >= 1:
                    break  # one regeneration after a fact-check rejection, then fail closed
                continue
        result = (title, body)
        break
    _CHRON_AI_MEM[key] = json.dumps(result, ensure_ascii=False) if result else None
    if result:
        _cache_put(conn, key, "daily-ai", json.dumps(result, ensure_ascii=False))
        return _daily_present(result, family, day, news, has_att, cs)
    return result


def _adopt_existing_chronicle(conn, region: str, family: str, now: datetime, cfg: dict | None,
                             repo_root: Path | None) -> None:
    """Before generating: if this evening's chronicle is not frozen in state yet, freeze the copy already published in
    the region's feed, else rebuild it (no AI) from the newest fact-checked AI daily article stored earlier today."""
    win = _chron_window(now)
    if win is None or conn is None:
        return
    day, _d0, start = win
    if _chron_frozen_get(conn, region, day) is not None:
        return
    link = f"{SITE}/{region}/chronicle/{day.isoformat()}"
    try:
        if repo_root is not None:
            import xml.etree.ElementTree as ET
            path = Path(repo_root) / region / "news_feed.xml"
            if path.exists():
                for it in ET.parse(path).getroot().iter("item"):
                    if (it.findtext("link") or "").strip() != link:
                        continue
                    body = it.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or it.findtext("description") or ""
                    title = it.findtext("title") or ""
                    if not (title and body):
                        break
                    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())
                    enc = it.find("enclosure")
                    lead = enc.get("url") if enc is not None else ""
                    row = _synthetic_row(title, link, start, body, text, lead, "", "", 0, "high", "chronicle")
                    imgs = []
                    for u in ([lead] if lead else []) + re.findall(r'<img[^>]+src="([^"]+)"', body):
                        u = html.unescape(u)
                        if u not in imgs:
                            imgs.append(u)
                    for m in it.findall("{http://search.yahoo.com/mrss/}content"):
                        u = m.get("url")
                        if u and u not in imgs:
                            imgs.append(u)
                    row["images_json"] = json.dumps(imgs)
                    row["images"] = imgs
                    row["frozen"] = True
                    _chron_frozen_put(conn, region, day, row)
                    log.info("chronicle %s %s: adopted the already published item as frozen", region, day.isoformat())
                    return
    except Exception as exc:
        log.warning("chronicle %s: published copy unreadable (%s)", region, type(exc).__name__)
    legacy = _legacy_daily_ai(conn, region, day)
    if legacy:
        title, b = legacy
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", b)).split())
        row = _synthetic_row(title, link, start, b, text, "", "", "", 0, "high", "chronicle")
        row = _finish_row(row, [], cfg or {}, region)
        row["frozen"] = True
        _chron_frozen_put(conn, region, day, row)
        log.info("chronicle %s %s: restored from the fact-checked AI article cached earlier today", region, day.isoformat())


# ------------------------------------------------------------------ chronicle photos inline under their events (19.12.2026)
# 19.12 user: photos of the 20:00 chronicle must stand under the paragraph of their own event, with a factual
# Ukrainian caption, instead of one uncaptioned photo on top and a pile of uncaptioned photos at the bottom.
CHRONICLE_INLINE_PHOTOS_MAX = 5
CHRONICLE_INLINE_MARK = "<figure><img alt="
_CHRON_ATTACK_WORDS = re.compile(r"обстріл|атак|удар|влучан|БпЛА|БПЛА|безпілотник|дрон|«Шахед|шахед|ракет(?!к)|КАБ|авіабомб|"
                                r"артилер|вибух", re.I)

_CHRON_PHOTO_STOP = set("""
    який яка яке які цього цієї цьому після перед через також було були буде бути того тому коли якщо щоб
    повідомив повідомила повідомили повідомляє повідомило повідомляли за даними словами області область
    харків харкова харкові харківщині харківщину харківської харківська одеса одеси одесі одещини одещину
    одеської одеська дніпро дніпра дніпрі дніпропетровщини дніпропетровській дніпропетровська регіоні
    грудня листопада січня лютого березня квітня травня червня липня серпня вересня жовтня сьогодні учора вчора
    міста місті місто однієї одного людина людини людей відомо стали стало через цього року років
    російські росія росіяни росіян внаслідок унаслідок голова голови начальник начальника військової адміністрації
""".split())


def _chron_photo_tokens(text: str) -> set[str]:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or "")).lower().replace("’", "'")
    out = set()
    for w in re.findall(r"[a-zа-яіїєґ']+|\d+", text):
        if w.isdigit():
            if len(w) <= 4 and not (1900 <= int(w) <= 2100):
                out.add("#" + w)
            continue
        if len(w) < 4 or w in _CHRON_PHOTO_STOP:
            continue
        out.add(w[:5] if len(w) > 5 else w)
    return out


def _chron_event_photo(d: dict) -> str:
    """First mirrored photo of one source event (the event itself, then its merged copies), or ''."""
    got = _mirror_images([d], limit=1)
    return got[0] if got else ""


# genitive -> nominative for institution names used as photo credits («Фото: …»)
_CHRON_GEN_NOUNS = {
    "адміністрації": "адміністрація", "ради": "рада", "міськради": "міськрада", "прокуратури": "прокуратура",
    "поліції": "поліція", "служби": "служба", "філії": "філія", "громади": "громада", "зоопарку": "зоопарк",
    "парку": "парк", "виконкому": "виконком", "укрзалізниці": "укрзалізниця",
    "обленерго": "обленерго",
}
_CHRON_GEN_PREFIX = {"виконкому": "виконком", "департаменту": "департамент", "офісу": "офіс",
                    "управління": "управління"}
_CHRON_GEN_KEEP = {  # genitive-looking words that are already nominative / must stay
    "управління", "угруповання", "об'єднання", "обʼєднання", "підприємство",
}


def _chron_nom_adj(w: str) -> str:
    lw = w.lower()
    for g, n in (("цької", "цька"), ("ської", "ська"), ("зької", "зька"), ("цького", "цький"),
                 ("ського", "ський"), ("зького", "зький"), ("ої", "а"), ("ого", "ий")):
        if lw.endswith(g) and len(lw) > len(g) + 1:
            return w[: len(w) - len(g)] + n
    return w


def _chron_nom_first(w: str) -> str:
    if w in _CHRON_FIRST_NAMES:
        return _CHRON_FIRST_NAMES[w]
    if re.search(r"[бвгджзклмнпрстфхцчшщ]и$", w.lower()) and w[:1].isupper():
        return w[:-1] + "а"  # Галини -> Галина, Тетяни -> Тетяна
    return _nom_first_name(w)


_CHRON_FIRST_NAMES = {
    "Миколи": "Микола", "Сергія": "Сергій", "Андрія": "Андрій", "Василя": "Василь", "Юрія": "Юрій",
    "Віталія": "Віталій", "Анатолія": "Анатолій", "Григорія": "Григорій", "Валерія": "Валерій",
    "Геннадія": "Геннадій", "Аркадія": "Аркадій", "Іллі": "Ілля", "Кузьми": "Кузьма", "Луки": "Лука",
    "Сави": "Сава", "Олексія": "Олексій", "Дмитра": "Дмитро", "Павла": "Павло", "Олега": "Олег",
}


def _chron_nom_surname(w: str) -> str:
    lw = w.lower()
    if lw.endswith("ої") and len(lw) > 4:
        return w[:-2] + "а"  # Мінаєвої -> Мінаєва, Ковальської -> Ковальська
    if re.search(r"(?:ського|цького|зького)$", lw):
        return w[:-3] + "ий"
    if lw.endswith("жі") or lw.endswith("чі") or lw.endswith("ші") or lw.endswith("щі"):
        return w[:-1] + "а"  # Ганжі -> Ганжа
    return _nom_surname(w)


def chronicle_source_nominative(label: str) -> str:
    """Photo-credit source label in the nominative case.

    «Харківської обласної прокуратури» -> «Харківська обласна прокуратура»;
    «начальника Дніпропетровської ОВА Олександра Ганжі» -> «начальник Дніпропетровської ОВА Олександр Ганжа»;
    «Златопільського міського голови Миколи Бакшеєва» -> «Златопільський міський голова Микола Бакшеєв»."""
    s = " ".join((label or "").split())
    if not s:
        return s
    words = s.split()
    low = [w.lower().strip(",") for w in words]
    # a leading role in genitive (channel named after a person: «міського голови …», «начальника … ОВА …»)
    person_role = low[0] not in _CHRON_GEN_PREFIX and any(w in _GEN_NOUN for w in low[:3])
    if person_role:
        # nominative_label handles roles; then fix names it leaves in genitive
        base = nominative_label(s) or s
        bw = base.split()
        # find the role word
        ri = next((k for k, w in enumerate(bw) if w.lower() in set(_GEN_NOUN.values()) | set(_GEN_NOUN)), None)
        if ri is not None:
            tail = bw[ri + 1:]
            caps = [k for k, w in enumerate(tail) if w[:1].isupper()]
            if len(caps) >= 2 and caps[-1] == caps[-2] + 1:
                a, b = caps[-2], caps[-1]
                tail[a] = _chron_nom_first(tail[a])
                tail[b] = _chron_nom_surname(tail[b])
            bw[ri + 1:] = tail
        res = " ".join(bw)
        return res[:1].upper() + res[1:] if s[:1].isupper() else res
    # institution in genitive: «<adj gen> … <noun gen> [tail]»
    noun_idx = None
    for k, w in enumerate(low):
        if w in _CHRON_GEN_NOUNS and k > 0:
            noun_idx = k
            break
    if low[0] in _CHRON_GEN_PREFIX or noun_idx is not None:
        out = list(words)
        if low[0] in _CHRON_GEN_PREFIX:
            out[0] = _CHRON_GEN_PREFIX[low[0]]
            # «виконкому Люботинської міської ради»: the council stays in the genitive
        elif noun_idx is not None:
            for k in range(noun_idx):
                out[k] = _chron_nom_adj(out[k])
            wn = words[noun_idx]
            out[noun_idx] = _CHRON_GEN_NOUNS[low[noun_idx]] + wn[len(wn.rstrip(",")):]
        # «філії «Газмережі»» -> keep quoted name; nothing else to change
        res = " ".join(out)
        return res[:1].upper() + res[1:]
    # single genitive noun without adjectives: «Служби безпеки України», «Укрзалізниці», «поліції охорони …»
    if low[0] in _CHRON_GEN_NOUNS:
        out = list(words)
        out[0] = _CHRON_GEN_NOUNS[low[0]]
        res = " ".join(out)
        return res[:1].upper() + res[1:]
    return s


def _chron_photo_source(d: dict, family: str) -> str:
    """Ukrainian name of the source whose photo is used (official channel owner), for «Фото: …»."""
    members = [d] + list(d.get("_members", []) or [])
    pick = d
    for m in members:
        if m.get("lead_image") or (m.get("images_json") or "[]") not in ("", "[]"):
            pick = m
            break
    pub = " ".join((pick.get("publisher") or "").split())
    pub = re.sub(r"^(?:Telegram-канал|Сайт|Фейсбук-сторінка|Facebook-сторінка)\s+", "", pub, flags=re.I)
    pub = pub.strip()
    if pub.lower().startswith("telegram-канал") or not pub or pub == (pick.get("feed_id") or ""):
        return ""
    m = re.match(r"^«([^»]+)»\s*\((.+)\)$", pub)
    if m:  # «Одеса. Офіційно» (Одеська міська рада та МВА)
        pub = m.group(2).strip()
    else:
        m = re.match(r"^«([^»]+)»\s+(\S.*)$", pub)
        if m:  # «Дніпро. Офіційно» Дніпровської міської ради
            pub = m.group(2).strip()
    pub = re.sub(r"\s*\((?:новини[^)]*)\)$", "", pub).strip()
    pub = re.sub(r"^пресслужби\s+", "", pub, flags=re.I)
    pub = re.sub(r"^новини\s+", "", pub, flags=re.I)
    try:
        pub = chronicle_source_nominative(pub) or pub
    except Exception:
        pass
    pub = pub.strip(" .,:;\"")
    if pub.count("«") > pub.count("»"):
        pub += "»"
    if len(pub) > 90 or re.search(r"[ыэъё]", pub, re.I):
        return ""
    return pub


def _chron_strip_quotes(t: str) -> str:
    """Trim edge punctuation/quotes but keep a closing «…» of a quoted name at the end."""
    t = t.strip()
    while t and t[0] in "\"«»":
        t = t[1:].lstrip()
    while t and t[-1] in " .,:;\"«»":
        if t[-1] == "»" and t.count("«") >= t.count("»"):
            break
        t = t[:-1].rstrip()
    if t.count("«") > t.count("»"):
        t += "»"
    return t


def _chron_sentence_case(t: str) -> str:
    """ALL-CAPS telegram headline -> sentence case, keeping abbreviations and «м. X» names capitalised."""
    words = t.split()
    out = []
    for i, w in enumerate(words):
        core = w.strip("«»\"(),.:;!?")
        if core and core.isupper() and len(core) <= 4 and core.isalpha():
            out.append(w)  # БПЛА, ДСНС, КП, МВА…
            continue
        lw = w.lower()
        prev = words[i - 1].lower() if i else ""
        if i and prev in ("м.", "с.", "смт", "смт."):
            j = next((k for k, ch in enumerate(lw) if ch.isalpha()), None)
            if j is not None:
                lw = lw[:j] + lw[j].upper() + lw[j + 1:]
        out.append(lw)
    t = " ".join(out)
    for i, ch in enumerate(t):
        if ch.isalpha():
            return t[:i] + ch.upper() + t[i + 1:]
    return t


def _chron_photo_title(d: dict) -> str:
    t = " ".join(html.unescape(d.get("title") or "").split())
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200d\u2190-\u21FF\u25A0-\u25FF\u203C\u2049]", " ", t)
    t = re.sub(r"(?:https?://|t\.me/)\S+", " ", t)
    t = re.sub(r"(^|\s)#\S+", " ", t)
    t = strip_media_attribution(t) or t
    t = " ".join(t.split()).strip(" .!?:;–—-|")
    t = _chron_strip_quotes(t)
    letters = [ch for ch in t if ch.isalpha()]
    if letters and sum(ch.isupper() for ch in letters) / len(letters) > 0.7:
        t = _chron_sentence_case(t)
    t = re.sub(r"(^|[\s«\"(])(росія|росії|росію|росією|рф)(?=[\s,.!?:;»\")]|$)",
               lambda m: m.group(1) + m.group(2)[:1].upper() + m.group(2)[1:], t)
    if t.endswith("...") or t.endswith("…"):
        t = t.rstrip(".…").rsplit(" ", 1)[0].rstrip(" ,;:—–-")
    # a headline "Short lead: long detail" -> keep the informative part only if too long
    if len(t) > 110 and ":" in t:
        a, b = t.split(":", 1)
        t = b.strip() if len(b.strip()) >= 30 else a.strip()
        t = t[:1].upper() + t[1:]
    if len(t) > 110:
        t = _atk.complete_headline(t, 110)
    if t:
        t = t[:1].upper() + t[1:]
    return t


def chronicle_photo_caption(d: dict, family: str) -> str:
    title = _chron_photo_title(d)
    src = _chron_photo_source(d, family)
    if title and src:
        cap = f"{title.rstrip('.…') + ('…' if title.endswith('…') else '')}. Фото: {src}"
        if title.endswith("…"):
            cap = f"{title} Фото: {src}"
    elif title:
        cap = title if title.endswith("…") else title + "."
    elif src:
        cap = f"Фото: {src}"
    else:
        cap = ""
    return cap


def _chron_figure(url: str, caption: str) -> str:
    c = html.escape(caption, quote=True)
    return (f'<figure><img alt="{c}" src="{html.escape(url, quote=True)}"/>'
            f"<figcaption>{html.escape(caption, quote=False)}</figcaption></figure>")


def _chron_is_bare_img(block: str) -> bool:
    return bool(re.fullmatch(r"\s*(?:<p>\s*)?<img\b[^>]*>\s*(?:</p>)?\s*", block))


def _chron_para_kind(block: str, idx: int) -> str:
    inner = re.sub(r"<[^>]+>", "", block).strip()
    if re.fullmatch(r"\s*<p>\s*<strong>[^<>]{3,80}</strong>\s*</p>\s*", block):
        return "header"
    if _daily_is_section_block(block):
        return "header"
    if inner.startswith("Підсумок дня"):
        return "summary"
    return "text"


def _chron_positional_ok(items: list[dict], idxs: list[int], texts: list[str], regrouped: bool, attacks: bool) -> bool:
    """True when paragraph idxs[k] tells items[k] (content check), so positional photo mapping is safe."""
    if len(idxs) != len(items) or not items:
        return len(idxs) == len(items)
    src = [_chron_photo_tokens((d.get("title") or "") + " " + " ".join(_sentences(d.get("content_text") or "")[:4]))
           for d in items]
    order = []
    for i in idxs:
        t = _chron_photo_tokens(texts[i])
        scores = [len(t & s_) for s_ in src]
        best = max(scores) if scores else 0
        order.append(scores.index(best) if best >= 2 and scores.count(best) == 1 else -1)
    known = [k for k in order if k >= 0]
    if any(k >= 0 and k != j for j, k in enumerate(order)):
        return False
    if not known and regrouped:
        return False
    return True


def place_chronicle_photos(body: str, attacks: list[dict], news: list[dict], family: str,
                           lead: str = "") -> tuple[str, list[str]]:
    """Put each event's photo (captioned <figure>) right after the paragraph that tells that event.

    attacks: chronicle attack clusters (dicts with "rep"), news: the «Інші головні події дня» source items, both in
    chronicle order. Returns (new body, inline photo URLs in document order). Unmatched photos are dropped."""
    body = (body or "").replace(DAILY_STRUCTURE_MARK, "").strip()
    blocks = [b for b in (x.strip() for x in body.split("\n")) if b and not _chron_is_bare_img(b)]
    if not blocks:
        return body, []
    texts = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", b)).split()) for b in blocks]
    kinds = [_chron_para_kind(b, i) for i, b in enumerate(blocks)]
    hdr = next((i for i, b in enumerate(blocks) if DAILY_OTHER_HEADER in texts[i] and kinds[i] == "header"), None)
    attacks = [c for c in (attacks or []) if c.get("rep")]
    news = list(news or [])
    if attacks and hdr is None:
        # the attacks block may have been dropped from today's chronicle (events-only digest after a failed
        # fact-check): then the whole body is «other events» and must be matched against the news items
        summ = next((i for i, t in enumerate(texts) if t.startswith("Підсумок дня")), None)
        looks_attacks = texts[0].startswith("Хроніка обстрілів") or any(_CHRON_ATTACK_WORDS.search(texts[i])
                                                                        for i in range(0, summ + 1 if summ is not None else len(texts)))
        if not looks_attacks:
            attacks = []
    # candidate paragraphs per section
    if attacks:
        att_idx = list(range(0, hdr if hdr is not None else len(blocks)))
    else:
        att_idx = []
    if hdr is not None:
        news_idx = list(range(hdr + 1, len(blocks)))
    elif not attacks:
        news_idx = list(range(len(blocks)))
    else:
        news_idx = []
    news_idx = [i for i in news_idx if kinds[i] == "text"]
    att_idx = [i for i in att_idx if kinds[i] == "text"]

    def detail_only(idxs: list[int], n_events: int, fallback_intro: str = "") -> list[int]:
        # skip the intro/lead paragraph (and a trailing day total) so photos go under detailed event paragraphs
        if len(idxs) > n_events and idxs:
            first = texts[idxs[0]]
            if len(idxs) - 1 >= n_events or not re.match(r"^(?:\d\d:\d\d|О \d\d:\d\d повідомили)", first):
                idxs = idxs[1:]
        return idxs

    news_idx = detail_only(news_idx, len(news)) if news else news_idx
    if att_idx:
        if len(att_idx) > 1:
            att_idx = att_idx[1:]  # lead / intro line of the attacks block
        summ = next((k for k, i in enumerate(att_idx) if kinds[i] == "summary"), None)
        if summ is not None:
            att_idx = att_idx[:summ]  # «Підсумок дня» never gets a photo

    placements: dict[int, list[tuple[str, str]]] = {}
    used_urls: list[str] = []

    _TIME_LINE = re.compile(r"^(?:\d\d:\d\d|О \d\d:\d\d повідомили|Уранці|Зранку|Вранці|Удень|Вдень|Увечері|Ввечері)")

    def assign(events: list[tuple[int, dict, str]], n_all: int, idxs: list[int], positional: bool) -> None:
        """events: (index of the event in its section, source item, photo)."""
        taken: set[int] = set()
        pending = []
        if positional and len(idxs) == n_all:
            for k, d, photo in events:
                if k < len(idxs):
                    placements.setdefault(idxs[k], []).append((photo, chronicle_photo_caption(d, family)))
                    taken.add(idxs[k])
            return
        pending = [(d, photo) for _k, d, photo in events]
        for d, photo in pending:
            src_tok = _chron_photo_tokens((d.get("title") or "") + " " + " ".join(
                _sentences(d.get("content_text") or "")[:3]))
            scored = []
            for i in idxs:
                if i in taken:
                    continue
                pt = _chron_photo_tokens(texts[i])
                inter = src_tok & pt
                s_ = len(inter) / max(1, min(len(src_tok), len(pt))) ** 0.5 if (src_tok and pt) else 0.0
                if len(inter) < 2:
                    s_ = 0.0
                scored.append((s_, i))
            scored.sort(reverse=True)
            if not scored or scored[0][0] < 0.9:
                continue  # not confident: drop rather than dump
            if len(scored) > 1 and scored[0][0] < scored[1][0] * 1.25:
                continue
            best = scored[0][1]
            placements.setdefault(best, []).append((photo, chronicle_photo_caption(d, family)))
            taken.add(best)

    def events_with_photos(items: list[dict]) -> list[tuple[int, dict, str]]:
        out, seen = [], set()
        for k, d in enumerate(items):
            p_ = _chron_event_photo(d)
            if not p_ or p_ in seen:
                continue
            seen.add(p_)
            out.append((k, d, p_))
        return out

    att_reps = [c["rep"] for c in attacks]
    att_events = events_with_photos(att_reps)
    news_events = events_with_photos(news)
    news_events = [(k, d, p_) for k, d, p_ in news_events if p_ not in {x[2] for x in att_events}]
    # near-identical photos across events: keep the first
    try:
        from newsfeed import image_dedup
        keep = set(image_dedup.dedupe_images([p_ for _k, _d, p_ in att_events + news_events]))
    except Exception:
        keep = None
    if keep is not None:
        att_events = [(k, d, p_) for k, d, p_ in att_events if p_ in keep]
        news_events = [(k, d, p_) for k, d, p_ in news_events if p_ in keep]
    # positional mapping is reliable for the fallback line lists (one line per event, same order) and for the
    # AI «Інші головні події дня» (exactly one paragraph per event, same order)
    # 22.12.2026: the city-first hierarchy regroups and re-sorts the event paragraphs, so position no longer means
    # «the k-th paragraph is the k-th event». Paragraphs are mapped to their events by content; positional mapping stays
    # only when that mapping confirms the original order (or cannot decide and the body was not restructured).
    regrouped = any(_daily_is_section_block(b) for b in blocks)
    news_pos = _chron_positional_ok(news, news_idx, texts, regrouped, attacks=False)
    assign(news_events, len(news), news_idx, positional=news_pos)
    # attacks: positional only for the fallback line list (every line starts with its time marker)
    att_positional = bool(att_idx) and all(_TIME_LINE.match(texts[i]) for i in att_idx)
    if att_positional and regrouped and not _chron_positional_ok(att_reps, att_idx, texts, True, attacks=True):
        att_positional = False
    assign(att_events, len(att_reps), att_idx, positional=att_positional)

    # cap total inline photos, prefer the lead photo and earlier events
    order = [(i, j) for i in sorted(placements) for j in range(len(placements[i]))]
    if len(order) > CHRONICLE_INLINE_PHOTOS_MAX:
        drop = set(order[CHRONICLE_INLINE_PHOTOS_MAX:])
        for i, j in sorted(drop, reverse=True):
            placements[i].pop(j)
    out, inline = [], []
    for i, b in enumerate(blocks):
        out.append(b)
        for url, cap in placements.get(i, []):
            if url in inline:
                continue
            out.append(_chron_figure(url, cap))
            inline.append(url)
    return "\n".join(out), inline


def apply_chronicle_photos(row: dict, attacks: list[dict], news: list[dict], family: str) -> dict:
    body, inline = place_chronicle_photos(row.get("content_html") or "", attacks, news, family,
                                          row.get("lead_image") or "")
    row["content_html"] = body
    # the main photo (<enclosure>) is the first photo actually placed under an event of this chronicle (attacks come
    # first in the document, so an attacks chronicle gets its first attack photo); never an unrelated picture that
    # _finish_row picked from the wider report pool, and nothing when no event photo could be placed.
    lead = inline[0] if inline else ""
    row["lead_image"] = lead
    row["images_json"] = json.dumps(list(inline))
    row["images"] = list(inline)
    row["inline_photos"] = True
    return row



def _chronicle_row(region, family, day, start, title, b, attacks, news, cfg):
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", b)).split())
    link = f"{SITE}/{region}/chronicle/{day.isoformat()}"
    row = _synthetic_row(title, link, start, b, text, "", "", "", 0, "high", "chronicle")
    row = _finish_row(row, list(attacks or []) + list(news or []), cfg or {}, region)
    try:
        row = apply_chronicle_photos(row, list(attacks or []), list(news or []), family)
    except Exception as exc:
        log.warning("chronicle photos: inline placement failed (%s)", type(exc).__name__)
    return row


def chronicle_item(region: str, family: str, pool: list[dict], now: datetime, cfg: dict | None = None, conn=None,
                   news_pool: list[dict] | None = None) -> dict | None:
    """Frozen per (region, day): once the 20:00 chronicle was generated and passed the fact-check, the exact item is
    stored in state and returned on every later run of that evening with ZERO OpenAI calls. Failed attempts are
    recorded and backed off (max CHRONICLE_MAX_ATTEMPTS per day, CHRONICLE_RETRY_COOLDOWN apart; auth error => stop)."""
    global _AI_AUTH_FAILED
    win = _chron_window(now)
    if win is None or conn is None:
        return _chronicle_item_build(region, family, pool, now, cfg, conn, news_pool)
    day = win[0]
    frozen = _chron_frozen_get(conn, region, day)
    if frozen is not None:
        return frozen
    why = _retry_blocked(conn, _chron_fail_key(region, day), now, CHRONICLE_MAX_ATTEMPTS, CHRONICLE_RETRY_COOLDOWN)
    if why:
        log.info("chronicle %s %s: not regenerated, %s", region, day.isoformat(), why)
        return None
    _CHRON_OUTCOME.clear()
    _AI_AUTH_FAILED = False
    row = _chronicle_item_build(region, family, pool, now, cfg, conn, news_pool)
    if row is not None:
        row = dict(row)
        row["frozen"] = True
        _chron_frozen_put(conn, region, day, row)
        log.info("chronicle %s %s: frozen for the rest of the evening", region, day.isoformat())
        return row
    if _CHRON_OUTCOME.get("failed"):
        import os
        auth = _AI_AUTH_FAILED or not os.environ.get("OPENAI_API_KEY")
        _record_failure(conn, _chron_fail_key(region, day), now, auth)
        log.warning("chronicle %s %s: attempt failed; recorded for backoff%s", region, day.isoformat(),
                    " (auth/no key: no more attempts today)" if auth else "")
    return None


def _lone_attack_events(thin: list[dict], news: list[dict]) -> list[dict]:
    """Same-day attacks that did not form an attacks block (< CHRONICLE_MIN_ATTACKS), as day-event items."""
    out = []
    for c in thin or []:
        rep = dict(c.get("rep") or {})
        if not rep or _item_dt(rep) is None:
            continue
        if not (c.get("terror") or c.get("strike") or _CHRON_STRIKE_RE.search(c.get("line") or "")
                or _CHRON_STRIKE_RE.search(rep.get("title") or "")):
            continue
        if any(_daily_same_event(rep, n) for n in list(news) + out):
            continue
        rep["_lone_attack"] = True
        rep["peer"] = False
        if c.get("line") and len(c["line"]) >= DAILY_TITLE_LINE_MIN and not _daily_title_usable(" ".join((rep.get("title") or "").split())):
            rep["title"] = c["line"]
        out.append(rep)
    return out



def _fc_unavailable(issues: list[str]) -> bool:
    return any(str(x).startswith("fact-check unavailable") or str(x).startswith("fact-check invalid") for x in issues or [])


def _attack_sources(cs: list[dict]) -> str:
    items = []
    for c in cs or []:
        items.extend(c.get("_posts") or [c.get("rep") or c])
    return _source_posts_text([d for d in items if d], limit=60)


def _news_sources(news: list[dict]) -> str:
    return _source_posts_text(list(news or []), limit=60)


def _split_attacks_news_fallback(region, family, day, cs, news, pool):
    """Attacks checked without news, news checked without attacks, then assembled from what passed.

    Returns (title, body, ok, kept_attacks, kept_news, step, no_attack_passed).
    A checker error never counts as a pass. No combined re-check can drop an attack that passed alone."""
    tag = f"chronicle {region} {day.isoformat()}"
    if family in ("kharkiv", "odesa", "dnipro"):
        before = len(cs or [])
        cs = [c for c in (cs or []) if not _atk.junk_attack_reason(c, family)]
        if len(cs) != before:
            log.info("%s: split fallback dropped %d non-local/junk attack candidate(s)", tag, before - len(cs))
    budget = 2 + 2 * len(cs or []) + 1 + len(news or [])
    calls = 0

    def check(title, body, sources):
        nonlocal calls
        if calls >= budget:
            return False, ["checker call budget exhausted"]
        calls += 1
        return run_fact_check("daily", title, body, sources)

    def block(paras):
        return "\n".join(paras)

    kept: list[dict] = []
    paras_of: dict[int, str] = {}
    unavailable = False
    a_paras = [x for x in (_atk.attack_paragraph_html(c, family) for c in cs) if x]
    a_title = _atk.choose_attack_headline(cs, family, day) if cs else daily_fallback_title(family, day, cs, [])
    ok_a, iss_a = check(a_title, block(a_paras), _attack_sources(cs))
    log.info("%s: step=attacks-only-check %s (%s)", tag, "passed" if ok_a else "rejected", "; ".join(iss_a)[:200])
    if ok_a:
        for c in cs:
            para = _atk.attack_paragraph_html(c, family)
            if para:
                kept.append(c)
                paras_of[id(c)] = para
    elif _fc_unavailable(iss_a):
        unavailable = True
    else:
        for c in cs:
            para = _atk.attack_paragraph_html(c, family)
            if not para:
                continue
            t1 = _atk.attack_headline(c, family, day)
            ok1, iss1 = check(t1, para, _attack_sources([c]))
            if ok1:
                kept.append(c)
                paras_of[id(c)] = para
                log.info("%s: step=single-attack kept %s", tag, (c.get("line") or "")[:80])
                continue
            if _fc_unavailable(iss1):
                unavailable = True
                log.warning("%s: step=single-attack checker unavailable; not kept", tag)
                continue
            para2 = _atk.attack_paragraph_html(c, family, official_sentence=True)
            ok2, iss2 = (False, ["no official sentence"])
            if para2 and para2 != para:
                ok2, iss2 = check(t1, para2, _attack_sources([c]))
            if ok2:
                kept.append(c)
                paras_of[id(c)] = para2
                log.info("%s: step=single-attack-verbatim kept %s", tag, (c.get("line") or "")[:80])
            else:
                if _fc_unavailable(iss2):
                    unavailable = True
                log.info("%s: step=single-attack dropped %s (%s)", tag, (c.get("line") or "")[:80],
                         "; ".join(iss1 or iss2)[:200])
    if not kept:
        log.info("%s: step=split-fallback no attack passed (%d checker calls%s)", tag, calls,
                 ", checker unavailable" if unavailable else "")
        return "", "", False, cs, news, "", True

    kept_news: list[dict] = []
    if news:
        n_paras = _atk.verbatim_news_paragraphs(news, family)
        n_title = daily_fallback_title(family, day, [], news)
        ok_n, iss_n = check(n_title, block(n_paras), _news_sources(news)) if n_paras else (True, [])
        log.info("%s: step=news-only-check %s (%s)", tag, "passed" if ok_n else "rejected", "; ".join(iss_n)[:200])
        if ok_n:
            kept_news = list(news)
        elif not _fc_unavailable(iss_n):
            for d in news:
                one = _atk.verbatim_news_paragraphs([d], family)
                if not one:
                    continue
                okd, issd = check(n_title, one[0], _news_sources([d]))
                if okd:
                    kept_news.append(d)
                else:
                    log.info("%s: step=single-news dropped %s (%s)", tag, (d.get("title") or "")[:80],
                             "; ".join(issd)[:160])

    def city_first(c):
        if family == "kharkiv" and c.get("district"):
            return 0
        probe = {"title": c.get("line") or "", "content_text": c.get("line") or ""}
        return 0 if daily_event_scope(probe, family) == "city" else 1

    ordered = sorted(kept, key=city_first) if family in ("kharkiv", "odesa", "dnipro") else list(kept)
    lead = ""  # the first attack paragraph itself opens the chronicle; no repeated lead
    body = compose_daily_body(block([paras_of[id(c)] for c in ordered]), lead,
                              _atk_news_html(kept_news, family))
    body = _daily_strip_marks(structure_daily_body(body, kept_news, family, day, True, ordered))
    title = _atk.choose_attack_headline(ordered, family, day)
    step = "split-attacks-news"
    log.info("%s: step=%s; attacks kept %d of %d, news kept %d of %d (%d checker calls)", tag, step,
             len(kept), len(cs), len(kept_news), len(news or []), calls)
    return title, body, True, ordered, kept_news, step, False


def _atk_news_html(news, family):
    return "\n".join(_atk.verbatim_news_paragraphs(news, family))


@_svc.scoped
def _chronicle_item_build(region: str, family: str, pool: list[dict], now: datetime, cfg: dict | None = None, conn=None,
                   news_pool: list[dict] | None = None) -> dict | None:
    """20:00 Objectiv-style daily chronicle: reverse-chronological per-event blocks,
    per-block fact-checking, per-event photos, and conservative internal links."""
    from newsfeed import chronicle_objectiv as _obj

    return _obj.build_objectiv_chronicle(region, family, pool, now, cfg, conn, news_pool=news_pool)

# ------------------------------------------------------------------ keep an already published chronicle unchanged
# 16.12: the 16 December chronicles were already imported by the sites, so they must stay exactly as published
# (the AI article starts with the 17 December chronicle). Snapshot = the item as published before the AI commit.
FROZEN_CHRONICLES = {("kharkiv-primary", "2026-12-16"), ("odesa-primary", "2026-12-16"), ("dnipro-primary", "2026-12-16")}


def _frozen_chronicle(region: str, now: datetime, repo_root: Path | None = None) -> dict | None:
    loc = now.astimezone(KYIV)
    day = loc.date()
    start = datetime(day.year, day.month, day.day, 20, 0, tzinfo=KYIV)
    if loc < start:
        if loc.hour < 2:
            day = day - timedelta(days=1)
            start = datetime(day.year, day.month, day.day, 20, 0, tzinfo=KYIV)
        else:
            return None
    if loc >= start + CHRONICLE_KEEP or (region, day.isoformat()) not in FROZEN_CHRONICLES:
        return None
    import os
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("CHRONICLE_FROZEN_TEST"):
        return None
    # only where this chronicle is already in the region's published feed
    try:
        published = (Path(repo_root) / region / "news_feed.xml").read_text(encoding="utf-8") if repo_root else ""
    except Exception:
        return None
    if f"/{region}/chronicle/{day.isoformat()}<" not in published:
        return None
    path = Path(__file__).resolve().parent / "frozen" / f"{region}-chronicle-{day.isoformat()}.json"
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("frozen chronicle %s unavailable (%s)", path.name, type(exc).__name__)
        return None
    body = snap["description"]
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())
    row = _synthetic_row(snap["title"], snap["link"], start, body, text, snap.get("lead") or "", "", "", 0,
                         "high", "chronicle")
    imgs = list(snap.get("media") or [])
    row["images_json"] = json.dumps(imgs)
    row["images"] = imgs
    row["frozen"] = True
    return row
