"""Follow-up updates of an event that is already in the feed (regional feeds, not world).

A later item is dropped as ``dedup:update_followup:of=<id>`` when
  1. its title carries an update marker: «кількість постраждалих/загиблих …»,
     «зросла до N …», «оновлено», «уточнено», «стало відомо більше»,
     «ще двоє постраждалих», «(не) підтвердилася»; and
  2. an earlier item about the same event exists in the same feed or its cross-feed pair
     (kharkiv <-> kharkiv-primary, odesa <-> odesa-primary), published before it and at
     most MAX_HOURS_APART hours earlier; and
  3. the two are similar enough: semantic_dedup embedding cosine >= EMB_MIN (looser than the
     strict duplicate thresholds) plus event evidence beyond "same city + attack": shared
     distinctive lead stems, shared casualty topic together with a shared target type
     (high-rise, enterprise, …), or shared names/entities.

Conservative on purpose: the marker is read from the title only, and daily digests are
never treated as follow-ups. References are earlier stored rows that were published
(ok/partial/failed, duplicate_semantic = a rewrite whose earliest version was output) and
rows dropped by the minimum-length rule (``not_news:too_short``), which had been output
before that rule. Items dropped by this rule are not references.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime

log = logging.getLogger(__name__)

MAX_HOURS_APART = 6.0
EMB_MIN = 0.90
MIN_DETAIL_STEMS = 2
DETAIL_MIN_IDF = 3.5
STATUS = "duplicate_semantic"
REASON_PREFIX = "dedup:update_followup"

_I = re.IGNORECASE
CAS = r"(?:постраждал|загибл|поране|жертв|травмован)"
NUMW = r"(?:один|одна|одного|двоє|дві|двох|троє|трьох|четверо|чотирьох|п[’'ʼ]?ятеро|шестеро|\d+)"
UPDATE_MARKERS = [
    ("casualty_count", re.compile(r"кількість\s+(?:\w+\s+)?" + CAS, _I)),
    ("grew", re.compile(r"\b(?:зросл[аио]|збільшил(?:ася|ося|ась|ось|ися)|сягнул[ао])\s+(?:вже\s+)?до\s+"
                        + NUMW + r"(?:\s+\w+){0,2}?\s+" + CAS, _I)),
    ("updated", re.compile(r"^\s*оновлено\b|\bоновлен[оі]\s+дані\b|\bоновлена\s+інформація\b|\bуточнено\b"
                           r"|\bуточнені\s+дані\b|\bуточнена\s+інформація\b", _I)),
    ("more_known", re.compile(r"стало\s+відомо\s+більше", _I)),
    ("more_casualties", re.compile(r"\bще\s+" + NUMW + r"\s+(?:\w+\s+)?" + CAS, _I)),
    # Positive confirmation only: «не підтвердилася» is a correction (see CORRECTION_RE).
    ("confirmed", re.compile(r"(?<!не )\bпідтвердил(?:ася|ося|ась|ось)\b|(?<!не )\bпідтверджено\b", _I)),
]
DIGEST_RE = re.compile(
    r"^\s*(?:[\w’'ʼ-]+\s+){0,2}\d{1,2}\s+(?:січня|лютого|березня|квітня|травня|червня|липня|серпня|вересня|"
    r"жовтня|листопада|грудня)\s*:|головн[іи]\s+новини|підсумки\s+дня|головне\s+за\s+(?:день|ніч)|дайджест",
    _I,
)
CASUALTY_RE = re.compile(CAS, _I)
# Corrections / denials of earlier reports are news in their own right: never follow-ups.
CORRECTION_RE = re.compile(
    r"не\s+підтверд\w*|спростув\w*|спростуван\w*|\bспростув|\bуточнення\s*:?[^:]{0,80}\bне\b|"
    r"виявил(?:ася|ося|ась|ось)\s+(?:\w+\s+)?(?:неправд|фейк|хибн)\w*|виявилося\s+неправдою|"
    r"\bнеправдив\w*\s+(?:інформаці|повідомлен)\w*|\bфейк\w*\s+(?:про|щодо)",
    _I,
)
# Generic words of attack reports: sharing them is "same city + attack", not the same event.
GENERIC_STEMS = set("""
внасл атаку атаки удар удару ударі ударі ударі ударн воро ворож росі окуп обла облас постр людей люди люди
поран загиб пові війни війни росій російс украї укра сього вечор ввеч ранк міст міськ били інфор попер голов
повідо терит нічч вночі цього даних пошко медич допом необх надают
""".split())


def update_marker(title: str) -> str:
    t = title or ""
    if DIGEST_RE.search(t) or CORRECTION_RE.search(t):
        return ""
    for name, rx in UPDATE_MARKERS:
        m = rx.search(t)
        if m:
            return f"{name}:{m.group(0).strip()}"
    return ""


def _dt(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "").replace("T", " ")[:19])
    except Exception:
        return None


def hours_before(later, earlier) -> float | None:
    a, b = _dt(later), _dt(earlier)
    if a is None or b is None:
        return None
    return (a - b).total_seconds() / 3600.0


def event_evidence(doc, other, idf) -> tuple[bool, str]:
    """Evidence that two similar items are the same event (beyond city + attack)."""
    shared = sorted(
        (w for w in (doc.lead & other.lead)
         if idf.stem_idf(w) >= DETAIL_MIN_IDF and w not in GENERIC_STEMS and not w.isdigit()),
        key=lambda w: -idf.stem_idf(w),
    )
    if len(shared) >= MIN_DETAIL_STEMS:
        return True, "stems=" + ",".join(shared[:5])
    s_doc, s_oth = doc.slots or {}, other.slots or {}
    targets = set(s_doc.get("targets") or ()) & set(s_oth.get("targets") or ())
    cas = bool(CASUALTY_RE.search(doc.title + " " + doc.text[:400])) and \
        bool(CASUALTY_RE.search(other.title + " " + other.text[:400]))
    if targets and cas:
        return True, "casualty+target=" + ",".join(sorted(targets))
    ents = {e for e in (doc.ents & other.ents) if e.startswith("@") and idf.ent_idf(e) >= DETAIL_MIN_IDF}
    if len(ents) >= 2:
        return True, "ents=" + ",".join(sorted(ents)[:4])
    if shared and (targets or cas):
        return True, "stem=" + shared[0] + ("+target" if targets else "+casualty")
    return False, ""


def find_followup(doc, refs: list, idf, emb_min: float = EMB_MIN,
                  max_hours: float = MAX_HOURS_APART) -> tuple[object | None, str]:
    """refs: list of (key, Doc). Returns (earlier key, detail) or (None, '')."""
    best = None
    for key, other in refs:
        gap = hours_before(doc.published_at, other.published_at)
        if gap is None or gap <= 0 or gap > max_hours:
            continue
        if doc.emb is None or other.emb is None:
            continue
        emb = float(doc.emb @ other.emb)
        if emb < emb_min:
            continue
        ok, why = event_evidence(doc, other, idf)
        if not ok:
            continue
        if best is None or emb > best[1]:
            best = (key, emb, why, gap)
    if best is None:
        return None, ""
    return best[0], f"emb={best[1]:.3f};{best[2]};gap={best[3]:.1f}h"


REFERENCE_SQL = """
    SELECT id, title, content_text, content_html, published_at, extraction_status, skip_reason
    FROM articles
    WHERE datetime(published_at) >= datetime('now', ?)
      AND (extraction_status IN ('ok', 'partial', 'failed', 'duplicate_semantic')
           OR (extraction_status = 'not_news' AND skip_reason LIKE 'not_news:too_short%'))
      AND COALESCE(skip_reason, '') NOT LIKE 'dedup:update_followup%'
