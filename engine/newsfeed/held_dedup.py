"""Re-check stories held by the daily cap before they can be released (17.12.2026).

Dedup (URL / title / content and the semantic + cross-feed same-event checks) only runs
when an item is first fetched. An item held by the daily cap (``held_cap``) is restored to
``ok`` on every later run and can be released hours later (cap budget or dead-air release)
without being compared again. Meanwhile the peer feed of the same site, or a newer story
in this feed, may have published the same event.

Real case, 17.12.2026: the Synegubov post "Робоче відрядження на Харківщину"
(t.me/synegubov/28768, first underground kindergarten) was held from 20:30 Kyiv; the
Kharkiv media feed published the Status Quo story about the prime minister's visit to the
same kindergarten at 21:41; dead-air released the held post at 22:23 and 1svobodnyi.kh.ua
got the story twice. The cross-feed rule scores that pair as a duplicate.

``recheck_held`` runs after ``restore_held`` (and the orphan / mirror restorations) and
before the output candidates are selected: every restored, never-published held item is
compared with the current local references and the peer fingerprints. A match marks the
held item as a duplicate, so volume control never releases it.

Self-repost trap: copies of the held story that were dropped as its duplicates
(``dup_of`` chain leading to the held item) are references for the semantic check. They
are excluded, together with the item itself, when that held item is re-checked.
"""
from __future__ import annotations

import logging

from newsfeed import cross_dedup

log = logging.getLogger(__name__)


def held_rows(conn) -> list[dict]:
    """Restored held items (ok, still carrying their daily_cap reason) never published."""
    rows = conn.execute(
        """
        SELECT * FROM articles
        WHERE extraction_status IN ('ok', 'partial', 'failed')
          AND COALESCE(skip_reason, '') LIKE 'daily_cap:%'
          AND COALESCE(ever_published, 0) = 0
        ORDER BY datetime(published_at), id
        """
    ).fetchall()
    return [dict(r) for r in rows]


def _dup_links(conn) -> dict[int, int]:
    out: dict[int, int] = {}
    for r in conn.execute("SELECT id, dup_of FROM articles WHERE dup_of IS NOT NULL"):
        try:
            out[int(r["id"])] = int(r["dup_of"])
        except (TypeError, ValueError):
            continue
    return out


def _root(links: dict[int, int], i: int) -> int:
    seen = set()
    while i in links and i not in seen:
        seen.add(i)
        i = links[i]
    return i


def own_cluster(conn, held_id: int, links: dict[int, int] | None = None) -> set[int]:
    """The held item and every local row whose duplicate chain leads to it."""
    links = _dup_links(conn) if links is None else links
    out = {int(held_id)}
    changed = True
    while changed:
        changed = False
        for i in set(links) | {_root(links, k) for k in links}:
            if i in out:
                continue
            if _root(links, i) in out:
                out.add(i)
                changed = True
    return out


def _local_id(key) -> int | None:
    try:
        return int(key)
    except (TypeError, ValueError):
        return None


def recheck_held(conn, recent: list[dict], semantic, choose_match, title_th: int, content_th: float,
                 row_as_item) -> int:
    """Mark held items that duplicate a story published meanwhile. Returns the count."""
    held = held_rows(conn)
    if not held:
        return 0
    links = _dup_links(conn)
    marked = 0
    dropped_ids: set[int] = set()
    for row in held:
        hid = int(row["id"])
        cluster = own_cluster(conn, hid, links)
        item = row_as_item(row)
        item["feed_id"] = row.get("feed_id") or ""
        refs = [o for o in recent
                if _local_id(o.get("id")) not in cluster and _local_id(o.get("id")) not in dropped_ids]
        match, reason = choose_match(item, refs, title_th, content_th)
        sem_scores = None
        if match is None and semantic is not None:
            saved = semantic.docs
            try:
                semantic.docs = [d for d in saved
                                 if _local_id(d.key) not in cluster and _local_id(d.key) not in dropped_ids]
                key, sem_scores = semantic.check(item)
            except Exception as exc:  # never block the feed
                log.warning("held re-check: semantic check failed for %s: %s", hid, exc)
                key, sem_scores = None, None
            finally:
                semantic.docs = saved
            if key is not None:
                match = next((o for o in refs if o.get("id") == key), None) or {"id": key, "title": f"id {key}"}
                reason = "duplicate_semantic"
        if match is None:
            continue
        is_peer = cross_dedup.is_peer(match)
        if reason == "duplicate_semantic":
            sc = sem_scores or {}
            skip = (("cross:" if is_peer else "")
                    + f"duplicate_semantic:of={match.get('id')};rule={sc.get('rule')};emb={sc.get('emb')};"
                    f"kw={sc.get('kw')};ent={sc.get('ent')};anchors={','.join(sc.get('anchors') or [])}"
                    ";held_recheck")
        elif is_peer:
            skip = f"{reason}:cross={cross_dedup.peer_name(match)};of={match.get('id')};held_recheck"
        else:
            skip = f"{reason};held_recheck"
        dup_of = None if is_peer else _local_id(match.get("id"))
        conn.execute(
            "UPDATE articles SET extraction_status = ?, skip_reason = ?, dup_of = ? WHERE id = ?",
            (reason, skip, dup_of, hid),
        )
        dropped_ids.add(hid)
        marked += 1
        log.info("held re-check: held item is a duplicate (%s) and will not be released: %s  [kept: %s]",
                 skip, str(row.get("title") or "")[:80], str(match.get("title") or "")[:80])
    if marked:
        conn.commit()
    return marked
