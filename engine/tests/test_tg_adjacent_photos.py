"""Photos posted by a Telegram channel as separate caption-less messages next to a text post."""
from __future__ import annotations

import json

import feedparser
import pytest

from newsfeed import require_image
from newsfeed.feed_write import render_feed
from newsfeed.store import connect, feed_candidates, insert_article
from newsfeed.dedup import content_minhash, minhash_to_str, normalize_title, title_hash
from newsfeed.telegram import parse_page
from newsfeed.tg_adjacent_photos import (WINDOW_SECONDS, attach_adjacent_photos, plan_adjacent_photos,
                                         refresh_adjacent_photos)
from test_kharkiv_primary import _msg, _page


def _t(h, m, s):
    return f"2026-12-28T{h:02d}:{m:02d}:{s:02d}+00:00"


def _photo(pid, when, n=1, chan="MykolaBaksheev", **kw):
    return _msg(pid, "", when=when, photos=[f"https://cdn4.telesco.pe/file/{chan}_{pid}_{i}.jpg" for i in range(n)],
                chan=chan, **kw)


def _text(pid, when, text, chan="MykolaBaksheev", **kw):
    return _msg(pid, text, when=when, chan=chan, **kw)


def _items(*msgs, feed_chan="MykolaBaksheev"):
    return parse_page(_page(*msgs), {"id": "tg", "channel": feed_chan, "name": "Канал"})


def _by_id(items):
    return {it["tg_post_id"]: it for it in items}


STAR = ("Справжнє диво для найменших: діти Златопільської громади побували на святі «Різдвяна зірка»!<br/>"
        "У ці святкові дні понад 400 дітей зібралися разом, щоб відчути магію Різдва.")


def test_photos_before_text_mykola_baksheev_15431():
    items = _items(
        _msg(15430, "Вічна пам'ять українським Героям!", when=_t(6, 59, 58), video=True),
        _photo(15431, _t(8, 9, 27), n=2),
        _text(15433, _t(8, 9, 40), STAR),
    )
    attach_adjacent_photos(items)
    tgt = _by_id(items)[15433]["prefetched"]
    assert len(tgt["images"]) == 2
    assert tgt["lead_image"] == tgt["images"][0]
    html = tgt["content_html"]
    assert html.index("<img") < html.index("Справжнє диво") < html.index("Джерело:")
    assert html.count("<img") == 2


def test_photo_before_text_donets_10597_not_stolen_by_10599():
    items = _items(
        _photo(10597, _t(7, 26, 29), chan="DonetsNewsOfficial"),
        _text(10598, _t(7, 26, 31), "Три призові місця з чотирьох можливих, два дипломи І ступеня.", chan="DonetsNewsOfficial"),
        _photo(10599, _t(8, 18, 44), chan="DonetsNewsOfficial"),
        _text(10600, _t(8, 18, 46), "28 грудня — роковини загибелі Юрія Вікторовича Федорка.", chan="DonetsNewsOfficial"),
        feed_chan="DonetsNewsOfficial",
    )
    attach_adjacent_photos(items)
    by = _by_id(items)
    assert by[10598]["prefetched"]["images"] == ["https://cdn4.telesco.pe/file/DonetsNewsOfficial_10597_0.jpg"]
    assert by[10600]["prefetched"]["images"] == ["https://cdn4.telesco.pe/file/DonetsNewsOfficial_10599_0.jpg"]


def test_album_after_text_zelenskiy_13617():
    items = _items(
        _text(13616, "2026-12-27T17:09:49+00:00", "Перші підсумки 2026 року: підтримка безпеки й оборони України.",
              chan="Zelenskiy_Sergiy"),
        _photo(13617, "2026-12-27T17:10:29+00:00", n=10, chan="Zelenskiy_Sergiy"),
        feed_chan="Zelenskiy_Sergiy",
    )
    attach_adjacent_photos(items)
    tgt = _by_id(items)[13616]["prefetched"]
    assert len(tgt["images"]) == 10
    html = tgt["content_html"]
    assert html.index("Перші підсумки") < html.index("<img") < html.index("Джерело:")


