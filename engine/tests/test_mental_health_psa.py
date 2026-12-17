"""National «Ти як?» mental-health PSA cards (17.12.2026): t.me/odesaoda/18299 leaked into the
Odesa primary feed (441 chars, above the channel's 400-char Telegram minimum)."""
from __future__ import annotations

import pytest

from newsfeed import generic_topics, primary_filter
from newsfeed.generic_topics import backfill_generic_topics, mental_health_psa_reason
from newsfeed.telegram import parse_page

PSA_TITLE = "Календар каже: ще працювати й працювати, а внутрішній стан вимагає мандаринів і марафон новорічних комедій"
PSA_FOOTER = ("ℹ Супровід розробки та впровадження Всеукраїнської програми ментального здоровʼя Ти як? – ініціативи "
              "першої леді Олена Зеленська - здійснює Координаційний центр КМУ / Mental Health UA за експертної "
              "підтримки ВООЗ World Health Organization (WHO).")
# t.me/odesaoda/18299
PSA_18299 = "\n".join([
    PSA_TITLE + ".",
    "Ти як? Кінець року вміє виснажувати, тому не відкладайте відпочинок та святкові радощі.",
    PSA_FOOTER,
])
# t.me/odesaoda/18290, as stored: the «Джерело:» line names the Odesa OVA channel.
PSA_18290 = ("Ти як? Кінець року вміє виснажувати, тому не відкладайте відпочинок та святкові радощі. " + PSA_FOOTER
             + " Джерело: Telegram-канал Одеської обласної військової адміністрації")
# Kharkiv district channels forwarded the same card without the campaign footer.
PSA_FORWARD = "\n".join([
    PSA_TITLE,
    "Ти як? Кінець року вміє виснажувати, тому не відкладай відпочинок та святкові радощі",
])
# t.me/od_mva/5577: a real local event held under the programme.
LOCAL_OD_MVA_TITLE = ("За підтримки Одеської міської військової адміністрації у партнерстві з ГО «Десяте квітня» та "
                      "УВКБ ООН у межах Всеукраїнської програми ментального здоров’я «Ти як?» проведено "
                      "навчально-практичний тренінг «Перша психологічна допомога».")
LOCAL_OD_MVA = "\n".join([
    LOCAL_OD_MVA_TITLE,
    "Захід об’єднав представників різних секторів охорони здоров’я, освіти, соціального захисту, правоохоронних органів.",
    "Учасники опрацювали міжнародні алгоритми надання першої психологічної допомоги, особливості реагування на "
    "гострі стресові реакції у дорослих і дітей.",
    "Супровід розробки та впровадження Всеукраїнської програми ментального здоровʼя Ти як? ініціативи Олена "
    "Зеленська здійснює Координаційний центр КМУ / Mental Health UA за експертної підтримки Всесвітня організація "
    "охорони здоров'я World Health Organization (WHO)",
])


def _use(monkeypatch, region):
    cfg = "config.yaml" if region == "kharkiv" else f"regions/{region}/config.yaml"
    monkeypatch.setenv("NEWSFEED_CONFIG", cfg)
    primary_filter._PLACES_CACHE.clear()
    generic_topics._PLACES.clear()


@pytest.fixture(autouse=True)
def _clear():
    yield
    primary_filter._PLACES_CACHE.clear()
    generic_topics._PLACES.clear()


@pytest.mark.parametrize("region", ["odesa-primary", "odesa", "kharkiv-primary", "kharkiv",
                                    "dnipro-primary", "dnipro"])
def test_odesaoda_18299_dropped(monkeypatch, region):
    _use(monkeypatch, region)
    assert mental_health_psa_reason(PSA_TITLE, PSA_18299) == "not_news:mental_health_psa"
    assert mental_health_psa_reason(PSA_TITLE, PSA_FORWARD) == "not_news:mental_health_psa"


def test_odesaoda_18290_source_line_is_not_local_signal(monkeypatch):
    _use(monkeypatch, "odesa-primary")
    assert mental_health_psa_reason(PSA_TITLE, PSA_18290) == "not_news:mental_health_psa"


