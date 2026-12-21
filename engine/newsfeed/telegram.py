"""Primary sources: official public Telegram channels via the web preview t.me/s/<channel>.

No login, no Telegram account, no API keys: the same public HTML page any browser
gets. Each post becomes a feed item that is already "extracted" (``prefetched``),
so the pipeline never scrapes t.me itself:

* text with its paragraphs (one ``<p>`` per line), bold/italic and links kept,
  emoji and hashtag / "follow us" boilerplate lines dropped;
* every photo of the post (albums included); for a video the thumbnail is the
  image and the bare post URL goes in its own ``<p>`` (the user's sites
  auto-embed it, like the other social embeds);
* a factual title built from the first line / sentence, never invented;
* attribution: ``publisher`` = «Telegram-канал …» (RSS <source>, dc:creator) and
  a final paragraph «Джерело: <a href=post>Telegram-канал …</a>».

Forwarded posts are kept only if they mention the region / a regional place or
carry an incident / local-service signal (forward_skip_reason); one copied from a
channel we also read directly is merged by dedup. Non-news posts are marked by
``newsfeed.primary_filter`` and stored with a terminal status.
"""
from __future__ import annotations

import html as htmllib
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

from newsfeed.primary_filter import (dsns_stub_reason, forward_skip_reason, generic_psa_reason,
                                      kharkiv_routine_reason, primary_skip_reason)

log = logging.getLogger(__name__)

PREVIEW = "https://t.me/s/{channel}"
POST_URL_RE = re.compile(r"^https?://t\.me/(?:s/)?([A-Za-z0-9_]{4,})/(\d+)")
_BG_URL_RE = re.compile(r"background-image:\s*url\(['\"]?([^'\")]+)['\"]?\)")
SOURCE_PREFIX = "Джерело:"
MAX_PAGES = 3
_KEEP_SYMBOLS = set("№°©®℃%‰")
_BOILER_RE = re.compile(
    r"^(?:(?:facebook|instagram|insta|x|twitter|tiktok|youtube|viber|telegram|threads|сайт|whatsapp)"
    r"\s*(?:[|•·,/]\s*|$))+$"
    r"|^(?:підпис(?:атися|уйтес[ья]|уйся)|приєднуйтес[ья]|наш(?:і)? (?:канал|сторінк)|надіслати новину)"
    r"|^(?:#\S+\s*)+$",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- text
def _clean_chars(text: str) -> str:
    """Drop emoji / pictographs (bullets like 🔹 ✅ ❗) but keep № ° % and letters."""
    out = []
    for ch in text:
        if ch in _KEEP_SYMBOLS:
            out.append(ch)
            continue
        cat = unicodedata.category(ch)
        cp = ord(ch)
        if cat in ("So", "Cs", "Co", "Cf"):
            continue
        if cp in (0x203C, 0x2049):  # ‼ ⁉
            continue
        if cp in (0x200D, 0xFE0F, 0xFE0E, 0x20E3) or 0x1F3FB <= cp <= 0x1F3FF:
            continue
        if cat == "Sk" and cp >= 0x1F000:
            continue
        out.append(ch)
    return "".join(out)


def _runs_to_lines(root: Tag) -> list[list[tuple[str, frozenset, str]]]:
    """Split a message text node into lines of (text, marks, href) runs at <br>."""
    lines: list[list[tuple[str, frozenset, str]]] = [[]]

    def walk(node, marks: frozenset, href: str) -> None:
        for child in node.children:
            if isinstance(child, NavigableString):
                if child.__class__.__name__ in {"Comment", "Doctype"}:
                    continue
                txt = str(child)
                parts = txt.split("\n")
                for i, part in enumerate(parts):
                    if i:
                        lines.append([])
                    if part:
                        lines[-1].append((part, marks, href))
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower()
            cls = child.get("class") or []
            if name == "br":
                lines.append([])
                continue
            if name == "i" and "emoji" in cls:
                walk(child, marks, href)  # its text is the emoji; dropped by _clean_chars
                continue
            if name in {"b", "strong"}:
                walk(child, marks | {"b"}, href)
            elif name in {"i", "em"}:
                walk(child, marks | {"i"}, href)
            elif name == "a":
                link = (child.get("href") or "").strip()
                if link.startswith("//"):
                    link = "https:" + link
                if not link.startswith(("http://", "https://")) or "?q=%23" in link or "t.me/s/" in link and "?q=" in link:
                    link = ""
                walk(child, marks, link or href)
            elif name in {"div", "p", "blockquote"}:
                if lines[-1]:
                    lines.append([])
                walk(child, marks, href)
                lines.append([])
            else:  # u, s, code, pre, tg-spoiler, span, mark ...
                walk(child, marks, href)

    walk(root, frozenset(), "")
    return lines


def _line_text(runs) -> str:
    return " ".join(_clean_chars("".join(t for t, _, _ in runs)).split())


def _line_html(runs) -> str:
    out = []
    for text, marks, href in runs:
        t = _clean_chars(text)
        if not t:
            continue
        piece = htmllib.escape(t, quote=False)
        if "i" in marks:
            piece = f"<em>{piece}</em>"
        if "b" in marks:
            piece = f"<strong>{piece}</strong>"
        if href:
            piece = f'<a href="{htmllib.escape(href, quote=True)}">{piece}</a>'
        out.append(piece)
    s = "".join(out)
    # Merge adjacent identical wrappers produced by split runs.
    for tag in ("strong", "em"):
        s = s.replace(f"</{tag}><{tag}>", "")
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"<(strong|em)>\s*</\1>", "", s).strip()
    return s


