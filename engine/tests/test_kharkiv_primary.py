"""Kharkiv primary-sources feed: Telegram parsing, non-news filter, imageless items,
cross-feed dedup with the Kharkiv media feed, and an end-to-end run with mocked channels."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import feedparser
import pytest

from newsfeed import cross_dedup, require_image
from newsfeed.config import ROOT, load_config
from newsfeed.dedup import content_minhash, minhash_to_str, normalize_title, title_hash
from newsfeed.feed_write import render_feed
from newsfeed.primary_filter import NOT_NEWS_STATUS, primary_skip_reason, status_for
from newsfeed.store import connect, feed_candidates, insert_article
from newsfeed.telegram import build_title, listed_channels, parse_page, source_label

FEED = {"id": "tg-dsns", "type": "telegram", "channel": "DSNS_Kharkiv", "url": "https://t.me/s/DSNS_Kharkiv",
        "category": "Харківщина", "name": "Telegram-канал ГУ ДСНС у Харківській області"}

NEWS = ("Внаслідок ворожого удару по Салтівському району Харкова виникла пожежа в багатоповерховому "
        "житловому будинку. Рятувальники ліквідували займання на площі 120 кв. м. Постраждали двоє людей, "
        "їм надано допомогу. На місці працювали 25 рятувальників та 6 одиниць техніки.")


def _msg(pid, text_html, *, when="2026-12-10T08:00:00+00:00", photos=(), video=False, forwarded=None,
         edited=False, chan="DSNS_Kharkiv"):
    media = "".join(
        f'<a class="tgme_widget_message_photo_wrap" style="width:800px;background-image:url(\'{u}\')"></a>'
        for u in photos)
    if video:
        media += ('<a class="tgme_widget_message_video_player"><i class="tgme_widget_message_video_thumb" '
                  'style="background-image:url(\'https://cdn4.telesco.pe/file/thumb.jpg\')"></i>'
                  '<video src="https://cdn4.telesco.pe/file/v.mp4"></video></a>')
    fw = ""
    if forwarded is not None:
        fw = ('<div class="tgme_widget_message_forwarded_from accent_color">Forwarded from&nbsp;'
              + (f'<a class="tgme_widget_message_forwarded_from_name" href="https://t.me/{forwarded}">'
                 f'<span dir="auto">X</span></a>' if forwarded else
                 '<span class="tgme_widget_message_forwarded_from_name"><span dir="auto"></span></span>')
              + "</div>")
    meta = ("edited " if edited else "") + f'<a class="tgme_widget_message_date" href="https://t.me/{chan}/{pid}"><time datetime="{when}">10:00</time></a>'
    return (f'<div class="tgme_widget_message js-widget_message" data-post="{chan}/{pid}">'
            f'<div class="tgme_widget_message_bubble">{fw}{media}'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">{text_html}</div>'
            f'<div class="tgme_widget_message_footer"><span class="tgme_widget_message_meta">{meta}</span></div>'
            f"</div></div>")


def _page(*msgs):
    return ('<html><body><div class="tgme_channel_info"><div class="tgme_channel_info_header_title">ДСНС</div></div>'
            + "".join(msgs) + "</body></html>")


# ------------------------------------------------------------------ parsing
def test_parse_text_photos_title_attribution():
    html = _msg(101, '<i class="emoji" style="x"><b>🔥</b></i><b>Пожежа у Харкові після удару</b><br/><br/>'
                     + NEWS + '<br/>Деталі <a href="https://dsns.gov.ua/news/1">на сайті</a>.<br/>'
                     '<a href="?q=%23Харків">#Харків</a><br/>Facebook | Instagram | TikTok',
                photos=["https://cdn4.telesco.pe/file/a.jpg", "https://cdn4.telesco.pe/file/b.jpg",
                        "https://cdn4.telesco.pe/file/c.jpg"])
    [it] = parse_page(_page(html), FEED)
    pre = it["prefetched"]
    assert it["source_url"] == it["guid"] == "https://t.me/DSNS_Kharkiv/101"
    assert it["title"] == "Пожежа у Харкові після удару"
    assert it["primary_skip"] == ""
    assert pre["images"] == ["https://cdn4.telesco.pe/file/a.jpg", "https://cdn4.telesco.pe/file/b.jpg",
                             "https://cdn4.telesco.pe/file/c.jpg"]
    assert pre["lead_image"].endswith("a.jpg")
    h = pre["content_html"]
    assert "🔥" not in h and "#Харків" not in h and "TikTok" not in h
    assert "<p>Пожежа у Харкові після удару</p>" not in h  # bold headline not repeated
    assert '<a href="https://dsns.gov.ua/news/1">на сайті</a>' in h
    assert h.rstrip().endswith('<p>Джерело: <a href="https://t.me/DSNS_Kharkiv/101">'
                               'Telegram-канал ГУ ДСНС у Харківській області</a></p>')
    assert "Джерело" not in pre["content_text"]
    assert pre["content_text"].startswith("Пожежа у Харкові після удару\n")
    assert pre["publisher"] == "Telegram-канал ГУ ДСНС у Харківській області"
    assert pre["attachments"] and pre["ad_markers"]  # the late page scans never fetch t.me


def test_parse_video_thumb_and_embed_url():
    [it] = parse_page(_page(_msg(102, NEWS, video=True)), FEED)
    pre = it["prefetched"]
    assert pre["lead_image"] == "https://cdn4.telesco.pe/file/thumb.jpg"
    assert "<p>https://t.me/DSNS_Kharkiv/102</p>" in pre["content_html"]


def test_forwards_are_judged_like_original_posts():
    listed = listed_channels([FEED, {"type": "telegram", "channel": "synegubov", "name": "Telegram-канал Синєгубова"}])
    items = parse_page(_page(_msg(1, NEWS, forwarded=""), _msg(2, NEWS, forwarded="synegubov"),
                             _msg(3, NEWS, forwarded="random_news")), FEED, listed)
    # Forwards are no longer dropped for being forwards: region + value filters decide.
    assert [i["primary_skip"] for i in items] == ["", "", ""]


def test_edited_flag_and_text_only():
    [it] = parse_page(_page(_msg(5, NEWS, edited=True)), FEED)
    assert it["tg_edited"] is True
    assert it["prefetched"]["lead_image"] == "" and it["prefetched"]["images"] == []


@pytest.mark.parametrize("lines,expected", [
    (["Харків! Ворог завдав удару по Київському району, є постраждалі. Деталі уточнюються."],
     "Харків! Ворог завдав удару по Київському району, є постраждалі"),
    (["У м. Харків на вул. Сумській затримали крадія. Його доставили до відділу поліції."],
     "У м. Харків на вул. Сумській затримали крадія"),
    (["Увага!", "Графіки погодинних відключень діятимуть 11 грудня з 00:00 до 24:00."],
     "Увага! Графіки погодинних відключень діятимуть 11 грудня з 00:00 до 24:00"),
])
def test_build_title(lines, expected):
    assert build_title(lines) == expected


def test_build_title_is_trimmed_not_invented():
    long = "Слово " * 60
    t = build_title([long.strip()])
    assert t.endswith("…") and len(t) <= 151 and set(t.rstrip("…").split()) == {"Слово"}


def test_source_label():
    assert source_label({"name": "Харківська ОВА"}) == "Telegram-канал «Харківська ОВА»"
    assert source_label({"name": "Telegram-канал ГУНП"}) == "Telegram-канал ГУНП"


# ------------------------------------------------------------------ non-news filter
@pytest.mark.parametrize("text,reason", [
    ("Щиро вітаю працівників сільського господарства з професійним святом! " + "Дякую за працю. " * 10, "not_news:greeting"),
    ("Харківщина! Повітряна тривога. Прошу всіх перебувати в укриттях.", "not_news:alert"),
    ("Щодня о 09:00 в Україні — загальнонаціональна хвилина мовчання. " + "Пам'ятаємо. " * 15, "not_news:commemoration"),
    ("Вакансії тижня у Харківській області: актуальні 2 220 вакансій. " + "Деталі. " * 20, "not_news:recruiting"),
    ("Підписуйтесь на наш канал, щоб першими дізнаватися новини. " + "Ми тут. " * 20, "not_news:selfpromo"),
    ("Бандероль не фіксується", "too_short:23"),
])
def test_non_news_skipped(text, reason):
    assert primary_skip_reason("t", text) == reason


@pytest.mark.parametrize("text", [
    NEWS,
    "Ворожим дроном був атакований Салтівський район. Наразі без постраждалих, пошкоджено одну машину.",
    "Кількість постраждалих від ранкового удару по Харкову зросла до девʼяти.",
])
def test_news_and_short_incidents_kept(text):
    assert primary_skip_reason("t", text) == ""


def test_off_region_for_national_channel(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/kharkiv-primary/config.yaml")
    sbu = next(f for f in load_config()["feeds_enabled"] if f["channel"] == "SBUkr")
    rx = sbu["require_text_re"]
    assert primary_skip_reason("СБУ затримала агента у Львові", "Текст " * 60, require_re=rx) == "off_region"
    for place in ("Харкові", "Харкова", "Харківщині", "Куп'янську", "Ізюмі"):
        assert primary_skip_reason(f"СБУ затримала агента у {place}", "Текст " * 60, require_re=rx) == "", place


def test_status_for():
    assert status_for("too_short:10") == "too_short"
    assert status_for("not_news:greeting") == NOT_NEWS_STATUS


# ------------------------------------------------------------------ config
def test_primary_config(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/kharkiv-primary/config.yaml")
    cfg = load_config()
    feeds = cfg["feeds_enabled"]
    assert len(feeds) >= 20 and all(f["type"] == "telegram" and f["channel"] for f in feeds)
    assert all(f["name"].startswith("Telegram-канал") for f in feeds)
    assert len({f["channel"].lower() for f in feeds}) == len(feeds)
    assert cfg["allow_imageless"] is True and cfg["max_age_minutes"] == 180
    assert cfg["feed_retention"]["max_items"] == 30
    assert cfg["paths"]["database"].endswith("data/kharkiv-primary/state.db")
    assert cfg["cross_dedup"]["peers"][0]["file"] == "fp/kharkiv.json"
    assert cfg["image_mirror"]["hosts"] == ["telesco.pe"]


def test_kharkiv_config_points_back(monkeypatch):
    monkeypatch.delenv("NEWSFEED_CONFIG", raising=False)
    cfg = load_config(ROOT / "config.yaml")
    assert cfg["cross_dedup"]["peers"][0]["file"] == "fp/kharkiv-primary.json"
    assert not cfg.get("allow_imageless")


# ------------------------------------------------------------------ store / render
@pytest.fixture()
def db(tmp_path):
    conn = connect(tmp_path / "state.db")
    yield conn
    conn.close()
    require_image.configure(False)


def _row(conn, url, title="Заголовок", status="ok", lead="https://img.example/a.jpg", text=NEWS,
         at="2099-01-01 00:00:00", publisher="P"):
    return insert_article(conn, {
        "source_url": url, "canonical_url": url, "title": title, "title_norm": normalize_title(title),
        "title_hash": title_hash(normalize_title(title)), "publisher": publisher, "published_at": at,
        "extraction_status": status, "lead_image": lead, "images_json": json.dumps([lead] if lead else []),
        "content_html": f"<p>{text}</p>", "content_text": text, "content_len": len(text),
        "minhash": minhash_to_str(content_minhash(text)), "feed_id": "f",
    })


def test_not_news_never_in_feed_and_imageless_only_when_allowed(db):
    _row(db, "https://t.me/a/1", status=NOT_NEWS_STATUS)
    _row(db, "https://t.me/a/2", lead="")
    _row(db, "https://t.me/a/3")
    require_image.configure(False)
    assert [r["canonical_url"] for r in feed_candidates(db, 3, 30, True)] == ["https://t.me/a/3"]
    require_image.configure(True)
    urls = sorted(r["canonical_url"] for r in feed_candidates(db, 3, 30, True))
    assert urls == ["https://t.me/a/2", "https://t.me/a/3"]


def test_imageless_item_rendered_with_marker(db):
    require_image.configure(True)
    _row(db, "https://t.me/a/2", lead="")
    rows = feed_candidates(db, 3, 30, True)
    xml = render_feed({"title": "t", "link": "l", "description": "d", "language": "uk"}, rows)
    assert "<category>без фото</category>" in xml and "<enclosure" not in xml
    assert not feedparser.parse(xml).bozo


# ------------------------------------------------------------------ cross-feed dedup
def test_export_and_load_peers(db, tmp_path):
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    old = (now - timedelta(hours=60)).strftime("%Y-%m-%d %H:%M:%S")
    _row(db, "https://t.me/a/1", title="Удар по Салтівському району", at=recent)
    _row(db, "https://t.me/a/2", title="Стара новина", at=old)
    _row(db, "https://t.me/a/3", title="Відсіяне", status=NOT_NEWS_STATUS, at=recent)
    out = tmp_path / "fp" / "kharkiv-primary.json"
    assert cross_dedup.export_fingerprints(db, out, 48, region="kharkiv-primary") == 1
    first = out.read_bytes()
    cross_dedup.export_fingerprints(db, out, 48, region="kharkiv-primary")
    assert out.read_bytes() == first  # stable: no commit when nothing changed
    cfg = {"cross_dedup": {"hours": 48, "peers": [{"name": "kharkiv-primary", "file": "fp/kharkiv-primary.json"},
                                                  {"name": "missing", "file": "fp/none.json"}]}}
    peers = cross_dedup.load_peers(cfg, tmp_path)
    assert len(peers) == 1
    p = peers[0]
    assert cross_dedup.is_peer(p) and cross_dedup.peer_name(p) == "kharkiv-primary"
    assert p["title"] == "Удар по Салтівському району" and p["minhash"] and p["content_len"] == len(NEWS)


def test_media_story_matches_primary_peer():
    from newsfeed.main import _choose_existing_match

    payload = {"items": [{"id": 7, "feed_id": "tg-dsns", "title": "Пожежа у Харкові після удару",
                          "title_norm": normalize_title("Пожежа у Харкові після удару"), "url_hash": "x",
                          "url": "https://t.me/DSNS_Kharkiv/101", "publisher": "Telegram-канал ДСНС",
                          "published_at": datetime.now(timezone.utc).isoformat(),
                          "minhash": minhash_to_str(content_minhash(NEWS)), "text": NEWS, "content_len": len(NEWS)}]}
    peers = cross_dedup.peer_items(payload, "kharkiv-primary", 48)
    media = {"url_hash": "y", "title": "У Харкові після удару пожежа в багатоповерхівці",
             "title_norm": normalize_title("У Харкові після удару пожежа в багатоповерхівці"),
             "content_text": "За даними ДСНС, " + NEWS, "minhash": content_minhash("За даними ДСНС, " + NEWS)}
    match, reason = _choose_existing_match(media, peers, 87, 0.58)
    assert cross_dedup.is_peer(match) and reason in ("duplicate_title", "duplicate_content")
    other = {"url_hash": "z", "title": "Відкрили новий ЦНАП", "title_norm": normalize_title("Відкрили новий ЦНАП"),
             "content_text": "Зовсім інша новина про відкриття центру адміністративних послуг. " * 5,
             "minhash": content_minhash("Зовсім інша новина про відкриття центру адміністративних послуг. " * 5)}
    assert _choose_existing_match(other, peers, 87, 0.58) == (None, "")


def test_peer_items_drop_old_and_bad_entries():
    old = (datetime.now(timezone.utc) - timedelta(hours=50)).isoformat()
    items = cross_dedup.peer_items({"items": [{"id": 1, "title": "a", "published_at": old}, "bad"]}, "k", 48)
    assert items == []


# ------------------------------------------------------------------ end to end
def test_end_to_end_with_mocked_channels(tmp_path, monkeypatch):
    """One run: real news kept (photo + text-only + a forwarded post), greeting skipped, an event the
    media feed already has is dropped as a cross-feed duplicate, fingerprints exported."""
    from newsfeed import main as main_mod
    from newsfeed import telegram

    now = datetime.now(timezone.utc).replace(microsecond=0)
    t = lambda m: (now - timedelta(minutes=m)).isoformat()
    media_text = ("Тролейбуси №2 і №3 тимчасово змінили маршрут у центрі Харкова через ремонт контактної мережі "
                  "на вулиці Пушкінській. Рух відновлять після завершення робіт, повідомили в міськраді. ") * 2
    html = _page(
        _msg(201, "<b>Пожежа у Харкові після удару</b><br/>" + NEWS
                  + " Причини пожежі та остаточні наслідки встановлюють фахівці.", when=t(30), photos=["https://cdn4.telesco.pe/file/a.jpg"]),
        _msg(202, "Оперативна інформація станом на 07:00. Протягом доби рятувальники здійснили 28 оперативних виїздів, "
                  "з них 12 на ліквідацію пожеж. Піротехніки знешкодили 45 вибухонебезпечних предметів. Постраждалих немає.",
             when=t(20)),
        _msg(203, "Щиро вітаю рятувальників з професійним святом! " + "Дякую за службу. " * 10, when=t(15)),
        _msg(204, "Харківводоканал відновив водопостачання у двох мікрорайонах Салтівки після аварії на "
                  "магістральному водогоні. Аварійні бригади замінили пошкоджену ділянку труби, воду подано "
                  "в житлові будинки. Мешканців просять зливати воду до зникнення каламутності. "
                      "Фахівці підприємства перевіряють тиск у мережі та якість води, а заявки мешканців "
                      "приймає диспетчерська службу водоканалу. Ремонтні роботи на водогоні тривали всю ніч, "
                      "тож частину будинків тимчасово забезпечували водою з автоцистерн. За словами комунальників, "
                      "планові обстеження водогону проведуть наступного тижня.",
             when=t(10), forwarded=""),
        _msg(205, media_text, when=t(5), photos=["https://cdn4.telesco.pe/file/b.jpg"]),
    )
    monkeypatch.setattr(telegram.requests.Session, "get",
                        lambda self, url, **kw: type("R", (), {"status_code": 200, "text": html})())
    # The media feed published the trolleybus story first.
    peer_dir = tmp_path / "fp"
    peer_dir.mkdir()
    (peer_dir / "kharkiv.json").write_text(json.dumps({"items": [{
        "id": 1, "feed_id": "objectiv", "title": "Тролейбуси №2 і №3 у Харкові змінили маршрут",
        "title_norm": normalize_title("Тролейбуси №2 і №3 у Харкові змінили маршрут"), "url_hash": "m",
        "url": "https://example.media/1", "publisher": "Media", "published_at": t(40),
        "minhash": minhash_to_str(content_minhash(media_text)), "text": media_text, "content_len": len(media_text)}]}),
        encoding="utf-8")
    cfg_text = (ROOT / "regions/kharkiv-primary/config.yaml").read_text(encoding="utf-8")
    cfg_text = cfg_text.replace("enabled: true\n    model_cache_dir", "enabled: false\n    model_cache_dir")
    cfg_text = cfg_text.replace("image_mirror:\n  hosts: [telesco.pe]", "image_mirror_off:\n  hosts: [telesco.pe]")
    cfg_text = cfg_text.replace("file: fp/kharkiv.json", f"file: {peer_dir / 'kharkiv.json'}")
    cfg_text = cfg_text.replace("export_file: output/kharkiv-primary/fingerprints.json", f"export_file: {tmp_path / 'out' / 'fp.json'}")
    cfg_text = cfg_text.replace("database: data/kharkiv-primary/state.db", f"database: {tmp_path / 'state.db'}")
    cfg_text = cfg_text.replace("output_feed: output/kharkiv-primary/feed.xml", f"output_feed: {tmp_path / 'out' / 'feed.xml'}")
    cfg_text = cfg_text.replace("feeds_file: regions/kharkiv-primary/feeds.yaml",
                                "feeds:\n  - {id: tg-dsns, type: telegram, channel: DSNS_Kharkiv, url: 'https://t.me/s/DSNS_Kharkiv', "
                                "category: Харківщина, name: 'Telegram-канал ГУ ДСНС у Харківській області'}")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(cfg_text, encoding="utf-8")
    monkeypatch.setattr(telegram.time, "sleep", lambda s: None)
    try:
        assert main_mod.main(["--config", str(cfg_path)]) == 0
    finally:
        require_image.configure(False)
    parsed = feedparser.parse((tmp_path / "out" / "feed.xml").read_text(encoding="utf-8"))
    assert not parsed.bozo
    links = sorted(e.link for e in parsed.entries)
    # 202 «Оперативна інформація станом на 07:00» is dropped since 16.12.2026
    # (volume control: not_news:operational_info).
    assert links == ["https://t.me/DSNS_Kharkiv/201", "https://t.me/DSNS_Kharkiv/204"]
    text_only = next(e for e in parsed.entries if e.link.endswith("/204"))
    assert any(tag.term == "без фото" for tag in text_only.tags)
    conn = connect(tmp_path / "state.db")
    st = {r["source_url"].rsplit("/", 1)[1]: (r["extraction_status"], r["skip_reason"])
          for r in conn.execute("SELECT source_url, extraction_status, skip_reason FROM articles")}
    conn.close()
    assert st["203"][0] == NOT_NEWS_STATUS
    assert not (st["204"][1] or "").startswith("forward")
    assert st["205"][0].startswith("duplicate_") and "cross=kharkiv" in st["205"][1]
    fp = json.loads((tmp_path / "out" / "fp.json").read_text(encoding="utf-8"))
    assert sorted(i["url"] for i in fp["items"]) == links


def test_edited_post_refreshes_stored_row(db):
    from newsfeed.telegram import refresh_edited

    [orig] = parse_page(_page(_msg(301, NEWS)), FEED)
    _row(db, orig["source_url"], title=orig["title"], text=orig["prefetched"]["content_text"])
    assert refresh_edited(db, [orig]) == 0  # unchanged
    edited_text = NEWS.replace("двоє людей", "троє людей")
    [ed] = parse_page(_page(_msg(301, edited_text, edited=True)), FEED)
    assert refresh_edited(db, [ed]) == 1
    row = db.execute("SELECT content_text, source_url FROM articles").fetchone()
    assert "троє людей" in row["content_text"] and row["source_url"] == orig["source_url"]


def _t(title):
    return {"url_hash": title, "title": title, "title_norm": normalize_title(title), "content_text": "", "minhash": []}


def test_district_and_hour_reports_are_not_title_duplicates():
    from newsfeed.main import _choose_existing_match

    izium = _t("Оперативна інформація по Ізюмському району станом на 07:00 10 грудня 2026 року")
    kup = _t("Оперативна інформація по Куп’янському району станом на 07:00 10 грудня 2026 року")
    later = _t("Оперативна інформація по Ізюмському району станом на 19:00 10 грудня 2026 року")
    same = _t("Оперативна інформація по Ізюмському району станом на 07:00 10 грудня 2026 року.")
    assert _choose_existing_match(kup, [izium], 87, 0.58) == (None, "")
    assert _choose_existing_match(later, [izium], 87, 0.58) == (None, "")
    assert _choose_existing_match(same, [izium], 87, 0.58)[1] == "duplicate_title"


def test_publish_prunes_old_images(tmp_path):
    """publish.sh keeps recent and still-referenced images and removes the rest."""
    import os
    import subprocess

    script = (ROOT / "ci" / "publish.sh").read_text(encoding="utf-8")
    import re as _re
    funcs = "\n".join(_re.search(pat, script, _re.S | _re.M).group(0)
                      for pat in (r"^prune_images\(\) \{.*?^\}", r"^sync_images\(\) \{.*?^\}"))
    sh = f"""set -e
