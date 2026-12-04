"""Headline badge labels (Ексклюзив, Офіційно, …) are not part of the title."""
from bs4 import BeautifulSoup

from newsfeed.advertorial import advertorial_reason, scan_ad_markers
from newsfeed.title_badges import (
    choose_article_title,
    heading_text_without_badges,
    leading_ad_title_badges,
    resolve_page_title,
    strip_leading_title_badges,
)


# Inline styles copied from nashemisto.dp.ua (02.12.2026).
_BADGE_SPAN = (
    '<span style="font-size: 10px; text-transform: uppercase; display: inline; '
    'border: 0.25px solid #fa4454; color: #fff; background-color: #d10516;">'
    '{label}</span>'
)

NASHEMISTO_H1 = f"""
<h1 class="entry-title mb-4">
  {_BADGE_SPAN.format(label='ЕКСКЛЮЗИВ')}
  {_BADGE_SPAN.format(label='ОФІЦІЙНО')}
  Захистити SIM-картку та онлайн-банкінг від шахраїв: правила безпеки для дніпрян
</h1>
"""

CLEAN = "Захистити SIM-картку та онлайн-банкінг від шахраїв: правила безпеки для дніпрян"


def test_nashemisto_h1_drops_badge_spans():
    h1 = BeautifulSoup(NASHEMISTO_H1, "lxml").h1
    assert heading_text_without_badges(h1) == CLEAN
    # The original tree is untouched so a later ad scan can still see the labels.
    assert "ЕКСКЛЮЗИВ" in h1.get_text(" ", strip=True)


def test_resolve_prefers_clean_heading_matching_og_and_rss():
    soup = BeautifulSoup(
        f"""<html><head>
        <meta property="og:title" content="{CLEAN}">
        <title>Як захистити SIM-картку та гроші від шахраїв - Наше Місто</title>
        </head><body>{NASHEMISTO_H1}</body></html>""",
        "lxml",
    )
    title, ad = resolve_page_title(
        soup.h1,
        og_title=soup.find("meta", property="og:title")["content"],
        rss_title=CLEAN,
        site_name="Наше Місто",
    )
    assert title == CLEAN
    assert ad == []


def test_falls_back_to_og_title_when_h1_is_only_badges():
    html = f"<h1>{_BADGE_SPAN.format(label='ЕКСКЛЮЗИВ')}</h1>"
    title, _ = resolve_page_title(
        BeautifulSoup(html, "lxml").h1,
        og_title=CLEAN,
        rss_title="RSS fallback",
    )
    assert title == CLEAN


def test_falls_back_to_rss_when_h1_and_og_missing():
    title, _ = resolve_page_title(None, og_title="", rss_title=CLEAN)
    assert title == CLEAN


def test_og_title_drops_site_suffix():
    assert choose_article_title(
        heading="",
        og_title=CLEAN + " - Наше Місто",
        rss_title="",
        site_name="Наше Місто",
    ) == CLEAN


def test_strips_all_caps_and_stacked_label_tokens():
    dirty = "ЕКСКЛЮЗИВ ОФІЦІЙНО " + CLEAN
    assert strip_leading_title_badges(dirty) == CLEAN
    assert strip_leading_title_badges("ОФІЦІЙНО У Дніпрі поступово відновлюють рух трамваїв") == (
        "У Дніпрі поступово відновлюють рух трамваїв"
    )
    # Title-cased labels (as a rewriter might store them) with a new capital start.
    assert strip_leading_title_badges(
        "Ексклюзив Офіційно Правила безпеки для дніпрян: як захистити SIM-картку"
    ) == "Правила безпеки для дніпрян: як захистити SIM-картку"


def test_strips_colon_and_bracketed_labels():
    assert strip_leading_title_badges("Оновлено: кількість постраждалих зросла до десяти") == (
        "кількість постраждалих зросла до десяти"
    )
    assert strip_leading_title_badges("[ФОТО] У Дніпрі сталася пожежа в житловому будинку") == (
        "У Дніпрі сталася пожежа в житловому будинку"
    )
    assert strip_leading_title_badges("ВІДЕО: момент удару потрапив на камери спостереження") == (
        "момент удару потрапив на камери спостереження"
    )


def test_does_not_break_legitimate_headlines():
    keep = [
        "Фото з місця події показали в поліції Харкова",
        "Відео вибуху в Дніпрі шокувало мережу",
        "Офіційно підтвердили затримку поїзда на Львівщині",
        "ТОП-5 ресторанів Дніпра цього сезону",
        "ТОП 10 місць, куди піти у Львові на вихідних",
        "ГЗК Метінвесту в Кривому Розі сплатили 4,3 млрд грн податків",
        "ВІЛ на Харківщині: чому важливо вчасно тестуватися",
        "СБУ заявила про нових фігурантів у справі щодо медпрепаратів",
        "Онлайн-банкінг захистять новими правилами для дніпрян",
    ]
    for title in keep:
        assert strip_leading_title_badges(title) == title, title


