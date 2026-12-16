from pathlib import Path

import requests

from newsfeed.image_mirror import ImageMirror


class _Resp:
    def __init__(self, status, ctype, data=b"img"):
        self.status_code = status
        self.headers = {"Content-Type": ctype}
        self._data = data

    def iter_content(self, n):
        yield self._data


def _mirror(tmp_path: Path, replies):
    m = ImageMirror(
        {"hosts": ["cdn4.suspilne.media", "od-news.com"], "public_dir": "pub", "base_url": "https://x.github.io/f/img/"},
        tmp_path, tmp_path / "stage", "UA",
    )
    calls = []

    def get(url, headers=None, timeout=None, stream=None):
        calls.append((url, headers))
        return replies[url]

    m.session.get = get
    return m, calls


def test_rewrites_only_listed_hosts(tmp_path):
    a = "https://cdn4.suspilne.media/images/resize/1040x1.78/abc.jpg"
    m, calls = _mirror(tmp_path, {a: _Resp(200, "image/jpeg", b"JPEG")})
    item = {
        "canonical_url": "https://suspilne.media/odesa/1-x/",
        "content_html": f'<img src="{a}" srcset="{a} 1x" alt="A"/><p>t</p><img src="https://grad.ua/i.jpg"/>',
        "lead_image": a,
        "images": [a, "https://grad.ua/i.jpg"],
    }
    m.apply(item)
    new = item["lead_image"]
    assert new.startswith("https://x.github.io/f/img/") and new.endswith(".jpg")
    assert f'<img alt="A" src="{new}"/>' in item["content_html"] or f'<img src="{new}" alt="A"/>' in item["content_html"]
    assert "https://grad.ua/i.jpg" in item["content_html"]
    assert item["images"] == [new, "https://grad.ua/i.jpg"]
    assert len(calls) == 1 and calls[0][1] == {"Referer": "https://suspilne.media/odesa/1-x/"}
    assert (tmp_path / "stage" / new.rsplit("/", 1)[1]).read_bytes() == b"JPEG"


def test_failed_download_keeps_lead_but_drops_body(tmp_path):
    a = "https://od-news.com/wp-content/uploads/2026/11/a.jpeg"
    m, _ = _mirror(tmp_path, {a: _Resp(403, "text/html")})
    item = {"canonical_url": "https://od-news.com/x/", "content_html": f'<p><img src="{a}"/></p><p>text</p>', "lead_image": a, "images": [a]}
    m.apply(item)
    # Lead stays so require_image can hold the item for a later retry.
    assert item["lead_image"] == a
    # Body copy is dropped so a WordPress importer is not left hanging on it.
    assert a not in item["content_html"]
    assert item["images"] == []
    assert "text" in item["content_html"]


def test_finalize_keeps_only_referenced_and_reuses_published(tmp_path):
    a = "https://cdn4.suspilne.media/images/a.jpg"
    m, calls = _mirror(tmp_path, {})
    stem = m._name_stem(a)
    (tmp_path / "pub").mkdir()
    (tmp_path / "pub" / f"{stem}.jpg").write_bytes(b"OLD")
    (tmp_path / "pub" / ("f" * 20 + ".jpg")).write_bytes(b"GONE")
    url = m.mirror_url(a)
    assert calls == [] and url.endswith(f"{stem}.jpg")
    m.finalize([{"content_html": f'<img src="{url}"/>', "lead_image": url, "images_json": "[]"}])
    assert sorted(p.name for p in (tmp_path / "stage").iterdir()) == [f"{stem}.jpg"]
    assert (tmp_path / "stage" / f"{stem}.jpg").read_bytes() == b"OLD"


