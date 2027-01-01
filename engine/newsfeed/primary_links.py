"""Outbound links in Telegram primary-source items (kharkiv-primary, odesa-primary).

The user sells links, so a primary-source item must not carry free outbound links,
and a bare ``https://`` URL alone in a <p> is turned by WordPress into an embed card
(t.me/balakleyamer/42082: ``<p><a href="https://www.dar.gov.ua/">https://www.dar.gov.ua/</a></p>``
became a card with the anchor «Головна»). Applied when the feed is rendered
(feed_write.render_feed), so stored rows (state.db) are cleaned too:

1. trailing channel signature / social footers are dropped: paragraphs made only of
   social / site labels («Telegram Facebook Instagram Website», «Сайт | FB | Inst …»),
   «Офіційні новини Одеси / YouTube-канал Одеси / Офіційний сайт Одеси», «Детальніше — за
   посиланням», and a short signature line naming the channel's own institution
   («Балаклійська міська військова адміністрація») right before such a footer;
2. every other <a> in the body is unwrapped (anchor text kept), except our final
   «Джерело: <a href=t.me/post>» line;
3. a paragraph that is only a URL (or a social post URL the sanitizer turned into an
   oEmbed paragraph) — useful addresses such as dar.gov.ua are KEPT as plain text
   without the scheme («dar.gov.ua»), appended to the preceding paragraph; links to
   social networks / the channel's own socials are dropped;
4. URLs inside a sentence lose the scheme («на сайті securitypolice.com.ua»).
Kept on purpose: the «Джерело:» attribution link, the bare t.me URL of the post
itself (video embed) that telegram.py adds, and YouTube video embeds from the post text.
"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup, NavigableString, Tag

from newsfeed.social_video import TELEGRAM_YT_TEXT_RE, telegram_youtube_video
from newsfeed.telegram import POST_URL_RE, SOURCE_PREFIX

_I = re.IGNORECASE

_SEP = r"(?:[\s|•·,/\\\-–—:;]|\bI\b)*"
_LABEL = (r"(?:telegram|телеграм|facebook|фейсбук|fb|instagram|інстаграм|insta|inst|youtube|ютуб|"
          r"tiktok|тікток|website|web|сайт|viber|вайбер|twitter|threads|whatsapp|x|"
          r"підписатис[ья]|підписуйтесь|subscribe|ig|yt|tt)")
SOCIAL_LABELS_RE = re.compile(rf"^{_SEP}(?:{_LABEL}\b{_SEP})+$", _I)
OFFICIAL_FOOTER_RE = re.compile(
    r"^(?:офіційн\w*\s+(?:сайт|новини|канал|сторінк\w*)|youtube[- ]канал|наш\w*\s+(?:сайт|канал|сторінк\w*)|"
    r"читайте\s+(?:також|нас)|слідкуйте\s+за\s+нами)\b[^.!?]{0,40}$",
    _I,
)
READ_MORE_RE = re.compile(
    r"^(?:детальніше|докладніше|більше|подробиці|читати\s+(?:далі|повністю)|повний\s+текст)\s*[-–—:]?\s*"
    r"(?:за\s+)?(?:посиланням|тут|на\s+сайті|на\s+нашому\s+сайті)\s*[:.]?$",
    _I,
)
_INSTITUTION_RE = re.compile(
    r"адміністрац|військов\w*\s+адмін|\bмва\b|\bова\b|\bрва\b|\bрада\b|\bради\b|поліц|дснс|рятувальник|\bсбу\b|"
    r"прокуратур|водоканал|тепломереж|теплокомуненерго|обленерго|газета|прес-?служб|департамент|управлінн",
    _I,
)

SOCIAL_HOSTS = (
    "t.me", "telegram.me", "telegram.org", "facebook.com", "fb.com", "fb.me", "instagram.com", "youtube.com",
    "youtu.be", "tiktok.com", "twitter.com", "x.com", "viber.com", "threads.net", "whatsapp.com", "wa.me",
    "ok.ru", "vk.com",
)

_URL_IN_TEXT_RE = re.compile(
    r"(?<![\w@./-])(?:https?://|www\.)[^\s<>\"'«»()]+",
    _I,
)
_BARE_URL_TEXT_RE = re.compile(
    r"^(?:https?://|www\.)[^\s<>\"']+$"
    r"|^(?:[a-z0-9-]+\.)+(?:ua|gov|com|org|net|eu|info|me|cc|io)(?:/[^\s<>\"']*)?$", _I)
_TRACKING_RE = re.compile(r"^(?:fbclid|utm_\w+|igsh\w*|_t|_r|gclid|yclid)$", _I)


def is_telegram_item(link: str) -> bool:
    return bool(POST_URL_RE.match((link or "").strip()))


def _post_key(url: str) -> str:
    m = POST_URL_RE.match((url or "").strip())
    return f"{m.group(1).lower()}/{m.group(2)}" if m else ""


def _visible(p: Tag) -> str:
    return " ".join(p.get_text(" ", strip=False).replace("\xa0", " ").split())


def _host(url: str) -> str:
    u = url if "://" in url else "https://" + url
    try:
        h = (urlparse(u).hostname or "").lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def _is_social_host(url: str) -> bool:
    h = _host(url)
    return any(h == s or h.endswith("." + s) for s in SOCIAL_HOSTS)


def plain_address(url: str) -> str:
    """«https://www.dar.gov.ua/» -> «dar.gov.ua»; a path is kept, tracking query dropped."""
    u = (url or "").strip().rstrip(".,;:!?")
    u = re.sub(r"^https?://", "", u, flags=_I)
    u = re.sub(r"^www\.", "", u, flags=_I)
    u = u.split("#", 1)[0]
    if "?" in u:
        base, q = u.split("?", 1)
        keep = [kv for kv in q.split("&") if kv and not _TRACKING_RE.match(kv.split("=", 1)[0])]
        u = base + ("?" + "&".join(keep) if keep else "")
    u = u.rstrip("/")
    try:
        u = unquote(u)
    except Exception:  # noqa: BLE001
        pass
    return u


