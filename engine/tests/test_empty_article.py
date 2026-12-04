"""Shell pages with only site chrome (no real text, no real photos) stay out of the feed."""
from __future__ import annotations

import inspect
import json

import pytest
from bs4 import BeautifulSoup

from newsfeed import main as newsfeed_main
from newsfeed.config import load_config

from newsfeed.empty_article import (
    EMPTY_ARTICLE_STATUS,
    empty_article_reason,
    is_in_chrome_container,
    is_real_article_photo,
    real_article_text,
    shared_template_image_keys,
    strip_template_from_html,
)
from newsfeed.extract import _collect_images, _pick_body, _strip_junk, extract_article
from newsfeed.sites import profile_for
from newsfeed.store import (
    EXTRACT_REV_CHROME_BODY,
    apply_empty_article_rescan,
    chrome_body_refresh_pending,
    connect,
    feed_candidates,
    insert_article,
)
from newsfeed.main import backfill_chrome_body_images


INFOCITY = "https://infocity.kharkiv.ua/obshchestvo/u-kharkovi-do-dnia-zsu-provely-turnir-z-boksu-foto/"
OG = "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/photo_2026-12-03_15-05-46.jpg"
VLCSNAP = "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/vlcsnap-2026-12-02-17h04m39s572-350x200.png"
GORSOVET = "https://infocity.kharkiv.ua/wp-content/uploads/2021/04/gorsovet.jpg"
BANNER = "https://infocity.kharkiv.ua/wp-content/uploads/2023/12/231225111901.png"
WHATSAPP = "https://infocity.kharkiv.ua/wp-content/uploads/2025/12/whatsapp-image-2025-12-18-at-14.38.25-683x300.jpeg"
BANNER2 = "https://infocity.kharkiv.ua/wp-content/uploads/2023/12/231225112223.png"
RECRUIT = "https://infocity.kharkiv.ua/wp-content/uploads/2024/08/hrafika-rekrutinh-414x300.jpg"
MISSING = "https://infocity.kharkiv.ua/wp-content/uploads/2024/09/rozshuk-bezvisti-1-198x300.png"
BODY_PHOTO = "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/ring-1200x800.jpg"
BODY_PHOTO_B = "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/winners-1200x800.jpg"
LIFT_URL = "https://infocity.kharkiv.ua/obshchestvo/za-tyzhden-u-kharkovi-zastriahly-u-liftakh-ponad-1-4-tysiachi-liudej-foto/"
LIFT_LEAD = "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/94600932-fb43-4cf7-b1ed-30653d7ecbef.jpg"
LIFT_GALLERY = [
    "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/59d89a87-af32-459a-a69e-6d828a945c70.jpg",
    "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/88b4c1fa-dcd6-41d1-bee6-79f9ef0db76a.jpg",
    "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/b2fbc9d4-16d6-41d1-b297-8d30749c0458.jpg",
    "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/c856fbc9-9019-482f-bb2b-d6a25128af1e.jpg",
    "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/cc2fde9a-a19c-47a7-8229-e4a3c9102015.jpg",
    "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/d4168d88-6741-4b97-9a80-62250a444475.jpg",
]
LIFT_LEDE = (
    "У Харкові протягом тижня зафіксували понад 1,4 тисячі випадків застрягання "
    "пасажирів у ліфтах, які виникали через аварійні відключення світла. "
    "КСП «Харківміськліфт» закликає харків’ян обмежити користування ліфтами."
)

CHROME_IMGS = [VLCSNAP, GORSOVET, BANNER, WHATSAPP, BANNER2, RECRUIT, MISSING]


