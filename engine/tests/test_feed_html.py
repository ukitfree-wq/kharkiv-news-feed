import re

from newsfeed.feed_html import (
    image_stem,
    prefer_raster_url,
    is_social_card_image,
    sanitize_feed_html,
    youtube_id,
    youtube_watch_url,
)

def test_webp_express_rewrite():
    u = "https://gwaramedia.com/wp-content/webp-express/webp-images/uploads/2026/11/pic.jpg.webp"
    assert prefer_raster_url(u) == "https://gwaramedia.com/wp-content/uploads/2026/11/pic.jpg"
    u2 = "https://gwaramedia.com/wp-content/webp-express/webp-images/uploads/2023/06/tg-replace-2.png.webp?x40282"
    assert prefer_raster_url(u2) == "https://gwaramedia.com/wp-content/uploads/2023/06/tg-replace-2.png"

def test_sanitize_lazy_srcset_relative_and_lead():
    html = '''
    <div></div>
    <p>Hello</p>
    <img data-src="/img/lead.jpg" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" srcset="/img/lead-300x200.jpg 300w" alt="Lead">
    <picture>
      <source data-srcset="https://gwaramedia.com/wp-content/webp-express/webp-images/uploads/2026/11/a.jpg.webp">
      <img src="https://gwaramedia.com/wp-content/webp-express/webp-images/uploads/2026/11/a.jpg.webp" alt="A">
    </picture>
    '''
    clean, lead, images = sanitize_feed_html(html, base_url="https://example.com/post", lead_image="")
    assert clean.startswith("<p><img") or "<img" in clean[:80]
    assert lead == "https://example.com/img/lead.jpg"
    assert "data-src" not in clean
    assert "srcset" not in clean
    assert "data:image" not in clean
    assert "webp-express" not in clean
    assert "https://gwaramedia.com/wp-content/uploads/2026/11/a.jpg" in clean
    assert all(u.startswith("https://") for u in images)

def test_youtube_iframe_becomes_bare_watch_url():
    html = (
        '<p>Vid</p>'
        '<iframe src="https://www.youtube-nocookie.com/embed/OR7ozlT5cLY?rel=0" width="100%" height="480"></iframe>'
        '<p><a href="https://www.youtube.com/watch?v=OR7ozlT5cLY">Watch on YouTube</a></p>'
        '<script>alert(1)</script>'
    )
    clean, lead, images = sanitize_feed_html(html, base_url="https://mykharkov.info/x")
    assert "<script" not in clean
    assert "<iframe" not in clean.lower()
    assert "Watch on YouTube" not in clean
    assert "<a" not in clean
    # Bare URL alone in a paragraph, with blank lines around it for autoembed.
    assert re.search(r"\n\n<p>https://www.youtube.com/watch\?v=OR7ozlT5cLY</p>\n\n", clean)
    assert clean.count("https://www.youtube.com/watch?v=OR7ozlT5cLY") == 1

def test_youtube_start_time_youtu_be_and_shorts():
    assert youtube_watch_url("https://youtu.be/OR7ozlT5cLY?t=90") == "https://www.youtube.com/watch?v=OR7ozlT5cLY&t=90"
    assert youtube_watch_url("https://www.youtube.com/embed/OR7ozlT5cLY?start=15") == "https://www.youtube.com/watch?v=OR7ozlT5cLY&t=15"
    assert youtube_watch_url("https://www.youtube.com/shorts/OR7ozlT5cLY") == "https://www.youtube.com/watch?v=OR7ozlT5cLY"
    html = '<iframe src="https://www.youtube.com/embed/OR7ozlT5cLY?start=15"></iframe>'
    clean, *_ = sanitize_feed_html(html)
    assert "<p>https://www.youtube.com/watch?v=OR7ozlT5cLY&amp;t=15</p>" in clean or "<p>https://www.youtube.com/watch?v=OR7ozlT5cLY&t=15</p>" in clean

