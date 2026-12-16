"""Cross-feed dedup between two region feeds that go to the same site.

The Kharkiv media feed and the Kharkiv primary-sources feed are consumed by two
News Feed Rewriter campaigns on 1svobodnyi.kh.ua, so one event must not be
published by both. Each job exports fingerprints of the stories it accepted in
the last ``hours`` (title, normalized title, URL hash, minhash, the first
characters of the text) to a JSON file that publish.sh commits to main
(``fp/<region>.json``). The other job reads that file from its checkout of main
and adds the peer stories to its dedup references (URL, title, minhash content
and semantic same-event checks), so whichever feed published the event first
wins and the later copy gets a ``duplicate_*`` status with ``cross=<peer>`` in
its skip reason.

Ordering: the workflow runs the primary job first and starts the media job only
after it (``needs:``), and the concurrency group serializes whole runs, so each
job always sees the other's fingerprints from the run before (and the media job
sees the primary job's fingerprints from the same run).

Config (region config, optional):
  cross_dedup:
    hours: 48
    export_file: output/kharkiv-primary/fingerprints.json   # relative to engine/
    peers:
      - name: kharkiv
        file: fp/kharkiv.json                               # relative to the repo root
"""
from __future__ import annotations

import json
import re
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from newsfeed.dedup import minhash_from_str, normalize_title, title_hash
from newsfeed.dates import parse_datetime

log = logging.getLogger(__name__)

RECAP_REASONS = {"not_news:operational_info", "not_news:kh_daily_recap"}
_RECAP_TITLE_RE = re.compile(
    r"оперативн\w*\s+(?:інформаці|зведенн|дані)|ситуація\s+в\s+.{0,60}?станом\s+на", re.I)


def is_recap_title(title: str) -> bool:
    return bool(_RECAP_TITLE_RE.search(" ".join((title or "").split())))


def is_recap_row(row) -> bool:
    try:
        reason = row["skip_reason"] or ""
    except Exception:
        reason = ""
    try:
        title = row["title"] or ""
    except Exception:
        title = ""
    return reason in RECAP_REASONS or is_recap_title(title)


def peer_dropped(cfg: dict, repo_root: Path) -> dict:
    """{(peer name, id): dropped entry} from the peers' fingerprint files."""
    cd = cfg.get("cross_dedup") or {}
    out: dict = {}
    for peer in cd.get("peers") or []:
        name = str(peer.get("name") or "peer")
        p = Path(peer.get("file") or "")
        if not p.is_absolute():
            p = repo_root / p
        if not p.is_file():
            continue
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for e in payload.get("dropped") or []:
            if isinstance(e, dict) and e.get("id") is not None:
                out[(name, int(e["id"]))] = e
    return out


TEXT_CHARS = 1200  # lead for the semantic check; minhash covers the full text
PEER_PREFIX = "peer:"


def mark_ever_published(conn) -> int:
    """Sticky flag: every story that is accepted now (ok/partial/failed) is remembered as
    ever accepted, so it stays in the cross-feed export even if a later rule reclassifies it."""
    cur = conn.execute(
        "UPDATE articles SET ever_published = 1 "
        "WHERE extraction_status IN ('ok', 'partial', 'failed') AND COALESCE(ever_published, 0) = 0"
    )
    conn.commit()
    return cur.rowcount


def _norm_url(u: str) -> str:
    u = (u or "").strip()
    u = u.replace("://www.", "://", 1)
    return u.rstrip("/")


def published_feed_path(cfg: dict) -> str:
    """Path of this feed's published XML on main, derived from feed_self_link."""
    link = str(cfg.get("feed_self_link") or "")
    marker = "kharkiv-news-feed/"
    if marker in link:
        return link.split(marker, 1)[1].strip("/")
    return ""


def history_published_urls(repo_root, feed_path: str, hours: float = 72) -> set:
    """GUIDs that appeared in any committed version of the published feed in the last ``hours``.

    Used once, when the ever_published column is introduced, to recover stories that were in
    the feed earlier but have since been reclassified by a newer filter."""
    import re
    import subprocess

    if not feed_path:
        return set()
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "log", "-p", "--format=", "--since=%d hours ago" % int(hours), "--", feed_path],
            capture_output=True, text=True, timeout=120,
        )
    except Exception as exc:  # no git / not a checkout: nothing to recover
        log.warning("ever_published history: git log failed: %s", exc)
        return set()
    if out.returncode != 0:
        log.warning("ever_published history: git log rc=%s", out.returncode)
        return set()
    urls = set()
    for line in out.stdout.splitlines():
        if not line.startswith("+"):
            continue
        for m in re.finditer(r"<guid[^>]*>([^<]+)</guid>", line):
            urls.add(_norm_url(m.group(1)))
    return urls


def backfill_ever_published_from_history(conn, repo_root, feed_path: str, hours: float = 72) -> int:
    urls = history_published_urls(repo_root, feed_path, hours)
    if not urls:
        return 0
    changed = 0
    rows = conn.execute(
        "SELECT id, guid, canonical_url, source_url FROM articles "
        "WHERE COALESCE(ever_published, 0) = 0 AND datetime(COALESCE(published_at, fetched_at)) >= datetime('now', ?)",
        ("-%d minutes" % int(hours * 60),),
    ).fetchall()
    for r in rows:
        if {_norm_url(r["guid"]), _norm_url(r["canonical_url"]), _norm_url(r["source_url"])} & urls:
            conn.execute("UPDATE articles SET ever_published = 1 WHERE id = ?", (int(r["id"]),))
            changed += 1
    conn.commit()
    log.info("ever_published history: %d feed URL(s) in history, %d stored stor(ies) marked", len(urls), changed)
    return changed

