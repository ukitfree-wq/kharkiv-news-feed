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
    b, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], kyiv(14, 30))
    sa = [r for r in a if r["synthetic"] == "summary"]
    sb = [r for r in b if r["synthetic"] == "summary"]
    assert len(sa) == len(sb) == 1
    for k in ("canonical_url", "title", "content_html", "published_at"):
        assert sa[0][k] == sb[0][k]
    gone, _ = aw.apply_waves_and_chronicle(prim_c, cp, tmp_path, [], kyiv(19, 0))
    assert not [r for r in gone if r["synthetic"] == "summary"]  # stale: not re-emitted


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
    assert "Спочатку повідомлялося" not in text  # clarification sentences are dropped from the fallback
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
    add(c, 4, "Ворог атакував БпЛА Немишлянський район Харкова", "Ворог атакував БпЛА Немишлянський район Харкова. Пошкоджено будинок.",
        "tg-synegubov", kyiv(15, 10))  # second same-day strike (chronicle needs >= 2)
    pool = aw.load_local(c, kyiv(0, 0, day=15))
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(19, 59)) is None
    a = aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(20, 0))
    b = aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(23, 0))
    assert a and b and a["canonical_url"] == b["canonical_url"] and a["content_html"] == b["content_html"]
    assert a["title"].startswith(aw.daily_title_prefix("kharkiv", kyiv(12, 0).astimezone(aw.KYIV).date()))
    assert "бпла" in a["title"].lower() and len(a["title"]) <= aw.DAILY_TITLE_MAX_HARD
    assert "Київський" in a["content_html"] and "Салтівський" not in a["content_html"]
    assert "Холодногірський" not in a["content_html"]
    assert a["published_at"].startswith("2026-12-16T18:00")
    after_midnight = aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(1, 0, day=17))
    assert after_midnight and after_midnight["canonical_url"] == a["canonical_url"]
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", pool, kyiv(2, 30, day=17)) is None
    for region, city, word in (("odesa-primary", "в Одесі", "Одещини"), ("dnipro-primary", "у Дніпрі", "Дніпропетровщини")):
        it = aw.chronicle_item(region, aw.FAMILIES[region], pool, kyiv(20, 0))
        assert it["title"].startswith(aw.daily_title_prefix(aw.FAMILIES[region], kyiv(12, 0).astimezone(aw.KYIV).date()))
        assert len(it["title"]) <= aw.DAILY_TITLE_MAX_HARD
    empty = db(tmp_path, "e")
    assert aw.chronicle_item("kharkiv-primary", "kharkiv", aw.load_local(empty, kyiv(0, 0)), kyiv(20, 0)) is None


def test_chronicle_dedups_mirror_channels(tmp_path):
    c = db(tmp_path, "m")
    t = "Внаслідок удару ворожого БпЛА в Київському районі постраждали двоє людей"
    for i, f in enumerate(["tg-synegubov", "tg-kharkivoda", "tg-kupiansk-rva"]):
        add(c, i + 1, t, t + ". Медики надають необхідну допомогу.", f, kyiv(11, 48 + i))
    add(c, 9, "Ворог атакував БпЛА Салтівський район Харкова", "Ворог атакував БпЛА Салтівський район Харкова. Пошкоджено будинок.",
        "tg-synegubov", kyiv(15, 10))
    it = aw.chronicle_item("kharkiv-primary", "kharkiv", aw.load_local(c, kyiv(0, 0)), kyiv(20, 0))
    assert it["content_html"].count("<h2>") == 2
    assert it["content_html"].count("Київському районі") <= 3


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