def test_vimeo_tiktok_tweet_oembed_facebook_stays_link():
    html = """
    <iframe src="https://player.vimeo.com/video/123456789"></iframe>
    <blockquote class="twitter-tweet"><a href="https://x.com/foo/status/1234567890123456789">tweet</a></blockquote>
    <iframe src="https://www.tiktok.com/embed/v2/7123456789012345678"></iframe>
    <iframe src="https://www.facebook.com/plugins/post.php?href=https://www.facebook.com/foo/posts/1"></iframe>
    <p>See <a href="https://t.me/channel/12">this Telegram post</a>.</p>
    """
    clean, *_ = sanitize_feed_html(html)
    assert "<iframe" not in clean.lower()
    assert re.search(r"<p>https://vimeo.com/123456789</p>", clean)
    assert re.search(r"<p>https://twitter.com/foo/status/1234567890123456789</p>", clean)
    assert re.search(r"<p>https://www.tiktok.com/video/7123456789012345678</p>", clean)
    # Facebook / Telegram stay ordinary links, not bare oEmbed paragraphs.
    assert "<a href=" in clean and "facebook.com" in clean
    assert '<a href="https://t.me/channel/12">' in clean
    assert not re.search(r"<p>https://t\.me/channel/12</p>", clean)

def test_dedup_wordpress_sizes_and_forced_lead():
    html = '''
    <p>Text first</p>
    <figure><img src="https://infocity.kharkiv.ua/wp-content/uploads/2026/11/abc-1110x657.jpg" alt="crop"></figure>
    <img src="https://infocity.kharkiv.ua/wp-content/uploads/2026/11/abc.jpg" alt="full">
    '''
    lead = "https://infocity.kharkiv.ua/wp-content/uploads/2026/11/abc.jpg"
    clean, out_lead, images = sanitize_feed_html(html, lead_image=lead)
    assert out_lead == lead
    assert images[0] == lead
    assert images.count(lead) == 1
    assert "1110x657" not in clean
    # lead image is the first element
    assert clean.lstrip().startswith("<p><img")
    assert lead in clean[:200]

def test_image_stem():
    a = "https://x.com/wp-content/uploads/2026/11/abc-1110x657.jpg"
    b = "https://x.com/wp-content/uploads/2026/11/abc.jpg"
    assert image_stem(a) == image_stem(b)

if __name__ == "__main__":
    for fn, f in list(globals().items()):
        if fn.startswith("test_"):
            f()
            print("ok", fn)
    print("all passed")

def test_drops_trailing_automatic_og_when_lead_exists():
    lead = "https://cdn4.suspilne.media/images/resize/1040x0.1/905ba4a2b79b414d.jpg"
    og = "https://cdn4.suspilne.media/images/generated/automatic-og/v1/2f/2f5040bac674fec381b6c351ea49a5d589f310263e0ceb13fb064ae3cfbb78c8.jpg"
    html = f'<p>Text</p><p><img alt="" src="{og}"/></p>'
    clean, out_lead, images = sanitize_feed_html(html, lead_image=lead)
    assert out_lead == lead
    assert og not in clean
    assert all("automatic-og" not in u for u in images)
    assert lead in clean
    assert is_social_card_image(og)
    assert not is_social_card_image(lead)


def test_keeps_automatic_og_as_lead_when_it_is_the_only_photo():
    og = "https://cdn4.suspilne.media/images/generated/automatic-og/v1/2f/2f5040bac674fec381b6c351ea49a5d589f310263e0ceb13fb064ae3cfbb78c8.jpg"
    html = f'<p>No other photos.</p><p><img alt="" src="{og}"/></p>'
    clean, out_lead, images = sanitize_feed_html(html, lead_image="")
    assert out_lead == og
    assert og in clean
    assert images == [og]


def test_drops_already_mirrored_automatic_og_file():
    lead = "https://ukitfree-wq.github.io/kharkiv-news-feed/img/92f3ff56485ecbd9cd04.jpg"
    og = "https://ukitfree-wq.github.io/kharkiv-news-feed/img/16f4f187930859366531.jpg"
    html = f'<p>Text</p><p><img alt="" src="{og}"/></p>'
    clean, out_lead, images = sanitize_feed_html(html, lead_image=lead)
    assert out_lead == lead
    assert og not in clean
    assert all("16f4f187930859366531" not in u for u in images)


