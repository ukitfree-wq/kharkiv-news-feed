"""Extractor profiles and helpers for the four new Kharkiv sources."""

from bs4 import BeautifulSoup

from newsfeed.extract import (
    _abs,
    _attr_str,
    _collect_images,
    _drop_text_blocks,
    _lead_images,
    _pick_body,
    _profile_image_ok,
    _strip_boilerplate,
    _strip_junk,
    _truncate_at,
    image_url,
    serialize_body,
)
from newsfeed.sites import item_url_allowed, profile_for


def _extract(html: str, url: str) -> tuple[str, list[str], str]:
    soup = BeautifulSoup(html, "lxml")
    profile = profile_for(url)
    body = _pick_body(soup, profile)
    assert body is not None, f"no body for {url}"
    _strip_junk(body, profile.get("remove") or [])
    if profile.get("link_image_selector"):
        for a in body.select(profile["link_image_selector"]):
            href = _abs(_attr_str(a.get("href")), url)
            img = a.find("img")
            if img is not None and href:
                img.attrs = {"src": href, "alt": img.get("alt") or ""}
    _truncate_at(body, profile.get("truncate_at_re"))
    _drop_text_blocks(body, profile.get("drop_text_re"))
    _strip_boilerplate(body)
    if profile.get("skip_image_re"):
        for img in list(body.find_all("img")):
            src = image_url(img, url)
            if not _profile_image_ok(src, profile):
                img.decompose()
    lead = _lead_images(soup, profile, url)
    images = list(lead)
    for src in _collect_images(body, url):
        if src not in images:
            images.append(src)
    html_out = serialize_body(body, url)
    text = BeautifulSoup(html_out, "lxml").get_text(" ", strip=True)
    return html_out, images, text


def test_image_url_prefers_lazy_data_src():
    soup = BeautifulSoup(
        '<img class="penci-lazy" src="data:image/svg+xml,%3Csvg/%3E" '
        'data-src="https://atn.ua/assets/uploads/pic-1170x781.jpg">',
        "lxml",
    )
    assert image_url(soup.img, "https://atn.ua/x") == "https://atn.ua/assets/uploads/pic-1170x781.jpg"


def test_image_url_prefers_largest_suspilne_width():
    soup = BeautifulSoup(
        '<img src="https://cdn4.suspilne.media/images/resize/400x1.5/a.jpg" '
        'data-530-src="https://cdn4.suspilne.media/images/resize/530x1.5/a.jpg" '
        'data-1040-src="https://cdn4.suspilne.media/images/resize/1040x1.5/a.jpg">',
        "lxml",
    )
    assert image_url(soup.img, "https://suspilne.media/x") == (
        "https://cdn4.suspilne.media/images/resize/1040x1.5/a.jpg"
    )


def test_objectiv_strips_subscribe_and_read_also():
    html = """
    <html><body>
      <div class="l-slider"><img class="b-slider__img" src="https://www.objectiv.tv/wp-content/uploads/lead.webp" width="1536" height="1026"></div>
      <div class="b-google-news">Підпишіться на нас в Google</div>
      <div class="b-single__content b-text">
        <p>У ГУ ДСНС України в Харківській області повідомили, що виникли три пожежі.</p>
        <p><img class="size-large" src="https://www.objectiv.tv/wp-content/uploads/2026/11/fire.webp" width="1024" height="684"></p>
        <h3>Читайте також: РФ вдарила по багатоповерхівці у Харкові</h3>
      </div>
    </body></html>
    """
    out, images, text = _extract(html, "https://www.objectiv.tv/uk/objectively/2026/11/27/x/")
    assert "три пожежі" in text
    assert "Підпишіться" not in text
    assert "Читайте також" not in out
    assert images[0].endswith("/lead.webp")
    assert any(u.endswith("/fire.webp") for u in images)
    assert profile_for("https://www.objectiv.tv/uk/x/").get("name") == "Обʼєктив"


