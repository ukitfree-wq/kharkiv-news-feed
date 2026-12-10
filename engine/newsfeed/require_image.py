"""Rules for requiring a lead image before an item may appear in the feed.

An item is published only when it has a publishable lead image (the URL that
becomes the RSS enclosure / media thumbnail). Two missing-image outcomes:

* ``no_image`` — the page was extracted and simply has no photo (for example
  a MyKharkiv weather brief whose hero is an inline SVG). Terminal: the item
  is stored so we do not scrape it again, is left out of the feed, and is
  left out of dedup reference sets. A later duplicate from another publisher
  that *does* have an image can still be published; an imageless earliest
  publisher must not occupy the once-only slot.
* ``pending_image`` — the scrape failed, or a lead on a host that must be
  mirrored could not be downloaded. The row stays in state but is not
  treated as "seen", so a later run retries it while the 30-minute intake
  window is still open. Once the window closes the row expires to
  ``no_image`` and is never published without a working lead (including not
  falling back to an unmirrored URL that importers cannot fetch).
"""
from __future__ import annotations

from typing import Any

NO_IMAGE_STATUS = "no_image"
PENDING_IMAGE_STATUS = "pending_image"
IMAGE_SKIP_STATUSES = frozenset({NO_IMAGE_STATUS, PENDING_IMAGE_STATUS})

def _get(item: Any, key: str, default: Any = "") -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    try:
        keys = item.keys()
        return item[key] if key in keys else default
    except Exception:
        return default


def publishable_lead(item: Any) -> str:
    """First usable lead/enclosure URL from ``lead_image`` or ``images`` / ``images_json``.

    Site chrome, default Open Graph cards and placeholder images are skipped,
    so a later in-article photo can still be the enclosure. An item with only
    a placeholder is treated as having no lead.
    """
    from newsfeed.lead_image import choose_lead

    return choose_lead(item)


def has_publishable_image(item: Any) -> bool:
    return bool(publishable_lead(item))


# Region option ``allow_imageless: true`` (primary-sources feed): an official post
# without any photo is still news; it is published without an enclosure and marked
# with <category>без фото</category>. Off (strict) for every media feed.
ALLOW_IMAGELESS = False


def configure(allow_imageless: bool) -> None:
    global ALLOW_IMAGELESS
    ALLOW_IMAGELESS = bool(allow_imageless)


def feed_image_ok(item: Any) -> bool:
    """May this stored / fresh item appear in the output feed image-wise?"""
    if has_publishable_image(item):
        return True
    if not ALLOW_IMAGELESS:
        return False
    text = _get(item, "content_text") or _get(item, "content_html") or ""
    return bool(str(text).strip())


def missing_image_status(item: Any) -> str:
    """Status to store when there is no publishable lead image.

    A finished extraction with no photo is terminal (``no_image``). A failed
    scrape, or an explicit mirror failure, stays ``pending_image`` so it can
    be retried inside the intake window.
    """
    status = _get(item, "extraction_status") or "failed"
    reason = _get(item, "skip_reason") or ""
    if status == PENDING_IMAGE_STATUS:
        return PENDING_IMAGE_STATUS
    if status == "failed" or str(reason).startswith("mirror_failed"):
        return PENDING_IMAGE_STATUS
    return NO_IMAGE_STATUS


def lead_mirror_failed(mirror: Any, item: Any) -> bool:
    """True when the lead still points at a host the mirror is required to copy."""
    if mirror is None or not getattr(mirror, "enabled", False):
        return False
    lead = publishable_lead(item)
    if not lead:
        return False
    wanted = getattr(mirror, "_wanted", None)
    return bool(wanted and wanted(lead))