"""


def load_references(conn, hours: float = 48) -> list[dict]:
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(REFERENCE_SQL, (f"-{int(hours * 60)} minutes",))]


def backfill_update_followups(conn, rows, peers: list[dict], embedder, s: dict) -> list[tuple]:
    """Mark stored feed candidates that are follow-up updates of an earlier output item.

    Returns [(id, title, reason)] of the rows dropped.
    """
    from newsfeed.semantic_dedup import Idf, embed_input, make_doc
    from newsfeed.store import update_article

    marked = [(r, update_marker(r.get("title") or "")) for r in rows]
    marked = [(r, m) for r, m in marked if m]
    if not marked:
        return []
    refs = load_references(conn)
    ref_keys = {("self", int(r["id"])) for r in refs}
    for p in peers or []:
        refs.append(p)
    docs = []
    for r in refs:
        key = r.get("id")
        if not (isinstance(key, str) and key.startswith("peer:")):
            key = ("self", int(key))
        docs.append((key, make_doc(key, r.get("title") or "", r.get("content_text") or "", r.get("published_at"))))
    idf = Idf([d for _, d in docs])
    cand_docs = [(r, m, make_doc(("self", int(r["id"])), r.get("title") or "", r.get("content_text") or "",
                                 r.get("published_at"))) for r, m in marked]
    todo = [d for _, d in docs if d.emb is None] + [d for _, _, d in cand_docs]
    vecs = embedder.embed([embed_input(d, int(s.get("text_chars", 800))) for d in todo])
    for d, v in zip(todo, vecs):
        d.emb = v
    dropped = []
    for r, marker, doc in cand_docs:
        key, detail = find_followup(doc, docs, idf)
        if key is None or key == ("self", int(r["id"])):
            continue
        of = key if isinstance(key, str) else f"{key[1]}"
        reason = f"{REASON_PREFIX}:of={of};{marker};{detail}"
        update_article(conn, int(r["id"]), {"extraction_status": STATUS, "skip_reason": reason})
        dropped.append((int(r["id"]), r.get("title") or "", reason))
        log.info("follow-up update (%s): left out: %s", reason, (r.get("title") or "")[:90])
    if dropped:
        conn.commit()
    return dropped
