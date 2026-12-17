"""HTML listing fallback for an RSS source that fails (pushkinska.net feeds answer HTTP 500)."""

from pathlib import Path

from newsfeed import rss_fetch
from newsfeed.config import _normalize_feed
from newsfeed.html_listing import known_slugs, parse_listing

FEED = {
    "id": "pushkinska",
    "url": "https://pushkinska.net/feed/",
    "name": "Пушкінська",
    "category": "Одеса",
    "html_fallback_urls": ["https://pushkinska.net/odessa/", "https://pushkinska.net/finance/"],
}

# Grid layout (/odessa/): cards are <div id="post-N">, titles truncated with "...".
GRID = """<html><body>
<div class="pfy-post-slider-item"><h4 class="pfy-post-title"><a href="https://pushkinska.net/sport/slider-no-id/">Слайдер</a></h4></div>
<div id="post-100925" class="col-lg-4 col-md-6 post-100925 post type-post status-publish format-standard hentry category-odessa category-finance">
<div class="pfy-post-thumb"><a class="post-thumb" href="https://pushkinska.net/odessa/kurs-valyut-v-odesi-17-grudnya-2026/"><img src="x.jpg"/></a></div>
<div class="pfy-post-content"><a class="benqu-cate-name" href="https://pushkinska.net/odessa/"><span>Одеса</span></a>
<h4 class="pfy-post-title"><a href="https://pushkinska.net/odessa/kurs-valyut-v-odesi-17-grudnya-2026/">Курс валют в Одесі 17 грудня 2026: скільки коштують долар,...</a></h4>
<ul class="pfy-post-gd-meta"><li><i class="fal fa-calendar-alt"></i> Гру 12, 2026</li></ul></div></div>
<div id="post-100827" class="col-lg-4 post-100827 post type-post hentry category-odessa category-polytyka">
<h4 class="pfy-post-title"><a href="https://pushkinska.net/polytyka/obmin-polonenymy-15-i-16-grudnya-2026/">Обмін полоненими 15 і 16 грудня 2026: що відомо...</a></h4>
<ul class="pfy-post-gd-meta"><li><i class="fal fa-calendar-alt"></i> Гру 12, 2026</li></ul></div>
</body></html>"""

# List layout (/finance/): cards are <article id="post-N">, heading has a title attribute.
LIST = """<html><body>
<article id="post-100925" class="pfy-post-item d-flex post-100925 post type-post hentry category-finance">
<h3 title="Курс валют в Одесі 17 грудня 2026: скільки коштують долар, євро та злотий" class="pfy-post-title"><a href="https://pushkinska.net/odessa/kurs-valyut-v-odesi-17-grudnya-2026/">Курс валют в Одесі 17 грудня 2026: скільки...</a></h3></article>
<article id="post-100775" class="pfy-post-item d-flex post-100775 post type-post hentry category-finance">
<h3 title="Що буде з доларом і євро до кінця грудня 2026 року" class="pfy-post-title"><a href="https://pushkinska.net/finance/shho-bude-z-dolarom/">Що буде з доларом і євро до кінця...</a></h3></article>
</body></html>"""


def test_parse_grid_cards_guid_and_no_listing_date():
    items = parse_listing(GRID.encode(), "https://pushkinska.net/odessa/", FEED)
    assert [it["guid"] for it in items] == [
        "https://pushkinska.net/?p=100925",
        "https://pushkinska.net/?p=100827",
    ]
    # A post linked under another section but listed in the Odesa category is kept.
    assert items[1]["source_url"] == "https://pushkinska.net/polytyka/obmin-polonenymy-15-i-16-grudnya-2026/"
    # Slider links without a post id are ignored; listing dates are never used.
    assert all("slider" not in it["source_url"] for it in items)
    assert all(it["published_at"] is None and it["feed_published_raw"] == "" for it in items)
    assert items[0]["feed_id"] == "pushkinska" and items[0]["publisher"] == "Пушкінська"


def test_parse_list_layout_prefers_full_title_attribute():
    items = parse_listing(LIST.encode(), "https://pushkinska.net/finance/", FEED)
    assert [it["guid"] for it in items] == ["https://pushkinska.net/?p=100925", "https://pushkinska.net/?p=100775"]
    assert items[0]["title"] == "Курс валют в Одесі 17 грудня 2026: скільки коштують долар, євро та злотий"


