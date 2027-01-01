"""Attach photos that a Telegram channel posted as separate caption-less messages.

Some official channels publish the photos of a story as their own message(s)
without any text, a few seconds before or after the text message
(e.g. t.me/MykolaBaksheev/15431 -> 15433, t.me/Zelenskiy_Sergiy/13616 -> 13617).
The text post then reached the feed without images.

Conservative rules (a wrong photo is worse than a missing one):

* only photo messages count: no text at all, at least one photo, no video, not forwarded;
* consecutive caption-less photo messages form one photo group;
* the group looks only at its immediate neighbours in the channel (previous and
  next message); a neighbour qualifies only if it is a text post without photos
  of its own, not forwarded, and published within WINDOW_SECONDS of the group;
* exactly one qualifying neighbour -> the group goes to it; both qualify ->
  ambiguous, nothing is attached; none qualifies -> nothing is attached;
* a text post that already has images never receives photos, and a photo group
  is never split between two posts.
"""
from __future__ import annotations

import html as htmllib
import logging
import re
from datetime import datetime
from typing import Any

log = logging.getLogger(__name__)

WINDOW_SECONDS = 90


def _dt(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except Exception:  # noqa: BLE001
        return None


def _text(it: dict) -> str:
    pre = it.get("prefetched") or {}
    return (pre.get("content_text") or it.get("content_text") or "").strip()


def _images(it: dict) -> list[str]:
    pre = it.get("prefetched") or {}
    return list(pre.get("images") or it.get("images") or [])


def is_photo_only(it: dict) -> bool:
    """Caption-less message that carries photo(s) only (no video, not forwarded)."""
    if not it.get("tg_post_id"):
        return False
    if _text(it):
        return False
    if it.get("tg_has_video") or it.get("tg_is_forwarded"):
        return False
    return bool(_images(it))


def _within(nb: dict, group: list[dict]) -> bool:
    t_nb = _dt(nb.get("published_at") or "")
    if t_nb is None:
        return False
    for m in group:
        t_m = _dt(m.get("published_at") or "")
        if t_m is None or abs((t_nb - t_m).total_seconds()) > WINDOW_SECONDS:
            return False
    return True


def _is_separator(nb: dict | None) -> bool:
    """A neighbouring message with text (a post, alert, greeting, forward ...)."""
    return nb is not None and bool(_text(nb))


def _eligible_target(nb: dict | None) -> bool:
    """A text post that may receive photos: no media of its own, not forwarded."""
    if not _is_separator(nb):
        return False
    if nb.get("tg_is_forwarded"):
        return False
    if _images(nb) or nb.get("tg_has_video"):
        return False
    return True


def plan_adjacent_photos(items: list[dict]) -> list[dict[str, Any]]:
    """Decide which caption-less photo groups belong to which text posts.

    ``items`` are parsed Telegram posts of any channels (already-seen posts
    included). Returns a list of decisions, one per photo group:
    {channel, photos: [ids], target: id|None, side: 'before'|'after'|'', reason}.
    """
    by_channel: dict[str, list[dict]] = {}
    for it in items:
        if not it.get("tg_post_id"):
            continue
        by_channel.setdefault((it.get("tg_channel") or "").lower(), []).append(it)

    decisions: list[dict[str, Any]] = []
    for chan, posts in by_channel.items():
        posts = sorted(posts, key=lambda x: int(x["tg_post_id"]))
        i = 0
        n = len(posts)
        while i < n:
            if not is_photo_only(posts[i]):
                i += 1
                continue
            j = i
            while j + 1 < n and is_photo_only(posts[j + 1]):
                j += 1
            group = posts[i : j + 1]
            prev = posts[i - 1] if i > 0 else None
            nxt = posts[j + 1] if j + 1 < n else None
            # The opposite neighbour blocks the match when it is a text message
            # published within the window: the photos could belong to it.
            prev_blocks = _is_separator(prev) and _within(prev, group)
            next_blocks = _is_separator(nxt) and _within(nxt, group)
            ok_prev = _eligible_target(prev) and _within(prev, group)
            ok_next = _eligible_target(nxt) and _within(nxt, group)
            dec: dict[str, Any] = {
                "channel": chan,
                "photos": [int(m["tg_post_id"]) for m in group],
                "images": [u for m in group for u in _images(m)],
                "prev": int(prev["tg_post_id"]) if prev is not None else None,
                "next": int(nxt["tg_post_id"]) if nxt is not None else None,
                "target": None,
                "target_item": None,
                "side": "",
                "reason": "",
            }
            if ok_prev and next_blocks:
                dec["reason"] = "ambiguous: another text message follows within the window"
            elif ok_next and prev_blocks:
                dec["reason"] = "ambiguous: another text message precedes within the window"
            elif ok_prev:
                dec.update(target=int(prev["tg_post_id"]), target_item=prev, side="after", reason="photos posted after the text")
            elif ok_next:
                dec.update(target=int(nxt["tg_post_id"]), target_item=nxt, side="before", reason="photos posted before the text")
            elif (prev_blocks and not _eligible_target(prev)) or (next_blocks and not _eligible_target(nxt)):
                dec["reason"] = "neighbouring text post within the window already has media or is forwarded"
            else:
                dec["reason"] = "no eligible neighbouring text post within the window"
            decisions.append(dec)
            i = j + 1
    return decisions


def _img_tag(url: str) -> str:
    return f'<p><img src="{htmllib.escape(url, quote=True)}" alt=""/></p>'


def add_images_to_html(content_html: str, before: list[str], after: list[str]) -> str:
    """Put ``before`` photos ahead of the text and ``after`` photos after the text
    (before the video link / «Джерело:» line), keeping everything else intact."""
    html_out = content_html or ""
    existing = set(re.findall(r'<img[^>]+src="([^"]+)"', html_out))
    before = [u for u in before if htmllib.escape(u, quote=True) not in existing and u not in existing]
    after = [u for u in after if htmllib.escape(u, quote=True) not in existing and u not in existing]
    if before:
        html_out = "\n".join(_img_tag(u) for u in before) + ("\n" + html_out if html_out else "")
    if after:
        block = "\n".join(_img_tag(u) for u in after)
        # insert before the bare video-post link or the attribution paragraph
        m = re.search(r'\n?<p>(?:https://t\.me/[^<\s]+|Джерело:)', html_out)
        if m:
            html_out = html_out[: m.start()].rstrip("\n") + "\n" + block + "\n" + html_out[m.start():].lstrip("\n")
        else:
            html_out = (html_out.rstrip("\n") + "\n" if html_out else "") + block
    return html_out


def attach_adjacent_photos(items: list[dict]) -> list[dict[str, Any]]:
    """Attach matched photo groups to their text posts in memory (prefetched data).

    Returns the decisions; matched ones carry ``target_item``. Idempotent: a post
    that already received photos has images and is no longer eligible.
    """
    decisions = plan_adjacent_photos(items)
    for dec in decisions:
        tgt = dec.get("target_item")
        if tgt is None:
            continue
        pre = tgt.get("prefetched")
        if not isinstance(pre, dict):
            dec["target"] = None
            dec["reason"] = "target has no parsed content"
            continue
        imgs = [u for u in dec["images"]]
        uniq: list[str] = []
        for u in imgs:
            if u not in uniq:
                uniq.append(u)
        if not uniq:
            continue
        before = uniq if dec["side"] == "before" else []
        after = uniq if dec["side"] == "after" else []
        key = "tg_adjacent_before" if before else "tg_adjacent_after"
        tgt[key] = list(tgt.get(key) or []) + [u for u in uniq if u not in (tgt.get(key) or [])]
        pre["content_html"] = add_images_to_html(pre.get("content_html") or "", before, after)
        pre["images"] = before + list(pre.get("images") or []) + after
        pre["lead_image"] = pre["images"][0]
        tgt["tg_adjacent_photos"] = list(tgt.get("tg_adjacent_photos") or []) + dec["photos"]
        log.info(
            "telegram: attached %d photo(s) from caption-less post(s) %s to %s (%s)",
            len(uniq), ",".join(map(str, dec["photos"])), tgt.get("source_url"), dec["reason"],
        )
    return decisions


def refresh_adjacent_photos(conn, items: list[dict]) -> int:
    """Add photos posted after a text post to that post if it is already stored without images.

    The stored row keeps its link / GUID, so the feed item is updated in place and no
    duplicate news item is created. Rows that already have any image are left alone.
    Returns how many stored rows got photos.
    """
    import json

    from newsfeed.store import update_article

    changed = 0
    for it in items:
        before = list(it.get("tg_adjacent_before") or [])
        after = list(it.get("tg_adjacent_after") or [])
        if not (before or after) or not it.get("source_url"):
            continue
        row = conn.execute(
            "SELECT id, lead_image, images_json, content_html FROM articles WHERE source_url = ? "
            "ORDER BY id DESC LIMIT 1",
            (it["source_url"],),
        ).fetchone()
        if row is None:
            continue
        try:
            stored = json.loads(row["images_json"] or "[]")
        except Exception:  # noqa: BLE001
            stored = []
        html_now = row["content_html"] or ""
        if (row["lead_image"] or "").strip() or stored or "<img" in html_now:
            continue
        new_html = add_images_to_html(html_now, before, after)
        images = before + after
        update_article(conn, int(row["id"]), {
            "lead_image": images[0],
            "images_json": json.dumps(images, ensure_ascii=False),
            "content_html": new_html,
        })
        changed += 1
        log.info("telegram: stored post %s got %d photo(s) from adjacent caption-less message(s)",
                 it["source_url"], len(images))
    return changed