def test_lazy_facebook_video_iframe_becomes_canonical_link():
    """WP Rocket leaves src=about:blank and the reel URL in data-lazy-src + noscript."""
    html = """
    <p>Після шторму узбережжя змінилось.</p>
    <iframe loading="lazy" src="about:blank" width="267" height="476" frameborder="0"
      data-rocket-lazyload="fitvidscompatible"
      data-lazy-src="https://www.facebook.com/plugins/video.php?height=476&amp;href=https%3A%2F%2Fwww.facebook.com%2Freel%2F1883905996144471%2F&amp;show_text=false&amp;width=267&amp;t=0"></iframe>
    <noscript>
      <iframe src="https://www.facebook.com/plugins/video.php?height=476&amp;href=https%3A%2F%2Fwww.facebook.com%2Freel%2F1883905996144471%2F&amp;show_text=false&amp;width=267&amp;t=0" width="267" height="476"></iframe>
    </noscript>
    <p>Причина природна.</p>
    """
    clean, *_ = sanitize_feed_html(html, base_url="https://odessa-life.od.ua/uk/news-uk/x")
    assert "<iframe" not in clean.lower()
    assert "about:blank" not in clean
    assert clean.count('<a href="https://www.facebook.com/reel/1883905996144471">') == 1
    assert '<a href="https://www.facebook.com/reel/1883905996144471">' in clean
    assert "plugins/video.php" not in clean


def test_lazy_youtube_iframe_becomes_bare_watch_url():
    html = (
        "<p>Дивіться сюжет.</p>"
        '<iframe src="about:blank" data-lazy-src="https://www.youtube.com/embed/Xc_Qn-Ok-FY?rel=0" '
        'allowfullscreen="allowfullscreen" width="560" height="315"></iframe>'
        '<noscript><iframe src="https://www.youtube.com/embed/Xc_Qn-Ok-FY?rel=0"></iframe></noscript>'
    )
    clean, *_ = sanitize_feed_html(html)
    assert "<iframe" not in clean.lower()
    assert clean.count("Xc_Qn-Ok-FY") == 1
    assert re.search(r"<p>https://www.youtube.com/watch\?v=Xc_Qn-Ok-FY</p>", clean)


def test_noscript_only_facebook_iframe_is_rescued():
    html = (
        "<p>Відео нижче.</p>"
        "<noscript>"
        '<iframe src="https://www.facebook.com/plugins/video.php?href=https%3A%2F%2Fwww.facebook.com%2Fwatch%2F%3Fv%3D123456789012345"></iframe>'
        "</noscript>"
    )
    clean, *_ = sanitize_feed_html(html)
    assert "<iframe" not in clean.lower()
    assert "facebook.com/watch/?v=123456789012345" in clean
    assert "plugins/video.php" not in clean


def test_inline_youtube_anchor_becomes_bare_watch_paragraph():
    """Odessa Life «Червоний Хрест»: YouTube is a sentence link, not an iframe.

    The WP plugin only auto-embeds a URL that stands alone in a <p>.
    """
    html = (
        "<p>Хочете побачити ці місця, старі карти та інші подробиці? "
        '<a href="https://www.youtube.com/watch?v=Xc_Qn-Ok-FY">Дивіться повний випуск</a> '
        "проєкту «Одеські історії» на YouTube-каналі «Одеського життя».</p>"
    )
    clean, *_ = sanitize_feed_html(html)
    assert "<a" not in clean
    assert "Дивіться повний випуск" in clean
    assert "проєкту «Одеські історії»" in clean
    assert re.search(r"\n\n<p>https://www.youtube.com/watch\?v=Xc_Qn-Ok-FY</p>\n\n", clean)
    assert clean.count("Xc_Qn-Ok-FY") == 1


def test_link_only_youtube_paragraph_and_live_url():
    html = (
        '<p><a href="https://www.youtube.com/live/BMny53uLwAM?si=abc">Дивіться трансляцію</a></p>'
        '<p>Далі текст без посилання.</p>'
    )
    clean, *_ = sanitize_feed_html(html)
    assert "Дивіться трансляцію" not in clean
    assert "<a" not in clean
    assert re.search(r"<p>https://www.youtube.com/watch\?v=BMny53uLwAM</p>", clean)
    assert clean.count("BMny53uLwAM") == 1


def test_youtube_channel_link_is_not_turned_into_oembed():
    html = '<p>Канал: <a href="https://www.youtube.com/@OdessaLife">Одеське життя</a>.</p>'
    clean, *_ = sanitize_feed_html(html)
    assert '<a href="https://www.youtube.com/@OdessaLife">' in clean
    assert not re.search(r"<p>https://www.youtube.com/", clean)