def test_nakypilo_keeps_gallery_skips_related():
    html = """
    <html><body>
      <div class="cs-entry__metabar">Total 0 Shares 0 0 0</div>
      <div class="entry-content">
        <p class="wp-block-paragraph">Щонайменше пʼятеро жінок та один чоловік отримали гостру реакцію на стрес через російський обстріл Ізюма, повідомляє Харківська обласна прокуратура.</p>
        <div class="ngallery">
          <img class="wp-image-1" src="https://nakypilo.ua/wp-content/uploads/2026/11/a-1024.jpg" width="1024" height="700">
          <img class="wp-image-2" src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10'%3E%3C/svg%3E">
          <img class="wp-image-2" src="https://nakypilo.ua/wp-content/uploads/2026/11/b-1024.jpg" width="1024" height="700">
        </div>
      </div>
      <div class="cs-entry__post-related"><p>Інша новина про Харків</p><img src="https://nakypilo.ua/wp-content/uploads/related.jpg"></div>
    </body></html>
    """
    out, images, text = _extract(html, "https://nakypilo.ua/novyny/x/")
    assert "пʼятеро жінок" in text
    assert "Інша новина" not in text
    assert "Total 0 Shares" not in text
    assert "https://nakypilo.ua/wp-content/uploads/2026/11/a-1024.jpg" in images
    assert "https://nakypilo.ua/wp-content/uploads/2026/11/b-1024.jpg" in images
    assert all("related.jpg" not in u for u in images)


def test_atn_lazy_lead_and_telegram_subscribe():
    html = """
    <html><body>
      <div class="post-image">
        <img class="pc-singlep-img penci-lazy" width="1170" height="781"
             src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10'%3E%3C/svg%3E"
             data-src="https://atn.ua/assets/uploads/lead-1170x781.jpg">
      </div>
      <div class="entry-content">
        <p>Російські війська атакували Харків та чотири райони області.</p>
        <figure class="wp-block-gallery">
          <img class="penci-lazy" src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10'%3E%3C/svg%3E"
               data-src="https://atn.ua/assets/uploads/gallery.jpg">
        </figure>
        <p>Підписуйтесь на Telegram-канал “Новини АТН”</p>
        <div class="penci-ilrltpost-beaf">Вам може бути цікаво Кількість загиблих у Вовчанську зросла</div>
      </div>
    </body></html>
    """
    out, images, text = _extract(html, "https://atn.ua/kharkiv/x-1/")
    assert "чотири райони області" in text
    assert "Підписуйтесь" not in text
    assert "Вам може бути цікаво" not in text
    assert images[0] == "https://atn.ua/assets/uploads/lead-1170x781.jpg"
    assert "https://atn.ua/assets/uploads/gallery.jpg" in images


def test_suspilne_lead_and_other_region_urls():
    html = """
    <html><body>
      <div class="l-c-md">
        <img class="c-article-image" src="https://cdn4.suspilne.media/images/resize/400x1.78/lead.jpg"
             srcset="https://cdn4.suspilne.media/images/resize/530x1.78/lead.jpg 530w, https://cdn4.suspilne.media/images/resize/1040x1.78/lead.jpg 1040w">
      </div>
      <article class="post-body">
        <div class="c-article-content">
          <p>Вранці 27 листопада росіяни завдали ударів по Шевченківському району Харкова.</p>
          <div class="article-image">
            <img class="js-lazy-loading-img article-image__picture"
                 src="https://cdn4.suspilne.media/images/resize/400x1.5/body.jpg"
                 data-530-src="https://cdn4.suspilne.media/images/resize/530x1.5/body.jpg"
                 data-1040-src="https://cdn4.suspilne.media/images/resize/1040x1.5/body.jpg">
          </div>
          <a class="c-google-preferred-source-inline">Рекомендоване джерело Google</a>
        </div>
      </article>
    </body></html>
    """
    out, images, text = _extract(html, "https://suspilne.media/kharkiv/1458107-x/")
    assert "Шевченківському району Харкова" in text
    assert "Рекомендоване джерело" not in text
    assert images[0].endswith("/1040x1.78/lead.jpg")
    assert "https://cdn4.suspilne.media/images/resize/1040x1.5/body.jpg" in images

    prof = profile_for("https://suspilne.media/kharkiv/1/")
    assert item_url_allowed("https://suspilne.media/kharkiv/1458107-x/", prof)
    assert item_url_allowed("https://suspilne.media/1458274-national-story/", prof)
    assert item_url_allowed("https://suspilne.media/sport/1/", prof)
    assert not item_url_allowed(
        "https://suspilne.media/chernihiv/1457923-harkiv-stavit-a-cernigiv-ni/",
        prof,
    )


