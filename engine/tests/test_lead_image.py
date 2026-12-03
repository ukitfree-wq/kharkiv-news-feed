"""Reject logos, default og cards and other site chrome as lead images."""
from bs4 import BeautifulSoup

from newsfeed.extract import _collect_images, _good_for, _good_image, _lead_images, _pick_body, _strip_junk
from newsfeed.feed_html import sanitize_feed_html
from newsfeed.lead_image import (
    choose_lead,
    declared_image_size,
    image_is_usable,
    is_chrome_image,
    is_tiny_or_extreme,
    refresh_item_lead,
    shared_default_keys,
)
from newsfeed.require_image import has_publishable_image, publishable_lead
from newsfeed.sites import profile_for


ZAXID_BLOG = """
<html><head>
  <meta property="og:title" content="Любомир Зубач: Львівська ОВА визнала Брюховичі зоною урбанізації">
  <meta property="og:image" content="https://zaxid.net/resources/photos/news/202612/1651428_3172200.jpg?fit=cover&amp;w=1200&amp;h=675">
  <meta property="og:image:width" content="1200">
  <meta property="og:image:height" content="675">
</head><body>
<article>
  <div class="article_wrap no_m_right"></div>
  <div class="article_wrap news_content">
    <div class="blog_author_info right">
      <a class="photo_link big_avtor" href="https://zaxid.net/blogger/lyubomir_zubach_u52570/">
        <img alt="Любомир Зубач фото" class="photo" src="https://zaxid.net/images/round_blog_big.png"/>
      </a>
      <a class="author_name" href="https://zaxid.net/blogger/lyubomir_zubach_u52570/">Любомир Зубач</a>
    </div>
    <div class="news_photo_wrap">
      <img alt="Львівська ОВА визнала Брюховичі зоною урбанізації та виробничого розвитку. А як же ліси?"
           id="newsMainPhoto-1651428"
           src="https://zaxid.net/resources/photos/news/202612/1651428.jpg?fit=cover&amp;w=1200&amp;h=675&amp;q=80"/>
    </div>
    <div class="newsSummary1651428">
      <p>Коли запитати, що таке Брюховичі, то перша асоціація – це ліс. Сосновий ліс, чисте повітря, заміський відпочинок і чебуреки. Ліс і рекреація. Тому свого часу тут було так багато дитячих таборів та оздоровчих пансіонатів.</p>
      <img src="https://zaxid.net/resources/photos/news/202612/1651428_3172202.jpg" alt="схема"/>
    </div>
  </div>
</article>
</body></html>
"""

ZAXID_NEWS = """
<html><body>
<article>
  <div class="article_wrap news_content">
    <div class="sticky_left">
      <div class="news_author">
        <a class="photo_link big_avtor" href="#"><img class="photo" src="https://zaxid.net/images/round_blog_big.png"/></a>
      </div>
    </div>
    <div class="article_wrap_main_content">
      <div class="news_photo_wrap">
        <img src="https://zaxid.net/resources/photos/news/202612/1651425.jpg?w=1200&amp;h=675" alt="Яремчук"/>
      </div>
      <p>Львів’янин Роман Яремчук викликав захоплення в Греції та став найкращим українським бомбардиром Кубка країни в цьому сезоні, забивши кілька важливих голів.</p>
    </div>
  </div>
</article>
</body></html>
"""


def _extract(html: str, url: str):
    soup = BeautifulSoup(html, "lxml")
    profile = profile_for(url)
    body = _pick_body(soup, profile)
    assert body is not None
    _strip_junk(body, profile.get("remove") or [])
    lead = _lead_images(soup, profile, url)
    images = list(lead)
    for src in _collect_images(body, url):
        if src not in images:
            images.append(src)
    return images, str(body)


def test_round_blog_and_logo_filenames_are_chrome():
    assert is_chrome_image("https://zaxid.net/images/round_blog_big.png")
    assert not _good_image("https://zaxid.net/images/round_blog_big.png")
    assert is_chrome_image("https://example.com/img/logo-header.png")
    assert is_chrome_image("https://example.com/images/default-og.jpg")
    assert is_chrome_image("https://example.com/share-card.png")
    assert is_chrome_image("https://cdn.example/avatars/100x100_DIR/52570.jpg")
    assert not is_chrome_image(
        "https://zaxid.net/resources/photos/news/202612/1651428.jpg?fit=cover&w=1200&h=675"
    )


def test_tiny_and_extreme_aspect_are_rejected():
    assert is_tiny_or_extreme(100, 100)
    assert is_tiny_or_extreme(80, 80)
    assert is_tiny_or_extreme(1200, 200)
    assert not is_tiny_or_extreme(1200, 675)
    assert not is_tiny_or_extreme(800, 600)
    assert is_chrome_image("https://site.example/hero.jpg", width=100, height=100)
    assert is_chrome_image("https://site.example/banner-strip.jpg", width=1200, height=200)
    assert declared_image_size("https://cdn.example/pic.jpg?w=40&h=28") == (40, 28)
    assert is_chrome_image("https://cdn.example/pic.jpg?w=40&h=28")
    assert declared_image_size("https://cdn.example/thumbs/100x100/pic.png") == (100, 100)


