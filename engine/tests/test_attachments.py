"""Attachment-only stories (city-council file dumps) stay out of the feed and out of dedup."""
import json

from bs4 import BeautifulSoup

from newsfeed.attachments import (
    ATTACHMENT_ONLY_STATUS,
    attachment_only_reason,
    is_document_url,
    scan_attachments,
)
from newsfeed.store import (
    connect,
    feed_candidates,
    insert_article,
    mark_attachment_scan,
    recent_for_dedup,
    seen_source_urls,
    semantic_reference,
    unscanned_attachment_rows,
)

BDMR = """
<div class="news-block">
 <img src="https://storage.googleapis.com/svoi-upload/438/x.jpg" alt="x.jpg"/>
 <div class="inner-content">
  <p>Інформація щодо проведених фактичних видатків по закладах освіти, підпорядкованих Управлінню освіти міської ради, за січень-жовтень 2026 року.</p>
  <p><a href="https://toolkit.in.ua/files/438/upload/%D0%A4%D0%B0%D0%BA%D1%82%20(1).xls">Видатки ЗЗСО</a></p>
  <p><a href="https://toolkit.in.ua/files/438/upload/%D0%A4%D0%B0%D0%BA%D1%82.(2).xls">Видатки ЗПО, ЗДО</a></p>
  <p><a href="/files/438/spec.XLSX?v=3">Спецрахунок ЗЗСО</a></p>
  <p><a href="https://toolkit.in.ua/files/438/spec2.pdf#page=1">Спецрахунок ЗПО, ЗДО</a></p>
 </div>
</div>
"""

LONG_PARA = (
    "У Харкові вранці рятувальники ліквідували пожежу на складі, постраждалих немає. "
    "На місці працювали дванадцять одиниць техніки, а площа загоряння сягала трьохсот квадратних метрів. "
)


def _body(html: str):
    return BeautifulSoup(html, "lxml").body


def _item(title: str, html: str, url: str = "https://bdmr.gov.ua/news/1"):
    body = _body(html)
    return {"title": title, "content_text": body.get_text("\n", strip=True), "attachments": scan_attachments(body, url)}


def test_document_urls():
    assert is_document_url("https://x.ua/files/%D0%A4%D0%B0%D0%BA%D1%82%20(1).xls")
    assert is_document_url("https://x.ua/a/report.PDF?download=1")
    assert is_document_url("https://x.ua/a/b.docx#p")
    assert is_document_url("https://docs.google.com/spreadsheets/d/abc/edit")
    assert is_document_url("https://drive.google.com/file/d/abc/view")
    assert not is_document_url("https://x.ua/news/pdf-reader-review")
    assert not is_document_url("https://t.me/channel/123")
    assert not is_document_url("https://x.ua/img/photo.jpg")


def test_scan_counts_docs_and_text_without_link_labels():
    scan = scan_attachments(_body(BDMR), "https://toolkit.in.ua/")
    assert len(scan["docs"]) == 4
    assert "https://toolkit.in.ua/files/438/spec.XLSX?v=3" in scan["docs"]
    assert "Видатки ЗЗСО" not in scan["text_sample"]
    assert scan["text_len"] < 200


def test_bdmr_spending_tables_are_attachment_only():
    reason = attachment_only_reason(_item("Фактичні видатки по закладах освіти Білгорода-Дністровського", BDMR))
    assert reason.startswith("attachment_only:short")


def test_viewer_iframe_counts_as_attachment():
    html = '<div><p>Звіт про виконання бюджету громади за 9 місяців.</p>' \
           '<iframe src="https://docs.google.com/viewer?url=https://x.ua/r.pdf&embedded=true"></iframe></div>'
    assert attachment_only_reason(_item("Звіт про виконання бюджету", html))


def test_long_news_with_one_pdf_is_kept():
    html = "<div>" + "".join(f"<p>{LONG_PARA}</p>" for _ in range(6)) + \
           '<p>Повний текст рішення: <a href="https://x.ua/r.pdf">завантажити</a></p></div>'
    assert attachment_only_reason(_item("У Харкові горів склад", html)) == ""