MAX_PATH_CHARS = 60


_FORM_HOST_RE = re.compile(r"^(?:docs\.google\.com/forms|forms\.gle|forms\.office\.com|forms\.microsoft\.com)(?:/|$)", _I)
_REG_PATH_RE = re.compile(r"regist|signup|sign-up|form|anketa", _I)
_REG_TEXT_RE = re.compile(r"реєстр|зареєстр|записатис|запис|анкет|заявк|подати", _I)


def is_form_or_registration(url: str, context: str = "") -> bool:
    """Google / MS Forms, or a registration page (by URL path or by the anchor / sentence text)."""
    addr = plain_address(url)
    if _FORM_HOST_RE.match(addr):
        return True
    path = addr.partition("/")[2]
    return bool(path and _REG_PATH_RE.search(path)) or bool(context and _REG_TEXT_RE.search(context))


def _form_address(addr: str) -> str:
    """Full Google Form address: «/viewform» and non-essential params dropped (prefill entry.* kept)."""
    host_path, _, query = addr.partition("?")
    if host_path.lower().startswith("docs.google.com/forms"):
        host_path = re.sub(r"/(?:viewform|formResponse)$", "", host_path, flags=_I)
        keep = [kv for kv in query.split("&") if kv.lower().startswith("entry.")]
        query = "&".join(keep)
    return host_path + ("?" + query if query else "")


def readable_address(url: str, context: str = "") -> str:
    """Bare domain + path (no scheme, no www, no tracking query).

    Forms and registration pages (``is_form_or_registration``) are kept in full. Any other
    path longer than ~60 characters is cut at a «/» boundary and ends with «…»; if even the
    first path segment is that long, only the domain is kept.
    """
    addr = plain_address(url)
    if is_form_or_registration(url, context):
        return _form_address(addr)
    host, _, path = addr.partition("/")
    path = path.split("?", 1)[0]
    if not path:
        return host
    if len(path) <= MAX_PATH_CHARS:
        return f"{host}/{path}"
    kept = ""
    for seg in path.split("/"):
        cand = f"{kept}/{seg}" if kept else seg
        if len(cand) > MAX_PATH_CHARS:
            break
        kept = cand
    return f"{host}/{kept}/…" if kept else host