def test_text_only_governor_summary_gets_nothing():
    items = _items(
        _text(28980, _t(6, 19, 19), "Протягом минулої доби ворожих ударів зазнали м. Харків і один населений пункт.", chan="synegubov"),
        _msg(28981, "Загальнонаціональна хвилина мовчання.", when=_t(7, 0, 16), video=True, chan="synegubov"),
        feed_chan="synegubov",
    )
    attach_adjacent_photos(items)
    assert _by_id(items)[28980]["prefetched"]["images"] == []


def test_post_with_own_photo_unchanged():
    items = _items(
        _msg(2567, "УВАГА! НА ХАРКІВЩИНІ ЗАСТОСОВАНО ГРАФІКИ АВАРІЙНИХ ВІДКЛЮЧЕНЬ", when=_t(6, 51, 5),
             photos=["https://cdn4.telesco.pe/file/own.jpg"], chan="kharkivenergy"),
        feed_chan="kharkivenergy",
    )
    before = _by_id(items)[2567]["prefetched"]["content_html"]
    attach_adjacent_photos(items)
    assert _by_id(items)[2567]["prefetched"]["content_html"] == before


def test_photos_between_two_close_text_posts_are_ambiguous():
    items = _items(
        _text(200, _t(10, 0, 0), "Перша новина громади про ремонт дороги на центральній вулиці."),
        _photo(201, _t(10, 0, 20)),
        _text(202, _t(10, 0, 40), "Друга новина громади про відкриття оновленої бібліотеки."),
    )
    [dec] = plan_adjacent_photos(items)
    assert dec["target"] is None and dec["reason"].startswith("ambiguous")
    attach_adjacent_photos(items)
    by = _by_id(items)
    assert by[200]["prefetched"]["images"] == [] and by[202]["prefetched"]["images"] == []


def test_opposite_neighbour_with_own_photo_within_window_blocks():
    # text+photo A, then caption-less photos 15 s later, then text B 10 s later:
    # the photos may be extra photos of A -> do not give them to B.
    items = _items(
        _msg(300, "Новина з власним фото про наслідки обстрілу.", 
             when=_t(10, 0, 0), photos=["https://cdn4.telesco.pe/file/a.jpg"], chan="MykolaBaksheev"),
        _photo(301, _t(10, 0, 15)),
        _text(302, _t(10, 0, 25), "Інша новина без фото про засідання виконкому громади."),
    )
    [dec] = plan_adjacent_photos(items)
    assert dec["target"] is None


def test_alert_between_photos_and_news_blocks():
    items = _items(
        _photo(400, _t(10, 0, 0)),
        _text(401, _t(10, 0, 10), "Богодухівський район — повітряна тривога, жовтий рівень"),
        _text(402, _t(10, 0, 30), "Поліція повідомила про наслідки нічного обстрілу міста."),
    )
    [dec] = plan_adjacent_photos(items)
    # the alert is the immediate neighbour; the news after it is not adjacent
    assert dec["target"] in (None, 401)
    attach_adjacent_photos(items)
    assert _by_id(items)[402]["prefetched"]["images"] == []


def test_forwarded_text_does_not_receive_photos():
    items = _items(
        _photo(500, _t(10, 0, 0)),
        _text(501, _t(10, 0, 5), "Протягом минулої доби ворожих ударів зазнали населені пункти.", forwarded="synegubov"),
    )
    [dec] = plan_adjacent_photos(items)
    assert dec["target"] is None


def test_forwarded_photo_is_not_used():
    items = _items(
        _photo(600, _t(10, 0, 0), forwarded="someone"),
        _text(601, _t(10, 0, 5), "Новина громади без фото про підсумки роботи за тиждень."),
    )
    attach_adjacent_photos(items)
    assert _by_id(items)[601]["prefetched"]["images"] == []


def test_outside_window_not_attached():
    items = _items(
        _photo(700, _t(10, 0, 0)),
        _text(701, _t(10, 5, 0), "Новина громади, опублікована значно пізніше за фото."),
    )
    [dec] = plan_adjacent_photos(items)
    assert dec["target"] is None