def _line_all_bold(runs) -> bool:
    visible = [(t, m) for t, m, _ in runs if _clean_chars(t).strip()]
    return bool(visible) and all("b" in m for _, m in visible)


# --------------------------------------------------------------------------- title
_ABBR = r"(?:м|вул|просп|пр|ст|р|рр|грн|тис|млн|млрд|обл|с|смт|див|тел|напр|ін|т\.ч|п|ч|км|кв|буд|корп|ім|д|о|св)"
_SENT_SPLIT = re.compile(r"(?<=[.!?…])[\"»”)]?\s+(?=[\"«„(]?[А-ЯІЇЄҐA-Z0-9])")


def _first_sentence(text: str) -> str:
    pos = 0
    while True:
        m = _SENT_SPLIT.search(text, pos)
        if not m:
            return text
        before = text[: m.start()]
        # "м. Харків", "О. Синєгубов", "вул. Сумська": not a sentence end.
        if re.search(rf"(?:\b{_ABBR}|\b[А-ЯІЇЄҐA-Z])\.$", before, re.IGNORECASE):
            pos = m.end()
            continue
        return before


def build_title(lines_text: list[str], max_len: int = 150) -> str:
    """Factual headline from the first line / sentence of the post (no new words)."""
    lines = [l for l in lines_text if l]
    if not lines:
        return ""
    first = lines[0].strip(" -–—:")
    if len(first) <= max_len and not re.search(r"[.!?…]\s+\S", first):
        title = first
        if len(title) < 25 and len(lines) > 1:  # "Харків!" / "Увага!" style intros
            title = (title.rstrip(" .") + ". " if not title.endswith(("!", "?", ".", ":")) else title + " ") + _first_sentence(lines[1])
    else:
        title = _first_sentence(first)
        if len(title) < 25:
            rest = first[len(title):].strip()
            if rest:
                title = title + " " + _first_sentence(rest)
    title = " ".join(title.split())
    if len(title) > max_len:
        cut = title[: max_len + 1]
        cut = cut[: cut.rfind(" ")] if " " in cut else cut[:max_len]
        title = cut.rstrip(" ,;:-–—") + "…"
    title = title.rstrip(" :;,")
    if title.endswith(".") and not title.endswith(".."):
        title = title[:-1]
    # Balance « » / quotes cut in half.
    if title.count("«") > title.count("»"):
        title += "»"
    return title.strip()


# --------------------------------------------------------------------------- media
def _bg_url(tag: Tag | None) -> str:
    if tag is None:
        return ""
    m = _BG_URL_RE.search(tag.get("style") or "")
    if not m:
        return ""
    url = m.group(1).strip()
    if url.startswith("//"):
        url = "https:" + url
    return url if url.startswith("http") else ""


def _media(msg: Tag) -> tuple[list[str], bool]:
    images: list[str] = []
    has_video = False
    for el in msg.select(".tgme_widget_message_photo_wrap, .tgme_widget_message_video_thumb, .tgme_widget_message_roundvideo_thumb"):
        cls = el.get("class") or []
        if any("video" in c for c in cls):
            has_video = True
        u = _bg_url(el)
        if u and u not in images:
            images.append(u)
    if msg.select_one("video, .tgme_widget_message_video_player"):
        has_video = True
    return images, has_video