def test_advertorial_badge_is_detected_before_stripping():
    raw = "Реклама Як обрати клініку та лікаря для пластичної хірургії в Дніпрі"
    assert leading_ad_title_badges(raw) == ["Реклама"]
    assert strip_leading_title_badges(raw).startswith("Як обрати клініку")
    # The filter must still fire on the raw title; a cleaned title would hide it.
    assert advertorial_reason({"title": raw, "content_text": "x", "content_html": ""}).startswith(
        "advertorial:title-badge="
    )
    assert advertorial_reason({"title": strip_leading_title_badges(raw), "content_text": "x"}) == ""


def test_partner_material_phrase_is_an_ad_badge():
    raw = "Партнерський матеріал: новий сервіс доставки вже у Дніпрі працює цілодобово"
    assert leading_ad_title_badges(raw)
    assert "новий сервіс доставки" in strip_leading_title_badges(raw)


def test_class_based_badge_span():
    html = '<h1><span class="post-badge">Ексклюзив</span> У Львові відкрили нову станцію</h1>'
    assert heading_text_without_badges(BeautifulSoup(html, "lxml").h1) == "У Львові відкрили нову станцію"


def test_page_scan_still_sees_reklama_in_heading():
    # scan_ad_markers runs on the intact soup; a heading badge must not be stripped first.
    html = f"""<html><body>
      <article><h1>{_BADGE_SPAN.format(label='РЕКЛАМА')} Як обрати клініку в Дніпрі</h1>
      <div class="entry-content"><p>Текст новини.</p></div></article>
    </body></html>"""
    soup = BeautifulSoup(html, "lxml")
    title, ad = resolve_page_title(soup.h1, og_title="Як обрати клініку в Дніпрі")
    assert title == "Як обрати клініку в Дніпрі"
    assert ad == ["РЕКЛАМА"]
    # Body has no "на правах реклами" line; the title badge is the signal.
    markers = scan_ad_markers(soup, soup.article, "https://nashemisto.dp.ua/reklama-test/")
    assert "РЕКЛАМА" in soup.h1.get_text()
    reason = advertorial_reason({
        "title": title,
        "content_text": "Текст новини.",
        "ad_markers": {"strong": [f"title-badge={b}" for b in ad] + list(markers.get("strong") or [])},
    })
    assert reason.startswith("advertorial:")


def test_cleanup_rewrites_stored_titles(tmp_path):
    from newsfeed.store import apply_title_badge_cleanup, connect, feed_candidates, insert_article

    conn = connect(tmp_path / "s.db")
    dirty = "ЕКСКЛЮЗИВ ОФІЦІЙНО " + CLEAN
    row = {
        "source_url": "https://nashemisto.dp.ua/a",
        "canonical_url": "https://nashemisto.dp.ua/a",
        "url_hash": "h1",
        "title": dirty,
        "title_norm": "ексклюзив офіційно захистити",
        "title_hash": "old",
        "publisher": "Наше Місто",
        "published_at": "2099-01-01T00:00:00+00:00",
        "fetched_at": "2099-01-01T00:00:00+00:00",
        "extraction_status": "ok",
        "lead_image": "https://nashemisto.dp.ua/a.jpg",
        "images_json": '["https://nashemisto.dp.ua/a.jpg"]',
        "content_len": 900,
        "content_text": "текст " * 150,
        "content_html": "<p>текст</p>",
    }
    insert_article(conn, row)
    insert_article(conn, dict(row, source_url="https://x.ua/ad", canonical_url="https://x.ua/ad",
                              url_hash="h2", title="Реклама Як обрати клініку та лікаря в Дніпрі",
                              title_norm="реклама як обрати", title_hash="old2"))
    conn.commit()
    result = apply_title_badge_cleanup(conn)
    conn.commit()
    assert result["cleaned"] == 1
    assert result["advertorial"] == 1
    titles = {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)}
    assert titles == {CLEAN}


def test_feed_write_strips_legacy_badges():
    from newsfeed.feed_write import render_feed

    items = [{
        "title": "ОФІЦІЙНО У Дніпрі поступово відновлюють рух трамваїв",
        "canonical_url": "https://nashemisto.dp.ua/b",
        "publisher": "Наше Місто",
        "category": "",
        "extraction_status": "ok",
        "published_at": "2026-12-02T12:00:00+00:00",
        "lead_image": "",
        "images_json": "[]",
        "content_html": "<p>Текст</p>",
        "content_text": "Текст",
    }]
    xml = render_feed({"title": "t", "link": "https://example.com/", "description": "d", "language": "uk"}, items, ttl_minutes=5)
    assert "ОФІЦІЙНО" not in xml
    assert "У Дніпрі поступово відновлюють рух трамваїв" in xml
