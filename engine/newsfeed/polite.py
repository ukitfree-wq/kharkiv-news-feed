"""Polite access to sources that rate-limit us (config ``polite``).

suspilne.media sits behind Cloudflare and answered ~45 % of our RSS requests
with 403 when we polled it every 2 minutes from three jobs with a browser
User-Agent. For the hosts listed in ``polite.hosts`` every request made by the
engine (RSS, article pages, image mirror) goes through ``PoliteAdapter``, which

* sends an honest, stable bot User-Agent with a contact URL and drops the
  browser-only ``Sec-Fetch-*`` headers (no disguise);
* serialises requests to the host with a minimum gap (``min_gap_seconds``);
* after a 403 or 429 stops talking to the whole host group (suspilne.media and
  cdn4.suspilne.media are one group) for ``backoff_minutes``, doubling on every
  further refusal up to ``backoff_max_minutes`` (60: 30, 60, 60, ...). A longer
  Retry-After from the server is honoured up to ``retry_after_max_minutes``
  (240); a successful answer resets the count. While backed off, requests
  raise ``HostBackoff`` without touching the network.

The backoff is kept in the region's state.db (table ``host_backoff``) and,
for the job that owns the shared source cache, in its ``meta.json`` so all
three region jobs respect it (see ``shared_cache.py``). Nothing here tries to
get around a refusal: no proxies, no rotating identities, no challenge solving.
"""

from __future__ import annotations

import atexit
import email.utils
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

log = logging.getLogger(__name__)

DEFAULT_UA = "KharkivNewsFeedBot/1.0 (+https://github.com/ukitfree-wq/kharkiv-news-feed)"
REFUSED = (403, 429)


class HostBackoff(requests.RequestException):
    """Raised instead of a request while the host group is backed off.
    Not a ConnectionError, so retry loops treat it as final."""


def group_of(host: str) -> str:
    parts = (host or "").lower().strip(".").split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else (host or "").lower()


@dataclass
class HostState:
    until: float = 0.0  # epoch seconds
    failures: int = 0
    last_status: int | None = None
    updated: float = 0.0


