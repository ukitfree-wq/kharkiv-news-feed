"""Keep paid / promotional material (advertorials) out of the feed.

Regional news sites mix "Новини компаній" / "Партнерський матеріал" /
"На правах реклами" pieces into the same RSS as their news (dnepr.express
published an ON Clinic plastic-surgery advert as "Пластична хірургія в
Дніпрі: як обрати клініку та лікаря"). The RSS item carries no label; the
page does, in places a reader sees but the article body does not contain:
``article:section`` meta, JSON-LD ``articleSection``, breadcrumbs, the post's
category links and ``category-*`` CSS classes.

Two kinds of evidence:

* **Strong, page-level** (``scan_ad_markers`` on the downloaded page): the
  story's own section / category / breadcrumb is an ad rubric (by label text
  or URL slug), the article URL sits in an ad directory, a ``rel=sponsored``
  link or an explicit "на правах реклами" / "партнерський матеріал" label in
  the body. Any one is enough.
* **Weak, text-level**: links with ``utm_*`` tracking to a commercial site,
  several links to one outside shop, sales calls to action (знижка N%,
  спеціальна пропозиція, запишіться на консультацію, замовити онлайн,
  оформити замовлення, промокод, чому обирають ...), a consumer-guide title
  (Як обрати / ТОП-N / Де купити / Де здати / скільки це коштує /
  підготовка та вартість ...), a company-branded title (Flower Market,
  ON Clinic) especially with "заснований у 20xx", puff / catalogue wording,
  a multi-provider lab or clinic price list (Синево, Діла, IQlab, ... with
  addresses and phones), phone numbers and a cluster of prices / знижка /
  промокод. Each counts a little; only a combination reaches ``WEAK_THRESHOLD``.
  Unlabelled company profiles and commercial service catalogues sitting in a
  regular news rubric are caught here, not by page markers. Genuine health
  news (city hospitals, Ministry of Health) has no such catalogue and is kept.

Site navigation is never read (every page of dnepr.express has a "Реклама"
menu link and a "Новини партнерів" teaser widget), only markers tied to the
story itself.

Status ``advertorial`` is terminal, like ``attachment_only``: stored so the
URL is not scraped again, out of the feed and out of every dedup reference set.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

ADVERTORIAL_STATUS = "advertorial"

# Section / category / breadcrumb label (whole label, lower-cased, apostrophes unified).
_LABEL_STRONG = re.compile(
    r"(?:\bреклам\w*|на\s+правах\s+реклам|партнерськ\w*|партнерск\w*|"
    r"(?:новини|новости|новыны|статті|статьи|матеріали|материалы|публікації)\s+(?:партнер\w*|компаній|компаний|бізнесу|бизнеса)|"
    r"\bпартнер(?:и|ы|ів|ов)\b|спецпро[єе]кт\w*|специальн\w+\s+проект|\bпромо\b|\bpromo\b|\bpr\b|"
    r"pr[-\s]?(?:новини|новости|матеріал|материал|статт|стать)|"
    r"sponsor\w*|спонсор\w*|advertorial|advertis\w*|partner\s+content|brand\s*(?:voice|studio)|"
    r"комерційн\w*\s+(?:матеріал|публікац)|коммерческ\w*\s+(?:материал|публикац)|"
    r"бізнес[-\s]?(?:новини|пропозиці)|бизнес[-\s]?новости)",
    re.I,
)
# Press-release rubrics carry real (police, council) releases on some sites: weak only.
_LABEL_WEAK = re.compile(r"прес[-\s]?реліз|пресс[-\s]?релиз|press[-\s]?release|новини\s+бізнесу|бізнес\b|бизнес\b", re.I)

# Category slug (last path segment of a category link / article:section url),
# matched whole after dropping a language suffix such as -uk / -ukr / -ru.
_SLUG_STRONG = re.compile(
    r"(?:reklam[a-z]*|na-pravah-reklam[a-z]*|reklamn[a-z-]*|"
    r"partner(?:s|y|i|ka|ky)?|partner-?(?:content|news|materials?|publications?)|partnersk[a-z-]*|"
    r"(?:novosti|novyny|novini|news|statti|stati|materialy|publikatsii|publikaciyi)-(?:partner[a-z]*|kompanij|kompaniy|kompanii|kompaniyi|companies|company|biznesa?|biznesu)|"
    r"promo[a-z-]*|sponsor[a-z-]*|spec-?proj?ects?|spe[ct]s?-?pro[ej]?[ek]?kt[a-z]*|special-?projects?|"
    r"advertorial[a-z-]*|advert[a-z-]*|pr|pr-[a-z-]+|business-?news|biznes-?nov[a-z]+|brand-?(?:voice|studio))",
    re.I,
)
_SLUG_WEAK = re.compile(r"(?:press-?releases?|pres-?reliz[a-z]*|press-?reliz[a-z]*|biznes|business|ekonomika-i-biznes)", re.I)
_LANG_SUFFIX = re.compile(r"-(?:uk|ua|ukr|ru|rus|en)$", re.I)
# Directory segments of the article URL itself (never the last, slug segment).
_URL_DIR_STRONG = re.compile(
    r"(?:reklama|reklamnye?-[a-z-]+|partner|partners|partnerski[a-z-]*|promo|sponsored|advertorial|"
    r"spec-?project[a-z]*|spe[ct]s?proekt[a-z]*|specproekt[a-z]*|pr-news|novosti-partnerov|novyny-partneriv|novini-partneriv|"
    r"novosti-kompanij|novyny-kompanij|novini-kompanij)",
    re.I,
)

# Explicit label inside the body (checked on standalone lines and near the start / end).
# A bare "Реклама" line is NOT used: many sites label in-article ad slots that way.
_BODY_LABEL = re.compile(
    r"(?:на\s+правах\s+реклам|публікується\s+на\s+правах|рекламн\w+\s+(?:матеріал|публікаці|статт)|"
    r"партнерськ\w+\s+(?:матеріал|публікаці|статт)|партнерск\w+\s+(?:материал|публикаци|стать)|"
    r"спонсорськ\w+\s+(?:матеріал|публікаці)|спонсорск\w+\s+материал|"
    r"(?:матеріал|стаття|публікація)\s+(?:підготовлен\w*|створен\w*|опублікован\w*|розміщен\w*)\s+на\s+(?:правах|умовах)\s+реклам|"
    r"sponsored\s+(?:content|post|by)|paid\s+(?:content|partnership)|advertorial|"
    r"на\s+правах\s+рекламы|рекламн\w+\s+материал)",
    re.I,
)
_STANDALONE_LABEL = re.compile(
    r"^\s*(?:партнерський\s+матеріал|спонсорський\s+матеріал|рекламний\s+матеріал|партнерский\s+материал|sponsored\s+content|\(?на\s+правах\s+реклами\)?)\s*[.:!]?\s*$",
    re.I | re.M,
)

# Sales calls to action / offer wording in the text: each distinct one counts.
_CTA = [
    ("discount", re.compile(r"знижк\w*\s+(?:до\s+)?\d{1,2}\s?%|\d{1,2}\s?%\s+знижк|скидк\w*\s+(?:до\s+)?\d{1,2}\s?%|\d{1,2}\s?%\s+скидк", re.I)),
    ("offer", re.compile(r"спеціальн\w+\s+пропозиці|спецпропозиці|специальн\w+\s+предложени|акці[яї]\s+(?:діє|триває)|"
                         r"діє\s+акці|вигідн\w+\s+пропозиці|промокод|promo\s?code", re.I)),
    ("signup", re.compile(r"запиш[іи]ться|записатися(?:\s+на\s+(?:консультаці|прийом|огляд))?|запис\s+на\s+(?:консультацію|прийом|огляд)|запис\s+у\s+день|"
                          r"замовт[еи]\b|замовити.{0,40}онлайн|замовити\s+(?:зараз|можна\s+на\s+сайті)|можна\s+замовити|"
                          r"оформ[іи]ть?\s+замовлення|для\s+замовлення|прийма\w*\s+замовлення|"
                          r"замовлення\s+(?:на\s+сайті|за\s+кілька\s+кліків)|кілька\s+кліків\s+на\s+сайті|"
                          r"зателефонуйте|телефонуйте\s+за|залишіть\s+заявку|бронюйте|забронюйте|переходьте\s+(?:за\s+посиланням|на\s+сайт)|"
                          r"детальніше\s+(?:на\s+(?:офіційному\s+)?сайті|за\s+посиланням)|запишитесь|звоните|закажите", re.I)),
    ("pitch", re.compile(r"чому\s+(?:обирають|варто\s+обрати|нас\s+обирають)|наші\s+переваги|переваги\s+(?:клініки|компанії|магазину|сервісу|роботи\s+з)|"
                         r"гаранті[яюї]\s+якості|безкоштовн\w+\s+(?:консультаці|доставк|діагностик)|без\s+черг|"
                         r"(?:ціни?|вартість)\s+від\s+\d|від\s+\d[\d\s]*\s?(?:грн|₴)|доступн\w+\s+цін|почему\s+выбирают", re.I)),
]
_TITLE_GUIDE = re.compile(
    r"(?:\bяк\s+(?:правильно\s+)?(?:обрати|вибрати|підібрати|знайти\s+(?:найкращ|хорош|надійн))|"
    r"\bкак\s+(?:правильно\s+)?(?:выбрать|подобрать)|"
    r"\bтоп[-\s]?\d+|\b\d+\s+(?:найкращих|кращих|лучших)|^(?:найкращі|кращі|лучшие)\b|"
    r"\bде\s+(?:купити|замовити|придбати|здати|пройти|зробити|обстежитись|обстежитися|перевірити)|"
    r"\bгде\s+(?:купить|заказать)|"
    r"\bскільки(?:\s+це)?\s+коштує|"
    r"підготовк\w*\s+(?:та|й|і)\s+вартіст|"
    r"вартість\s+(?:процедур|обстежен|аналіз|послуг|консультац|прийом)|"
    r"(?:ціна|вартість)\s+(?:та|й|і)\s+підготовк|"
    r"\bпереваги\s+(?:\w+\s+)?(?:клінік|компані|сервіс|магазин|послуг)|\bрейтинг\s+(?:клінік|компан|магазин|сервіс))",
    re.I,
)
_COMMERCIAL_NOUN = re.compile(
    r"клінік|клиник|лікар|врач|стоматолог|салон|магазин|сервіс|сервис|компані|послуг|товар|бренд|"
    r"курс|школ|ремонт|страхув|доставк|букет|аптек|клієнт|"
    r"аналіз|лаборатор|обстежен|процедур|узд|гормон",
    re.I,
)
_PHONE = re.compile(r"(?:\+?38\s?)?\(?0\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}\b")
# Company profile / stealth advertorials that sit in a regular news rubric
# (nashemisto.dp.ua published a Flower Market promo as "Новини Дніпра").
_FOUNDING_YEAR = re.compile(
    r"заснован[а-яіїєґы]*\s+(?:у|в)\s+(?:19|20)\d{2}|"
    r"заснов[аан]о\s+(?:у|в)\s+(?:19|20)\d{2}|"
    r"основан[аоы]?(?:ая|ое)?\s+в\s+(?:19|20)\d{2}|"
    r"(?:працює|на\s+ринку)\s+з\s+(?:19|20)\d{2}|"
    r"founded\s+in\s+(?:19|20)\d{2}",
    re.I,
)
# Two or more capitalized Latin tokens: "Flower Market", "ON Clinic".
_BRAND_TITLE = re.compile(
    r"\b[A-Z][A-Za-z0-9&'.-]*[A-Za-z](?:\s+[A-Z][A-Za-z0-9&'.-]*[A-Za-z0-9])+\b"
)
_PRICE = re.compile(
    r"(?:ціни?|вартість|стоимость)\s+від\s+\d|від\s+\d[\d\s]*\s?(?:грн|₴)|"
    r"\b\d{2,6}\s?(?:грн|₴)\b",
    re.I,
)
_DISCOUNT_WORD = re.compile(r"\bзнижк\w*|\bскидк\w*|\bпромокод|promo\s?code", re.I)
_PUFF = [
    ("leader", re.compile(r"лідер\w*\s+ринку|лидер\w*\s+рынка|утримує\s+позиці|удерживает\s+позиции", re.I)),
    ("years", re.compile(r"\b\d{1,2}\s+(?:років|лет)\s+(?:поспіль|подряд)", re.I)),
    ("catalog", re.compile(r"онлайн-?каталог|катало[гзі]\w*\s+(?:налічує\s+)?(?:близько\s+)?\d{3,}|\d{3,}\s+позицій", re.I)),
]
# Commercial lab / clinic brands in "where to get a test, and what it costs" catalogues.
_LAB_BRAND = re.compile(
    r"\b(?:synevo|сінево|синево|dila|діла|ескулаб|esculab|"
    r"csd(?:\s*lab(?:orator\w*)?)?|iq\s*lab|iqlab|biotek|centro\s*lab|centrolab|"
    r"діасервіс|диасервис|invivo|інвіво|инвиво|он\s*клінік|on\s*clinic|"
    r"medical\s*plaza|helix|гелікс|vitalab|віталаб|dovira|довіра|"
    r"ultralab|ultra\s*lab|дніпролаб|dniprolab|діамеб|diameb|"
    r"new\s*diagnostics)\b",
    re.I,
)
_ADDRESS_LINE = re.compile(r"(?:^|\n)\s*адрес[аеюи]\s*:", re.I)
_NON_COMMERCIAL_HOST = re.compile(
    r"(?:\.gov\.ua|\.gov|\.edu\.ua|\.org\.ua|rada\.gov|diia|t\.me|telegram|facebook\.com|instagram\.com|youtube\.com|youtu\.be|"
    r"tiktok\.com|x\.com|twitter\.com|wikipedia\.org|google\.|apple\.com|ukr\.net|prozorro|mvs|npu|dsns|zakon\.rada)$|"
    r"\.gov\.ua$|\.edu\.ua$",
    re.I,
)

WEAK_THRESHOLD = 4


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("’", "'").replace("ʼ", "'").replace("`", "'")).strip().lower()


def _slug_of(href: str) -> str:
    path = unquote(urlparse(href or "").path or "").rstrip("/")
    seg = path.rsplit("/", 1)[-1].lower()
    seg = re.sub(r"\.(?:html?|php)$", "", seg)
    return _LANG_SUFFIX.sub("", seg)


def _host(url: str) -> str:
    h = (urlparse(url or "").hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _site(host: str) -> str:
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("com", "org", "net", "in", "gov", "edu", "kh", "od", "dp", "kiev", "kyiv"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _walk_ld(obj: Any, out: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("articleSection", "genre") and isinstance(v, (str, list)):
                out.extend([v] if isinstance(v, str) else [x for x in v if isinstance(x, str)])
            elif isinstance(v, (dict, list)):
                _walk_ld(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_ld(v, out)


_FOREIGN_CLASS = re.compile(r"menu|related|widget|sidebar|teaser|popular|recommend|more-news|read-also|footer|header-nav|navbar", re.I)


def _main_article(soup: BeautifulSoup, body: Tag | None) -> Tag | None:
    if body is not None:
        if body.name == "article":
            return body
        anc = body.find_parent("article")
        if anc is not None:
            return anc
    return soup.find(["article", "div"], class_=re.compile(r"^post-\d+$"))


def _foreign(tag: Tag, main: Tag | None) -> bool:
    """True when ``tag`` sits in another story's teaser, a menu, sidebar or footer."""
    for p in tag.parents:
        if main is not None and p is main:
            return False
        if p.name == "article":
            return True
        if p.name in ("nav", "aside", "footer"):
            return True
        cls = " ".join(p.get("class") or []) + " " + (p.get("id") or "")
        if cls.strip() and _FOREIGN_CLASS.search(cls) and "breadcrumb" not in cls.lower():
            return True
    return False