def test_config_keeps_html_fallback_urls():
    f = _normalize_feed({"id": "pushkinska", "url": FEED["url"], "html_fallback_urls": FEED["html_fallback_urls"]}, 0)
    assert f["html_fallback_urls"] == FEED["html_fallback_urls"]
    assert "html_fallback_urls" not in _normalize_feed({"id": "x", "url": "https://example.com/feed/"}, 1)


def _state():
    from newsfeed.store import connect
    import tempfile

    conn = connect(Path(tempfile.mkdtemp()) / "s.db")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS articles (source_url TEXT, canonical_url TEXT, guid TEXT, extraction_status TEXT)"
    )
    # Stored earlier from the RSS: currency article under /raznoe/ with the ?p= guid.
    conn.execute(
        "INSERT INTO articles (source_url, canonical_url, guid, extraction_status) VALUES (?,?,?,?)",
        (
            "https://pushkinska.net/raznoe/kurs-valyut-v-odesi-17-grudnya-2026/",
            "https://pushkinska.net/raznoe/kurs-valyut-v-odesi-17-grudnya-2026",
            "https://pushkinska.net/?p=100925",
            "ok",
        ),
    )
    return conn


def test_known_slugs_ignore_section_and_other_hosts():
    conn = _state()
    conn.execute(
        "INSERT INTO articles (source_url, canonical_url, guid, extraction_status) VALUES (?,?,?,?)",
        ("https://other.example/odessa/obmin-polonenymy-15-i-16-grudnya-2026/", "", "", "ok"),
    )
    slugs = known_slugs(conn, "pushkinska.net")
    assert "kurs-valyut-v-odesi-17-grudnya-2026" in slugs
    assert "obmin-polonenymy-15-i-16-grudnya-2026" not in slugs


class _Resp:
    def __init__(self, status, content=b""):
        self.status_code = status
        self.content = content
        self.headers = {}
        self.text = content.decode("utf-8", "replace")


def _session(monkeypatch, rss_status):
    pages = {
        "https://pushkinska.net/odessa/": GRID.encode(),
        "https://pushkinska.net/finance/": LIST.encode(),
    }
    calls = []

    def fake_get(self, url, headers=None, timeout=None):
        calls.append(url)
        if url == FEED["url"]:
            return _Resp(rss_status, b"<html><title>Database Error</title></html>")
        return _Resp(200, pages[url])

    monkeypatch.setattr(rss_fetch.requests.Session, "get", fake_get)
    monkeypatch.setattr("newsfeed.html_listing.time.sleep", lambda s: None)
    return calls


def test_fallback_used_when_rss_fails_and_seen_slugs_skipped(monkeypatch):
    calls = _session(monkeypatch, 500)
    conn = _state()
    items, stats = rss_fetch.fetch_feeds([dict(FEED)], conn, "UA", 5, "uk")
    assert "https://pushkinska.net/odessa/" in calls
    guids = sorted(it["guid"] for it in items)
    # The currency article is stored under /raznoe/: skipped by slug even though the
    # listing links it under /odessa/.
    assert guids == ["https://pushkinska.net/?p=100775", "https://pushkinska.net/?p=100827"]
    assert stats["feeds_ok"] == 1 and stats["feeds_failed"] == 0


def test_rss_ok_does_not_touch_listings(monkeypatch):
    rss = (
        b'<?xml version="1.0"?><rss version="2.0"><channel><title>P</title>'
        b"<item><title>A</title><link>https://pushkinska.net/odessa/a/</link>"
        b"<guid>https://pushkinska.net/?p=1</guid><pubDate>Thu, 17 Dec 2026 06:00:00 +0000</pubDate></item>"
        b"</channel></rss>"
    )
    calls = []

    def fake_get(self, url, headers=None, timeout=None):
        calls.append(url)
        return _Resp(200, rss)

    monkeypatch.setattr(rss_fetch.requests.Session, "get", fake_get)
    items, stats = rss_fetch.fetch_feeds([dict(FEED)], _state(), "UA", 5, "uk")
    assert calls == [FEED["url"]]
    assert [it["source_url"] for it in items] == ["https://pushkinska.net/odessa/a/"]


def test_failed_rss_without_fallback_stays_failed(monkeypatch):
    _session(monkeypatch, 500)
    feed = {k: v for k, v in FEED.items() if k != "html_fallback_urls"}
    items, stats = rss_fetch.fetch_feeds([feed], _state(), "UA", 5, "uk")
    assert items == [] and stats["feeds_failed"] == 1