class Polite:
    def __init__(self, cfg: dict | None = None):
        pc = (cfg or {}).get("polite") or {}
        self.hosts = [str(h).lower() for h in (pc.get("hosts") or [])]
        self.user_agent = str(pc.get("user_agent") or DEFAULT_UA)
        self.min_gap = float(pc.get("min_gap_seconds") if pc.get("min_gap_seconds") is not None else 2.0)
        self.base_min = float(pc.get("backoff_minutes") or 30)
        self.max_min = float(pc.get("backoff_max_minutes") or 60)
        self.retry_after_max_min = max(self.max_min, float(pc.get("retry_after_max_minutes") or 240))
        self.state: dict[str, HostState] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._mu = threading.Lock()
        self._clock = time.time
        self._sleep = time.sleep
        self.requests = 0
        self.refusals = 0
        self.skipped = 0

    @property
    def enabled(self) -> bool:
        return bool(self.hosts)

    def handles(self, url_or_host: str) -> bool:
        host = urlparse(url_or_host).hostname if "://" in url_or_host else url_or_host
        host = (host or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    # -- backoff state -------------------------------------------------------
    def _st(self, group: str) -> HostState:
        with self._mu:
            return self.state.setdefault(group, HostState())

    def blocked_until(self, url_or_host: str) -> float:
        """Epoch until which the host's group is backed off (0 if not)."""
        host = urlparse(url_or_host).hostname if "://" in url_or_host else url_or_host
        st = self.state.get(group_of(host or ""))
        if st and st.until > self._clock():
            return st.until
        return 0.0

    def record(self, host: str, status: int, retry_after: str | None = None) -> None:
        st = self._st(group_of(host))
        now = self._clock()
        with self._mu:
            st.last_status = status
            st.updated = now
            if status in REFUSED:
                st.failures += 1
                minutes = min(self.max_min, self.base_min * (2 ** (st.failures - 1)))
                wait = minutes * 60
                ra = _retry_after_seconds(retry_after, now)
                if ra and ra > wait:
                    wait = min(ra, self.retry_after_max_min * 60)
                st.until = max(st.until, now + wait)
                self.refusals += 1
            elif status < 400:
                st.failures = 0
                st.until = 0.0
        if status in REFUSED:
            log.warning(
                "polite: %s answered HTTP %s; not contacting %s for %.0f min (refusal #%d in a row)",
                host, status, group_of(host), (st.until - now) / 60, st.failures,
            )

    def merge(self, group: str, until: float, failures: int, last_status: int | None, updated: float = 0.0) -> None:
        st = self._st(group)
        with self._mu:
            if until > st.until:
                st.until = until
            if failures > st.failures:
                st.failures = failures
            if updated >= st.updated and last_status is not None:
                st.last_status = last_status
                st.updated = updated

    def as_dict(self) -> dict[str, dict[str, Any]]:
        return {
            g: {"until": s.until, "failures": s.failures, "last_status": s.last_status, "updated": s.updated}
            for g, s in self.state.items()
        }

    # -- request path ----------------------------------------------------------
    def before(self, url: str) -> None:
        host = (urlparse(url).hostname or "").lower()
        until = self.blocked_until(host)
        if until:
            self.skipped += 1
            raise HostBackoff(f"{group_of(host)} backed off for {max(0, until - self._clock()) / 60:.0f} more min")
        group = group_of(host)
        with self._mu:
            lock = self._locks.setdefault(group, threading.Lock())
        lock.acquire()
        try:
            wait = self._last.get(group, 0.0) + self.min_gap - time.monotonic()
            if wait > 0:
                self._sleep(wait)
            # Another thread may have been refused while we waited.
            until = self.blocked_until(host)
            if until:
                self.skipped += 1
                raise HostBackoff(f"{group} backed off")
        except BaseException:
            lock.release()
            raise
        self._held = getattr(self, "_held", {})
        self._held[threading.get_ident()] = lock

    def after(self, url: str, status: int | None, retry_after: str | None = None) -> None:
        host = (urlparse(url).hostname or "").lower()
        group = group_of(host)
        self._last[group] = time.monotonic()
        lock = getattr(self, "_held", {}).pop(threading.get_ident(), None)
        if status is not None:
            self.requests += 1
            self.record(host, status, retry_after)
        if lock is not None:
            lock.release()

    def install(self, session: requests.Session) -> requests.Session:
        if not self.enabled:
            return session
        adapter = PoliteAdapter(self)
        for h in self.hosts:
            session.mount(f"https://{h}/", adapter)
            session.mount(f"http://{h}/", adapter)
        return session

    # -- persistence -------------------------------------------------------------
    def load_db(self, db) -> None:
        """db: an open sqlite3 connection (the run's own, avoids lock waits) or a path."""
        try:
            con = db if isinstance(db, sqlite3.Connection) else sqlite3.connect(db, timeout=30)
            try:
                _ensure_table(con)
                for g, until, failures, last_status, updated in con.execute(
                    "SELECT host, until, failures, last_status, updated FROM host_backoff"
                ):
                    self.merge(g, float(until or 0), int(failures or 0), last_status, float(updated or 0))
            finally:
                if con is not db:
                    con.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("polite: could not read host_backoff: %s", exc)

    def save_db(self, db_path: str) -> None:
        if not self.state:
            return
        try:
            con = sqlite3.connect(db_path, timeout=30)
            try:
                _ensure_table(con)
                for g, s in self.state.items():
                    con.execute(
                        "INSERT INTO host_backoff(host, until, failures, last_status, updated) VALUES (?,?,?,?,?) "
                        "ON CONFLICT(host) DO UPDATE SET until=excluded.until, failures=excluded.failures, "
                        "last_status=excluded.last_status, updated=excluded.updated",
                        (g, s.until, s.failures, s.last_status, s.updated),
                    )
                con.commit()
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("polite: could not save host_backoff: %s", exc)


class PoliteAdapter(HTTPAdapter):
    def __init__(self, polite: Polite, **kw):
        super().__init__(**kw)
        self.polite = polite

    def send(self, request, **kwargs):  # noqa: D401
        p = self.polite
        p.before(request.url)
        status = None
        retry_after = None
        try:
            request.headers["User-Agent"] = p.user_agent
            for k in [k for k in request.headers if k.lower().startswith("sec-fetch-")]:
                del request.headers[k]
            resp = super().send(request, **kwargs)
            status = resp.status_code
            retry_after = resp.headers.get("Retry-After")
            return resp
        finally:
            p.after(request.url, status, retry_after)


def _retry_after_seconds(value: str | None, now: float) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        dt = email.utils.parsedate_to_datetime(value)
        return max(0.0, dt.timestamp() - now)
    except Exception:  # noqa: BLE001
        return None


def _ensure_table(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS host_backoff (host TEXT PRIMARY KEY, until REAL, failures INTEGER, "
        "last_status INTEGER, updated REAL)"
    )


# Process-wide instance: configured once by main (or the probe); a no-op until then.
POLITE = Polite()


def configure(cfg: dict, db_path: str | None = None, shared=None, conn=None) -> Polite:
    """Configure the process-wide instance, load saved backoff and save it at exit."""
    global POLITE
    POLITE = Polite(cfg)
    if not POLITE.enabled:
        return POLITE
    if conn is not None or db_path:
        POLITE.load_db(conn if conn is not None else db_path)
    if shared is not None:
        for g, d in (shared.hosts() or {}).items():
            POLITE.merge(g, float(d.get("until") or 0), int(d.get("failures") or 0), d.get("last_status"),
                         float(d.get("updated") or 0))
    for g, s in POLITE.state.items():
        if s.until > time.time():
            log.info("polite: %s backed off for %.0f more min (refusals in a row: %d)",
                     g, (s.until - time.time()) / 60, s.failures)

    def _persist(p=POLITE):
        if db_path:
            p.save_db(db_path)
        if shared is not None and shared.owner:
            shared.set_hosts(p.as_dict())
            shared.save()
        if p.requests or p.skipped:
            log.info("polite: %d request(s) to %s, %d refused, %d skipped while backed off",
                     p.requests, ", ".join(p.hosts), p.refusals, p.skipped)

    atexit.register(_persist)
    return POLITE


def install(session: requests.Session) -> requests.Session:
    return POLITE.install(session)