def test_title_dedup_skips_conflicting_calendar_dates():
    from newsfeed.main import _choose_existing_match
    from newsfeed.dedup import normalize_title

    recent = [
        {
            "title": "Новини Харкова 26 листопада 2026 року – головне за день",
            "title_norm": normalize_title("Новини Харкова 26 листопада 2026 року – головне за день"),
            "url_hash": "a",
        },
        {
            "title": "Без опадів, але з вітром: прогноз погоди на 26 листопада у Харкові та області",
            "title_norm": normalize_title(
                "Без опадів, але з вітром: прогноз погоди на 26 листопада у Харкові та області"
            ),
            "url_hash": "b",
        },
    ]
    wrap27 = {
        "title": "Новини Харкова 27 листопада 2026 року – головне за день",
        "title_norm": normalize_title("Новини Харкова 27 листопада 2026 року – головне за день"),
        "url_hash": "c",
    }
    weather27 = {
        "title": "Без опадів та -2: прогноз погоди на 27 листопада у Харкові та області",
        "title_norm": normalize_title(
            "Без опадів та -2: прогноз погоди на 27 листопада у Харкові та області"
        ),
        "url_hash": "d",
    }
    same_outage = {
        "title": "Адреси в Київському районі Харкова, де 30 листопада не буде світла",
        "title_norm": normalize_title(
            "Адреси в Київському районі Харкова, де 30 листопада не буде світла"
        ),
        "url_hash": "e",
    }
    recent.append(
        {
            "title": "Світла не буде в одному з районів Харкова 30 листопада: адреси",
            "title_norm": normalize_title(
                "Світла не буде в одному з районів Харкова 30 листопада: адреси"
            ),
            "url_hash": "f",
        }
    )
    assert _choose_existing_match(wrap27, recent, 87, 0.58) == (None, "")
    assert _choose_existing_match(weather27, recent, 87, 0.58) == (None, "")
    match, reason = _choose_existing_match(same_outage, recent, 87, 0.58)
    assert reason == "duplicate_title"
    assert "30 листопада" in (match["title"] if match else "")


