"""Load config.yaml and the feed list (feeds.yaml or feeds.txt)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict[str, Any] = {
    "feeds_file": "feeds.yaml",
    "title_keywords_file": "title_keywords.txt",
    "region": {
        "hl": "uk",
        "gl": "UA",
        "ceid": "UA:uk",
        "language": "uk",
        "feed_title": "Харків — агреговані новини",
        "feed_description": "Повний текст, світлини та вбудовані відео з харківських видань.",
        "feed_link": "https://infocity.kharkiv.ua/",
    },
    "max_age_minutes": 30,
    "future_grace_minutes": 5,
    "default_timezone": "Europe/Kiev",
    "feed_retention": {"max_items": 30, "max_age_days": 3},
    "window": {"max_items": 30, "max_age_days": 3, "ttl_minutes": 5},
    "extraction": {
        "include_failed": True,
        "min_text_chars": 250,
        "timeout_seconds": 15,
        "concurrency": 5,
        "max_new_articles_per_run": 150,
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "accept_language": "uk-UA,uk;q=0.9,ru;q=0.5,en;q=0.4",
    },
    "decode": {
        "timeout_seconds": 20,
        "chunk_size": 5,
        "interval": 0.35,
        "pause_between_chunks": 1.0,
        "wave_size": 20,
    },
    "dedup": {
        "title_similarity_threshold": 87,
        "content_similarity_threshold": 0.58,
        "lookback_days": 14,
    },
    "paths": {
        "database": "data/state.db",
        "output_feed": "output/feed.xml",
        "extra_output_feed": "/workspace/news_feed.xml",
    },
    "request": {"rss_timeout_seconds": 20},
    # Hosts that rate-limit us get an honest bot User-Agent, a gap between requests
    # and an exponential pause after 403/429 (newsfeed/polite.py). Suffix match.
    "polite": {
        "hosts": ["suspilne.media", "www.suspilne.media", "cdn4.suspilne.media"],
        "user_agent": "KharkivNewsFeedBot/1.0 (+https://github.com/ukitfree-wq/kharkiv-news-feed)",
        "min_gap_seconds": 2,
        "backoff_minutes": 30,
        # Pause 30, then 60, 60, ... min (capped) so items published during a pause
        # still fit Suspilne's 120-min intake window when it ends.
        "backoff_max_minutes": 60,
        # An explicit Retry-After from the server is honoured up to this long.
        "retry_after_max_minutes": 240,
    },
    # Feeds with `shared_cache: <key>` are fetched by the owner job only and read
    # by the others from the source-cache branch (newsfeed/shared_cache.py).
    "shared_cache": {"dir": "data/source-cache", "owner": False},
}


def _merge(base: dict, override: dict | None) -> dict:
    out = dict(base)
    if not override:
        return out
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], val)
        else:
            out[key] = val
    return out


def _normalize_feed(entry: Any, index: int) -> dict[str, Any] | None:
    if isinstance(entry, str):
        url = entry.strip()
        if not url or url.startswith("#"):
            return None
        return {"id": f"feed-{index}", "url": url, "enabled": True, "category": "", "name": ""}
    if not isinstance(entry, dict) or not entry.get("url"):
        return None
    return {
        "id": str(entry.get("id") or f"feed-{index}"),
        "url": str(entry["url"]).strip(),
        "enabled": bool(entry.get("enabled", True)),
        "category": str(entry.get("category") or ""),
        "name": str(entry.get("name") or ""),
        # Optional: one cached copy shared by all region jobs (newsfeed/shared_cache.py).
        **({"shared_cache": str(entry["shared_cache"])} if entry.get("shared_cache") else {}),
        **({"min_interval_minutes": float(entry["min_interval_minutes"])} if entry.get("min_interval_minutes") else {}),
        # Optional per-source intake window (minutes) instead of the global max_age_minutes.
        **({"intake_minutes": int(entry["intake_minutes"])} if entry.get("intake_minutes") else {}),
        # Optional: item links matching this regex are ignored (opinion columns, blogs,
        # Russian-language mirrors of a source, ...). Matched case-insensitively.
        **({"exclude_url_re": str(entry["exclude_url_re"])} if entry.get("exclude_url_re") else {}),
        # Primary sources (newsfeed/telegram.py): `type: telegram` reads the public web
        # preview t.me/s/<channel>; `require_text_re` keeps only posts whose text matches
        # (national channels: Kharkiv stories only).
        **({"type": str(entry["type"])} if entry.get("type") else {}),
        **({"channel": str(entry["channel"])} if entry.get("channel") else {}),
        **({"require_text_re": str(entry["require_text_re"])} if entry.get("require_text_re") else {}),
        # `require_region_places: true`: same idea, but against the region's full place list
        # (forward_places keywords + guards) instead of a hand-written regex.
        **({"require_region_places": True} if entry.get("require_region_places") else {}),
        # Optional per-channel Telegram minimum cleaned-text length (newsfeed/min_length.py),
        # e.g. 400 for the top official channels while the feed default stays 550.
        **({"tg_min_chars": int(entry["tg_min_chars"])} if entry.get("tg_min_chars") else {}),
        # Optional: HTML category pages read instead of the RSS when the RSS fails
        # (newsfeed/html_listing.py), e.g. pushkinska.net whose feeds answer HTTP 500.
        **(
            {"html_fallback_urls": [str(u) for u in entry["html_fallback_urls"] if u]}
            if isinstance(entry.get("html_fallback_urls"), list) and entry.get("html_fallback_urls")
            else {}
        ),
    }


def load_feeds_file(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    if path.suffix.lower() in {".yaml", ".yml"}:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(raw, dict):
            entries = raw.get("feeds") or raw.get("urls") or []
        elif isinstance(raw, list):
            entries = raw
        else:
            entries = []
    else:
        # feeds.txt: one URL per line, # comments
        entries = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                entries.append(line)
    feeds = []
    for i, entry in enumerate(entries):
        item = _normalize_feed(entry, i)
        if item:
            feeds.append(item)
    return feeds


def config_path_from_env() -> Path | None:
    """NEWSFEED_CONFIG=regions/odesa/config.yaml selects a region config (relative to engine/)."""
    raw = os.environ.get("NEWSFEED_CONFIG", "").strip()
    if not raw:
        return None
    p = Path(raw)
    p = p if p.is_absolute() else ROOT / p
    if not p.is_file():
        # Never fall back to the defaults (= the Kharkiv feed) for a region run.
        raise FileNotFoundError(f"NEWSFEED_CONFIG points to a missing file: {p}")
    return p


def load_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = path or config_path_from_env() or (ROOT / "config.yaml")
    raw: dict[str, Any] = {}
    if cfg_path.is_file():
        with cfg_path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
    cfg = _merge(DEFAULTS, raw)

    for key in ("database", "output_feed"):
        p = Path(cfg["paths"][key])
        cfg["paths"][key] = str(p if p.is_absolute() else ROOT / p)
    extra = cfg["paths"].get("extra_output_feed")
    if extra:
        cfg["paths"]["extra_output_feed"] = str(Path(extra))

    feeds: list[dict[str, Any]] = []
    if raw.get("feeds"):
        feeds = [f for f in (_normalize_feed(e, i) for i, e in enumerate(raw["feeds"])) if f]
    else:
        feeds_path = Path(cfg.get("feeds_file") or "feeds.yaml")
        if not feeds_path.is_absolute():
            feeds_path = ROOT / feeds_path
        feeds = load_feeds_file(feeds_path)
        if not feeds:
            txt = ROOT / "feeds.txt"
            if txt.is_file():
                feeds = load_feeds_file(txt)

    # Fallback: build Google News topic URLs from region + topics, if present.
    if not feeds and raw.get("topics"):
        region = cfg["region"]
        query = (
            f"hl={quote(str(region.get('hl') or 'pl'))}"
            f"&gl={quote(str(region.get('gl') or 'PL'))}"
            f"&ceid={quote(str(region.get('ceid') or 'PL:pl'), safe=':')}"
        )
        for i, topic in enumerate(raw["topics"]):
            topic = str(topic).strip()
            if topic.upper() == "TOP":
                url = f"https://news.google.com/rss?{query}"
            else:
                url = f"https://news.google.com/rss/headlines/section/topic/{quote(topic)}?{query}"
            feeds.append({"id": topic.lower(), "url": url, "enabled": True, "category": topic.upper(), "name": topic})

    cfg["feeds"] = feeds
    cfg["feeds_enabled"] = [f for f in feeds if f.get("enabled", True)]

    # feed_retention is the official published-feed cap; fall back to window.*
    # This only limits the XML output. Dedup history in state.db is unchanged.
    retention = cfg.get("feed_retention") or {}
    window = cfg.get("window") or {}
    cfg["feed_retention"] = {
        "max_items": int(retention.get("max_items") or window.get("max_items") or 30),
        "max_age_days": int(retention.get("max_age_days") or window.get("max_age_days") or 3),
        # Optional stricter output window (minutes) and "only posts of the current
        # calendar day in default_timezone" (kharkiv-primary: fresh posts from today only).
        "max_age_minutes": int(retention["max_age_minutes"]) if retention.get("max_age_minutes") else None,
        "same_calendar_day": bool(retention.get("same_calendar_day", False)),
    }
    cfg["max_age_minutes"] = int(cfg.get("max_age_minutes") or 30)
    kw_path = Path(cfg.get("title_keywords_file") or "title_keywords.txt")
    if not kw_path.is_absolute():
        kw_path = ROOT / kw_path
    cfg["title_keywords_file"] = str(kw_path)
    guards = cfg.get("title_keyword_guards_file")
    if guards:
        gp = Path(guards)
        cfg["title_keyword_guards_file"] = str(gp if gp.is_absolute() else ROOT / gp)
    cfg["future_grace_minutes"] = int(cfg.get("future_grace_minutes") or 5)
    return cfg