def _infocity_page(*, body_html: str = "", include_og: bool = True) -> str:
    """Layout close to the live Infocity article template (empty <main> + sidebar widgets)."""
    og = f'<meta property="og:image" content="{OG}">' if include_og else ""
    og += (
        '<meta property="og:image:width" content="1200">'
        '<meta property="og:image:height" content="800">'
        if include_og
        else ""
    )
    return f"""
    <html><head>
      <title>У Харкові пройшов турнір з боксу серед ветеранів (фото)</title>
      <meta property="og:title" content="У Харкові до Дня ЗСУ провели турнір з боксу (фото)">
      {og}
    </head><body class="post-template-default single single-post wp-custom-logo">
    <div class="top-menu"><a class="custom-logo-link navbar-brand">
      <img src="https://infocity.kharkiv.ua/wp-content/uploads/2025/08/cropped-knp_1___.jpg" width="300" height="97" alt="Інфосіті">
    </a></div>
    <main class="container mt-5">
      <div class="row">
        <div id="content">
          <article class="post type-post" id="post_1">
            <header class="mb-4">
              <div class="breadcrumbs">/ Суспільство / У Харкові до Дня ЗСУ провели турнір з боксу (фото)</div>
              <h1>У Харкові до Дня ЗСУ провели турнір з боксу (фото)</h1>
              <div class="header-meta">03.12.2026 15:15 Автор: Тетяна Адамович</div>
            </header>
            <main><div class="inside">{body_html}</div></main>
            <footer class="metas"><p>Категорія: Суспільство</p><p>Теги: бокс, ветерани</p></footer>
          </article>
        </div>
        <div class="sidebar col-md-4">
          <div class="top-sidebar"><span class="img_wrap">
            <p>ТВ-проєкти Архів випусків</p>
            <img src="{VLCSNAP}">
          </span></div>
          <p class="h4">Газета “ІнфоСіті”</p>Архів випусків
          <section class="media_image-6 widget_media_image"><img src="{GORSOVET}" width="230" height="96"></section>
          <section class="media_image-7 widget_media_image"><img src="{BANNER}" width="730" height="125"></section>
          <section class="media_image-10 widget_media_image"><img src="{WHATSAPP}" width="683" height="300"></section>
          <section class="media_image-9 widget_media_image"><img src="{BANNER2}" width="886" height="131"></section>
          <section class="media_image-11 widget_media_image"><img src="{RECRUIT}" width="414" height="300"></section>
          <section class="media_image-12 widget_media_image"><img src="{MISSING}" width="198" height="300"></section>
        </div>
      </div>
    </main>
    </body></html>
    """


class _Resp:
    def __init__(self, html: str, url: str):
        self.status_code = 200
        self.url = url
        self.text = html
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"


class _Sess:
    def __init__(self, html: str, url: str):
        self._resp = _Resp(html, url)

    def get(self, url, timeout=None, allow_redirects=None):
        return self._resp


def _row(conn, **fields):
    base = {
        "source_url": fields.get("source_url") or fields.get("canonical_url") or "https://example.com/a",
        "canonical_url": fields.get("canonical_url") or "https://example.com/a",
        "guid": fields.get("guid") or fields.get("canonical_url") or "https://example.com/a",
        "title": fields.get("title") or "t",
        "title_norm": "t",
        "title_hash": fields.get("title_hash") or "h",
        "url_hash": fields.get("url_hash") or fields.get("canonical_url") or "u",
        "publisher": "Інфосіті",
        "published_at": "2026-12-03 13:15:00",
        "fetched_at": "2026-12-03 13:20:00",
        "extraction_status": fields.get("extraction_status") or "ok",
        "lead_image": fields.get("lead_image") or "",
        "images_json": fields.get("images_json") or "[]",
        "content_html": fields.get("content_html") or "",
        "content_text": fields.get("content_text") or "",
        "content_len": fields.get("content_len") or 0,
        "skip_reason": "",
    }
    base.update({k: v for k, v in fields.items() if k in base or k in fields})
    return insert_article(conn, base)


def test_sidebar_and_widget_images_are_chrome_containers():
    soup = BeautifulSoup(_infocity_page(), "lxml")
    sidebar_img = soup.select_one(".sidebar img")
    widget_img = soup.select_one("section.widget_media_image img")
    logo = soup.select_one(".custom-logo-link img")
    assert is_in_chrome_container(sidebar_img)
    assert is_in_chrome_container(widget_img)
    assert is_in_chrome_container(logo)
    inside = BeautifulSoup(
        _infocity_page(body_html=f'<p>Текст</p><img src="{BODY_PHOTO}" width="1200" height="800">'),
        "lxml",
    )
    body_img = inside.select_one("article .inside img")
    assert body_img is not None
    assert not is_in_chrome_container(body_img)