def test_slk_strips_boilerplate_keeps_gallery_and_embed():
    html = """
    <html><head>
      <meta property="og:image" content="/storage/13/70/abc.jpeg">
      <meta property="og:site_name" content="Слобідський край">
    </head><body>
      <div class="news-page__main main-content">
        <div class="breadcrumbs">Головна / Новини</div>
        <div class="news">
          <div class="news__title"><h1 class="title">Атака безпілотників на Лозівську громаду</h1></div>
          <div>
            <div class="news__caption"><div class="news__info"><span class="date">28.11.2026</span></div></div>
            <div class="news__share"><a class="a2a_button_telegram">Share</a></div>
          </div>
          <div class="news__content text-editor-content">
            <img alt="Наслідки обстрілу" src="/storage_cache/41/29/lead_w694h0.jpeg">
            <small class="news__image__title">Наслідки російського обстрілу / Фото: ОВА</small>
            <div class="text-editor-content__styled"><p><em>У Лозівській громаді постраждали п’ятеро людей.</em></p></div>
            <div class="specific-content__728x90"><ins class="adsbygoogle"></ins></div>
            <p><span>Про це повідомляє медіа «Слобідський край».</span></p>
            <p><img alt="Інфографіка" src="https://www.slk.kh.ua/content/2026/11/18/infographic.jpg"></p>
            <p><iframe src="https://www.youtube.com/embed/BSt6by4y7yQ" title="plot" width="361" height="642"></iframe></p>
            <div class="news__content text-editor-content">
              <p><em><strong>Ваша підтримка – запорука нашої щоденної праці. Ставайте частиною
              <a href="https://www.slk.kh.ua/community.html">спільноти «Слобідського краю»</a>.</strong></em></p>
            </div>
            <p>У старостинському окрузі допомагають літнім людям заготовляти дрова.</p>
            <p><em>Вдячні кожному читачеві «Слобідського краю» за довіру та підтримку. Приєднуйтесь до читацької
            <a href="https://www.slk.kh.ua/community.html">спільноти «Слобідського краю»</a>.</em></p>
          </div>
          <div class="col-2 popup-gallery">
            <a href="/storage_cache/78/82/gal_w1920h0.webp">
              <img src="/storage_cache/78/82/gal_w323h215.webp">
            </a>
          </div>
          <div class="text-editor-content">
            <p><em><strong>Читайте також:</strong>
              <a href="https://www.slk.kh.ua/news/other.html">Інша новина про Харків</a></em></p>
          </div>
          <div class="about-author">
            <div class="about-author__avatar">
              <img src="/storage/22/41/author.jpeg" width="70" height="70" alt="">
            </div>
            <div class="tags"><a href="/tags/x">#війна</a></div>
          </div>
          <a href="https://t.me/SlobKray" class="new-platform-link">
            <span class="new-platform-link__text">Оперативні новини читайте в нашому Telegram</span>
            <img src="/img/social/new-telegram.svg" class="new-platform-link__icon" alt="">
          </a>
        </div>
      </div>
    </body></html>
    """
    url = "https://www.slk.kh.ua/oblast-online/lozova/ataka-bezpilotnikiv.html"
    out, images, text = _extract(html, url)
    assert "постраждали п’ятеро людей" in text
    assert "допомагають літнім людям заготовляти дрова" in text
    assert "Наслідки російського обстрілу" in text
    assert "Ваша підтримка" not in text
    assert "Вдячні кожному" not in text
    assert "Приєднуйтесь" not in text
    assert "Читайте також" not in out
    assert "Інша новина про Харків" not in text
    assert "Оперативні новини" not in text
    assert "Telegram" not in text
    assert "Головна / Новини" not in text
    assert "#війна" not in text
    lead = "https://www.slk.kh.ua/storage_cache/41/29/lead_w694h0.jpeg"
    assert images[0] == lead
    assert "https://www.slk.kh.ua/content/2026/11/18/infographic.jpg" in images
    assert "https://www.slk.kh.ua/storage_cache/78/82/gal_w1920h0.webp" in images
    assert all("w323h215" not in u for u in images)
    assert all("author.jpeg" not in u for u in images)
    assert all("/storage/13/70/abc.jpeg" not in u for u in images)
    assert all("/img/social/" not in u for u in images)
    assert 'src="https://www.youtube.com/embed/BSt6by4y7yQ"' in out
    assert lead in out
    first_img = BeautifulSoup(out, "lxml").find("img")
    assert first_img is not None and first_img.get("src") == lead
    prof = profile_for(url)
    assert prof.get("name") == "Слобідський край"
    assert prof.get("ignore_page_date") is True
    assert profile_for("https://slk.kh.ua/news/x.html").get("name") == "Слобідський край"