def _story_categories(soup: BeautifulSoup, body: Tag | None, page_url: str) -> list[dict[str, str]]:
    """Section / category / breadcrumb entries that belong to this story (not site navigation)."""
    found: list[dict[str, str]] = []
    main = _main_article(soup, body)

    def add(kind: str, label: str = "", href: str = "") -> None:
        label = _norm(label)[:80]
        href = urljoin(page_url, href) if href else ""
        if (label or href) and not any(f["label"] == label and f["href"] == href for f in found):
            found.append({"kind": kind, "label": label, "href": href})

    for m in soup.find_all("meta"):
        key = (m.get("property") or m.get("name") or "").lower()
        if key in ("article:section", "section", "category", "article:category", "parsely-section", "sailthru.section"):
            add("meta", m.get("content") or "")
    for s in soup.find_all("script", type=lambda t: t and "ld+json" in t.lower()):
        try:
            data = json.loads(s.string or s.get_text() or "")
        except Exception:
            continue
        out: list[str] = []
        _walk_ld(data, out)
        for lab in out:
            add("ld", lab)
    # Breadcrumbs: class/id/aria naming them, or schema.org BreadcrumbList.
    crumbs = soup.select(
        "[class*=breadcrumb], [id*=breadcrumb], nav[aria-label*=breadcrumb i], [itemtype*=BreadcrumbList], .crumbs, .bread-crumbs"
    )
    for c in crumbs[:3]:
        for a in c.find_all("a", href=True)[:8]:
            add("crumb", a.get_text(" ", strip=True), a["href"])
        for li in c.select(".active, [aria-current]")[:2]:
            pass  # the current page title is not a category
    # rel=category links (WordPress), category links in the story's own header/footer.
    for a in soup.find_all("a", href=True, rel=True):
        rel = " ".join(a.get("rel") or []).lower()
        if "category" in rel and not _foreign(a, main):
            add("rel", a.get_text(" ", strip=True), a["href"])
        if "sponsored" in rel and body is not None and a in body.find_all("a"):
            add("sponsored", a.get_text(" ", strip=True), a["href"])
    scope = main or body
    if scope is not None:
        for a in scope.find_all("a", href=True):
            href = a["href"]
            if scope is main and _foreign(a, main):
                continue
            if re.search(r"/(?:category|categories|rubric|rubrics|rubrika|rubriki|section|razdel|kategoriya|kategoriyi|cat)/", href, re.I):
                add("cat", a.get_text(" ", strip=True), href)
    # A "Категорії:" / "Рубрика:" line anywhere on the page with its links.
    for node in soup.find_all(string=re.compile(r"^\s*(?:Категорі[їя]|Категори[ия]|Рубрик[аи]|Розділ|Раздел)\s*:?\s*$", re.I)):
        parent = node.parent
        if parent is None or _foreign(parent, main):
            continue
        for a in parent.find_all("a", href=True)[:5]:
            add("cat", a.get_text(" ", strip=True), a["href"])
        nxt = parent.find_next_sibling()
        if nxt is not None:
            for a in nxt.find_all("a", href=True)[:5]:
                add("cat", a.get_text(" ", strip=True), a["href"])
    # WordPress post classes: <article class="post-123 ... category-reklama">.
    post = main
    if post is not None:
        for cls in post.get("class") or []:
            if cls.startswith("category-"):
                add("class", "", "/category/" + cls[len("category-"):])
            elif cls in ("sponsored", "advertorial", "promo", "partner", "is-sponsored", "post-sponsored"):
                add("class", cls)
    return found