def test_objectiv_lead_and_body_images_are_copied(tmp_path):
    lead = "https://www.objectiv.tv/wp-content/uploads/2026/11/lead.webp"
    body = "https://www.objectiv.tv/wp-content/uploads/2026/11/inside.jpg"
    apex = "https://objectiv.tv/wp-content/uploads/2026/11/apex.jpg"
    m, calls = _mirror(
        tmp_path,
        {
            lead: _Resp(200, "image/webp", b"WEBP"),
            body: _Resp(200, "image/jpeg", b"JPEG"),
            apex: _Resp(200, "image/jpeg", b"APEX"),
        },
    )
    m.hosts = {"objectiv.tv", "www.objectiv.tv"}
    item = {
        "canonical_url": "https://www.objectiv.tv/uk/story/",
        "content_html": f'<img src="{lead}" alt="Lead"/><p>text</p><img src="{body}" alt="Inside"/>',
        "lead_image": lead,
        "images": [lead, body, apex],
    }
    m.apply(item)
    new_lead = item["lead_image"]
    assert new_lead.startswith("https://x.github.io/f/img/") and new_lead.endswith(".webp")
    assert f'src="{new_lead}"' in item["content_html"]
    assert "www.objectiv.tv/wp-content" not in item["content_html"]
    assert all(u.startswith("https://x.github.io/f/img/") for u in item["images"])
    # first body <img> is the copied lead
    from bs4 import BeautifulSoup
    first = BeautifulSoup(item["content_html"], "lxml").find("img")
    assert first is not None and first.get("src") == new_lead
    assert {u for u, _ in calls} == {lead, body, apex}


def test_kharkiv_config_lists_objectiv_odesa_does_not():
    from newsfeed.config import ROOT, load_config
    kh = load_config(ROOT / "config.yaml")
    hosts = [h.lower() for h in (kh.get("image_mirror") or {}).get("hosts") or []]
    assert "objectiv.tv" in hosts and "www.objectiv.tv" in hosts
    odesa = load_config(ROOT / "regions" / "odesa" / "config.yaml")
    oh = [h.lower() for h in (odesa.get("image_mirror") or {}).get("hosts") or []]
    assert "objectiv.tv" not in oh and "www.objectiv.tv" not in oh


def test_retries_on_403_then_succeeds(tmp_path):
    a = "https://cdn4.suspilne.media/images/resize/1040x0.1/lead.jpg"
    replies = [_Resp(403, "text/html"), _Resp(403, "text/html"), _Resp(200, "image/jpeg", b"JPEG")]
    m, calls = _mirror(tmp_path, {})
    m.hosts = {"cdn4.suspilne.media", "suspilne.media"}
    m.max_attempts = 4
    m.backoff_seconds = 0.01
    m.request_gap_seconds = 0
    slept = []
    m._sleep = slept.append

    def get(url, headers=None, timeout=None, stream=None):
        calls.append((url, headers, len(replies)))
        return replies.pop(0)

    m.session.get = get
    item = {
        "canonical_url": "https://suspilne.media/kharkiv/1/",
        "content_html": f'<p><img src="{a}" alt="Lead"/></p>',
        "lead_image": a,
        "images": [a],
    }
    m.apply(item)
    new = item["lead_image"]
    assert new.startswith("https://x.github.io/f/img/") and new.endswith(".jpg")
    assert a not in item["content_html"]
    assert item["images"] == [new]
    assert len(calls) == 3
    assert slept  # backoff between failed attempts


def test_retries_exhausted_keeps_lead_drops_body(tmp_path):
    a = "https://cdn4.suspilne.media/images/resize/1040x0.1/x.jpg"
    m, _ = _mirror(tmp_path, {a: _Resp(403, "text/html")})
    m.max_attempts = 3
    m.backoff_seconds = 0.01
    m.request_gap_seconds = 0
    m._sleep = lambda s: None
    # session.get always returns the same 403
    item = {"canonical_url": "https://suspilne.media/x/", "content_html": f'<p><img src="{a}"/></p>', "lead_image": a, "images": [a]}
    m.apply(item)
    assert item["lead_image"] == a
    assert a not in item["content_html"]
    assert item["images"] == []
    assert m.failed >= 1


