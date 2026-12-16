"""Perceptual-hash (dHash) deduplication of near-identical photos.

Official channels often publish the same photo re-encoded or cropped, under different
file names (e.g. kharkiv-primary/img/524381b34fce79d46ecb.webp and da00337b11ec89657679.jpg).
Only local mirrored files of this site are hashed; remote URLs are compared by URL only.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

DHASH_THRESHOLD = 10  # Hamming distance on 64-bit dHash; duplicates measured 1-2, different photos >= 20
_CACHE: dict[str, tuple[int, int] | None] = {}
_ROOTS: list[Path] = []


def set_roots(roots: list[Path]) -> None:
    global _ROOTS
    _ROOTS = [Path(r) for r in roots if r]


def _local_path(url: str) -> Path | None:
    m = re.search(r"kharkiv-news-feed/(.+?/img)/([^/?#]+)$", url or "")
    if not m:
        return None
    rel, name = m.group(1), m.group(2)
    cands = [r / name for r in _ROOTS] + [Path(__file__).resolve().parents[2] / rel / name]
    for p in cands:
        if p.is_file():
            return p
    return None


def fingerprint(url: str) -> tuple[int, int] | None:
    """(dHash, pixel area) of a local image, or None."""
    p = _local_path(url)
    if p is None:
        return None
    key = str(p)
    if key in _CACHE:
        return _CACHE[key]
    res = None
    try:
        from PIL import Image

        with Image.open(p) as im:
            area = im.size[0] * im.size[1]
            g = im.convert("L").resize((9, 8), Image.LANCZOS)
            px = list(g.tobytes())
        v = 0
        for y in range(8):
            for x in range(8):
                v = (v << 1) | (1 if px[y * 9 + x] > px[y * 9 + x + 1] else 0)
        res = (v, area)
    except Exception as exc:  # Pillow missing or unreadable file: no perceptual dedup
        log.debug("image dedup: cannot hash %s (%s)", p.name, type(exc).__name__)
        res = None
    _CACHE[key] = res
    return res


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def dedupe_images(urls: list[str], threshold: int = DHASH_THRESHOLD) -> list[str]:
    """Drop near-identical photos, keeping the largest version in the position of the first occurrence."""
    out: list[str] = []
    fps: list[tuple[int, int] | None] = []
    for u in urls:
        if not u or u in out:
            continue
        f = fingerprint(u)
        dup_at = None
        if f is not None:
            for i, g in enumerate(fps):
                if g is not None and hamming(f[0], g[0]) <= threshold:
                    dup_at = i
                    break
        if dup_at is None:
            out.append(u)
            fps.append(f)
        elif f[1] > (fps[dup_at][1] if fps[dup_at] else 0):
            out[dup_at] = u  # larger version wins, keeps the earlier position
            fps[dup_at] = f
    return out
