"""Replace videos we cannot carry with the social post they came from.

Many sources re-upload a Telegram (or YouTube, Instagram, …) video to their
own server or JS player and cite the original post in the text («Про це
повідомили…», «Відео: …»). The feed cannot reproduce such players, but the
user's WordPress sites turn a bare post URL alone in a paragraph into an
embed widget. So, at the spot where the unreproducible video was, we put the
cited post as ``<p>https://t.me/channel/123</p>`` (plain text, no <a>).

Rules (see README "Відео з соцмереж"):
* Video = <video>, an extraction marker ``data-nf-video`` (JS players and
  unknown video iframes replaced in extract.serialize_body), or a page-level
  marker ``data-nf-video="page"`` (og:video / twitter:player / VideoObject
  with no video in the body).
* Candidates = post-level social URLs in links or plain text of the article:
  t.me/<channel>/<id>, YouTube watch/shorts/youtu.be, Instagram p/reel/tv,
  Facebook videos/reel/posts/watch/share, fb.watch, X/Twitter status,
  TikTok video, Threads post. Channel homepages never qualify.
* Each video takes an unused candidate that is near it (within NEAR_BLOCKS
  blocks, or CREDIT_BLOCKS when the line mentions video); among those Telegram
  wins, then distance. A far candidate is used only when it is the article's
  single social post. At most MAX_LINKS per article. A URL that is already a
  bare embed paragraph is never added again. Videos without a candidate stay
  as they are.
* Page-level marker: only when nothing reproducible (no oEmbed paragraph, no
  video) is in the body, only video-capable platforms, inserted after the
  first text paragraph.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote, urlparse

from bs4 import BeautifulSoup, NavigableString, Tag

MAX_LINKS = 2
# Candidates within this many blocks of the video (or in a credit line that
# mentions video) count as "near"; among near ones Telegram wins, then distance.
NEAR_BLOCKS = 3
# A credit line that mentions video («Відео: …», «показали») may sit a bit further.
CREDIT_BLOCKS = 8
MARKER_ATTR = "data-nf-video"

_TG_RESERVED = {"c", "s", "joinchat", "addstickers", "addemoji", "share", "iv", "proxy", "socks", "login", "addlist", "boost", "setlanguage", "bg", "invoice"}
_URL_IN_TEXT_RE = re.compile(r"(?:https?://)?(?:www\.|m\.)?(?:t\.me|telegram\.me|youtu\.be|youtube\.com|instagram\.com|facebook\.com|fb\.watch|x\.com|twitter\.com|tiktok\.com|threads\.net|threads\.com)/[^\s<>\"'«»,;)]+", re.I)
_PROMO_RE = re.compile(r"підпис|підпиш|subscribe|наш(?:ому|ім)?\s+(?:telegram|телеграм|канал)|приєдну|долуча|читайте нас|stay tuned", re.I)
_VIDEO_CREDIT_RE = re.compile(r"відео|video|кадр|ролик|запис(?:ом|у)?\s|footage|видео|опублікува|показа", re.I)
_YT_RE = re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:embed/|shorts/|live/|watch\?(?:.*&)?v=)|youtu\.be/)([A-Za-z0-9_-]{11})", re.I)

# Lower is better when distances tie.
PLATFORM_RANK = {"telegram": 0, "youtube": 1, "tiktok": 2, "instagram": 3, "facebook": 4, "twitter": 5, "threads": 6}
VIDEO_PLATFORMS = {"telegram", "youtube", "tiktok", "instagram", "facebook"}


_REDIRECT_HOSTS = {"l.instagram.com", "l.facebook.com", "lm.facebook.com"}


def unwrap_social_redirect(url: str) -> str:
    """Decode percent-encoding and unwrap l.instagram.com / l.facebook.com wrappers."""
    text = (url or "").strip().replace("&amp;", "&")
    if not text:
        return ""
    for _ in range(4):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    seen: set[str] = set()
    for _ in range(4):
        if not text or text in seen:
            break
        seen.add(text)
        raw = text
        if not re.match(r"^[a-z][a-z0-9+.-]*://", raw, re.I):
            if raw.startswith("//"):
                raw = "https:" + raw
            else:
                break
        try:
            parsed = urlparse(raw)
        except ValueError:
            break
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host not in _REDIRECT_HOSTS:
            return raw
        qs = parse_qs(parsed.query)
        target = ""
        for key in ("u", "url", "href", "redirect", "next"):
            if qs.get(key) and qs[key][0].strip():
                target = qs[key][0].strip()
                break
        if not target:
            return raw
        text = unquote(target).strip()
    return text


def normalize_social_post_url(url: str) -> tuple[str, str] | None:
    """Return (platform, canonical post URL) for a post-level social URL, else None."""
    url = unwrap_social_redirect(url)
    if not url:
        return None
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        if url.startswith("//"):
            url = "https:" + url
        else:
            url = "https://" + url
    try:
        p = urlparse(url)
    except ValueError:
        return None
    host = (p.hostname or "").lower()
    for prefix in ("www.", "m.", "mobile.", "web."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    parts = [x for x in (p.path or "").split("/") if x]

    if host in {"t.me", "telegram.me", "telegram.dog"}:
        if parts and parts[0].lower() == "s":
            parts = parts[1:]
        if len(parts) >= 2 and parts[0].lower() not in _TG_RESERVED and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", parts[0]) and parts[1].isdigit():
            return "telegram", f"https://t.me/{parts[0]}/{parts[1]}"
        return None

    if host in {"youtube.com", "youtu.be", "youtube-nocookie.com", "music.youtube.com"}:
        m = _YT_RE.search(url)
        if m:
            return "youtube", f"https://www.youtube.com/watch?v={m.group(1)}"
        return None

    if host == "instagram.com":
        if len(parts) >= 2 and parts[0].lower() in {"p", "reel", "reels", "tv"} and re.fullmatch(r"[A-Za-z0-9_-]{5,}", parts[1]):
            kind = "reel" if parts[0].lower() in {"reel", "reels"} else parts[0].lower()
            return "instagram", f"https://www.instagram.com/{kind}/{parts[1]}/"
        # instagram.com/<user>/p/<code>/ and /<user>/reel/<code>/
        if len(parts) >= 3 and parts[1].lower() in {"p", "reel", "reels", "tv"}:
            kind = "reel" if parts[1].lower() in {"reel", "reels"} else parts[1].lower()
            return "instagram", f"https://www.instagram.com/{kind}/{parts[2]}/"
        return None

    if host == "fb.watch":
        if parts and re.fullmatch(r"[A-Za-z0-9_-]{4,}", parts[0]):
            return "facebook", f"https://fb.watch/{parts[0]}/"
        return None

    if host in {"facebook.com", "fb.com"}:
        qs = parse_qs(p.query)
        if parts[:1] == ["plugins"] and qs.get("href"):
            return normalize_social_post_url(unquote(qs["href"][0]))
        low = [x.lower() for x in parts]
        if low[:1] == ["watch"] and qs.get("v") and qs["v"][0].isdigit():
            return "facebook", f"https://www.facebook.com/watch/?v={qs['v'][0]}"
        if low[:1] == ["reel"] and len(parts) >= 2 and parts[1].isdigit():
            return "facebook", f"https://www.facebook.com/reel/{parts[1]}"
        if low[:1] == ["share"] and len(parts) >= 3 and low[1] in {"v", "r", "p"}:
            return "facebook", f"https://www.facebook.com/share/{low[1]}/{parts[2]}/"
        if low[:1] == ["permalink.php"] and qs.get("story_fbid") and qs.get("id"):
            return "facebook", f"https://www.facebook.com/permalink.php?story_fbid={qs['story_fbid'][0]}&id={qs['id'][0]}"
        for i, seg in enumerate(low[:-1]):
            if seg in {"videos", "posts", "reel"} and i >= 1:
                ident = parts[i + 1]
                if re.fullmatch(r"(?:pfbid)?[A-Za-z0-9_-]{6,}", ident):
                    return "facebook", "https://www.facebook.com/" + "/".join(parts[: i + 2])
        return None

    if host in {"x.com", "twitter.com"}:
        if len(parts) >= 3 and parts[1].lower() in {"status", "statuses"} and parts[2].isdigit():
            return "twitter", f"https://twitter.com/{parts[0]}/status/{parts[2]}"
        return None

    if host == "tiktok.com":
        if len(parts) >= 3 and parts[0].startswith("@") and parts[1] == "video" and parts[2].isdigit():
            return "tiktok", f"https://www.tiktok.com/{parts[0]}/video/{parts[2]}"
        return None

    if host in {"threads.net", "threads.com"}:
        if len(parts) >= 3 and parts[0].startswith("@") and parts[1] == "post":
            return "threads", f"https://www.threads.net/{parts[0]}/post/{parts[2]}"
        return None
    return None


def _bare_paragraph(url: str) -> Tag:
    p = BeautifulSoup("", "lxml").new_tag("p")
    p.string = url
    return p


def bare_url_paragraphs(body: Tag) -> set[str]:
    """Canonical social URLs already present as a bare URL alone in a <p>."""
    found: set[str] = set()
    for p in body.find_all("p"):
        if p.find(True):
            continue
        text = p.get_text(strip=True)
        if re.fullmatch(r"https?://\S+", text or ""):
            norm = normalize_social_post_url(text)
            found.add(norm[1] if norm else text)
    return found


def _block_of(node) -> Tag | None:
    cur = node if isinstance(node, Tag) else node.parent
    while isinstance(cur, Tag):
        if cur.name in {"p", "li", "figure", "figcaption", "blockquote", "h2", "h3", "h4", "h5", "h6", "td", "div", "section"}:
            return cur
        cur = cur.parent
    return None


_POS_BLOCKS = {"p", "li", "figure", "blockquote", "h2", "h3", "h4", "h5", "h6", "video", "iframe", "table", "ul", "ol"}


def block_positions(body: Tag) -> dict[int, int]:
    """id(node) -> index of the last block element opened at or before it."""
    pos: dict[int, int] = {}
    counter = 0
    for node in body.descendants:
        if isinstance(node, Tag) and (node.name in _POS_BLOCKS or node.has_attr(MARKER_ATTR)):
            counter += 1
        pos[id(node)] = counter
    return pos


def _candidates(body: Tag, skip_nodes: list[Tag]) -> list[dict]:
    """Social post URLs in document order with their block position."""
    out: list[dict] = []
    order = block_positions(body)

    def inside_skip(node) -> bool:
        cur = node
        while cur is not None:
            if any(cur is s for s in skip_nodes):
                return True
            cur = cur.parent
        return False

    def add(raw: str, node) -> None:
        norm = normalize_social_post_url(raw)
        if not norm or inside_skip(node):
            return
        block = _block_of(node)
        context = block.get_text(" ", strip=True) if block is not None else ""
        if _PROMO_RE.search(context):
            return
        out.append({
            "platform": norm[0],
            "url": norm[1],
            "pos": order.get(id(node), 0),
            "credit": bool(_VIDEO_CREDIT_RE.search(context)),
        })

    for a in body.find_all("a"):
        add(a.get("href") or "", a)
    for s in body.find_all(string=True):
        if not isinstance(s, NavigableString) or s.find_parent("a") is not None:
            continue
        if s.parent is not None and s.parent.name in {"script", "style"}:
            continue
        for m in _URL_IN_TEXT_RE.finditer(str(s)):
            add(m.group(0), s)
    return out


def _widget_wrapper(tag: Tag) -> Tag:
    """The wrapper that holds only this video (e.g. WordPress div.wp-video)."""
    target = tag
    while isinstance(target.parent, Tag) and target.parent.name in {"div", "figure", "p", "span", "section"}:
        parent = target.parent
        others = [c for c in parent.children if c is not target and not (isinstance(c, NavigableString) and not str(c).strip())]
        if others:
            break
        target = parent
    return target


def _first_text_paragraph(body: Tag) -> Tag | None:
    for p in body.find_all("p"):
        if len(p.get_text(" ", strip=True)) >= 40 and not p.find_parent(["blockquote", "figure"]):
            return p
    return None


def has_reproducible_video(body: Tag) -> bool:
    for p in body.find_all("p"):
        if not p.find(True) and normalize_social_post_url(p.get_text(strip=True)):
            return True
    for iframe in body.find_all("iframe"):
        if normalize_social_post_url(iframe.get("src") or "") or re.search(r"vimeo\.com|youtube", iframe.get("src") or "", re.I):
            return True
    return False


def replace_unreproducible_videos(body: Tag, max_links: int = MAX_LINKS) -> list[str]:
    """Swap <video>/markers for bare social post URLs. Returns the URLs inserted."""
    videos = [v for v in body.find_all(["video"]) if v.parent is not None]
    markers = [m for m in body.find_all(attrs={MARKER_ATTR: True})]
    page_markers = [m for m in markers if (m.get(MARKER_ATTR) or "") == "page"]
    in_body = videos + [m for m in markers if m not in page_markers]
    # Video tags nested inside a marker count once.
    in_body = [v for v in in_body if not any(v is not o and o in v.parents for o in in_body)]
    order = block_positions(body)
    seq = {id(n): i for i, n in enumerate(body.descendants)}
    in_body.sort(key=lambda t: seq.get(id(t), 0))

    inserted: list[str] = []
    existing = bare_url_paragraphs(body)
    cands = [c for c in _candidates(body, in_body) if c["url"] not in existing]
    distinct = {c["url"] for c in cands}

    def pick(pos: int, video_only: bool) -> dict | None:
        pool = [c for c in cands if c["url"] not in existing and c["url"] not in inserted]
        if video_only:
            pool = [c for c in pool if c["platform"] in VIDEO_PLATFORMS]
        if not pool:
            return None
        def near(c: dict) -> bool:
            dist = abs(c["pos"] - pos)
            return dist <= NEAR_BLOCKS or (c["credit"] and dist <= CREDIT_BLOCKS)

        close = [c for c in pool if near(c)]
        if not close:
            # A far-away link is only trusted when it is the article's single
            # social post (a one-story article citing its source). In digests
            # and live blogs a distant link usually belongs to another story.
            if len(distinct) != 1:
                return None
            close = pool
        return min(close, key=lambda c: (PLATFORM_RANK.get(c["platform"], 9), abs(c["pos"] - pos)))

    for video in in_body:
        if len(inserted) >= max_links:
            break
        best = pick(order.get(id(video), 0), video_only=False)
        if best is None:
            continue
        target = _widget_wrapper(video)
        p = _bare_paragraph(best["url"])
        target.replace_with(p)
        inserted.append(best["url"])

    if page_markers and not in_body and not inserted and not has_reproducible_video(body):
        best = pick(0, video_only=True)
        if best is not None:
            anchor = _first_text_paragraph(body)
            p = _bare_paragraph(best["url"])
            if anchor is not None:
                anchor.insert_after(p)
            else:
                body.insert(0, p)
            inserted.append(best["url"])

    for m in body.find_all(attrs={MARKER_ATTR: True}):
        m.decompose()
    return inserted


def convert_social_widgets(body: Tag) -> None:
    """Telegram post widgets (script/blockquote/div with data-telegram-post) → bare t.me URL.

    Must run before <script> tags are stripped, or the widget is lost.
    """
    for tag in list(body.find_all(attrs={"data-telegram-post": True})):
        if tag.parent is None:
            continue
        norm = normalize_social_post_url("https://t.me/" + (tag.get("data-telegram-post") or "").strip("/"))
        if not norm:
            tag.decompose()
            continue
        target = _widget_wrapper(tag)
        target.replace_with(_bare_paragraph(norm[1]))
    for bq in list(body.find_all("blockquote")):
        classes = " ".join(bq.get("class") or []).lower()
        if "telegram-post" not in classes or bq.parent is None:
            continue
        for a in bq.find_all("a"):
            norm = normalize_social_post_url(a.get("href") or "")
            if norm and norm[0] == "telegram":
                _widget_wrapper(bq).replace_with(_bare_paragraph(norm[1]))
                break


TELEGRAM_YT_TEXT_RE = re.compile(
    r"(?<![\w@./:%-])(?:https?://|//)?(?:[\w-]+\.)*(?:youtube\.com|youtu\.be)/[^\s<>\"'«»]+",
    re.I,
)


def telegram_youtube_video(url: str) -> str:
    """Canonical watch URL of an actual YouTube video; channel / playlist pages return ''."""
    u = (url or "").strip().rstrip(".,;:!?)]}")
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    elif not re.match(r"^https?://", u, re.I):
        if "://" in u:
            return ""
        u = "https://" + u
    try:
        p = urlparse(u)
        host = (p.hostname or "").lower()
    except ValueError:
        return ""
    parts = [x for x in p.path.split("/") if x]
    qs = parse_qs(p.query)
    vid = ""
    if host in {"youtu.be", "www.youtu.be"}:
        if len(parts) == 1:
            vid = parts[0]
    elif host in {"youtube.com", "www.youtube.com", "m.youtube.com", "mobile.youtube.com"}:
        if parts == ["watch"]:
            vid = (qs.get("v") or [""])[0]
        elif len(parts) == 2 and parts[0] in {"shorts", "live", "embed"}:
            vid = parts[1]
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        return ""
    out = f"https://www.youtube.com/watch?v={vid}"
    start = (qs.get("t") or qs.get("start") or [""])[0]
    if start and re.fullmatch(r"[0-9hms]+", start):
        out += f"&t={start}"
    return out