# ------------------------------------------------------------------ one summary per wave, stable link
def _long_wave(extra_last_title, extra_last_text):
    base = datetime(2026, 12, 16, 6, 0, tzinfo=UTC)  # 08:00 Kyiv
    items = []
    for i, m in enumerate([0, 10, 20, 60, 90, 115]):
        d = base + timedelta(minutes=m)
        t = "Ворог атакував ракетами Київський район Харкова"
        items.append({"key": f"L{i}", "title": t, "content_text": t + ". Постраждали двоє людей. Уламки ракети пошкодили житловий будинок і припарковані автомобілі. "
                      "На місці працюють рятувальники ДСНС, медики та комунальні служби. Людей із пошкодженого під'їзду тимчасово розмістили у пункті обігріву. Комунальники вже розпочали розбір завалів і закривають вибиті вікна плівкою.", "published_at": d.isoformat(),
                      "feed_id": "tg-terekhov", "_first_dt": d,
                      "_members": [{"key": f"L{i}", "title": t, "published_at": d.isoformat(), "feed_id": "tg-terekhov"}]})
    for j, m in enumerate([135, 145, 150]):
        d = base + timedelta(minutes=m)
        items.append({"key": f"X{j}", "title": extra_last_title, "content_text": extra_last_text, "published_at": d.isoformat(),
                      "feed_id": "tg-synegubov", "_first_dt": d,
                      "_members": [{"key": f"X{j}", "title": extra_last_title, "published_at": d.isoformat(),
                                    "feed_id": "tg-synegubov"}]})
    return items


def test_second_summary_only_with_new_district_or_casualties():
    now = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    same = _long_wave("Рятувальники працюють у Київському районі після ракетного удару",
                      "Рятувальники працюють у Київському районі після ракетного удару.")
    rows = aw.summaries_for("kharkiv", "kharkiv-primary", [same], now)
    assert [r["canonical_url"].rsplit("/", 1)[-1] for r in rows] == ["summary"]
    newd = _long_wave("Ворог атакував БпЛА Салтівський район Харкова", "Ворог атакував БпЛА Салтівський район Харкова.")
    rows = aw.summaries_for("kharkiv", "kharkiv-primary", [newd], now)
    links = [r["canonical_url"].rsplit("/", 1)[-1] for r in rows]
    assert links in (["summary"], ["summary", "summary-2"])
    if len(links) == 2:
        assert rows[0]["canonical_url"].endswith("/summary")


def test_stale_summary_not_reemitted():
    wave = _long_wave("Рятувальники працюють у Київському районі після ракетного удару",
                      "Рятувальники працюють у Київському районі.")[:6]
    emit = aw.summary_schedule(wave)[0][0]
    assert aw.summaries_for("kharkiv", "kharkiv-primary", [wave], emit + timedelta(minutes=30))
    assert not aw.summaries_for("kharkiv", "kharkiv-primary", [wave], emit + timedelta(hours=2, minutes=5))


def test_summary_cache_keeps_text(tmp_path):
    c = db(tmp_path, "cache")
    wave = _long_wave("x", "x")[:6]
    a = aw.build_summary("kharkiv", wave, c)
    c.execute("CREATE TABLE IF NOT EXISTS wave_summaries (key TEXT PRIMARY KEY, title TEXT, body TEXT, created_at TEXT)")
    key = "wave:" + aw.wave_id_for("kharkiv", wave) + ":" + wave[-1]["_first_dt"].isoformat()
    c.execute("INSERT OR REPLACE INTO wave_summaries (key, title, body) VALUES (?, 'Підсумок атаки: кеш', '<p>кеш</p>')", (key,))
    c.commit()
    assert aw.build_summary("kharkiv", wave, c) == ("Підсумок атаки: кеш", "<p>кеш</p>")
    assert a[0].startswith("Підсумок")


def test_followup_only_wave_has_no_summary():
    base = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)
    titles = ["У Харкові в палаючому після обстрілу будинку лишаються заблоковані люди",
              "Удар по багатоповерхівці в Харкові: серед постраждалих – дитина",
              "У Немишлянському районі постраждали троє людей"]
    wave = []
    for i, t in enumerate(titles):
        d = base + timedelta(minutes=9 * i)
        wave.append({"key": f"F{i}", "title": t, "content_text": t + ".", "published_at": d.isoformat(), "feed_id": "dumka",
                     "_first_dt": d, "_members": [{"key": f"F{i}", "title": t, "published_at": d.isoformat(), "feed_id": "dumka"}]})
    assert not aw.summaries_for("kharkiv", "kharkiv-primary", [wave], base + timedelta(minutes=45))


