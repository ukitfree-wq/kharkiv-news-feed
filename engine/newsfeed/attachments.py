"""Drop stories whose substance is in attached files.

Some publishers (city councils such as bdmr.gov.ua) post "news" that is one
sentence plus links to .xls / .pdf / .docx files or an embedded document
viewer: budget spending tables, execution reports, tender documents. An
importer that rewrites the text and strips links publishes an empty-looking
post, so such items are kept out of the feed.

The extractor records, for the article body as selected on the page (before
link stripping and the trafilatura fallback), the document links found and how
much text the body has *besides* those link labels. ``attachment_only_reason``
decides from that record; it never fires without at least one document link,
and a normal long story that merely links one PDF is kept.

Status ``attachment_only`` is terminal: the row is stored (so the URL is not
scraped again), is left out of the feed and out of every dedup reference set,
so a fuller report of the same event from another publisher can still win.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from bs4 import NavigableString, Tag

ATTACHMENT_ONLY_STATUS = "attachment_only"

_DOC_EXT = re.compile(
    r"\.(?:pdf|docx?|docm|xlsx?|xlsm|xlsb|rtf|odt|ods|odp|pptx?|csv|zip|rar|7z|p7s)$",
    re.I,
)
_VIEWER = re.compile(
    r"(?:docs\.google\.com/(?:document|spreadsheets|presentation|viewer|gview|file|forms/d/e/[^/]+/viewanalytics)"
    r"|drive\.google\.com/(?:file|open|drive/folders|uc\b)"
    r"|view\.officeapps\.live\.com|onedrive\.live\.com|1drv\.ms/[bwxu]/"
    r"|(?:www\.)?scribd\.com/(?:document|doc)/|issuu\.com/[^/]+/docs/)",
    re.I,
)

# Topics that are a document by nature: spending / budget / execution reports,
# procurement and session papers, published lists and decisions.
_DOC_TOPIC = re.compile(
    r"(?:фактичн\w*\s+видатк|видатк\w*\s+по\s+заклад|звіт\w*\s+про\s+виконання|кошторис|"
    r"паспорт\w*\s+бюджетн|бюджетн\w*\s+запит|розподіл\w*\s+видатк|"
    r"\bдодат(?:ок|ки|ку|ках|ком)\b|\bдода[ює]ться\b|\bдодаються\b|у\s+вкладенн|"
    r"\bоприлюднення\b|оприлюднюємо|тендерн\w*\s+документац|\bпроє?кт\w*\s+рішен|"
    r"рішення\s+сесії|рішення\s+виконавчого\s+комітету|розпорядження\s+(?:міського|сільського|селищного)\s+голови|"
    r"\bперелік\w*\s+(?:об['’]єкт|земельн|майн|питань|документ|набувач|отримувач)|\bреєстр\w*\s+(?:рішень|договор|набувач)|\bпротокол\w*\s+(?:засідання|громадськ)|\bграфік\w*\s+(?:прийому|засідань)|"
    r"фінансов\w*\s+звітн|звіт\w*\s+(?:про|щодо)\s+(?:використання|надходження|результати)|"
    r"детальн\w*\s+план\w*\s+територ|\bДПТ\b|генеральн\w*\s+план|містобудівн\w*\s+документац|"
    r"оголошення\s+про\s+(?:проведення\s+)?(?:конкурс|аукціон|тендер)|"
    r"фактические\s+расходы|отчет\s+об\s+исполнении|смета|приложени[ея])",
    re.I,
)

# Thresholds on the body text that is not a document link label (characters,
# whitespace collapsed). Any document link and less text than SHORT: drop.
# A document-type topic (title or text) with less than TOPIC: drop.
# Three or more document links and less than MANY: drop.
SHORT_TEXT = 400
TOPIC_TEXT = 900
MANY_DOCS = 3
MANY_TEXT = 1200


def _norm_href(href: str, base: str) -> str:
    href = (href or "").strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return ""
    try:
        return urljoin(base, href) if base else href
    except ValueError:
        return href


def is_document_url(url: str) -> bool:
    if not url:
        return False
    if _VIEWER.search(url):
        return True
    try:
        path = unquote(urlparse(url).path or "")
    except ValueError:
        path = url
    return bool(_DOC_EXT.search(path.rstrip("/")))


def _ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def scan_attachments(root: Tag | None, page_url: str = "") -> dict[str, Any]:
    """Document links in an article body and the length of the remaining text."""
    if root is None:
        return {"docs": [], "text_len": 0}
    docs: list[str] = []
    doc_anchors: list[Tag] = []
    for a in root.find_all("a"):
        href = _norm_href(a.get("href") if isinstance(a.get("href"), str) else "", page_url)
        if href and is_document_url(href):
            doc_anchors.append(a)
            if href not in docs:
                docs.append(href)
    for tag in root.find_all(["iframe", "embed", "object"]):
        raw = tag.get("src") or tag.get("data-src") or tag.get("data") or ""
        src = _norm_href(raw if isinstance(raw, str) else "", page_url)
        if src and is_document_url(src) and src not in docs:
            docs.append(src)
    anchor_ids = {id(a) for a in doc_anchors}
    parts: list[str] = []
    for node in root.descendants:
        if not isinstance(node, NavigableString) or type(node) is not NavigableString:
            continue  # comments, CDATA, doctype
        parent = node.parent
        skip = False
        while parent is not None and parent is not root.parent:
            if id(parent) in anchor_ids or (parent.name or "") in {"script", "style", "noscript"}:
                skip = True
                break
            if parent is root:
                break
            parent = parent.parent
        if not skip:
            parts.append(str(node))
    text = _ws(" ".join(parts))
    return {"docs": docs, "text_len": len(text), "text_sample": text[:300]}


def _attachments_of(item: Any) -> dict | None:
    if isinstance(item, dict):
        att = item.get("attachments")
        raw = item.get("attachments_json")
    else:
        att = None
        try:
            raw = item["attachments_json"] if "attachments_json" in item.keys() else None
        except Exception:
            raw = None
    if isinstance(att, dict):
        return att
    if isinstance(raw, str) and raw:
        try:
            val = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return None
        return val if isinstance(val, dict) else None
    return None


def _get(item: Any, key: str) -> str:
    try:
        val = item.get(key) if isinstance(item, dict) else item[key]
    except Exception:
        return ""
    return val if isinstance(val, str) else ""


def attachment_only_reason(item: Any) -> str:
    """Reason string when the story is essentially its attached files, else ''."""
    att = _attachments_of(item)
    if not att:
        return ""
    docs = att.get("docs") or []
    if not docs:
        return ""
    n = len(docs)
    text_len = att.get("text_len")
    if not isinstance(text_len, int):
        text_len = len(_ws(_get(item, "content_text")))
    if text_len < SHORT_TEXT:
        return f"attachment_only:short;docs={n};text={text_len}"
    topic_src = " ".join((_get(item, "title"), att.get("text_sample") or "", _get(item, "content_text")[:600]))
    m = _DOC_TOPIC.search(topic_src)
    if m and text_len < TOPIC_TEXT:
        return f"attachment_only:topic={m.group(0).lower()[:30]};docs={n};text={text_len}"
    if n >= MANY_DOCS and text_len < MANY_TEXT:
        return f"attachment_only:many;docs={n};text={text_len}"
    return ""
