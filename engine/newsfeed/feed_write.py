"""Write a valid RSS 2.0 feed with content: and media: namespaces."""

from __future__ import annotations

import html
import json
import logging
import re
import shutil
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from dateutil import parser as dateparser

from newsfeed.extract import guess_image_type
from newsfeed.feed_html import sanitize_feed_html
from newsfeed.primary_links import clean_primary_html, is_telegram_item, telegram_youtube_videos
from newsfeed.lead_image import choose_lead
from newsfeed.title_badges import strip_leading_title_badges

log = logging.getLogger(__name__)

CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
MEDIA_NS = "http://search.yahoo.com/mrss/"
DC_NS = "http://purl.org/dc/elements/1.1/"
ATOM_NS = "http://www.w3.org/2005/Atom"
# Machine-readable source attribution (feeds with `source_metadata: true` only):
#   <nfs:source name="…" url="…" published="…"/>   the publisher whose copy is in the feed
#   <nfs:also name="…" url="…" published="…"/>     other publishers dropped as duplicates
SOURCES_NS = "https://ukitfree-wq.github.io/kharkiv-news-feed/ns/sources/1.0"
PRIORITY_NS = "https://ukitfree-wq.github.io/kharkiv-news-feed/ns"


def _rfc822(value: str | None) -> str:
    if value:
        try:
            dt = dateparser.parse(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return format_datetime(dt.astimezone(timezone.utc))
        except Exception:
            pass
    return format_datetime(datetime.now(timezone.utc))


def _text(value: str | None) -> str:
    return xml_escape(value or "", {"'": "&apos;", '"': "&quot;"})


def _images_of(row: Any) -> tuple[str, list[str]]:
    lead = (row["lead_image"] if "lead_image" in row.keys() else "") or ""
    raw = row["images_json"] if "images_json" in row.keys() else "[]"
    try:
        images = json.loads(raw or "[]")
    except json.JSONDecodeError:
        images = []
    if not isinstance(images, list):
        images = []
    images = [u for u in images if isinstance(u, str) and u]
    if lead and lead not in images:
        images = [lead] + images
    elif not lead and images:
        lead = images[0]
    payload = {"lead_image": lead, "images": images, "canonical_url": ""}
    try:
        payload["canonical_url"] = (row["canonical_url"] if "canonical_url" in row.keys() else "") or ""
    except Exception:
        payload["canonical_url"] = ""
    chosen = choose_lead(payload)
    if chosen:
        lead = chosen
        images = [u for u in images if u != chosen]
        images.insert(0, chosen)
    elif lead:
        # The stored lead is chrome/placeholder and no real photo remains.
        lead, images = "", [u for u in images if u != lead]
    return lead, images


def _plain_description(row: Any) -> str:
    text = (row["content_text"] if "content_text" in row.keys() else "") or ""
    if not text:
        html_src = (row["content_html"] if "content_html" in row.keys() else "") or ""
        text = re_strip_tags(html_src)
    text = " ".join(text.split())
    if len(text) > 400:
        text = text[:397].rstrip() + "…"
    status = row["extraction_status"] if "extraction_status" in row.keys() else ""
    if status and status != "ok":
        flag = f"[{status}] "
        text = flag + text
    return text


def re_strip_tags(value: str) -> str:
    import re
    from bs4 import BeautifulSoup

    if not value:
        return ""
    try:
        return BeautifulSoup(value, "lxml").get_text(" ", strip=True)
    except Exception:
        return re.sub(r"<[^>]+>", " ", value)


def _iso_utc(value: str | None) -> str:
    if not value:
        return ""
    try:
        dt = dateparser.parse(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return ""


def _source_lines(row: Any, also: list[dict[str, str]]) -> list[str]:
    name = row["publisher"] or ""
    url = row["canonical_url"] or ""
    pub = _iso_utc(row["published_at"] if "published_at" in row.keys() else None)
    out = []
    if name and url:
        out.append(f'<nfs:source name="{_text(name)}" url="{_text(url)}" published="{_text(pub)}"/>')
    for e in also or []:
        out.append(
            f'<nfs:also name="{_text(e.get("name"))}" url="{_text(e.get("url"))}" '
            f'published="{_text(_iso_utc(e.get("published_at")))}"/>'
        )
    return out


def _is_digest_item(row: Any, link: str) -> bool:
    """Synthetic wave summary (.../wave/<id>/summary[-N]) or daily chronicle (.../<feed>/chronicle/<date>)."""
    try:
        kind = row["synthetic"] if "synthetic" in row.keys() else ""
    except Exception:
        kind = ""
    if kind in ("summary", "chronicle"):
        return True
    link = link or ""
    if not link.startswith("https://ukitfree-wq.github.io/kharkiv-news-feed/"):
        return False
    parts = link.rstrip("/").split("/")
    if len(parts) >= 2 and parts[-2] == "chronicle":
        return True
    return "/wave/" in link and re.fullmatch(r"summary(-\d+)?", parts[-1]) is not None



def _is_frozen_row(row) -> bool:
    """A chronicle kept exactly as published (attack_wave._frozen_chronicle): no image changes."""
    try:
        return bool(row["frozen"])
    except Exception:
        return False


def _dedupe_near_images(lead, images, content_html):
    """Collapse near-identical photos (dHash) in the enclosure/media:content list and the body <img> tags."""
    try:
        from newsfeed import image_dedup
    except Exception:
        return lead, images, content_html
    body_imgs = [html.unescape(m) for m in re.findall(r"<img[^>]+src=[\"']([^\"']+)[\"']", content_html or "")]
    order = ([lead] if lead else []) + list(images) + body_imgs
    kept = image_dedup.dedupe_images(order)
    kept_set = set(kept)
    repl = {}
    for u in order:
        if u in kept_set or u in repl:
            continue
        fu = image_dedup.fingerprint(u)
        if not fu:
            continue
        for k in kept:
            fk = image_dedup.fingerprint(k)
            if fk and image_dedup.hamming(fk[0], fu[0]) <= image_dedup.DHASH_THRESHOLD:
                repl[u] = k
                break
    if not repl:
        return lead, images, content_html
    new_images = []
    for u in ([lead] if lead else []) + list(images):
        v = repl.get(u, u)
        if v not in new_images:
            new_images.append(v)
    new_lead = repl.get(lead, lead) if lead else (new_images[0] if new_images else "")

    def fix(m):
        src = html.unescape(m.group(2))
        if src in repl:
            return m.group(1) + html.escape(repl[src], quote=True) + m.group(3)
        return m.group(0)

    body = re.sub(r"(<img[^>]+src=[\"'])([^\"']+)([\"'])", fix, content_html or "")
    seen = set()

    def drop_dup(m):
        src = html.unescape(re.search(r"src=[\"']([^\"']+)[\"']", m.group(0)).group(1))
        if src in seen:
            return ""
        seen.add(src)
        return m.group(0)

    body = re.sub(r"<p>\s*<img[^>]*>\s*</p>|<img[^>]*>", drop_dup, body)
    return new_lead, new_images, body


_VIDEO_WORD = r"(?:відео|видео|video)"
_TITLE_VIDEO_SUFFIX_RE = re.compile(
    rf"\s*(?:\(\s*{_VIDEO_WORD}\s*\)|\[\s*{_VIDEO_WORD}\s*\])\s*$", re.I)
_TITLE_VIDEO_PREFIX_RE = re.compile(
    rf"^\s*(?:\(\s*{_VIDEO_WORD}\s*\)|\[\s*{_VIDEO_WORD}\s*\]|{_VIDEO_WORD}\s*[:|])\s*", re.I)
_TITLE_MIXED_SUFFIX_RE = re.compile(
    rf"\s*[\[(]\s*(?:(?:фото|photo)\s*[,/+і]\s*{_VIDEO_WORD}|"
    rf"{_VIDEO_WORD}\s*[,/+і]\s*(?:фото|photo))\s*[\])]\s*$", re.I)


def _title_without_unsupported_video(title: str, content_html: str) -> str:
    """Drop a headline's «(Відео)» badge when the rendered item carries no video."""
    if not re.search(_VIDEO_WORD, title or "", re.I):
        return title
    if not (_TITLE_VIDEO_SUFFIX_RE.search(title) or _TITLE_VIDEO_PREFIX_RE.search(title)
            or _TITLE_MIXED_SUFFIX_RE.search(title)):
        return title
    from bs4 import BeautifulSoup
    from newsfeed.social_video import normalize_social_post_url

    soup = BeautifulSoup(content_html or "", "lxml")
    if soup.find(["video", "iframe"]):
        return title
    for el in soup.find_all("p"):
        text = el.get_text(" ", strip=True)
        if re.fullmatch(r"https?://\S+", text or ""):
            if normalize_social_post_url(text) or re.search(r"vimeo\.com/\d+", text):
                return title
    out = title
    previous = None
    while out != previous:
        previous = out
        out = _TITLE_VIDEO_SUFFIX_RE.sub("", out)
        out = _TITLE_MIXED_SUFFIX_RE.sub(" (Фото)", out)
        prefixed = _TITLE_VIDEO_PREFIX_RE.sub("", out)
        if prefixed.strip():
            out = prefixed
    return out.strip() or title


def render_feed(
    channel: dict[str, str],
    items: list[Any],
    self_link: str | None = None,
    ttl_minutes: int = 5,
    source_meta: dict[int, list[dict[str, str]]] | None = None,
    with_priority: bool = False,
) -> str:
    """source_meta: None = classic feed; a dict (kept id -> also-reported list) adds nfs:* elements."""
    now = format_datetime(datetime.now(timezone.utc))
    with_sources = source_meta is not None
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0"',
        f'    xmlns:content="{CONTENT_NS}"',
        f'    xmlns:media="{MEDIA_NS}"',
        f'    xmlns:dc="{DC_NS}"',
        *([f'    xmlns:nfs="{SOURCES_NS}"'] if with_sources else []),
        *([f'    xmlns:nf="{PRIORITY_NS}"'] if with_priority else []),
        f'    xmlns:atom="{ATOM_NS}">',
        "<channel>",
        f"<title>{_text(channel.get('title'))}</title>",
        f"<link>{_text(channel.get('link'))}</link>",
        f"<description>{_text(channel.get('description'))}</description>",
        f"<language>{_text(channel.get('language') or 'pl')}</language>",
        f"<lastBuildDate>{now}</lastBuildDate>",
        f"<ttl>{int(ttl_minutes)}</ttl>",
        "<generator>pl-news-feed/1.0</generator>",
    ]
    if self_link:
        lines.append(f'<atom:link href="{_text(self_link)}" rel="self" type="application/rss+xml"/>')

    for row in items:
        title = strip_leading_title_badges(row["title"] or "")
        link = row["canonical_url"] or ""
        publisher = row["publisher"] or ""
        category = row["category"] or ""
        status = row["extraction_status"] or ""
        pub = _rfc822(row["published_at"] if "published_at" in row.keys() else None)
        lead, images = _images_of(row)
        content_html = (row["content_html"] if "content_html" in row.keys() else "") or ""
        yt_videos = telegram_youtube_videos(content_html, link) if is_telegram_item(link) else []
        # 20:00 chronicles carry their photos inline as captioned <figure>s under the matching event
        # paragraphs (attack_wave.place_chronicle_photos): never prepend the lead photo uncaptioned on top.
        chronicle_inline = "/chronicle/" in (link or "") and "<figure><img alt=" in content_html
        content_html, lead, images = sanitize_feed_html(content_html, base_url=link, lead_image=lead,
                                                        prepend_lead=not chronicle_inline)
        if not _is_frozen_row(row):
            lead, images, content_html = _dedupe_near_images(lead, images, content_html)
            # Junk frames (tiny / <5 KB / blank) and visual duplicates within the item
            # (newsfeed/image_filter.py). Unknown images are kept.
            try:
                from newsfeed import image_filter

                lead, images, content_html = image_filter.filter_item(
                    lead, images, content_html, label=link or ""
                )
            except Exception as exc:  # never break the feed
                log.warning("image filter skipped: %s", exc)
        if is_telegram_item(link):
            # Primary sources (Telegram): no outbound links / channel footers in the body
            # (newsfeed/primary_links.py). Done at render time, so stored rows are cleaned too.
            content_html = clean_primary_html(content_html, link, publisher, videos=yt_videos)
        if not content_html:
            fallback = _plain_description(row)
            if fallback:
                content_html = f"<p>{html.escape(fallback)}</p>"
        title = _title_without_unsupported_video(title, content_html)
        # Same full HTML in both places (CDATA) so readers that only look at
        # <description> still get paragraphs, images, and embeds.
        safe_html = (content_html or "").replace("]]>", "]]&gt;")

        lines.append("<item>")
        lines.append(f"<title>{_text(title)}</title>")
        lines.append(f"<link>{_text(link)}</link>")
        lines.append(f'<guid isPermaLink="true">{_text(link)}</guid>')
        lines.append(f"<pubDate>{pub}</pubDate>")
        if publisher:
            lines.append(f"<dc:creator>{_text(publisher)}</dc:creator>")
            lines.append(f"<source url=\"{_text(link)}\">{_text(publisher)}</source>")
        if category:
            lines.append(f"<category>{_text(category)}</category>")
        if status:
            lines.append(f"<category>{_text('extraction:' + status)}</category>")
        if not lead:
            # Only feeds with allow_imageless (primary sources) ever get here.
            lines.append("<category>без фото</category>")
        if _is_digest_item(row, link):
            # Wave summaries and the daily chronicle are digests: the plugin skips its
            # cross-post duplicate check for items marked nf:digest (a digest overlaps
            # the single news items it collects by design).
            lines.append("<category>nf:digest</category>")
        upd = row["update_of"] if "update_of" in row.keys() else ""
        if upd:
            # AI follow-up matcher (newsfeed/ai_followup.py): this item gives new details on an
            # event already published as the item with this link / guid.
            lines.append(f"<nf:update_of>{_text(upd)}</nf:update_of>")
        if with_priority:
            from newsfeed.volume_control import priority_of

            lines.append(
                f"<nf:priority>{priority_of(title, _plain_text_of(row))}</nf:priority>"
            )
        if with_sources:
            rid = row["id"] if "id" in row.keys() else None
            lines.extend(_source_lines(row, source_meta.get(int(rid), []) if rid else []))
        lines.append(f"<description><![CDATA[{safe_html}]]></description>")
        lines.append(f"<content:encoded><![CDATA[{safe_html}]]></content:encoded>")
        if lead:
            typ = guess_image_type(lead)
            lines.append(f'<enclosure url="{_text(lead)}" type="{_text(typ)}" length="0"/>')
            lines.append(
                f'<media:thumbnail url="{_text(lead)}"/>'
            )
        for img in images:
            typ = guess_image_type(img)
            lines.append(f'<media:content url="{_text(img)}" medium="image" type="{_text(typ)}"/>')
        lines.append("</item>")

    lines.append("</channel>")
    lines.append("</rss>")
    return "\n".join(lines) + "\n"


def _plain_text_of(row) -> str:
    try:
        return row["content_text"] or ""
    except (KeyError, IndexError, TypeError):
        return ""


def write_feed(xml_text: str, primary: str, extra: str | None = None) -> None:
    primary_path = Path(primary)
    primary_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = primary_path.with_name(primary_path.name + ".tmp")
    tmp.write_text(xml_text, encoding="utf-8")
    tmp.replace(primary_path)
    if extra:
        extra_path = Path(extra)
        extra_path.parent.mkdir(parents=True, exist_ok=True)
        tmp2 = extra_path.with_name(extra_path.name + ".tmp")
        shutil.copyfile(primary_path, tmp2)
        tmp2.replace(extra_path)
    log.info("wrote %s%s", primary, f" and {extra}" if extra else "")