git init -q . && git config user.email a@b && git config user.name t
mkdir -p img engine/output/img
echo a > img/old1.jpg; echo b > img/old2.jpg; echo c > img/new1.jpg
git add img/old1.jpg img/old2.jpg
GIT_COMMITTER_DATE=2026-12-01T00:00:00 git commit -q --date=2026-12-01T00:00:00 -m old
git add img/new1.jpg; git commit -q -m new
echo '<item><enclosure url="https://x/img/old2.jpg"/></item>' > news_feed.xml
echo d > engine/output/img/fresh.jpg
IMG_SRC=engine/output/img IMG_DEST=img FEED_DEST=news_feed.xml IMG_KEEP_DAYS=3
{funcs}
sync_images >/dev/null
ls img
"""
    out = subprocess.run(["bash", "-c", sh], cwd=tmp_path, capture_output=True, text=True, check=True,
                         env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"}).stdout.split()
    assert sorted(out) == ["fresh.jpg", "new1.jpg", "old2.jpg"]


# ---------------------------------------------------------------------------
# News-value check and strict output freshness (follow-up: Kupiansk 25751)
# ---------------------------------------------------------------------------

from zoneinfo import ZoneInfo

from newsfeed.primary_filter import output_freshness_reason, value_skip_reason

KUP_MENU = (
    "ІНФОРМАЦІЙНІ РЕСУРСИ ТА ЦИФРОВІ ПОСЛУГИ.\nОфіційний сайт та інформаційні сторінки в соціальних мережах\n"
    "Електронні звернення\nЦНАП\nєВідновлення\nКУП'ЯНСЬКИЙ ДРОН\nМедичний центр\nЦентр підтримки куп'янчан"
)


def test_kupyansk_25751_resources_menu_is_dropped():
    assert primary_skip_reason("ІНФОРМАЦІЙНІ РЕСУРСИ ТА ЦИФРОВІ ПОСЛУГИ", KUP_MENU).startswith("not_news:")


def test_value_check_drops_service_posts():
    cases = [
        ("ДОВІДНИК 2026. (оновлено 16 жовтня 2026)", "ДОВІДНИК 2026.\nКорисні контакти\nГаряча лінія\nСоціальні виплати\nЖитло"),
        ("Переохолодження організму: як розпізнати небезпеку та правильно допомогти?",
         "Переохолодження організму: як розпізнати небезпеку та правильно допомогти?\nЩо таке переохолодження? "
         "Це небезпечний стан.\nОсновні ознаки:\nСильне тремтіння.\nПеремістіть постраждалого в тепле місце."),
        ("Графік роботи ЦНАП", "Графік роботи ЦНАП:\nпонеділок – п'ятниця 08:00–17:00\nсубота 09:00–13:00\nнеділя – вихідний"),
    ]
    for title, text in cases:
        assert primary_skip_reason(title, text) != "", title


def test_value_check_keeps_events_and_ops_summaries():
    keep = [
        ("Оперативна інформація по Куп’янському району станом на 10:00 10 грудня 2026 року",
         "Оперативна інформація по Куп’янському району станом на 10:00 10 грудня 2026 року\n"
         "Куп'янськ\nВовчанськ\nДворічна\nПротягом доби ворог завдав 12 ударів, пошкоджено 3 будинки."),
        ("Відсутня напруга у високовольтній мережі по всій території Балаклійської громади!",
         "Відсутня напруга у високовольтній мережі по всій території Балаклійської громади!\n"
         "Інформацію щодо будь-яких змін повідомимо окремо!\nБалаклійська міська військова адміністрація\n"
         "Telegram Facebook Instagram Website"),
        ("УВАГА! НА ХАРКІВЩИНІ ЗАСТОСОВАНО ГРАФІКИ АВАРІЙНИХ ВІДКЛЮЧЕНЬ ЕЛЕКТРОЕНЕРГІЇ!",
         "УВАГА! НА ХАРКІВЩИНІ ЗАСТОСОВАНО ГРАФІКИ АВАРІЙНИХ ВІДКЛЮЧЕНЬ ЕЛЕКТРОЕНЕРГІЇ!\n"
         "Черга 1.1\nЧерга 2.2\nЧерга 3.1\nЧерга 4.2\nЧерга 5.1"),
    ]
    for title, text in keep:
        assert primary_skip_reason(title, text) == "", title


def test_output_freshness_rules():
    tz = ZoneInfo("Europe/Kiev")
    now = datetime(2026, 12, 10, 11, 15, tzinfo=timezone.utc)  # 13:15 Kyiv
    f = lambda p: output_freshness_reason(p, now, tz, max_age_minutes=180, same_calendar_day=True)
    assert f("2026-12-10 10:00:01") == ""
    assert f("2026-12-10 06:55:05") == "too_old"
    assert f("") == "no_date"
    assert f(None) == "no_date"
    assert f("garbage") == "no_date"
    # 00:30 Kyiv on Dec 11: a post from 23:30 Kyiv Dec 10 is < 3h old but not today.
    now2 = datetime(2026, 12, 10, 22, 30, tzinfo=timezone.utc)
    assert output_freshness_reason("2026-12-10 21:30:00", now2, tz, 180, True) == "not_today"
    assert output_freshness_reason("2026-12-10 06:55:05", now, tz, None, False) == ""


def test_primary_retention_config_has_strict_freshness():
    cfg = load_config(ROOT / "regions/kharkiv-primary/config.yaml")
    assert cfg["feed_retention"]["max_age_minutes"] == 180
    assert cfg["feed_retention"]["same_calendar_day"] is True


# ---------------------------------------------------------------------------
# Paraphrased duplicate across the media and the primary feed (Сад Шевченка, 10.12.2026)
# ---------------------------------------------------------------------------

import numpy as np

from newsfeed import semantic_dedup as sd

SQ_TITLE = "Сад Шевченка у Харкові прикрашають до Нового року (фото)"
SQ_TEXT = ("В саду Шевченка продовжують монтаж новорічних декорацій. Фахівці Центрального парку прикрашають "
           "головну ялинку саду, розміщують живі ялинки біля будиночків казкового містечка. Декоратори вже "
           "прикрасили дерева вздовж озер, нині оздоблюють альтанки. Цього року сад Шевченка буде прикрашений "
           "в дусі казки «Снігова королева».")
TG_TITLE = "Комунальники монтують новорічні декорації в саду ім. Шевченка"
TG_TEXT = ("Комунальники монтують новорічні декорації в саду ім. Шевченка. Зокрема, вони прикрашають головну ялинку "
           "саду та розміщують живі ялинки біля будинків казкового містечка. Крім того, декоратори вже прикрасили "
           "дерева вздовж озер і зараз оздоблюють альтанки.")
FILLER = [
    (f"Новина {i}", f"Окрема місцева новина номер {i} про дороги, школи, лікарні та транспорт у районі {i}. " * 4)
    for i in range(40)
]


def _pair(emb_cos: float, a=(TG_TITLE, TG_TEXT), b=(SQ_TITLE, SQ_TEXT), hours: float = 1.7):
    a_doc = sd.make_doc(1, a[0], a[1], "2026-12-10 11:30:47", "tg-cityrada")
    b_doc = sd.make_doc(2, b[0], b[1], f"2026-12-10 {int(9 + 49 / 60 + 0.5):02d}:49:00", "status-quo")
    b_doc.published_at = "2026-12-10 09:49:00" if hours == 1.7 else b_doc.published_at
    v = np.zeros(8, dtype="float32"); v[0] = 1.0
    w = np.zeros(8, dtype="float32"); w[0] = emb_cos; w[1] = (1 - emb_cos ** 2) ** 0.5
    a_doc.emb, b_doc.emb = v, w
    fill = [sd.make_doc(None, t, x, None) for t, x in FILLER]
    idf = sd.Idf(fill + [a_doc, b_doc])
    return a_doc, b_doc, idf


def test_abbreviation_does_not_hide_the_name():
    ents = sd.extract_entities(TG_TITLE, TG_TEXT)
    assert any(e.startswith("@шевч") for e in ents), ents
    assert any(e.startswith("@шевч") for e in sd.extract_entities(SQ_TITLE, SQ_TEXT))


def test_paraphrased_announcement_is_a_duplicate():
    a, b, idf = _pair(0.946)
    out = sd.score_pair(a, b, idf, sd.settings({}))
    assert out["duplicate"], out


def test_lead_rule_catches_close_paraphrase_without_entities():
    a, b, idf = _pair(0.935)
    s = sd.settings({})
    a.ents, b.ents = set(), set()           # even when no shared names are found
    out = sd.score_pair(a, b, idf, s)
    assert out["duplicate"] and out["rule"].startswith("lead"), out


def test_lead_rule_keeps_distinct_news_apart():
    s = sd.settings({})
    a, b, idf = _pair(0.935)
    a.ents, b.ents = set(), set()
    # Same embedding closeness but another story about the garden: different lead words
    other = ("У саду Шевченка відкрили нову дитячу ковзанку",
             "У саду Шевченка відкрили нову дитячу ковзанку. Вхід безкоштовний для дітей із багатодітних родин, "
             "працювати вона буде щодня з десятої до двадцятої години, прокат ковзанів коштує сто гривень.")
    c = sd.make_doc(3, other[0], other[1], "2026-12-10 10:00:00", "other")
    c.emb = b.emb
    assert not sd.score_pair(a, c, idf, s)["duplicate"]
    # Different explicit figures: two reports with different numbers are not merged
    x = sd.make_doc(4, "Рятувальники ліквідували пожежу в гімназії, постраждали 3 людини",
                    "Рятувальники ліквідували пожежу в гімназії у Дніпрі. Постраждали 3 людини, залучали 50 рятувальників.", "2026-12-10 10:00:00", "s1")
    y = sd.make_doc(5, "Рятувальники ліквідували пожежу в гімназії, постраждали 7 людей",
                    "Рятувальники ліквідували пожежу в гімназії у Дніпрі. Постраждали 7 людей, залучали 80 рятувальників.", "2026-12-10 10:30:00", "s2")
    x.emb = a.emb; y.emb = b.emb
    assert sd.lead_match(x, y, idf, s, 0.95, 0.9, 0.5) == ""
    # too far apart in time
    assert sd.lead_match(a, b, idf, s, 0.95, 0.9, 30.0) == ""


# ---------------------------------------------------------------------------
# Odesa primary-sources feed (times.od.ua)
# ---------------------------------------------------------------------------

def test_odesa_primary_config_and_peers(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/odesa-primary/config.yaml")
    cfg = load_config()
    feeds = cfg["feeds_enabled"]
    tg = [f for f in feeds if f["type"] == "telegram"]
    web = [f for f in feeds if f["type"] == "json_timeline"]
    assert len(feeds) >= 20 and len(tg) + len(web) == len(feeds)
    assert all(f["channel"] for f in tg)
    assert len({f["channel"].lower() for f in tg}) == len(tg)
    assert len({f["id"] for f in feeds}) == len(feeds)
    assert cfg["paths"]["database"].endswith("data/odesa-primary/state.db")
    assert cfg["max_age_minutes"] == 180 and cfg["allow_imageless"] is True
    assert cfg["feed_retention"]["max_age_minutes"] == 180 and cfg["feed_retention"]["same_calendar_day"] is True
    assert cfg["feed_retention"]["max_items"] == 30
    assert cfg["cross_dedup"]["peers"][0]["name"] == "odesa"
    assert cfg["cross_dedup"]["peers"][0]["file"] == "fp/odesa.json"
    assert cfg["cross_dedup"]["export_file"].endswith("odesa-primary/fingerprints.json")
    # every item names its official source
    assert all(f["name"].startswith("Telegram-канал") for f in tg)
    # Website sources of official bodies are attributed «Сайт …».
    assert all(f["name"].startswith("Сайт ") for f in web)
    # every item names its official source


def test_odesa_media_feed_points_back(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/odesa/config.yaml")
    cfg = load_config()
    assert cfg["cross_dedup"]["peers"][0]["name"] == "odesa-primary"
    assert cfg["cross_dedup"]["peers"][0]["file"] == "fp/odesa-primary.json"
    assert cfg["cross_dedup"]["export_file"].endswith("odesa-fingerprints.json")


def test_odesa_national_channels_pass_only_odesa_posts(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/odesa-primary/config.yaml")
    cfg = load_config()
    national = [f for f in cfg["feeds_enabled"] if f.get("channel") in ("dsns_telegram", "UA_National_Police", "SBUkr")]
    assert len(national) == 3 and all(f.get("require_text_re") for f in national)
    rx = national[0]["require_text_re"]
    body = "Текст " * 60
    for place in ("в Одесі", "Одещині", "в Ізмаїлі", "Білгород-Дністровському", "у Чорноморську", "Одеської області"):
        assert primary_skip_reason("Новина " + place, body, require_re=rx) != "off_region", place
    for other in ("у Миколаєві", "у Херсоні", "Чорноморського флоту росії", "у Запоріжжі", "у Тренінгу"):
        assert primary_skip_reason("Новина " + other, body, require_re=rx) == "off_region", other


def test_odesa_value_check_keeps_news_with_footer_links(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/odesa-primary/config.yaml")
    text = ("Одеса продовжує послідовно очищати міський простір від надмірної кількості рекламних конструкцій, "
            "щоб відкрити для мешканців і гостей міста його архітектуру та позбавити зайвого візуального шуму. "
            "Про те, як саме скорочують кількість білбордів, розповів заступник міського голови в інтерв’ю.\n"
            "Офіційні новини Одеси\nYouTube-канал Одеси\nОфіційний сайт Одеси")
    links = ["Офіційні новини Одеси", "YouTube-канал Одеси", "Офіційний сайт Одеси"]
    assert primary_skip_reason("Одеса очищає простір від реклами", text, link_texts=links) == ""
    stats = ("10,7 млн медичних послуг надали заклади охорони здоров’я Одещини за дев’ять місяців 2026 року\n"
             "За три квартали 2026 року НСЗУ сплатила медичним закладам області понад 8,47 млрд грн.\n"
             "Серцево-судинна допомога: 5 063 пацієнти отримали допомогу при інсульті, ще 1 901 — при інфаркті.\n"
             "Реабілітація: 6 388 пацієнтів пройшли стаціонарну реабілітацію, з них 587 дітей.")
    assert primary_skip_reason("10,7 млн медичних послуг надали заклади Одещини", stats) == ""


def test_odesa_events_are_not_dropped(monkeypatch):
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/odesa-primary/config.yaml")
    for title, text in [
        ("Ворог атакував Одесу, пошкоджено житлові будинки",
         "У ніч на 10 грудня ворог атакував Одесу ударними дронами. Пошкоджено два приватні житлові будинки, "
         "виникла пожежа, постраждалих немає. Рятувальники ліквідували загоряння."),
        ("Інфоксводоканал: відсутність водопостачання у Київському районі",
         "Через знеструмлення об'єктів без водопостачання залишається Київський район Одеси та частина Одеського району. "
         "Підвіз води організовано за адресами."),
        ("Поліція Одещини затримала підозрюваного у вбивстві",
         "Поліцейські Одещини затримали 34-річного чоловіка, якого підозрюють у вбивстві. Йому повідомили про підозру."),
    ]:
        assert primary_skip_reason(title, text) == "", title


def test_workflow_has_odesa_primary_job_before_odesa():
    import re as _re
    wf = (ROOT.parent / ".github/workflows/update-feed.yml").read_text(encoding="utf-8")
    assert "update-odesa-primary:" in wf and "NEWSFEED_CONFIG: regions/odesa-primary/config.yaml" in wf
    assert "FEED_DEST: odesa-primary/news_feed.xml" in wf and "FP_DEST: fp/odesa-primary.json" in wf
    assert "FP_DEST: fp/odesa.json" in wf
    assert _re.search(r"update-odesa:\n\s+needs: update-odesa-primary\n\s+if: \$\{\{ !cancelled\(\) \}\}", wf)
    assert "odesa-primary" in (ROOT.parent / ".github/workflows/pages.yml").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Forwarded posts: middle rule (10.12.2026)
# ---------------------------------------------------------------------------
from newsfeed import primary_filter as pf
from newsfeed.primary_filter import forward_skip_reason


def _fwd(monkeypatch, cfg):
    monkeypatch.setenv("NEWSFEED_CONFIG", cfg)
    import newsfeed.primary_filter as pf
    pf._PLACES_CACHE.clear()


def test_forward_rule_odesa_keeps_local_lists_and_drops_leadership_and_campaigns(monkeypatch):
    _fwd(monkeypatch, "regions/odesa-primary/config.yaml")
    tanker = ("22 листопада на період відсутності водопостачання автоцистерни з водою з 9:00 будуть розміщені "
              "за такими адресами:\nКиївський район:\nВул. Корольова, 9\nХаджибейський район:\nТираспольське шосе, 25")
    roads = ("До уваги водіїв!\nСьогодні, 8 грудня, дорожні роботи заплановані на таких вулицях:\n"
             "вул. Євгена Танцюри № 66, 70\nвул. Жоліо-Кюрі № 20, 22а, 24")
    assert forward_skip_reason("Автоцистерни з водою", tanker) == ""
    assert forward_skip_reason("До уваги водіїв!", roads) == ""
    assert forward_skip_reason("Провів селектор. Перше – це енергетика",
                               "Провів селектор. Перше – це енергетика. Проблеми в Харківській області.") == "forward:leadership"
    assert forward_skip_reason("Поспілкувалися з медіа разом із Прем’єр-міністром Фінляндії Петтері Орпо",
                               "Поспілкувалися з медіа разом із Прем’єр-міністром Фінляндії.") == "forward:leadership"
    assert forward_skip_reason("Що забереш собі цієї зими?", "Що забереш собі цієї зими? Тож подумай.") == "forward:no_region_signal"


def test_forward_rule_kharkiv_keeps_strikes_and_evacuation_drops_weather(monkeypatch):
    _fwd(monkeypatch, "regions/kharkiv-primary/config.yaml")
    assert forward_skip_reason(
        "Ворог завдав двох ударів по території Волохово-Ярського старостинського округу",
        "Ворог завдав двох ударів по території Волохово-Ярського старостинського округу. Попередньо без постраждалих.") == ""
    assert forward_skip_reason(
        "Триває евакуація жителів із населених пунктів Борівської громади",
        "Триває евакуація жителів із населених пунктів Борівської громади.") == ""
    for t in ("Прогноз погоди на день по місту Харків 8 грудня",
              "Прогноз погоди по Харківщині",
              "Попередження про небезпечні метеорологічні явища по Харківщині 9 грудня"):
        assert forward_skip_reason(t, t + " Хмарна погода. Сніг.") == "forward:weather", t
    assert forward_skip_reason("Провів селектор. Перше – це енергетика",
                               "Провів селектор. Внаслідок обстрілів є проблеми в Харківській області.") == "forward:leadership"


def test_forward_rule_applied_only_to_forwarded_posts(monkeypatch):
    _fwd(monkeypatch, "regions/kharkiv-primary/config.yaml")
    plain = "Що забереш собі цієї зими? Тож подумай, що тебе може врятувати в темні і холодні часи, та додавай це у своє життя."
    items = parse_page(_page(_msg(1, plain), _msg(2, plain, forwarded="")), FEED, {})
    assert items[0]["primary_skip"] != "forward:no_region_signal"
    assert items[1]["primary_skip"] == "forward:no_region_signal"


def test_kharkiv_region_place_list_filter(monkeypatch):
    # require_region_places (added for @UZprymisky, since removed from the feeds): national
    # bulletins pass only when they mention a Kharkiv place; "Київська область" is guarded.
    _fwd(monkeypatch, "regions/kharkiv-primary/config.yaml")
    body = "Текст " * 60
    kh = "Затримки приміських поїздів\nХарківська область\n6694 Берестин → Харків-Пас. затримка 1 год"
    kyiv = "Затримки приміських поїздів\nКиївська область\n7037 Київ-Пас. → Житомир затримка 24 хв"
    assert primary_skip_reason("Затримки", kh + body, require_region_places=True) != "off_region"
    assert primary_skip_reason("Затримки", kyiv + body, require_region_places=True) == "off_region"
    assert primary_skip_reason("Затримки", kyiv + body) != "off_region"


# Job-vacancy posts (11.12.2026): «„Газмережі“ шукають слюсарів (частина ІІ)», t.me/khgas_naftogaz/2177.
GAS_VACANCY_TITLE = "«Газмережі» шукають слюсарів (частина ІІ)"
GAS_VACANCY_TEXT = GAS_VACANCY_TITLE + "\n" + (
    "→ Запорізька філія – 067 616 94 09\nСлюсар з експлуатації та ремонту газового устаткування\n"
    "→ Київська філія\nБіла Церква – 096 967 82 45\nСлюсар з експлуатації та ремонту підземних газопроводів\n"
    "Бровари та Бориспіль – 067 865 92 92\nСлюсар з експлуатації та ремонту газового устаткування\n"
    "→ Харківська філія\nБогодухівська дільниця – 067 247 50 06\n"
    "Слюсар з експлуатації та ремонту газового устаткування 4-го розряду")


def test_vacancy_title_dropped():
    assert pf.vacancy_reason(GAS_VACANCY_TITLE, GAS_VACANCY_TEXT) == "not_news:recruiting"
    assert pf.value_skip_reason(GAS_VACANCY_TITLE, GAS_VACANCY_TEXT) == "not_news:recruiting"


def test_vacancy_list_in_body_dropped():
    text = ("Робота для вас\nВакансії підприємства:\nДільниця 1 – 067 111 22 33\n"
            "Дільниця 2 – 067 222 33 44\nДільниця 3 – 067 333 44 55\nНадсилайте резюме.")
    assert pf.vacancy_reason("Робота для вас", text) == "not_news:recruiting"


@pytest.mark.parametrize("title", [
    "Ми розшукали водія, який збив пішохода та втік з місця ДТП",
    "Поліцейські розшукують зниклого чоловіка у Куп'янську",
    "У Харкові шукають родичів літньої жінки, яка загубилася",
])
def test_search_for_people_is_not_a_vacancy(title):
    assert pf.vacancy_reason(title, title + "\nПоліція встановлює обставини.") == ""
