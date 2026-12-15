"""``type: json_timeline`` sources (od.npu.gov.ua public /api/timeline list)."""
from newsfeed.json_timeline import parse_timeline

PAYLOAD = {
    "data": {
        "10.12.2026": [
            {"time": "17:50", "date_from": "2026-12-10 17:50:00", "title": "Поліцейські  затримали\nіноземця",
             "url": "https://od.npu.gov.ua/news/a", "source": "posts"},
            {"time": "10:00", "date_from": "", "title": "Без дати", "url": "https://od.npu.gov.ua/news/b", "source": "posts"},
            {"time": "09:00", "date_from": "2026-12-10 09:00:00", "title": "Подія", "url": "https://od.npu.gov.ua/events/c",
             "source": "events"},
        ]
    }
}
FEED = {"id": "web-gunp-odesa", "url": "https://od.npu.gov.ua/api/timeline",
        "name": "Сайт ГУНП в Одеській області", "category": "Одещина"}


def test_parse_timeline_items():
    items = parse_timeline(PAYLOAD, FEED)
    assert len(items) == 1
    it = items[0]
    assert it["source_url"] == "https://od.npu.gov.ua/news/a"
    assert it["title"] == "Поліцейські затримали іноземця"
    assert it["published_at"] == "2026-12-10T17:50:00+02:00"
    assert it["publisher"] == "Сайт ГУНП в Одеській області"
    assert it["feed_id"] == "web-gunp-odesa"


def test_odesa_primary_has_gunp_website_source(monkeypatch):
    from newsfeed.config import load_config

    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/odesa-primary/config.yaml")
    cfg = load_config()
    src = [f for f in cfg["feeds_enabled"] if f["id"] == "web-gunp-odesa"]
    assert len(src) == 1 and src[0]["type"] == "json_timeline"
    assert src[0]["url"] == "https://od.npu.gov.ua/api/timeline"