def test_backfill_rewrites_existing_item_without_touching_link(tmp_path):
    a = "https://www.objectiv.tv/wp-content/uploads/2026/11/a.jpg"
    m, _ = _mirror(tmp_path, {a: _Resp(200, "image/jpeg", b"OBJ")})
    m.hosts = {"objectiv.tv", "www.objectiv.tv"}
    m.request_gap_seconds = 0
    row = {
        "id": 42,
        "guid": "https://www.objectiv.tv/uk/story/",
        "canonical_url": "https://www.objectiv.tv/uk/story/",
        "source_url": "https://www.objectiv.tv/uk/story/",
        "content_html": f'<p><img src="{a}" alt="A"/></p>',
        "lead_image": a,
        "images_json": f'["{a}"]',
    }
    result = m.backfill([row])
    assert result["items"] == 1 and result["urls"] == 1
    assert row["guid"] == "https://www.objectiv.tv/uk/story/"
    assert row["canonical_url"] == "https://www.objectiv.tv/uk/story/"
    assert row["_mirror_backfilled"] is True
    assert row["lead_image"].startswith("https://x.github.io/f/img/")
    assert a not in row["content_html"]
    assert "objectiv.tv/wp-content" not in row["lead_image"]


def test_both_regions_list_suspilne_image_hosts():
    from newsfeed.config import ROOT, load_config
    kh = load_config(ROOT / "config.yaml")
    od = load_config(ROOT / "regions" / "odesa" / "config.yaml")
    for cfg, name in ((kh, "kharkiv"), (od, "odesa")):
        hosts = [h.lower() for h in (cfg.get("image_mirror") or {}).get("hosts") or []]
        assert "cdn4.suspilne.media" in hosts, name
        assert "suspilne.media" in hosts, name
    kh_hosts = [h.lower() for h in kh["image_mirror"]["hosts"]]
    assert "objectiv.tv" in kh_hosts
    od_hosts = [h.lower() for h in od["image_mirror"]["hosts"]]
    assert "objectiv.tv" not in od_hosts and "www.objectiv.tv" not in od_hosts


def test_dnipro_and_lviv_mirror_ukrinform_photos():
    from newsfeed.config import ROOT, load_config
    dnipro = load_config(ROOT / "regions" / "dnipro" / "config.yaml")
    dh = [h.lower() for h in (dnipro.get("image_mirror") or {}).get("hosts") or []]
    assert "static.ukrinform.com" in dh
    lviv = load_config(ROOT / "regions" / "lviv" / "config.yaml")
    lh = [h.lower() for h in (lviv.get("image_mirror") or {}).get("hosts") or []]
    assert "static.ukrinform.com" in lh
    # Kharkiv / Odesa do not carry the Ukrinform source.
    kh = load_config(ROOT / "config.yaml")
    oh = load_config(ROOT / "regions" / "odesa" / "config.yaml")
    for cfg in (kh, oh):
        hosts = [h.lower() for h in (cfg.get("image_mirror") or {}).get("hosts") or []]
        assert "static.ukrinform.com" not in hosts


def test_failed_adm_body_dropped_other_lead_kept(tmp_path):
    lead = "https://dnipro.tv/wp-content/uploads/2026/12/lead.jpg"
    body = "https://adm.dp.gov.ua/storage/app/media/releases/2026/December/02.12.2026/15.30/7-9.jpg"
    m, _ = _mirror(tmp_path, {body: _Resp(403, "text/html")})
    m.hosts = {"adm.dp.gov.ua"}
    m.request_gap_seconds = 0
    item = {
        "canonical_url": "https://dnipro.tv/news-dnipro/karpatska-zmina/",
        "content_html": (
            f'<p><img src="{lead}" alt="Lead"/></p>'
            f'<p><img src="{body}" alt="OVA"/></p>'
            f'<p>Сто дітей повернулися.</p>'
        ),
        "lead_image": lead,
        "images": [lead, body],
    }
    m.apply(item)
    assert item["lead_image"] == lead
    assert lead in item["content_html"]
    assert body not in item["content_html"]
    assert "adm.dp.gov.ua" not in item["content_html"]
    assert item["images"] == [lead]
    assert "Сто дітей повернулися." in item["content_html"]


