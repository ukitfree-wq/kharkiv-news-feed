"""Copies images from hosts that block WordPress importers onto the feed's own site.

Some image hosts refuse requests that WP Automatic (or a reader's browser on the
importing site) makes: cdn4.suspilne.media answers 403 to an empty User-Agent,
od-news.com and 2day.kh.ua answer 403 to any foreign Referer. Public image
proxies are no fix (Suspilne's CDN blocks wsrv.nl and i0.wp.com too), so for the
hosts listed in ``image_mirror.hosts`` the engine downloads each image once with
the browser User-Agent and publishes it next to the feed on GitHub Pages, which
serves it to any client. Images on every other host keep their original URL.

``apply`` runs just before a fresh item is stored. ``backfill`` also rewrites
cdn/objectiv URLs still sitting on items already in the output feed (GUIDs and
canonical links are left untouched) so a later import sees working URLs.
``finalize`` stages the files the current feed references (and drops
unreferenced files from the staging directory only). publish.sh copies those
files onto main without deleting already-published images, so importing sites
that already hotlink a URL keep working after the item leaves the output
feed. A download that fails is retried with backoff (HTTP 403/429/5xx and
timeouts; TLS/SSL failures fail immediately). If every attempt fails, body
images are dropped from the HTML and the image list so WordPress importers
are not left hanging on a host they cannot reach. A failed *lead* keeps its
original URL so a later run can retry; the aggregator will not *publish*
that item until the lead is successfully mirrored (see
``newsfeed.require_image``) — an unmirrored URL that importers cannot fetch
is not written to the feed.
Suspilne's CDN intermittently answers 403 when many images are fetched at
once; retries and a short gap between requests are the countermeasure.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from newsfeed import polite
from newsfeed.feed_html import _unwrap_picture, image_stem, is_social_card_image, resolve_img_src

log = logging.getLogger(__name__)

_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}
_MAX_BYTES = 10 * 1024 * 1024
_RETRYABLE_STATUS = (403, 408, 425, 429, 500, 502, 503, 504)


def _retryable(exc: BaseException) -> bool:
    # SSLError is a ConnectionError subclass; a broken handshake will not
    # start working a second later, and retries would stall the feed job.
    if isinstance(exc, requests.exceptions.SSLError):
        return False
    if isinstance(exc, requests.Timeout):
        return True
    if isinstance(exc, requests.ConnectionError):
        return True
    text = str(exc)
    return any(f"HTTP {code}" in text for code in _RETRYABLE_STATUS)




class ImageMirror:
    def __init__(self, cfg: dict, repo_root: Path, staging: Path, user_agent: str, timeout: float = 20):
        self.hosts = {h.lower() for h in (cfg.get("hosts") or [])}
        self.base_url = (cfg.get("base_url") or "").rstrip("/") + "/"
        self.public_dir = repo_root / (cfg.get("public_dir") or "img")
        self.staging = staging
        self.max_per_item = int(cfg.get("max_per_item") or 30)
        self.timeout = timeout
        self.max_attempts = int(cfg.get("max_attempts") or 4)
        self.backoff_seconds = float(cfg.get("backoff_seconds") or 0.6)
        self.request_gap_seconds = float(cfg.get("request_gap_seconds") or 0.25)
        self._sleep = time.sleep
        self._last_request_at = 0.0
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": user_agent,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.4",
            "Sec-Fetch-Dest": "image",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Site": "cross-site",
        })
        # Polite hosts (Suspilne CDN): honest bot UA, no Sec-Fetch-*, pause after 403/429.
        polite.install(self.session)
        self.downloaded = 0
        self.failed = 0
        self._done: dict[str, str] = {}
        self._failed: set[str] = set()
        if self.staging.exists():
            shutil.rmtree(self.staging)
        self.staging.mkdir(parents=True, exist_ok=True)

    @property
    def enabled(self) -> bool:
        return bool(self.hosts and self.base_url != "/")

    def _wanted(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    def _name_stem(self, url: str) -> str:
        host = (urlparse(url).hostname or "").lower()
        return hashlib.sha1(f"{host}{image_stem(url)}".encode()).hexdigest()[:20]

    def _existing(self, stem: str) -> Path | None:
        for d in (self.staging, self.public_dir):
            for ext in _EXT.values():
                p = d / f"{stem}{ext}"
                if p.is_file() and p.stat().st_size > 0:
                    return p
        return None

    def mirror_url(self, url: str, referer: str = "") -> str:
        """Mirrored URL for ``url`` (downloading it if needed), or ``url`` unchanged."""
        if not url or not self._wanted(url):
            return url
        if url in self._done:
            return self._done[url]
        stem = self._name_stem(url)
        found = self._existing(stem)
        if found is None:
            found = self._download(url, stem, referer)
            if found is None:
                self._failed.add(url)
                self._done[url] = url
                return url
        mirrored = self.base_url + found.name
        self._done[url] = mirrored
        return mirrored

    def _gap(self) -> None:
        gap = self.request_gap_seconds
        if gap <= 0:
            return
        now = time.monotonic()
        wait = self._last_request_at + gap - now
        if wait > 0:
            self._sleep(wait)
        self._last_request_at = time.monotonic()

    def _download(self, url: str, stem: str, referer: str) -> Path | None:
        """Fetch ``url`` with retries/backoff. Returns the staged file, or None."""
        headers = {"Referer": referer} if referer else {}
        last_exc: Exception | None = None
        attempts = max(1, self.max_attempts)
        for attempt in range(1, attempts + 1):
            try:
                self._gap()
                r = self.session.get(url, headers=headers, timeout=self.timeout, stream=True)
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if r.status_code != 200 or ctype not in _EXT:
                    raise ValueError(f"HTTP {r.status_code} {ctype or 'no content-type'}")
                data = b""
                for chunk in r.iter_content(65536):
                    data += chunk
                    if len(data) > _MAX_BYTES:
                        raise ValueError("larger than 10 MB")
                if not data:
                    raise ValueError("empty body")
                found = self.staging / f"{stem}{_EXT[ctype]}"
                found.write_bytes(data)
                self.downloaded += 1
                if attempt > 1:
                    log.info("image mirror: downloaded %s on attempt %d/%d", url[:120], attempt, attempts)
                return found
            except Exception as exc:
                last_exc = exc
                retryable = _retryable(exc)
                log.warning(
                    "image mirror: %s attempt %d/%d failed (%s)%s",
                    url[:160],
                    attempt,
                    attempts,
                    exc,
                    "; retrying" if retryable and attempt < attempts else "",
                )
                if not retryable or attempt >= attempts:
                    break
                self._sleep(self.backoff_seconds * (2 ** (attempt - 1)))
        self.failed += 1
        log.warning("image mirror: could not copy %s (%s)", url[:160], last_exc)
        return None

    def _drop_or_mirror(self, url: str, referer: str, budget: list[int], *, drop_on_fail: bool) -> str:
        """Return the mirrored URL, the original lead URL, or ``""`` to drop."""
        if not url or not self._wanted(url):
            return url
        # Reuse a decision already paid for out of the per-item budget.
        if url in self._done:
            new = self._done[url]
            if drop_on_fail and (url in self._failed or not new or (self._wanted(new) and new == url)):
                return ""
            return new
        if budget[0] <= 0:
            if drop_on_fail:
                log.warning("image mirror: dropping %s (per-item cap)", url[:160])
                return ""
            return url
        budget[0] -= 1
        new = self.mirror_url(url, referer)
        if drop_on_fail and (not new or url in self._failed or (self._wanted(new) and new == url)):
            return ""
        return new

    @staticmethod
    def _remove_img(img) -> None:
        parent = img.parent
        img.decompose()
        if parent is not None and parent.name in {"p", "figure", "div"} and not parent.get_text(strip=True) and not parent.find("img"):
            parent.decompose()

    def apply(self, item: dict) -> None:
        """Rewrite a new item's images on mirrored hosts (content, lead, image list).

        Body images that cannot be copied (or that exceed ``max_per_item``) are
        removed. A lead that cannot be copied keeps its original URL so
        ``require_image`` can hold the item back for a later retry.
        """
        if not self.enabled:
            return
        page = item.get("canonical_url") or ""
        budget = [self.max_per_item]

        def m(url: str, *, drop_on_fail: bool = True) -> str:
            return self._drop_or_mirror(url, page, budget, drop_on_fail=drop_on_fail)

        html = item.get("content_html") or ""
        if html and any(h in html for h in self.hosts):
            soup = BeautifulSoup(html, "lxml")
            body = soup.body or soup
            changed = False
            for pic in list(body.find_all("picture")):
                img = pic.find("img")
                src = resolve_img_src(img, page) if img is not None else ""
                if src and self._wanted(src):
                    _unwrap_picture(pic, page)
                    changed = True
            for img in list(body.find_all("img")):
                src = resolve_img_src(img, page)
                if not src or not self._wanted(src):
                    continue
                new = m(src, drop_on_fail=True)
                if not new:
                    self._remove_img(img)
                    changed = True
                elif new != src:
                    img.attrs = {"src": new, "alt": img.get("alt") or ""}
                    changed = True
            if changed:
                item["content_html"] = "".join(str(c) for c in body.contents)
        if item.get("lead_image"):
            item["lead_image"] = m(item["lead_image"], drop_on_fail=False)
        if item.get("images"):
            kept = []
            for u in item["images"]:
                if not isinstance(u, str):
                    kept.append(u)
                    continue
                new = m(u, drop_on_fail=True)
                if new:
                    kept.append(new)
            item["images"] = kept

    def backfill(self, rows: list[dict]) -> dict:
        """Rewrite leftover mirrored-host URLs on items already in the feed.

        Updates ``content_html``, ``lead_image`` and ``images`` in place. Does
        not touch GUIDs, canonical URLs or links. Social-card (automatic-og)
        images are left for sanitize_feed_html to drop when a lead exists.
        """
        if not self.enabled:
            return {"items": 0, "urls": 0}
        items_changed = 0
        urls_before = 0
        for row in rows:
            html = row.get("content_html") or ""
            lead = row.get("lead_image") or ""
            images = row.get("images")
            if images is None:
                raw = row.get("images_json") or "[]"
                try:
                    images = json.loads(raw) if isinstance(raw, str) else list(raw or [])
                except json.JSONDecodeError:
                    images = []
            if not isinstance(images, list):
                images = []
            item = {
                "canonical_url": row.get("canonical_url") or row.get("source_url") or "",
                "content_html": html,
                "lead_image": lead,
                "images": list(images),
            }
            _strip_social_cards_from_item(item)
            html, lead, images = item["content_html"], item["lead_image"], item["images"]
            pending = [u for u in [lead, *images] if isinstance(u, str) and self._wanted(u)]
            if html:
                pending.extend(u for u in _urls_in(html) if self._wanted(u))
            # unique pending originals
            seen = set()
            uniq = []
            for u in pending:
                if u not in seen:
                    seen.add(u)
                    uniq.append(u)
            if not uniq:
                continue
            urls_before += len(uniq)
            self.apply(item)
            if (
                item["content_html"] != html
                or item["lead_image"] != lead
                or item["images"] != images
            ):
                row["content_html"] = item["content_html"]
                row["lead_image"] = item["lead_image"]
                row["images"] = item["images"]
                row["images_json"] = json.dumps(item["images"], ensure_ascii=False)
                row["_mirror_backfilled"] = True
                items_changed += 1
        log.info(
            "image mirror backfill: rewrote %d item(s), %d original URL(s) were candidates",
            items_changed,
            urls_before,
        )
        return {"items": items_changed, "urls": urls_before}

    def finalize(self, rows) -> None:
        """Stage exactly the mirrored files the output feed references."""
        if not self.enabled:
            return
        pat = re.compile(re.escape(self.base_url) + r"([0-9a-f]{20}\.(?:jpg|png|webp|gif))")
        wanted: set[str] = set()
        for r in rows:
            keys = r.keys()
            for k in ("content_html", "lead_image", "images_json"):
                if k in keys and r[k]:
                    wanted.update(pat.findall(r[k]))
        missing = 0
        for name in sorted(wanted):
            dst = self.staging / name
            if dst.is_file():
                continue
            src = self.public_dir / name
            if src.is_file():
                shutil.copy2(src, dst)
            else:
                missing += 1
        # Files downloaded this run but not referenced by the output feed belong to
        # items held back (daily cap, freshness) or otherwise left out. Keep them so
        # publish.sh commits them: when such an item is released later, its stored
        # mirrored URL then finds the file in public_dir. (Staging is emptied at the
        # start of every run, so anything here was downloaded by this run.) Deleting
        # them left released items pointing at /img/ files that were never committed
        # (HTTP 404), e.g. odesa-primary od_patrolpolice/21407.
        kept_unreferenced = 0
        for p in self.staging.iterdir():
            if p.name not in wanted and p.is_file():
                kept_unreferenced += 1
        # Safety net: a referenced mirrored file that exists neither in staging nor
        # on main must not be published as a dead link; drop it from the written feed.
        gone = {
            name for name in wanted
            if not (self.staging / name).is_file() and not (self.public_dir / name).is_file()
        }
        dropped = self._drop_missing_from_written_feed(gone) if gone else 0
        log.info(
            "image mirror: %d file(s) referenced by the feed, %d downloaded this run, %d kept original, "
            "%d missing, %d unreferenced kept for held items, %d dead reference(s) removed from the feed",
            len(wanted), self.downloaded, self.failed, missing, kept_unreferenced, dropped,
        )

    def _drop_missing_from_written_feed(self, gone: set[str]) -> int:
        """Remove references to mirrored files in ``gone`` from the feed written next to staging."""
        feed = self.staging.parent / "feed.xml"
        if not feed.is_file() or not gone:
            return 0
        xml = feed.read_text(encoding="utf-8")
        urls = {self.base_url + name for name in gone}
        q = chr(34)

        def attr_ref(tag_re: str, u: str) -> str:
            return tag_re + r"[^>]*\b(?:src|url)=" + q + re.escape(u) + q + r"[^>]*/?>"

        def fix_item(m: re.Match) -> str:
            item = m.group(0)
            if not any(u in item for u in urls):
                return item
            had_images = "<enclosure " in item or "<media:content " in item
            for u in urls:
                if u not in item:
                    continue
                item = re.sub(attr_ref(r"<img\b", u), "", item)
                for tag in (r"\n?<enclosure\b", r"\n?<media:thumbnail\b", r"\n?<media:content\b"):
                    item = re.sub(attr_ref(tag, u), "", item)
            # wrappers left empty by a removed image
            item = re.sub(r"<(p|figure|div)>(?:\s|<br\s*/?>)*</\1>", "", item)
            if "<enclosure " not in item:
                rest = re.search(r"<media:content\b[^>]*\burl=" + q + r"([^" + q + r"]+)" + q, item)
                if rest is not None:
                    url = rest.group(1)
                    tm = re.search(r"\btype=" + q + r"([^" + q + r"]+)" + q, rest.group(0))
                    typ = tm.group(1) if tm else "image/jpeg"
                    anchor = item.find("<media:content ")
                    ins = (f'<enclosure url="{url}" type="{typ}" length="0"/>\n'
                           f'<media:thumbnail url="{url}"/>\n')
                    item = item[:anchor] + ins + item[anchor:]
                elif had_images and "<category>без фото</category>" not in item:
                    pos = item.find("<description>")
                    if pos > 0:
                        item = item[:pos] + "<category>без фото</category>\n" + item[pos:]
            return item

        new_xml = re.sub(r"<item>.*?</item>", fix_item, xml, flags=re.S)
        if new_xml != xml:
            tmp = feed.with_name(feed.name + ".mirror.tmp")
            tmp.write_text(new_xml, encoding="utf-8")
            tmp.replace(feed)
        log.warning(
            "image mirror: %d mirrored file(s) referenced by the feed are not published; removed dead links: %s",
            len(gone), ", ".join(sorted(gone)),
        )
        return len(gone)

def _urls_in(html: str) -> list[str]:
    return re.findall(r'https?://[^\s"\'<>]+', html or "")



def _strip_social_cards_from_item(item: dict) -> None:
    """Drop automatic-og (and already-mirrored copies) when a real photo exists."""
    html = item.get("content_html") or ""
    lead = item.get("lead_image") or ""
    images = [u for u in (item.get("images") or []) if isinstance(u, str)]
    has_real = any(u and not is_social_card_image(u) for u in [lead, *images]) or (
        html and any(not is_social_card_image(u) and u.startswith("http") for u in _urls_in(html)
                     if u.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")) or "/img/" in u)
    )
    if not has_real:
        return
    if html:
        soup = BeautifulSoup(html, "lxml")
        body = soup.body or soup
        changed = False
        for img in list(body.find_all("img")):
            if not is_social_card_image(img.get("src") or ""):
                continue
            parent = img.parent
            img.decompose()
            if parent is not None and parent.name in {"p", "figure", "div"} and not parent.get_text(strip=True) and not parent.find("img"):
                parent.decompose()
            changed = True
        if changed:
            item["content_html"] = "".join(str(c) for c in body.contents)
    if lead and is_social_card_image(lead):
        item["lead_image"] = next((u for u in images if u and not is_social_card_image(u)), "")
    item["images"] = [u for u in images if u and not is_social_card_image(u)]


def from_config(cfg: dict, repo_root: Path, output_feed: str) -> ImageMirror | None:
    mc = cfg.get("image_mirror") or {}
    if not mc.get("hosts"):
        return None
    ua = (cfg.get("extraction") or {}).get("user_agent") or "Mozilla/5.0"
    staging = Path(output_feed).parent / "img"
    return ImageMirror(mc, repo_root, staging, ua)