def _anchor_is_address(text: str, href: str) -> bool:
    """True when the visible anchor text already is the link's address (e.g. «di.gov.ua»)."""
    t = " ".join((text or "").split())
    if not t or " " in t or not _BARE_URL_TEXT_RE.match(t):
        return False
    return _host(t) == _host(href)



def _top_blocks(body: Tag) -> list:
    return [c for c in body.children if isinstance(c, Tag) or (isinstance(c, NavigableString) and str(c).strip())]


def _is_attribution(p, post_key: str) -> bool:
    return isinstance(p, Tag) and p.name == "p" and _visible(p).startswith(SOURCE_PREFIX)


def _is_image_only(p) -> bool:
    return isinstance(p, Tag) and p.find("img") is not None and not _visible(p)


def _is_own_embed(p, post_key: str) -> bool:
    if not isinstance(p, Tag) or p.name != "p" or p.find(["a", "img"]):
        return False
    t = _visible(p)
    return bool(post_key) and bool(POST_URL_RE.match(t)) and _post_key(t) == post_key


def _only_url(p) -> str:
    """The URL if the paragraph's visible text is only one URL, else ''.

    Returns the href when the paragraph is a link whose text is that URL, else the text.
    """
    if not isinstance(p, Tag) or p.name != "p" or p.find("img"):
        return ""
    t = _visible(p)
    if not t or " " in t or not _BARE_URL_TEXT_RE.match(t):
        return ""
    links = p.find_all("a")
    if len(links) == 1 and links[0].get("href", "").startswith(("http://", "https://")):
        href = links[0]["href"].strip()
        if plain_address(href).lower() == plain_address(t).lower():
            return href
    return t


_TRAILING_DOMAIN_RE = re.compile(
    r"[\s|•·,/]*\b(?:https?://)?(?:www\.)?(?:[a-z0-9-]+\.)+(?:ua|gov|com|org|net|eu|info)\b/?\s*$", _I)


def _strip_trailing_domain(t: str) -> str:
    """«Telegram | Facebook | di.gov.ua» -> «Telegram | Facebook |» (only if something precedes)."""
    out = _TRAILING_DOMAIN_RE.sub("", t or "")
    return out if out.strip(" |•·,/-–—:;") else t



def _is_footer_line(p) -> bool:
    if not isinstance(p, Tag) or p.name != "p" or p.find("img"):
        return False
    t = _visible(p)
    if not t:
        return False
    if SOCIAL_LABELS_RE.match(t) or SOCIAL_LABELS_RE.match(_strip_trailing_domain(t)) \
            or OFFICIAL_FOOTER_RE.match(t) or READ_MORE_RE.match(t):
        return True
    u = _only_url(p)
    return bool(u) and _is_social_host(u)


def _is_signature(p, source_label: str) -> bool:
    """Short line naming an institution (the channel's own), e.g. «Балаклійська міська військова адміністрація»."""
    if not isinstance(p, Tag) or p.name != "p" or p.find(["img", "a"]):
        return False
    t = _visible(p)
    if not t or len(t) > 90 or len(t.split()) > 9 or re.search(r"[.!?:;,]$", t):
        return False
    if not _INSTITUTION_RE.search(t):
        return False
    strong = p.find(["strong", "b"])
    if strong is not None and " ".join(strong.get_text(" ").split()) == t:
        return True
    # Not bold: only when it names the same institution as the channel label.
    words = {w.lower().strip("«»\"'(),.") for w in t.split() if len(w) >= 6}
    label_words = {w.lower().strip("«»\"'(),.") for w in (source_label or "").split() if len(w) >= 6}
    return bool(words & label_words)