def scan_ad_markers(soup: BeautifulSoup, body: Tag | None, page_url: str) -> dict[str, Any]:
    """Page-level evidence; called by the extractor before the body is cleaned."""
    cats = _story_categories(soup, body, page_url)
    strong: list[str] = []
    weak: list[str] = []
    for c in cats:
        if c["kind"] == "sponsored":
            strong.append("rel=sponsored")
            continue
        label, slug = c["label"], _slug_of(c["href"])
        if c["kind"] == "crumb" and c["href"] and _host(c["href"]) != _host(page_url):
            continue
        if label and _LABEL_STRONG.search(label) and len(label) <= 60:
            strong.append(f"{c['kind']}={label}")
        elif slug and _SLUG_STRONG.fullmatch(slug):
            strong.append(f"{c['kind']}=/{slug}")
        elif (label and _LABEL_WEAK.search(label)) or (slug and _SLUG_WEAK.fullmatch(slug)):
            weak.append(f"{c['kind']}={label or slug}")
    # Machine-readable section alone (meta / JSON-LD) is not trusted: slk.kh.ua
    # stamps "Новини компаній" on every NewsArticle. It needs a visible marker
    # (breadcrumb, category link, label, URL) to be strong; otherwise it is weak.
    if strong and all(x.split("=", 1)[0] in ("meta", "ld") for x in strong):
        weak = strong + weak
        strong = []
    dirs = [unquote(s).lower() for s in (urlparse(page_url).path or "").strip("/").split("/")[:-1]]
    for d in dirs:
        if _URL_DIR_STRONG.fullmatch(_LANG_SUFFIX.sub("", d)):
            strong.append(f"url=/{d}/")
    if body is not None:
        text = body.get_text("\n", strip=True)
        if _STANDALONE_LABEL.search(text) or _BODY_LABEL.search(text[:600]) or _BODY_LABEL.search(text[-700:]):
            m = _STANDALONE_LABEL.search(text) or _BODY_LABEL.search(text[:600]) or _BODY_LABEL.search(text[-700:])
            strong.append("label=" + _norm(m.group(0))[:40])
    return {
        "strong": list(dict.fromkeys(strong))[:6],
        "weak": list(dict.fromkeys(weak))[:4],
        "categories": [c["label"] or _slug_of(c["href"]) for c in cats][:8],
    }


