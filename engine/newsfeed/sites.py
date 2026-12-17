"""Per-site article body selectors and junk to strip.

Tuned against live articles from the Kharkiv sources (November 2026):
trafilatura often drops in-article images (sq.com.ua, mykharkov.info, 2day
lazy-loaded galleries) and always drops iframes/embeds.
"""

from __future__ import annotations

from urllib.parse import urlparse

# Each profile:
#   selectors: CSS selectors tried in order for the article body
#   lead_image_selectors: extra lead/hero images outside the body
#   remove: CSS selectors to drop from the chosen body (related, comments, ads)
#   name: default publisher label
# Other Suspilne regional newsrooms (not Kharkiv). Used by item_url_allowed().
SUSPILNE_OTHER_REGIONS = frozenset({
    "cherkasy",
    "chernihiv",
    "chernivtsi",
    "crimea",
    "dnipro",
    "donbas",
    "donetsk",
    "ivano-frankivsk",
    "kherson",
    "khmelnytskiy",
    "khmelnytskyi",
    "kropyvnytskiy",
    "kropyvnytskyi",
    "kyiv",
    "luhansk",
    "lutsk",
    "lviv",
    "mykolaiv",
    "odesa",
    "poltava",
    "rivne",
    "sumy",
    "ternopil",
    "uzhhorod",
    "vinnytsia",
    "zaporizhzhia",
    "zhytomyr",
})

