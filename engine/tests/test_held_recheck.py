"""Held daily-cap items are re-checked for duplicates before release (newsfeed/held_dedup.py)."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from newsfeed import cross_dedup, held_dedup, volume_control as vc
from newsfeed import store
from newsfeed.config import ROOT, load_config
from newsfeed.dedup import content_minhash, minhash_to_str, normalize_title, title_hash, url_hash
from newsfeed.main import _choose_existing_match, _row_as_item
from newsfeed.semantic_dedup import SemanticDeduper

FIX = json.loads('{"3005": {"id": 3005, "feed_id": "tg-synegubov", "title": "Робоче відрядження на Харківщину", "canonical_url": "https://t.me/synegubov/28768", "source_url": "https://t.me/synegubov/28768", "published_at": "2026-12-17 18:27:28", "content_text": "Робоче відрядження на Харківщину. Громади тут розвиваються і реалізують нові проєкти попри близькість фронту та постійні безпекові загрози.\\nВідвідав перший в Україні підземний дитячий садочок. Це повноцінний освітній простір, де діти можуть безпечно навчатися, гратися та відпочивати впродовж дня.\\nПроєкт реалізували за рахунок державного, обласного та місцевого бюджетів. З майже 169 млн грн вартості близько 110 млн грн дав державний бюджет.\\nЦьогоріч у бюджеті вперше передбачили 1 млрд грн на облаштування укриттів у дитячих садочках. Продовжимо фінансувати цей напрям і наступного року: у бюджеті на 2027 рік заклали 5 млрд грн на укриття у школах та садочках.\\nЦе дозволить масштабувати такі проєкти, зокрема у прифронтових регіонах, щоб якомога більше дітей могли повернутися до безпечного очного навчання.\\nДякую вихователям і всім, хто там працює. Ваша робота дуже важлива.", "extraction_status": "ok", "skip_reason": "", "dup_of": null, "publisher": "Telegram-канал начальника Харківської ОВА Олега Синєгубова"}, "3006": {"id": 3006, "feed_id": "tg-kharkivoda", "title": "Робоче відрядження на Харківщину", "canonical_url": "https://t.me/kharkivoda/33906", "source_url": "https://t.me/kharkivoda/33906", "published_at": "2026-12-17 18:27:55", "content_text": "Робоче відрядження на Харківщину. Громади тут розвиваються і реалізують нові проєкти попри близькість фронту та постійні безпекові загрози.\\nВідвідав перший в Україні підземний дитячий садочок. Це повноцінний освітній простір, де діти можуть безпечно навчатися, гратися та відпочивати впродовж дня.\\nПроєкт реалізували за рахунок державного, обласного та місцевого бюджетів. З майже 169 млн грн вартості близько 110 млн грн дав державний бюджет.\\nЦьогоріч у бюджеті вперше передбачили 1 млрд грн на облаштування укриттів у дитячих садочках. Продовжимо фінансувати цей напрям і наступного року: у бюджеті на 2027 рік заклали 5 млрд грн на укриття у школах та садочках.\\nЦе дозволить масштабувати такі проєкти, зокрема у прифронтових регіонах, щоб якомога більше дітей могли повернутися до безпечного очного навчання.\\nДякую вихователям і всім, хто там працює. Ваша робота дуже важлива.", "extraction_status": "duplicate_title", "skip_reason": "duplicate_title", "dup_of": 3005, "publisher": "Telegram-канал Харківської обласної військової адміністрації"}, "3008": {"id": 3008, "feed_id": "tg-berestyn-rva", "title": "Робоче відрядження на Харківщину", "canonical_url": "https://t.me/krasnograd_rda/30535", "source_url": "https://t.me/krasnograd_rda/30535", "published_at": "2026-12-17 18:28:31", "content_text": "Робоче відрядження на Харківщину. Громади тут розвиваються і реалізують нові проєкти попри близькість фронту та постійні безпекові загрози.\\nВідвідав перший в Україні підземний дитячий садочок. Це повноцінний освітній простір, де діти можуть безпечно навчатися, гратися та відпочивати впродовж дня.\\nПроєкт реалізували за рахунок державного, обласного та місцевого бюджетів. З майже 169 млн грн вартості близько 110 млн грн дав державний бюджет.\\nЦьогоріч у бюджеті вперше передбачили 1 млрд грн на облаштування укриттів у дитячих садочках. Продовжимо фінансувати цей напрям і наступного року: у бюджеті на 2027 рік заклали 5 млрд грн на укриття у школах та садочках.\\nЦе дозволить масштабувати такі проєкти, зокрема у прифронтових регіонах, щоб якомога більше дітей могли повернутися до безпечного очного навчання.\\nДякую вихователям і всім, хто там працює. Ваша робота дуже важлива.", "extraction_status": "duplicate_title", "skip_reason": "duplicate_title", "dup_of": 3005, "publisher": "Telegram-канал пресслужби Берестинської районної військової адміністрації"}, "3009": {"id": 3009, "feed_id": "tg-borova", "title": "Робоче відрядження на Харківщину", "canonical_url": "https://t.me/borova_gromada/16661", "source_url": "https://t.me/borova_gromada/16661", "published_at": "2026-12-17 18:30:45", "content_text": "Робоче відрядження на Харківщину. Громади тут розвиваються і реалізують нові проєкти попри близькість фронту та постійні безпекові загрози.\\nВідвідав перший в Україні підземний дитячий садочок. Це повноцінний освітній простір, де діти можуть безпечно навчатися, гратися та відпочивати впродовж дня.\\nПроєкт реалізували за рахунок державного, обласного та місцевого бюджетів. З майже 169 млн грн вартості близько 110 млн грн дав державний бюджет.\\nЦьогоріч у бюджеті вперше передбачили 1 млрд грн на облаштування укриттів у дитячих садочках. Продовжимо фінансувати цей напрям і наступного року: у бюджеті на 2027 рік заклали 5 млрд грн на укриття у школах та садочках.\\nЦе дозволить масштабувати такі проєкти, зокрема у прифронтових регіонах, щоб якомога більше дітей могли повернутися до безпечного очного навчання.\\nДякую вихователям і всім, хто там працює. Ваша робота дуже важлива.", "extraction_status": "duplicate_semantic", "skip_reason": "duplicate_semantic:of=3006;rule=strong_embedding;emb=0.9982;kw=1.0;ent=1.0;anchors=", "dup_of": 3005, "publisher": "Telegram-канал Борівської селищної військової адміністрації"}, "6410": {"id": 6410, "feed_id": "status-quo", "title": "Прем\'єр Корецький відвідав Харківську область: перший підземний дитячий садок, лікарні та зустріч із рятувальниками", "canonical_url": "https://sq.com.ua/ukr/novini/17.12.2026/premjer-koreckii-vidvidav-xarkivsku-oblast-persii-pidzemnii-dityacii-sadok-likarni-ta-zustric-iz-ryatuvalnikami", "source_url": "https://www.sq.com.ua/ukr/novini/17.12.2026/premjer-koreckii-vidvidav-xarkivsku-oblast-persii-pidzemnii-dityacii-sadok-likarni-ta-zustric-iz-ryatuvalnikami", "published_at": "2026-12-17 19:34:00", "content_text": "17 грудня прем’єр-міністр України Сергій Корецький відвідав Харківську область з робочою поїздкою. Він оглянув перший у країні підземний дитячий садок, обласні лікарні, де триває реконструкція та будуються укриття, а також зустрівся з рятувальниками ДСНС. Перший в Україні підземний дитячий садок Садок обійшовся майже в 169 млн грн, з яких близько 110 млн виділив державний бюджет, решту — обласний та місцевий. Це повноцінний освітній простір, де діти можуть безпечно навчатися, гратися та відпочивати протягом дня. Корецький нагадав, що цього року в державному бюджеті вперше заклали 1 млрд грн на облаштування укриттів у дитячих садках. У бюджеті на 2027 рік цей напрям розширять: на укриття в школах і дитячих садках виділять уже 5 млрд грн. Це дозволить масштабувати подібні проєкти в прифронтових регіонах, щоб діти поверталися до безпечного очного навчання. Лікарні та підтримка медиків У обласних лікарнях, які відвідав прем’єр, триває реконструкція відділень та операційних, оновлюється обладнання, будуються укриття для пацієнтів і медиків. У листопаді–грудні уряд додатково виділив регіону близько 564 млн грн на медичні проєкти. Окремо Корецький наголосив на необхідності утримати медичні бригади в прифронтових громадах: уряд збільшив фінансування лікарень на територіях бойових дій та розширив програму службового житла для медиків. У бюджеті на 2027 рік на охорону здоров’я передбачено майже на 36 млрд грн більше, ніж у 2026 році. Частину цих коштів спрямують на підвищення зарплат лікарям і медсестрам. Зустріч із рятувальниками ДСНС Третій блок візиту — спілкування з рятувальниками ДСНС, які щодня першими виїжджають на виклики після російських ударів, гасять пожежі, розбирають завали та працюють на межі сил, часто без відпочинку. Прем’єр подякував рятувальникам, медикам та всім, хто цілодобово забезпечує безпеку в області.", "extraction_status": "ok", "skip_reason": "", "dup_of": null, "publisher": "Status Quo"}}')

MODEL_DIR = Path(ROOT) / "data" / "models"
needs_model = pytest.mark.skipif(not MODEL_DIR.exists(), reason="semantic model cache not available")


def _insert(conn, i, src, status, skip="", dup_of=None, ever=0, url=None, text=None, title=None, published=None):
    url = url or src["canonical_url"]
    text = src["content_text"] if text is None else text
    title = title or src["title"]
    tn = normalize_title(title)
    conn.execute(
        "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, title_norm, title_hash, url_hash, "
        "publisher, published_at, fetched_at, extraction_status, skip_reason, content_text, content_len, minhash, "
        "dup_of, ever_published) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (i, url, url, src["feed_id"], title, tn, title_hash(tn), url_hash(url), src.get("publisher") or "",
         published or src["published_at"], published or src["published_at"], status, skip, text, len(text),
         minhash_to_str(content_minhash(text)), dup_of, ever))
    conn.commit()


def _semantic(conn, cfg, peers):
    sem_cfg = (cfg.get("dedup") or {}).get("semantic") or {}
    ref, idf = store.semantic_reference(conn, lookback_hours=108, idf_days=14)
    stories = store.semantic_story_corpus(conn, 14) if sem_cfg.get("topic_enabled") else None
    ded = SemanticDeduper(sem_cfg, ROOT)
    ded.load_reference(ref, idf, stories)
    for p in peers:
        ded.add(p)
    return ded


def _recent(conn, peers):
    return [_row_as_item(r) for r in store.recent_for_dedup(conn, 14)] + list(peers)


def _status(conn, i):
    return tuple(conn.execute("SELECT extraction_status, skip_reason, dup_of FROM articles WHERE id = ?", (i,)).fetchone())


def _peer_file(tmp_path, entries):
    fp = tmp_path / "fp"
    fp.mkdir(exist_ok=True)
    (fp / "kharkiv.json").write_text(json.dumps({"region": "kharkiv", "hours": 108, "items": entries, "dropped": []},
                                                ensure_ascii=False), encoding="utf-8")
    return fp


def _entry(i, src):
    tn = normalize_title(src["title"])
    return {"id": i, "feed_id": src["feed_id"], "title": src["title"], "title_norm": tn,
            "url_hash": url_hash(src["canonical_url"]), "url": src["canonical_url"], "publisher": src.get("publisher") or "",
            "published_at": src["published_at"], "minhash": minhash_to_str(content_minhash(src["content_text"])),
            "text": src["content_text"], "content_len": len(src["content_text"])}


PRIMARY_CFG = {"region_id": "kharkiv-primary",
               "cross_dedup": {"hours": 108, "peers": [{"name": "kharkiv", "file": "fp/kharkiv.json"}]}}


def _cfg_primary():
    import os
    old = os.environ.get("NEWSFEED_CONFIG")
    os.environ["NEWSFEED_CONFIG"] = "regions/kharkiv-primary/config.yaml"
    try:
        cfg = load_config()
    finally:
        if old is None:
            os.environ.pop("NEWSFEED_CONFIG", None)
        else:
            os.environ["NEWSFEED_CONFIG"] = old
    cfg = dict(cfg)
    cfg.update(PRIMARY_CFG)
    return cfg


def _held_synegubov(conn, with_reposts=True):
    syn = FIX["3005"]
    _insert(conn, 3005, syn, "ok", skip="daily_cap:mid")  # restored by restore_held()
    if with_reposts:
        _insert(conn, 3006, FIX["3006"], "duplicate_title", "duplicate_title", dup_of=3005,
                url="https://t.me/kharkivoda/33906")
        _insert(conn, 3009, FIX["3009"], "duplicate_semantic", "duplicate_semantic:of=3006", dup_of=3005,
                url="https://t.me/borova_gromada/16661")


@needs_model
def test_held_synegubov_dropped_as_cross_duplicate_of_peer_sq(tmp_path):
    conn = store.connect(tmp_path / "s.db")
    _held_synegubov(conn)
    _peer_file(tmp_path, [_entry(6410, FIX["6410"])])
    cfg = _cfg_primary()
    peers = cross_dedup.load_peers(cfg, tmp_path, now=datetime(2026, 12, 17, 20, 23, tzinfo=timezone.utc))
    assert peers and peers[0]["id"] == "peer:kharkiv:6410"
    sem = _semantic(conn, cfg, peers)
    n = held_dedup.recheck_held(conn, _recent(conn, peers), sem, _choose_existing_match, 87, 0.58, _row_as_item)
    assert n == 1
    st, skip, dup_of = _status(conn, 3005)
    assert st.startswith("duplicate_"), (st, skip)
    assert "cross" in skip and "held_recheck" in skip
    assert dup_of is None
    # its own reposts are untouched
    assert _status(conn, 3006)[0] == "duplicate_title"


@needs_model
def test_held_with_own_reposts_and_no_duplicate_is_kept(tmp_path):
    conn = store.connect(tmp_path / "s.db")
    _held_synegubov(conn)
    _peer_file(tmp_path, [])
    cfg = _cfg_primary()
    peers = cross_dedup.load_peers(cfg, tmp_path)
    sem = _semantic(conn, cfg, peers)
    # sanity: without the exclusion the held item would match its own repost
    key, _ = sem.check(dict(conn.execute("SELECT * FROM articles WHERE id = 3005").fetchone()))
    assert key in (3006, 3009)
    n = held_dedup.recheck_held(conn, _recent(conn, peers), sem, _choose_existing_match, 87, 0.58, _row_as_item)
    assert n == 0
    assert _status(conn, 3005) == ("ok", "daily_cap:mid", None)
    assert held_dedup.own_cluster(conn, 3005) == {3005, 3006, 3009}


def test_held_matched_by_newer_local_story_is_dropped(tmp_path):
    conn = store.connect(tmp_path / "s.db")
    _held_synegubov(conn)
    newer = dict(FIX["3005"])
    _insert(conn, 3100, newer, "ok", ever=1, url="https://t.me/kharkivoda/33999",
            title="Робоче відрядження на Харківщину: підземний дитячий садочок", published="2026-12-17 19:40:00")
    n = held_dedup.recheck_held(conn, _recent(conn, []), None, _choose_existing_match, 87, 0.58, _row_as_item)
    assert n == 1
    st, skip, dup_of = _status(conn, 3005)
    assert st in ("duplicate_title", "duplicate_content"), (st, skip)
    assert dup_of == 3100
    assert _status(conn, 3100)[0] == "ok"


def test_dropped_held_item_is_not_released_by_dead_air(tmp_path):
    conn = store.connect(tmp_path / "s.db")
    _held_synegubov(conn)
    newer = dict(FIX["3005"])
    _insert(conn, 3100, newer, "ok", ever=1, url="https://t.me/kharkivoda/33999", published="2026-12-17 19:40:00")
    held_dedup.recheck_held(conn, _recent(conn, []), None, _choose_existing_match, 87, 0.58, _row_as_item)
    rows = conn.execute("SELECT * FROM articles WHERE extraction_status = 'ok'").fetchall()
    assert 3005 not in {r["id"] for r in rows}