def _preview_image(msg: Tag) -> str:
    """Link-preview picture, only when the linked page is an official .gov.ua site."""
    prev = msg.select_one("a.tgme_widget_message_link_preview")
    if prev is None:
        return ""
    host = (urlparse(prev.get("href") or "").hostname or "").lower()
    if not host.endswith("gov.ua"):
        return ""
    return _bg_url(prev.select_one(".link_preview_image, .link_preview_right_image"))


# --------------------------------------------------------------------------- parse
def source_label(feed: dict) -> str:
    name = (feed.get("name") or "").strip()
    if name.lower().startswith("telegram-канал"):
        return name
    return f"Telegram-канал «{name}»" if name else "Telegram-канал"


def channel_of(feed: dict) -> str:
    ch = (feed.get("channel") or "").strip().lstrip("@")
    if not ch:
        m = re.search(r"t\.me/(?:s/)?([A-Za-z0-9_]+)", feed.get("url") or "")
        ch = m.group(1) if m else ""
    return ch


def _link_texts(lines) -> list[str]:
    """Visible texts of inline links in the post (for the news-value check)."""
    out: list[str] = []
    for line in lines:
        for text, _marks, href in line:
            if href and text.strip():
                out.append(_clean_chars(text).strip())
    return [t for t in out if t]