def _drop(p) -> None:
    # Also remove the whitespace text node right before it, to avoid blank runs.
    prev = p.previous_sibling
    p.decompose()
    if isinstance(prev, NavigableString) and not str(prev).strip():
        prev.extract()


def _append_text(p: Tag, text: str) -> None:
    cur = _visible(p)
    sep = " " if cur and not cur.endswith((":", "—", "–", "-")) or cur.endswith(":") else " "
    if cur.endswith(":"):
        sep = " "
    p.append(NavigableString(sep + text))


def _strip_scheme_in_text(p: Tag, post_key: str) -> None:
    for node in list(p.find_all(string=True)):
        s = str(node)
        if not _URL_IN_TEXT_RE.search(s):
            continue
        new = _URL_IN_TEXT_RE.sub(lambda m: plain_address(m.group(0)), s)
        if new != s:
            node.replace_with(NavigableString(new))


def _insert_address_after(node, addr: str) -> None:
    """Put « (addr)» right after ``node``; a punctuation mark right after the anchor moves behind it."""
    piece = f"({addr})"
    nxt = node.next_sibling
    if isinstance(nxt, NavigableString):
        s = str(nxt)
        m = re.match(r"^([.,;:!?]+)(\s*)", s)
        if m:
            nxt.replace_with(NavigableString(s[m.end(1):]))
            node.insert_after(NavigableString(" " + piece + m.group(1)))
            return
    prev_txt = str(node) if isinstance(node, NavigableString) else node.get_text()
    sep = "" if prev_txt.endswith((" ", "\xa0", "(", "«", "\n")) else " "
    node.insert_after(NavigableString(sep + piece))



_YT_PROMO_RE = re.compile(
    r"^\W*(?:підпис(?:ат|у)|підпиш|подпис(?:ат|ы|ыв)|subscribe|приєднуйтес|долучайтес|"
    r"наш(?:і|их|ому)?\s+(?:новини|канали|сторінки|соцмережі|соціальні|youtube|ютуб)|"
    r"наш\s+(?:\w+\s+)?(?:канал|youtube|ютуб|сайт)|"
    r"ми\s+(?:в|у)\s+соц|читайте\s+нас|дивіться\s+нас|слідкуйте\s+за\s+нами|follow\s+us|"
    r"youtube[- ]канал|ютуб[- ]канал)",
    _I,
)


def _vid(url: str) -> str:
    return url.split("v=", 1)[1].split("&", 1)[0] if "v=" in url else ""


def _yt_footer_block(block) -> bool:
    """Channel footer / subscription line. A standalone YouTube video is not a footer."""
    if not isinstance(block, Tag):
        return False
    t = _visible(block)
    if not t:
        return False
    if TELEGRAM_YT_TEXT_RE.fullmatch(t) and telegram_youtube_video(t):
        return False
    if _YT_PROMO_RE.search(t) and len(t) <= 250:
        return True
    rest = TELEGRAM_YT_TEXT_RE.sub(" ", t)
    rest = re.sub(r"(?:https?://|www\.)\S+", " ", rest)
    rest = " ".join(rest.split())
    if not rest:
        return False
    rest = _strip_trailing_domain(rest)
    return bool(SOCIAL_LABELS_RE.match(rest) or OFFICIAL_FOOTER_RE.match(rest) or READ_MORE_RE.match(rest))