def test_collect_images_skips_sidebar_widgets():
    url = INFOCITY
    html = _infocity_page(body_html=(
        f'<p>На ринг вийшли захисники України з Харкова, Дніпра та Запоріжжя. '
        f'Загалом відбулося 15 двобоїв між ветеранами.</p>'
        f'<img src="{BODY_PHOTO}" width="1200" height="800">'
    ))
    soup = BeautifulSoup(html, "lxml")
    profile = profile_for(url)
    body = _pick_body(soup, profile)
    assert body is not None
    _strip_junk(body, profile.get("remove") or [])
    images = _collect_images(body, url)
    assert images == [BODY_PHOTO]
    for src in CHROME_IMGS:
        assert src not in images


def test_banner_and_widget_thumbs_are_not_article_photos():
    # Path has no size token, so the width/height must be passed in.
    assert not is_real_article_photo(BANNER, width=730, height=125)
    assert not is_real_article_photo(VLCSNAP)  # 350x200 in the path
    assert not is_real_article_photo(MISSING)  # 198x300 in the path
    assert is_real_article_photo(OG)
    assert is_real_article_photo(BODY_PHOTO)


def test_chrome_archive_lines_are_not_article_text():
    text = "ТВ-проєкти Архів випусків Газета “ІнфоСіті” Архів випусків"
    # Flattened trafilatura leftover has the phrase even without newlines.
    assert real_article_text(
        "ТВ-проєкти Архів випусків\nГазета “ІнфоСіті”\nАрхів випусків",
        title="У Харкові до Дня ЗСУ провели турнір з боксу (фото)",
    ) == ""
    html = (
        f"<p><img src='{OG}'></p><p>ТВ-проєкти Архів випусків</p>"
        f"<img src='{VLCSNAP}'><p>Газета “ІнфоСіті”</p>Архів випусків"
        f"<img src='{GORSOVET}'>"
    )
    reason = empty_article_reason({
        "title": "У Харкові до Дня ЗСУ провели турнір з боксу (фото)",
        "content_html": html,
        "content_text": "ТВ-проєкти Архів випусків Газета “ІнфоСіті” Архів випусків",
        "lead_image": OG,
        "images": [OG, *CHROME_IMGS],
        "canonical_url": INFOCITY,
    })
    assert reason.startswith("empty_article:"), reason
    assert "chrome" in reason


def test_extract_drops_empty_infocity_shell_and_keeps_chrome_out():
    html = _infocity_page()
    item = extract_article(
        INFOCITY, _Sess(html, INFOCITY), timeout=10, min_text_chars=250,
        fallback_title="У Харкові до Дня ЗСУ провели турнір з боксу (фото)",
    )
    assert item["extraction_status"] == EMPTY_ARTICLE_STATUS
    assert (item.get("skip_reason") or "").startswith("empty_article:")
    content = item.get("content_html") or ""
    for src in CHROME_IMGS:
        assert src not in content
        assert src not in (item.get("images") or [])
        assert src not in (item.get("body_images") or [])


def test_extract_keeps_real_infocity_article_and_drops_sidebar():
    lede = (
        "На ринг вийшли захисники України з Харкова, Дніпра, Запоріжжя, "
        "Краматорська, Полтави, Києва та інших міст. Загалом відбулося 15 двобоїв "
        "між військовослужбовцями та ветеранами війни до Дня Збройних Сил України."
    )
    html = _infocity_page(body_html=f"<p>{lede}</p><img src='{BODY_PHOTO}' width='1200' height='800'>")
    item = extract_article(
        INFOCITY, _Sess(html, INFOCITY), timeout=10, min_text_chars=80,
        fallback_title="У Харкові до Дня ЗСУ провели турнір з боксу (фото)",
    )
    assert item["extraction_status"] in {"ok", "partial"}
    assert "15 двобоїв" in (item.get("content_text") or "")
    assert BODY_PHOTO in (item.get("images") or []) or BODY_PHOTO in (item.get("content_html") or "")
    for src in CHROME_IMGS:
        assert src not in (item.get("content_html") or "")
        assert src not in (item.get("images") or [])




