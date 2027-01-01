"""Junk-image and per-item visual-duplicate filter for feed output (no API cost).

Runs at render time (feed_write.render_feed), so it covers Telegram/mirrored
images and ordinary web-article images alike, and also cleans items that are
already stored in state.db.

Junk (dropped):
  * width < 400 or height < 220          e.g. Telegram 320x180 video-preview frames
  * file smaller than 5 KB
  * near-solid / blank / black frames: grayscale std-dev < 8.0

Duplicates (within one news item): 64-bit dHash Hamming distance <= 10. The
higher-resolution copy is kept (ties: larger file, then earlier position).

Image bytes come from the local mirrored file when the URL is one of this
repo's GitHub Pages images, otherwise the image is downloaded once per run
(short timeout, size cap). Unknown images (download failed, Pillow missing,
unreadable format) are always kept.
"""
from __future__ import annotations

import html as html_lib
import io
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger(__name__)

MIN_WIDTH = 400
MIN_HEIGHT = 220
MIN_BYTES = 5120
MIN_STDDEV = 8.0

DHASH_DUP = 10           # same picture (re-encoded / resized / lightly cropped)

MAX_CHECKED_PER_ITEM = 6
DOWNLOAD_TIMEOUT = (4.0, 6.0)
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
DOWNLOAD_WORKERS = 6

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PAGES_RE = re.compile(r"^https?://ukitfree-wq\.github\.io/kharkiv-news-feed/(.+)$", re.I)
_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.I)
_SRC_RE = re.compile(r"\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.I)


@dataclass
class ImageInfo:
    width: int
    height: int
    size: int
    stddev: float
    dhash: int

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def junk_reason(self) -> str:
        if self.width < MIN_WIDTH or self.height < MIN_HEIGHT:
            return f"small:{self.width}x{self.height}"
        if self.size < MIN_BYTES:
            return f"tiny:{self.size}B"
        if self.stddev < MIN_STDDEV:
            return f"flat:std={self.stddev:.1f}"
        return ""


def pillow_available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except Exception:
        return False


def analyze_bytes(data: bytes) -> ImageInfo | None:
    """Measure an image; None if it cannot be decoded (then it is kept as-is)."""
    try:
        from PIL import Image, ImageOps, ImageStat
    except Exception:
        return None
    try:
        with Image.open(io.BytesIO(data)) as im0:
            w, h = im0.size
            im = im0
            try:
                im = ImageOps.exif_transpose(im0) or im0
                w, h = im.size
            except Exception:
                pass
            if im.mode in ("RGBA", "LA", "P", "PA"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                bg.alpha_composite(rgba)
                g = bg.convert("L")
            else:
                g = im.convert("L")
        gs = g
        if max(g.size) > 256:
            gs = g.copy()
            gs.thumbnail((256, 256))
        stddev = float(ImageStat.Stat(gs).stddev[0])

        px = list(g.resize((9, 8), Image.LANCZOS).tobytes())
        dh = 0
        for y in range(8):
            for x in range(8):
                dh = (dh << 1) | (1 if px[y * 9 + x] > px[y * 9 + x + 1] else 0)
        return ImageInfo(int(w), int(h), len(data), stddev, dh)
    except Exception as exc:
        log.debug("image filter: cannot decode image (%s)", type(exc).__name__)
        return None


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def is_duplicate(a: ImageInfo, b: ImageInfo) -> bool:
    return hamming(a.dhash, b.dhash) <= DHASH_DUP


# --------------------------------------------------------------------------- bytes lookup
_INFO: dict[str, ImageInfo | None] = {}
_LOCK = threading.Lock()
_SESSION = None
_EXTRA_ROOTS: list[Path] = []


def set_roots(roots: list[Path]) -> None:
    """Extra directories that hold mirrored images (e.g. the mirror staging dir)."""
    global _EXTRA_ROOTS
    _EXTRA_ROOTS = [Path(r) for r in roots if r]


def reset_cache() -> None:
    with _LOCK:
        _INFO.clear()


def enabled() -> bool:
    return os.environ.get("NEWSFEED_IMAGE_FILTER", "1").strip().lower() not in {"0", "false", "no", "off"}


def local_path(url: str) -> Path | None:
    m = _PAGES_RE.match(url or "")
    if not m:
        return None
    rel = m.group(1).split("?")[0].split("#")[0]
    if ".." in rel or "/img/" not in "/" + rel:
        return None
    name = rel.rsplit("/", 1)[-1]
    cands = [_REPO_ROOT / rel] + [r / name for r in _EXTRA_ROOTS]
    for p in cands:
        try:
            if p.is_file() and p.stat().st_size > 0:
                return p
        except OSError:
            continue
    return None


def _download(url: str) -> bytes | None:
    global _SESSION
    try:
        import requests
    except Exception:
        return None
    try:
        if _SESSION is None:
            s = requests.Session()
            s.headers.update({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            })
            _SESSION = s
        host = urlparse(url).hostname or ""
        with _SESSION.get(url, timeout=DOWNLOAD_TIMEOUT, stream=True,
                          headers={"Referer": f"https://{host}/"} if host else {}) as r:
            if r.status_code != 200:
                return None
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype and not (ctype.startswith("image/") or ctype == "application/octet-stream"):
                return None
            data = b""
            for chunk in r.iter_content(65536):
                data += chunk
                if len(data) > MAX_DOWNLOAD_BYTES:
                    return None
            return data or None
    except Exception as exc:
        log.debug("image filter: download failed %s (%s)", url[:120], type(exc).__name__)
        return None


def _load(url: str, allow_download: bool) -> ImageInfo | None:
    p = local_path(url)
    data: bytes | None = None
    if p is not None:
        try:
            data = p.read_bytes()
        except OSError:
            data = None
    elif allow_download and url.startswith(("http://", "https://")):
        data = _download(url)
    else:
        return None
    return analyze_bytes(data) if data else None


def prefetch(urls: list[str], allow_download: bool = True) -> None:
    """Load/analyze URLs not seen yet in this run (parallel downloads)."""
    todo = []
    with _LOCK:
        for u in urls:
            if u and u not in _INFO and u not in todo:
                todo.append(u)
                _INFO[u] = None  # reserve
    if not todo:
        return
    remote = [u for u in todo if local_path(u) is None]
    if len(remote) > 1 and allow_download:
        with ThreadPoolExecutor(max_workers=min(DOWNLOAD_WORKERS, len(remote))) as ex:
            res = dict(zip(todo, [None] * len(todo)))
            for u, info in zip(remote, ex.map(lambda x: _load(x, True), remote)):
                res[u] = info
            for u in todo:
                if u not in remote:
                    res[u] = _load(u, allow_download)
    else:
        res = {u: _load(u, allow_download) for u in todo}
    with _LOCK:
        _INFO.update(res)


def info_for(url: str) -> ImageInfo | None:
    with _LOCK:
        return _INFO.get(url)


# --------------------------------------------------------------------------- item filter
def _body_imgs(content_html: str) -> list[str]:
    out = []
    for tag in _IMG_TAG_RE.findall(content_html or ""):
        m = _SRC_RE.search(tag)
        if m:
            out.append(html_lib.unescape(m.group(1)))
    return out


def _better(a: tuple, b: tuple) -> bool:
    """Is candidate a (area, size, -order) better than b?"""
    return a > b


def plan(lead: str, images: list[str], content_html: str, infos: dict[str, ImageInfo | None]):
    """Decide the outcome. Returns (new_lead, new_images, replace, drop, reasons).

    replace maps a dropped duplicate URL to the kept URL; drop is the set of
    junk URLs to remove entirely.
    """
    order: list[str] = []
    for u in ([lead] if lead else []) + list(images) + _body_imgs(content_html):
        if u and u not in order:
            order.append(u)
    checked = order[:MAX_CHECKED_PER_ITEM]
    drop: dict[str, str] = {}
    survivors: list[str] = []
    for u in checked:
        info = infos.get(u)
        reason = info.junk_reason if info is not None else ""
        if reason:
            drop[u] = reason
        else:
            survivors.append(u)

    def key(u: str) -> tuple:
        info = infos.get(u)
        return (info.area if info else 0, info.size if info else 0, -order.index(u))

    # cluster duplicates
    clusters: list[list[str]] = []
    for u in survivors:
        iu = infos.get(u)
        placed = False
        if iu is not None:
            for c in clusters:
                if any(infos.get(v) is not None and is_duplicate(iu, infos[v]) for v in c):
                    c.append(u)
                    placed = True
                    break
        if not placed:
            clusters.append([u])
    replace: dict[str, str] = {}
    winners: set[str] = set()
    for c in clusters:
        best = c[0]
        for v in c[1:]:
            if _better(key(v), key(best)):
                best = v
        winners.add(best)
        for v in c:
            if v != best:
                replace[v] = best

    def fix(u: str) -> str:
        return replace.get(u, u)

    new_images: list[str] = []
    for u in ([lead] if lead else []) + list(images):
        if u in drop:
            continue
        v = fix(u)
        if v and v not in new_images:
            new_images.append(v)
    if lead and lead not in drop:
        new_lead = fix(lead)
    else:
        # lead dropped (junk / missing): promote the first surviving image
        new_lead = ""
        for u in list(images) + _body_imgs(content_html):
            if u in drop:
                continue
            v = fix(u)
            if v:
                new_lead = v
                break
        if not new_lead and new_images:
            new_lead = new_images[0]
    if new_lead and new_lead not in new_images:
        new_images.insert(0, new_lead)
    elif new_lead:
        new_images = [new_lead] + [u for u in new_images if u != new_lead]
    return new_lead, new_images, replace, drop, order


def _rewrite_html(content_html: str, replace: dict[str, str], drop: dict[str, str]) -> str:
    if not content_html or (not replace and not drop):
        return content_html
    try:
        from bs4 import BeautifulSoup
    except Exception:
        return content_html
    soup = BeautifulSoup(content_html, "lxml")
    body = soup.body or soup
    changed = False
    for img in list(body.find_all("img")):
        src = html_lib.unescape(img.get("src") or "")
        if src in drop:
            parent = img.parent
            img.decompose()
            if (parent is not None and parent.name in {"p", "figure", "div", "a"}
                    and not parent.get_text(strip=True) and not parent.find("img")):
                parent.decompose()
            changed = True
        elif src in replace:
            img["src"] = replace[src]
            for attr in ("srcset", "data-src"):
                if img.has_attr(attr):
                    del img[attr]
            changed = True
    if not changed:
        return content_html
    # collapse repeated identical <img> left after replacement
    seen: set[str] = set()
    for img in list(body.find_all("img")):
        src = img.get("src") or ""
        if src in seen and (src in replace.values()):
            parent = img.parent
            img.decompose()
            if (parent is not None and parent.name in {"p", "figure", "div", "a"}
                    and not parent.get_text(strip=True) and not parent.find("img")):
                parent.decompose()
        else:
            seen.add(src)
    return "".join(str(c) for c in body.contents)


def filter_item(lead: str, images: list[str], content_html: str, *, allow_download: bool = True,
                label: str = ""):
    """Filter one feed item. Returns (lead, images, content_html). Never raises."""
    try:
        if not enabled() or not pillow_available():
            return lead, images, content_html
        images = [u for u in (images or []) if isinstance(u, str) and u]
        order: list[str] = []
        for u in ([lead] if lead else []) + images + _body_imgs(content_html):
            if u and u not in order:
                order.append(u)
        if not order:
            return lead, images, content_html
        prefetch(order[:MAX_CHECKED_PER_ITEM], allow_download=allow_download)
        infos = {u: info_for(u) for u in order[:MAX_CHECKED_PER_ITEM]}
        new_lead, new_images, replace, drop, _ = plan(lead, images, content_html, infos)
        if not replace and not drop:
            return lead, images, content_html
        new_html = _rewrite_html(content_html, replace, drop)
        for u, why in drop.items():
            log.info("image filter: dropped junk %s (%s) %s", u[-60:], why, label[:60])
        for u, v in replace.items():
            log.info("image filter: dropped duplicate %s -> kept %s %s", u[-60:], v[-60:], label[:60])
        return new_lead, new_images, new_html
    except Exception as exc:
        log.warning("image filter failed (%s); item left unchanged", exc)
        return lead, images, content_html
