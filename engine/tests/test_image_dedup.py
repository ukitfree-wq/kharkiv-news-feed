"""Near-identical photos (same picture re-encoded/cropped) are collapsed; the largest version is kept."""
import re
from pathlib import Path

import pytest

from newsfeed import image_dedup as d

IMG = Path(__file__).resolve().parents[2] / "kharkiv-primary" / "img"
B = "https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/img/"
DUP_BIG = B + "524381b34fce79d46ecb.webp"   # 1280x853
DUP_SMALL = B + "da00337b11ec89657679.jpg"  # 512x290, same photo
OTHER = B + "617ae4a27069abbcbb2b.jpg"

pytestmark = pytest.mark.skipif(not (IMG / "524381b34fce79d46ecb.webp").is_file(), reason="fixture images missing")


def test_duplicate_pair_is_close_and_different_photos_are_far():
    a, b, o = d.fingerprint(DUP_BIG), d.fingerprint(DUP_SMALL), d.fingerprint(OTHER)
    assert a and b and o
    assert d.hamming(a[0], b[0]) <= d.DHASH_THRESHOLD
    assert d.hamming(a[0], o[0]) > d.DHASH_THRESHOLD and d.hamming(b[0], o[0]) > d.DHASH_THRESHOLD


def test_dedupe_keeps_largest_version_in_first_position():
    assert d.dedupe_images([OTHER, DUP_SMALL, DUP_BIG]) == [OTHER, DUP_BIG]
    assert d.dedupe_images([DUP_BIG, OTHER, DUP_SMALL]) == [DUP_BIG, OTHER]


def test_feed_writer_collapses_duplicates_in_media_and_body():
    from newsfeed.feed_write import _dedupe_near_images

    body = f'<p>Текст</p>\n<p><img alt="" src="{DUP_SMALL}"/></p>\n<p><img alt="" src="{OTHER}"/></p>'
    lead, images, new_body = _dedupe_near_images(OTHER, [OTHER, DUP_SMALL, DUP_BIG], body)
    assert lead == OTHER
    assert images == [OTHER, DUP_BIG]
    srcs = re.findall(r'<img[^>]+src="([^"]+)"', new_body)
    assert srcs == [DUP_BIG, OTHER]