def test_utc_naive_feed_timestamp_stays_fresh_after_scrape():
    """feed_published_at is stored as UTC without an offset; it must not be
    re-read as Europe/Kyiv or an in-window slk item is dropped after scrape."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from newsfeed.dates import freshness_of, parse_datetime, to_utc_naive

    kyiv = ZoneInfo("Europe/Kyiv")
    now = datetime(2026, 11, 28, 7, 52, tzinfo=timezone.utc)  # 09:52 Kyiv
    raw = "Sat, 28 Nov 2026 09:27:00 +0200"
    stored = to_utc_naive(parse_datetime(raw, default_tz=kyiv))
    assert stored == "2026-11-28 07:27:00"
    wrong = parse_datetime(stored, default_tz=kyiv)
    right = parse_datetime(stored, default_tz=timezone.utc)
    assert freshness_of(wrong, now, max_age_minutes=30)["status"] == "too_old"
    assert freshness_of(right, now, max_age_minutes=30)["status"] == "fresh"
    assert freshness_of(parse_datetime(raw, default_tz=kyiv), now, max_age_minutes=30)["status"] == "fresh"


def test_suspilne_automatic_og_not_appended_when_article_has_photos():
    """og:image social cards must not become a trailing <img> when a lead exists."""
    from types import SimpleNamespace

    from newsfeed.extract import _ensure_media, extract_article

    og = "https://cdn4.suspilne.media/images/generated/automatic-og/v1/2f/2f5040bac674fec381b6c351ea49a5d589f310263e0ceb13fb064ae3cfbb78c8.jpg"
    lead = "https://cdn4.suspilne.media/images/resize/1040x0.1/905ba4a2b79b414d.jpg"
    html = f"""
    <html><head>
      <meta property="og:image" content="{og}">
      <title>Як 102-річна жителька Харківщини пережила Голодомор</title>
    </head><body>
      <div class="l-c-md">
        <img class="c-article-image" src="{lead}">
      </div>
      <div class="c-article-content">
        <p>Жителька Люботина Єфросинія Ковалевська, якій цьогоріч виповнилося 102 роки,
        розповіла про Голодомор і розкуркулення своєї родини радянською владою.
        У 1930-х у сім’ї забрали олійницю, худобу та одяг, а батька відправили на покарання.
        Пережити голод, за її словами, допомогли приховане зерно, польові трави та цукрові буряки.
        Це речення додано, щоб набрати достатньо символів для порогу екстрактора і не піти
        у trafilatura fallback, який міг би змішати розмітку.</p>
      </div>
    </body></html>
    """

    class _Resp:
        status_code = 200
        url = "https://suspilne.media/kharkiv/1456294-x/"
        text = html
        encoding = "utf-8"
        apparent_encoding = "utf-8"

    class _Sess:
        def get(self, url, timeout=None, allow_redirects=None):
            return _Resp()

    item = extract_article(
        "https://suspilne.media/kharkiv/1456294-x/",
        _Sess(),
        timeout=10,
        min_text_chars=80,
        fallback_title="t",
    )
    assert item["lead_image"] == lead
    assert og not in (item.get("images") or [])
    assert og not in (item.get("content_html") or "")
    # And _ensure_media itself does not invent a trailing og tag if we do not pass it.
    out = _ensure_media("<p>body</p>", [lead], lead)
    assert og not in out


def test_mykharkov_weather_svg_hero_has_no_lead_image():
    """Daily weather briefs on mykharkov.info use an inline SVG hero, not a photo."""
    url = "https://mykharkov.info/news/pohoda-u-kharkovi-29-lystopada-23542.html"
    html = """
    <article class="article-instance">
      <div class="article-layout">
        <div class="art-main">
          <figure class="hero-img hero-fallback k3">
            <div class="hero-img-media">
              <svg class="illu" viewBox="0 0 400 225" aria-hidden="true"></svg>
            </div>
          </figure>
          <p><strong>Сьогодні, 29 листопада, у Харкові вранці −5° (відчувається як −10°), вдень до −3°.</strong> Дощу не буде, вітер слабкий. Ранок: −5°, переважно ясно. День: −4…−3°, мінлива хмарність. Вечір: −4°, хмарно.</p>
        </div>
        <aside class="related-mini">
          <h2>Матеріали по темі</h2>
          <a href="https://mykharkov.info/news/other.html">Інша новина</a>
        </aside>
      </div>
    </article>
    <img class="ph wp-post-image" src="https://mykharkov.info/wp-content/uploads/2026/11/unrelated.webp" alt="Інша новина">
    """
    _html, images, text_out = _extract(html, url)
    assert "Сьогодні, 29 листопада" in text_out
    assert images == []
    assert "unrelated.webp" not in images


def test_ukrinform_promotes_news_slider_thumbs():
    html = """
    <html><body>
      <article class="news">
        <h1 class="newsTitle">Дніпро отримає генератори</h1>
        <figure><img class="newsImage" src="https://static.ukrinform.com/photos/2026_12/thumb_files/630_360_1796241507-7786.jpeg"></figure>
        <div class="newsText">
          <p>Президент України Володимир Зеленський зустрівся із представниками громад Дніпропетровщини та Запоріжжя і обговорив генератори.</p>
          <div class="newsSlider">
            <a href="https://static.ukrinform.com/photos/2026_12/thumb_files/1080_600_1796241507-5181.jpeg">
              <img src="https://static.ukrinform.com/photos/2026_12/thumb_files/80_80_1796241507-5181.jpeg">
            </a>
            <a href="https://static.ukrinform.com/photos/2026_12/thumb_files/1080_600_1796241507-7786.jpeg">
              <img src="https://static.ukrinform.com/photos/2026_12/thumb_files/80_80_1796241507-7786.jpeg">
            </a>
          </div>
        </div>
      </article>
    </body></html>
    """
    out, images, text = _extract(html, "https://www.ukrinform.ua/rubric-regions/4191106-x.html")
    assert "зустрівся" in text
    assert all("80_80_" not in u for u in images)
    assert any("1080_600_1796241507-5181.jpeg" in u for u in images)
    assert "80_80_" not in out


def test_cpi_body_strips_google_button_read_also_and_author():
    html = """
    <html><body>
      <header><ul><li><a href="/intervyu/">Інтерв'ю</a></li><li><a href="/news/">Новини</a></li></ul></header>
      <div class="article-block">
        <p class="date">10 грудня 2026 р. 12:38</p>
        <div class="my-3 d-flex"><a href="https://www.google.com/preferences/source?q=cpi.org.ua">Додайте ЦПР до бажаних джерел Google</a></div>
        <div><a href="/odesa-tag/" class="tag-item">Одеса</a></div>
        <img class="img-fluid mt-2" src="https://cpi-media-bucket.s3.amazonaws.com/cache/28/5e/lead.jpg" width="800" height="452">
        <p class="text-end fst-italic">ФОТО: od.vgorode.ua</p>
        <div class="seo_text">
          <p>В Одесі запропонували змінити програму розвитку спорту, передбачивши на неї понад 249 мільйонів гривень.</p>
          <div style="background:#eeeeee;border:1px solid #cccccc;padding:5px 10px;">
            <p>Читайте також: <strong>На <a href="https://cpi.org.ua/news/x/">енергоефективність Одеси</a> заклали 32 мільярди</strong></p>
          </div>
          <p>Зміни поки що оформлені як пропозиції виконавчого комітету.</p>
          <a class="text-end fst-italic d-block" href="/authors/anna-balchinos/">Анна Літман</a>
        </div>
      </div>
      <div class="col-lg-3"><div class="news_item"><img src="https://cpi-media-bucket.s3.amazonaws.com/cache/e3/e5/other.jpg"></div></div>
    </body></html>
    """
    url = "https://cpi.org.ua/news/rekonstrukciya-stadionu-spartak-ta-infrastruktura/"
    out, images, text = _extract(html, url)
    assert "програму розвитку спорту" in text
    assert "пропозиції виконавчого комітету" in text
    assert "Читайте також" not in text
    assert "бажаних джерел Google" not in text
    assert "Анна Літман" not in text
    assert "Інтерв'ю" not in text
    assert not any("other.jpg" in u for u in images)
    leads = _lead_images(BeautifulSoup(html, "lxml"), profile_for(url), url)
    assert leads and leads[0].endswith("/lead.jpg")
    assert profile_for(url).get("name") == "Центр публічних розслідувань"