SITE_PROFILES: dict[str, dict] = {
    "infocity.kharkiv.ua": {
        "name": "Інфосіті",
        "selectors": ["article.post main", "article main", "article.post", "article"],
        "lead_image_selectors": [],
        "remove": [
            "header",
            "footer",
            "nav",
            ".breadcrumbs",
            ".header-meta",
            ".wp-block-latest-posts",
            ".related",
            ".sidebar",
            ".top-sidebar",
            ".widget_media_image",
            "section.widget_media_image",
            ".comments",
            "#comments",
            ".comment-respond",
            ".sharedaddy",
            ".metas",
            ".foot-logo",
        ],
        # Social-links promo paragraph ("Читайте нас у Facebook, Telegram, … TikTok.").
        # It often sits mid-article, so only that block is removed (the whole-text
        # match keeps any wrapper with real content).
        "drop_text_re": r"^читайте нас у\b[^\n]{0,250}?(facebook|telegram|instagram|youtube|tiktok)[^\n]{0,80}$",
    },
    "www.sq.com.ua": {
        "name": "Status Quo",
        "selectors": ["#news-body", "sq-news .article-body #news-body", ".article-body"],
        "lead_image_selectors": ["sq-news img.big-img", "img.big-img"],
        "remove": [
            "sq-ad-banners",
            "sq-news-block",
            "sq-small-article",
            ".share",
            "sq-weather-widget",
        ],
    },
    "sq.com.ua": {
        "name": "Status Quo",
        "selectors": ["#news-body", "sq-news .article-body #news-body", ".article-body"],
        "lead_image_selectors": ["sq-news img.big-img", "img.big-img"],
        "remove": ["sq-ad-banners", "sq-news-block", "sq-small-article", ".share", "sq-weather-widget"],
    },
    "2day.kh.ua": {
        "name": "Kharkiv Today",
        "selectors": [
            "article.node-type--article .field--name-field-paragraphs",
            "article.node-type--article",
            "article",
        ],
        "lead_image_selectors": [
            "article .field--name-field-teaser-media img",
            "article img.image-style-glavnoe",
        ],
        "remove": [
            ".block-similartag",
            ".field--name-field-tags",
            ".inline__links",
            "nav",
            ".sidebar",
            ".comments",
            "#comments",
            ".node-teaser",
            "script",
        ],
    },
    "gwaramedia.com": {
        "name": "Ґвара Медіа",
        "selectors": ["div.article-body", "article .article-body", "article.article"],
        "lead_image_selectors": [".article-promo-screen img", ".post-promo-wrap img"],
        "remove": [".article-tags", ".sign-error", ".tags", "footer", "nav", ".comments", "#comments"],
    },
    "www.gwaramedia.com": {
        "name": "Ґвара Медіа",
        "selectors": ["div.article-body", "article .article-body", "article.article"],
        "lead_image_selectors": [".article-promo-screen img", ".post-promo-wrap img"],
        "remove": [".article-tags", ".sign-error", ".tags", "footer", "nav", ".comments", "#comments"],
    },
    "mykharkov.info": {
        "name": "Мій Харків",
        "selectors": ["div.art-main", "article.article-instance div.art-main"],
        "lead_image_selectors": ["figure.hero-img img", ".hero-img-media img"],
        "remove": [
            "aside.art-side",
            "aside",
            ".related",
            "section.block",
            "nav.crumbs",
            ".share-modal",
            ".side-weather",
            "iframe.side-weather__frame",
            ".comments",
            "#comments",
        ],
    },
    "objectiv.tv": {
        "name": "Обʼєктив",
        "selectors": ["div.b-single__content", "div.b-text", "article.b-single"],
        "lead_image_selectors": [
            "div.l-slider img.b-slider__img",
            "div.l-slider img",
            "article.b-single img.b-slider__img",
        ],
        "remove": [
            "div.b-google-news",
            "div.b-similarNews",
            "div.b-socialShare",
            "div.b-meta",
            "div.b-single__author",
            "div.b-postAuthor",
            "div.b-sidebar",
            "aside.b-sidebar",
            "div.b-banner250",
            "section.echo_seo_text",
            "section.b-postsList",
            "div.b-postsList",
            "div.b-postInfo",
            "nav",
            "header",
            "footer",
        ],
    },
    "nakypilo.ua": {
        "name": "Накипіло",
        "selectors": ["div.entry-content", "div.cs-entry__content-wrap"],
        "lead_image_selectors": [],
        "remove": [
            "div.cs-entry__post-related",
            "div.cs-entry__metabar",
            "div.cs-entry__header",
            ".sharedaddy",
            ".share",
            "nav",
            "header",
            "footer",
            ".comments",
            "#comments",
            ".comment-respond",
        ],
    },
    "atn.ua": {
        "name": "АТН",
        "selectors": ["div.entry-content", "div.inner-post-entry", "div.post-entry"],
        "lead_image_selectors": [
            "div.post-image img.pc-singlep-img",
            "div.post-image img",
            "img.pc-singlep-img",
        ],
        "remove": [
            "div.penci-ilrltpost-beaf",
            "div.code-block",
            "div.penci-single-link-pages",
            "div.penci-sidebar-content",
            ".penci-related",
            ".sharedaddy",
            ".share",
            "nav",
            "header",
            "footer",
            ".comments",
            "#comments",
            ".comment-respond",
        ],
    },
    "slk.kh.ua": {
        "name": "Слобідський край",
        "strip_comments": True,
        "selectors": ["div.news", "div.news__content"],
        "title_selector": "div.news__title h1, h1.title",
        "lead_image_selectors": ["div.news__content > img"],
        # og:image is the same photo under /storage/… (different path); keep the
        # on-page lead so the enclosure matches the first <img>.
        "skip_og_when_lead": True,
        # JSON-LD datePublished is consistently two hours ahead of the visible
        # time and the RSS pubDate (local 09:27 is stored as 11:27+02:00).
        "ignore_page_date": True,
        "link_image_selector": "div.popup-gallery a",
        "skip_image_re": r"/img/social/",
        # Subscribe pitches, including ones inserted mid-article. Do not
        # truncate_at: later paragraphs are still part of the story.
        "drop_text_re": (
            r"^(вдячні кожному читачеві|кожен з вас допомагає нам|ваша підтримка)"
            r"\b[^\n]{0,300}?спільнот"
        ),
        "remove": [
            "div.breadcrumbs",
            "div.news__title",
            "div.news__share",
            "div.news__info",
            "div.specific-content__728x90",
            "ins.adsbygoogle",
            "div.about-author",
            "div.tags",
            "a.new-platform-link",
            "div.news-platforms",
            # «Читайте також» block after the body (not the body itself).
            "div.text-editor-content:not(.news__content)",
            "aside",
            "nav",
            "header",
            "footer",
            "script",
        ],
    },
    "suspilne.media": {
        "name": "Суспільне Харків",
        "selectors": [
            "div.c-article-content",
            "article.post-body",
            "div.pt-bd_wrp",
        ],
        "lead_image_selectors": [
            "img.c-article-image",
            "div.l-c-md img.c-article-image",
            "div.article-image img",
        ],
        "remove": [
            "div.c-article-info-share",
            "div.c-share-btn-container",
            "a.c-google-preferred-source",
            "a.c-google-preferred-source-inline",
            "aside.c-google-preferred-source-placement",
            "div.c-google-preferred-source-inline",
            "img.c__author-avatar",
            "article.post-aside",
            "article.two-v-sctn",
            "article.c-article-card",
            "div.hdr-media-list",
            "div.read-m",  # «Читати ще» related-article cards inside the text
            "div.hdr-media-cmpnt",
            "nav",
            "header",
            "footer",
            "aside",
        ],
        # Other regional newsrooms. National/vertical paths (/sport/, /culture/,
        # numeric ids) still pass if the title keyword filter matches.
        "drop_first_path_segments": SUSPILNE_OTHER_REGIONS,
        # Boilerplate tail ("Читайте нас у Telegram…", "Стежте за головними новинами…").
        "truncate_at_re": r"^(читайте нас у|стежте за головними новинами)\b",
    },

    # ---- Odesa region (engine/regions/odesa) ----
    "pushkinska.net": {
        "strip_comments": True,
        "name": "Пушкінська",
        "selectors": ["article div.entry-content", "div.bnq-single-con div.entry-content"],
        "lead_image_selectors": ["article div.pfy-single-post-thumb img"],
        "remove": ["div.bnq-inner-social", ".sharedaddy", ".share", "nav", "header", "footer", "script"],
    },
    "chis-chernomorsk.com.ua": {
        "strip_comments": True,
        "name": "ЧІС",
        "selectors": ["article.page__article"],
        "lead_image_selectors": ["article.page__article div.page__poster img"],
        # <time datetime> is often a day off; the RSS pubDate is right.
        "ignore_page_date": True,
        "remove": [
            "header.page__header",
            "a.page__subscribe",
            "div.bannerAdvertising",
            "div.page__prev-next",
            "div.page__tags",
            "div.page__footer",
            "footer",
            "div.sect",
            "div.page__comments",
            "form",
            "script",
        ],
        "drop_text_re": r"^(підписуйся|підписуйтесь|слідкуйте)\b.{0,120}(facebook|telegram|instagram)",
    },
    "bessarabia.ua": {
        "strip_comments": True,
        "name": "Бессарабія UA",
        "selectors": ["div.content div.postContent", "div.postContent"],
        "lead_image_selectors": [],
        "remove": ["#fb-root", "noscript", ".share", "script", "ins", "div.subscribeTelegramWrap"],
    },
    "bdmr.gov.ua": {
        "strip_comments": True,
        "name": "Білгород-Дністровська міська рада",
        "selectors": ["section.section-one-news div.news-block", "div.news-block"],
        # The page <h1> is the site name; the headline is the <h4>.
        "title_selector": "div.news-block > h4",
        "lead_image_selectors": [],
        "remove": [":scope > div.breadcrumb", ":scope > p.date", ":scope > h4", "script"],
    },
    "bessarabiainform.com": {
        "strip_comments": True,
        "name": "Бессарабія INFORM",
        "selectors": ["article.post-item div.post-item__content.typography-default"],
        "lead_image_selectors": ["article.post-item div.post-item__thumbnail img"],
        "remove": [
            "a.bi-follow-banner",
            "div.bi-follow-banner",
            "div.g",
            "p.bi-previous-news",
            "aside",
            "ul.share-list",
            "div.post-tags",
            "script",
            "ins",
        ],
        "drop_text_re": r"^(будьте в курсі головних подій|найважливіші події бессарабії|додайте «бессарабія inform»)",
        "truncate_at_re": r"^(раніше ми повідомляли|читайте також)\s*:",
    },
    "on.od.ua": {
        # Одеса News (Ukrainian edition /uk/; the default edition is Russian).
        "strip_comments": True,
        "name": "Одеса News",
        "selectors": ["article.main-article div.entry-content", "article div.entry-content"],
        # No lead selector: the og:image is the same file, percent-encoded like the body images.
        "lead_image_selectors": [],
        "remove": ["div.onea-related-links", ".sharedaddy", ".share", "script", "ins"],
        "drop_text_re": r"^(стежте за важливими новинами|следите за важными новостями)",
    },
    "intent.press": {
        # Інтент: the article page is div#article-text-<slug>; the headline,
        # date and lead photo sit in the div.blog_list_item before it.
        "strip_comments": True,
        "name": "Інтент",
        "selectors": ['#type-cycle-0 div[id^="article-text-"]', 'div[id^="article-text-"]'],
        "lead_image_selectors": ["#type-cycle-0 div.blog_list_item picture img", "div.blog_list_item picture img"],
        "skip_og_when_lead": True,
        "remove": ['div[style*="background:#eeeeee"]', "p.italic.font-light.text-end", "script", "ins"],
        "drop_text_re": r"^(читати також|читайте також)\s*:",
    },
    "cpi.org.ua": {
        # Центр публічних розслідувань (ЦПР, Odesa investigative outlet linked to
        # Інтент). The article body is div.seo_text inside div.article-block; the
        # lead photo is the img.img-fluid just above the body. Without this profile
        # the generic extractor takes the whole page (site menu, the "Додайте ЦПР
        # до бажаних джерел Google" button, tags and the related-stories sidebar).
        # Inside the body: grey «Читайте також» boxes and the author link at the end.
        "strip_comments": True,
        "name": "Центр публічних розслідувань",
        "selectors": ["div.seo_text"],
        "lead_image_selectors": ["div.article-block img.img-fluid"],
        "remove": ['div[style*="background:#eeeeee"]', 'a[href*="/authors/"]', "script", "ins"],
        "drop_text_re": r"^(читайте також|читати також)\s*:",
    },
    "od-news.com": {
        "strip_comments": True,
        "name": "Od-news",
        "selectors": ["article div.entry-content"],
        "lead_image_selectors": [],
        "remove": ["#telegram_subscribe", "div.yarpp", ".sharedaddy", ".share", "script", "ins"],
        "truncate_at_re": r"^(другие интересные новости|інші цікаві новини)\s*:",
    },
    "odessa-life.od.ua": {
        "strip_comments": True,
        "name": "Одеське життя",
        "selectors": ["article div.entry-content"],
        "lead_image_selectors": [],
        "remove": [
            "div.ai-viewports",
            "div.code-block",
            "blockquote.box_color",
            "section.below-content",
            "div.social-share-buttons",
            "script",
            "ins",
        ],
        "drop_text_re": r"^(ви також можете дізнатися|за темою|читайте також)\s*:",
    },
    "www.048.ua": {
        "strip_comments": True,
        "name": "048.ua",
        "api": "cis",
        "allow_image_re": r"^https://s\.048\.ua/",
        "selectors": ["div.article-details__text app-model-content", "div.article-details__text"],
        "lead_image_selectors": [],
        "skip_image_re": r"/dist-assets/images/",
        "truncate_at_re": r"^читайте також\s*:?\s*$",
        "drop_text_re": r"^(нагадуємо|читайте також|раніше ми писали)\s*:",
        "remove": ["script"],
    },
    "dumka.media": {
        # «Думка» (dumka.media, Kharkiv). No RSS; the news list comes from the
        # Ukrainian Google-News sitemap (newsfeed/news_sitemap.py, type: news_sitemap).
        # The article text is div.publication-text; the lead photo is the cover
        # image above it (512x290 is the largest size the site serves: the bare
        # name is a 130x80 thumb and bigger variants are 404). Without this profile
        # the generic extractor takes the whole page (menus, sidebar teasers).
        # Inside the body: empty ad placeholders (div.ads-wrapper, div.readmorewr)
        # and a related-story <blockquote> "Новини Харкова сьогодні: …" /
        # "Читайте також: …".
        "strip_comments": True,
        "name": "Думка",
        "selectors": ["div.publication-text"],
        "lead_image_selectors": ["div.cover-audio div.cover img"],
        "remove": ["div.ads-wrapper", "div.readmorewr", "script", "ins"],
        "drop_text_re": r"^(новини харкова сьогодні|читайте також|читати також|читайте також на dumka)\s*:",
    },
    "od.npu.gov.ua": {
        # ГУНП в Одеській області (news list read from the public /api/timeline JSON,
        # newsfeed/json_timeline.py). The article text is div.editor-content; the
        # prev/next navigation (div.page_nav) and print/share buttons are outside it.
        # Photos: some body <img> tags carry a bogus data-src (a bare file name ending
        # in "копия.jpg") that the lazy-load logic prefers over the real src; those are
        # skipped and the og:image is used as the lead. Other bogus data-src values are
        # bare file names ("Офіційно.png", "<facebook-id>_n.jpeg"); a data-src without "/"
        # is dropped so the real src is used (image_url).
        "strip_comments": True,
        "name": "Сайт ГУНП в Одеській області",
        "selectors": ["div.editor-content"],
        "lead_image_selectors": [],
        "ignore_bare_lazy_src": True,
        "remove": ["div.page_nav", "div.btn_action-wrap", "script"],
    },
    "osvita-omr.gov.ua": {
        "strip_comments": True,
        "name": "Департамент освіти Одеської міськради",
        "selectors": ["article.post-full div.entry-content"],
        "title_selector": "article.post-full h2.entry-title",
        "lead_image_selectors": ["article.post-full div.post-image img"],
        "remove": ["div.post-share", "script"],
    },
    "odessa.online": {
        # Odesa Online (added 17.12.2026). The article body is div.plain-text; the
        # featured photo is div.post__img above it. Without this profile the generic
        # extractor takes breadcrumbs, the date line, the social line («Дізнайтесь
        # головні новини Одеси першими в Facebook и Telegram») and the tag list.
        # The page's article:published_time / JSON-LD datePublished carry Kyiv local
        # time labelled +00:00 (2 h ahead of the real time), so the RSS pubDate is used.
        "strip_comments": True,
        "name": "Odesa Online",
        "selectors": ["div.plain-text"],
        "lead_image_selectors": ["div.post__img img"],
        "ignore_page_date": True,
        "remove": ["script", "ins"],
    },
    "grad.ua": {
        "strip_comments": True,
        "name": "Новини Град",
        "selectors": ["div#flstr div.dpad div.maincont", "div#flstr div.dpad", "div.fullstory"],
        "lead_image_selectors": [],
        "link_image_selector": "a.highslide, a[href*='/uploads/posts/']",
        "remove": ["style", "script", "ins", "div.g_news", "div.grad_tags", "div.googleBnr", "div.related_blok"],
    },

    # ---- Dnipro region (engine/regions/dnipro) ----
    "nashemisto.dp.ua": {
        "strip_comments": True,
        "name": "Наше Місто",
        "selectors": ["article div.entry-content"],
        # The featured image (img.wp-post-image) is the first element of the body.
        "lead_image_selectors": [],
        "remove": ["div.after-post-content", "#related_posts_thumbnails", "div.related_posts_thumbnails",
                   "style", "script", "ins"],
        "drop_text_re": r"^(читайте також|раніше ми писали|приєднуйтесь до нас)\s*:?",
    },
    "dnepr.express": {
        # Дніпро Оперативний (Ukrainian edition /ua/post/…).
        "strip_comments": True,
        "name": "Дніпро Оперативний",
        "selectors": ["article.single div.content"],
        # div.post-meta holds the author's avatar; the hero is div.post-thumbnail.
        "lead_image_selectors": ["article.single div.post-thumbnail img"],
        "skip_og_when_lead": True,
        "remove": ["h4.related-posts-wid", "div.mgboxbrama", "style", "script", "ins"],
        "truncate_at_re": r"^новини партнерів\s*$",
    },
    "dnepr.info": {
        "strip_comments": True,
        "name": "Dnepr.info",
        "selectors": ["div.post-content div.dp_info-content", "div.dp_info-content"],
        "lead_image_selectors": [],
        "remove": ["script", "ins", "style"],
        "truncate_at_re": r"^читайте також\s*:?\s*$",
    },
    "dnipro.tv": {
        "strip_comments": True,
        "name": "ДніпроTV",
        "selectors": ["div.post-single div.post-single__content", "div.post-single__content"],
        "lead_image_selectors": [],
        "remove": ["style", "script", "ins"],
        "drop_text_re": r"^читайте також\s*:",
    },
    "sobitie.com.ua": {
        # Sobitie (Кам'янське): the hero is a sibling of the text block.
        "strip_comments": True,
        "name": "Sobitie",
        "selectors": ["article.post div.__content", "div.__content"],
        "lead_image_selectors": ["article.post img.objn"],
        "remove": ["div.desc_data", "script", "ins"],
        "drop_text_re": r"^(читайте також|фото\s*[–—-]\s*ілюстративне)\s*:?",
    },
    # Krivbass.City and Kamenskoe.City run the same CMS.
    "krivbass.city": {
        "strip_comments": True,
        "name": "Krivbass.City",
        "selectors": ["main.story-page article div.story-body", "div.story-body"],
        "lead_image_selectors": ["main.story-page article figure.story-figure img"],
        "remove": ["div.read-also-inline", "aside", "nav.story-tags", "section.story-related", "script", "ins"],
    },
    "kamenskoe.city": {
        "strip_comments": True,
        "name": "Kamenskoe.City",
        "selectors": ["main.story-page article div.story-body", "div.story-body"],
        "lead_image_selectors": ["main.story-page article figure.story-figure img"],
        "remove": ["div.read-also-inline", "aside", "nav.story-tags", "section.story-related", "script", "ins"],
    },
    "kr.informator.ua": {
        "strip_comments": True,
        "name": "Інформатор Кривий Ріг",
        # <time datetime> is the date only (midnight); the RSS pubDate has the time.
        "ignore_page_date": True,
        "selectors": ["#content-main"],
        "lead_image_selectors": ["#post-feat-img img"],
        "remove": ["div.IFM_VIDEO", "div.nts-ad", "div.mvp-org-wrap", "div.posts-nav-link", "div.post-tags",
                   "div.social-sharing-bot", "div.article-ad-part", "script", "ins"],
        "truncate_at_re": r"^(читайте нас у|стали свідком)\b",
    },
    "kryvyirih.dp.ua": {
        "strip_comments": True,
        "name": "Новини Кривого Рогу",
        "selectors": ["article div.entry-content"],
        "lead_image_selectors": [],
        "remove": ["div.b-related", "script", "ins", "style"],
        "drop_text_re": r"^джерело\s*$",
    },
    # ---- Lviv region (engine/regions/lviv) ----
    "zaxid.net": {
        "strip_comments": True,
        "name": "ZAXID.NET",
        # News pages use article_wrap_main_content; blogs only have
        # article_wrap.news_content (which also wraps the author avatar).
        "selectors": ["div.article_wrap_main_content", "div.article_wrap.news_content"],
        "lead_image_selectors": ["div.news_photo_wrap img"],
        "remove": ["div.text_error", "div.tags_wrapper", "div.recomendation_list", "a.google-source-block",
                   "div.mobile-branding-wrapper", "div.blog_author_info", "div.news_author",
                   "a.photo_link", "style", "script", "ins"],
        "skip_image_re": r"round_blog|/images/round_|/avatars/",
        "drop_text_re": r"^(читайте також|якщо хочете читати головні новини)\b",
    },
    "portal.lviv.ua": {
        "strip_comments": True,
        "name": "Львівський портал",
        "selectors": ["div.article-content"],
        "lead_image_selectors": [],
        # wonderpluginslider = an unrelated photo carousel; _mgwidget = MGID ads.
        "remove": ["div.wonderpluginslider-container", "div[data-type='_mgwidget']", "script", "style", "ins"],
        "truncate_at_re": r"^дізнавайтеся першими найважливіші",
    },
    "tvoemisto.tv": {
        "strip_comments": True,
        "name": "Твоє місто",
        # Tailwind page: the text column is the flex/gap-5 block inside <article>.
        "selectors": ["article div.flex.flex-col.gap-5"],
        "lead_image_selectors": [],
        "remove": ["script", "style", "ins"],
        "drop_text_re": r"^(читайте також|читайте нас у)\b",
    },
    "dyvys.info": {
        "strip_comments": True,
        "name": "Дивись.info",
        # Whole post: hero figure, lead paragraph and body; page chrome removed.
        "selectors": ["article.full-post"],
        "lead_image_selectors": [],
        "remove": ["ul.post-labels", "h1.page-title", "ul.full-post__meta", "div.full-post__foot",
                   "ul.post-shares", "div.full-post__comments", "aside.poster-place", "div.mistape_caption",
                   "script", "style", "ins"],
    },
    "leopolis.news": {
        "strip_comments": True,
        "name": "Leopolis.news",
        "selectors": ["div.leopolis-post__content"],
        "lead_image_selectors": ["img.leopolis-post__thumbnail"],
        "remove": ["script", "style", "ins"],
        "drop_text_re": r"^leopolis\.news\s*$",
    },
    "zahid.espreso.tv": {
        "strip_comments": True,
        "name": "Еспресо.Захід",
        "selectors": ["section.content_current_article"],
        "lead_image_selectors": ["div.in_news_single__image picture img"],
        # news-content-list = table of contents; the closing <ul> is a "read also" link.
        "remove": ["div.news-content-list", "div.news-content > ul:last-child", "script", "style", "ins",
                   "noindex"],
    },
    "dailylviv.com": {
        "strip_comments": True,
        "name": "Daily Lviv",
        # Lead paragraph, main photo and text; header, share buttons and author line removed.
        "selectors": ["article.space-y-7"],
        "lead_image_selectors": [],
        "remove": ["header", "div.hidden", "div[class~='sm:hidden']", "div.article-link-wrap",
                   "div.in-article-ad", "script", "style"],
    },
    "varta1.com.ua": {
        "strip_comments": True,
        "name": "Varta1",
        "selectors": ["div.content-editor"],
        # header holds the author's avatar (lazy) and the hero (fetchpriority=high).
        "lead_image_selectors": ["#article-content header img[fetchpriority='high']"],
        "skip_og_when_lead": True,
        # In-text photos are <ins class="ova-engine-processed-insert">; other <ins> are ads.
        "remove": ["div.ova-ins-block", "ins:not(.ova-engine-processed-insert)", "script", "style"],
    },
    "www.032.ua": {
        # Same CIS city-site platform as www.048.ua (Angular SSR + /api3/news/<id>).
        "strip_comments": True,
        "name": "032.ua",
        "api": "cis",
        "allow_image_re": r"^https://s\.032\.ua/",
        "selectors": ["div.article-details__text app-model-content", "div.article-details__text"],
        "lead_image_selectors": [],
        "skip_image_re": r"/dist-assets/images/",
        "truncate_at_re": r"^читайте також\s*:?\s*$",
        "drop_text_re": r"^(нагадуємо|читайте також|раніше ми писали)\s*:",
        "remove": ["script"],
    },
    "www.ukrinform.ua": {
        "strip_comments": True,
        "name": "Укрінформ",
        # The first <h1> on the page is the site logo ("Укрінформ - актуальні новини …").
        "title_selector": "h1.newsTitle",
        "selectors": ["article.news div.newsText"],
        "lead_image_selectors": ["article.news figure img.newsImage"],
        # newsSlider: 80x80 thumbs whose <a href> is the 1080x600 photo.
        "link_image_selector": "div.newsSlider a",
        "remove": ["aside", "script", "ins"],
        "drop_text_re": r"^(читайте також|приєднуйтесь до наших каналів)\b",
    },
    # --- "Україна і світ" (national feed, regions/world) ---
    # UNIAN: the body is div.article-text (lead photo in figure.photo_block, lazy data-src);
    # the generic selectors picked the cookie banner ("Інформаційне агентство / cookies").
    "unian.ua": {
        "name": "УНІАН",
        "title_selector": "div.article h1",
        "selectors": ["div.article div.article-text"],
        "lead_image_selectors": ["div.article-text figure.photo_block img"],
        "remove": ["script", "ins", ".read-also", ".nts-video", ".subscribe-block", ".article-tags"],
        "truncate_at_re": r"^(вас також можуть зацікавити новини|читайте також)\s*:?",
        "drop_text_re": r"^(читайте також|раніше уніан (повідомляв|писав))\b",
        "skip_image_re": r"/images/(unian-logo|ajax-loader|google)\.",
    },
    # RBC-Ukraine: the first div.txt of article.full holds the intro and div.publication-body
    # (lazy data-src photos); og:image is a placeholder (zaglushka.jpg). The generic
    # selectors returned nothing ("text=0"). sport.rbc.ua / styler.rbc.ua are excluded in feeds.yaml.
    "rbc.ua": {
        "name": "РБК-Україна",
        "title_selector": "article.full h1",
        "selectors": ["article.full div.txt", "article.full div.publication-body"],
        "lead_image_selectors": ["article.full div.publication-body img"],
        "remove": ["script", "ins", ".publication-backlink", ".read-more", ".subscribe", ".sarea-banner"],
        "truncate_at_re": r"^(не пропустіть головне|читайте також)\b",
        "drop_text_re": r"^(не пропустіть головне|читайте також|більше про)\b",
        "skip_image_re": r"zaglushka\.|/big-logo\.|_90x90\.",
    },
}