def test_topic_with_medium_text_and_file_is_dropped():
    text = "Оприлюднюємо проєкт рішення сесії міської ради щодо бюджету громади на 2027 рік. " * 6
    html = f'<div><p>{text}</p><p><a href="https://x.ua/proekt.docx">Проєкт рішення</a></p></div>'
    assert 400 <= len(text) < 900
    assert "topic=" in attachment_only_reason(_item("Проєкт бюджету на 2027 рік", html))


def test_medium_story_with_single_pdf_and_no_topic_is_kept():
    text = LONG_PARA * 4
    html = f'<div><p>{text}</p><p><a href="https://x.ua/photo-report.pdf">Фото</a></p></div>'
    assert 400 <= len(text) < 900
    assert attachment_only_reason(_item("У Харкові горів склад", html)) == ""


def test_no_docs_no_reason_and_unscanned_rows_are_kept():
    assert attachment_only_reason(_item("Коротка новина", "<div><p>Коротко.</p></div>")) == ""
    assert attachment_only_reason({"title": "x", "content_text": "y"}) == ""
    assert attachment_only_reason({"title": "x", "attachments_json": None}) == ""
    assert attachment_only_reason({"title": "x", "attachments_json": "not json"}) == ""


def _row(i: int, status: str, att=None, **kw):
    row = {
        "source_url": f"https://bdmr.gov.ua/news/{i}",
        "canonical_url": f"https://bdmr.gov.ua/news/{i}",
        "url_hash": f"h{i}",
        "guid": f"g{i}",
        "title": f"Новина {i}",
        "title_norm": f"новина {i}",
        "published_at": kw.pop("published_at", "2099-01-01 00:00:00"),
        "fetched_at": "2099-01-01 00:00:00",
        "extraction_status": status,
        "lead_image": "https://cdn.example/a.jpg",
        "images_json": '["https://cdn.example/a.jpg"]',
        "content_text": "т" * 300,
        "content_len": 300,
        "content_html": "<p>x</p>",
        "attachments_json": json.dumps(att) if att is not None else None,
    }
    row.update(kw)
    return row


def test_attachment_only_rows_are_seen_but_never_feed_or_dedup(tmp_path):
    conn = connect(tmp_path / "s.db")
    insert_article(conn, _row(1, ATTACHMENT_ONLY_STATUS, {"docs": ["https://x.ua/a.xls"], "text_len": 50}))
    insert_article(conn, _row(2, "ok", {"docs": [], "text_len": 300}))
    conn.commit()
    ids = {r["id"] for r in feed_candidates(conn, 36500, 30, True)}
    assert len(ids) == 1
    assert {r["extraction_status"] for r in recent_for_dedup(conn, 36500)} == {"ok"}
    ref, _ = semantic_reference(conn, lookback_hours=24 * 36500, idf_days=36500)
    assert all(r["title"] != "Новина 1" for r in ref)
    # terminal: the URL is not scraped again
    assert "https://bdmr.gov.ua/news/1" in seen_source_urls(conn, ["https://bdmr.gov.ua/news/1"])


def test_legacy_rows_are_scanned_once_and_purged(tmp_path):
    conn = connect(tmp_path / "s.db")
    a = insert_article(conn, _row(1, "ok"))
    b = insert_article(conn, _row(2, "ok"))
    conn.commit()
    assert {r["id"] for r in unscanned_attachment_rows(conn, [a, b])} == {a, b}
    mark_attachment_scan(conn, a, json.dumps({"docs": ["https://x.ua/a.xls"], "text_len": 40}), "attachment_only:short")
    mark_attachment_scan(conn, b, json.dumps({"docs": [], "text_len": 900}), "")
    conn.commit()
    assert unscanned_attachment_rows(conn, [a, b]) == []
    statuses = dict(conn.execute("SELECT id, extraction_status FROM articles").fetchall())
    assert statuses == {a: ATTACHMENT_ONLY_STATUS, b: "ok"}
    assert [r["id"] for r in feed_candidates(conn, 36500, 30, True)] == [b]


def test_persist_fields_stores_scan_json():
    from newsfeed.main import _persist_fields

    scan = {"docs": ["https://x.ua/a.pdf"], "text_len": 10, "text_sample": "x"}
    assert json.loads(_persist_fields({"title": "t", "attachments": scan}, "2026-01-01 00:00:00")["attachments_json"]) == scan
    assert _persist_fields({"title": "t"}, "2026-01-01 00:00:00")["attachments_json"] is None
