"""Live "головне за день" chronicles from website sources (18.12.2026).

Objectiv publishes a running chronicle «Новини Харкова <date> року – головне за день» whose
TITLE always carries the regional keyword, so the title keyword filter lets it through. Its
body is a list of sections (``<h4>HH:MM</h4><h2>headline</h2><p>…``), and early in the morning
the only section can be a general / national story: on 18.12.2026 the 07:36 section was
«СОУ добивають Кримський міст: пошкоджена залізнична арка» (the standalone Objectiv article
itself had been filtered_keyword at 07:27). The rewrite plugin on 1svobodnyi.kh.ua then
published it as «Сили оборони атакували Кримський міст…».

Rule (Kharkiv / Odesa / Dnipro families, media and primary feeds; Lviv and world exempt):
for such a chronicle, every section is checked with the same regional keyword list as titles
(heading + section text). Non-local sections are cut out of the stored body; when no local
section is left, the item leaves the feed as not_news:digest_non_local.
"""

from __future__ import annotations

import logging
import os
import re

log = logging.getLogger("newsfeed")

_I = re.IGNORECASE

LIVE_DIGEST_TITLE_RE = re.compile(r"головне\s+за\s+(?:день|добу)|головні\s+новини\s+(?:дня|доби)", _I)
LIVE_DIGEST_URL_RE = re.compile(r"golovne-za-den|golovne-za-dobu", _I)

_H2_RE = re.compile(r"<h2\b[^>]*>(.*?)</h2\s*>", re.S | _I)
_H4_BEFORE_RE = re.compile(r"<h4\b[^>]*>(?:(?!</h4>).)*</h4\s*>\s*$", re.S | _I)
_TAG_RE = re.compile(r"<[^>]+>")
_FAMILIES = {"kharkiv", "odesa", "dnipro"}


def _plain(fragment: str) -> str:
    import html as _html

    return " ".join(_html.unescape(_TAG_RE.sub(" ", fragment or "")).split())


def is_live_digest(title: str, url: str = "") -> bool:
    return bool(LIVE_DIGEST_TITLE_RE.search(title or "") or LIVE_DIGEST_URL_RE.search(url or ""))


def split_sections(html: str) -> tuple[str, list[tuple[str, str]]]:
    """(prefix, [(heading_text, section_html), ...]); a section runs from its <h2> (or the
    <h4> time stamp right before it) to the next section."""
    heads = list(_H2_RE.finditer(html or ""))
    if not heads:
        return html or "", []
    starts = []
    for m in heads:
        s = m.start()
        pre = _H4_BEFORE_RE.search(html[:s])
        if pre:
            s = pre.start()
        starts.append(s)
    sections = []
    for i, m in enumerate(heads):
        end = starts[i + 1] if i + 1 < len(starts) else len(html)
        sections.append((_plain(m.group(1)), html[starts[i]:end]))
    return html[:starts[0]], sections


def _enabled(region_id: str | None) -> bool:
    from newsfeed.generic_topics import _region_id, region_family

    cfg_path = os.environ.get("NEWSFEED_CONFIG", "").replace("\\", "/").lower()
    if "regions/lviv/" in cfg_path or "regions/world/" in cfg_path:
        return False
    fam = region_family(region_id or _region_id())
    return fam in _FAMILIES


def _section_is_local(heading: str, section_html: str) -> bool:
    from newsfeed.generic_topics import _keyword_hit, has_region_signal

    text = _plain(section_html)
    return _keyword_hit(heading) or _keyword_hit(text) or has_region_signal(heading, text)


def filter_digest(title: str, html: str, url: str = "", region_id: str | None = None):
    """Return (new_html or None, dropped_headings, all_dropped).

    new_html is None when nothing changed."""
    if not html or not is_live_digest(title, url) or not _enabled(region_id):
        return None, [], False
    prefix, sections = split_sections(html)
    if not sections:
        return None, [], False
    keep, dropped = [], []
    for heading, sec in sections:
        if _section_is_local(heading, sec):
            keep.append(sec)
        else:
            dropped.append(heading)
    if not dropped:
        return None, [], False
    if not keep:
        return None, dropped, True
    # Intro line («Основні новини доби – у хроніці …: <story>») is dropped when it does not
    # name the region itself, so a cut non-local story is not re-told in the lead.
    from newsfeed.generic_topics import _keyword_hit

    if not _keyword_hit(_plain(prefix)):
        imgs = "".join(re.findall(r"<p>\s*<img\b[^>]*>\s*</p>", prefix, _I))
        prefix = imgs + ("<div>" if "<div" in prefix else "")
    body = prefix + "".join(keep)
    if body.count("<div") > body.count("</div>"):
        body += "</div>" * (body.count("<div") - body.count("</div>"))
    return body, dropped, False


def backfill_digest_sections(conn, rows, region_id: str | None = None) -> int:
    """Apply the live-chronicle section rule to stored feed candidates."""
    from newsfeed.store import update_article

    changed = 0
    for r in rows:
        keys = r.keys()
        title = (r["title"] if "title" in keys else "") or ""
        html = (r["content_html"] if "content_html" in keys else "") or ""
        url = " ".join(str(r[k] or "") for k in ("source_url", "canonical_url") if k in keys)
        if not is_live_digest(title, url):
            continue
        new_html, dropped, all_dropped = filter_digest(title, html, url, region_id)
        if all_dropped:
            update_article(conn, int(r["id"]), {"extraction_status": "not_news",
                                              "skip_reason": "not_news:digest_non_local"})
            changed += 1
            log.info("live chronicle: only non-local sections %s, left out: %s", dropped, title[:90])
        elif new_html is not None:
            text = _plain(new_html)
            update_article(conn, int(r["id"]), {"content_html": new_html, "content_text": text,
                                              "content_len": len(text)})
            changed += 1
            log.info("live chronicle: cut non-local sections %s from: %s", dropped, title[:90])
    if changed:
        conn.commit()
    return changed