def _links(html: str) -> list[str]:
    if not html or "<a" not in html:
        return []
    return [a.get("href") or "" for a in BeautifulSoup(html, "lxml").find_all("a", href=True)]


def _latin_title_tokens(title: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", title or "")


def _brand_in_title(title: str) -> bool:
    return bool(_BRAND_TITLE.search(title or ""))


def _brand_matches_hosts(title: str, hosts: list[str]) -> bool:
    """True when a Latin title token also appears in an outbound shop host."""
    tokens = [t.lower() for t in _latin_title_tokens(title) if len(t) >= 4]
    if not tokens or not hosts:
        return False
    for host in hosts:
        compact = host.lower().replace("-", "")
        for tok in tokens:
            if tok in compact or tok in host.lower():
                return True
    return False


def text_score(item: dict[str, Any]) -> tuple[int, list[str]]:
    """Weak, text-only evidence. Returns (score, notes)."""
    title = item.get("title") or ""
    text = item.get("content_text") or ""
    url = item.get("canonical_url") or ""
    own = _site(_host(url)) if url else ""
    score, notes = 0, []

    tracked, ext_sites = set(), Counter()
    for href in _links(item.get("content_html") or ""):
        h = _host(href)
        if not h or (own and _site(h) == own) or _NON_COMMERCIAL_HOST.search(h):
            continue
        ext_sites[_site(h)] += 1
        q = parse_qs(urlparse(href).query)
        if any(k.lower() in ("utm_campaign", "utm_source", "utm_medium", "gclid", "fbclid", "ref", "aff", "affiliate") for k in q):
            tracked.add(_site(h))
    if tracked:
        # Some newsrooms tag every outbound link (sq.com.ua -> ukrinform?utm_...), so alone it is weak.
        score += 1
        notes.append("utm=" + ",".join(sorted(tracked))[:40])
    if ext_sites and ext_sites.most_common(1)[0][1] >= 2:
        site, n = ext_sites.most_common(1)[0]
        # Three or more links to the same shop is typical of a write-up-as-ad.
        score += 2 if n >= 3 else 1
        notes.append(f"links={site}x{n}")
    if _brand_matches_hosts(title, list(ext_sites)):
        score += 1
        notes.append("title=brand-host")

    cta = [name for name, rx in _CTA if rx.search(text)]
    if cta:
        score += min(3, len(cta))
        notes.append("cta=" + "+".join(cta))
    if _TITLE_GUIDE.search(title):
        score += 2 if _COMMERCIAL_NOUN.search(title) else 1
        notes.append("title=guide")
    if _brand_in_title(title):
        score += 1
        notes.append("title=brand")
    if _FOUNDING_YEAR.search(title):
        # A founding year in the headline is a company-profile tell, but real
        # news also uses it ("завод, заснований у 1932 році, під обстрілом").
        # Only the stronger form (brand or a commercial noun in the title) gets +2.
        score += 2 if (_brand_in_title(title) or _COMMERCIAL_NOUN.search(title)) else 1
        notes.append("title=founded")
    elif _FOUNDING_YEAR.search(text):
        score += 1
        notes.append("founded")
    puff = [name for name, rx in _PUFF if rx.search(text)]
    if puff:
        score += min(2, len(puff))
        notes.append("puff=" + "+".join(puff))
    phones = len(_PHONE.findall(text))
    if phones >= 1 and cta:
        score += 1
        notes.append("phone")
    # Density of commercial cues (price, discount wording, extra phone) that
    # individually are too common in real news to count alone.
    density = 0
    if phones >= 2:
        density += 1
    if _PRICE.search(text):
        density += 1
    if _DISCOUNT_WORD.search(title) or _DISCOUNT_WORD.search(text):
        density += 1
    if density >= 2:
        score += 1
        notes.append(f"density={density}")
    catalog, catalog_note = _service_catalog(text)
    if catalog:
        score += catalog
        notes.append(catalog_note)
    return score, notes


def _service_catalog(text: str) -> tuple[int, str | None]:
    """A multi-provider price list (labs, clinics) is a service advertorial."""
    if not text:
        return 0, None
    brands = len(_LAB_BRAND.findall(text))
    addresses = len(_ADDRESS_LINE.findall(text))
    phones = len(_PHONE.findall(text))
    prices = len(_PRICE.findall(text))
    if (brands >= 2 or addresses >= 2) and (prices >= 2 or phones >= 2):
        return 2, f"catalog=brands{brands}+addr{addresses}+price{prices}+phone{phones}"
    if brands >= 2 and prices >= 1:
        return 1, f"labs={brands}"
    return 0, None


# Commercial passenger-carrier route promos (pushkinska.net published "Одеса —
# Мюнхен автобусом: FlixBus запустив рейс … — розклад і дні відправлення" as a
# regular Odesa news item). Such pieces carry no ad label and none of the usual
# sales wording: they sell the route with a ticket price in euros, a
# stop-by-stop timetable, departure days, baggage terms and "перед покупкою
# квитка" advice. A carrier route launch / new service plus at least two of
# those commercial signals is treated as an advertorial. State and municipal
# transport news (Укрзалізниця, city buses, trams, trolleybuses, social routes)
# is excluded.
_CARRIER_RE = re.compile(
    r"перевізник|перевозчик|авіакомпан|авиакомпан|авіаперевізник|лоукост|low-?cost|"
    r"автобусн\w*\s+(?:компан|оператор)|"
    r"\b[A-Z][A-Za-z]*[Bb]us\b|\bFlix\w*|\bEcolines\b|\bEuroclub\b|\bInfobus\b|\bLikeBus\b|"
    r"\bWizz\s?Air\b|\bRyanair\b|\bSkyUp\b"
)
_ROUTE_LAUNCH_RE = re.compile(
    r"запуст\w*|запуск\w*|відкри\w*|старту\w*|поча\w*\s+(?:курсувати|возити|виконувати)|"
    r"віднови\w*\s+(?:рейс|маршрут|сполучення)|"
    r"нов\w*\s+(?:рейс|маршрут|напрям\w*|сполученн\w*|ліні\w*)|прям\w*\s+(?:рейс|сполученн\w*|маршрут)|"
    r"без\s+пересадок|возит\w*\s+пасажир|курсуватим\w*|ходитиме|їздитиме|літатиме|виконуватиме\s+рейс",
    re.I,
)
_ROUTE_WORD_RE = re.compile(r"рейс|маршрут|сполученн|напрям|ліні[яїю]\b|автобус|потяг|літак", re.I)
_PUBLIC_TRANSPORT_RE = re.compile(
    r"укрзалізниц|українськ\w*\s+залізниц|\bУЗ\b|комунальн|муніципальн|міськрад|міськ\w*\s+рад|виконком|"
    r"громадськ\w*\s+транспорт|соціальн\w*\s+(?:автобус|маршрут|рейс)|трамва|тролейбус|\bметро\b|евакуаційн|"
    r"облдержадміністрац|\bОВА\b|\bМВА\b",
    re.I,
)
_CARRIER_SIGNALS = {
    "price": re.compile(
        r"\d[\d\s.,]*\s*(?:€|євро|\beur\b|\$|\busd\b|грн\b|грив|₴|злотих|\bzł\b|леїв)", re.I),
    "days": re.compile(
        r"що(?:понеділка|вівторка|середи|четверга|п['’ʼ]ятниці|суботи|неділі)|дн[ія]\s+відправленн|щодня|щоденно|"
        r"\d+\s+раз\w*\s+на\s+(?:тиждень|день|добу)|раз\w*\s+на\s+(?:тиждень|день)|щотижня",
        re.I),
    "baggage": re.compile(r"багаж|ручн\w*\s+поклаж|валіз", re.I),
    "booking": re.compile(
        r"перед\s+(?:покупкою|придбанням|бронюванням)\s+квитк|купити\s+квит|придбати\s+квит|забронювати|"
        r"бронюванн\w*\s+квитк|квитк\w*\s+(?:можна\s+)?(?:купити|придбати|забронювати)|продаж\w*\s+квитк|"
        r"вартіст\w*\s+квитк|цін\w*\s+(?:на\s+)?квит",
        re.I),
}
_CLOCK_RE = re.compile(r"\b\d{1,2}[:.]\d{2}\b")
CARRIER_MIN_SIGNALS = 2


def carrier_route_signals(title: str, text: str) -> list[str]:
    full = (title or "") + "\n" + (text or "")
    out = [k for k, rx in _CARRIER_SIGNALS.items() if rx.search(full)]
    # A stop-by-stop timetable lists several departure times.
    if len(_CLOCK_RE.findall(text or "")) >= 4:
        out.append("timetable")
    return sorted(out)


def carrier_route_promo(item: dict[str, Any]) -> str:
    """Non-empty reason when the story is a commercial carrier's route promo."""
    title = item.get("title") or ""
    text = item.get("content_text") or ""
    full = title + "\n" + text
    if not _CARRIER_RE.search(full):
        return ""
    if not (_ROUTE_LAUNCH_RE.search(title) or _ROUTE_LAUNCH_RE.search(text[:600])):
        return ""
    if not _ROUTE_WORD_RE.search(title):
        return ""
    if _PUBLIC_TRANSPORT_RE.search(title) or len(_PUBLIC_TRANSPORT_RE.findall(full)) >= 2:
        return ""
    signals = carrier_route_signals(title, text)
    if len(signals) < CARRIER_MIN_SIGNALS:
        return ""
    return "advertorial:carrier_route=" + "+".join(signals)


def advertorial_reason(item: dict[str, Any]) -> str:
    """Non-empty reason when the story is a paid / promotional piece."""
    markers = item.get("ad_markers")
    if isinstance(markers, str):
        try:
            markers = json.loads(markers)
        except Exception:
            markers = None
    markers = markers if isinstance(markers, dict) else {}
    strong = list(markers.get("strong") or [])
    # Leading «Реклама» / «Партнерський матеріал» labels in the raw title are
    # strong evidence. Detect them before any later title-badge stripping.
    if not any(str(s).startswith("title-badge=") for s in strong):
        from newsfeed.title_badges import leading_ad_title_badges
        for badge in leading_ad_title_badges(item.get("title") or ""):
            strong.append(f"title-badge={badge}")
    if strong:
        return "advertorial:" + ";".join(strong[:3])
    score, notes = text_score(item)
    if markers.get("weak"):
        # Press-release rubric or an uncorroborated meta / JSON-LD section: a nudge only.
        score += 1
        notes.insert(0, ";".join(markers["weak"][:2]))
    if score >= WEAK_THRESHOLD:
        return f"advertorial:score={score};" + ";".join(notes)
    carrier = carrier_route_promo(item)
    if carrier:
        return carrier
    # The outlet promoting itself: a quiz about the source + a subscription /
    # support call or the source's name in the headline (newsfeed/selfpromo.py).
    from newsfeed.selfpromo import selfpromo_reason
    return selfpromo_reason(item)
