"""Telegram primary-source items: no outbound links, no channel footers, useful addresses as plain text."""
from __future__ import annotations

from newsfeed.feed_write import render_feed
from newsfeed.primary_links import clean_primary_html, is_telegram_item, plain_address

POST = "https://t.me/balakleyamer/42082"
SRC = '<p>Джерело: <a href="https://t.me/balakleyamer/42082">Telegram-канал Балаклійської МВА</a></p>'

BALAKLIIA = (
    '<p><img alt="" src="https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/img/a.jpg"/></p>\n'
    "<p>У межах спеціальної програми можна отримати компенсацію.</p>\n"
    "<p>Звернення приймаються через Державний аграрний реєстр (ДАР):</p>\n"
    '<p><a href="https://www.dar.gov.ua/">https://www.dar.gov.ua/</a></p>\n'
    "<p>Контакт-центр ДАР:</p>\n<p>(044) 224-59-33</p>\n<p>support@dar.gov.ua</p>\n"
    "<p><strong>Балаклійська міська військова адміністрація </strong></p>\n"
    '<p><a href="https://t.me/balakleyamer"><strong>Telegram</strong></a> <a href="https://www.facebook.com/profile.php?id=1"> </a>'
    '<a href="https://www.facebook.com/profile.php?id=1"><strong>Facebook</strong></a> '
    '<a href="https://www.instagram.com/balaklia"><strong>Instagram</strong></a>'
    '<a href="https://balakleyamer.gov.ua/"><strong>Website</strong></a></p>\n' + SRC
)


def test_dar_address_kept_as_plain_text_and_footer_dropped():
    out = clean_primary_html(BALAKLIIA, POST)
    assert "<p>Звернення приймаються через Державний аграрний реєстр (ДАР): dar.gov.ua</p>" in out
    assert "https://www.dar.gov.ua" not in out
    assert "facebook.com" not in out and "instagram.com" not in out and "balakleyamer.gov.ua" not in out
    assert "Балаклійська міська військова адміністрація" not in out
    assert "Website" not in out
    assert out.rstrip().endswith(SRC)  # attribution link kept
    assert "(044) 224-59-33" in out and "support@dar.gov.ua" in out  # phones / emails stay
    assert '<img alt="" src="https://ukitfree-wq.github.io/' in out


def test_inline_links_unwrapped_keep_text():
    html = ('<p>До<a href="https://www.ispf.gov.ua/perelik?fbclid=abc"> реєстру</a> додано дві установи.</p>\n'
            + SRC)
    out = clean_primary_html(html, POST)
    assert "<a" not in out.replace(SRC, "")
    assert "До реєстру (ispf.gov.ua/perelik) додано дві установи." in out


def test_odesa_footer_before_album_photos_dropped():
    html = (
        "<p>Рух трамваїв відновлено.</p>\n"
        '<p><a href="https://t.me/odesacityofficial">Офіційні новини Одеси</a></p>\n'
        '<p><a href="https://youtube.com/@Dumskaya_1">YouTube-канал Одеси </a></p>\n'
        '<p><a href="https://omr.gov.ua/ua/">Офіційний сайт Одеси</a></p>\n'
        '<p><img alt="" src="https://example.github.io/x/img/1.jpg"/></p>\n'
        '<p>Джерело: <a href="https://t.me/odesacityofficial/67330">Telegram-канал «Одеса. Офіційно»</a></p>'
    )
    out = clean_primary_html(html, "https://t.me/odesacityofficial/67330")
    assert "Офіційні новини Одеси" not in out and "youtube" not in out and "omr.gov.ua" not in out
    assert '<img alt="" src="https://example.github.io/x/img/1.jpg"/>' in out
    assert "Джерело:" in out


def test_social_label_footer_with_i_separator():
    html = (
        '<p><em>Заявку залишайте на сайті </em><a href="https://securitypolice.com.ua/"><em>securitypolice.com.ua</em></a></p>\n'
        '<p><a href="https://securitypolice.com.ua/"><strong>Сайт</strong></a><strong>|</strong>'
        '<a href="https://www.facebook.com/upoodesa"><strong>FB</strong></a><strong>|</strong>'
        '<a href="https://www.youtube.com/channel/UC6"><strong> YouTube I</strong></a>'
        '<a href="https://t.me/upoodesa"><strong>Підписатись</strong></a></p>\n'
        '<p>Джерело: <a href="https://t.me/upoodesa/7724">Telegram-канал поліції охорони</a></p>'
    )
    out = clean_primary_html(html, "https://t.me/upoodesa/7724")
    assert "Підписатись" not in out and "<strong>FB</strong>" not in out
    assert "Заявку залишайте на сайті </em><em>securitypolice.com.ua</em>" in out