def test_048_newsicon_still_allowed_via_profile():
    url = "https://s.048.ua/img/section/newsIcon/is/2/odesabezbariernist1920x625_6b111cbd0f11f.jpg"
    # The generic filter would treat "Icon" as chrome; the 048 profile whitelists it.
    assert is_chrome_image(url)
    assert _good_for(url, profile_for("https://www.048.ua/news/4187774/x"))
    assert image_is_usable(url, "https://www.048.ua/news/4187774/x")
    assert not image_is_usable(url, "https://zaxid.net/story")


def test_zaxid_blog_prefers_article_photo_not_author_frame():
    url = "https://zaxid.net/bryuhovichi_viznachili_zonoyu_urbanizatsiyi_n1651428"
    images, body_html = _extract(ZAXID_BLOG, url)
    assert images, images
    assert "round_blog_big.png" not in images[0]
    assert "1651428.jpg" in images[0]
    assert all("round_blog" not in u for u in images)
    assert "round_blog_big.png" not in body_html
    assert "blog_author_info" not in body_html


def test_zaxid_news_layout_still_picks_hero():
    url = "https://zaxid.net/lvivyanin_yaremchuk_n1651425"
    images, body_html = _extract(ZAXID_NEWS, url)
    assert images
    assert "1651425.jpg" in images[0]
    assert all("round_blog" not in u for u in images)
    assert "round_blog_big.png" not in body_html


def test_publishable_lead_skips_placeholder_and_uses_body_photo():
    item = {
        "canonical_url": "https://zaxid.net/bryuhovichi_n1651428",
        "lead_image": "https://zaxid.net/images/round_blog_big.png",
        "images": [
            "https://zaxid.net/images/round_blog_big.png",
            "https://zaxid.net/resources/photos/news/202612/1651428.jpg?w=1200&h=675",
        ],
    }
    lead = publishable_lead(item)
    assert "1651428.jpg" in lead
    assert "round_blog" not in lead
    assert has_publishable_image(item)


def test_placeholder_only_item_has_no_publishable_lead():
    item = {
        "canonical_url": "https://zaxid.net/blog-without-photo",
        "lead_image": "https://zaxid.net/images/round_blog_big.png",
        "images_json": '["https://zaxid.net/images/round_blog_big.png"]',
    }
    assert publishable_lead(item) == ""
    assert not has_publishable_image(item)


def test_sanitize_feed_html_drops_blog_frame_and_promotes_hero():
    html = (
        '<p><img alt="" src="https://zaxid.net/images/round_blog_big.png"/></p>'
        "<p>Коли запитати, що таке Брюховичі, то перша асоціація – це ліс. Сосновий ліс, чисте повітря, заміський відпочинок і чебуреки. Ліс і рекреація. Тому свого часу тут було так багато дитячих таборів та оздоровчих пансіонатів.</p>"
        '<p><img alt="схема" src="https://zaxid.net/resources/photos/news/202612/1651428.jpg?w=1200&amp;h=675"/></p>'
    )
    clean, lead, images = sanitize_feed_html(
        html,
        base_url="https://zaxid.net/bryuhovichi_n1651428",
        lead_image="https://zaxid.net/images/round_blog_big.png",
    )
    assert "round_blog_big.png" not in clean
    assert "1651428.jpg" in lead
    assert all("round_blog" not in u for u in images)
    assert images[0] == lead


def test_shared_static_default_yields_to_unique_photo():
    default = "https://news.example/images/site-cover.jpg"
    a = {
        "canonical_url": "https://news.example/story-a",
        "lead_image": default,
        "images": [default, "https://news.example/uploads/2026/12/story-a.jpg"],
    }
    b = {
        "canonical_url": "https://news.example/story-b",
        "lead_image": default,
        "images": [default, "https://news.example/uploads/2026/12/story-b.jpg"],
    }
    shared = shared_default_keys([a, b])
    assert "news.example/images/site-cover.jpg" in shared
    assert "story-a.jpg" in choose_lead(a, shared)
    assert "story-b.jpg" in choose_lead(b, shared)


def test_two_stories_sharing_a_real_news_photo_are_not_defaults():
    photo = "https://outlet.example/resources/photos/news/202612/1651001.jpg"
    a = {"canonical_url": "https://outlet.example/a", "lead_image": photo, "images": [photo]}
    b = {"canonical_url": "https://outlet.example/b", "lead_image": photo, "images": [photo]}
    assert shared_default_keys([a, b]) == set()
    assert choose_lead(a) == photo


def test_refresh_item_rewrites_stored_chrome_lead():
    item = {
        "canonical_url": "https://zaxid.net/bryuhovichi_n1651428",
        "lead_image": "https://zaxid.net/images/round_blog_big.png",
        "images": [
            "https://zaxid.net/images/round_blog_big.png",
            "https://zaxid.net/resources/photos/news/202612/1651428.jpg",
        ],
        "content_html": (
            '<p><img src="https://zaxid.net/images/round_blog_big.png"/></p>'
            "<p>Ліс і рекреація.</p>"
            '<p><img src="https://zaxid.net/resources/photos/news/202612/1651428.jpg"/></p>'
        ),
    }
    assert refresh_item_lead(item)
    assert "1651428.jpg" in item["lead_image"]
    assert "round_blog" not in item["lead_image"]
    assert "round_blog_big.png" not in item["content_html"]
    assert "1651428.jpg" in item["content_html"]