def test_ssl_error_is_not_retried_and_body_is_dropped(tmp_path):
    body = "https://adm.dp.gov.ua/storage/app/media/x.jpg"
    m, calls = _mirror(tmp_path, {})
    m.hosts = {"adm.dp.gov.ua"}
    m.max_attempts = 4
    m.backoff_seconds = 0.01
    m.request_gap_seconds = 0
    slept = []
    m._sleep = slept.append

    def get(url, headers=None, timeout=None, stream=None):
        calls.append(url)
        raise requests.exceptions.SSLError("unexpected eof while reading")

    m.session.get = get
    item = {
        "canonical_url": "https://dnipro.tv/news/x",
        "content_html": f'<p><img src="{body}"/></p><p>ok</p>',
        "lead_image": "https://dnipro.tv/wp-content/uploads/lead.jpg",
        "images": ["https://dnipro.tv/wp-content/uploads/lead.jpg", body],
    }
    m.apply(item)
    assert calls == [body]
    assert body not in item["content_html"]
    assert item["lead_image"].startswith("https://dnipro.tv/")
    assert body not in item["images"]
    # no backoff sleeps: the SSL failure is not retried
    assert slept == [] or all(s == 0 for s in slept)


def test_backfill_drops_unreachable_adm_body_images(tmp_path):
    lead = "https://dnipro.tv/wp-content/uploads/2026/12/lead.jpg"
    body = "https://adm.dp.gov.ua/storage/app/media/releases/2026/December/02.12.2026/15.30/1-11.jpg"
    m, _ = _mirror(tmp_path, {body: _Resp(504, "text/html")})
    m.hosts = {"adm.dp.gov.ua"}
    m.max_attempts = 2
    m.backoff_seconds = 0
    m.request_gap_seconds = 0
    m._sleep = lambda s: None
    row = {
        "id": 7,
        "guid": "https://dnipro.tv/news-dnipro/karpatska-zmina/",
        "canonical_url": "https://dnipro.tv/news-dnipro/karpatska-zmina/",
        "source_url": "https://dnipro.tv/news-dnipro/karpatska-zmina/",
        "content_html": f'<p><img src="{lead}"/></p><p><img src="{body}"/></p>',
        "lead_image": lead,
        "images_json": f'["{lead}", "{body}"]',
    }
    result = m.backfill([row])
    assert result["items"] == 1
    assert row["guid"] == "https://dnipro.tv/news-dnipro/karpatska-zmina/"
    assert row["lead_image"] == lead
    assert body not in row["content_html"]
    assert "adm.dp.gov.ua" not in row["content_html"]
    assert body not in row["images"]
    assert lead in row["images"]


def test_per_item_cap_drops_extra_mirrored_body_images(tmp_path):
    a = "https://adm.dp.gov.ua/storage/a.jpg"
    b = "https://adm.dp.gov.ua/storage/b.jpg"
    m, calls = _mirror(tmp_path, {a: _Resp(200, "image/jpeg", b"AAAA"), b: _Resp(200, "image/jpeg", b"BBBB")})
    m.hosts = {"adm.dp.gov.ua"}
    m.max_per_item = 1
    m.request_gap_seconds = 0
    item = {
        "canonical_url": "https://dnipro.tv/news/x",
        "content_html": f'<img src="{a}" alt="A"/><img src="{b}" alt="B"/>',
        "lead_image": "https://dnipro.tv/wp-content/uploads/lead.jpg",
        "images": [a, b],
    }
    m.apply(item)
    assert a not in item["content_html"]
    assert b not in item["content_html"]
    assert item["lead_image"].startswith("https://dnipro.tv/")
    # Only the first body image is copied; the rest are dropped, not left original.
    assert len([u for u in item["images"] if "github.io" in u]) == 1
    assert all("adm.dp.gov.ua" not in u for u in item["images"])
    assert len(calls) == 1


