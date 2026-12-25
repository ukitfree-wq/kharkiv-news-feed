"""AI same-event follow-up matcher: later reports with new details on an already published event.

23.12.2026 Kharkiv: dumka.media 11:25 EET "three cars collided, two dead" (short DSNS report),
sq.com.ua 11:35 EET (medical details) and atn.ua 13:38 EET (police details) were all published as
three separate stories. semantic_dedup did not call them duplicates (sq vs dumka score 0.59 < 0.62;
atn vs dumka 0.39), and update_followup only fires when the later TITLE carries an update marker
("kilkist postrazhdalykh", "onovleno", ...), which none of them did. Besides, update_followup drops
the later item instead of linking it.

This module runs on the final output rows of every regional feed (world excluded):
  * for each output item B, earlier published items A (same feed ever_published rows, the other
    output items, plus the cross-feed peer) from the last WINDOW_HOURS are collected;
  * cheap pre-filter: embedding cosine >= EMB_MIN or shared distinctive lead stems / numbers,
    top TOP_K closest candidates;
  * a cheap OpenAI model (same provider / key as ai_region_check: OPENAI_API_KEY) classifies the
    pair (A, B):
      update    - same specific event, B adds meaningful new facts -> B stays in the feed with
                  <nf:update_of>URL of A</nf:update_of>;
      duplicate - same specific event, no meaningful new facts -> B leaves the feed as
                  duplicate_semantic (dedup:ai_followup:duplicate_of=...);
      different - different event -> B is published normally.
    Topic-agnostic: accidents, fires, explosions, strikes, arrests, outages, court cases, ...
  * every verdict is cached in ai_followup_cache (state.db), keyed by both URLs, so a pair is
    asked at most once; at most MAX_CALLS_PER_RUN calls per run; 401/403/429 stop AI calls;
  * fail-open: missing key, disabled (config ai_followup.enabled: false or env AI_FOLLOWUP=0),
    API / parse errors -> the deterministic behaviour is unchanged.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from datetime import datetime

log = logging.getLogger(__name__)

MODEL = os.environ.get("AI_FOLLOWUP_MODEL") or os.environ.get("AI_REGION_MODEL") or "gpt-6-luna"
API_URL = "https://api.openai.com/v1/chat/completions"
TIMEOUT_S = 15
MAX_CALLS_PER_RUN = 25
WINDOW_HOURS = 18.0
EMB_MIN = 0.88
TOP_K = 3
BODY_CHARS = 1100
MIN_SHARED_STEMS = 4
STEM_MIN_IDF = 3.0
PROMPT_VERSION = 1
DUP_REASON_PREFIX = "dedup:ai_followup"
VERDICTS = ("update", "duplicate", "different")

SYSTEM_PROMPT = (
    "You compare two Ukrainian local news articles. Article A was published earlier, article B later.\n"
    "Classify B relative to A into exactly one verdict:\n"
    '- "update": A and B describe the SAME specific real-world event (the same accident, fire, '
    "explosion, strike / shelling, crime, arrest, court decision, utility outage, emergency, "
    "incident, announcement about the same case) AND B adds meaningful new facts or details that A "
    "did not have: official police / rescue / medical details, cause or circumstances, exact place, "
    "time, identities or ages of victims, changed casualty count, suspects detained, charges, court "
    "outcome, restoration of services, etc.\n"
    '- "duplicate": same specific event, but B brings no meaningful new facts (a rewrite or '
    "re-report of what A already said).\n"
    '- "different": different events (e.g. two separate accidents on different streets or days, two '
    "unrelated crimes), or only the same general topic (daily statistics, round-ups / digests, "
    "forecasts, schedules, general advice), or a reaction / commentary / background story rather "
    "than new facts about the event.\n"
    'Corrections or denials of A are "different" (they are news of their own).\n'
    'Answer only with JSON: {"verdict": "update|duplicate|different", "reason": "short reason in Ukrainian"}.'
)


def enabled(cfg: dict | None) -> bool:
    if str(os.environ.get("AI_FOLLOWUP", "1")).strip().lower() in ("0", "false", "off", "no"):
        return False
    cfg = cfg or {}
    if str(cfg.get("region_id") or "").lower() == "world":
        return False
    af = cfg.get("ai_followup")
    if isinstance(af, dict) and af.get("enabled") is False:
        return False
    if af is False:
        return False
    return True


def ensure_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ai_followup_cache ("
        " later_url TEXT NOT NULL, earlier_url TEXT NOT NULL, verdict TEXT NOT NULL,"
        " reason TEXT, model TEXT, checked_at TEXT DEFAULT (datetime('now')),"
        " PRIMARY KEY (later_url, earlier_url, model))"
    )


def _cache_model() -> str:
    return MODEL if PROMPT_VERSION <= 1 else f"{MODEL}:v{PROMPT_VERSION}"


def _dt(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "").replace("T", " ")[:19])
    except Exception:
        return None


def _get(row, key, default=None):
    try:
        if isinstance(row, dict):
            return row.get(key, default)
        return row[key] if key in row.keys() else default
    except Exception:  # noqa: BLE001
        return default


def _url(row) -> str:
    return str(_get(row, "canonical_url") or _get(row, "source_url") or "")


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def build_user_prompt(a: dict, b: dict) -> str:
    def part(label, r):
        return (f"Article {label} (published {str(_get(r, 'published_at') or '')[:16]}):\n"
                f"Title: {(_get(r, 'title') or '').strip()}\n"
                f"Text: {_clean(_get(r, 'content_text') or '')[:BODY_CHARS]}\n")
    return part("A", a) + "\n" + part("B", b)


class _StopRun(Exception):
    """Auth / quota error: no more AI calls this run."""


def call_openai(a: dict, b: dict, api_key: str, timeout: float = TIMEOUT_S) -> tuple[str, str]:
    payload = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(a, b)},
        ],
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 400,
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
    obj = json.loads(data["choices"][0]["message"]["content"])
    verdict = str(obj.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        raise ValueError(f"bad verdict {verdict!r}")
    return verdict, str(obj.get("reason") or "")[:300]


def _is_special(row) -> bool:
    if _get(row, "synthetic"):
        return True
    return "/chronicle/" in _url(row)


def load_published(conn, hours: float = WINDOW_HOURS + 6) -> list[dict]:
    import sqlite3

    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, title, content_text, canonical_url, source_url, published_at, publisher"
        " FROM articles WHERE datetime(published_at) >= datetime('now', ?)"
        " AND COALESCE(ever_published, 0) = 1 AND canonical_url IS NOT NULL AND canonical_url != ''",
        (f"-{int(hours * 60)} minutes",),
    ).fetchall()
    return [dict(r) for r in rows]


def candidates_for(bdoc, refs: list, idf, window_hours: float = WINDOW_HOURS,
                   emb_min: float = EMB_MIN, top_k: int = TOP_K) -> list[tuple]:
    """refs: [(ref dict, ref doc)]. Returns [(score, ref, hours)] of pre-filtered earlier items."""
    from newsfeed.update_followup import DIGEST_RE, GENERIC_STEMS

    out = []
    bt = _dt(bdoc.published_at)
    if bt is None or bdoc.emb is None:
        return out
    for ref, rdoc in refs:
        if not _url(ref) or rdoc.emb is None:
            continue
        at = _dt(rdoc.published_at)
        if at is None:
            continue
        gap = (bt - at).total_seconds() / 3600.0
        if gap <= 0 or gap > window_hours:
            continue
        if DIGEST_RE.search(rdoc.title or ""):
            continue
        emb = float(bdoc.emb @ rdoc.emb)
        shared = [w for w in (bdoc.lead & rdoc.lead)
                  if idf.stem_idf(w) >= STEM_MIN_IDF and w not in GENERIC_STEMS]
        nums = {w for w in shared if any(ch.isdigit() for ch in w)}
        if emb >= emb_min or len(shared) >= MIN_SHARED_STEMS or (nums and len(shared) >= 2):
            out.append((emb + 0.01 * min(len(shared), 5), ref, gap))
    out.sort(key=lambda x: -x[0])
    return out[:top_k]


def apply_ai_followups(conn, rows: list, cfg: dict | None, peers: list[dict] | None = None,
                       embedder=None, sem_s: dict | None = None, caller=None,
                       api_key: str | None = None) -> tuple[list, dict]:
    """Mark updates with ``update_of`` and drop no-new-fact duplicates. Returns (rows, stats)."""
    stats = {"ai_followup_calls": 0, "ai_followup_cached": 0, "ai_followup_updates": 0,
             "ai_followup_duplicates": 0, "ai_followup_errors": 0}
    if not enabled(cfg) or not rows:
        return rows, {}
    from pathlib import Path

    from newsfeed.semantic_dedup import Idf, embed_input, make_doc
    from newsfeed.store import update_article
    from newsfeed.update_followup import DIGEST_RE

    api_key = (api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")).strip()
    caller = caller or call_openai
    ensure_table(conn)
    sem_s = sem_s or {}

    items = [r for r in rows if not _is_special(r) and _get(r, "id") and _url(r)
             and not DIGEST_RE.search(_get(r, "title") or "")]
    if not items:
        return rows, stats
    refs_raw: dict[str, dict] = {}
    for r in load_published(conn):
        refs_raw[_url(r)] = r
    for r in items:
        refs_raw.setdefault(_url(r), dict(r))
    for p in peers or []:
        u = _url(p)
        if u and u not in refs_raw:
            refs_raw[u] = p

    docs = {u: make_doc(u, r.get("title") or "", r.get("content_text") or "", r.get("published_at"),
                        r.get("publisher") or "") for u, r in refs_raw.items()}
    idf = Idf(list(docs.values()))
    if embedder is None:
        from newsfeed.semantic_dedup import Embedder

        embedder = Embedder(sem_s, Path(__file__).resolve().parents[1])
    todo = [d for d in docs.values() if d.emb is None]
    vecs = embedder.embed([embed_input(d, int(sem_s.get("text_chars", 800))) for d in todo])
    for d, v in zip(todo, vecs):
        d.emb = v
    ref_pairs = [(refs_raw[u], docs[u]) for u in refs_raw]

    model_key = _cache_model()
    links: dict[str, str] = {}
    for u, tgt in conn.execute("SELECT later_url, earlier_url FROM ai_followup_cache"
                               " WHERE verdict = 'update' AND model = ?", (model_key,)):
        links[u] = tgt

    def root_of(u: str) -> str:
        seen = set()
        while u in links and u not in seen:
            seen.add(u)
            u = links[u]
        return u

    stopped = not api_key
    if stopped:
        log.warning("ai follow-up: OPENAI_API_KEY not set, items are left unchanged")
    drop_urls: dict[str, str] = {}
    update_of: dict[str, str] = {}
    ordered = sorted(items, key=lambda r: str(_get(r, "published_at") or ""))
    for b in ordered:
        bu = _url(b)
        bdoc = docs.get(bu)
        if bdoc is None:
            continue
        cands = candidates_for(bdoc, [(r, d) for r, d in ref_pairs if _url(r) != bu], idf)
        verdicts = []
        for _, ref, _gap in cands:
            au = _url(ref)
            hit = conn.execute(
                "SELECT verdict FROM ai_followup_cache WHERE later_url = ? AND earlier_url = ? AND model = ?",
                (bu, au, model_key)).fetchone()
            if hit is not None:
                stats["ai_followup_cached"] += 1
                verdicts.append((hit[0], ref, au))
                continue
            if stopped or stats["ai_followup_calls"] >= MAX_CALLS_PER_RUN:
                continue
            stats["ai_followup_calls"] += 1
            try:
                verdict, reason = caller(ref, dict(b), api_key)
                if verdict not in VERDICTS:
                    raise ValueError(f"bad verdict {verdict!r}")
            except _StopRun as exc:
                stats["ai_followup_errors"] += 1
                stopped = True
                log.warning("ai follow-up: stopping AI calls for this run (%s)", exc)
                continue
            except Exception as exc:  # noqa: BLE001  fail-open, not cached
                stats["ai_followup_errors"] += 1
                log.warning("ai follow-up: check failed, item unchanged: %s: %s",
                            type(exc).__name__, str(exc)[:120])
                continue
            conn.execute(
                "INSERT OR REPLACE INTO ai_followup_cache (later_url, earlier_url, verdict, reason, model)"
                " VALUES (?, ?, ?, ?, ?)", (bu, au, verdict, reason, model_key))
            conn.commit()
            log.info("ai follow-up: %s: %s  <=  %s (%s)", verdict, (_get(b, "title") or "")[:70],
                     (ref.get("title") or "")[:70], reason[:120])
            verdicts.append((verdict, ref, au))
        ups = [(ref, au) for v, ref, au in verdicts if v == "update"]
        dups = [(ref, au) for v, ref, au in verdicts if v == "duplicate"]
        if ups:
            ref, au = min(ups, key=lambda x: str(x[0].get("published_at") or ""))
            target = root_of(au)
            update_of[bu] = target
            links[bu] = target
        elif dups:
            drop_urls[bu] = dups[0][1]

    kept = []
    for r in rows:
        u = _url(r)
        if u in drop_urls and not _is_special(r):
            try:
                update_article(conn, int(_get(r, "id")), {
                    "extraction_status": "duplicate_semantic",
                    "skip_reason": f"{DUP_REASON_PREFIX}:duplicate_of={drop_urls[u]}"})
                conn.commit()
            except Exception as exc:  # noqa: BLE001
                log.error("ai follow-up: could not mark duplicate: %s", exc)
                kept.append(r)
                continue
            stats["ai_followup_duplicates"] += 1
            log.info("ai follow-up: duplicate left out of feed: %s", (_get(r, "title") or "")[:90])
            continue
        if u in update_of:
            r = dict(r)
            r["update_of"] = update_of[u]
            stats["ai_followup_updates"] += 1
        kept.append(r)
    return kept, stats