def test_chronicle_excludes_power_schedule_and_uses_nominative_source():
    assert aw._nominative_src("Куп'янської районної військової адміністрації") == "Куп'янська районна військова адміністрація"
    assert not aw._chron_allowed({"title": "Графіки погодинних відключень у Харківській області", "content_text": "ГПВ"})


def test_strip_media_attribution_lists_and_singles():
    f = aw.strip_media_attribution
    assert f("Реактивний дрон влучив у будинок, повідомляють KHARKIV Today та Харківська ОВА.") == \
        "Реактивний дрон влучив у будинок, повідомляє Харківська ОВА."
    assert f("Пожежа, повідомляють Думка і мер Ігор Терехов.") == "Пожежа, повідомляє мер Ігор Терехов."
    assert f("Пожежа, повідомляють Думка та Накипіло.") == "Пожежа."
    assert f("За даними Думки та ОВА, є поранені.") == "За даними ОВА, є поранені."
    assert f("У Харкові лунали вибухи, повідомляють Суспільне та УП.") == "У Харкові лунали вибухи."
    assert "Думк" not in f("За даними видання Думка, з місця удару надходила інформація.")
    official = "За даними начальника Харківської ОВА Олега Синєгубова, поранень зазнали жінки."
    assert f(official) == official
    assert f("Про це повідомив мер Ігор Терехов.") == "Про це повідомив мер Ігор Терехов."


def test_chronicle_drops_event_described_before_midnight():
    d = {"title": "Наслідки удару", "published_at": "2026-12-15T22:08:00+00:00",
         "content_text": "Увечері 15 грудня, близько 23:02, ворог атакував Київський район."}
    assert aw._chron_about_past(d)


def test_strip_media_past_tense_lead():
    assert aw.strip_media_attribution("Як повідомляло Накипіло, зусилля були спрямовані на порятунок людей.") == \
        "Зусилля були спрямовані на порятунок людей."


def test_fallback_cleanup_drops_repeats_and_parenthetical_attributions():
    body = ("<p>Немишлянський район, близько 12:01. Мер Ігор Терехов повідомив, що обрушилися верхні поверхи, виникла пожежа. "
            "Росіяни атакували Немишлянський район Харкова, влучання – у багатоповерхівку. "
            "Спочатку повідомлялося про влучання в Індустріальному районі, згодом місце удару уточнили. "
            "(повідомив Харківський міський голова Ігор Терехов; за даними Харківської міськради)</p>")
    out = aw.clean_fallback_body(body, "kharkiv")
    assert "Спочатку повідомлялося" not in out
    assert "(повідомив" not in out
    assert "Немишлянський район, близько 12:01." in out


def test_chronicle_fallback_sentence_strips_fillers():
    assert aw._chron_fallback_sentence("За попередньою інформацією, ворог завдав удару КАБ по Київському району.") == \
        "Ворог завдав удару КАБ по Київському району."
    assert aw._chron_fallback_sentence("Уранці 16 грудня російська армія завдала ударів по Київському району Харкова.") == \
        "Російська армія завдала ударів по Київському району Харкова."



