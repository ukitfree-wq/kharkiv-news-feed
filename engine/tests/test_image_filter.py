"""Junk / duplicate image filter (newsfeed.image_filter)."""
from __future__ import annotations

import io
import random
import shutil
import tempfile
from pathlib import Path

import pytest

from newsfeed import image_filter as F

PIL = pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402

BASE = "https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/img/"
REAL = Path(__file__).resolve().parents[2] / "kharkiv-primary" / "img"


def _photo(w: int, h: int, seed: int = 1, quality: int = 90) -> bytes:
    """A normal-looking photo: gradient + random shapes (not flat, > 5 KB)."""
    rnd = random.Random(seed)
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = (int(255 * x / w), int(255 * y / h), (x * 7 + y * 3) % 256)
    d = ImageDraw.Draw(im)
    for _ in range(40):
        x0, y0 = rnd.randrange(w), rnd.randrange(h)
        x1, y1 = x0 + rnd.randrange(10, max(11, w // 3)), y0 + rnd.randrange(10, max(11, h // 3))
        col = tuple(rnd.randrange(256) for _ in range(3))
        if rnd.random() < 0.5:
            d.ellipse([x0, y0, x1, y1], fill=col)
        else:
            d.rectangle([x0, y0, x1, y1], fill=col)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _solid(w: int, h: int, color=(3, 3, 3)) -> bytes:
    # add tiny noise-free content so the file is not rejected only by size: save as PNG-ish big
    im = Image.new("RGB", (w, h), color)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=95)
    return buf.getvalue()


def _resize(data: bytes, w: int, h: int, quality: int = 80) -> bytes:
    im = Image.open(io.BytesIO(data)).convert("RGB").resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


class Store:
    def __init__(self, root: Path):
        self.root = root

    def put(self, name: str, data: bytes) -> str:
        (self.root / name).write_bytes(data)
        return BASE + name


@pytest.fixture
def store():
    d = Path(tempfile.mkdtemp())
    F.reset_cache()
    F.set_roots([d])
    yield Store(d)
    F.set_roots([])
    F.reset_cache()
    shutil.rmtree(d, ignore_errors=True)


def _info(data: bytes):
    i = F.analyze_bytes(data)
    assert i is not None
    return i


def _run(lead, images, html):
    return F.filter_item(lead, images, html, allow_download=False)


def _body(*urls, text="<p>Текст новини.</p>"):
    return "".join(f'<p><img alt="" src="{u}"/></p>' for u in urls) + text


# ------------------------------------------------------------------ junk rules
def test_reject_320x180_small_image():
    i = _info(_photo(320, 180))
    assert i.junk_reason.startswith("small:320x180")


def test_reject_under_5kb():
    # 800x600 with real detail, stored as a tiny optimized PNG (< 5 KB)
    im = Image.open(io.BytesIO(_photo(800, 600))).convert("P", palette=Image.ADAPTIVE, colors=2)
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    data = buf.getvalue()
    assert len(data) < 5120
    i = _info(data)
    assert (i.width, i.height) == (800, 600)
    assert i.stddev >= F.MIN_STDDEV
    assert i.junk_reason.startswith("tiny:")


def test_reject_near_black_solid_frame():
    i = _info(_solid(800, 600))
    assert i.size >= 0
    assert i.junk_reason.startswith(("flat:", "tiny:"))
    # a dark frame padded above 5 KB must still be flat
    im = Image.new("RGB", (800, 600), (2, 2, 2))
    buf = io.BytesIO()
    im.save(buf, "BMP")
    j = _info(buf.getvalue())
    assert j.size > 5120 and j.junk_reason.startswith("flat:")


def test_keep_valid_photo():
    data = _photo(800, 600)
    i = _info(data)
    assert len(data) > 5120
    assert i.junk_reason == ""


def test_low_light_photo_kept():
    im = Image.open(io.BytesIO(_photo(800, 600))).point(lambda v: int(v * 0.25))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    i = _info(buf.getvalue())
    assert i.stddev > F.MIN_STDDEV
    assert i.junk_reason == ""


# ------------------------------------------------------------------ item behaviour
def test_dedupe_resized_copy_keeps_higher_res(store):
    big = _photo(1200, 800, seed=3)
    small = _resize(big, 600, 400)
    u_small = store.put("small.jpg", small)
    u_big = store.put("big.jpg", big)
    assert F.hamming(_info(small).dhash, _info(big).dhash) <= F.DHASH_DUP
    lead, imgs, html = _run(u_small, [u_small, u_big], _body(u_small, u_big))
    assert lead == u_big
    assert imgs == [u_big]
    assert u_small not in html
    assert html.count(u_big) == 1


def test_different_photos_not_deduped(store):
    a = store.put("a.jpg", _photo(800, 600, seed=1))
    b = store.put("b.jpg", _photo(800, 600, seed=99))
    lead, imgs, html = _run(a, [a, b], _body(a, b))
    assert lead == a and imgs == [a, b]
    assert a in html and b in html


def test_lead_promoted_when_first_is_junk(store):
    junk = store.put("junk.jpg", _photo(320, 180))
    good = store.put("good.jpg", _photo(800, 600, seed=5))
    lead, imgs, html = _run(junk, [junk, good], _body(junk, good))
    assert lead == good
    assert imgs == [good]
    assert junk not in html and good in html


def test_strip_dropped_img_from_html(store):
    junk = store.put("black.jpg", _solid(900, 500) + b"")
    # make sure it is junk (flat or tiny)
    good = store.put("ok.jpg", _photo(1000, 700, seed=7))
    html_in = f'<p><img src="{junk}"/></p><p>Абзац</p><figure><img src="{junk}"/></figure><p><img src="{good}"/></p>'
    lead, imgs, html = _run(good, [good, junk], html_in)
    assert junk not in html
    assert "<figure" not in html
    assert "Абзац" in html and good in html
    assert junk not in imgs


def test_unknown_remote_image_kept(store, monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        return None

    monkeypatch.setattr(F, "_download", fake)
    u = "https://example.com/remote-photo.jpg"
    lead, imgs, html = F.filter_item(u, [u], _body(u))
    assert lead == u and imgs == [u] and u in html
    F.filter_item(u, [u], _body(u))
    assert len(calls) == 1  # downloaded at most once per run


def test_remote_web_image_filtered(store, monkeypatch):
    junk = _photo(320, 180)
    good = _photo(800, 600, seed=11)
    data = {"https://site.example/j.jpg": junk, "https://site.example/g.jpg": good}
    monkeypatch.setattr(F, "_download", lambda url: data.get(url))
    j, g = "https://site.example/j.jpg", "https://site.example/g.jpg"
    lead, imgs, html = F.filter_item(j, [j, g], _body(j, g))
    assert lead == g and imgs == [g] and j not in html


def test_all_junk_leaves_item_imageless(store):
    j1 = store.put("j1.jpg", _photo(320, 180, seed=2))
    lead, imgs, html = _run(j1, [j1], _body(j1))
    assert lead == "" and imgs == [] and j1 not in html and "Текст" in html


def test_render_feed_integration(store):
    junk = store.put("r-junk.jpg", _photo(320, 180))
    good = store.put("r-good.jpg", _photo(800, 600, seed=8))
    row = {
        "title": "Тест", "canonical_url": "https://t.me/test/1", "publisher": "P", "category": "",
        "extraction_status": "ok", "published_at": "2026-12-24T10:00:00Z",
        "lead_image": junk, "images_json": f'["{junk}", "{good}"]',
        "content_html": _body(junk, good), "content_text": "Текст",
    }
    from newsfeed.feed_write import render_feed

    xml = render_feed({"title": "t", "link": "l", "description": "d"}, [row])
    assert junk not in xml
    assert f'<enclosure url="{good}"' in xml


# ------------------------------------------------------------------ the real prokuratura_kharkiv/31764 images
REAL_JUNK = "ae492f7caf2e5265ba5a.jpg"
REAL_A = "a32dd0454bd4e039e118.jpg"
REAL_B = "ffe0115215ace9e35319.jpg"


needs_real = pytest.mark.skipif(
    not all((REAL / n).is_file() for n in (REAL_JUNK, REAL_A, REAL_B)), reason="real images not in checkout"
)


@needs_real
def test_real_prokuratura_images():
    junk = _info((REAL / REAL_JUNK).read_bytes())
    assert (junk.width, junk.height) == (320, 180)
    assert junk.junk_reason
    for n in (REAL_A, REAL_B):
        assert _info((REAL / n).read_bytes()).junk_reason == ""

    F.reset_cache()
    urls = [BASE + n for n in (REAL_JUNK, REAL_A, REAL_B)]
    lead, imgs, html = _run(urls[0], urls, _body(*urls))
    assert urls[0] not in html and urls[0] not in imgs
    assert lead in (urls[1], urls[2]) and lead == imgs[0]