def test_duplicate_youtube_anchors_yield_one_bare_paragraph():
    html = (
        '<p>Дивіться <a href="https://youtu.be/Xc_Qn-Ok-FY">тут</a> '
        'і ще <a href="https://www.youtube.com/watch?v=Xc_Qn-Ok-FY">тут</a>.</p>'
    )
    clean, *_ = sanitize_feed_html(html)
    assert "<a" not in clean
    assert clean.count("Xc_Qn-Ok-FY") == 1
    assert "тут" in clean


def test_ukrinform_slider_thumbs_promoted_and_deduped():
    lead = "https://static.ukrinform.com/photos/2026_12/thumb_files/630_360_1796241507-7786.jpeg"
    p1 = "https://static.ukrinform.com/photos/2026_12/thumb_files/1080_600_1796241507-5181.jpeg"
    p2 = "https://static.ukrinform.com/photos/2026_12/thumb_files/1080_600_1796241507-7786.jpeg"
    p3 = "https://static.ukrinform.com/photos/2026_12/thumb_files/1080_600_1796241507-3826.jpeg"
    html = f"""
    <p><img alt="" src="{lead}"/></p>
    <p>Президент зустрівся із представниками громад.</p>
    <div>
      <a href="{p1}"><img alt="" src="https://static.ukrinform.com/photos/2026_12/thumb_files/80_80_1796241507-5181.jpeg"/></a>
      <a href="{p2}"><img alt="" src="https://static.ukrinform.com/photos/2026_12/thumb_files/80_80_1796241507-7786.jpeg"/></a>
      <a href="{p3}"><img alt="" src="https://static.ukrinform.com/photos/2026_12/thumb_files/80_80_1796241507-3826.jpeg"/></a>
    </div>
    """
    clean, out_lead, images = sanitize_feed_html(html, lead_image=lead)
    assert "80_80_" not in clean
    assert "thumb_files/80_80_" not in " ".join(images)
    # Same photo as the lead (…7786) is upgraded to 1080 and not kept twice.
    assert out_lead == p2
    assert images[0] == p2
    assert p1 in images and p3 in images
    assert clean.count(p2) == 1
    assert all("1080_600_" in u for u in images)
    assert len(images) == 3


def test_ukrinform_orphan_80px_thumb_is_dropped():
    # No larger sibling in the document: do not invent a 1080 URL.
    tiny = "https://static.ukrinform.com/photos/2026_12/thumb_files/80_80_1796241507-9999.jpeg"
    lead = "https://static.ukrinform.com/photos/2026_12/thumb_files/630_360_1796241507-1111.jpeg"
    html = f'<p><img src="{lead}" alt=""/></p><p><img src="{tiny}" alt=""/></p><p>Текст новини.</p>'
    clean, out_lead, images = sanitize_feed_html(html, lead_image=lead)
    assert tiny not in clean
    assert tiny not in images
    assert out_lead == lead
    assert images == [lead]


def test_refresh_ukrinform_item_images_rewrites_stored_html():
    from newsfeed.feed_html import refresh_ukrinform_item_images

    lead = "https://static.ukrinform.com/photos/2026_12/thumb_files/630_360_1796241507-7786.jpeg"
    big = "https://static.ukrinform.com/photos/2026_12/thumb_files/1080_600_1796241507-7786.jpeg"
    item = {
        "canonical_url": "https://www.ukrinform.ua/rubric-regions/4191106-x.html",
        "lead_image": lead,
        "images": [lead, "https://static.ukrinform.com/photos/2026_12/thumb_files/80_80_1796241507-7786.jpeg"],
        "content_html": (
            f'<p><img src="{lead}" alt=""/></p>'
            f'<a href="{big}"><img src="https://static.ukrinform.com/photos/2026_12/thumb_files/80_80_1796241507-7786.jpeg"/></a>'
            "<p>Текст.</p>"
        ),
    }
    assert refresh_ukrinform_item_images(item) is True
    assert "80_80_" not in item["content_html"]
    assert item["lead_image"] == big
    assert item["images"] == [big]
    # Unrelated items are left alone.
    other = {"content_html": "<p>Hi</p>", "lead_image": "https://nashemisto.dp.ua/a.jpg", "images": []}
    assert refresh_ukrinform_item_images(other) is False