def test_freeze_guard_reuses_published_summary_text(tmp_path):
    wave = _long_wave("Удар по багатоповерхівці в Харкові: серед постраждалих – дитина",
                      "У Немишлянському районі постраждали троє людей.")[:6]
    emit = aw.summary_schedule(wave)[0][0]
    now = emit + timedelta(minutes=20)
    fresh = aw.summaries_for("kharkiv", "kharkiv-primary", [wave], now)
    assert len(fresh) == 1
    link = fresh[0]["canonical_url"]
    frozen_body = ("<p>Раніше опублікований текст підсумку, який уже забрав плагін. " * 8 + "</p><p>"
                   + "Другий абзац раніше опублікованого підсумку з подробицями удару. " * 6 + "</p>")
    d = tmp_path / "kharkiv-primary"
    d.mkdir()
    (d / "news_feed.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0" '
        'xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>'
        "<title>Підсумок атаки: опублікований раніше</title><link>" + link + "</link>"
        "<content:encoded>" + frozen_body.replace("<", "&lt;").replace(">", "&gt;") + "</content:encoded>"
        "</item></channel></rss>", encoding="utf-8")
    rows = aw.summaries_for("kharkiv", "kharkiv-primary", [wave], now, None, None, tmp_path)
    assert len(rows) == 1
    assert rows[0]["canonical_url"] == link
    assert rows[0]["title"] == "Підсумок атаки: опублікований раніше"
    assert rows[0]["content_html"] == frozen_body
    assert rows[0].get("frozen")


def test_small_wave_llm_min_length_is_800():
    short = "<p>" + "Удар по Київському району Харкова. " * 26 + "</p>"
    n = len(aw._plain(short).strip())
    assert 800 <= n < 1200
    assert not any(p.startswith("length") for p in aw.summary_postcheck(short, aw._plain(short), 800))
    assert any(p.startswith("length") for p in aw.summary_postcheck(short, aw._plain(short)))


def test_chronicle_fallback_first_sentence_and_date_fillers():
    assert aw._chron_fallback_sentence(
        "Вибух пролунав у Харкові близько 11:25. На цей раз росіяни атакували місто безпілотником."
    ) == "Вибух пролунав у Харкові близько 11:25."
    assert aw._chron_fallback_sentence(
        "Росіяни атакували Харків вранці 16 грудня, загинула одна людина."
    ) == "Росіяни атакували Харків, загинула одна людина."


def test_fallback_dedupes_same_hit_same_building():
    body = ("<p>Немишлянський район, близько 12:01. Обрушилися верхні поверхи, виникла пожежа. "
            "Росіяни атакували Немишлянський район Харкова, влучання – у багатоповерхівку.</p>")
    out = aw.clean_fallback_body(body, "kharkiv")
    assert "влучання – у багатоповерхівку" not in out
    assert "Обрушилися верхні поверхи" in out


def test_no_signoff_in_summary_or_chronicle_rows():
    # user decision 16.12: no «… підготувала редакція …» lines; frozen texts lose them too
    body = "<p>Текст зведення.</p>\n<p><em>Зведення підготувала редакція «Першого Вільного».</em></p>"
    assert aw.strip_signoff(body) == "<p>Текст зведення.</p>"
    chron = "<p>Рядок.</p>\n<p><em>Хроніку подій підготувала редакція «Таймс Одеса».</em></p>"
    assert "підготувала" not in aw.strip_signoff(chron)
    for region, kind in (("kharkiv-primary", "summary"), ("dnipro-primary", "chronicle"), ("odesa-primary", "chronicle")):
        row = {"content_html": "<p>Текст.</p>", "title": "Підсумок", "synthetic": kind}
        out = aw._finish_row(dict(row), [], {}, region)
        assert "підготувала редакція" not in out["content_html"]
    assert aw._cas_numbers("Згодом начальник Харківської ОВА Олег Синєгубов повідомив, що постраждала 40-річна жінка.") == (None, None)
    assert aw._cas_numbers("На жаль, троє людей загинули.") == (None, 3)
    assert aw._cas_numbers("Відомо про трьох загиблих людей.") == (None, 3)
    assert aw._cas_numbers("Загалом наразі відомо про 23 постраждалих внаслідок ворожого обстрілу Харкова.") == (23, None)
    assert aw._cas_numbers("Усім пораненим надається необхідна медична допомога.") == (None, None)
    assert aw._cas_numbers("Внаслідок серії російських ударів по Харкову та Харківському району 16 грудня загинули двоє людей, ще 23 постраждали.") == (23, 2)