def export_fingerprints(conn, path: str | Path, hours: float = 48, region: str = "") -> int:
    rows = conn.execute(
        """
        SELECT id, feed_id, title, title_norm, url_hash, canonical_url, publisher,
               published_at, minhash, content_text, content_len, extraction_status, skip_reason,
               COALESCE(ever_published, 0) AS ever_published
        FROM articles
        WHERE (extraction_status IN ('ok', 'partial', 'failed', 'held_cap', 'not_news')
               OR COALESCE(ever_published, 0) = 1)
          AND COALESCE(skip_reason, '') != 'not_news:dsns_stub'
          AND datetime(COALESCE(published_at, fetched_at)) >= datetime('now', ?)
        ORDER BY id
        """,
        (f"-{int(float(hours) * 60)} minutes",),
    ).fetchall()
    items = []
    dropped = []
    for r in rows:
        status = r["extraction_status"] or ""
        reason = r["skip_reason"] or ""
        recap = is_recap_title(r["title"] or "") or reason in RECAP_REASONS
        published = int(r["ever_published"] or 0)
        if recap or (status not in ("ok", "partial", "failed") and not published):
            # Recaps never anchor dedup for standalone stories. Items dropped (not_news /
            # volume filters) or held and never published are not anchors either, but are
            # listed so the peer feed can restore duplicates orphaned behind them.
            # A story that did go out stays an anchor even if reclassified later.
            dropped.append({
                "id": int(r["id"]),
                "title": r["title"] or "",
                "status": status,
                "skip_reason": reason,
                "ever_published": int(r["ever_published"] or 0),
                "recap": recap,
            })
            continue
        items.append({
            "id": int(r["id"]),
            "feed_id": r["feed_id"] or "",
            "title": r["title"] or "",
            "title_norm": r["title_norm"] or "",
            "url_hash": r["url_hash"] or "",
            "url": r["canonical_url"] or "",
            "publisher": r["publisher"] or "",
            "published_at": r["published_at"] or "",
            "minhash": r["minhash"] or "",
            "text": (r["content_text"] or "")[:TEXT_CHARS],
            "content_len": int(r["content_len"] or 0),
        })
    # No timestamp in the file: it only changes (and is only committed) when the set changes.
    payload = {"region": region, "hours": hours, "items": items, "dropped": dropped}
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(p)
    log.info("cross-feed dedup: exported %d fingerprint(s) to %s", len(items), p)
    return len(items)


def peer_items(payload: dict, name: str, hours: float = 48, now: datetime | None = None) -> list[dict]:
    """Peer fingerprints as dedup reference items (same shape as main._row_as_item)."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=float(hours))
    out = []
    for e in payload.get("items") or []:
        if not isinstance(e, dict):
            continue
        dt = parse_datetime(e.get("published_at"), default_tz=timezone.utc)
        if dt is not None and dt < cutoff:
            continue
        title = e.get("title") or ""
        tnorm = e.get("title_norm") or normalize_title(title)
        text = e.get("text") or ""
        out.append({
            "id": f"{PEER_PREFIX}{name}:{e.get('id')}",
            "peer": name,
            "title": title,
            "title_norm": tnorm,
            "title_hash": title_hash(tnorm),
            "url_hash": e.get("url_hash") or "",
            "canonical_url": e.get("url") or "",
            "source_url": e.get("url") or "",
            "published_at": e.get("published_at") or "",
            "extraction_status": "ok",
            "content_text": text,
            "content_len": int(e.get("content_len") or len(text)),
            "content_html": "",
            "lead_image": "",
            "images": [],
            "embeds": [],
            "minhash": minhash_from_str(e.get("minhash") or ""),
            "publisher": e.get("publisher") or "",
            "feed_id": f"{PEER_PREFIX}{name}:{e.get('feed_id') or ''}",
        })
    return out


def load_peers(cfg: dict, repo_root: Path, now: datetime | None = None) -> list[dict]:
    cd = cfg.get("cross_dedup") or {}
    hours = float(cd.get("hours") or 48)
    out: list[dict] = []
    for peer in cd.get("peers") or []:
        name = str(peer.get("name") or "peer")
        p = Path(peer.get("file") or "")
        if not p.is_absolute():
            p = repo_root / p
        if not p.is_file():
            log.warning("cross-feed dedup: no fingerprints from %s yet (%s)", name, p)
            continue
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:  # a broken file must never stop the feed
            log.warning("cross-feed dedup: unreadable fingerprints from %s: %s", name, exc)
            continue
        items = peer_items(payload, name, hours, now)
        log.info("cross-feed dedup: %d reference stor(ies) from %s", len(items), name)
        out.extend(items)
    return out


def is_peer(match: dict | None) -> bool:
    return bool(match) and str(match.get("id") or "").startswith(PEER_PREFIX)


def peer_name(match: dict) -> str:
    if match.get("peer"):
        return str(match["peer"])
    parts = str(match.get("id") or "").split(":")
    return parts[1] if len(parts) > 2 else ""