def telegram_youtube_videos(html: str, post_url: str = "") -> list[str]:
    """YouTube videos linked in a Telegram post's body, excluding channel footers.

    Called on the stored HTML before sanitizing, while footer links are still in their
    original paragraphs (sanitize_feed_html turns video links into separate paragraphs).
    """
    if not html or not re.search(r"youtu", html, re.I):
        return []
    soup = BeautifulSoup(html, "lxml")
    body = soup.body or soup
    post_key = _post_key(post_url)
    out: list[str] = []
    seen: set[str] = set()

    def add(raw: str, node) -> None:
        video = telegram_youtube_video(raw)
        if not video or _vid(video) in seen:
            return
        block = node.parent if isinstance(node, NavigableString) else node
        while isinstance(block, Tag) and block is not body and block.name not in {"p", "li", "blockquote"}:
            block = block.parent
        if not isinstance(block, Tag) or block is body:
            block = _top_block(node, body)
        if _is_attribution(block, post_key):
            return
        if _yt_footer_block(block):
            return
        # «Підписуйтесь на наш канал:» followed by the link on its own line.
        if isinstance(block, Tag) and _visible(block) and (
            telegram_youtube_video(_visible(block)) == video
        ):
            prev = block.find_previous_sibling()
            while isinstance(prev, Tag) and not _visible(prev):
                prev = prev.find_previous_sibling()
            if isinstance(prev, Tag) and _visible(prev).endswith(":") and _YT_PROMO_RE.search(_visible(prev)):
                return
        seen.add(_vid(video))
        out.append(video)

    for node in body.descendants:
        if isinstance(node, Tag):
            if node.name == "a":
                add(node.get("href") or "", node)
            elif node.name == "iframe":
                add(node.get("src") or "", node)
        elif isinstance(node, NavigableString):
            if node.__class__.__name__ != "NavigableString":
                continue
            if node.find_parent(["a", "script", "style"]) is not None:
                continue
            for m in TELEGRAM_YT_TEXT_RE.finditer(str(node)):
                add(m.group(0), node)
    return out


def _top_block(node, body):
    cur = node
    while cur is not None and cur.parent is not None and cur.parent is not body:
        cur = cur.parent
    return cur


def _youtube_embed(p, allowed: set[str]) -> str:
    """Video URL if p is a standalone YouTube video paragraph allowed for this item."""
    if not isinstance(p, Tag) or p.name != "p" or p.find(["img", "iframe"]):
        return ""
    t = _visible(p)
    if not t or " " in t:
        return ""
    video = telegram_youtube_video(t)
    if video and _vid(video) in allowed:
        return video
    return ""


