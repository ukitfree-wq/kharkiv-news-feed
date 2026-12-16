"""Attack waves (20-min quiet), wave summaries (primary feed only) and the 20:00 chronicle."""
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

from newsfeed import attack_wave as aw
from newsfeed import store

UTC = timezone.utc


def db(tmp_path, name):
    return store.connect(str(tmp_path / f"{name}.db"))


def add(conn, i, title, text, feed_id, published, status="not_news", skip="not_news:too_short:100", ever=0):
    conn.execute(
        "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, publisher, published_at, "
        "extraction_status, content_text, ever_published, skip_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (i, f"https://t.me/{feed_id}/{i}", f"https://t.me/{feed_id}/{i}", feed_id, title, feed_id,
         published.strftime("%Y-%m-%d %H:%M:%S"), status, text, ever, skip))
    conn.commit()


def kyiv(h, m, day=16):
    return datetime(2026, 12, day, h, m, tzinfo=aw.KYIV).astimezone(UTC)


def rep(minute_utc, title="Ворог атакував БпЛА Київський район Харкова"):
    d = datetime(2026, 12, 16, 9, 0, tzinfo=UTC) + timedelta(minutes=minute_utc)
    return {"key": f"L{minute_utc}", "title": title, "content_text": title + ".", "published_at": d.isoformat(),
            "_first_dt": d, "_members": [{"key": f"L{minute_utc}", "title": title, "published_at": d.isoformat()}]}


# ------------------------------------------------------------------ wave boundaries
def test_wave_split_by_20_min_quiet():
    reps = [rep(0), rep(15), rep(34), rep(55), rep(76)]  # gaps 15, 19, 21, 21
    waves = aw.split_waves(reps)
    assert [len(w) for w in waves] == [3, 1, 1]


def test_no_split_of_long_running_wave_ceiling_only_forces_summary():
    reps = [rep(m) for m in range(0, 200, 10)]  # one wave of 190 min, never 20 min quiet
    waves = aw.split_waves(reps)
    assert len(waves) == 1
    sched = aw.summary_schedule(waves[0])
    assert sched[0][0] == waves[0][0]["_first_dt"] + aw.WAVE_CEILING
    assert len(sched) == 2 and sched[1][0] == waves[0][-1]["_first_dt"] + aw.WAVE_QUIET


def test_wave_id_deterministic():
    w = [rep(0), rep(5)]
    assert aw.wave_id_for("kharkiv", w) == aw.wave_id_for("kharkiv", [dict(x) for x in w])
    assert aw.wave_id_for("kharkiv", w).startswith("kharkiv-wave-20261216-1100-")


# ------------------------------------------------------------------ fixtures with two feeds
AFTERNOON = [
    # (id, kyiv h, m, feed, title, text, primary?)
    (1, 11, 25, "tg-terekhov", "Реактивним дроном ворог атакував Київський район",
     "Реактивним дроном ворог атакував Київський район. Наслідки уточнюємо.", True),
    (8, 11, 36, "tg-terekhov", "На місці влучання у Київському районі пожежа",
     "На місці влучання у Київському районі пожежа. Реактивний дрон влучив у житловий будинок.", True),
    (2, 11, 48, "tg-synegubov", "Внаслідок удару ворожого БпЛА в Київському районі постраждали двоє людей",
     "Внаслідок удару ворожого БпЛА в Київському районі постраждали двоє людей. Медики надають необхідну допомогу.", True),
    (3, 12, 1, "tg-terekhov", "В Індустріальному районі ще один ворожий «шахед» влучив у багатоповерховий будинок",
     "В Індустріальному районі ще один ворожий «шахед» влучив у багатоповерховий будинок. "
     "За попередньою інформацією, обвалилися горішні поверхи, пожежа.", True),
    (4, 12, 5, "tg-terekhov", "За уточненою інформацією Ситуаційного центру, влучання сталося в Немишлянському районі",
     "За уточненою інформацією Ситуаційного центру, влучання сталося в Немишлянському районі.", True),
    (5, 12, 9, "atn", "Атака на Харків триває: ще один «шахед» влучив у багатоповерховий будинок",
     "Влучання «шахеда» в житловий будинок у Немишлянському районі Харкова: обвалилися верхні поверхи, спалахнула пожежа. "
     "Про це повідомляє мер Харкова Ігор Терехов. «В Немишлянському районі ще один російський «шахед» влучив у "
     "багатоповерховий будинок», – написав Терехов у Телеграм. Екстрені служби прямують на місце події.", False),
    (6, 12, 14, "tg-terekhov", "Ще один «шахед» атакував багатоповерховий житловий будинок у Салтівському районі",
     "Ще один «шахед» атакував багатоповерховий житловий будинок у Салтівському районі. На місці пожежа.", True),
    (7, 12, 27, "tg-synegubov", "Внаслідок ворожого удару по багатоповерхівці в Київському районі постраждали двоє людей",
     "Внаслідок ворожого удару по багатоповерхівці в Київському районі постраждали двоє людей. "
     "Зазнали поранень жінки 30 і 35 років. Їм наразі надають допомогу в лікарні.", True),
]