DEFAULT_REMOVE = [
    "nav",
    "header",
    "footer",
    "aside",
    ".sidebar",
    ".top-sidebar",
    ".related",
    ".comments",
    "#comments",
    ".comment-respond",
    ".advert",
    ".ads",
    ".ad-block",
    ".share",
    ".social-share",
    ".breadcrumbs",
    ".widget_media_image",
    "section.widget_media_image",
    ".foot-logo",
]

GENERIC_SELECTORS = [
    "article .entry-content",
    "article .post-content",
    "article .article-body",
    "[itemprop=articleBody]",
    "article",
    "main",
]


def apply_overrides(overrides: dict | None) -> None:
    """Region config `site_overrides`: per-host changes to SITE_PROFILES.

    Used for shared sources such as Suspilne, whose regional newsroom filter and
    publisher name differ per region feed. Lists become frozensets for
    drop_first_path_segments; other keys replace the profile value.
    """
    for host, changes in (overrides or {}).items():
        prof = dict(SITE_PROFILES.get(host) or {"name": host, "selectors": GENERIC_SELECTORS,
                                                  "lead_image_selectors": [], "remove": DEFAULT_REMOVE})
        for key, val in (changes or {}).items():
            if key == "drop_first_path_segments":
                val = frozenset(str(v).lower() for v in (val or []))
            prof[key] = val
        SITE_PROFILES[host] = prof


def profile_for(url: str) -> dict:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www.") and host not in SITE_PROFILES:
        alt = host[4:]
        if alt in SITE_PROFILES:
            host = alt
    if host in SITE_PROFILES:
        return SITE_PROFILES[host]
    # try without www already handled; try suffix match
    for key, prof in SITE_PROFILES.items():
        if host == key or host.endswith("." + key):
            return prof
    return {
        "name": host,
        "selectors": GENERIC_SELECTORS,
        "lead_image_selectors": [],
        "remove": DEFAULT_REMOVE,
    }

def item_url_allowed(url: str, profile: dict | None = None) -> bool:
    """Return False if this article URL is from a dropped section of the site.

    Used for Suspilne's national feed: a story from another regional newsroom
    can mention Харків in the title without being Kharkiv news.
    """
    blocked = (profile or {}).get("drop_first_path_segments") or ()
    if not blocked:
        return True
    parts = [p for p in urlparse(url or "").path.split("/") if p]
    if not parts:
        return True
    return parts[0].lower() not in blocked