def _lift_body_html() -> str:
    """Markup from the 2026-12-04 Infocity lift story: lead figure + wp-block-gallery."""
    lead = (
        f'<figure class="wp-block-image size-large">'
        f'<img alt="За тиждень у ліфтах" class="wp-image-614068" width="1110" height="763" '
        f'src="{LIFT_LEAD}" srcset="{LIFT_LEAD} 1200w"></figure>'
    )
    figures = "".join(
        f'<figure class="wp-block-image size-large">'
        f'<img alt="" class="wp-image-614069" width="768" height="1024" '
        f'src="{src}" srcset="{src} 960w"></figure>'
        for src in LIFT_GALLERY
    )
    return (
        f"{lead}<p>{LIFT_LEDE}</p>"
        f'<figure class="wp-block-gallery has-nested-images columns-2 is-cropped">'
        f"{figures}</figure>"
        f"<p><strong>ОСТАННІ НОВИНИ</strong></p>"
        f'<ul class="wp-block-latest-posts"><li>Інша новина</li></ul>'
    )


def test_wp_custom_logo_on_body_does_not_hide_infocity_gallery():
    """Live Infocity pages set wp-custom-logo on <body>; that is not article chrome."""
    html = _infocity_page(body_html=_lift_body_html())
    soup = BeautifulSoup(html, "lxml")
    assert "wp-custom-logo" in (soup.body.get("class") or [])
    lead_img = soup.select_one("article .inside > figure.wp-block-image img")
    gal_img = soup.select_one("article main figure.wp-block-gallery img")
    logo = soup.select_one(".custom-logo-link img")
    sidebar_img = soup.select_one(".sidebar img")
    assert lead_img is not None and gal_img is not None
    assert not is_in_chrome_container(lead_img)
    assert not is_in_chrome_container(gal_img)
    assert is_in_chrome_container(logo)
    assert is_in_chrome_container(sidebar_img)

    item = extract_article(
        LIFT_URL, _Sess(html, LIFT_URL), timeout=10, min_text_chars=80,
        fallback_title="За тиждень у Харкові застрягли у ліфтах понад 1,4 тисячі людей (фото)",
    )
    assert item["extraction_status"] in {"ok", "partial"}
    images = item.get("images") or []
    content = item.get("content_html") or ""
    assert LIFT_LEAD in images or LIFT_LEAD in content
    for src in LIFT_GALLERY:
        assert src in images or src in content, src
    for src in CHROME_IMGS:
        assert src not in images
        assert src not in content
    # All seven article photos, none of the sidebar widgets.
    found = [src for src in [LIFT_LEAD, *LIFT_GALLERY] if src in images or src in content]
    assert len(found) == 7


def test_chrome_body_refresh_restores_gallery_on_stored_item(tmp_path):
    conn = connect(tmp_path / "s.db")
    _row(
        conn,
        canonical_url=LIFT_URL,
        source_url=LIFT_URL,
        guid=LIFT_URL,
        url_hash="lift",
        title="За тиждень у Харкові застрягли у ліфтах понад 1,4 тисячі людей (фото)",
        lead_image=LIFT_LEAD,
        images_json=json.dumps([LIFT_LEAD]),
        content_html=f"<p><img src='{LIFT_LEAD}'></p><p>{LIFT_LEDE}</p>",
        content_text=LIFT_LEDE,
        content_len=len(LIFT_LEDE),
        extraction_status="ok",
        fetched_at="2026-12-04 08:53:20",
        published_at="2026-12-04 08:52:00",
    )
    row = conn.execute("SELECT id, extract_rev FROM articles WHERE url_hash='lift'").fetchone()
    pending = chrome_body_refresh_pending(conn, [int(row["id"])])
    assert len(pending) == 1
    html = _infocity_page(body_html=_lift_body_html())
    extract_cfg = {
        "user_agent": "NewsFeedTest/1.0",
        "accept_language": "uk",
        "timeout_seconds": 10,
        "min_text_chars": 80,
        "concurrency": 1,
    }
    # Extract hits the network via session.get; point it at our fixture.
    class _CfgSess(_Sess):
        pass
    # Patch extract_article's session by running backfill with a monkeypatched _session.
    import newsfeed.main as newsfeed_main

    def _fake_session(*args, **kwargs):
        return _Sess(html, LIFT_URL)

    orig = newsfeed_main._session
    newsfeed_main._session = _fake_session
    try:
        n = backfill_chrome_body_images(conn, [dict(conn.execute("SELECT * FROM articles WHERE url_hash='lift'").fetchone())], extract_cfg)
    finally:
        newsfeed_main._session = orig
    assert n == 1
    stored = conn.execute(
        "SELECT images_json, content_html, extract_rev, extraction_status FROM articles WHERE url_hash='lift'"
    ).fetchone()
    assert stored["extract_rev"] == EXTRACT_REV_CHROME_BODY
    assert stored["extraction_status"] == "ok"
    images = json.loads(stored["images_json"] or "[]")
    content = stored["content_html"] or ""
    for src in LIFT_GALLERY:
        assert src in images or src in content, src
    pending_after = chrome_body_refresh_pending(conn, [int(row["id"])])
    assert pending_after == []
    conn.close()