def build_pair(tmp_path, now):
    (tmp_path / "fp").mkdir(exist_ok=True)
    main_c, prim_c = db(tmp_path, "main"), db(tmp_path, "prim")
    for i, h, m, feed, title, text, primary in AFTERNOON:
        add(prim_c if primary else main_c, i, title, text, feed, kyiv(h, m),
            status="ok" if not primary else "not_news", skip="" if not primary else "not_news:too_short:100",
            ever=0 if primary else 1)
    aw.add_incidents_to_export(main_c, tmp_path / "fp" / "kharkiv.json", now=now)
    aw.add_incidents_to_export(prim_c, tmp_path / "fp" / "kharkiv-primary.json", now=now)
    cfg_main = {"region_id": "kharkiv", "cross_dedup": {"peers": [{"name": "kharkiv-primary", "file": "fp/kharkiv-primary.json"}]}}
    cfg_prim = {"region_id": "kharkiv-primary", "cross_dedup": {"peers": [{"name": "kharkiv", "file": "fp/kharkiv.json"}]}}
    return main_c, prim_c, cfg_main, cfg_prim


def waves_of(conn, cfg, tmp_path, now):
    local = aw.load_local(conn, now - timedelta(hours=16))
    peer = aw.load_peer_incidents(cfg, tmp_path)
    return aw.split_waves(aw.dedupe_reports(aw.wave_pool(local, peer)))


def test_cross_district_clustering_one_wave(tmp_path):
    now = kyiv(13, 0)
    main_c, prim_c, cm, cp = build_pair(tmp_path, now)
    waves = waves_of(prim_c, cp, tmp_path, now)
    assert len(waves) == 1
    title, body = aw.build_summary("kharkiv", waves[0])
    text = re.sub(r"<[^>]+>", "", body)
    assert "у Київському, Немишлянському та Салтівському районах" in text
    assert "районі, Немишлянському районі" not in text
    assert "по трьох районах Харкова" in title


def test_main_and_primary_same_id_summary_emitted_once(tmp_path):
    now = kyiv(13, 0)
    main_c, prim_c, cm, cp = build_pair(tmp_path, now)
    wm = waves_of(main_c, cm, tmp_path, now)
    wp = waves_of(prim_c, cp, tmp_path, now)
    assert [aw.wave_id_for("kharkiv", w) for w in wm] == [aw.wave_id_for("kharkiv", w) for w in wp]
    rows_m, _ = aw.apply_waves_and_chronicle(main_c, cm, tmp_path, [], now)
    rows_p, st = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], now)
    assert rows_m == []
    summ = [r for r in rows_p if r["synthetic"] == "summary"]
    assert len(summ) == 1 and st["wave_summaries"] == 1
    assert "/wave/kharkiv-wave-20261216-1125-" in summ[0]["canonical_url"]


def test_summary_waits_for_20_min_quiet_and_is_idempotent(tmp_path):
    main_c, prim_c, cm, cp = build_pair(tmp_path, kyiv(13, 0))
    rows, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], kyiv(12, 40))
    assert not [r for r in rows if r["synthetic"] == "summary"]  # last item 12:27, quiet only 13 min
    a, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], kyiv(12, 48))
    b, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], kyiv(15, 0))
    sa = [r for r in a if r["synthetic"] == "summary"]
    sb = [r for r in b if r["synthetic"] == "summary"]
    assert len(sa) == len(sb) == 1
    for k in ("canonical_url", "title", "content_html", "published_at"):
        assert sa[0][k] == sb[0][k]
    gone, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], kyiv(19, 0))
    assert not [r for r in gone if r["synthetic"] == "summary"]  # 6 h later


def test_summary_text_quality(tmp_path):
    now = kyiv(13, 0)
    main_c, prim_c, cm, cp = build_pair(tmp_path, now)
    title, body = aw.build_summary("kharkiv", waves_of(prim_c, cp, tmp_path, now)[0])
    paras = [re.sub(r"<[^>]+>", "", p) for p in body.split("\n")]
    text = " ".join(paras)
    assert text.count("Зазнали поранень жінки 30 і 35 років") <= 1
    assert "уточнюємо" not in text.lower()
    assert "Їм наразі" not in text
    assert not any(re.search(r"(?:^|\. )[«\"]", p) for p in paras)
    assert "Спочатку повідомлялося про влучання в Індустріальному районі" in text
    assert paras[1].startswith("Київський район") and paras[2].startswith("Немишлянський район") \
        and paras[3].startswith("Салтівський район")
    assert "постраждали щонайменше двоє людей" in paras[0] or "постраждали 2 людини" in paras[0]


def test_sentence_helpers():
    assert aw._tidy("Їхня кількість і стан уточнюються, – написав мер.") == "Їхня кількість і стан уточнюються."
    assert aw._is_fragment("– написав мер.")
    assert aw._is_fragment("Як уточним Терехов, надходить інформація.") or aw._TYPO_RE.search("Як уточним Терехов")
    assert aw._TYPO_RE.search("У Харкові реактивний дрон вдари по Київському району міста.")
    assert aw._unquote('"На місці влучання в Київському районі пожежа".') == "На місці влучання в Київському районі пожежа."
    q = "«Усі зусилля спрямовані на порятунок людей», – наголосив Терехов."
    assert aw._unquote(q) == q
    assert aw._people(2) == "2 людини" and aw._people(5) == "5 людей" and aw._people(1) == "одна людина"
    assert aw._near_dup("Постраждали двоє людей.", "Внаслідок удару постраждали двоє людей.")