def test_read_more_line_dropped():
    html = ("<p>Текст новини.</p>\n"
            '<p><em>Детальніше — за </em><a href="https://kharkivoda.gov.ua/news/1"><em>посиланням</em></a></p>\n'
            '<p>Джерело: <a href="https://t.me/kharkivoda/1">Telegram-канал ХОВА</a></p>')
    out = clean_primary_html(html, "https://t.me/kharkivoda/1")
    assert "Детальніше" not in out and "kharkivoda.gov.ua" not in out


def test_own_video_embed_kept_with_blank_lines():
    post = "https://t.me/odesaoda/17779"
    html = ("<p>Дивіться розмову.</p>\n\n<p>https://t.me/odesaoda/17779</p>\n\n"
            f'<p>Джерело: <a href="{post}">Telegram-канал Одеської ОВА</a></p>')
    out = clean_primary_html(html, post)
    assert "\n\n<p>https://t.me/odesaoda/17779</p>\n\n" in out


def test_other_social_url_paragraph_dropped_and_inline_scheme_stripped():
    html = ("<p>Подробиці тут: https://diia.gov.ua/services/x</p>\n"
            "<p>https://t.me/some_other_channel/55</p>\n" + SRC)
    out = clean_primary_html(html, POST)
    assert "Подробиці тут: diia.gov.ua/services/x" in out
    assert "some_other_channel" not in out


def test_plain_address():
    assert plain_address("https://www.dar.gov.ua/") == "dar.gov.ua"
    assert plain_address("https://diia.gov.ua/services/x?utm_source=tg") == "diia.gov.ua/services/x"


def test_render_feed_cleans_telegram_rows_only():
    rows = [
        {"title": "Компенсація аграріям", "canonical_url": POST, "publisher": "Telegram-канал Балаклійської МВА",
         "content_html": BALAKLIIA, "category": "", "extraction_status": "ok", "published_at": "2026-12-10T10:00:00+00:00"},
        {"title": "Медіа", "canonical_url": "https://media.example/news/1", "publisher": "Медіа", "category": "",
         "content_html": '<p>Див. <a href="https://other.example/a">тут</a></p>', "extraction_status": "ok",
         "published_at": "2026-12-10T10:00:00+00:00"},
    ]
    xml = render_feed({"title": "t", "link": "l", "description": "d"}, rows)
    assert "https://www.dar.gov.ua" not in xml
    assert "dar.gov.ua" in xml
    assert '<a href="https://other.example/a">тут</a>' in xml  # media feeds untouched
    assert is_telegram_item(POST) and not is_telegram_item("https://media.example/news/1")


# ------------------------------------------------------------------ inline addresses (follow-up)
def test_inline_link_keeps_address_in_parentheses():
    html = ('<p>Як повідомили в департаменті, до<a href="https://www.ispf.gov.ua/perelik?fbclid=abc"> реєстру</a> '
            'було додано дві установи.</p>\n'
            '<p>Адреси управлінь - за<a href="https://soczahist.kh.ua/upravlinnia/"> посиланням</a>.</p>\n' + SRC)
    out = clean_primary_html(html, POST)
    assert "до реєстру (ispf.gov.ua/perelik) було додано" in out
    assert "за посиланням (soczahist.kh.ua/upravlinnia)." in out
    body = out.replace(SRC, "")
    assert "<a" not in body and "fbclid" not in body and "https://" not in body


def test_kupyansk_inline_short_link_address():
    post = "https://t.me/kupyansk_military_administration/25754"
    html = ('<p><a href="https://telp.cc/1Nh3"><strong>КУП\'ЯНСЬКИЙ ДРОН</strong></a>- це унікальна платформа.</p>\n'
            "<p><strong>Запрошуємо</strong> долучатися до платформи за посиланням</p>\n"
            f'<p>Джерело: <a href="{post}">Telegram-канал Куп\'янської МВА</a></p>')
    out = clean_primary_html(html, post)
    assert "<strong>КУП'ЯНСЬКИЙ ДРОН</strong> (telp.cc/1Nh3)- це" in out


def test_inline_address_skipped_for_social_tme_and_own_site():
    html = (
        '<p>Дивіться <a href="https://www.youtube.com/watch?v=abcdefghijk">відео</a> та '
        '<a href="https://t.me/other_channel/5">інший пост</a>, деталі на '
        '<a href="https://balakleyamer.gov.ua/news/1">сайті громади</a>.</p>\n'
        "<p><strong>Балаклійська міська військова адміністрація</strong></p>\n"
        '<p><a href="https://t.me/balakleyamer">Telegram</a> <a href="https://www.facebook.com/x">Facebook</a> '
        '<a href="https://balakleyamer.gov.ua/">Website</a></p>\n' + SRC
    )
    out = clean_primary_html(html, POST)
    assert "Дивіться відео та інший пост, деталі на сайті громади." in out
    assert "<p>https://www.youtube.com/watch?v=abcdefghijk</p>" in out  # YouTube video embed is kept
    assert "other_channel" not in out and "balakleyamer.gov.ua" not in out
    assert "Website" not in out