def test_photo_report_with_little_text_is_kept():
    html = (
        f"<p>Фото з турніру.</p>"
        f"<img src='{BODY_PHOTO}' width='1200' height='800'>"
        f"<img src='{BODY_PHOTO_B}' width='1200' height='800'>"
    )
    reason = empty_article_reason({
        "title": "Турнір з боксу (фото)",
        "content_html": html,
        "content_text": "Фото з турніру.",
        "body_images": [BODY_PHOTO, BODY_PHOTO_B],
        "images": [BODY_PHOTO, BODY_PHOTO_B],
        "canonical_url": INFOCITY,
    })
    assert reason == ""


def test_rescan_drops_stored_infocity_chrome_dump(tmp_path):
    conn = connect(tmp_path / "s.db")
    dump = (
        f"<p><img src='{OG}'></p><p>ТВ-проєкти Архів випусків</p>"
        f"<img src='{VLCSNAP}'><p class='h4'>Газета “ІнфоСіті”</p>Архів випусків"
        f"<img src='{GORSOVET}'><img src='{BANNER}'><img src='{WHATSAPP}'>"
        f"<img src='{BANNER2}'><img src='{RECRUIT}'><img src='{MISSING}'>"
    )
    _row(
        conn,
        canonical_url=INFOCITY,
        source_url=INFOCITY,
        guid=INFOCITY,
        url_hash="box",
        title="У Харкові до Дня ЗСУ провели турнір з боксу (фото)",
        lead_image=OG,
        images_json=json.dumps([OG, *CHROME_IMGS]),
        content_html=dump,
        content_text="ТВ-проєкти Архів випусків Газета “ІнфоСіті” Архів випусків",
        content_len=80,
        extraction_status="ok",
    )
    # A real story from the same outlet, so shared widget keys can be detected too.
    real_body = (
        "У Харкові відновили ще одну ділянку тепломережі після нічного обстрілу. "
        "Комунальники працювали всю ніч, і до ранку опалення повернули в 12 будинків району."
    )
    _row(
        conn,
        canonical_url="https://infocity.kharkiv.ua/obshchestvo/teplo/",
        source_url="https://infocity.kharkiv.ua/obshchestvo/teplo/",
        guid="https://infocity.kharkiv.ua/obshchestvo/teplo/",
        url_hash="heat",
        title_hash="heat-h",
        title="У Харкові відновили тепломережу після обстрілу",
        lead_image="https://infocity.kharkiv.ua/wp-content/uploads/2026/12/teplo-1200.jpg",
        images_json=json.dumps([
            "https://infocity.kharkiv.ua/wp-content/uploads/2026/12/teplo-1200.jpg",
            *CHROME_IMGS,
        ]),
        content_html=(
            f"<p>{real_body}</p>"
            f"<img src='https://infocity.kharkiv.ua/wp-content/uploads/2026/12/teplo-1200.jpg'>"
            f"<p>Архів випусків</p><img src='{GORSOVET}'><img src='{BANNER}'>"
        ),
        content_text=real_body + " Архів випусків",
        content_len=len(real_body),
        extraction_status="ok",
    )
    removed = apply_empty_article_rescan(conn)
    assert removed == 1
    boxing = conn.execute(
        "SELECT extraction_status, skip_reason, content_html, images_json FROM articles WHERE url_hash='box'"
    ).fetchone()
    assert boxing["extraction_status"] == EMPTY_ARTICLE_STATUS
    assert (boxing["skip_reason"] or "").startswith("empty_article:")
    for src in CHROME_IMGS:
        assert src not in (boxing["content_html"] or "")
    kept = conn.execute(
        "SELECT extraction_status, content_html, images_json FROM articles WHERE url_hash='heat'"
    ).fetchone()
    assert kept["extraction_status"] == "ok"
    assert "тепломережі" in (kept["content_html"] or "")
    # Widget banners should be gone from the kept story too when they were shared.
    assert GORSOVET not in (kept["content_html"] or "")
    assert BANNER not in (kept["content_html"] or "")
    titles = {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)}
    assert "У Харкові до Дня ЗСУ провели турнір з боксу (фото)" not in titles
    assert "У Харкові відновили тепломережу після обстрілу" in titles
    conn.close()