def test_captionless_video_is_not_used_as_photo():
    items = _items(
        _msg(800, "", when=_t(7, 0, 4), video=True, chan="police_kh_region"),
        _text(801, _t(7, 0, 30), "Поліція Харківщини задокументувала наслідки збройної агресії.", chan="police_kh_region"),
        feed_chan="police_kh_region",
    )
    attach_adjacent_photos(items)
    assert _by_id(items)[801]["prefetched"]["images"] == []


def test_channels_are_not_mixed():
    a = _items(_photo(900, _t(10, 0, 0), chan="ChanA"), feed_chan="ChanA")
    b = _items(_text(5, _t(10, 0, 3), "Новина іншого каналу без фото про роботу комунальників.", chan="ChanB"), feed_chan="ChanB")
    attach_adjacent_photos(a + b)
    assert b[0]["prefetched"]["images"] == []


# ------------------------------------------------------------- late photos
@pytest.fixture()
def db(tmp_path):
    conn = connect(tmp_path / "state.db")
    yield conn
    conn.close()
    require_image.configure(False)


def _store(conn, url, html, lead="", images=()):
    text = "Перші підсумки 2026 року"
    return insert_article(conn, {
        "source_url": url, "canonical_url": url, "guid": url, "title": text,
        "title_norm": normalize_title(text), "title_hash": title_hash(normalize_title(text)),
        "publisher": "Telegram-канал", "published_at": "2026-12-27 17:09:49",
        "extraction_status": "ok", "lead_image": lead, "images_json": json.dumps(list(images)),
        "content_html": html, "content_text": text, "content_len": len(text),
        "minhash": minhash_to_str(content_minhash(text)), "feed_id": "tg",
    })


def test_late_album_updates_stored_post_in_place(db):
    url = "https://t.me/Zelenskiy_Sergiy/13616"
    html = f'<p>Перші підсумки 2026 року</p>\n<p>Джерело: <a href="{url}">Telegram-канал</a></p>'
    _store(db, url, html)
    items = _items(
        _text(13616, "2026-12-27T17:09:49+00:00", "Перші підсумки 2026 року", chan="Zelenskiy_Sergiy"),
        _photo(13617, "2026-12-27T17:10:29+00:00", n=10, chan="Zelenskiy_Sergiy"),
        feed_chan="Zelenskiy_Sergiy",
    )
    attach_adjacent_photos(items)
    assert refresh_adjacent_photos(db, items) == 1
    rows = db.execute("SELECT lead_image, images_json, content_html, guid FROM articles WHERE source_url = ?", (url,)).fetchall()
    assert len(rows) == 1  # no duplicate news row
    assert rows[0]["lead_image"] and len(json.loads(rows[0]["images_json"])) == 10
    assert rows[0]["content_html"].count("<img") == 10
    assert rows[0]["guid"] == url
    # second run: already has images, nothing changes
    assert refresh_adjacent_photos(db, items) == 0

    require_image.configure(True)
    xml = render_feed({"title": "t", "link": "l", "description": "d", "language": "uk"},
                      feed_candidates(db, 3000, 30, True))
    assert "без фото" not in xml and "<enclosure" in xml
    assert not feedparser.parse(xml).bozo


def test_late_update_does_not_touch_post_that_already_has_image(db):
    url = "https://t.me/Zelenskiy_Sergiy/13616"
    _store(db, url, '<p><img src="https://x/own.jpg" alt=""/></p><p>Текст</p>', lead="https://x/own.jpg",
           images=["https://x/own.jpg"])
    items = _items(
        _text(13616, "2026-12-27T17:09:49+00:00", "Перші підсумки 2026 року", chan="Zelenskiy_Sergiy"),
        _photo(13617, "2026-12-27T17:10:29+00:00", n=3, chan="Zelenskiy_Sergiy"),
        feed_chan="Zelenskiy_Sergiy",
    )
    attach_adjacent_photos(items)
    assert refresh_adjacent_photos(db, items) == 0
    row = db.execute("SELECT lead_image FROM articles WHERE source_url = ?", (url,)).fetchone()
    assert row["lead_image"] == "https://x/own.jpg"
