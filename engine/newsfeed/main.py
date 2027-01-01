"""End-to-end RSS/Atom -> full-text RSS update."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from datetime import datetime, timezone

from newsfeed.config import ROOT, load_config
from newsfeed.dates import (
    classify_feed_date,
    default_zone,
    format_kiev,
    freshness_of,
    parse_datetime,
    to_utc_naive,
)
from newsfeed.decode import decode_google_urls
from newsfeed.dedup import (
    canonicalize_url,
    completeness,
    content_minhash,
    contents_similar,
    is_google_news_url,
    minhash_from_str,
    minhash_similarity,
    minhash_to_str,
    normalize_title,
    title_hash,
    titles_similar,
    url_hash,
)
from newsfeed.advertorial import ADVERTORIAL_STATUS, advertorial_reason
from newsfeed.attachments import ATTACHMENT_ONLY_STATUS, attachment_only_reason
from newsfeed.empty_article import EMPTY_ARTICLE_STATUS, empty_article_reason
from newsfeed.exclusions import (
    TOO_SHORT_STATUS,
    backfill_exclusions,
    compile_optional_re,
    excluded_by_rules,
    too_short_reason,
)
from newsfeed.extract import _session, extract_article, extract_many, scan_page_ad_markers, scan_page_attachments
from newsfeed.feed_write import render_feed, write_feed
from newsfeed.keywords import (
    MatchAllKeywords,
    compile_keywords,
    guarded_out,
    load_title_guards,
    load_title_keywords,
    near_misses,
    title_match,
)
from newsfeed.rss_fetch import fetch_feeds
from newsfeed.sites import apply_overrides, item_url_allowed, profile_for
from newsfeed import polite
from newsfeed.semantic_dedup import extract_dates
from newsfeed.date_guard import different_dates
from newsfeed.feed_html import refresh_ukrinform_item_images
from newsfeed.lead_image import refresh_feed_leads
from newsfeed import cross_dedup, require_image
from newsfeed.primary_filter import backfill_primary_value
from newsfeed.primary_filter import status_for as primary_status_for
from newsfeed.require_image import (
    PENDING_IMAGE_STATUS,
    feed_image_ok,
    has_publishable_image,
    lead_mirror_failed,
    missing_image_status,
)
from newsfeed.store import (
    connect,
    feed_candidates,
    has_url_hash,
    insert_article,
    now_iso,
    normalize_ts,
    apply_imageless_purge,
    apply_advertorial_rescan,
    apply_empty_article_rescan,
    apply_sq_wrong_body_rescan,
    chrome_body_refresh_pending,
    EXTRACT_REV_CHROME_BODY,
    mark_extract_rev,
    apply_title_badge_cleanup,
    also_reported,
    apply_title_keyword_purge,
    resolve_dup_root,
    expire_pending_images,
    mark_ad_scan,
    mark_attachment_scan,
    recent_for_dedup,
    unscanned_ad_rows,
    unscanned_attachment_rows,
    record_run,
    seen_guids,
    seen_source_urls,
    update_article,
)

log = logging.getLogger("newsfeed")

DUP_STATUSES = {"duplicate_url", "duplicate_title", "duplicate_content", "duplicate_semantic", "decode_failed", "too_old", "no_date", "filtered_keyword"}


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def intake_windows(feeds: list[dict], default_minutes: int) -> dict[str, int]:
    """feed id -> intake window in minutes, only for feeds that override the default."""
    out = {}
    for f in feeds:
        m = int(f.get("intake_minutes") or 0)
        if m and m != int(default_minutes):
            out[f.get("id") or f.get("url") or ""] = m
    return out


def _row_as_item(row) -> dict:
    images = []
    embeds = []
    try:
        images = json.loads(row["images_json"] or "[]")
    except Exception:
        images = []
    try:
        embeds = json.loads(row["embeds_json"] or "[]") if "embeds_json" in row.keys() else []
    except Exception:
        embeds = []
    return {
        "id": row["id"],
        "title": row["title"],
        "title_norm": row["title_norm"],
        "title_hash": row["title_hash"],
        "url_hash": row["url_hash"],
        "canonical_url": row["canonical_url"],
        "source_url": row["source_url"] if "source_url" in row.keys() else "",
        "published_at": row["published_at"],
        "extraction_status": row["extraction_status"],
        "content_text": row["content_text"] or "",
        # Stored length: still known after ci.compact dropped the body of an old row.
        "content_len": (row["content_len"] if "content_len" in row.keys() else 0) or 0,
        "content_html": row["content_html"] or "",
        "lead_image": row["lead_image"] or "",
        "images": images,
        "embeds": embeds,
        "minhash": minhash_from_str(row["minhash"] if "minhash" in row.keys() else ""),
        "publisher": row["publisher"] or "",
    }


_TIME_RE = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")
_DISTRICT_RE = re.compile(r"([\w'’ʼ]{3,})(?:ському|ського|ський|ським|ській|ська|ської|ською)\s+(?:район|громад|рай)", re.I)


def _title_markers(title: str) -> tuple[set, set]:
    """Clock times and district / community names in a title (e.g. «по Ізюмському району
    станом на 07:00»): two routine reports for different places or hours share a title
    template but are not the same story."""
    times = {f"{int(h):02d}:{m}" for h, m in _TIME_RE.findall(title or "")}
    places = {w.lower().replace("’", "'").replace("ʼ", "'") for w in _DISTRICT_RE.findall(title or "")}
    return times, places



LATE_TITLE_DUP_HOURS = 48
LATE_TITLE_DUP_RATIO = 55
# Recurring templated headlines (daily front counts, ГПВ / outage schedules, digests,
# recaps) repeat days apart with different details; they stay title duplicates.
_RECURRING_TITLE_RE = re.compile(
    r"за\s+добу|напрямк|напрямку|відбил\w*|боєзіткнен|бойов\w*\s+зіткнен|штурм|атак\w*\s+росі|"
    r"гпв|погодинн|графік\w*\s+(?:\S+\s+){0,2}?(?:відключен|вимкнен)|відключен\w*\s+(?:світла|електроенерг)|"
    r"аварійн\w*\s+відключен|підсумк|оперативн\w*\s+інформац|ситуаці\w*\s+(?:на|в)\s+(?:харківщин|одещин|дніпропетровщин)|"
    r"прогноз\s+погод|погод\w*\s+(?:на|у|в)\s",
    re.I,
)


def _late_title_veto(item: dict, other: dict, a_norm: str, b_norm: str) -> bool:
    """True when a title match must not count: the two items are more than 48 h apart and
    the titles are only loosely alike (fuzz.ratio < 55), e.g. «Із прифронтової Харківщини
    евакуювали трьох левенят» vs «"Білі янголи" евакуювали трьох маломобільних жителів
    прифронтової громади Харківщини» 11 days earlier. Recurring templates are exempt."""
    from rapidfuzz import fuzz

    ta = _parse_ts(item.get("published_at"))
    tb = _parse_ts(other.get("published_at"))
    if ta is None or tb is None:
        return False
    if abs((ta - tb).total_seconds()) <= LATE_TITLE_DUP_HOURS * 3600:
        return False
    if fuzz.ratio(a_norm or "", b_norm or "") >= LATE_TITLE_DUP_RATIO:
        return False
    for t in (item.get("title") or "", other.get("title") or ""):
        if _RECURRING_TITLE_RE.search(t):
            return False
    return True


def _parse_ts(v):
    from datetime import datetime as _dt

    if not v:
        return None
    try:
        d = _dt.fromisoformat(str(v).replace("Z", "+00:00")[:19])
    except ValueError:
        return None
    return d.replace(tzinfo=None)

def _kh_daily_strikes_other_day(item: dict, other: dict) -> bool:
    """True when both titles are the Kharkiv governor's morning strike summary («Протягом минулої
    доби ворожих ударів зазнали …») published on different Kyiv calendar days.

    The headline is the same template every morning (token_set_ratio ~99 across days), so the
    title check used to drop each new day's summary as a duplicate of an older copy (e.g.
    synegubov/28497…28584 vs bogodukhiv_rda/37291 of 10.12). Same-day reposts by district /
    community channels stay duplicates, so one copy per day is kept.
    """
    from newsfeed.primary_filter import is_kh_governor_daily_strikes

    if not (is_kh_governor_daily_strikes(item.get("title") or "")
            and is_kh_governor_daily_strikes(other.get("title") or "")):
        return False
    from newsfeed.date_guard import _kyiv_dt

    ta, tb = _kyiv_dt(item.get("published_at")), _kyiv_dt(other.get("published_at"))
    if ta is None or tb is None:
        return False
    return ta.date() != tb.date()


def _choose_existing_match(item: dict, recent: list[dict], title_th: int, content_th: float):
    """Return (existing, reason) if this item is a near-duplicate of one already kept."""
    uh = item.get("url_hash") or ""
    for other in recent:
        if uh and other.get("url_hash") == uh:
            return other, "duplicate_url"
    tnorm = item.get("title_norm") or ""
    if tnorm:
        item_title = item.get("title") or ""
        item_dates = extract_dates(item_title)
        item_times, item_places = _title_markers(item_title)
        for other in recent:
            if not titles_similar(tnorm, other.get("title_norm") or "", title_th):
                continue
            # Objectiv daily wraps / forecasts: same boilerplate, different calendar dates.
            other_dates = extract_dates(other.get("title") or "")
            if item_dates and other_dates and item_dates.isdisjoint(other_dates):
                continue
            other_times, other_places = _title_markers(other.get("title") or "")
            if item_times and other_times and item_times.isdisjoint(other_times):
                continue
            if item_places and other_places and item_places.isdisjoint(other_places):
                continue
            if _late_title_veto(item, other, tnorm, other.get("title_norm") or ""):
                continue
            if different_dates(item, other):
                continue
            if _kh_daily_strikes_other_day(item, other):
                continue
            return other, "duplicate_title"
    fp = item.get("minhash") or []
    text = item.get("content_text") or ""
    if fp and any(fp) and len(text) >= 200:
        for other in recent:
            other_text = other.get("content_text") or ""
            # A row whose body was pruned (ci.compact) keeps content_len + minhash.
            if max(len(other_text), int(other.get("content_len") or 0)) < 200:
                continue
            if contents_similar(fp, other.get("minhash") or [], content_th):
                if different_dates(item, other):
                    continue
                return other, "duplicate_content"
    return None, ""


def _persist_fields(item: dict, started: str) -> dict:
    images = item.get("images") or []
    embeds = item.get("embeds") or []
    text = item.get("content_text") or ""
    return {
        "source_url": item.get("source_url") or item.get("google_url") or item.get("canonical_url") or None,
        "google_url": item.get("google_url") or None,
        "guid": item.get("guid") or "",
        "feed_id": item.get("feed_id") or "",
        "feed_url": item.get("feed_url") or "",
        "canonical_url": item.get("canonical_url") or "",
        "url_hash": item.get("url_hash") or "",
        "title": item.get("title") or "",
        "title_norm": item.get("title_norm") or normalize_title(item.get("title") or ""),
        "title_hash": item.get("title_hash") or title_hash(item.get("title_norm") or ""),
        "publisher": item.get("publisher") or "",
        "category": item.get("category") or "",
        "published_at": normalize_ts(item.get("published_at"), started),
        "fetched_at": now_iso(),
        "extraction_status": item.get("extraction_status") or "failed",
        "lead_image": item.get("lead_image") or "",
        "images_json": json.dumps(images, ensure_ascii=False),
        "embeds_json": json.dumps(embeds, ensure_ascii=False),
        "minhash": minhash_to_str(item.get("minhash") or []),
        "content_len": len(text),
        "content_html": item.get("content_html") or "",
        "content_text": text,
        "summary": item.get("summary") or "",
        "skip_reason": item.get("skip_reason") or "",
        "attachments_json": (
            json.dumps(item["attachments"], ensure_ascii=False)
            if isinstance(item.get("attachments"), dict) else None
        ),
        "ad_json": (
            json.dumps(item["ad_markers"], ensure_ascii=False)
            if isinstance(item.get("ad_markers"), dict) else None
        ),
        "dup_of": item.get("dup_of") or None,
    }



def _desc_region_hit(it: dict, keyword_index) -> str | None:
    """Region keyword found in the RSS description (in memory only, never stored), used
    only when the title itself has none: e.g. Status Quo «РФ скинула 4 КАБи на село, де
    залишилося 5 жителів» whose description names Одноробівка Золочівської громади.
    Later not_news rules (routine ГПВ schedules etc.) still apply to the stored story."""
    desc = it.get("rss_description") or ""
    if not desc or getattr(keyword_index, "match_all", False):
        return None
    hit = title_match(desc, keyword_index)
    return f"desc:{hit}" if hit else None

def backfill_attachment_scan(conn, rows: list[dict], extract_cfg: dict, limit: int = 40) -> int:
    """Scan feed stories that have no attachments_json yet; retag attachment-only ones.

    Returns how many left the feed. Fetch failures leave the row unscanned so a
    later run retries it.
    """
    pending = unscanned_attachment_rows(conn, [int(r["id"]) for r in rows if r.get("id") is not None])[:limit]
    if not pending:
        return 0
    session = _session(extract_cfg["user_agent"], extract_cfg.get("accept_language") or "uk,en;q=0.8")
    timeout = float(extract_cfg.get("timeout_seconds") or 15)

    def work(row):
        try:
            return row, scan_page_attachments(row["canonical_url"] or "", session, timeout)
        except Exception as exc:  # never fail the run on a late scan
            log.warning("attachment scan failed for %s: %s", (row["title"] or "")[:60], exc)
            return row, None

    removed = 0
    with ThreadPoolExecutor(max_workers=max(1, min(int(extract_cfg.get("concurrency") or 5), len(pending)))) as pool:
        results = list(pool.map(work, pending))
    for row, scan in results:
        if scan is None:
            continue
        reason = attachment_only_reason(
            {"title": row["title"] or "", "content_text": row["content_text"] or "", "attachments": scan}
        )
        mark_attachment_scan(conn, int(row["id"]), json.dumps(scan, ensure_ascii=False), reason)
        if reason:
            removed += 1
            log.info("attachment-only, removed from feed (%s): %s", reason, (row["title"] or "")[:80])
    conn.commit()
    return removed


def backfill_ad_scan(conn, rows: list[dict], extract_cfg: dict, limit: int = 40) -> int:
    """Scan feed stories that have no ad_json yet; retag paid / partner material.

    Returns how many left the feed. Fetch failures leave the row unscanned so a
    later run retries it.
    """
    pending = unscanned_ad_rows(conn, [int(r["id"]) for r in rows if r.get("id") is not None])[:limit]
    if not pending:
        return 0
    session = _session(extract_cfg["user_agent"], extract_cfg.get("accept_language") or "uk,en;q=0.8")
    timeout = float(extract_cfg.get("timeout_seconds") or 15)

    def work(row):
        try:
            return row, scan_page_ad_markers(row["canonical_url"] or "", session, timeout)
        except Exception as exc:  # never fail the run on a late scan
            log.warning("ad scan failed for %s: %s", (row["title"] or "")[:60], exc)
            return row, None

    removed = 0
    with ThreadPoolExecutor(max_workers=max(1, min(int(extract_cfg.get("concurrency") or 5), len(pending)))) as pool:
        results = list(pool.map(work, pending))
    for row, scan in results:
        if scan is None:
            continue
        reason = advertorial_reason({
            "title": row["title"] or "",
            "canonical_url": row["canonical_url"] or "",
            "source_url": row["source_url"] or "",
            "publisher": row["publisher"] or "",
            "content_text": row["content_text"] or "",
            "content_html": row["content_html"] or "",
            "ad_markers": scan,
        })
        mark_ad_scan(conn, int(row["id"]), json.dumps(scan, ensure_ascii=False), reason)
        if reason:
            removed += 1
            log.info("advertorial, removed from feed (%s): %s", reason, (row["title"] or "")[:80])
    conn.commit()
    return removed



def backfill_chrome_body_images(conn, rows: list[dict], extract_cfg: dict, limit: int = 40) -> int:
    """Re-extract stories stored while body theme classes hid in-article photos.

    ``is_in_chrome_container`` used to match WordPress ``wp-custom-logo`` (and
    similar classes) on ``<body>``, so every in-article photo was dropped and
    only an og:image card remained. Fetch the page again; on success replace
    the stored body and bump ``extract_rev`` so this runs once. A fetch error
    leaves the row for a later run.
    """
    pending = chrome_body_refresh_pending(
        conn, [int(r["id"]) for r in rows if r.get("id") is not None]
    )[:limit]
    if not pending:
        return 0
    session = _session(extract_cfg["user_agent"], extract_cfg.get("accept_language") or "uk,en;q=0.8")
    timeout = float(extract_cfg.get("timeout_seconds") or 15)
    min_text = int(extract_cfg.get("min_text_chars") or 80)
    updated = 0
    for row in pending:
        url = (row["canonical_url"] or row["source_url"] or "").strip()
        if not url:
            mark_extract_rev(conn, int(row["id"]), EXTRACT_REV_CHROME_BODY)
            continue
        try:
            item = extract_article(
                url,
                session,
                timeout=timeout,
                min_text_chars=min_text,
                fallback_title=row["title"] or "",
                fallback_publisher=row["publisher"] or "",
                fallback_date=row["published_at"] or "",
                fallback_summary=row["summary"] or "",
            )
        except Exception as exc:  # never fail the run on a repair extract
            log.warning("chrome body-class refresh failed for %s: %s", (row["title"] or "")[:60], exc)
            continue
        status = item.get("extraction_status") or ""
        if status in {"failed"} or item.get("skip_reason") in {"timeout", "not_found"} or (
            isinstance(item.get("skip_reason"), str) and str(item.get("skip_reason")).startswith(("request_error", "blocked:"))
        ):
            log.warning(
                "chrome body-class refresh will retry %s (%s)",
                (row["title"] or "")[:80],
                item.get("skip_reason") or status,
            )
            continue
        if status not in {"ok", "partial"}:
            # Keep the published body; do not retry a terminal re-extract.
            mark_extract_rev(conn, int(row["id"]), EXTRACT_REV_CHROME_BODY)
            log.info(
                "chrome body-class refresh kept stored body for %s (%s)",
                (row["title"] or "")[:80],
                item.get("skip_reason") or status,
            )
            continue
        images = list(item.get("images") or [])
        payload = {
            "content_html": item.get("content_html") or "",
            "content_text": item.get("content_text") or "",
            "content_len": len(item.get("content_text") or ""),
            "lead_image": item.get("lead_image") or "",
            "images_json": json.dumps(images, ensure_ascii=False),
            "embeds_json": json.dumps(item.get("embeds") or [], ensure_ascii=False),
            "extraction_status": status,
            "skip_reason": item.get("skip_reason") or "",
            "extract_rev": EXTRACT_REV_CHROME_BODY,
        }
        if item.get("attachments") is not None:
            payload["attachments_json"] = json.dumps(item.get("attachments"), ensure_ascii=False)
        update_article(conn, int(row["id"]), payload)
        updated += 1
        log.info(
            "chrome body-class refresh: %d photo(s) for %s",
            len(images),
            (row["title"] or "")[:80],
        )
    conn.commit()
    return updated




def scan_feed_duplicates(rows, title_th: int, content_th: float) -> list[dict]:
    """Pairwise near-duplicate scan of items already in the output feed."""
    items = []
    for row in rows:
        item = _row_as_item(row)
        if not item.get("minhash"):
            item["minhash"] = content_minhash(item.get("content_text") or "")
        items.append(item)
    pairs: list[dict] = []
    for i, a in enumerate(items):
        for b in items[i + 1 :]:
            reason = None
            score = None
            if a.get("url_hash") and a.get("url_hash") == b.get("url_hash"):
                reason, score = "url", 1.0
            elif titles_similar(a.get("title_norm") or "", b.get("title_norm") or "", title_th):
                from rapidfuzz import fuzz
                reason = "title"
                score = fuzz.token_set_ratio(a.get("title_norm") or "", b.get("title_norm") or "") / 100.0
            else:
                ta, tb = a.get("content_text") or "", b.get("content_text") or ""
                if len(ta) >= 200 and len(tb) >= 200:
                    sim = minhash_similarity(a.get("minhash") or [], b.get("minhash") or [])
                    if sim >= content_th:
                        reason, score = "content", round(sim, 3)
            if reason:
                pairs.append(
                    {
                        "reason": reason,
                        "score": score,
                        "a": {"title": a.get("title"), "source": a.get("publisher"), "url": a.get("canonical_url")},
                        "b": {"title": b.get("title"), "source": b.get("publisher"), "url": b.get("canonical_url")},
                    }
                )
    return pairs


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    started = now_iso()
    t0 = time.monotonic()
    args = list(sys.argv[1:] if argv is None else argv)
    cfg_path = None
    if "--config" in args:
        i = args.index("--config")
        if i + 1 < len(args):
            from pathlib import Path as _Path

            cfg_path = _Path(args[i + 1])
            if not cfg_path.is_absolute():
                cfg_path = ROOT / cfg_path
    cfg = load_config(cfg_path)
    region = cfg["region"]
    extract_cfg = cfg["extraction"]
    decode_cfg = cfg["decode"]
    dedup_cfg = cfg["dedup"]
    window = cfg["window"]
    retention = cfg.get("feed_retention") or {
        "max_items": window.get("max_items", 30),
        "max_age_days": window.get("max_age_days", 3),
    }
    max_age_minutes = int(cfg.get("max_age_minutes") or 30)
    future_grace_minutes = int(cfg.get("future_grace_minutes") or 5)
    tz = default_zone(cfg.get("default_timezone"))
    now = datetime.now(timezone.utc)
    paths = cfg["paths"]
    feeds = cfg.get("feeds_enabled") or []
    # Per-source intake window (feeds.yaml intake_minutes), e.g. 120 min for Suspilne,
    # whose polls pause for 30+ min after a refusal; everything else uses max_age_minutes.
    intake_by_feed = intake_windows(feeds, max_age_minutes)

    def window_for(it: dict) -> int:
        return intake_by_feed.get(it.get("feed_id") or "", max_age_minutes)
    apply_overrides(cfg.get("site_overrides"))
    require_image.configure(bool(cfg.get("allow_imageless")))
    if cfg.get("title_keyword_filter", True) is False:
        # National / world feed: no regional title filter, every story is considered.
        keywords = ["*"]
        keyword_index = MatchAllKeywords()
        cfg["title_keywords_file"] = "(title keyword filter off)"
    else:
        keywords = load_title_keywords(cfg["title_keywords_file"])
        guards = load_title_guards(cfg.get("title_keyword_guards_file"))
        keyword_index = compile_keywords(keywords, guards)
    # Region-wide exclusions (national feed: betting tips, horoscopes, live blogs, ...).
    title_exclude = compile_optional_re(cfg.get("title_exclude_re"), "title_exclude_re")
    url_exclude = compile_optional_re(cfg.get("exclude_url_re"), "exclude_url_re")
    # Stories shorter than this (and with fewer than 3 photos) are dropped after the
    # scrape; 0 = off (region feeds). Terminal, like empty_article.
    min_article_chars = int(cfg.get("min_article_chars") or 0)
    if not keywords:
        log.error("title keyword file is empty: %s", cfg["title_keywords_file"])
        return 1

    log.info(
        "starting update; %d enabled feed(s): %s; intake last %d min; retention %s day(s) / %s items; title keywords=%d (%s)",
        len(feeds),
        ", ".join(f["id"] for f in feeds) or "(none)",
        max_age_minutes,
        retention.get("max_age_days"),
        retention.get("max_items"),
        len(keywords),
        cfg["title_keywords_file"],
    )
    if intake_by_feed:
        log.info("per-source intake windows: %s", ", ".join(f"{k}={v} min" for k, v in sorted(intake_by_feed.items())))
    if not feeds:
        log.error("no enabled feeds in feeds.yaml / config — nothing to do")
        return 1

    # ever_published (cross-feed dedup): remember whether the column already existed, so the
    # one-time recovery from the published feed's git history runs only when it is introduced.
    from pathlib import Path as _Path

    _had_ever_published = False
    try:
        import sqlite3 as _sqlite3

        if _Path(paths["database"]).exists():
            _c = _sqlite3.connect(str(paths["database"]))
            _had_ever_published = "ever_published" in {r[1] for r in _c.execute("PRAGMA table_info(articles)")}
            _c.close()
        else:
            _had_ever_published = True  # fresh database: nothing published before
    except Exception:
        _had_ever_published = True
    conn = connect(paths["database"])
    if not _had_ever_published and cfg.get("cross_dedup"):
        try:
            cross_dedup.mark_ever_published(conn)
            _n = cross_dedup.backfill_ever_published_from_history(
                conn, ROOT.parent, cross_dedup.published_feed_path(cfg), 72)
            log.info("ever_published: column introduced, %d earlier feed stor(ies) recovered from git history", _n)
        except Exception as exc:
            log.error("ever_published history backfill failed: %s", exc)
    # Shared copy of heavily shared feeds (Suspilne RSS) and polite-host backoff.
    shared = None
    try:
        from newsfeed.shared_cache import from_config as _shared_from_config

        shared = _shared_from_config(cfg, ROOT)
    except Exception as exc:
        log.warning("shared source cache disabled for this run: %s", exc)
    polite.configure(cfg, paths["database"], shared, conn=conn)
    mirror = None
    try:
        from newsfeed.image_mirror import from_config as _mirror_from_config

        mirror = _mirror_from_config(cfg, ROOT.parent, paths["output_feed"])
    except Exception as exc:
        log.warning("image mirror disabled for this run: %s", exc)
    if mirror is not None:
        try:
            from newsfeed import image_filter as _image_filter

            # Newly mirrored files live in the staging dir until publish.
            _image_filter.set_roots([_Path(mirror.staging), _Path(mirror.public_dir)])
        except Exception as exc:
            log.debug("image filter roots not set: %s", exc)
    stats = {
        "feeds_ok": 0,
        "feeds_not_modified": 0,
        "feeds_failed": 0,
        "feeds_cached": 0,
        "rss_items": 0,
        "already_seen": 0,
        "keyword_matched": 0,
        "keyword_filtered": 0,
        "filtered_keyword": 0,
        "filtered_section": 0,
        "purged_from_feed": 0,
        "restored_to_feed": 0,
        "decoded": 0,
        "decode_failed": 0,
        "url_duplicates": 0,
        "title_duplicates": 0,
        "content_duplicates": 0,
        "semantic_duplicates": 0,
        "skipped_too_old": 0,
        "scraped_unreliable_date": 0,
        "dropped_page_too_old": 0,
        "no_date": 0,
        "fresh_collected": 0,
        "skipped_no_image": 0,
        "pending_image": 0,
        "attachment_only": 0,
        "purged_attachment_only": 0,
        "advertorial": 0,
        "purged_advertorial": 0,
        "empty_article": 0,
        "purged_empty_article": 0,
        "purged_imageless": 0,
        "expired_pending_image": 0,
        "capped": 0,
        "fetched": 0,
        "extracted_ok": 0,
        "extracted_partial": 0,
        "extracted_failed": 0,
        "feed_items": 0,
        "feed_ok": 0,
        "feed_not_ok": 0,
        "by_source": {},
        "seconds": 0,
        "notable_failures": [],
    }

    items, feed_stats = fetch_feeds(
        feeds,
        conn,
        user_agent=extract_cfg["user_agent"],
        timeout=cfg["request"]["rss_timeout_seconds"],
        accept_language=extract_cfg.get("accept_language") or "uk,en;q=0.8",
        shared=shared,
        telegram_window_minutes=max_age_minutes,
    )
    conn.commit()
    stats.update({k: feed_stats.get(k, 0) for k in ("feeds_ok", "feeds_not_modified", "feeds_failed", "feeds_cached")})
    stats["rss_items"] = len(items)
    log.info("fetched %d unique feed items", len(items))

    # Intake preview for every item in this pull (seen or not), using feed dates only.
    preview = {"fresh": 0, "too_old": 0, "unreliable": 0, "missing": 0}
    for it in items:
        verdict = classify_feed_date(
            it.get("feed_published_raw") or it.get("published_at") or "",
            now,
            max_age_minutes=window_for(it),
            future_grace_minutes=future_grace_minutes,
            default_tz=tz,
        )
        preview[verdict["status"] if verdict["status"] in preview else "unreliable"] = (
            preview.get(verdict["status"] if verdict["status"] in preview else "unreliable", 0) + 1
        )
    stats["intake_preview"] = preview
    log.info(
        "intake preview (feed dates, all items): fresh=%d too_old=%d unreliable=%d missing=%d",
        preview["fresh"], preview["too_old"], preview["unreliable"], preview["missing"],
    )

    source_urls = [it["source_url"] for it in items if it.get("source_url")]
    already = seen_source_urls(conn, source_urls)
    guids = [it["guid"] for it in items if it.get("guid")]
    already_guids = seen_guids(conn, guids)
    new_items = [
        it
        for it in items
        if it.get("source_url") not in already and (not it.get("guid") or it["guid"] not in already_guids)
    ]
    stats["already_seen"] = len(items) - len(new_items)
    # Primary sources: a post edited after it was stored gets its text refreshed
    # while it is still a feed candidate (GUID / link stay the same).
    edited = [it for it in items if it.get("tg_edited") and it.get("source_url") in already]
    if edited:
        from newsfeed.telegram import refresh_edited

        stats["telegram_edited"] = refresh_edited(conn, edited)
        conn.commit()
    # Primary sources: photos that a channel posted as separate caption-less
    # messages after a text post that is already stored without images.
    late_photos = [it for it in items if it.get("source_url") in already
                   and (it.get("tg_adjacent_before") or it.get("tg_adjacent_after"))]
    if late_photos:
        from newsfeed.tg_adjacent_photos import refresh_adjacent_photos

        stats["telegram_adjacent_photos"] = refresh_adjacent_photos(conn, late_photos)
        conn.commit()
    log.info("%d already in state db, %d new", stats["already_seen"], len(new_items))

    # Title keyword preview for every item in this pull, then filter NEW items
    # before any scrape / Google-News decode.
    matched_titles: list[str] = []
    filtered_titles: list[str] = []
    near: list[tuple[str, list[str]]] = []
    for it in items:
        title = it.get("title") or it.get("raw_title") or ""
        hit = title_match(title, keyword_index) or _desc_region_hit(it, keyword_index)
        if hit:
            matched_titles.append(title)
        else:
            filtered_titles.append(title)
            misses = near_misses(title, keyword_index)
            if misses:
                near.append((title, misses))
    stats["keyword_matched"] = len(matched_titles)
    stats["keyword_filtered"] = len(filtered_titles)
    stats["keyword_near_misses"] = [{"title": t, "hints": h} for t, h in near]
    log.info(
        "title keywords: %d matched, %d filtered (of %d items in this pull)",
        len(matched_titles),
        len(filtered_titles),
        len(items),
    )
    if near:
        log.info("title keyword near-misses (forms not in the list):")
        for title, hints in near:
            log.info("  %s  [%s]", title, ", ".join(hints))

    still_new = []
    for it in new_items:
        title = it.get("title") or it.get("raw_title") or ""
        url = it.get("canonical_url") or it.get("source_url") or ""
        excl = excluded_by_rules(title, url, title_exclude, url_exclude)
        if excl:
            stats["filtered_exclude"] = stats.get("filtered_exclude", 0) + 1
            it["extraction_status"] = "filtered_keyword"
            it["skip_reason"] = f"filtered_exclude:{excl}"
            if not it.get("canonical_url"):
                it["canonical_url"] = url
            insert_article(conn, _persist_fields(it, started))
            log.info("filter (%s): %s", excl, title[:100])
            continue
        if title_match(title, keyword_index) or _desc_region_hit(it, keyword_index):
            if item_url_allowed(url, profile_for(url)):
                still_new.append(it)
                continue
            stats["filtered_section"] += 1
            it["extraction_status"] = "filtered_section"
            it["skip_reason"] = "filtered_section"
            if not it.get("canonical_url"):
                it["canonical_url"] = url
            insert_article(conn, _persist_fields(it, started))
            log.info("filter (other regional section): %s", title[:100])
            continue
        stats["filtered_keyword"] += 1
        it["extraction_status"] = "filtered_keyword"
        it["skip_reason"] = "filtered_keyword"
        if not it.get("canonical_url"):
            it["canonical_url"] = url
        fired = guarded_out(title, keyword_index)
        if fired:
            it["skip_reason"] = "filtered_keyword:guard"
            stats.setdefault("keyword_guarded", []).append({"title": title, "guards": fired})
        insert_article(conn, _persist_fields(it, started))
        if fired:
            log.info("filter (keyword only inside a guarded phrase %s): %s", fired, title[:100])
        else:
            log.info("filter (no title keyword): %s", title[:100])
    new_items = still_new
    conn.commit()
    log.info(
        "%d new items left to consider after title filter (%d marked filtered_keyword, %d filtered_section)",
        len(new_items),
        stats["filtered_keyword"],
        stats["filtered_section"],
    )

    # Decode Google News links only.
    google_items = [it for it in new_items if is_google_news_url(it.get("source_url") or "")]
    if google_items:
        decoded = decode_google_urls(
            [it["source_url"] for it in google_items],
            timeout=decode_cfg["timeout_seconds"],
            interval=decode_cfg.get("interval"),
            chunk_size=decode_cfg.get("chunk_size") or 5,
            pause_between_chunks=decode_cfg.get("pause_between_chunks") or 1.0,
            user_agent=extract_cfg.get("user_agent"),
            hl=region.get("hl"),
            gl=region.get("gl"),
            ceid=region.get("ceid"),
        )
        stats["decoded"] = len(decoded)
        kept = []
        for it in new_items:
            if not is_google_news_url(it.get("source_url") or ""):
                kept.append(it)
                continue
            publisher_url = decoded.get(it["source_url"])
            if not publisher_url:
                stats["decode_failed"] += 1
                log.warning("leaving undecoded Google News URL for later: %s", it["source_url"][:80])
                continue
            it = dict(it)
            it["canonical_url"] = canonicalize_url(publisher_url)
            it["google_url"] = it["source_url"]
            kept.append(it)
        new_items = kept

    # Non-Google items already have a real publisher URL.
    for it in new_items:
        if not it.get("canonical_url"):
            it["canonical_url"] = canonicalize_url(it.get("source_url") or "")
        it["url_hash"] = url_hash(it["canonical_url"])
        it["title_norm"] = normalize_title(it.get("title") or it.get("raw_title") or "")
        it["title_hash"] = title_hash(it["title_norm"])

    # Skip scrape if this canonical URL was already added or marked seen.
    to_fetch = []
    for it in new_items:
        existing = has_url_hash(conn, it["url_hash"])
        if existing:
            # Once-only: never scrape or replace a story we have already seen.
            stats["url_duplicates"] += 1
            it["extraction_status"] = "duplicate_url"
            it["skip_reason"] = "duplicate_url"
            it["canonical_url"] = existing["canonical_url"] or it["canonical_url"]
            insert_article(conn, _persist_fields(it, started))
            continue

        raw_pub = it.get("feed_published_raw") or it.get("published_at") or ""
        verdict = classify_feed_date(
            raw_pub,
            now,
            max_age_minutes=window_for(it),
            future_grace_minutes=future_grace_minutes,
            default_tz=tz,
        )
        it["feed_date_status"] = verdict["status"]
        it["feed_date_reason"] = verdict["reason"]
        if verdict["dt"] is not None:
            it["feed_published_at"] = to_utc_naive(verdict["dt"])
            it["published_at"] = it["feed_published_at"]

        if verdict["status"] == "too_old":
            stats["skipped_too_old"] += 1
            it["extraction_status"] = "too_old"
            it["skip_reason"] = "too_old_feed_date"
            insert_article(conn, _persist_fields(it, started))
            log.info(
                "skip (too old, feed date): %s [%s] %s",
                it.get("feed_id"),
                format_kiev(verdict["dt"], tz),
                (it.get("title") or "")[:80],
            )
            continue
        if verdict["status"] in {"missing", "unreliable"}:
            stats["scraped_unreliable_date"] += 1
            log.info(
                "feed date %s (%s) — will scrape to confirm: %s",
                verdict["status"],
                verdict["reason"],
                (it.get("title") or "")[:80],
            )
        to_fetch.append(it)
    conn.commit()

    cap = int(extract_cfg["max_new_articles_per_run"])
    if len(to_fetch) > cap:
        stats["capped"] = len(to_fetch) - cap
        log.info("capping new page fetches at %d (%d deferred)", cap, stats["capped"])
        to_fetch = to_fetch[:cap]

    log.info("scraping %d new article pages (never using RSS body as full text)", len(to_fetch))
    extracted = extract_many(
        to_fetch,
        user_agent=extract_cfg["user_agent"],
        accept_language=extract_cfg.get("accept_language") or "uk,en;q=0.8",
        timeout=extract_cfg["timeout_seconds"],
        min_text_chars=extract_cfg["min_text_chars"],
        concurrency=extract_cfg["concurrency"],
    )
    stats["fetched"] = len(extracted)

    title_th = int(dedup_cfg["title_similarity_threshold"])
    content_th = float(dedup_cfg["content_similarity_threshold"])
    lookback_days = int(dedup_cfg.get("lookback_days") or 14)
    # Compare against ALL previously added unique stories (not just the output window).
    recent = [_row_as_item(r) for r in recent_for_dedup(conn, lookback_days)
              if not cross_dedup.is_recap_row(r)]
    # Cross-feed dedup (newsfeed/cross_dedup.py): stories the peer feed already
    # published are references too, so the same event is never in both feeds.
    peers: list[dict] = []
    if cfg.get("cross_dedup"):
        try:
            peers = cross_dedup.load_peers(cfg, ROOT.parent)
        except Exception as exc:  # never fail the feed on the peer file
            log.warning("cross-feed dedup disabled for this run: %s", exc)
            peers = []
        peers = [p for p in peers if not cross_dedup.is_recap_title(p.get("title") or "")]
        recent.extend(peers)
    stats["cross_dedup_references"] = len(peers)
    failure_counts: dict[str, int] = {}

    fresh: list[dict] = []
    for item in extracted:
        item["canonical_url"] = canonicalize_url(item.get("canonical_url") or item.get("source_url") or "")
        item["url_hash"] = url_hash(item["canonical_url"])
        item["title_norm"] = normalize_title(item.get("title") or "")
        item["title_hash"] = title_hash(item["title_norm"])
        item["minhash"] = content_minhash(item.get("content_text") or "")

        page_dt = parse_datetime(item.get("page_published_at"), default_tz=tz)
        # feed_published_at is to_utc_naive() output (UTC, no offset). Parsing it
        # with the region zone would shift the time by the UTC offset and drop
        # in-window items after scrape, especially when ignore_page_date is set.
        feed_dt = parse_datetime(item.get("feed_published_at"), default_tz=timezone.utc)
        if feed_dt is None:
            feed_dt = parse_datetime(item.get("feed_published_raw"), default_tz=tz)
        # Prefer the page published time when we have it.
        chosen_dt = page_dt or feed_dt
        if chosen_dt is not None:
            item["published_at"] = to_utc_naive(chosen_dt)
        else:
            item["published_at"] = item.get("published_at") or None

        verdict = freshness_of(
            chosen_dt,
            now,
            max_age_minutes=window_for(item),
            future_grace_minutes=future_grace_minutes,
        )
        if chosen_dt is None:
            stats["no_date"] += 1
            item["extraction_status"] = "no_date"
            item["skip_reason"] = "no_publish_date"
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            log.info("skip (no publish date after scrape): %s", (item.get("title") or "")[:80])
            continue
        if verdict["status"] == "too_old":
            stats["dropped_page_too_old"] += 1
            item["extraction_status"] = "too_old"
            item["skip_reason"] = "too_old_page_date" if page_dt else "too_old_feed_date"
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            log.info(
                "drop after scrape (too old, %s): %s [%s]",
                item["skip_reason"],
                (item.get("title") or "")[:80],
                format_kiev(chosen_dt, tz),
            )
            continue
        if verdict["status"] == "unreliable":
            # Far-future page date with no better stamp: do not treat as fresh.
            stats["no_date"] += 1
            item["extraction_status"] = "no_date"
            item["skip_reason"] = "unreliable_page_date"
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            continue

        status = item.get("extraction_status") or "failed"
        if status == "ok":
            stats["extracted_ok"] += 1
        elif status == "partial":
            stats["extracted_partial"] += 1
        else:
            stats["extracted_failed"] += 1
            host = urlparse(item.get("canonical_url") or "").netloc or "unknown"
            key = f"{host} ({item.get('skip_reason') or status})"
            failure_counts[key] = failure_counts.get(key, 0) + 1
        fresh.append(item)

    # Primary sources: transcribe short-caption Telegram video posts via OpenAI
    # before primary_skip / dedup / min_length checks (newsfeed/video_transcribe.py).
    if fresh and str(cfg.get("region_id") or "").endswith("-primary"):
        from newsfeed.video_transcribe import enrich_video_items

        vt_stats = enrich_video_items(
            fresh,
            conn=conn,
            region_id=str(cfg.get("region_id") or ""),
            user_agent=extract_cfg["user_agent"],
            now=now,
        )
        if any(vt_stats.values()):
            stats["video_transcribe"] = vt_stats
            for it in fresh:
                if it.get("tg_transcribed"):
                    it["title_norm"] = normalize_title(it.get("title") or "")
                    it["title_hash"] = title_hash(it["title_norm"])
                    it["minhash"] = content_minhash(it.get("content_text") or "")

    # Same-run: earliest publish time first; completeness only breaks a tie.
    def _sort_key(it: dict):
        pub = it.get("published_at") or "9999"
        rank, score = completeness(it)
        return (pub, -rank, -score)

    fresh.sort(key=_sort_key)

    # Optional semantic same-event check (dedup.semantic.enabled). Loaded lazily, only
    # when there is something new to check; any failure disables it for this run.
    semantic = None
    sem_cfg = (dedup_cfg.get("semantic") or {})
    if fresh and sem_cfg.get("enabled"):
        t_sem = time.monotonic()
        try:
            from newsfeed.semantic_dedup import SemanticDeduper
            from newsfeed.store import semantic_reference, semantic_story_corpus

            ref_rows, idf_rows = semantic_reference(
                conn,
                lookback_hours=float(sem_cfg.get("lookback_hours") or 48),
                idf_days=lookback_days,
            )
            ref_rows = [r for r in ref_rows if not cross_dedup.is_recap_row(r)]
            semantic = SemanticDeduper(sem_cfg, ROOT)
            story_rows = semantic_story_corpus(conn, idf_days=lookback_days) if sem_cfg.get("topic_enabled") else None
            semantic.load_reference(ref_rows, idf_rows, story_rows)
            for peer in peers:
                semantic.add(peer)
            log.info(
                "semantic dedup ready: %d reference stories, model load %.1fs, embed %.1fs",
                len(semantic.docs), semantic.embedder.load_seconds, semantic.embed_seconds,
            )
        except Exception as exc:
            log.warning("semantic dedup disabled for this run: %s", exc)
            semantic = None
        stats["semantic_seconds"] = round(time.monotonic() - t_sem, 2)

    for item in fresh:
        # Primary sources: greetings, alerts, one-liners without facts, forwards
        # (newsfeed/primary_filter.py). Terminal; never a dedup reference.
        primary_skip = item.get("primary_skip") or ""
        if primary_skip:
            item["extraction_status"] = primary_status_for(primary_skip)
            item["skip_reason"] = primary_skip
            stats["primary_skipped"] = stats.get("primary_skipped", 0) + 1
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            log.info("skip (%s): %s", primary_skip, (item.get("title") or "")[:80])
            continue
        # Paid / partner material (newsfeed/advertorial.py) is terminal too.
        ad_reason = advertorial_reason(item)
        if ad_reason:
            item["extraction_status"] = ADVERTORIAL_STATUS
            item["skip_reason"] = ad_reason
            stats["advertorial"] += 1
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            log.info("skip (%s): %s", ad_reason, (item.get("title") or "")[:80])
            continue
        # A story that is essentially attached files (budget tables, reports) is
        # terminal: stored, never in the feed, never a dedup reference.
        att_reason = attachment_only_reason(item)
        if att_reason:
            item["extraction_status"] = ATTACHMENT_ONLY_STATUS
            item["skip_reason"] = att_reason
            stats["attachment_only"] += 1
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            log.info("skip (%s): %s", att_reason, (item.get("title") or "")[:80])
            continue
        # Empty shell: no real article text and no real article photos
        # (sidebar/widget chrome does not count). Terminal, like attachment_only.
        empty_reason = item.get("extraction_status") == EMPTY_ARTICLE_STATUS and (item.get("skip_reason") or "")
        if not empty_reason:
            empty_reason = empty_article_reason(item)
        if not empty_reason and min_article_chars:
            short = too_short_reason(item, min_article_chars)
            if short:
                item["extraction_status"] = TOO_SHORT_STATUS
                item["skip_reason"] = short
                stats["too_short"] = stats.get("too_short", 0) + 1
                insert_article(conn, _persist_fields(item, started))
                conn.commit()
                log.info("skip (%s): %s", short, (item.get("title") or "")[:80])
                continue
        if empty_reason:
            item["extraction_status"] = EMPTY_ARTICLE_STATUS
            item["skip_reason"] = empty_reason
            stats["empty_article"] += 1
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            log.info("skip (%s): %s", empty_reason, (item.get("title") or "")[:80])
            continue
        match, reason = _choose_existing_match(item, recent, title_th, content_th)
        sem_scores = None
        if match is None and semantic is not None:
            try:
                key, sem_scores = semantic.check(item)
            except Exception as exc:
                log.warning("semantic check failed for %s: %s", (item.get("title") or "")[:60], exc)
                key, sem_scores = None, None
            if key is not None:
                match = next((o for o in recent if o.get("id") == key), None) or {"id": key, "title": f"id {key}"}
                for o in semantic.docs:
                    if o.key == key:
                        match = dict(match, title=match.get("title") or o.title)
                        break
                reason = "duplicate_semantic"
        if match is not None:
            # Once-only: never replace a story that was already added.
            item["extraction_status"] = reason
            item["skip_reason"] = reason
            if cross_dedup.is_peer(match):
                # The peer feed published this event first: never in both feeds.
                stats["cross_duplicates"] = stats.get("cross_duplicates", 0) + 1
                item["skip_reason"] = f"{reason}:cross={cross_dedup.peer_name(match)}"
            elif match.get("id"):
                try:
                    item["dup_of"] = resolve_dup_root(conn, int(match["id"]))
                except Exception as exc:  # metadata only; never block dedup
                    log.debug("dup_of lookup failed: %s", exc)
            if reason == "duplicate_url":
                stats["url_duplicates"] += 1
            elif reason == "duplicate_title":
                stats["title_duplicates"] += 1
            elif reason == "duplicate_semantic":
                stats["semantic_duplicates"] += 1
                sc = sem_scores or {}
                item["skip_reason"] = (
                    ("cross:" if cross_dedup.is_peer(match) else "")
                    + f"duplicate_semantic:of={match.get('id')};rule={sc.get('rule')};emb={sc.get('emb')};"
                    f"kw={sc.get('kw')};ent={sc.get('ent')};anchors={','.join(sc.get('anchors') or [])}"
                )
            else:
                stats["content_duplicates"] += 1
            row_id = insert_article(conn, _persist_fields(item, started))
            conn.commit()
            if reason == "duplicate_semantic" and semantic is not None:
                # Keep it as a reference so later rewrites of the same event also match.
                item["id"] = row_id
                semantic.add(item, story=False)
            log.info(
                "once-only skip (%s) %s  [kept earlier: %s]",
                reason,
                (item.get("title") or "")[:80],
                (match.get("title") or "")[:80],
            )
            continue

        refresh_ukrinform_item_images(item)

        if mirror is not None:
            try:
                mirror.apply(item)
            except Exception as exc:
                log.warning("image mirror failed for %s: %s", (item.get("title") or "")[:60], exc)

        # A story may only enter the feed (and occupy a dedup slot) when it
        # has a publishable lead image. Imageless or unmirrored leads stay
        # out of `recent`, so a later duplicate that does have an image can
        # still be published.
        if lead_mirror_failed(mirror, item):
            item["extraction_status"] = PENDING_IMAGE_STATUS
            item["skip_reason"] = "mirror_failed"
            stats["pending_image"] += 1
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            log.info(
                "pending image (mirror failed, will retry): %s",
                (item.get("title") or "")[:80],
            )
            continue
        if not feed_image_ok(item):
            status = missing_image_status(item)
            item["skip_reason"] = item.get("skip_reason") or status
            item["extraction_status"] = status
            if status == PENDING_IMAGE_STATUS:
                stats["pending_image"] += 1
            else:
                stats["skipped_no_image"] += 1
            insert_article(conn, _persist_fields(item, started))
            conn.commit()
            log.info(
                "skip (%s): %s",
                status,
                (item.get("title") or "")[:80],
            )
            continue

        row_id = insert_article(conn, _persist_fields(item, started))
        item["id"] = row_id
        recent.append(item)
        if semantic is not None:
            semantic.add(item)
        stats["fresh_collected"] += 1
        conn.commit()
        log.info(
            "fresh +%s [%s] %s",
            item.get("feed_id"),
            format_kiev(item.get("published_at"), tz),
            (item.get("title") or "")[:80],
        )

    stats["notable_failures"] = sorted(failure_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:15]

    purge = apply_title_keyword_purge(
        conn, lambda title: title_match(title, keyword_index)
    )
    conn.commit()
    stats["purged_from_feed"] = purge["removed"]
    stats["restored_to_feed"] = purge["restored"]
    if purge["removed"] or purge["restored"]:
        log.info(
            "keyword purge of already-collected items: removed %d from output, restored %d",
            purge["removed"],
            purge["restored"],
        )

    badge_fix = apply_title_badge_cleanup(conn)
    conn.commit()
    stats["titles_unbadge"] = badge_fix["cleaned"]
    stats["purged_advertorial"] = stats.get("purged_advertorial", 0) + badge_fix["advertorial"]
    if badge_fix["cleaned"] or badge_fix["advertorial"]:
        log.info(
            "title badges: cleaned %d headline(s), dropped %d advertorial(s)",
            badge_fix["cleaned"],
            badge_fix["advertorial"],
        )

    purged_imageless = apply_imageless_purge(conn)
    expired_pending = expire_pending_images(conn, max_age_minutes, overrides=intake_by_feed)
    conn.commit()
    stats["purged_imageless"] = purged_imageless
    stats["expired_pending_image"] = expired_pending
    if purged_imageless or expired_pending:
        log.info(
            "image requirement: removed %d imageless item(s) from output, expired %d pending",
            purged_imageless,
            expired_pending,
        )

    # AI regionality gate: after a prompt change, items it dropped earlier get one re-check.
    try:
        from newsfeed import ai_region_check as _airc_restore

        _airc_restore.restore_recheckable(conn, cfg.get("region_id"))
    except Exception as exc:  # never stop the feed
        log.error("ai region restore failed: %s", exc)

    def _candidates() -> list[dict]:
        found = [dict(r) for r in feed_candidates(
            conn,
            max_age_days=int(retention["max_age_days"]),
            max_items=int(retention["max_items"]),
            include_failed=bool(extract_cfg["include_failed"]),
        )]
        return [r for r in found if feed_image_ok(r)]

    # Primary sources: re-apply the news-value rules to rows stored before a rule was
    # added (menus, directories, how-to posts). They leave the feed as not_news.
    if any((f.get("type") or "") == "telegram" for f in feeds):
        revalued = backfill_primary_value(conn, _candidates())
        if revalued:
            stats["primary_revalued"] = revalued
        # Region scope (newsfeed/region_scope.py): national channels must be about the region in
        # the title / lead; any post about another oblast with no local place is dropped.
        from newsfeed.region_scope import backfill_region_scope

        scoped = backfill_region_scope(conn, _candidates(), feeds, cfg.get("region_id"))
        if scoped:
            stats["primary_off_region"] = scoped

    # Generic, non-local topics (fraud / cyber-fraud warnings, safety reminders, national
    # how-to programs) with no regional signal in the title or lead (newsfeed/generic_topics.py).
    # Runs on the output candidates of every regional feed, so stored rows are re-checked too.
    if (cfg.get("region_id") or "") != "world":
        from newsfeed.generic_topics import backfill_generic_topics

        generic = backfill_generic_topics(conn, _candidates())
        if generic:
            stats["generic_topic"] = generic

    # Live «головне за день» chronicles from websites: the title always names the region, but the
    # sections inside may be general news (18.12.2026 Kharkiv: «СОУ добивають Кримський міст»).
    if (cfg.get("region_id") or "") not in ("world", "lviv"):
        from newsfeed.digest_sections import backfill_digest_sections

        digest_cut = backfill_digest_sections(conn, _candidates(), cfg.get("region_id"))
        if digest_cut:
            stats["digest_non_local"] = digest_cut

    # External daily / weekly news digests (newsfeed/daily_digest.py): «Харків 20 грудня : …»
    # (Мій Харків), «Новини Харкова … – головне за день» (Об'єктив), «…: події 20 грудня».
    # They duplicate our own 20:00 chronicle and leave the feed as not_news:external_digest.
    if (cfg.get("region_id") or "") not in ("world", "lviv"):
        from newsfeed.daily_digest import backfill_external_digests

        ext_digests = backfill_external_digests(conn, _candidates(), cfg.get("region_id"))
        if ext_digests:
            stats["external_digest"] = ext_digests

    # Minimum source-body length (output.min_body_chars) and follow-up updates of an event that is
    # already in the feed (newsfeed/min_length.py, newsfeed/update_followup.py). Regional feeds
    # only (the world feed has no output: section); stored rows are re-checked every run.
    output_cfg = cfg.get("output") or {}
    if output_cfg:
        from newsfeed.min_length import backfill_min_length

        # Per-feed threshold: output.min_body_chars (0 / missing = rule off).
        min_body_chars = int(output_cfg.get("min_body_chars") or 0)
        if min_body_chars > 0:
            short_n = backfill_min_length(conn, _candidates(), min_body_chars)
            if short_n:
                stats["too_short_body"] = short_n
        # Telegram posts: higher minimum (output.telegram_min_body_chars), short official
        # attack / casualty reports exempt (newsfeed/min_length.py).
        tg_min_chars = int(output_cfg.get("telegram_min_body_chars") or 0)
        if tg_min_chars > 0:
            from newsfeed.min_length import backfill_telegram_min_length

            from newsfeed.min_length import channel_min_chars, restore_telegram_min_length

            tg_by_feed = channel_min_chars(feeds, tg_min_chars)
            # Posts dropped earlier as too short but passing a lowered / per-channel threshold:
            # re-accept only those that would be output now (same freshness rule as the XML),
            # so old posts (e.g. yesterday's) never re-enter the feed.
            from newsfeed.primary_filter import output_freshness_reason as _fresh_reason

            _now_fresh = datetime.now(timezone.utc)

            def _fresh_for_output(r, _ret=retention):
                if not (_ret.get("max_age_minutes") or _ret.get("same_calendar_day")):
                    return False
                return not _fresh_reason(r.get("published_at"), _now_fresh, tz,
                                         max_age_minutes=_ret.get("max_age_minutes"),
                                         same_calendar_day=bool(_ret.get("same_calendar_day")))

            tg_restored = restore_telegram_min_length(conn, tg_min_chars, min_body_chars, tg_by_feed, _fresh_for_output)
            if tg_restored:
                stats["tg_short_restored"] = tg_restored
            tg_short_n = backfill_telegram_min_length(conn, _candidates(), tg_min_chars, min_body_chars, tg_by_feed)
            if tg_short_n:
                stats["tg_too_short_body"] = tg_short_n
        try:
            from newsfeed.semantic_dedup import Embedder, settings as semantic_settings
            from newsfeed.update_followup import backfill_update_followups

            sem_s = semantic_settings((dedup_cfg.get("semantic") or {}))
            follow = backfill_update_followups(conn, _candidates(), peers, Embedder(sem_s, ROOT), sem_s)
            if follow:
                stats["update_followup"] = len(follow)
        except Exception as exc:  # model unavailable: never stop the feed
            log.warning("follow-up update check skipped: %s", exc)

    # Stories stored before a title/URL exclusion rule was added: drop them too.
    unlisted = backfill_exclusions(conn, title_exclude, url_exclude)
    if unlisted:
        stats["filtered_exclude"] = stats.get("filtered_exclude", 0) + unlisted
        log.info("exclusion rules: removed %d stored item(s) from output", unlisted)
    # Volume control, Kharkiv feeds only (newsfeed/volume_control.py): bring back items
    # held by the daily cap so they are reconsidered, then drop operational recaps,
    # community PR posts and ALL-CAPS posts.
    from newsfeed import volume_control as _vc
    if str(cfg.get("region_id") or "").lower() in _vc.KH_REGIONS:
        _vc.restore_held(conn)
        _dropped = _vc.apply_drop_filters(conn, str(cfg.get("region_id") or ""))
        if _dropped:
            stats["vc_dropped"] = _dropped
        try:
            _restored = _vc.restore_orphaned_duplicates(conn, cfg, ROOT.parent, datetime.now(timezone.utc))
            if _restored:
                stats["vc_restored_orphans"] = _restored
        except Exception as exc:  # never stop the feed
            log.error("orphan restore failed: %s", exc)
    # Mirror copies (16.12.2026): when official channels post the same text, keep the primary
    # source (OVA / its head / mayor / city council) rather than a district re-poster
    # (newsfeed/source_preference.py). A promoted primary copy must pass the length rules.
    if any((f.get("type") or "") == "telegram" for f in feeds):
        try:
            from newsfeed import source_preference as _sp
            from newsfeed.min_length import (is_telegram_row as _is_tg, min_length_reason as _mlr,
                                             row_min_chars as _rmc,
                                             telegram_min_length_reason as _tmlr)

            _region = str(cfg.get("region_id") or "").lower()
            _min_body = int(output_cfg.get("min_body_chars") or 0) if output_cfg else 0
            _tg_min = int(output_cfg.get("telegram_min_body_chars") or 0) if output_cfg else 0
            _tg_by = channel_min_chars(feeds, _tg_min) if _tg_min > 0 else None

            def _can_promote(p, _conn=conn):
                full = _conn.execute("SELECT * FROM articles WHERE id = ?", (int(p["id"]),)).fetchone()
                if full is None:
                    return False
                full = dict(full)
                html, text = full.get("content_html") or "", full.get("content_text") or ""
                title = full.get("title") or ""
                if _min_body > 0 and _mlr(title, html, text, _min_body):
                    return False
                if _tg_min > 0 and _is_tg(full) and _tmlr(title, html, text, _rmc(full, _tg_min, _tg_by), _min_body):
                    return False
                return True

            _mirror = _sp.prefer_primary_source(conn, _region, can_promote=_can_promote)
            _mirror += _sp.drop_kupyansk_offtopic_mirrors(conn, _region)
            if _mirror:
                stats["mirror_reposter_dropped"] = len(_mirror)
        except Exception as exc:  # never stop the feed
            log.error("mirror source preference failed: %s", exc)
    # Held daily-cap items are restored above and may be released hours after they were
    # checked as new items: re-run dedup (incl. semantic / cross-feed) for them against
    # stories published meanwhile, before they can reach volume control (held_dedup.py).
    if str(cfg.get("region_id") or "").lower() in _vc.KH_REGIONS:
        try:
            from newsfeed import held_dedup as _hd

            _held_now = _hd.held_rows(conn)
            if _held_now:
                _held_sem = semantic
                if _held_sem is None and sem_cfg.get("enabled"):
                    try:
                        from newsfeed.semantic_dedup import SemanticDeduper
                        from newsfeed.store import semantic_reference, semantic_story_corpus

                        _ref_rows, _idf_rows = semantic_reference(
                            conn,
                            lookback_hours=float(sem_cfg.get("lookback_hours") or 48),
                            idf_days=lookback_days,
                        )
                        _ref_rows = [r for r in _ref_rows if not cross_dedup.is_recap_row(r)]
                        _held_sem = SemanticDeduper(sem_cfg, ROOT)
                        _story_rows = (semantic_story_corpus(conn, idf_days=lookback_days)
                                       if sem_cfg.get("topic_enabled") else None)
                        _held_sem.load_reference(_ref_rows, _idf_rows, _story_rows)
                        for _peer in peers:
                            _held_sem.add(_peer)
                    except Exception as exc:
                        log.warning("held re-check: semantic dedup unavailable: %s", exc)
                        _held_sem = None
                _held_recent = [_row_as_item(r) for r in recent_for_dedup(conn, lookback_days)
                                if not cross_dedup.is_recap_row(r)]
                _held_recent.extend(p for p in peers if not cross_dedup.is_recap_title(p.get("title") or ""))
                _n_held_dup = _hd.recheck_held(conn, _held_recent, _held_sem, _choose_existing_match,
                                              title_th, content_th, _row_as_item)
                if _n_held_dup:
                    stats["held_recheck_duplicates"] = _n_held_dup
        except Exception as exc:  # never stop the feed
            log.error("held re-check failed: %s", exc)
    rows = _candidates()
    # Stories stored before attachment scanning: scan the ones in the feed once.
    for _ in range(3):
        purged = backfill_attachment_scan(conn, rows, extract_cfg)
        stats["purged_attachment_only"] += purged
        if not purged:
            break
        rows = _candidates()
    # Stories stored before the advertorial scan: scan the ones in the feed once.
    for _ in range(3):
        purged = backfill_ad_scan(conn, rows, extract_cfg)
        stats["purged_advertorial"] += purged
        if not purged:
            break
        rows = _candidates()
    # Already-scanned rows: re-apply text heuristics (they can get stricter).
    rescanned = apply_advertorial_rescan(conn)
    if rescanned:
        stats["purged_advertorial"] += rescanned
        conn.commit()
        log.info("advertorial rescan: removed %d already-stored item(s)", rescanned)
        rows = _candidates()
    emptied = apply_empty_article_rescan(conn)
    if emptied:
        stats["purged_empty_article"] += emptied
        conn.commit()
        log.info("empty-article rescan: removed %d already-stored item(s)", emptied)
        rows = _candidates()
    sq_wrong = apply_sq_wrong_body_rescan(conn)
    if sq_wrong:
        conn.commit()
        log.info("sq wrong-body rescan: removed %d stored item(s)", sq_wrong)
        rows = _candidates()
    refreshed = backfill_chrome_body_images(conn, rows, extract_cfg)
    if refreshed:
        stats["refreshed_body_images"] = refreshed
        log.info("chrome body-class refresh: re-extracted %d stored item(s)", refreshed)
        rows = _candidates()
    # Stored rows may still have a site-default og/avatar as the lead: prefer
    # a real in-article photo, or drop the item if nothing usable remains.
    lead_fixed = 0
    for _ in range(2):
        for row in rows:
            if not isinstance(row, dict):
                continue
            if "images" not in row:
                raw = row.get("images_json") or "[]"
                try:
                    row["images"] = json.loads(raw) if isinstance(raw, str) else list(raw or [])
                except Exception:
                    row["images"] = []
        changed = refresh_feed_leads(rows)
        for row in changed:
            update_article(
                conn,
                row["id"],
                {
                    "lead_image": row.get("lead_image") or "",
                    "images_json": row.get("images_json") or "[]",
                    "content_html": row.get("content_html") or "",
                },
            )
            lead_fixed += 1
        if changed:
            conn.commit()
        rows = _candidates()
        if not changed:
            break
    stats["lead_image_repaired"] = lead_fixed
    if mirror is not None:
        try:
            refreshed = 0
            for row in rows:
                # sqlite Row has no .get; normalize to a dict of writable keys.
                if not isinstance(row, dict):
                    continue
                # images_json -> images for the sanitizer
                if "images" not in row:
                    raw = row.get("images_json") or "[]"
                    try:
                        row["images"] = json.loads(raw) if isinstance(raw, str) else list(raw or [])
                    except Exception:
                        row["images"] = []
                if refresh_ukrinform_item_images(row):
                    row["images_json"] = json.dumps(row.get("images") or [], ensure_ascii=False)
                    update_article(
                        conn,
                        row["id"],
                        {
                            "lead_image": row.get("lead_image") or "",
                            "images_json": row["images_json"],
                            "content_html": row.get("content_html") or "",
                        },
                    )
                    refreshed += 1
            if refreshed:
                conn.commit()
            bf = mirror.backfill(rows)
            updated = 0
            for row in rows:
                if row.pop("_mirror_backfilled", False):
                    update_article(
                        conn,
                        row["id"],
                        {
                            "lead_image": row.get("lead_image") or "",
                            "images_json": row.get("images_json") or "[]",
                            "content_html": row.get("content_html") or "",
                        },
                    )
                    updated += 1
            if updated:
                conn.commit()
            stats["image_mirror_backfill_items"] = bf["items"]
            stats["image_mirror_backfill_urls"] = bf["urls"]
        except Exception as exc:
            log.error("image mirror backfill failed: %s", exc)

    # Strict output freshness (kharkiv-primary): only posts from the last N minutes and
    # from the current calendar day (Europe/Kiev), by the original post time. Rows are
    # only left out of the XML; state.db keeps them for dedup.
    if retention.get("max_age_minutes") or retention.get("same_calendar_day"):
        from newsfeed.primary_filter import output_freshness_reason

        kept_rows, dropped = [], {}
        for r in rows:
            why = output_freshness_reason(
                r["published_at"] if "published_at" in r.keys() else None,
                now,
                tz,
                max_age_minutes=retention.get("max_age_minutes"),
                same_calendar_day=bool(retention.get("same_calendar_day")),
            )
            if why:
                dropped[why] = dropped.get(why, 0) + 1
                log.info(
                    "output freshness: left out (%s): %s",
                    why,
                    (r["title"] or "")[:80] if "title" in r.keys() else "",
                )
            else:
                kept_rows.append(r)
        rows = kept_rows
        stats["output_not_fresh"] = sum(dropped.values())
        if dropped:
            log.info("output freshness: %d item(s) left out of the feed: %s", sum(dropped.values()), dropped)

    # Volume control: per-channel cap and daily priority budget (Kharkiv feeds only).
    if str(cfg.get("region_id") or "").lower() in _vc.KH_REGIONS:
        try:
            rows, _vc_stats = _vc.apply_caps(conn, rows, cfg, ROOT.parent, datetime.now(timezone.utc), retention)
            stats.update(_vc_stats)
        except Exception as exc:  # never stop the feed
            log.error("volume control failed: %s", exc)

    # Attack-wave clustering (all regions) and the 20:00 daily chronicle (primary feeds).
    try:
        from newsfeed import attack_wave as _aw

        _aw.set_mirror(mirror)
        rows, _aw_stats = _aw.apply_waves_and_chronicle(conn, cfg, ROOT.parent, rows, datetime.now(timezone.utc))
        stats.update(_aw_stats)
    except Exception as exc:  # never stop the feed
        log.error("attack wave / chronicle failed: %s", exc)

    # AI regionality gate (newsfeed/ai_region_check.py): Kharkiv / Odesa / Dnipro feeds only.
    # Classifies each stored item about to be published once (SQLite-cached), drops general
    # national / international news as not_news:ai_non_regional. Fail-open on errors.
    try:
        from newsfeed import ai_region_check as _airc

        rows, _airc_stats = _airc.apply_ai_region_check(conn, rows, cfg.get("region_id"))
        stats.update(_airc_stats)
    except Exception as exc:  # never stop the feed
        log.error("ai region check failed: %s", exc)

    # AI same-event follow-up matcher (newsfeed/ai_followup.py): a later report with new details
    # on an already published event gets <nf:update_of>; a re-report without new facts leaves the
    # feed as duplicate_semantic. Regional feeds only; fail-open.
    try:
        from newsfeed import ai_followup as _aifu

        if _aifu.enabled(cfg):
            from newsfeed.semantic_dedup import Embedder as _AifuEmbedder, settings as _sem_settings

            _aifu_s = _sem_settings((dedup_cfg.get("semantic") or {}))
            rows, _aifu_stats = _aifu.apply_ai_followups(
                conn, rows, cfg, peers, _AifuEmbedder(_aifu_s, ROOT), _aifu_s)
            stats.update(_aifu_stats)
    except Exception as exc:  # never stop the feed
        log.error("ai follow-up check failed: %s", exc)

    stats["feed_items"] = len(rows)
    stats["feed_ok"] = sum(1 for r in rows if r["extraction_status"] == "ok")
    stats["feed_not_ok"] = stats["feed_items"] - stats["feed_ok"]

    # Synthetic wave summaries / chronicle (attack_wave.py) are not stored rows: skip them here.
    dup_pairs = scan_feed_duplicates([r for r in rows if not (isinstance(r, dict) and r.get("synthetic"))],
                                     title_th, content_th)
    stats["feed_near_duplicates"] = len(dup_pairs)
    if dup_pairs:
        log.warning("feed self-check: %d near-duplicate pair(s) still in the output feed:", len(dup_pairs))
        for pair in dup_pairs[:20]:
            log.warning(
                "  %s (score=%s): %s  ||  %s",
                pair["reason"],
                pair["score"],
                (pair["a"]["title"] or "")[:70],
                (pair["b"]["title"] or "")[:70],
            )
    else:
        log.info("feed self-check: no near-duplicate pairs in the current output feed")

    by_source: dict[str, dict[str, int]] = {}
    for r in rows:
        key = r["feed_id"] or r["publisher"] or "unknown"
        bucket = by_source.setdefault(key, {"items": 0, "ok": 0, "partial": 0, "failed": 0})
        bucket["items"] += 1
        st = r["extraction_status"] or "failed"
        if st in bucket:
            bucket[st] += 1
        elif st != "ok":
            bucket["failed"] += 1
    stats["by_source"] = by_source

    # Machine-readable attribution (original publisher + "also reported") for
    # feeds that opt in; the region feeds keep their classic markup.
    source_meta = None
    if cfg.get("source_metadata"):
        try:
            source_meta = also_reported(conn, [int(r["id"]) for r in rows if "id" in r.keys() and r["id"]])
        except Exception as exc:
            log.warning("also-reported lookup failed, writing primary sources only: %s", exc)
            source_meta = {}
    try:
        from newsfeed import attack_wave as _aw_img

        _aw_img.drop_missing_synthetic_images(rows, mirror, ROOT.parent, str(cfg.get("region_id") or ""))
    except Exception as exc:  # never stop the feed
        log.error("wave/chronicle image guard failed: %s", exc)
    xml_text = render_feed(
        channel={
            "title": region["feed_title"],
            "link": region["feed_link"],
            "description": region["feed_description"],
            "language": region["language"],
        },
        items=rows,
        self_link=cfg.get("feed_self_link") or None,
        ttl_minutes=int(window.get("ttl_minutes") or 5),
        source_meta=source_meta,
        with_priority=True,
    )
    write_feed(xml_text, paths["output_feed"], paths.get("extra_output_feed"))
    if mirror is not None:
        try:
            mirror.finalize(rows)
        except Exception as exc:
            log.error("image mirror staging failed: %s", exc)

    try:
        import feedparser

        parsed = feedparser.parse(xml_text)
        if parsed.bozo:
            log.error("feedparser reported the feed as invalid: %s", parsed.bozo_exception)
            stats["feed_valid"] = False
            stats["feed_error"] = str(parsed.bozo_exception)
        else:
            stats["feed_valid"] = True
            log.info("feedparser accepted the feed (%d entries)", len(parsed.entries))
    except Exception as exc:
        log.error("feedparser validation failed: %s", exc)
        stats["feed_valid"] = False
        stats["feed_error"] = str(exc)

    try:
        cross_dedup.mark_ever_published(conn)
    except Exception as exc:
        log.error("ever_published update failed: %s", exc)

    cd = cfg.get("cross_dedup") or {}
    if cd.get("export_file"):
        try:
            from pathlib import Path as _P

            out = _P(cd["export_file"])
            cross_dedup.export_fingerprints(
                conn, out if out.is_absolute() else ROOT / out, float(cd.get("export_hours") or cd.get("hours") or 48),
                region=str(cfg.get("region_id") or ""),
            )
            if str(cfg.get("region_id") or "").lower() in _vc.KH_REGIONS:
                _vc.write_published_today(conn, out if out.is_absolute() else ROOT / out)
            # Incident rows (short held ones included) for the peer feed's attack waves / chronicle.
            from newsfeed import attack_wave as _aw2

            _aw2.add_incidents_to_export(conn, out if out.is_absolute() else ROOT / out)
        except Exception as exc:
            log.error("cross-feed dedup export failed: %s", exc)

    finished = now_iso()
    stats["seconds"] = round(time.monotonic() - t0, 2)
    record_run(conn, started, finished, json.dumps(stats, ensure_ascii=False, default=str))
    conn.commit()
    conn.close()

    log.info(
        "done in %.1fs: rss=%d seen=%d keyword_matched=%d keyword_filtered=%d filtered_new=%d purged=%d "
        "skipped_too_old=%d scraped_unreliable=%d "
        "dropped_page_too_old=%d no_date=%d fetched=%d fresh=%d ok=%d partial=%d failed=%d "
        "no_image=%d pending_image=%d purged_imageless=%d expired_pending=%d "
        "attachment_only=%d purged_attachment_only=%d advertorial=%d purged_advertorial=%d "
        "empty_article=%d purged_empty_article=%d "
        "url_dup=%d title_dup=%d content_dup=%d semantic_dup=%d capped=%d feed_items=%d (ok=%d other=%d) near_dups=%d",
        stats["seconds"],
        stats["rss_items"],
        stats["already_seen"],
        stats["keyword_matched"],
        stats["keyword_filtered"],
        stats["filtered_keyword"],
        stats["purged_from_feed"],
        stats["skipped_too_old"],
        stats["scraped_unreliable_date"],
        stats["dropped_page_too_old"],
        stats["no_date"],
        stats["fetched"],
        stats["fresh_collected"],
        stats["extracted_ok"],
        stats["extracted_partial"],
        stats["extracted_failed"],
        stats["skipped_no_image"],
        stats["pending_image"],
        stats["purged_imageless"],
        stats["expired_pending_image"],
        stats["attachment_only"],
        stats["purged_attachment_only"],
        stats["advertorial"],
        stats["purged_advertorial"],
        stats["empty_article"],
        stats["purged_empty_article"],
        stats["url_duplicates"],
        stats["title_duplicates"],
        stats["content_duplicates"],
        stats["semantic_duplicates"],
        stats["capped"],
        stats["feed_items"],
        stats["feed_ok"],
        stats["feed_not_ok"],
        stats.get("feed_near_duplicates", 0),
    )
    if by_source:
        log.info("by source: %s", by_source)
    if stats["notable_failures"]:
        log.info("notable extraction failures: %s", stats["notable_failures"])
    return 0 if stats.get("feed_valid", False) else 1


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
