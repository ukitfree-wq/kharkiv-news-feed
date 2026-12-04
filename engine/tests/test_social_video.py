"""Videos we cannot carry → bare social post URL the user's WP sites auto-embed."""

import re

from bs4 import BeautifulSoup

from newsfeed.extract import serialize_body
from newsfeed.feed_html import sanitize_feed_html
from newsfeed.social_video import normalize_social_post_url

BASE = "https://www.objectiv.tv/uk/objectively/2026/11/29/x/"


def _clean(html: str) -> str:
    return sanitize_feed_html(html, base_url=BASE, lead_image="")[0]


def _bare(html: str) -> list[str]:
    return re.findall(r"<p>(https?://[^<\s]+)</p>", html)


def test_normalize_post_urls():
    n = normalize_social_post_url
    assert n("https://t.me/patrolpolice_kharkiv/9249") == ("telegram", "https://t.me/patrolpolice_kharkiv/9249")
    assert n("https://t.me/s/patrolpolice_kharkiv/9249?single") == ("telegram", "https://t.me/patrolpolice_kharkiv/9249")
    assert n("http://telegram.me/DSNS_Kharkiv/27624") == ("telegram", "https://t.me/DSNS_Kharkiv/27624")
    assert n("https://t.me/AlexsAlexs_G/2385?embed=1") == ("telegram", "https://t.me/AlexsAlexs_G/2385")
    assert n("t.me/kharkiv_1654/161693") == ("telegram", "https://t.me/kharkiv_1654/161693")
    # Channel homepages, invites and private links are not posts.
    assert n("https://t.me/prokuratura_kharkiv") is None
    assert n("https://t.me/c/123456/78") is None
    assert n("https://t.me/joinchat/abc") is None
    assert n("https://youtu.be/dQw4w9WgXcQ?t=5") == ("youtube", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert n("https://www.youtube.com/shorts/dQw4w9WgXcQ")[0] == "youtube"
    assert n("https://www.youtube.com/@channel") is None
    assert n("https://www.instagram.com/reels/C1abcDEF/") == ("instagram", "https://www.instagram.com/reel/C1abcDEF/")
    assert n("https://www.instagram.com/p/DgdLQJkBBk8/?utm_source=ig_embed&utm_campaign=loading") == (
        "instagram", "https://www.instagram.com/p/DgdLQJkBBk8/")
    assert n("https://www.instagram.com/p/DgdLQJkBBk8/embed/captioned/") == (
        "instagram", "https://www.instagram.com/p/DgdLQJkBBk8/")
    # Redirect wrappers and percent-encoded hrefs unwrap to the canonical post.
    wrapped = "https://l.instagram.com/?u=https%3A%2F%2Fwww.instagram.com%2Fp%2FDgdLQJkBBk8%2F%3Futm_source%3Dig_embed&e=1"
    assert n(wrapped) == ("instagram", "https://www.instagram.com/p/DgdLQJkBBk8/")
    assert n("https%3A%2F%2Fwww.instagram.com%2Freel%2FCxyz12345%2F") == (
        "instagram", "https://www.instagram.com/reel/Cxyz12345/")
    assert n("https://l.facebook.com/l.php?u=https%3A%2F%2Fwww.facebook.com%2Freel%2F1883905996144471%2F") == (
        "facebook", "https://www.facebook.com/reel/1883905996144471")
    assert n("https://www.instagram.com/someone/") is None
    assert n("https://l.instagram.com/?u=https%3A%2F%2Fwww.instagram.com%2Fzaxid_net%2F") is None
    assert n("https://www.facebook.com/plugins/video.php?height=476&href=https%3A%2F%2Fwww.facebook.com%2Freel%2F1661990988902683%2F") == (
        "facebook", "https://www.facebook.com/reel/1661990988902683")
    assert n("https://www.facebook.com/fcchornomorets/posts/pfbid02Dknyb?locale=ru_RU") == (
        "facebook", "https://www.facebook.com/fcchornomorets/posts/pfbid02Dknyb")
    assert n("https://fb.watch/abcDEF12/")[0] == "facebook"
    assert n("https://www.facebook.com/DSNSKyiv") is None
    assert n("https://x.com/user/status/123") == ("twitter", "https://twitter.com/user/status/123")
    assert n("https://www.tiktok.com/@u.name/video/7312345") == ("tiktok", "https://www.tiktok.com/@u.name/video/7312345")
    assert n("https://www.threads.net/@u/post/C9xyz") == ("threads", "https://www.threads.net/@u/post/C9xyz")
    assert n("https://example.com/t.me/x/1") is None


OBJECTIV_VIDEO = """
<p>Лікарі ушпиталили постраждалого“, – <a href="https://t.me/patrolpolice_kharkiv/9249"><span>прокоментувала</span></a>
пресслужба Патрульної поліції Харківщини.</p>
<div><video><source src="https://www.objectiv.tv/wp-content/uploads/2026/11/politsiya.mp4?_=1"/>
<a href="https://www.objectiv.tv/wp-content/uploads/2026/11/politsiya.mp4">https://www.objectiv.tv/wp-content/uploads/2026/11/politsiya.mp4</a></video></div>
<p>Наступний абзац.</p>
"""


def test_video_replaced_by_cited_telegram_post_at_its_position():
    clean = _clean(OBJECTIV_VIDEO)
    assert "<video" not in clean and ".mp4" not in clean
    assert _bare(clean) == ["https://t.me/patrolpolice_kharkiv/9249"]
    # At the video's spot: after the credit paragraph, before the next one.
    assert clean.index("прокоментувала") < clean.index("<p>https://t.me/") < clean.index("Наступний абзац")
    # Plain text with blank lines around it, not a link.
    assert "\n\n<p>https://t.me/patrolpolice_kharkiv/9249</p>\n\n" in clean
    # The inline citation link stays as it was.
    assert '<a href="https://t.me/patrolpolice_kharkiv/9249">' in clean


def test_video_without_social_link_is_left_alone():
    html = '<p>Текст без посилань на соцмережі, але з відео.</p><div><video><source src="https://x.ua/a.mp4"/><a href="https://x.ua/a.mp4">a.mp4</a></video></div>'
    clean = _clean(html)
    assert "<video" in clean
    assert _bare(clean) == []


def test_no_video_no_insertion():
    html = '<p>Про це <a href="https://t.me/DSNS_Kharkiv/27649">повідомили</a> в ДСНС.</p><p>Ще текст.</p>'
    assert _bare(_clean(html)) == []


def test_far_link_in_digest_is_not_used():
    # Live blog: a video under one entry, a Telegram link under a distant entry.
    entries = "".join(f"<p>Запис {i}: подія без посилань і без відео, довгий текст абзацу.</p>" for i in range(8))
    html = (
        '<p>09:00 <a href="https://t.me/prokuratura_kharkiv/31510">повідомили</a> у прокуратурі.</p>'
        '<p>10:00 Інша подія <a href="https://t.me/zadorenko_v/20069">повідомив</a> Задоренко.</p>'
        + entries
        + '<p>11:00 Пожежа, повідомили в ДСНС.</p><div><video><source src="https://x.ua/v.mp4"/><a href="https://x.ua/v.mp4">v</a></video></div>'
    )
    clean = _clean(html)
    assert _bare(clean) == []
    assert "<video" in clean


def test_far_link_used_when_it_is_the_only_social_post():
    filler = "".join(f"<p>Абзац {i} з текстом новини без посилань.</p>" for i in range(6))
    html = (
        '<p>Про це <a href="https://t.me/DSNS_Kharkiv/27624">повідомили</a> у ДСНС.</p>'
        + filler
        + '<div><video><source src="https://x.ua/v.mp4"/><a href="https://x.ua/v.mp4">v</a></video></div>'
    )
    assert _bare(_clean(html)) == ["https://t.me/DSNS_Kharkiv/27624"]


def test_credit_line_below_video_wins_and_telegram_preferred():
    html = (
        '<p>Інша подія, <a href="https://www.youtube.com/watch?v=dQw4w9WgXcQ">ролик</a>.</p>'
        '<p>«Пам’ятаємо», — <a href="https://t.me/synegubov/28129">написав</a> Синєгубов.</p>'
        '<div><video><source src="https://x.ua/v.mp4"/></video></div>'
        '<p><em>Відео: ХОВА</em></p>'
    )
    clean = _clean(html)
    # Self-hosted video → cited Telegram post; the YouTube watch link also
    # becomes a bare oEmbed <p> so the WP plugin can turn it into a player.
    assert _bare(clean) == [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://t.me/synegubov/28129",
    ]
    assert '<a href="https://www.youtube.com/watch?v=dQw4w9WgXcQ">' not in clean
    assert "ролик" in clean


def test_promo_subscribe_links_are_ignored():
    html = (
        '<div><video><source src="https://x.ua/v.mp4"/><a href="https://x.ua/v.mp4">v</a></video></div>'
        '<p>Підписуйтесь на наш Telegram: <a href="https://t.me/objectivtv/12345">тут</a></p>'
    )
    assert _bare(_clean(html)) == []


def test_two_videos_two_links_and_cap():
    html = (
        '<p>Перше <a href="https://t.me/chan_one/1">відео</a>.</p><div><video><source src="https://x.ua/1.mp4"/></video></div>'
        '<p>Друге <a href="https://t.me/chan_two/2">відео</a>.</p><div><video><source src="https://x.ua/2.mp4"/></video></div>'
        '<p>Третє <a href="https://t.me/chan_three/3">відео</a>.</p><div><video><source src="https://x.ua/3.mp4"/></video></div>'
    )
    clean = _clean(html)
    assert _bare(clean) == ["https://t.me/chan_one/1", "https://t.me/chan_two/2"]


def test_url_already_embedded_is_not_duplicated():
    html = (
        '<p><script async src="https://telegram.org/js/telegram-widget.js?24" data-telegram-post="ihor_terekhov/5091" data-width="100%"></script></p>'
        '<p>«Горить авто», – <a href="https://t.me/ihor_terekhov/5091">написав</a> Терехов.</p>'
        '<div><video><source src="https://x.ua/v.mp4"/><a href="https://x.ua/v.mp4">v</a></video></div>'
    )
    clean = _clean(html)
    assert _bare(clean) == ["https://t.me/ihor_terekhov/5091"]


def test_telegram_widget_script_becomes_bare_url():
    html = (
        '<p>Пошкоджений кіоск.</p>'
        '<p><script async src="https://telegram.org/js/telegram-widget.js?24" data-telegram-post="synegubov/28169" data-width="100%"></script></p>'
        '<p>Далі.</p>'
    )
    clean = _clean(html)
    assert _bare(clean) == ["https://t.me/synegubov/28169"]
    assert "<script" not in clean


def test_telegram_iframe_becomes_bare_url():
    html = '<p>Текст.</p><p><iframe frameborder="0" src="https://t.me/AlexsAlexs_G/2385?embed=1" width="100%"></iframe></p>'
    assert _bare(_clean(html)) == ["https://t.me/AlexsAlexs_G/2385"]


def test_plain_text_url_in_credit_line_is_found():
    html = (
        '<div><video><source src="https://x.ua/v.mp4"/></video></div>'
        '<p>Відео: t.me/kharkiv_1654/161693</p>'
    )
    assert _bare(_clean(html)) == ["https://t.me/kharkiv_1654/161693"]


def test_serialize_marks_js_player_and_video_iframe():
    root = BeautifulSoup(
        '<div class="entry"><p>Текст статті.</p>'
        '<div class="jwplayer jw-reset" id="player_1"><script>jwplayer("player_1").setup({})</script></div>'
        '<iframe src="https://player.example-cdn.ua/embed/123"></iframe>'
        '<iframe src="https://www.google.com/maps/embed?pb=1"></iframe>'
        '<p>Про це <a href="https://t.me/police_kh_region/60880">повідомили</a> в поліції.</p></div>',
        "lxml",
    ).div
    html = serialize_body(root, "https://site.ua/a")
    assert html.count('data-nf-video="1"') == 2
    assert "maps" not in html
    clean = _clean(html)
    assert "data-nf-video" not in clean
    assert _bare(clean) == ["https://t.me/police_kh_region/60880"]


def test_page_marker_inserts_after_first_paragraph_only_for_video_platforms():
    html = (
        '<p>Перший абзац новини достатньо довгий, щоб бути текстом статті.</p>'
        '<p>Другий абзац, <a href="https://t.me/DSNS_Kharkiv/27649">повідомили</a> рятувальники.</p>'
        '<div data-nf-video="page"></div>'
    )
    clean = _clean(html)
    assert _bare(clean) == ["https://t.me/DSNS_Kharkiv/27649"]
    assert clean.index("Перший абзац") < clean.index("<p>https://t.me/") < clean.index("Другий абзац")
    # X posts are not video-capable for this fallback.
    html_x = html.replace("https://t.me/DSNS_Kharkiv/27649", "https://x.com/dsns/status/1")
    assert _bare(_clean(html_x)) == []


def test_page_marker_ignored_when_body_has_youtube_embed():
    html = (
        '<p>Перший абзац новини достатньо довгий, щоб бути текстом статті.</p>'
        '<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ"></iframe>'
        '<p>Про це <a href="https://t.me/DSNS_Kharkiv/27649">повідомили</a>.</p>'
        '<div data-nf-video="page"></div>'
    )
    assert _bare(_clean(html)) == ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"]


def test_serialize_keeps_lazy_facebook_iframe_for_sanitizer():
    """Odessa Life (WP Rocket): lazy Facebook reel must survive serialize_body."""
    root = BeautifulSoup(
        """<div class="entry-content">
        <p>Після шторму узбережжя Національного природного парку змінилось.</p>
        <iframe loading="lazy" src="about:blank" width="267" height="476"
          data-rocket-lazyload="fitvidscompatible"
          data-lazy-src="https://www.facebook.com/plugins/video.php?height=476&amp;href=https%3A%2F%2Fwww.facebook.com%2Freel%2F1883905996144471%2F&amp;show_text=false&amp;width=267&amp;t=0"></iframe>
        <noscript>
          <iframe src="https://www.facebook.com/plugins/video.php?height=476&amp;href=https%3A%2F%2Fwww.facebook.com%2Freel%2F1883905996144471%2F&amp;show_text=false&amp;width=267&amp;t=0" width="267" height="476"></iframe>
        </noscript>
        <p>Це природне явище.</p>
        </div>""",
        "lxml",
    ).div
    html = serialize_body(root, "https://odessa-life.od.ua/uk/news-uk/x")
    assert "about:blank" not in html
    assert "facebook.com/plugins/video.php" in html
    assert html.lower().count("<iframe") == 1
    clean = _clean(html)
    assert "<iframe" not in clean.lower()
    assert _bare(clean) == []  # Facebook stays an ordinary <a>, not a bare oEmbed <p>
    assert '<a href="https://www.facebook.com/reel/1883905996144471">' in clean
    assert clean.count('<a href="https://www.facebook.com/reel/1883905996144471">') == 1
    assert "facebook.com/reel/1883905996144471" in clean