def test_strip_template_removes_widget_images_and_archive_lines():
    html = (
        f"<p><img src='{BODY_PHOTO}'></p><p>На ринг вийшли захисники України.</p>"
        f"<p>Архів випусків</p><img src='{GORSOVET}'>"
    )
    out = strip_template_from_html(
        html, INFOCITY, shared_keys={"infocity.kharkiv.ua/wp-content/uploads/2021/04/gorsovet.jpg"}
    )
    assert BODY_PHOTO in out
    assert "На ринг вийшли" in out
    assert GORSOVET not in out
    assert "Архів випусків" not in out


def test_shared_template_keys_need_three_stories():
    items = []
    for i, slug in enumerate(("a", "b", "c")):
        items.append({
            "canonical_url": f"https://infocity.kharkiv.ua/obshchestvo/{slug}/",
            "images": [f"https://infocity.kharkiv.ua/wp-content/uploads/2026/12/unique-{slug}.jpg", GORSOVET],
            "content_html": f"<img src='{GORSOVET}'>",
        })
    keys = shared_template_image_keys(items, min_count=3)
    assert "infocity.kharkiv.ua/wp-content/uploads/2021/04/gorsovet.jpg" in keys
    assert all("unique-" not in k for k in keys)


# --- All four region jobs share this rule ---------------------------------



REGION_CONFIGS = (
    "config.yaml",  # Kharkiv (default job `update`)
    "regions/odesa/config.yaml",
    "regions/dnipro/config.yaml",
    "regions/lviv/config.yaml",
)


def test_update_loop_always_rescans_and_skips_empty_articles():
    """Kharkiv / Odesa / Dnipro / Lviv all run `python -m newsfeed`.

    The empty-shell rule must not be behind a region flag or include_failed.
    """
    source = inspect.getsource(newsfeed_main.main)
    assert "apply_empty_article_rescan" in source
    assert "backfill_chrome_body_images" in source
    assert "empty_article_reason" in source
    # Not optional per region / per config key.
    assert "if cfg.get(\"empty_article\")" not in source
    assert "if extract_cfg.get(\"empty_article\")" not in source


@pytest.mark.parametrize("config_rel", REGION_CONFIGS)
def test_include_failed_does_not_let_empty_article_into_any_region_feed(
    monkeypatch, tmp_path, config_rel,
):
    monkeypatch.setenv("NEWSFEED_CONFIG", config_rel)
    cfg = load_config()
    # All four configs currently keep failed-but-imaged items; the shell
    # status must still be excluded (this is the only plausible bypass).
    assert cfg["extraction"]["include_failed"] is True
    conn = connect(tmp_path / "s.db")
    _row(
        conn,
        canonical_url="https://example.com/shell",
        source_url="https://example.com/shell",
        guid="https://example.com/shell",
        url_hash="shell",
        title_hash="shell-h",
        title="Shell page with only a card",
        lead_image=OG,
        images_json=json.dumps([OG]),
        content_html=f"<p><img src='{OG}'></p>",
        extraction_status=EMPTY_ARTICLE_STATUS,
        skip_reason="empty_article:text=0;photos=0",
    )
    _row(
        conn,
        canonical_url="https://example.com/real",
        source_url="https://example.com/real",
        guid="https://example.com/real",
        url_hash="real",
        title_hash="real-h",
        title="A real story with a photo and a lede",
        lead_image=BODY_PHOTO,
        images_json=json.dumps([BODY_PHOTO]),
        content_html=f"<p>На ринг вийшли захисники України з Харкова і Дніпра. Загалом відбулося 15 двобоїв.</p><img src='{BODY_PHOTO}'>",
        content_text="На ринг вийшли захисники України з Харкова і Дніпра. Загалом відбулося 15 двобоїв.",
        content_len=120,
        extraction_status="ok",
    )
    titles = {r["title"] for r in feed_candidates(conn, 3650, 50, include_failed=True)}
    assert "Shell page with only a card" not in titles
    assert "A real story with a photo and a lede" in titles
    conn.close()