def clean_primary_html(html: str, post_url: str, source_label: str = "", videos: list[str] | None = None) -> str:
    """Remove outbound links / footers from one Telegram primary-source item (see module doc)."""
    if not html or "<" not in html:
        return html
    post_key = _post_key(post_url)
    if videos is None:
        videos = telegram_youtube_videos(html, post_url)
    allowed = {_vid(v) for v in videos}
    soup = BeautifulSoup(html, "lxml")
    body = soup.body or soup

    # Normalize allowed standalone YouTube videos to bare oEmbed paragraphs and drop duplicates.
    kept_videos: set[str] = set()
    for p in list(body.find_all("p")):
        video = _youtube_embed(p, allowed)
        if video:
            if _vid(video) in kept_videos:
                _drop(p)
            else:
                kept_videos.add(_vid(video))
                p.clear()
                p.append(NavigableString(video))

    # --- 1. trailing footers (before our attribution line and the own-post video embed)
    # Walk backwards over the text paragraphs, skipping our attribution line, the own-post
    # video embed and trailing album photos (telegram.py puts extra photos after the text).
    blocks = _top_blocks(body)
    def kept_embed(b) -> bool:
        return _is_own_embed(b, post_key) or bool(_youtube_embed(b, allowed))

    idx = [i for i, b in enumerate(blocks)
           if not (_is_attribution(b, post_key) or kept_embed(b) or _is_image_only(b))]
    k = len(idx)
    dropped_footer = False
    while k > 0 and _is_footer_line(blocks[idx[k - 1]]):
        k -= 1
        dropped_footer = True
    if dropped_footer and k > 0 and _is_signature(blocks[idx[k - 1]], source_label):
        k -= 1
    # Hosts of the channel's own site / socials, taken from the footer links we drop.
    own_hosts: set[str] = set()
    for i in idx[k:]:
        blk = blocks[i]
        if isinstance(blk, Tag):
            for a in blk.find_all("a"):
                h = _host(a.get("href") or "")
                if h and not _is_social_host(h):
                    own_hosts.add(h)
        _drop(blk)

    # --- 2. unwrap links (keep the attribution line); an inline link keeps its address as
    # plain text in parentheses after the anchor text: «до реєстру (ispf.gov.ua/…)».
    for a in list(body.find_all("a")):
        parent_p = a.find_parent("p")
        if parent_p is not None and _is_attribution(parent_p, post_key):
            continue
        href = (a.get("href") or "").strip()
        text = a.get_text(" ", strip=True)
        add = ""
        if href.startswith(("http://", "https://")) and not _is_social_host(href) \
                and _host(href) not in own_hosts and not _anchor_is_address(text, href) \
                and not (parent_p is not None and _only_url(parent_p)):
            ctx = _visible(parent_p) if parent_p is not None else text
            add = readable_address(href, f"{text} {ctx}")
            # Don't repeat an address already written in this paragraph.
            if parent_p is not None and add and add.lower() in _visible(parent_p).lower():
                add = ""
        inner = list(a.contents)
        a.unwrap()
        if add and inner:
            _insert_address_after(inner[-1], add)

    # --- 3. URL-only paragraphs
    for p in list(_top_blocks(body)):
        if not isinstance(p, Tag) or p.name != "p":
            continue
        if _is_attribution(p, post_key) or kept_embed(p) or _is_image_only(p):
            continue
        u = _only_url(p)
        if not u:
            continue
        if _is_social_host(u):
            _drop(p)
            continue
        addr = plain_address(u)
        prev = p.previous_sibling
        while isinstance(prev, NavigableString) and not str(prev).strip():
            prev = prev.previous_sibling
        if (isinstance(prev, Tag) and prev.name == "p" and not _is_image_only(prev)
                and not _is_attribution(prev, post_key) and _visible(prev)):
            _append_text(prev, addr)
            _drop(p)
        else:
            p.clear()
            p.append(NavigableString(addr))

    # --- 4. URLs inside sentences: drop the scheme
    for p in body.find_all(["p", "li", "blockquote"]):
        if _is_attribution(p, post_key) or kept_embed(p):
            continue
        _strip_scheme_in_text(p, post_key)

    # empty paragraphs left by unwrapping
    for p in list(body.find_all("p")):
        if not _visible(p) and p.find("img") is None:
            _drop(p)
    for tag in body.find_all(["strong", "em", "b", "i"]):
        if not tag.get_text(strip=True) and tag.find("img") is None:
            tag.decompose()

    # Plain-text YouTube URLs inside a sentence are not converted by the sanitizer.
    for video in videos:
        if _vid(video) in kept_videos:
            continue
        para = soup.new_tag("p")
        para.string = video
        attribution = next((b for b in reversed(_top_blocks(body)) if _is_attribution(b, post_key)), None)
        if attribution is not None:
            attribution.insert_before(para)
        else:
            body.append(para)
        kept_videos.add(_vid(video))

    out = "".join(str(c) for c in body.children).strip()

    def _restore_yt(mo: re.Match) -> str:
        return f"\n\n<p>{mo.group(1)}</p>\n\n"

    out = re.sub(r"[ \t\n]*<p>\s*(https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}"
                 r"(?:&(?:amp;)?t=[0-9hms]+)?)\s*</p>[ \t\n]*", _restore_yt, out)
    # bs4 drops blank lines between blocks; restore the ones around the own-post video
    # embed (WordPress auto-embeds a bare URL that sits alone in its <p> / on its own line).
    def _restore(mo: re.Match) -> str:
        if post_key and _post_key(mo.group(1)) == post_key:
            return f"\n\n<p>{mo.group(1)}</p>\n\n"
        return mo.group(0)

    out = re.sub(r"[ \t\n]*<p>\s*(https?://t\.me/(?:s/)?[A-Za-z0-9_]+/\d+)\s*</p>[ \t\n]*", _restore, out)
    return out