def test_stale_no_casualties_line_removed_when_casualties_reported(tmp_path):
    now = kyiv(10, 30)
    c = db(tmp_path, "s")
    add(c, 1, "Російські ракети атакують Харків", "Ракетний удар по Київському району Харкова. Інформації про постраждалих немає.",
        "2day", kyiv(8, 40), status="ok", skip="")
    add(c, 2, "Ворог завдав ракетних ударів по Київському району Харкова",
        "Ворог завдав ракетних ударів по Київському району Харкова. Постраждали 6 людей у Київському районі.",
        "tg-synegubov", kyiv(9, 0))
    add(c, 3, "Ще один ракетний удар по Київському району", "Ще один ракетний удар по Київському району. Горять дві будівлі.",
        "tg-synegubov", kyiv(9, 5))
    w = waves_of(c, {"region_id": "kharkiv-primary"}, tmp_path, now)[0]
    _t, body = aw.build_summary("kharkiv", w)
    assert "постраждалих немає" not in body
    assert "6 людей" in body


def test_night_report_not_in_daytime_wave(tmp_path):
    c = db(tmp_path, "n")
    add(c, 1, "На Харківщині та Дніпропетровщині росіяни атакували чотири потяги: загинув залізничник",
        "У ніч проти 16 грудня російські війська атакували залізничну інфраструктуру. Загинув помічник машиніста.",
        "dumka", kyiv(12, 49), status="ok", skip="")
    assert aw.is_later_recap(aw.load_local(c, kyiv(0, 0))[0])


# ------------------------------------------------------------------ chronicle
def test_chronicle_timezone_empty_day_idempotent_per_region(tmp_path):
    c = db(tmp_path, "c")
    add(c, 1, "Ворог атакував БпЛА Київський район Харкова", "Ворог атакував БпЛА Київський район Харкова. Постраждала людина.",
        "tg-synegubov", kyiv(1, 30))
    add(c, 2, "Ворог атакував БпЛА Салтівський район Харкова", "Ворог атакував БпЛА Салтівський район Харкова. Постраждала людина.",
        "tg-synegubov", kyiv(23, 30, day=15))  # yesterday in Kyiv
    add(c, 3, "Ворог атакував БпЛА Холодногірський район Харкова", "Ворог атакував БпЛА Холодногірський район. Постраждала людина.",
        "tg-synegubov", kyiv(20, 30))  # after 20:00
    pool = aw.load_local(c, kyiv(0, 0, day=15))
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(19, 59)) is None
    a = aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(20, 0))
    b = aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(23, 0))
    assert a and b and a["canonical_url"] == b["canonical_url"] and a["content_html"] == b["content_html"]
    assert a["title"] == "Обстріли Харківщини 16 грудня: хроніка дня"
    assert "Київський" in a["content_html"] and "Салтівський" not in a["content_html"]
    assert "Холодногірський" not in a["content_html"]
    assert a["published_at"].startswith("2026-12-16T18:00")
    after_midnight = aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(1, 0, day=17))
    assert after_midnight and after_midnight["canonical_url"] == a["canonical_url"]
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(2, 30, day=17)) is None
    for region, word in (("odesa-primary", "Одещини"), ("dnipro-primary", "Дніпропетровщини")):
        it = aw.chronicle_item(region, aw.FAMILIES[region], pool, kyiv(20, 0))
        assert it["title"] == f"Обстріли {word} 16 грудня: хроніка дня"
    empty = db(tmp_path, "e")
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", aw.load_local(empty, kyiv(0, 0)), kyiv(20, 0)) is None


def test_chronicle_dedups_mirror_channels(tmp_path):
    c = db(tmp_path, "m")
    t = "Внаслідок удару ворожого БпЛА в Київському районі постраждали двоє людей"
    for i, f in enumerate(["tg-synegubov", "tg-kharkivoda", "tg-kupiansk-rva"]):
        add(c, i + 1, t, t + ". Медики надають необхідну допомогу.", f, kyiv(11, 48 + i))
    it = aw.chronicle_item("kharkiv-primary", "kharkiv", aw.load_local(c, kyiv(0, 0)), kyiv(20, 0))
    assert it["content_html"].count("постраждали двоє людей") == 1


def test_synthetic_rows_render_valid_rss(tmp_path):
    from newsfeed.feed_write import render_feed

    now = kyiv(13, 0)
    main_c, prim_c, cm, cp = build_pair(tmp_path, now)
    rows, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], now)
    xml = render_feed({"title": "t", "link": "l", "description": "d", "language": "uk"}, rows, with_priority=True)
    root = ET.fromstring(xml)
    items = root.findall(".//item")
    assert len(items) == 1
    assert items[0].findtext("guid") == items[0].findtext("link")
    assert "story_id" not in xml
