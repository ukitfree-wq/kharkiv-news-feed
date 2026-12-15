"""`type: news_sitemap` sources (dumka.media Ukrainian Google-News sitemap)."""
from pathlib import Path

from bs4 import BeautifulSoup

from newsfeed.extract import _drop_text_blocks, _lead_images, _pick_body, _strip_boilerplate, _strip_junk, serialize_body
from newsfeed.news_sitemap import parse_news_sitemap
from newsfeed.sites import profile_for

SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">
  <url>
    <loc>https://dumka.media/ukr/suspilstvo/1797160610-na-harkivshchini-snig</loc>
    <news:news>
      <news:publication><news:name>DUMKA.MEDIA</news:name><news:language>uk</news:language></news:publication>
      <news:publication_date>2026-12-13T18:00:00+02:00</news:publication_date>
      <news:title>На Харківщині очікується  мокрий сніг</news:title>
    </news:news>
  </url>
  <url>
    <loc>https://dumka.media/rus/suspilstvo/1797160610-v-harkovskoy-oblasti-sneg</loc>
    <news:news>
      <news:publication><news:language>ru</news:language></news:publication>
      <news:publication_date>2026-12-13T18:00:00+02:00</news:publication_date>
      <news:title>В Харьковской области снег</news:title>
    </news:news>
  </url>
  <url>
    <loc>https://dumka.media/ukr/blog/1796992721-blog</loc>
    <news:news>
      <news:publication><news:language>uk</news:language></news:publication>
      <news:publication_date>2026-12-13T10:00:00+02:00</news:publication_date>
      <news:title>Блог</news:title>
    </news:news>
  </url>
</urlset>
""".encode("utf-8")

FEED = {
    "id": "dumka",
    "url": "https://dumka.media/static/sitemap/newsukr.xml",
    "name": "Думка",
    "category": "Харків",
    "exclude_url_re": "/ukr/(?:blog|specproject|partnernews)/",
}


def test_parse_news_sitemap_keeps_ukrainian_news_only():
    items = parse_news_sitemap(SITEMAP, FEED)
    assert [it["source_url"] for it in items] == [
        "https://dumka.media/ukr/suspilstvo/1797160610-na-harkivshchini-snig"
    ]
    it = items[0]
    assert it["title"] == "На Харківщині очікується мокрий сніг"
    assert it["feed_published_raw"] == "2026-12-13T18:00:00+02:00"
    assert it["published_at"] == "2026-12-13T16:00:00+00:00"
    assert it["publisher"] == "Думка"
    assert it["feed_id"] == "dumka"


def test_parse_news_sitemap_rejects_html_block_page():
    assert parse_news_sitemap(b"<html><body>Just a moment...</body></html>", FEED) == []


def test_kharkiv_feed_has_dumka_source():
    from newsfeed.config import load_config

    cfg = load_config()
    src = [f for f in cfg["feeds_enabled"] if f["id"] == "dumka"]
    assert len(src) == 1 and src[0]["type"] == "news_sitemap"
    assert src[0]["url"] == "https://dumka.media/static/sitemap/newsukr.xml"
    assert "exclude_url_re" not in src[0]


ARTICLE = """<html><head><meta property="og:image" content="https://dumka.media/static/img/1/2/129_3_512x290.jpg"></head>
<body><div class="sidebar"><img src="https://dumka.media/static/img/9/9/other_512x290.jpg"></div>
<div class="publication-area"><h1>Заголовок</h1>
<div class="cover-audio"><div class="cover"><div class="image"><img src="https://dumka.media/static/img/1/2/129_3_512x290.jpg" alt="x"/></div></div></div>
<div class="caption caption-cover">Фото: 16 армійський корпус</div>
<div class="publication-text">
<p>Перший абзац новини про Харківщину, достатньо довгий для перевірки.</p>
<div class="ads-wrapper"><div class="videowr"></div></div>
<div class="readmorewr"></div>
<p>Другий абзац із подробицями події у Харкові та області.</p>
<blockquote><p>Новини Харкова сьогодні: <strong><a href="https://dumka.media/ukr/war/1-x">Інша новина</a></strong></p></blockquote>
</div></div></body></html>"""


def test_dumka_profile_body_lead_and_related_removed():
    url = "https://dumka.media/ukr/war/1797175007-zelenskiy"
    soup = BeautifulSoup(ARTICLE, "lxml")
    profile = profile_for(url)
    assert profile["selectors"] == ["div.publication-text"]
    body = _pick_body(soup, profile)
    assert body is not None and "sidebar" not in str(body.parent.get("class"))
    _strip_junk(body, profile.get("remove") or [])
    _drop_text_blocks(body, profile.get("drop_text_re"))
    _strip_boilerplate(body)
    html = serialize_body(body, url)
    text = BeautifulSoup(html, "lxml").get_text(" ", strip=True)
    assert "Перший абзац" in text and "Другий абзац" in text
    assert "Новини Харкова сьогодні" not in text and "Інша новина" not in text
    assert _lead_images(soup, profile, url) == ["https://dumka.media/static/img/1/2/129_3_512x290.jpg"]