def test_local_event_under_programme_kept(monkeypatch):
    for region in ("odesa-primary", "odesa"):
        _use(monkeypatch, region)
        assert mental_health_psa_reason(LOCAL_OD_MVA_TITLE, LOCAL_OD_MVA) == ""
    _use(monkeypatch, "kharkiv-primary")
    t = "У Харкові відкрили центр ментального здоров’я"
    text = (t + ". У міській лікарні № 17 відкрили центр ментального здоров’я, створений у межах "
            "Всеукраїнської програми ментального здоров’я «Ти як?». " + PSA_FOOTER)
    assert mental_health_psa_reason(t, text) == ""
    _use(monkeypatch, "dnipro")
    t = "У Кривому Розі для родин військових провели тренінг"
    text = t + ". " + PSA_FOOTER
    assert mental_health_psa_reason(t, text) == ""


def test_plain_mental_health_news_kept(monkeypatch):
    _use(monkeypatch, "dnipro")
    t = "У терцентрах Дніпра літні люди отримують соціальну допомогу та психологічну підтримку"
    text = t + ". У терцентрах дбають не лише про фізичне, а й про ментальне здоров’я підопічних."
    assert mental_health_psa_reason(t, text) == ""
    t2 = "Як підтримати себе наприкінці року"
    assert mental_health_psa_reason(t2, t2 + ". Поради психологів щодо відпочинку.") == ""


def test_lviv_and_world_exempt(monkeypatch):
    for region in ("lviv", "world"):
        _use(monkeypatch, region)
        assert mental_health_psa_reason(PSA_TITLE, PSA_18299) == ""


def _msg(pid, text, chan="odesaoda"):
    body = text.replace("\n", "<br/>")
    return (f'<div class="tgme_widget_message js-widget_message" data-post="{chan}/{pid}">'
            f'<div class="tgme_widget_message_bubble">'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">{body}</div>'
            f'<div class="tgme_widget_message_footer"><span class="tgme_widget_message_meta">'
            f'<a class="tgme_widget_message_date" href="https://t.me/{chan}/{pid}">'
            f'<time datetime="2026-12-17T08:06:18+00:00">10:06</time></a></span></div></div></div>')


def test_telegram_intake_odesa_primary(monkeypatch):
    _use(monkeypatch, "odesa-primary")
    feed = {"id": "tg-oda", "type": "telegram", "channel": "odesaoda", "url": "https://t.me/s/odesaoda",
            "name": "Telegram-канал Одеської обласної військової адміністрації"}
    page = "<html><body>" + _msg(18299, PSA_18299) + _msg(5577, LOCAL_OD_MVA, chan="od_mva") + "</body></html>"
    psa, local = parse_page(page, feed)
    assert psa["primary_skip"] == "not_news:mental_health_psa"
    assert local["primary_skip"] == ""


def test_backfill_stored_rows(monkeypatch, tmp_path):
    import sqlite3

    _use(monkeypatch, "odesa-primary")
    from newsfeed.store import connect

    conn = connect(tmp_path / "state.db") if "connect" in dir(__import__("newsfeed.store", fromlist=["x"])) else None
    if conn is None:
        pytest.skip("store.connect unavailable")
    cols = [r[1] for r in conn.execute("PRAGMA table_info(articles)")]
    rows = [
        {"source_url": "https://t.me/odesaoda/18299", "title": PSA_TITLE, "content_text": PSA_18299},
        {"source_url": "https://t.me/od_mva/5577", "title": LOCAL_OD_MVA_TITLE, "content_text": LOCAL_OD_MVA},
    ]
    for r in rows:
        data = {k: v for k, v in r.items() if k in cols}
        if "extraction_status" in cols:
            data["extraction_status"] = "ok"
        if "guid" in cols:
            data["guid"] = r["source_url"]
        if "url_hash" in cols:
            data["url_hash"] = r["source_url"]
        conn.execute(f"INSERT INTO articles ({','.join(data)}) VALUES ({','.join('?' * len(data))})",
                     list(data.values()))
    conn.commit()
    conn.row_factory = sqlite3.Row
    stored = [dict(r) for r in conn.execute("SELECT * FROM articles")]
    assert backfill_generic_topics(conn, stored) == 1
    got = {r["source_url"]: (r["extraction_status"], r["skip_reason"])
           for r in conn.execute("SELECT * FROM articles")}
    assert got["https://t.me/odesaoda/18299"] == ("not_news", "not_news:mental_health_psa")
    assert got["https://t.me/od_mva/5577"][0] == "ok"
