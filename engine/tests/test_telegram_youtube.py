"""YouTube videos linked in Telegram posts become bare oEmbed paragraphs; channel footers do not."""
from __future__ import annotations

import html
import xml.etree.ElementTree as ET

import pytest
from bs4 import BeautifulSoup

from newsfeed.feed_write import render_feed
from newsfeed.telegram import parse_message

POST = "https://t.me/zadorenko_v/20471"
WATCH = "https://www.youtube.com/watch?v=nWmpqXxmg1c"
FOOTER = (
    '<a href="https://t.me/zadorenko_v">Telegram</a> | '
    '<a href="https://www.facebook.com/Zadorenko">Facebook</a> | '
    '<a href="https://www.instagram.com/zadorenko_/">Instagram</a> | '
    '<a href="https://www.youtube.com/channel/UCueUPnpJvcUC2CDeUw0A-4A">YouTube</a> | '
    '<a href="https://tiktok.com/@zadorenko">TikTok</a> | '
    '<a href="http://di.gov.ua/">di.gov.ua</a>'
)
INTRO = "<b>У Дергачівській громаді показали фільм про життя та відновлення у 2026 році</b>"


def parse(body: str, native: bool = False):
    video = '<div class="tgme_widget_message_video_player"><video src="https://cdn.example/v.mp4"></video></div>' if native else ""
    page = (
        '<div class="tgme_widget_message" data-post="zadorenko_v/20471">'
        '<div class="tgme_widget_message_bubble">' + video +
        f'<div class="tgme_widget_message_text">{INTRO}<br/><br/>{body}<br/><br/>{FOOTER}</div>'
        '<div class="tgme_widget_message_date"><time datetime="2026-12-31T08:00:00+00:00"></time></div>'
        "</div></div>"
    )
    msg = BeautifulSoup(page, "html.parser").select_one(".tgme_widget_message")
    return parse_message(msg, {"id": "tg-derhachi-mva", "name": "Задоренко", "channel": "zadorenko_v"})


def render(pre: dict) -> str:
    row = {
        "title": pre["title"], "canonical_url": POST, "publisher": pre["publisher"],
        "content_html": pre["content_html"], "category": "", "extraction_status": "ok",
        "published_at": "2026-12-31T08:00:00+00:00",
    }
    xml = render_feed({"title": "t", "link": "l", "description": "d"}, [row])
    item = ET.fromstring(xml).find("channel/item")
    content = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
    assert item.findtext("description") == content
    return content


def bare(content: str) -> list[str]:
    soup = BeautifulSoup(content, "html.parser")
    return [p.get_text() for p in soup.find_all("p")
            if not p.find(True) and p.get_text().startswith("http")]


def test_derhachi_film_youtube_link_is_embedded():
    item = parse('<b>Повну версію фільму дивіться на YouTube 👇</b><br/>'
                 '<a href="https://youtu.be/nWmpqXxmg1c"><b>https://youtu.be/nWmpqXxmg1c</b></a><br/><br/>'
                 "Безмежна вдячність кожному, хто допомагає будувати майбутнє Дергачівщини!")
    pre = item["prefetched"]
    assert pre["embeds"] == [{"kind": "youtube", "url": WATCH}]
    assert not item["tg_has_video"]
    out = render(pre)
    assert bare(out) == [WATCH]
    assert f"\n\n<p>{WATCH}</p>\n\n" in out
    for unwanted in ("UCueUPnpJvcUC2CDeUw0A-4A", "facebook.com", "instagram.com", "tiktok.com", "di.gov.ua"):
        assert unwanted not in out
    assert f'href="{POST}"' in out


@pytest.mark.parametrize("url", [
    "https://youtu.be/nWmpqXxmg1c?si=abc",
    "https://www.youtube.com/watch?v=nWmpqXxmg1c",
    "https://m.youtube.com/watch?feature=share&v=nWmpqXxmg1c",
    "https://www.youtube.com/shorts/nWmpqXxmg1c",
    "https://www.youtube.com/live/nWmpqXxmg1c",
])
def test_supported_youtube_forms_linked_and_plain(url):
    linked = parse(f'Дивіться <a href="{html.escape(url, quote=True)}">повний фільм</a> про громаду.')["prefetched"]
    plain = parse(f"Дивіться повний фільм: {html.escape(url, quote=False)}")["prefetched"]
    for pre in (linked, plain):
        out = render(pre)
        assert bare(out) == [WATCH]
        assert out.index(WATCH) < out.index("Джерело:")


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/channel/UCueUPnpJvcUC2CDeUw0A-4A",
    "https://www.youtube.com/@zadorenko",
    "https://www.youtube.com/playlist?list=nWmpqXxmg1c",
    "https://www.youtube.com/",
    "https://notyoutube.com/watch?v=nWmpqXxmg1c",
    "https://youtube.com.example.org/watch?v=nWmpqXxmg1c",
])
def test_youtube_channels_and_other_links_are_not_embedded(url):
    pre = parse(f'Більше інформації на <a href="{url}">сторінці</a>, а також {url}')["prefetched"]
    assert pre["embeds"] == []
    assert bare(render(pre)) == []


def test_footer_only_and_subscription_lines_are_not_embedded():
    pre = parse("У громаді відкрили нову школу для дітей.")["prefetched"]
    assert pre["embeds"] == []
    assert bare(render(pre)) == []
    # Even a video-shaped URL used as a channel footer / subscription link is ignored.
    pre["content_html"] = (
        "<p>У громаді відкрили нову школу для дітей.</p>"
        '<p><a href="https://t.me/zadorenko_v">Telegram</a> | '
        '<a href="https://youtu.be/nWmpqXxmg1c">YouTube</a></p>'
        '<p>Підписуйтесь на наш канал: <a href="https://www.youtube.com/watch?v=abcdefghijk">YouTube</a></p>'
        f'<p>Джерело: <a href="{POST}">Telegram-канал</a></p>'
    )
    assert bare(render(pre)) == []


def test_duplicate_links_and_native_video_are_kept_once():
    item = parse("Дивіться https://youtu.be/nWmpqXxmg1c<br/>"
                 '<a href="https://www.youtube.com/watch?v=nWmpqXxmg1c">Повний фільм</a>', native=True)
    pre = item["prefetched"]
    assert pre["embeds"] == [{"kind": "telegram", "url": POST}, {"kind": "youtube", "url": WATCH}]
    assert sorted(bare(render(pre))) == sorted([POST, WATCH])


@pytest.mark.parametrize("body,title,expected", [
    ("У громаді відкрили нову школу для дітей.", "У громаді відкрили нову школу (Відео)",
     "У громаді відкрили нову школу"),
    ("Дивіться повний фільм: https://youtu.be/nWmpqXxmg1c", "У громаді показали новий фільм (Відео)",
     "У громаді показали новий фільм (Відео)"),
    ("У громаді відкрили нову школу для дітей.", "Школа опублікувала відео з уроку",
     "Школа опублікувала відео з уроку"),
    ("У громаді відкрили нову школу для дітей.", "У громаді відкрили нову школу (Фото, відео)",
     "У громаді відкрили нову школу (Фото)"),
])
def test_title_video_badge_requires_an_embed(body, title, expected):
    pre = parse(body)["prefetched"]
    row = {"title": title, "canonical_url": POST, "publisher": pre["publisher"],
           "content_html": pre["content_html"], "category": "", "extraction_status": "ok",
           "published_at": "2026-12-31T08:00:00+00:00"}
    xml = render_feed({"title": "t", "link": "l", "description": "d"}, [row])
    assert ET.fromstring(xml).find("channel/item").findtext("title") == expected
