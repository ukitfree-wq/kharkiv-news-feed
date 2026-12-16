"""Mirror copies of official Telegram posts: prefer the primary source (16.12.2026).

District channels re-post the oblast administration. t.me/kupyansk_rva (Kupiansk RVA)
re-posted t.me/synegubov / t.me/kharkivoda posts about strikes on Kharkiv city within
seconds, and the feed kept the Kupiansk RVA copy, so the site wrote «повідомили в
Куп'янській РВА» about a strike on Kharkiv. The same happens when the Kupiansk RVA
re-posts an OVA post hours later (next morning), after the OVA copy was already dropped
or had left the feed.

Rule (primary feeds of Kharkiv, Odesa, Dnipro): among copies of the same post (same
normalized title, published within MIRROR_WINDOW_HOURS) from different channels,
  * a copy from a re-poster channel (district / hromada administrations and councils)
    yields to a copy from a primary source (OVA / its head / city mayor / city council),
    whatever the status of the primary copy (published, dropped or duplicate);
  * a copy from kupyansk_rva whose text is not about the Kupiansk district and for which a
    primary-source copy exists is dropped as well.
The re-poster copy becomes ``duplicate_title`` (dup_of = the primary copy). When the
primary copy is itself a duplicate of the re-poster copy, and the re-poster copy is in the
feed, the two are swapped: the primary copy takes the re-poster copy's place, unless the
primary copy was already published earlier.

Nothing is delayed: the check only runs on copies already stored, and a re-poster copy is
dropped only when a primary copy of the same post is stored too.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

log = logging.getLogger(__name__)

MIRROR_WINDOW_HOURS = 24.0
LOOKBACK_HOURS = 48
REASON = "duplicate_title"
LIVE = ("ok", "partial", "failed")

# Primary sources: oblast administration and its head, city military administration and its
# head, city council.
PRIMARY_SOURCES = {
    "kharkiv-primary": {"tg-synegubov", "tg-kharkivoda", "tg-terekhov", "tg-cityrada"},
    "odesa-primary": {"tg-oda", "tg-kiper", "tg-omva", "tg-omva-lysak", "tg-cityrada", "tg-koval"},
    "dnipro-primary": {"tg-oda", "tg-lukashuk", "tg-filatov", "tg-city", "tg-vilkul"},
}
# Re-posters: district (raion) administrations, hromada councils, district city administrations.
REPOSTERS = {
    "kharkiv-primary": {
        "tg-izium-mva", "tg-izium-rva", "tg-kupiansk-mva", "tg-kupiansk-rva", "tg-chuhuiv-mva",
        "tg-chuhuiv-rva", "tg-bohodukhiv-rva", "tg-lozova-rva", "tg-berestyn-rva", "tg-balakliia-mva",
        "tg-derhachi-mva", "tg-borova", "tg-kurylivka", "tg-lozova-head", "tg-liubotyn",
        "tg-chuhuiv-rada", "tg-bohodukhiv-rada", "tg-donetska-rada", "tg-kindrashivka", "tg-pisochyn",
        "tg-oleksiivka", "tg-zlatopil-head",
    },
    "odesa-primary": {"tg-tairove", "tg-mayaky", "tg-izmail-rda"},
    "dnipro-primary": {
        "tg-pavlohrad", "tg-kamianske", "tg-nikopol-rada", "tg-nikopol-rva", "tg-marhanets",
        "tg-samar", "tg-nikopol-mayor", "tg-kryvyirih-rva",
    },
}
KUPIANSK_RVA = "tg-kupiansk-rva"
_KUPIANSK_RE = re.compile(r"куп.ян|шевченков|шевченків|дворіч|дв[оі]річан|велик\w*\s+бурлук|бурлуц", re.IGNORECASE)

RANK_PRIMARY = 0
RANK_OTHER = 1
RANK_REPOSTER = 2


def source_rank(region: str, feed_id: str) -> int:
    region = (region or "").lower()
    fid = str(feed_id or "")
    if fid in PRIMARY_SOURCES.get(region, ()):
        return RANK_PRIMARY
    if fid in REPOSTERS.get(region, ()):
        return RANK_REPOSTER
    return RANK_OTHER


def _dt(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "").replace("T", " ")[:19])
    except Exception:
        return None


def _hours(a, b) -> float | None:
    da, db = _dt(a), _dt(b)
    if da is None or db is None:
        return None
    return abs((da - db).total_seconds()) / 3600.0


def prefer_primary_source(conn, region: str, window_hours: float = MIRROR_WINDOW_HOURS,
                          can_promote=None) -> list[tuple]:
    """Drop re-poster copies of posts that a primary source also posted.

    Returns [(id, source_url, primary_id)] of the copies left out."""
    region = (region or "").lower()
    if region not in PRIMARY_SOURCES:
        return []
    rows = [dict(r) for r in conn.execute(
        """
        SELECT id, feed_id, source_url, title, title_norm, content_text, published_at,
               extraction_status, skip_reason, dup_of, COALESCE(ever_published, 0) AS ever_published
        FROM articles
        WHERE title_norm IS NOT NULL AND title_norm != ''
          AND datetime(COALESCE(published_at, fetched_at)) >= datetime('now', ?)
        """,
        (f"-{int(LOOKBACK_HOURS * 60)} minutes",),
    )]
    by_title: dict[str, list[dict]] = {}
    for r in rows:
        by_title.setdefault(r["title_norm"], []).append(r)
    dropped = []

    def promotable(p) -> bool:
        return can_promote is None or bool(can_promote(p))

    for group in by_title.values():
        if len(group) < 2:
            continue
        primaries = [g for g in group if source_rank(region, g["feed_id"]) == RANK_PRIMARY]
        if not primaries:
            continue
        for m in group:
            if source_rank(region, m["feed_id"]) != RANK_REPOSTER:
                continue
            st = m["extraction_status"] or ""
            if not (st in LIVE or st.startswith("duplicate_")):
                continue  # already left out by another rule
            near = [p for p in primaries
                    if (_hours(p["published_at"], m["published_at"]) or 0) <= window_hours]
            if not near:
                continue
            # Prefer a primary copy that is in the feed, then one already published, then the earliest.
            near.sort(key=lambda p: (0 if (p["extraction_status"] or "") in LIVE else 1,
                                     0 if int(p["ever_published"] or 0) else 1,
                                     str(p["published_at"] or "")))
            p = near[0]
            if st in LIVE:
                swap = (p["extraction_status"] or "").startswith("duplicate_") and \
                    int(p["dup_of"] or 0) == int(m["id"]) and not int(p["ever_published"] or 0) and \
                    promotable(p)
                conn.execute(
                    "UPDATE articles SET extraction_status = 'duplicate_title', skip_reason = ?, dup_of = ? "
                    "WHERE id = ?", (REASON, int(p["id"]), int(m["id"])))
                if swap:
                    conn.execute(
                        "UPDATE articles SET extraction_status = 'ok', skip_reason = '', dup_of = NULL "
                        "WHERE id = ?", (int(p["id"]),))
                    conn.execute("UPDATE articles SET dup_of = ? WHERE dup_of = ? AND id != ?",
                                 (int(p["id"]), int(m["id"]), int(p["id"])))
                    log.info("mirror copy: primary source %s takes the place of %s: %s",
                             p["source_url"], m["source_url"], (m["title"] or "")[:80])
            else:
                # Already a duplicate: just point it at the primary copy (metadata / attribution).
                if int(m["dup_of"] or 0) == int(p["id"]):
                    continue
                conn.execute("UPDATE articles SET dup_of = ? WHERE id = ?", (int(p["id"]), int(m["id"])))
                continue
            dropped.append((int(m["id"]), m["source_url"], int(p["id"])))
            log.info("mirror copy of %s left out (%s): %s", p["source_url"], m["source_url"],
                     (m["title"] or "")[:80])
    if dropped:
        conn.commit()
    return dropped


def _norm_text(t: str) -> str:
    t = re.sub(r"джерело\s*:.*$", " ", t or "", flags=re.IGNORECASE | re.MULTILINE)
    return " ".join(re.findall(r"\w+", t.lower().replace("’", "'")))


def _near_identical(a: str, b: str) -> bool:
    from difflib import SequenceMatcher

    a, b = _norm_text(a), _norm_text(b)
    if not a or not b:
        return False
    if a == b:
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.92


def drop_kupyansk_offtopic_mirrors(conn, region: str, window_hours: float = MIRROR_WINDOW_HOURS) -> list[tuple]:
    """kupyansk_rva posts that are not about the Kupiansk district (e.g. strikes on Kharkiv city
    districts) and whose text is near-identical to a post of a primary source (OVA / its head /
    mayor / city council) within the window are left out as duplicates of that primary copy."""
    region = (region or "").lower()
    if region != "kharkiv-primary":
        return []
    rows = [dict(r) for r in conn.execute(
        """
        SELECT id, feed_id, source_url, title, title_norm, content_text, published_at,
               extraction_status, skip_reason, dup_of, COALESCE(ever_published, 0) AS ever_published
        FROM articles
        WHERE datetime(COALESCE(published_at, fetched_at)) >= datetime('now', ?)
        """,
        (f"-{int(LOOKBACK_HOURS * 60)} minutes",),
    )]
    primaries = [g for g in rows if source_rank(region, g["feed_id"]) == RANK_PRIMARY]
    dropped = []
    for m in rows:
        if (m["feed_id"] or "") != KUPIANSK_RVA or (m["extraction_status"] or "") not in LIVE:
            continue
        text = f"{m['title'] or ''} {m['content_text'] or ''}"
        if _KUPIANSK_RE.search(text):
            continue  # about Kupiansk district: its own news
        best = None
        for p in primaries:
            gap = _hours(p["published_at"], m["published_at"])
            if gap is None or gap > window_hours:
                continue
            same_title = bool(m["title_norm"]) and p["title_norm"] == m["title_norm"]
            if same_title or _near_identical(m["content_text"] or m["title"] or "",
                                             p["content_text"] or p["title"] or ""):
                key = (0 if (p["extraction_status"] or "") in LIVE else 1,
                       0 if int(p["ever_published"] or 0) else 1, str(p["published_at"] or ""))
                if best is None or key < best[0]:
                    best = (key, p)
        if best is None:
            continue
        p = best[1]
        conn.execute(
            "UPDATE articles SET extraction_status = 'duplicate_title', skip_reason = ?, dup_of = ? WHERE id = ?",
            ("duplicate_title", int(p["id"]), int(m["id"])))
        dropped.append((int(m["id"]), m["source_url"], int(p["id"])))
        log.info("kupyansk_rva re-post of %s left out (%s): %s", p["source_url"], m["source_url"],
                 (m["title"] or "")[:80])
    if dropped:
        conn.commit()
    return dropped