def test_instagram_media_blockquote_becomes_bare_url():
    """ZAXID.NET official embed: blockquote.instagram-media with permalink + inner <a>s."""
    html = """
    <p>Яремчук збільшив свій показник у Кубку Греції до десяти голів.</p>
    <div class="media_embed">
      <blockquote class="instagram-media" data-instgrm-captioned=""
        data-instgrm-permalink="https://www.instagram.com/p/DgdLQJkBBk8/?utm_source=ig_embed&amp;utm_campaign=loading"
        data-instgrm-version="14">
        <div>
          <p><a href="https://www.instagram.com/p/DgdLQJkBBk8/">Переглянути цей допис в Instagram</a></p>
          <p><a href="https://www.instagram.com/p/DgdLQJkBBk8/">Допис, поширений Olympiacos FC (@olympiacosfc)</a></p>
        </div>
      </blockquote>
    </div>
    <h2>Найкращі українські бомбардири</h2>
    """
    clean, *_ = sanitize_feed_html(html, base_url="https://zaxid.net/article")
    assert "instagram-media" not in clean
    assert "<blockquote" not in clean.lower()
    assert "<a" not in clean
    assert "Переглянути цей допис" not in clean
    assert re.search(r"\n\n<p>https://www.instagram.com/p/DgdLQJkBBk8/</p>\n\n", clean)
    assert clean.count("DgdLQJkBBk8") == 1
    assert "utm_source" not in clean
    assert clean.index("десяти голів") < clean.index("<p>https://www.instagram.com/p/DgdLQJkBBk8/</p>") < clean.index("Найкращі українські бомбардири")


def test_instagram_iframe_and_redirect_wrapper_become_bare_url():
    html = (
        "<p>Відео нижче.</p>"
        '<iframe src="https://www.instagram.com/p/DgdLQJkBBk8/embed/captioned/" '
        'width="400" height="480"></iframe>'
        "<p>Далі текст.</p>"
    )
    clean, *_ = sanitize_feed_html(html)
    assert "<iframe" not in clean.lower()
    assert re.search(r"<p>https://www.instagram.com/p/DgdLQJkBBk8/</p>", clean)
    assert clean.count("DgdLQJkBBk8") == 1

    wrapped = (
        "<p>Дивіться "
        '<a href="https://l.instagram.com/?u=https%3A%2F%2Fwww.instagram.com%2Freel%2FCxyz12345%2F%3Futm_source%3Dig_web_copy_link">'
        "ролик</a> з матчу.</p>"
    )
    clean, *_ = sanitize_feed_html(wrapped)
    assert "ролик" in clean
    assert "з матчу" in clean
    assert "<a" not in clean
    assert re.search(r"<p>https://www.instagram.com/reel/Cxyz12345/</p>", clean)
    assert "l.instagram.com" not in clean
    assert "utm_source" not in clean


def test_inline_instagram_post_link_is_lifted_and_canonical():
    html = (
        "<p>6 грудня "
        '<a href="https://www.instagram.com/p/DgPtybYuWLE/?utm_source=ig_web_copy_link&amp;cnvx=MzRlODBiNWFlZA==">'
        "відбудуться</a> дві святкові програми.</p>"
    )
    clean, *_ = sanitize_feed_html(html)
    assert "відбудуться" in clean
    assert "дві святкові програми" in clean
    assert "<a" not in clean
    assert re.search(r"<p>https://www.instagram.com/p/DgPtybYuWLE/</p>", clean)
    assert "utm_source" not in clean
    assert "cnvx" not in clean


def test_instagram_profile_link_stays_anchor_but_is_decoded():
    html = (
        '<p>Сторінка видання: '
        '<a href="https://l.instagram.com/?u=https%3A%2F%2Fwww.instagram.com%2Fzaxid_net%2F">'
        "Instagram</a>.</p>"
    )
    clean, *_ = sanitize_feed_html(html)
    assert '<a href="https://www.instagram.com/zaxid_net/">' in clean or            '<a href="https://www.instagram.com/zaxid_net">' in clean
    assert "l.instagram.com" not in clean
    assert not re.search(r"<p>https://www.instagram.com/zaxid_net", clean)
    assert "Instagram" in clean