def parse_message(msg: Tag, feed: dict, listed: dict[str, str] | None = None) -> dict[str, Any] | None:
    """One t.me/s message -> pipeline item (or None for service / unparsable messages)."""
    data_post = msg.get("data-post") or ""
    if "/" not in data_post or "service_message" in (msg.get("class") or []):
        return None
    chan, _, pid = data_post.partition("/")
    if not pid.isdigit():
        return None
    post_url = f"https://t.me/{chan}/{pid}"
    tm = msg.select_one(".tgme_widget_message_date time[datetime]")
    published = tm.get("datetime") if tm is not None else ""
    if not published:
        return None
    meta = msg.select_one(".tgme_widget_message_meta")
    edited = bool(meta is not None and "edited" in meta.get_text(" ", strip=True).lower())

    bubble = msg.select_one(".tgme_widget_message_bubble") or msg
    text_el = None
    for cand in bubble.select(".tgme_widget_message_text"):
        if cand.find_parent(class_=re.compile(r"tgme_widget_message_(?:reply|link_preview|forwarded)")) is None:
            text_el = cand
            break
    lines = _runs_to_lines(text_el) if text_el is not None else []
    lines = [l for l in lines if _line_text(l)]
    # Drop "follow us" / hashtag-only lines.
    lines = [l for l in lines if not _BOILER_RE.match(_line_text(l))]
    texts = [_line_text(l) for l in lines]

    images, has_video = _media(msg)
    if not images:
        pv = _preview_image(msg)
        if pv:
            images.append(pv)

    title = build_title(texts)
    body_lines = list(zip(lines, texts))
    # A bold first line used whole as the headline is not repeated in the body.
    if body_lines and _line_all_bold(body_lines[0][0]) and title and title.rstrip("…") == texts[0].rstrip(" .:").strip(" -–—"):
        body_lines = body_lines[1:]
    paragraphs = [f"<p>{_line_html(runs)}</p>" for runs, _ in body_lines if _line_html(runs)]
    # Plain text for dedup and length checks: the whole post (headline line included),
    # without the attribution line.
    content_text = "\n".join(texts)

    label = source_label(feed)
    parts = []
    lead = images[0] if images else ""
    if lead:
        parts.append(f'<p><img src="{htmllib.escape(lead, quote=True)}" alt=""/></p>')
    parts.extend(paragraphs)
    for u in images[1:]:
        parts.append(f'<p><img src="{htmllib.escape(u, quote=True)}" alt=""/></p>')
    if has_video:
        parts.append(f"<p>{post_url}</p>")
    parts.append(f'<p>{SOURCE_PREFIX} <a href="{post_url}">{htmllib.escape(label, quote=False)}</a></p>')
    content_html = "\n".join(parts)

    skip = ""
    # Forwarded posts: middle rule. Kept only when they mention the region / a place of the
    # region or carry an incident / local-service signal, and are not a generic weather
    # forecast or a national-leadership post (newsfeed/primary_filter.forward_skip_reason).
    # A forward copied from a channel we also read directly is merged by dedup. Attribution
    # stays with the forwarding official channel (post URL and «Джерело:» line).
    if msg.select_one(".tgme_widget_message_forwarded_from") is not None:
        skip = forward_skip_reason(title, content_text)
    if not skip:
        skip = primary_skip_reason(
            title=title,
            text=content_text,
            n_images=len(images),
            require_re=feed.get("require_text_re") or "",
            require_region_places=bool(feed.get("require_region_places")),
            link_texts=_link_texts(lines),
            n_buttons=len(msg.select(".tgme_widget_message_inline_button")),
        )
    if not skip:
        # Counts-only DSNS daily summary («оперативна інформація станом на 07:00»): the media
        # feeds carry the full story (Kharkiv and Odesa primary only).
        skip = dsns_stub_reason(title, content_text)
    if not skip:
        # Kharkiv primary only: routine official posts (daily recaps, greetings, protocol,
        # events, police PR) are trimmed (newsfeed/primary_filter.kharkiv_routine_reason).
        skip = kharkiv_routine_reason(title, content_text)
    if not skip:
        # Kharkiv / Odesa / Dnipro primary: generic national PSAs copied without Telegram's
        # "forwarded from" label (izyumrda/62504) leave as not_news:generic_psa.
        skip = generic_psa_reason(title, content_text)
    if not skip:
        # Kharkiv / Odesa / Dnipro primary: utility billing / customer-service posts
        # (pay for gas distribution, bills online, meter readings; khm_grmu/1867, 18.12.2026).
        from newsfeed.primary_filter import utility_billing_reason

        skip = utility_billing_reason(title, content_text)
    if not skip:
        # Kharkiv / Odesa / Dnipro primary: national «Ти як?» mental-health PSA cards
        # posted without a local angle (odesaoda/18299, 17.12.2026).
        from newsfeed.generic_topics import mental_health_psa_reason

        skip = mental_health_psa_reason(title, content_text)
    if not skip:
        # Kharkiv / Odesa / Dnipro primary: national government / ministry decisions
        # reposted without any local angle (kharkivoda/33894, 17.12.2026).
        from newsfeed.generic_topics import national_non_local_reason

        skip = national_non_local_reason(title, content_text, html=content_html)

    extracted = {
        "canonical_url": post_url,
        "title": title,
        "publisher": label,
        "published_at": published,
        "page_published_at": published,
        "lead_image": lead,
        "images": images,
        "embeds": [{"kind": "telegram", "url": post_url}] if has_video else [],
        "content_html": content_html,
        "content_text": content_text,
        "summary": "",
        "extraction_status": "ok",
        "skip_reason": "",
        # Telegram posts are scanned here; the late page scans must not fetch t.me.
        "attachments": {"files": [], "source": "telegram"},
        "ad_markers": {"source": "telegram"},
    }
    return {
        "source_url": post_url,
        "google_url": None,
        "guid": post_url,
        "feed_id": feed.get("id") or chan,
        "feed_url": feed.get("url") or PREVIEW.format(channel=chan),
        "title": title,
        "raw_title": title,
        "publisher": label,
        "author": "",
        "category": feed.get("category") or "",
        "published_at": published,
        "feed_published_raw": published,
        "summary": "",
        "prefetched": extracted,
        "primary_skip": skip,
        "tg_edited": edited,
        "tg_post_id": int(pid),
    }


def parse_page(html_text: str, feed: dict, listed: dict[str, str] | None = None) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html_text, "lxml")
    out = []
    for msg in soup.select(".tgme_widget_message[data-post]"):
        try:
            it = parse_message(msg, feed, listed)
        except Exception as exc:  # one odd post must not lose the channel
            log.warning("telegram %s: could not parse %s: %s", feed.get("id"), msg.get("data-post"), exc)
            continue
        if it:
            out.append(it)
    return out


def listed_channels(feeds: list[dict]) -> dict[str, str]:
    """lower-case channel username -> channel display name, for forward checks."""
    out = {}
    for f in feeds:
        if (f.get("type") or "") == "telegram":
            ch = channel_of(f)
            if ch:
                name = re.sub(r"^telegram-канал\s*", "", (f.get("name") or "").strip(), flags=re.IGNORECASE)
                out[ch.lower()] = name.strip("«» ") or ch
    return out


