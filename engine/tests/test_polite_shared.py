"""Polite hosts (honest UA, backoff after 403/429) and the shared source cache."""

import sqlite3

import pytest
import requests
from requests.adapters import HTTPAdapter

from newsfeed import polite, rss_fetch
from newsfeed.shared_cache import SharedFeedCache
from newsfeed.store import connect

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>S</title>
<item><title>Test item</title><link>https://suspilne.media/kharkiv/1-test/</link>
<pubDate>Tue, 01 Dec 2026 11:00:00 +0200</pubDate></item></channel></rss>"""

CFG = {"polite": {"hosts": ["suspilne.media", "cdn4.suspilne.media"], "min_gap_seconds": 0,
                  "backoff_minutes": 30, "backoff_max_minutes": 60,
                  "retry_after_max_minutes": 240}}


class FakeNet:
    def __init__(self):
        self.calls = []
        self.status = 200
        self.headers = {}
        self.body = RSS

    def send(self, adapter, request, **kw):
        self.calls.append((request.url, dict(request.headers)))
        r = requests.Response()
        r.status_code = self.status
        r._content = self.body
        r.headers.update(self.headers)
        r.url = request.url
        r.request = request
        return r


@pytest.fixture
def net(monkeypatch):
    fake = FakeNet()
    monkeypatch.setattr(HTTPAdapter, "send", lambda self, request, **kw: fake.send(self, request, **kw))
    return fake


@pytest.fixture
def pol(monkeypatch):
    p = polite.Polite(CFG)
    monkeypatch.setattr(polite, "POLITE", p)
    return p


def _session(p):
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 Chrome", "Sec-Fetch-Mode": "no-cors"})
    return p.install(s)


def test_honest_user_agent_only_for_polite_hosts(net, pol):
    s = _session(pol)
    s.get("https://suspilne.media/rss/all.rss")
    s.get("https://example.com/feed/")
    (u1, h1), (u2, h2) = net.calls
    assert h1["User-Agent"].startswith("KharkivNewsFeedBot/") and "github.com" in h1["User-Agent"]
    assert not any(k.lower().startswith("sec-fetch") for k in h1)
    assert h2["User-Agent"] == "Mozilla/5.0 Chrome"


def test_refusal_pauses_whole_host_group_and_grows(net, pol):
    s = _session(pol)
    t = [1_000_000.0]
    pol._clock = lambda: t[0]
    net.status = 403
    assert s.get("https://suspilne.media/kharkiv/1/").status_code == 403
    assert pol.blocked_until("cdn4.suspilne.media") == pytest.approx(t[0] + 30 * 60)
    with pytest.raises(polite.HostBackoff):
        s.get("https://cdn4.suspilne.media/images/x.jpg")
    assert len(net.calls) == 1  # no network while backed off
    t[0] += 31 * 60
    s.get("https://suspilne.media/rss/all.rss")  # refused again -> 60 min
    assert pol.blocked_until("suspilne.media") == pytest.approx(t[0] + 60 * 60)
    t[0] += 61 * 60
    net.status = 200
    s.get("https://suspilne.media/rss/all.rss")
    assert pol.blocked_until("suspilne.media") == 0 and pol.state["suspilne.media"].failures == 0


def test_retry_after_and_cap(net, pol):
    s = _session(pol)
    t = [2_000_000.0]
    pol._clock = lambda: t[0]
    net.status, net.headers = 429, {"Retry-After": "7200"}
    s.get("https://suspilne.media/rss/all.rss")
    assert pol.blocked_until("suspilne.media") == pytest.approx(t[0] + 7200)
    pol.state["suspilne.media"].failures = 10
    pol.state["suspilne.media"].until = 0
    net.headers = {}
    s.get("https://suspilne.media/rss/all.rss")
    assert pol.blocked_until("suspilne.media") == pytest.approx(t[0] + 60 * 60)


def test_backoff_steps_30_60_60_and_retry_after_limit(net, pol):
    s = _session(pol)
    t = [3_000_000.0]
    pol._clock = lambda: t[0]
    net.status = 403
    for expected in (30, 60, 60, 60):
        s.get("https://suspilne.media/rss/all.rss")
        assert pol.blocked_until("suspilne.media") == pytest.approx(t[0] + expected * 60)
        t[0] += expected * 60 + 1
    # A reasonable Retry-After longer than the cap is honoured ...
    net.status, net.headers = 429, {"Retry-After": "5400"}
    s.get("https://suspilne.media/rss/all.rss")
    assert pol.blocked_until("suspilne.media") == pytest.approx(t[0] + 5400)
    t[0] += 5401
    # ... an unreasonable one is limited to retry_after_max_minutes.
    net.headers = {"Retry-After": "86400"}
    s.get("https://suspilne.media/rss/all.rss")
    assert pol.blocked_until("suspilne.media") == pytest.approx(t[0] + 240 * 60)


def test_default_config_caps_backoff_at_60():
    from newsfeed.config import DEFAULTS
    p = polite.Polite({"polite": DEFAULTS["polite"]})
    assert (p.base_min, p.max_min, p.retry_after_max_min) == (30, 60, 240)


def test_backoff_persists_in_state_db(tmp_path, net, pol):
    db = str(tmp_path / "state.db")
    pol.record("suspilne.media", 403)
    pol.save_db(db)
    p2 = polite.Polite(CFG)
    p2.load_db(db)
    assert p2.blocked_until("suspilne.media") > 0
    assert sqlite3.connect(db).execute("SELECT failures FROM host_backoff").fetchone()[0] == 1


def _feed():
    return {"id": "suspilne", "url": "https://suspilne.media/rss/all.rss", "enabled": True,
            "category": "", "name": "S", "shared_cache": "suspilne-all", "min_interval_minutes": 15}


def test_owner_fetches_once_per_interval_others_only_read(tmp_path, net, pol):
    conn = connect(str(tmp_path / "s.db"))
    owner = SharedFeedCache(tmp_path / "cache", owner=True)
    items, st = rss_fetch.fetch_feeds([_feed()], conn, "UA", 5, "uk", shared=owner)
    assert len(net.calls) == 1 and len(items) == 1 and st["feeds_ok"] == 1
    # Second run within 15 min: cached copy, no request.
    owner2 = SharedFeedCache(tmp_path / "cache", owner=True)
    items, st = rss_fetch.fetch_feeds([_feed()], conn, "UA", 5, "uk", shared=owner2)
    assert len(net.calls) == 1 and len(items) == 1 and st["feeds_cached"] == 1
    # Another region job: never fetches, reads the copy.
    reader = SharedFeedCache(tmp_path / "cache", owner=False)
    items, _ = rss_fetch.fetch_feeds([dict(_feed(), id="suspilne-odesa")], conn, "UA", 5, "uk", shared=reader)
    assert len(net.calls) == 1 and items[0]["feed_id"] == "suspilne-odesa"
    # Due again: refused -> keeps serving the old copy and records the backoff.
    e = owner2.meta["feeds"]["suspilne-all"]
    e["attempt_at"] -= 16 * 60
    net.status = 403
    items, _ = rss_fetch.fetch_feeds([_feed()], conn, "UA", 5, "uk", shared=owner2)
    assert len(net.calls) == 2 and len(items) == 1
    assert owner2.entry("suspilne-all")["status"] == 403 and pol.blocked_until("suspilne.media")


def test_reader_without_copy_skips_feed(tmp_path, net, pol):
    conn = connect(str(tmp_path / "s.db"))
    reader = SharedFeedCache(tmp_path / "empty", owner=False)
    items, st = rss_fetch.fetch_feeds([_feed()], conn, "UA", 5, "uk", shared=reader)
    assert items == [] and st["feeds_failed"] == 1 and net.calls == []