def test_lead_counts_match_totals_check():
    lead = "16.12.2026 з 14:01 до 15:58 російські війська атакували Харків. За останніми даними, загинули 3 людини, постраждали 23 людей та виникли пожежі."
    assert aw._lead_counts(lead) == (23, 3)
    body = "<p>" + lead + "</p>\n<p>" + "Рятувальники працювали на місцях влучань у Харкові та ліквідовували наслідки ударів. " * 12 + "</p>"
    assert not any(p.startswith("lead ") for p in aw.summary_postcheck(body, lead, 100, (23, 3)))
    bad = body.replace("постраждали 23 людей", "постраждали 40 людей")
    assert any(p.startswith("lead injured") for p in aw.summary_postcheck(bad, bad, 100, (23, 3)))


def test_media_strip_inline_and_clauses():
    f = aw.strip_media_attribution
    assert "Думк" not in f("О 08:37 видання Думка повідомило, що, за попередніми даними, зранку російська армія атакувала район.")
    assert "KHARKIV" not in f("За офіційною інформацією, яку навело видання KHARKIV Today, удар був у районі житлової забудови.")
    assert f("За даними «Думки», рятувальники працювали на місці.") == "Рятувальники працювали на місці."
    assert f("Як повідомляє медіа «Ґвара Медіа», є поранені.") == "Є поранені."
    assert f("За даними 24 каналу, удар був.") == "Удар був."
    assert "Ґвара" not in f("Ґвара Медіа повідомила про пожежу.")
    assert f("За даними ДСНС, пожежу загасили.") == "За даними ДСНС, пожежу загасили."
    assert aw.media_mention("О 09:06 видання також повідомило, що удар повторився.")
    body = "<p>О 08:37 видання Думка повідомило, що удар був.</p>"
    assert any(p.startswith("media name") for p in aw.summary_postcheck(body, "удар був", 1))


def test_media_strip_suspilne_city_and_pro_tse():
    f = aw.strip_media_attribution
    assert f("Суспільне Харків повідомляє, що удар припав на промислову зону.") == "Удар припав на промислову зону."
    assert f("За даними Суспільного Харкова, постраждали двоє.") == "Постраждали двоє."
    assert f("Про це повідомляє Укрінформ.") == ""
    assert f("Рятувальники працюють на місці. Про це повідомляє Укрінформ.") == "Рятувальники працюють на місці."


def test_district_channel_repost_credited_to_synegubov():
    kup = {"feed_id": "tg-kupiansk-rva", "publisher": "Telegram-канал Куп'янської районної військової адміністрації",
           "title": "За попередньою інформацією, ворог завдав удару КАБ по Київському району",
           "content_text": "За попередньою інформацією, ворог завдав удару КАБ по Київському району. Зʼясовуємо наслідки."}
    assert aw._district_channel_repost(kup, "kharkiv")
    assert aw._chron_src(kup, "kharkiv") == "начальник Харківської ОВА Олег Синєгубов"
    assert "Синєгубов" in aw._attrib(kup)
    # own district news keeps the district channel
    own = dict(kup, title="Ворог обстріляв Куп'янськ", content_text="Ворог обстріляв Куп'янськ, пошкоджено будинок.")
    assert not aw._district_channel_repost(own, "kharkiv")
    assert "Куп'янськ" in aw._chron_src(own, "kharkiv")
    # another district channel: unsure of the original source -> no parentheses
    iz = dict(kup, feed_id="tg-izium-mva", publisher="Telegram-канал Ізюмської міської військової адміністрації")
    assert aw._chron_src(iz, "kharkiv") == ""
    # a real city/OVA copy in the same group wins
    syn = dict(kup, feed_id="tg-synegubov", publisher="Олег Синєгубов")
    assert aw._chron_src({"_members": [kup, syn]}, "kharkiv") == "начальник Харківської ОВА Олег Синєгубов"