def fetch_channel(
    feed: dict,
    session: requests.Session,
    timeout: float,
    window_minutes: int,
    listed: dict[str, str] | None = None,
    now: datetime | None = None,
    max_pages: int = MAX_PAGES,
) -> list[dict[str, Any]]:
    """Posts of one channel published within ``window_minutes`` (newest pages first)."""
    chan = channel_of(feed)
    if not chan:
        raise ValueError(f"telegram feed {feed.get('id')} has no channel")
    now = now or datetime.now(timezone.utc)
    oldest_wanted = now - timedelta(minutes=window_minutes)
    items: dict[str, dict] = {}
    before = None
    for page in range(max_pages):
        url = PREVIEW.format(channel=chan) + (f"?before={before}" if before else "")
        resp = session.get(url, timeout=timeout, allow_redirects=False)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")
        if "tgme_channel_info" not in resp.text and "tgme_widget_message" not in resp.text:
            raise RuntimeError("no public preview")
        got = parse_page(resp.text, feed, listed)
        if not got:
            break
        for it in got:
            items[it["source_url"]] = it
        ids = [it["tg_post_id"] for it in got]
        oldest = min(datetime.fromisoformat(it["published_at"]) for it in got)
        if oldest < oldest_wanted or min(ids) <= 1:
            break
        before = min(ids)
        time.sleep(0.4)
    return sorted(items.values(), key=lambda it: it["published_at"])


def fetch_telegram_feeds(
    feeds: list[dict],
    user_agent: str,
    timeout: float,
    window_minutes: int,
    stats: dict,
    all_feeds: list[dict] | None = None,
) -> list[dict[str, Any]]:
    from concurrent.futures import ThreadPoolExecutor

    session = requests.Session()
    session.headers.update({"User-Agent": user_agent, "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.5"})
    listed = listed_channels(all_feeds or feeds)

    def work(feed):
        try:
            return feed, fetch_channel(feed, session, timeout, window_minutes, listed), None
        except Exception as exc:  # noqa: BLE001
            return feed, [], exc

    out: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for feed, got, exc in pool.map(work, feeds):
            if exc is not None:
                stats["feeds_failed"] = stats.get("feeds_failed", 0) + 1
                log.error("telegram %s (@%s) failed: %s", feed.get("id"), channel_of(feed), exc)
                continue
            stats["feeds_ok"] = stats.get("feeds_ok", 0) + 1
            stats["items"] = stats.get("items", 0) + len(got)
            log.info("telegram %s (@%s): %d post(s) in the last %d min", feed.get("id"), channel_of(feed), len(got), window_minutes)
            out.extend(got)
    return out


def refresh_edited(conn, items: list[dict]) -> int:
    """Update stored feed candidates whose Telegram post was edited since it was stored.

    Only text, title and media of rows still eligible for the feed are replaced;
    the link / GUID never changes. Mirrored images are re-pointed by the image
    mirror backfill in the same run. Returns how many rows changed.
    """
    import json

    from newsfeed.dedup import content_minhash, minhash_to_str, normalize_title, title_hash
    from newsfeed.store import update_article

    changed = 0
    for it in items:
        pre = it.get("prefetched") or {}
        new_text = pre.get("content_text") or ""
        if not new_text or it.get("primary_skip"):
            continue
        row = conn.execute(
            "SELECT id, content_text, title FROM articles WHERE source_url = ? "
            "AND extraction_status IN ('ok', 'partial', 'failed') ORDER BY id DESC LIMIT 1",
            (it["source_url"],),
        ).fetchone()
        if row is None or (row["content_text"] or "") == new_text:
            continue
        title = pre.get("title") or row["title"] or ""
        tnorm = normalize_title(title)
        payload = {
            "content_html": pre.get("content_html") or "",
            "content_text": new_text,
            "content_len": len(new_text),
            "title": title,
            "title_norm": tnorm,
            "title_hash": title_hash(tnorm),
            "minhash": minhash_to_str(content_minhash(new_text)),
        }
        if pre.get("images"):
            payload["lead_image"] = pre.get("lead_image") or ""
            payload["images_json"] = json.dumps(pre["images"], ensure_ascii=False)
        update_article(conn, int(row["id"]), payload)
        changed += 1
        log.info("telegram: edited post refreshed: %s", it["source_url"])
    return changed
