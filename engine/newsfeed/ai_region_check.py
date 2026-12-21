"""AI regionality gate for the Kharkiv, Odesa and Dnipro feeds (18.12.2026).

Why: keyword rules keep missing general / national news that local channels repost.
18.12.2026 kharkiv-primary: the Zolochiv community channel reposted Zelensky's national
statement «Дрони збиватимуть краще: в Україну зайшов новий пакет з перехоплювачами від
російських шахедів». ``national_non_local`` saw «Зеленський», but its emergency exemption
matched «шахедів» in the title, so the post stayed ``ok`` and reached 1svobodnyi.kh.ua.

What: after all deterministic filters, dedup, freshness and volume caps, every stored item
that is about to be written to the XML of a regional feed is classified once by a cheap
OpenAI model: is this news about the feed's region? ``is_regional=false`` ->
``not_news`` / ``not_news:ai_non_regional`` (leaves the feed, stays in state.db for dedup).

Cost / safety:
  * every decision is cached in ``ai_region_cache`` (state.db, keyed by source_url + region
    family), so an article is sent to OpenAI at most once per region, ever;
  * at most ``MAX_CALLS_PER_RUN`` calls per run; 12 s timeout per call;
  * 401 / 403 / 429 (or a missing key) stop AI calls for the rest of the run;
  * any API / network / parse error keeps the item (fail-open) and is not cached;
  * Lviv and world feeds are exempt; synthetic wave / chronicle rows are skipped;
  * kill switch: env ``AI_REGION_CHECK=0``.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

MODEL = os.environ.get("AI_REGION_MODEL") or "gpt-5.4-mini"
API_URL = "https://api.openai.com/v1/chat/completions"
TIMEOUT_S = 12
MAX_CALLS_PER_RUN = 30
BODY_CHARS = 900
SKIP_REASON = "not_news:ai_non_regional"
PROMPT_VERSION = 2  # bump to re-ask the model once for every cached item
FAMILIES = ("kharkiv", "odesa", "dnipro")

REGION_NAMES = {
    "kharkiv": "Харків та Харківська область (Харківщина)",
    "odesa": "Одеса та Одеська область (Одещина)",
    "dnipro": "Дніпро та Дніпропетровська область (Дніпропетровщина)",
}

SYSTEM_PROMPT = (
    "You are an editor of a regional Ukrainian news feed. Decide whether a news item belongs "
    "in the REGIONAL feed of the target region. Answer only with JSON: "
    '{"is_regional": true|false, "reason": "short reason in Ukrainian"}.\n'
    "is_regional = true (KEEP) when the event happened in the target city / oblast, or involves "
    "its residents, local authorities, local infrastructure, local courts, or the frontline sector "
    "of that oblast, OR directly affects that region (regional power / water outages, air alerts, "
    "strikes or their consequences in that oblast, local transport, statements of officials about "
    "that city / oblast). News about a local resident that happened elsewhere (e.g. a soldier from "
    "the region killed or sentenced somewhere) is also regional.\n"
    "is_regional = false (DROP) for general national or international news: the president's "
    "national statements or addresses, Cabinet / Verkhovna Rada / ministry national decisions and "
    "bills, nationwide statistics or air-defense totals with no specific event in this oblast, war "
    "news from other oblasts or occupied territories, national economy / fuel prices, national "
    "sports, world politics. This stays false EVEN IF the target city / oblast is mentioned only in "
    "passing, in a list of many regions, in a footer, tag or source line, or as a generic example. "
    "Places named in the TITLE count: if the title names a district, hromada, town or village, "
    "treat that place as the item's location unless the text explicitly says it is in another "
    "oblast. Do not guess that a place belongs to another oblast from its name alone.\n"
    "A national statement does not become regional just because it was reposted by a local "
    "Telegram channel or local media.\n"
    "Before deciding, ignore the source attribution / channel name. If the item is a nationwide "
    "roundup, yearly / monthly statistics or a report about the whole country, and the target "
    "region appears only inside an enumeration of several oblasts / cities or only as one of "
    "several examples from different regions, answer false. Answer true only if the item "
    "describes a concrete event, decision or situation of the target region itself.\n"
    "Method: first decide what the item is mainly about (its main event and where it happened). "
    "Then check whether that main subject is the target region. If the main subject is national "
    "or covers many regions, answer false even when the target region is named somewhere in the text."
)


def family_of(region_id: str | None) -> str:
    rid = (region_id or "").lower()
    for fam in FAMILIES:
        if rid.startswith(fam):
            return fam
    return ""


def enabled_for(region_id: str | None) -> bool:
    if str(os.environ.get("AI_REGION_CHECK", "1")).strip().lower() in ("0", "false", "off", "no"):
        return False
    return bool(family_of(region_id))


def cache_region(fam: str) -> str:
    # Decisions are tied to the prompt version and the model, so a change of either re-checks once.
    base = fam if PROMPT_VERSION <= 1 else f"{fam}:v{PROMPT_VERSION}"
    return base if MODEL == "gpt-4.1-mini" else f"{base}:{MODEL}"


def ensure_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ai_region_cache ("
        " source_url TEXT NOT NULL, region TEXT NOT NULL, is_regional INTEGER NOT NULL,"
        " reason TEXT, model TEXT, checked_at TEXT DEFAULT (datetime('now')),"
        " PRIMARY KEY (source_url, region))"
    )


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"(?:^|\n)\s*Джерело\s*:.*$", " ", text, flags=re.I | re.M)
    return re.sub(r"[ \t\xa0]+", " ", text).strip()


def build_user_prompt(family: str, title: str, text: str) -> str:
    body = _clean(text)[:BODY_CHARS]
    return (f"Target region: {REGION_NAMES[family]}\n\nTitle: {(title or '').strip()}\n\n"
            f"Text:\n{body}")


class _StopRun(Exception):
    """Auth / quota error: no more AI calls this run."""


def call_openai(family: str, title: str, text: str, api_key: str, timeout: float = TIMEOUT_S) -> tuple[bool, str]:
    """Return (is_regional, reason). Raises _StopRun on 401/403/429, other exceptions on failure."""
    payload = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(family, title, text)},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        "max_completion_tokens": 200,
    }).encode()
    req = urllib.request.Request(API_URL, data=payload, method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 429):
            raise _StopRun(f"HTTP {exc.code}") from None
        raise RuntimeError(f"HTTP {exc.code}") from None
    content = data["choices"][0]["message"]["content"]
    obj = json.loads(content)
    val = obj.get("is_regional")
    if isinstance(val, str):
        val = val.strip().lower() in ("true", "yes", "1")
    if not isinstance(val, bool):
        raise ValueError("is_regional missing")
    return val, str(obj.get("reason") or "")[:300]


def stopped_confirm(stats) -> bool:
    """No confirmation call once the per-run cap is reached (then a single drop verdict is not
    trusted: the caller keeps the item by treating it as unconfirmed)."""
    return stats["ai_region_calls"] >= MAX_CALLS_PER_RUN


def _get(row, key, default=""):
    try:
        if isinstance(row, dict):
            return row.get(key, default)
        return row[key] if key in row.keys() else default
    except Exception:  # noqa: BLE001
        return default


def apply_ai_region_check(conn, rows: list, region_id: str | None, caller=None) -> tuple[list, dict]:
    """Drop non-regional items from the final output rows. Returns (rows, stats)."""
    stats = {"ai_region_calls": 0, "ai_region_cached": 0, "ai_region_dropped": 0,
             "ai_region_errors": 0, "ai_region_capped": 0}
    if not enabled_for(region_id) or not rows:
        return rows, {}
    fam = family_of(region_id)
    api_key = os.environ.get("OPENAI_API_KEY", "")
    caller = caller or call_openai
    try:
        ensure_table(conn)
    except Exception as exc:  # noqa: BLE001
        log.error("ai region: cache table unavailable: %s", exc)
        return rows, stats
    stopped = not api_key
    if stopped:
        log.warning("ai region: OPENAI_API_KEY not set, uncached items are kept")
    kept = []
    for r in rows:
        if (isinstance(r, dict) and r.get("synthetic")) or not _get(r, "id") or _get(r, "synthetic", False):
            kept.append(r)
            continue
        url = _get(r, "source_url") or _get(r, "canonical_url")
        if not url:
            kept.append(r)
            continue
        hit = conn.execute("SELECT is_regional FROM ai_region_cache WHERE source_url = ? AND region = ?",
                           (url, cache_region(fam))).fetchone()
        if hit is not None:
            stats["ai_region_cached"] += 1
            verdict = bool(hit[0])
        else:
            if stopped:
                kept.append(r)
                continue
            if stats["ai_region_calls"] >= MAX_CALLS_PER_RUN:
                stats["ai_region_capped"] += 1
                kept.append(r)
                continue
            stats["ai_region_calls"] += 1
            try:
                verdict, reason = caller(fam, _get(r, "title") or "", _get(r, "content_text") or "", api_key)
                # Confirm a DROP with a second independent call: dropping a local story is worse
                # than keeping a general one, and borderline items can flip between calls.
                if not verdict and stopped_confirm(stats):
                    log.info("ai region: drop not confirmed (run cap), item kept: %s", (_get(r, "title") or "")[:90])
                    kept.append(r)
                    continue
                if not verdict:
                    stats["ai_region_calls"] += 1
                    try:
                        verdict2, reason2 = caller(fam, _get(r, "title") or "", _get(r, "content_text") or "", api_key)
                    except _StopRun:
                        raise
                    except Exception as exc:  # noqa: BLE001  confirmation failed: keep, do not cache
                        raise RuntimeError(f"confirm failed: {type(exc).__name__}") from None
                    if verdict2:
                        log.info("ai region: drop not confirmed, item kept: %s", (_get(r, "title") or "")[:90])
                        verdict, reason = True, f"unconfirmed drop: {reason}"[:300]
            except _StopRun as exc:
                stats["ai_region_errors"] += 1
                stopped = True
                log.warning("ai region: stopping AI calls for this run (%s)", exc)
                kept.append(r)
                continue
            except Exception as exc:  # noqa: BLE001  fail-open, do not cache
                stats["ai_region_errors"] += 1
                log.warning("ai region: check failed, item kept: %s: %s", type(exc).__name__, str(exc)[:120])
                kept.append(r)
                continue
            conn.execute(
                "INSERT OR REPLACE INTO ai_region_cache (source_url, region, is_regional, reason, model)"
                " VALUES (?, ?, ?, ?, ?)", (url, cache_region(fam), 1 if verdict else 0, reason, MODEL))
            conn.commit()
            log.info("ai region: %s: %s (%s)", "regional" if verdict else "NON-REGIONAL",
                     (_get(r, "title") or "")[:90], reason[:120])
        if verdict:
            kept.append(r)
            continue
        try:
            from newsfeed.store import update_article

            update_article(conn, int(_get(r, "id")), {"extraction_status": "not_news", "skip_reason": SKIP_REASON})
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            log.error("ai region: could not mark item: %s", exc)
        stats["ai_region_dropped"] += 1
        log.info("ai region: left out of feed (%s): %s", SKIP_REASON, (_get(r, "title") or "")[:90])
    return kept, stats


def restore_recheckable(conn, region_id: str | None) -> int:
    """Put items dropped by the AI gate back to ``ok`` when the current prompt version has no
    cached decision for them (prompt changed), so they are re-checked once. Items whose current
    cached decision is still ``non-regional`` are dropped again from cache with no API call."""
    if not enabled_for(region_id):
        return 0
    fam = family_of(region_id)
    try:
        ensure_table(conn)
        cur = conn.execute(
            "UPDATE articles SET extraction_status = 'ok', skip_reason = '' "
            "WHERE extraction_status = 'not_news' AND skip_reason = ? "
            "AND NOT EXISTS (SELECT 1 FROM ai_region_cache c WHERE c.region = ? "
            "  AND (c.source_url = articles.source_url OR c.source_url = articles.canonical_url))",
            (SKIP_REASON, cache_region(fam)))
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        log.error("ai region: restore failed: %s", exc)
        return 0
    if cur.rowcount:
        log.info("ai region: %d item(s) restored for re-check (prompt v%d)", cur.rowcount, PROMPT_VERSION)
    return cur.rowcount
