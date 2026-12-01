"""One copy of a heavily shared feed for all region jobs (config ``shared_cache``).

The national Suspilne RSS (suspilne.media/rss/all.rss) is used by the Kharkiv,
Odesa and Dnipro jobs. Instead of three requests every run, a feed entry with
``shared_cache: <key>`` is fetched only by the job whose config says
``shared_cache.owner: true`` (Kharkiv), at most every ``min_interval_minutes``
(default 15), with conditional GET when the server sends validators. The body
and its metadata live in ``<dir>/<key>.xml`` and ``<dir>/meta.json``; the
owner's CI step commits them to the ``source-cache`` branch and every job
restores that branch before it runs. The other jobs only read the cached copy.

meta.json also carries the polite-host backoff (``polite.py``) so a refusal
seen by the owner pauses the host for every region.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


class SharedFeedCache:
    def __init__(self, directory: str | os.PathLike, owner: bool = False):
        self.dir = Path(directory)
        self.owner = bool(owner)
        self.meta: dict[str, Any] = {"feeds": {}, "hosts": {}}
        p = self.dir / "meta.json"
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.meta["feeds"] = dict(raw.get("feeds") or {})
                    self.meta["hosts"] = dict(raw.get("hosts") or {})
            except Exception as exc:  # noqa: BLE001
                log.warning("shared cache: unreadable meta.json (%s); starting empty", exc)

    # -- feeds -------------------------------------------------------------------
    def entry(self, key: str) -> dict[str, Any]:
        return dict(self.meta["feeds"].get(key) or {})

    def body(self, key: str) -> bytes | None:
        p = self.dir / f"{key}.xml"
        return p.read_bytes() if p.is_file() and p.stat().st_size > 0 else None

    def age_minutes(self, key: str, field: str = "fetched_at") -> float | None:
        t = self.entry(key).get(field)
        return None if not t else max(0.0, (time.time() - float(t)) / 60.0)

    def due(self, key: str, interval_minutes: float) -> bool:
        """Owner only: has the last attempt (success or not) aged past the interval?"""
        if not self.owner:
            return False
        last = self.age_minutes(key, "attempt_at")
        return last is None or last >= interval_minutes

    def record(self, key: str, url: str, status: int, body: bytes | None = None,
               etag: str | None = None, last_modified: str | None = None, error: str | None = None) -> None:
        if not self.owner:
            return
        e = self.entry(key)
        now = time.time()
        e.update({"url": url, "attempt_at": now, "status": status, "error": error})
        if body:
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / f"{key}.xml").write_bytes(body)
            e.update({"fetched_at": now, "etag": etag, "last_modified": last_modified, "bytes": len(body)})
        elif status == 304:
            e["fetched_at"] = now
        self.meta["feeds"][key] = e
        self.save()

    # -- hosts ---------------------------------------------------------------------
    def hosts(self) -> dict[str, Any]:
        return dict(self.meta.get("hosts") or {})

    def set_hosts(self, hosts: dict[str, Any]) -> None:
        self.meta["hosts"] = hosts

    def save(self) -> None:
        if not self.owner:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "meta.json.tmp"
        tmp.write_text(json.dumps(self.meta, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self.dir / "meta.json")


def from_config(cfg: dict, root: str | os.PathLike) -> SharedFeedCache | None:
    sc = cfg.get("shared_cache") or {}
    if not sc.get("dir"):
        return None
    d = Path(sc["dir"])
    if not d.is_absolute():
        d = Path(root) / d
    return SharedFeedCache(d, owner=bool(sc.get("owner")))
