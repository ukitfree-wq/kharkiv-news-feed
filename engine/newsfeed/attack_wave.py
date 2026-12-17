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
        prefix = ""
        pm = re.match(r"^(<strong>(?:\d\d:\d\d|Уранці|Зранку|Вранці|Удень|Вдень|Увечері|Ввечері)</strong> — )", inner)
        if pm:
            prefix, inner = pm.group(1), inner[pm.end():]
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


def media_mention(text: str) -> str:
    """The first media-outlet mention (name or generic «видання …» / «медіа») in text, or ''."""
    t = text or ""
    m = _MEDIA_NAMES_RE.search(t)
    if m:
        return m.group(0)
    m = re.search(r"\b(?:видання|медіа|ЗМІ)\b(?:\s+«[^»]+»)?", t, re.I)
    return m.group(0) if m else ""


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
                if u and u not in urls:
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
_NUMTOK = r"\b(\d{1,3}|" + "|".join(sorted((re.escape(k) for k in _NUMWORD_ALL), key=len, reverse=True)) + r")"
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
                 totals: tuple[int | None, int | None] | None = None, last_try: bool = False) -> tuple[str, str] | None:
    """Ask gpt-6.1-terra to compose the summary; return None when unavailable or post-check fails."""
    import os

    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("WAVE_LLM", "1") == "0":
        return None
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        log.warning("wave summary: OPENAI_API_KEY is not set; using deterministic text")
        return None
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
    )
    result = None
    try:
        import urllib.request

        payload = json.dumps({"model": LLM_MODEL, "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=payload, method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode())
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


def build_summary(family: str, wave: list[dict], conn=None) -> tuple[str, str]:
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
    det_title, det_body = title, clean_fallback_body("\n".join(p_ for p_ in parts if p_), family)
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
    if got:
        _cache_put(conn, stable_key, got[0], got[1])
        return got
    return det_title, det_body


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
    r"удар|обстріл|атак|ракет|бпла|безпілотн|дрон|каб|авіабомб|шахед|вибух|влучи|влучан|приліт|прильот|постраждал|поранен|загин",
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
    if re.search(r"\b(?:учора|вчора)\s+(?:увечері|ввечері|уночі|вночі)|(?:увечері|ввечері|пізно\s+ввечері)\s+(?:учора|вчора)\b", full, re.I):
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
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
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


def _chron_lines_death_total(lines: list[dict]) -> str:
    """No usable official day total: count deaths stated by the listed events themselves."""
    dead = 0
    for c in lines:
        for sen in _sentences(c.get("line") or ""):
            if not _CHRON_DEATH_RE.search(sen):
                continue
            _inj, n = _cas_numbers(sen)
            if n:
                dead += n
            elif re.search(r"загин(?:ув|ула|уло)\b|помер(?:ла)?\b", sen, re.I) and not re.search(
                    r"\b(?:двоє|троє|четверо|п'ятеро|п’ятеро|\d+)\b", sen):
                dead += 1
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
    r"херсон|донеччин|\bдонецьк|луганщин|житомир|вінниц|черкас|львів|рівнен|воли[ні]|тернопіл|хмельниц|закарпат|прикарпат|буковин",
    re.I)
_CHRON_NONATTACK_RE = re.compile(
    r"хвилин\w*\s+мовчання|вшанов|вшанув|пам'?ят|пам’ят|посмертно|нагород|відзначил|"
    r"приїхав|приїзд|візит|посол|посольств|делегаці|"
    r"засудж|вирок|підозр|ножов|під\s+час\s+сварки|вбивств|убивств|"
    r"на\s+фронті\s+загин|на\s+війні\s+загин|захищав\s+країну|захисник\w*\s+з\s|"
    r"без\s+обстрілів|минула\s+без|вікн\w*\s+отри|отримали\s+нов\w*\s+вікн|енергозберіга|"
    r"заняття\s+для|чотирилап",
    re.I)
_CHRON_TERROR_RE = re.compile(r"теракт|терористичн\w*\s+акт|терорист", re.I)
_CHRON_EXPLOSION_RE = re.compile(r"вибух", re.I)
_CHRON_STRIKE_RE = re.compile(r"удар|обстріл|атак|ракет|бпла|безпілотн|дрон|каб|авіабомб|шахед|влучи|влучан|приліт|прильот", re.I)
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
    if re.search(r"\b(?:унаслідок|внаслідок)\s+(?:російського\s+|ворожого\s+)?(?:удару|обстрілу|атаки)\b|"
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
    """Official post (even one the feed rejected as not_news) calling an explosion a terror act."""
    if not _chron_is_official(d):
        return False
    sr = (d.get("skip_reason") or "").lower()
    if re.search(r"alert|off_region|other_region|advertorial", sr):
        return False
    blob = (d.get("title") or "") + " " + (d.get("content_text") or "")
    return bool(_CHRON_TERROR_RE.search(blob) and "вибух" in blob.lower())


def _chron_terror_line(d: dict) -> tuple[str, str]:
    blob = " ".join(((d.get("title") or "") + ". " + (d.get("content_text") or "")).split())
    m = re.search(r"вибух\w*\s+(автомобіля|автівки|авто|машини)", blob, re.I)
    what = "автомобіля" if m else "невідомого предмета"
    district = ""
    dm = re.search(r"\b(Київському|Приморському|Хаджибейському|Пересипському)\s+районі", blob)
    if dm:
        district = {"Київському": "Київському", "Приморському": "Приморському", "Хаджибейському": "Хаджибейському",
                    "Пересипському": "Пересипському"}[dm.group(1)]
    street = " на Люстдорфській дорозі" if re.search(r"люстдорф", blob, re.I) else ""
    victim = " Постраждав водій." if re.search(r"постраждав\s+водій", blob, re.I) else ""
    where = f" у {district} районі" if district else ""
    return f"Уранці стався вибух {what}{where} Одеси{street}; СБУ кваліфікувала його як теракт.{victim}", ""


_CHRON_AFTERMATH_RE = re.compile(r"^\s*наслідки\s+(?:російськ|ворож|нічь?н|нічної|обстріл|атак|удар)", re.I)
_CHRON_NIGHT_SUMMARY_RE = re.compile(r"цієї\s+ночі|уночі\s+та\s+вранці|вночі\s+та\s+вранці|ніч\s+та\s+ранок", re.I)



_CHRON_QUOTED_LABEL_RE = re.compile(r"голова|очільник|секретар|начальник|СВА|громад|Укрзалізниц|мер\b", re.I)
_CHRON_AI_SKIP_RE = re.compile(
    r"безпеков\w*\s+ситуац|ситуаці\w*\s+(?:\w+\s+){0,3}?(?:залишається|є)\s+(?:стабільною|контрольованою)|"
    r"розповів\s+про\s+(?:\w+\s+){0,2}ситуац|про\s+ситуацію\s+в\s+регіоні|"
    r"(?:шахед|бпла|дрон\w*|безпілотник\w*|ракет\w*)[\s«»]*\s*(?:\w+\s+){0,3}?(?:рухався|рухається|рухаються|рухався|летить|летять|прямує|прямують)|"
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



def chronicle_item(region: str, family: str, pool: list[dict], now: datetime, cfg: dict | None = None, conn=None) -> dict | None:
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
        if not short_official and not is_chronicle_incident(d.get("title") or "", d.get("content_text") or "", d.get("extraction_status"), d.get("skip_reason")):
            continue
        terror_official = (_chron_is_official(d) and _CHRON_TERROR_RE.search((d.get("title") or "") + " " + (d.get("content_text") or ""))
                           and not _chron_about_past(d))
        if not short_official and not terror_official:
            if is_later_recap(d) or not _chron_allowed(d) or _chron_about_past(d):
                continue
        elif short_official and (_CHRON_EXCLUDE_RE.search(d.get("title") or "") or _chron_about_past(d)):
            continue
        if not _chron_relevant(d, pool, family):
            continue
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
        cdt = r["_first_dt"]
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

    def apply_casualty(k, c):
        if c["injured"] or c["dead"]:
            if (c["injured"] and not k["injured"]) or (c["dead"] and not k["dead"]) or len(c["line"]) > len(k["line"]):
                if (c["line"] not in k["line"] and len(k["line"]) + len(c["line"]) <= 330
                        and _chron_src_key(c["src"]) == _chron_src_key(k["src"])
                        and not any(_tok_overlap(c["line"], x) >= 0.6 for x in _sentences(k["line"]))):
                    base = k["line"].rstrip()
                    if base and base[-1] not in ".!?»:":
                        base += "."
                    k["line"] = base + " " + c["line"]
                elif (len(c["line"]) > len(k["line"]) and len(k["line"]) < 60 and not _CHRON_BUILDING_RE.search(k["line"])
                      and (c["official"] or not k["official"]) and not c.get("recap_cas")):
                    k["line"], k["src"] = c["line"], c["src"]
                    k["official"] = c["official"]
            k["injured"] = k["injured"] or c["injured"]
            k["dead"] = k["dead"] or c["dead"]

    kept: list[dict] = []
    for c in cands:
        dup = False
        casualty_only = (c["injured"] or c["dead"]) and not _NEW_STRIKE_RE.search(c["line"])
        if casualty_only:
            # attach to the latest earlier event line (same district if known) within 90 min
            target = None
            for k in reversed(kept):
                gap = (c["dt"] - k["dt"]).total_seconds() / 60
                if gap > 90:
                    break
                if c["district"] and k["district"] and c["district"] != k["district"]:
                    continue
                if _chron_place_key(c["line"]) != _chron_place_key(k["line"]):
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
    kept.sort(key=lambda c: c["dt"])
    # media-only lines stay (without parentheses) only when they clearly describe an attack
    kept = [c for c in kept if c.get("official") or c.get("terror")
            or (_CHRON_STRIKE_RE.search(c["line"]) and not _CHRON_TERROR_RE.search(c["line"]))]
    if not kept:
        return None

    # Quality pass (16.12 evening): only attack events, official source where one exists, nominative labels,
    # clock time instead of «Уранці».
    kept = [c for c in kept if not _chron_ai_skip(c)]
    if not kept:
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
        body = [f"<p>Хроніка обстрілів та надзвичайних подій за {day.day} {MONTHS_GEN[day.month - 1]} (00:00–20:00).</p>"]
        for c in cs:
            line = polished.get(id(c)) or _chron_fallback_sentence(c["line"])
            src = c["src"] if c["src"] and not _MEDIA_NAMES_RE.search(c["src"]) and (_CHRON_OFFICIAL_LABEL_RE.search(c["src"]) or _CHRON_QUOTED_LABEL_RE.search(c["src"])) else ""
            body.append(f"<p><strong>{c.get('approx') or c['dt'].astimezone(KYIV).strftime('%H:%M')}</strong> — {html.escape(line)}"
                        + (f" <em>({html.escape(src)})</em>" if src else "") + "</p>")
        total = _chron_day_total(pool, d0, start, family) or _chron_lines_death_total(cs) or _chron_lines_injured_total(cs)
        if total:
            body.append(f"<p>{html.escape(total)}</p>")
        b = "\n".join(body)
        return b, " ".join(re.sub(r"<[^>]+>", " ", b).split())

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
    got = _chron_llm_polish(cs, family)
    if got:
        for c, g in zip(cs, got):
            polished[id(c)] = g
        b, text = render(cs)
    article = build_chronicle_article(region, family, day, cs, pool, d0, start, text, conn)
    if article:
        b = article
    title = f"Обстріли {CHRONICLE_REGION[region]} {day.day} {MONTHS_GEN[day.month - 1]}: хроніка дня"
    link = f"{SITE}/{region}/chronicle/{day.isoformat()}"
    row = _synthetic_row(title, link, start, b, text, "", "", "", 0, "high", "chronicle")
    return _finish_row(row, reps, cfg or {}, region)



_CHRON_SRC_PREF = ("tg-omva", "tg-oda", "tg-synegubov", "tg-kharkivoda")
_CHRON_SRC_LABEL = {
    "kharkiv": {"tg-prokuratura": "Харківська обласна прокуратура", "tg-police": "поліція Харківщини"},
    "odesa": {"tg-omva-lysak": "начальник Одеської МВА Сергій Лисак", "tg-omva": "Одеська міська військова адміністрація",
              "tg-cityrada": "Одеська міська рада", "tg-oda": "Одеська обласна військова адміністрація",
              "tg-kiper": "начальник Одеської ОВА Олег Кіпер", "tg-ssu-odesa": "СБУ в Одеській області",
              "tg-sbu": "Служба безпеки України", "web-gunp-odesa": "поліція Одещини", "tg-prokuratura": "Одеська обласна прокуратура",
              "tg-dsns": "ДСНС"},
    "dnipro": {"tg-oda": "начальник Дніпропетровської ОВА Олександр Ганжа", "tg-city": "Дніпровська міська рада",
               "tg-filatov": "Дніпровський міський голова Борис Філатов", "tg-prokuratura": "Дніпропетровська обласна прокуратура",
               "tg-police": "поліція Дніпропетровщини", "tg-dsns": "ДСНС"},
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


def _chron_line(r: dict, two: bool = False) -> str:
    """One event = one short line: the most informative sentence of the best copy (max ~220 chars)."""
    members = r.get("_members", [r])
    best = sorted(members, key=lambda m: (_rank_safe(m), -_len(m)))[0]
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
    return bool(re.search(r"атак\w*|ракет\w*|\bудар\w*|обстріл\w*|бпла|дрон\w*|шахед\w*|каб\w*", head, re.I))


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


def wave_exclusion_reason(d: dict) -> str:
    """Why a post must not be a strike report of an attack wave ('' = it may be)."""
    title = d.get("title") or ""
    text = d.get("content_text") or ""
    fid = str(d.get("feed_id") or "")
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
            title, body = build_summary(family, part, conn)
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
    waves = split_waves(dedupe_reports(pool))
    front = summaries_for(family, region, waves, now, conn, cfg, repo_root)
    if front:
        stats["wave_summaries"] = len(front)
    if region in CHRONICLE_FEEDS:
        ch = _frozen_chronicle(region, now, repo_root)
        if ch is None:
            ch = chronicle_item(region, family, local + peer, now, cfg, conn)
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
CHRONICLE_AI_MIN, CHRONICLE_AI_MAX = 1500, 3500
_CHRON_AI_MEM: dict[str, str | None] = {}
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
    line = _chron_day_total(pool, d0, start, family) or _chron_lines_death_total(cs) or _chron_lines_injured_total(cs)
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
    # the closing «Підсумок дня» restates the lead totals by design: compare body paragraphs only
    body_paras = paras[:-1] if paras and paras[-1].startswith("Підсумок дня") else paras
    sents = [x for p in body_paras for x in _sentences(p)]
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
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode())
    return (data["choices"][0]["message"]["content"] or "").strip()


def build_chronicle_article(region: str, family: str, day, cs: list[dict], pool: list[dict], d0: datetime,
                            start: datetime, template_text: str, conn=None) -> str | None:
    """AI news article for the daily chronicle, or None (caller keeps the line-list template)."""
    import os

    if os.environ.get("CHRONICLE_AI", "1") == "0":
        return None
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("CHRONICLE_AI_TEST"):
        return None
    totals_line, tot = _chron_totals_text(pool, d0, start, family, cs)
    facts, _ = _chron_ai_facts(cs, family)
    source = facts + " " + template_text + " " + totals_line + " " + " ".join(
        (c.get("src") or "") for c in cs)
    key = "chronicle-ai:" + region + ":" + day.isoformat() + ":" + hashlib.sha1(source.encode()).hexdigest()[:16]
    if key in _CHRON_AI_MEM:
        return _CHRON_AI_MEM[key]
    cached = _cache_get(conn, key)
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
        "2. Далі — хронологічні абзаци, згруповані за районом міста / громадою / населеним пунктом (сусідні за часом події "
        "одного місця можна об'єднати в один абзац; порядок — за часом першої події абзацу). Час подавай природно "
        "(«о 08:31», «близько 14:30»), лише той, що є у фактах. Кожну подію, де вказано офіційне джерело, атрибутуй "
        "за посадою та ім'ям у правильному відмінку («повідомив міський голова …», «за даними начальника ОВА …», «повідомила поліція …»). "
        "Якщо джерело «офіційне не названо», подавай факт без атрибуції.\n"
        "3. Останній абзац починається словами «Підсумок дня:» і повторює ті самі офіційні підсумкові цифри, що й лід.\n"
        "Вимоги:\n"
        "- Пиши лише про атаки/обстріли та їхні наслідки з переліку подій. Не додавай попереджень про рух дронів, заяв про загальну ситуацію.\n"
        "- Ранні проміжні цифри постраждалих (наприклад «відомо про 6 постраждалих») можна згадати лише як проміжні; підсумковими є цифри з блоку «ПІДСУМОК».\n"
        "- Нічого не вигадуй: жодних нових чисел, часу, місць, імен чи наслідків.\n"
        "- НЕ називай жодних медіа, видань, сайтів чи телеканалів. Без підпису редакції, без markdown, без заголовка.\n"
        f"- Обсяг: від {CHRONICLE_AI_MIN if len(cs) >= 6 else 800} до {CHRONICLE_AI_MAX} символів.\n"
        "Поверни лише абзаци, розділені порожнім рядком.\n\n"
        f"ПІДСУМОК (офіційні підсумкові цифри): {totals_desc}"
        + (f" (поранених — {tot['inj']}{', ' + scope if scope else ''}{'; серед поранених дітей: ' + str(child) if child else ''})" if tot.get("inj") else "")
        + (f" (загиблих — {tot['dead']})" if tot.get("dead") else "")
        + (f"; підсумок повідомили: поранені — {tot.get('inj_src') or '—'}, загиблі — {tot.get('dead_src') or '—'}" if (tot.get("inj") or tot.get("dead")) else "")
        + "\n\nПОДІЇ (час публікації | місце | подія | джерело):\n" + facts
    )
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
        if not problems:
            result = body
            break
        log.warning("chronicle AI: attempt %d rejected (%s)", attempt + 1, "; ".join(problems)[:300])
        feedback = "\n\nПопередня спроба мала такі недоліки, виправ їх: " + "; ".join(problems)[:500]
    _CHRON_AI_MEM[key] = result
    if result:
        _cache_put(conn, key, "chronicle-ai", result)
    return result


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