def test_anchor_that_is_the_address_not_duplicated():
    html = '<p>В особистому кабінеті — <a href="https://my.grmu.com.ua/">https://my.grmu.com.ua/</a></p>\n' + SRC
    out = clean_primary_html(html, POST)
    assert "<p>В особистому кабінеті — my.grmu.com.ua</p>" in out


def test_readable_address_shortens_long_paths():
    from newsfeed.primary_links import readable_address
    assert readable_address("https://www.dar.gov.ua/") == "dar.gov.ua"
    long = "https://mvs.gov.ua/news/mvs-zapustilo-servis-vpiznannia-za-tatuiuvanniami-dlia-identifikaciyi-osib-zniklix-bezvisti"
    assert readable_address(long) == "mvs.gov.ua/news/…"
    assert readable_address("https://x.ua/" + "a" * 80) == "x.ua"


def test_abbreviated_and_domain_footers_dropped():
    html = (
        "<p>Прості поради допоможуть безпечно перейти дорогу.</p>\n"
        '<p><a href="https://dsns.gov.ua/">Сайт</a><strong> •</strong> <a href="https://www.facebook.com/share/1">Fb</a>'
        '<strong> •</strong> <a href="https://x.com/sesu_ua">X</a><strong> •</strong> '
        '<a href="https://www.instagram.com/dsns">IG</a><strong> •</strong> <a href="https://youtube.com/@d">YT</a>'
        '<strong> •</strong> <a href="https://www.tiktok.com/@d">TT</a></p>\n' + SRC
    )
    out = clean_primary_html(html, POST)
    assert "Сайт" not in out and "dsns.gov.ua" not in out and "YT" not in out
    html2 = ('<p>Текст.</p>\n<p><a href="https://t.me/z">Telegram</a> | <a href="https://facebook.com/z">Facebook</a> | '
             '<a href="https://di.gov.ua/">di.gov.ua</a></p>\n' + SRC)
    out2 = clean_primary_html(html2, POST)
    assert "di.gov.ua" not in out2 and "Facebook" not in out2


# ------------------------------------------------------------------ forms / registration pages: never cut
def test_google_form_kept_in_full():
    from newsfeed.primary_links import readable_address
    u = "https://docs.google.com/forms/d/e/1FAIpQLSc0lovMKhVMERIDk6Lb2jq-e2QaUCTkMRMFjsPbflrumbAemA/viewform?usp=sf_link"
    assert readable_address(u) == "docs.google.com/forms/d/e/1FAIpQLSc0lovMKhVMERIDk6Lb2jq-e2QaUCTkMRMFjsPbflrumbAemA"
    pre = "https://docs.google.com/forms/d/e/ABC/viewform?usp=pp_url&entry.123=Харків"
    assert readable_address(pre) == "docs.google.com/forms/d/e/ABC?entry.123=Харків"
    assert readable_address("https://forms.gle/6H4dW5TTFtJyJtnh7") == "forms.gle/6H4dW5TTFtJyJtnh7"


def test_registration_page_kept_in_full_by_text_or_path():
    from newsfeed.primary_links import readable_address
    long = "https://example.gov.ua/" + "a" * 70 + "/page"
    assert readable_address(long, "Зареєструватися") == "example.gov.ua/" + "a" * 70 + "/page"
    reg = "https://example.gov.ua/events/2026/" + "b" * 60 + "/registration"
    assert readable_address(reg).endswith("/registration")
    assert readable_address(long, "Читайте новину").endswith("…") or readable_address(long, "Читайте новину") == "example.gov.ua"


def test_borova_form_inline_full():
    post = "https://t.me/borova_gromada/16482"
    html = ('<p>Відбулося <a href="https://borova-gromada.gov.ua/post/robocha-grupa-opracyuvala-propoziciyi-do-novoyi-'
            'redakciyi-statutu-borivskoyi-gromadi">засідання робочої групи</a>.</p>\n'
            '<p><a href="https://docs.google.com/forms/d/e/1FAIpQLSc0lovMKhVMERIDk6Lb2jq-e2QaUCTkMRMFjsPbflrumbAemA/'
            'viewform">Зареєструватися</a></p>\n'
            f'<p>Джерело: <a href="{post}">Telegram-канал Борівської СВА</a></p>')
    out = clean_primary_html(html, post)
    assert "<p>Зареєструватися (docs.google.com/forms/d/e/1FAIpQLSc0lovMKhVMERIDk6Lb2jq-e2QaUCTkMRMFjsPbflrumbAemA)</p>" in out
    assert "засідання робочої групи (borova-gromada.gov.ua/post/…)." in out
