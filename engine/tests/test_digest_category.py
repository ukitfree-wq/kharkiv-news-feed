"""Wave summaries and the daily chronicle carry <category>nf:digest</category>; other items do not."""
import xml.etree.ElementTree as ET

from newsfeed.attack_wave import _synthetic_row
from newsfeed.feed_write import render_feed
from datetime import datetime, timezone

SITE = "https://ukitfree-wq.github.io/kharkiv-news-feed"
NOW = datetime(2026, 12, 16, 18, 0, tzinfo=timezone.utc)


def _plain(link, title="Новина"):
    return {"title": title, "canonical_url": link, "publisher": "", "category": "",
            "extraction_status": "ok", "published_at": "2026-12-16T10:00:00+00:00",
            "content_html": "<p>Текст</p>", "content_text": "Текст", "lead_image": "",
            "images_json": "[]"}


def _cats(xml):
    root = ET.fromstring(xml)
    out = {}
    for it in root.iter("item"):
        out[it.findtext("guid")] = [c.text for c in it.findall("category")]
    return out


def test_digest_category_on_summaries_and_chronicles():
    summary = _synthetic_row("Підсумок атаки", f"{SITE}/wave/kharkiv-wave-20261216-1620-0481c2/summary",
                             NOW, "<p>Зведення</p>", "Зведення", "", "", "", 0, "high", "summary")
    summary2 = _synthetic_row("Підсумок атаки", f"{SITE}/wave/dnipro-wave-20261216-1826-1b39f2/summary-2",
                              NOW, "<p>Зведення</p>", "Зведення", "", "", "", 0, "high", "summary")
    chronicle = _synthetic_row("Обстріли Харківщини 16 грудня: хроніка дня", f"{SITE}/kharkiv-primary/chronicle/2026-12-16",
                               NOW, "<p>Хроніка</p>", "Хроніка", "", "", "", 0, "high", "chronicle")
    news = _plain("https://t.me/police_kh_region/61636")
    # A third-party link that happens to contain /summary is not a digest.
    other = _plain("https://example.com/wave/x/summary")
    xml = render_feed({"title": "t", "link": "l", "description": "d", "language": "uk"},
                      [summary, summary2, chronicle, news, other], with_priority=True)
    cats = _cats(xml)
    for row in (summary, summary2, chronicle):
        assert "nf:digest" in cats[row["canonical_url"]], row["canonical_url"]
    assert "nf:digest" not in cats[news["canonical_url"]]
    assert "nf:digest" not in cats[other["canonical_url"]]
    # priority markup unchanged
    assert xml.count("<nf:priority>") == 5


def test_digest_category_by_link_without_synthetic_flag():
    row = _plain(f"{SITE}/odesa-primary/chronicle/2026-12-16", "Обстріли Одещини 16 грудня: хроніка дня")
    xml = render_feed({"title": "t", "link": "l", "description": "d"}, [row])
    assert "<category>nf:digest</category>" in xml