def test_dnipro_mirrors_adm_dp_gov_ua_other_regions_do_not():
    from newsfeed.config import ROOT, load_config
    dnipro = load_config(ROOT / "regions" / "dnipro" / "config.yaml")
    dh = [h.lower() for h in (dnipro.get("image_mirror") or {}).get("hosts") or []]
    assert "adm.dp.gov.ua" in dh
    for rel in ("config.yaml", "regions/odesa/config.yaml", "regions/lviv/config.yaml"):
        cfg = load_config(ROOT / rel)
        hosts = [h.lower() for h in (cfg.get("image_mirror") or {}).get("hosts") or []]
        assert "adm.dp.gov.ua" not in hosts, rel



def _feed_item(link, imgs):
    body = "".join(f'<p><img alt="" src="{u}"/></p>' for u in imgs) + "<p>text</p>"
    lines = ["<item>", f"<link>{link}</link>", "<category>extraction:ok</category>"]
    if not imgs:
        lines.append("<category>без фото</category>")
    lines += [f"<description><![CDATA[{body}]]></description>", f"<content:encoded><![CDATA[{body}]]></content:encoded>"]
    if imgs:
        lines += [f'<enclosure url="{imgs[0]}" type="image/jpeg" length="0"/>', f'<media:thumbnail url="{imgs[0]}"/>']
    lines += [f'<media:content url="{u}" medium="image" type="image/jpeg"/>' for u in imgs]
    lines.append("</item>")
    return "\n".join(lines)


def test_held_item_images_are_kept_for_later_release(tmp_path):
    """An image mirrored for an item held back this run must stay staged so it is committed."""
    a = "https://cdn4.suspilne.media/images/held.jpg"
    m, _ = _mirror(tmp_path, {a: _Resp(200, "image/jpeg", b"HELD")})
    item = {"canonical_url": "https://t.me/x/1", "content_html": f'<p><img src="{a}"/></p>', "lead_image": a, "images": [a]}
    m.apply(item)
    held_name = item["lead_image"].rsplit("/", 1)[1]
    # the item is held by the daily cap: the output feed does not reference it
    m.finalize([{"content_html": "<p>other</p>", "lead_image": "", "images_json": "[]"}])
    assert (tmp_path / "stage" / held_name).read_bytes() == b"HELD"


def test_finalize_drops_dead_mirrored_links_from_written_feed(tmp_path):
    base = "https://x.github.io/f/img/"
    dead = base + "a" * 20 + ".jpg"
    dead2 = base + "b" * 20 + ".jpg"
    live = base + "c" * 20 + ".jpg"
    m, _ = _mirror(tmp_path, {})
    (tmp_path / "pub").mkdir()
    (tmp_path / "pub" / ("c" * 20 + ".jpg")).write_bytes(b"LIVE")
    feed = tmp_path / "feed.xml"
    feed.write_text(
        "<rss><channel>\n" + _feed_item("https://t.me/od_patrolpolice/21407", [dead]) + "\n"
        + _feed_item("https://t.me/x/2", [dead2, live]) + "\n"
        + _feed_item("https://t.me/x/3", [live]) + "\n</channel></rss>\n",
        encoding="utf-8",
    )
    rows = [
        {"content_html": f'<img src="{dead}"/>', "lead_image": dead, "images_json": "[]"},
        {"content_html": f'<img src="{dead2}"/><img src="{live}"/>', "lead_image": dead2, "images_json": "[]"},
        {"content_html": f'<img src="{live}"/>', "lead_image": live, "images_json": "[]"},
    ]
    m.finalize(rows)
    out = feed.read_text(encoding="utf-8")
    assert dead not in out and dead2 not in out
    items = out.split("<item>")[1:]
    first = items[0]
    assert "<img" not in first and "<p></p>" not in first
    assert "<enclosure" not in first and "media:" not in first
    assert "<category>без фото</category>" in first
    second = items[1]
    assert live in second and f'<enclosure url="{live}"' in second and f'<media:thumbnail url="{live}"' in second
    assert "без фото" not in second
    assert items[2].count(live) == 5
    import xml.etree.ElementTree as ET
    ET.fromstring(out.replace("<rss>", '<rss xmlns:media="http://search.yahoo.com/mrss/" xmlns:content="http://purl.org/rss/1.0/modules/content/">'))