def test_missing_synthetic_images_dropped(tmp_path):
    base = "https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/img/"
    (tmp_path / "kharkiv-primary" / "img").mkdir(parents=True)
    (tmp_path / "kharkiv-primary" / "img" / "aaaaaaaaaaaaaaaaaaaa.jpg").write_bytes(b"x")
    row = aw._synthetic_row("t", "l", datetime(2026, 12, 16, tzinfo=UTC),
                            f'<p>Текст</p>\n<p><img src="{base}aaaaaaaaaaaaaaaaaaaa.jpg" alt=""/></p>\n'
                            f'<p><img src="{base}bbbbbbbbbbbbbbbbbbbb.jpg" alt=""/></p>',
                            "Текст", base + "bbbbbbbbbbbbbbbbbbbb.jpg", "", "", 0, "high", "summary")
    plain = {"content_html": f'<p><img src="{base}bbbbbbbbbbbbbbbbbbbb.jpg"/></p>', "lead_image": ""}
    aw.drop_missing_synthetic_images([row, plain], None, tmp_path, "kharkiv-primary")
    assert "aaaaaaaaaaaaaaaaaaaa.jpg" in row["content_html"]
    assert "bbbbbbbbbbbbbbbbbbbb.jpg" not in row["content_html"]
    assert row["lead_image"] == base + "aaaaaaaaaaaaaaaaaaaa.jpg"
    assert "bbbbbbbbbbbbbbbbbbbb.jpg" in plain["content_html"]  # ordinary rows untouched


# 23.12 Odesa: morning wave lost because a police tennis-court post matched «ракет» inside «ракетка»,
# and Lysak's «продовжив терор Одеси» was not recognised; «Бессарабія INFORM» became a place label.
def test_tennis_racket_is_not_a_missile_attack():
    t = "Тенісний корт, ракетка, однодумці та рідні"
    assert not aw._ATTACK_RE.search(t)
    assert not aw._ATTACK_RE.search("Поліцейські грали в теніс ракетками на корті")
    assert not any(name == "ракети" and re.search(rx, t, re.I) for name, rx in aw._WEAPON)
    assert not re.search(r"ракет(?!к)", t.lower())
    assert aw._ATTACK_RE.search("Росіяни атакували Одесу ракетами")
    assert any(name == "ракети" and re.search(rx, "удар ракетою", re.I) for name, rx in aw._WEAPON)


def test_enemy_terror_phrase_is_attack_report():
    assert aw._ATTACK_RE.search("Ворог продовжив терор Одеси")
    assert aw._ATTACK_RE.search("Росіяни продовжили терор Одеси")


def test_bessarabia_inform_outlet_is_not_strike_location():
    rx = next(rx for rx, acc, loc in aw.OBLAST_AREAS["odesa"] if acc == "Бессарабію")
    assert not re.search(rx, "Пошкоджено будинки. Передає “Бессарабія INFORM”.", re.I)
    assert not re.search(rx, "як пише «Бессарабія Інформ»", re.I)
    assert re.search(rx, "На Бессарабії внаслідок атаки пошкоджено склад", re.I)
    wave = [{"title": "Росіяни атакували південь області, пошкоджено будинки",
             "content_text": "Внаслідок атаки пошкоджено житлові будинки. Передає “Бессарабія INFORM”.",
             "_first_dt": kyiv(8, 0)}]
    assert aw.wave_location("odesa", wave, [])[0:2] != ("oblast", "Бессарабію")
    real = [{"title": "Росіяни атакували Бессарабію", "content_text": "На Бессарабії пошкоджено склад.",
             "_first_dt": kyiv(8, 0)}]
    assert aw.wave_location("odesa", real, [])[1] == "Бессарабію"
