import re
"""29.12.2026 Kharkiv chronicle: keep confirmed attacks, merge updates by place, keep dates."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from newsfeed import attack_wave as aw
from newsfeed import chronicle_attacks as atk

KYIV = ZoneInfo("Europe/Kyiv")
UTC = timezone.utc


def _post(pid, hhmm, feed, text, day="2026-12-29", url=""):
    local = datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=KYIV)
    return {
        "id": pid,
        "published_at": local.astimezone(UTC).isoformat(),
        "feed_id": feed,
        "title": text.split(".")[0],
        "content_text": text,
        "source_url": url or f"https://t.me/example/{pid}",
        "publisher": feed,
        "extraction_status": "ok",
    }


def _cluster(post, line=None, district=""):
    return {
        "dt": aw._item_dt(post),
        "line": line or post["content_text"],
        "rep": post,
        "district": district,
        "src": "",
        "official": True,
        "injured": False,
        "dead": False,
        "approx": "",
    }


def test_kyivskyi_updates_stay_with_kyivskyi_not_liubotyn():
    p1915 = _post(6952, "19:15", "tg-terekhov",
                  "Зафіксовано влучання во ворожого реактивного дрону у Київському районі міста. Наслідки уточнюємо.")
    p1943 = _post(6957, "19:43", "tg-terekhov",
                  "Влучання біля приватного будинку, є двоє постраждалих з гострою реакцією на стрес.")
    p1946 = _post(6958, "19:46", "tg-terekhov",
                  "На дану хвилину відомо вже про трьох постраждалих.")
    p1949 = _post(6959, "19:49", "tg-synegubov",
                  "Окупанти завдали удару БпЛА по Люботину. Попередньо, внаслідок атаки четверо людей зазнали гострої реакції на стрес: жінки 78 і 53 років, 56-річний чоловік і 12-річна дитина.")
    p1959 = _post(6963, "19:59", "tg-synegubov",
                  "40-річна жінка, 64-річний чоловік та 50-річна жінка постраждали в Київському районі внаслідок удару ворожого дрону. Всім надається медична допомога.")
    kyiv = _cluster(
        p1915,
        "Зафіксовано влучання во ворожого реактивного дрону у Київському районі міста. Згодом (о 19:43) уточнили: Влучання біля приватного будинку, є двоє постраждалих з гострою реакцією на стрес.",
        "Київський",
    )
    kyiv["rep"] = dict(p1915)
    kyiv["rep"]["_members"] = [p1915, p1943, p1946]
    liub = _cluster(
        p1949,
        "Окупанти завдали удару БпЛА по Люботину. Згодом (о 19:59) уточнили: 40-річна жінка, 64-річний чоловік та 50-річна жінка постраждали в Київському районі внаслідок удару ворожого дрону.",
    )
    liub["rep"] = dict(p1949)
    liub["rep"]["_members"] = [p1949]
    liub["merged_reps"] = [p1959]
    day = datetime(2026, 12, 29).date()
    start = datetime(2026, 12, 29, 20, 0, tzinfo=KYIV)
    out = atk.reconcile([kyiv, liub], [p1915, p1943, p1946, p1949, p1959], "kharkiv", day, start)
    by_time = {c["dt"].astimezone(KYIV).strftime("%H:%M"): c for c in out}
    k = by_time["19:15"]
    l = by_time["19:49"]
    assert "Люботин" not in k["line"]
    assert "Київськ" in k["line"]
    assert "приватного будинку" in k["line"]
    assert "трьох" in k["line"] or "троє" in k["line"] or "40-річна" in k["line"]
    assert "двоє постраждалих" not in k["line"]
    assert k["line"].count("повідомили:") <= 1
    assert "19:59" in k["line"]
    assert "Люботин" in l["line"]
    assert "Київськ" not in l["line"]
    assert "четверо" in l["line"]
    facts = atk.writer_facts(out, "kharkiv")
    assert "опубліковано 19:43" in facts
    assert "опубліковано 19:46" in facts
    assert "опубліковано 19:59" in facts


def test_non_attacks_are_excluded_but_strikes_stay():
    aid = _cluster(_post(6911, "16:03", "tg-izium-mva",
                         "До 43 тисяч гривень для постраждалих від війни: Естонська рада розширила географію програми. Представництво Естонської ради у справах біженців в Україні продовжує програму відновлення засобів до існування."))
    gun = _cluster(_post(6865, "14:03", "tg-zolochiv",
                         "Богодухівський напрямок Оператори БПЛА 105 бригади ТРО знищили ворожу гармату Д-30."))
    drones = _cluster(_post(6102, "12:47", "tg-zolochiv",
                            "Золочівський напрямок Зенітники 57 бригади знищили два ворожих БПЛА на оптоволокні.",
                            day="2026-12-27"))
    strike = _cluster(_post(6952, "19:15", "tg-terekhov",
                            "Зафіксовано влучання ворожого реактивного дрону у Київському районі міста."))
    derhachi = _cluster(_post(6850, "13:19", "tg-derhachi-mva",
                              "Унаслідок російського удару по об’єкту енергетичної інфраструктури місто Дергачі та навколишні населені пункти залишилися без електропостачання."))
    assert atk.non_attack_reason(aid) == "aid"
    assert atk.non_attack_reason(gun) == "frontline"
    assert atk.non_attack_reason(drones) == "frontline"
    assert atk.non_attack_reason(strike) == ""
    assert atk.non_attack_reason(derhachi) == ""


def test_headline_is_not_cut_mid_phrase():
    long = ("До 43 тисяч гривень для постраждалих від війни: Естонська рада розширила географію програми "
            "Представництво Естонської ради у справах біженців в Україні")
    short = atk.complete_headline(long, 80)
    assert "…" not in short and "..." not in short
    assert not short.endswith("Представництво")
    assert short.endswith("війни") or ":" not in short or len(short) <= 80
    day = datetime(2026, 12, 29).date()
    title = aw.apply_daily_title_variant(
        "Головне за день у Харкові 29 грудня: " + long, "kharkiv", day)
    assert "…" not in title and "..." not in title


def test_novopavlivka_keeps_previous_day_date():
    from datetime import date
    day = date(2026, 12, 27)
    d = _post(6017, "08:21", "tg-dsns",
              "Унаслідок влучання БпЛА по території приватного домоволодіння у с. Новопавлівка Барвінківської громади зруйновано житловий будинок.",
              day="2026-12-27")
    upd = _post(6084, "11:05", "tg-prokuratura",
                "За даними слідства, 26 грудня орієнтовно о 22:10 російські військові завдали удару по селу Новопавлівка Барвінківської громади Ізюмського району. Загинули двоє людей.",
                day="2026-12-27")
    prefix = aw._lr_date_prefix(d, [upd], day)
    assert prefix and prefix.startswith("26 грудня")
    assert "22:10" in prefix


def test_rejection_chain_repairs_then_keeps_attacks(monkeypatch):
    """Mocked checker: a bad total is repaired; attacks stay; events-only is not the first fallback."""
    calls = []

    def checker(kind, title, body, sources):
        calls.append(body)
        plain = title + " " + aw._plain(body)
        if "…" in title or "..." in title:
            return {"pass": False, "issues": ["Заголовок обривається"]}
        if "Підсумок дня" in plain and "5" in plain:
            return {"pass": False, "issues": ["Підсумок про п’ятьох поранених не підтверджений"]}
        if "приписані Люботину" in plain:
            return {"pass": False, "issues": ["Постраждалі Київського району приписані Люботину"]}
        if "обстріл" in plain.lower() or "влучан" in plain.lower() or "удар" in plain.lower() or "Люботин" in plain:
            return {"pass": True, "issues": []}
        return {"pass": True, "issues": []}

    body = (
        "<p>Увечері зафіксовано влучання у Київському районі.</p>\n"
        "<p>О 19:49 повідомили: удар по Люботину, четверо людей зазнали гострої реакції на стрес.</p>\n"
        "<p>Підсумок дня: 5 людей дістали поранень.</p>"
    )
    issues = ["Підсумок про п’ятьох поранених не підтверджений"]
    repaired = atk.strip_unsupported_total(body, issues)
    assert "Підсумок дня: 5" not in repaired
    assert "Київськ" in repaired and "Люботин" in repaired

    cs = [
        {"line": "Зафіксовано влучання у Київському районі міста біля приватного будинку.", "district": "Київський",
         "rep": {"title": "Київський район", "content_text": "Київський район"}},
        {"line": "Окупанти завдали удару БпЛА по Люботину.", "district": "",
         "rep": {"title": "Люботин", "content_text": "Люботин"}},
    ]
    mixed = (
        "<p>О 19:15 повідомили: удар по Київському районі.</p>\n"
        "<p>О 19:49 повідомили: удар по Люботину, у Київському районі постраждали троє.</p>"
    )
    dropped, n = atk.drop_flagged_attack_paragraphs(
        mixed, ["Постраждалі Київського району приписані Люботину"], cs, "kharkiv")
    # If the checker names one place, only that attack paragraph may be removed, not every attack.
    assert n < 2
    title, verbatim = atk.verbatim_attacks_news(
        "kharkiv", datetime(2026, 12, 29).date(),
        [{"dt": datetime(2026, 12, 29, 19, 15, tzinfo=KYIV), "line": "Увечері влучання у Київському районі, постраждали троє.",
          "src": "", "rep": {}},
         {"dt": datetime(2026, 12, 29, 19, 49, tzinfo=KYIV), "line": "Удар по Люботину, четверо людей зазнали гострої реакції на стрес.",
          "src": "", "rep": {}}],
        [],
    )
    assert "…" not in title
    assert "Київськ" in verbatim and "Люботин" in verbatim
    aw.set_fact_checker(checker)
    try:
        ok, _ = aw.run_fact_check("daily", title, verbatim, "Київський район. Люботин.")
    finally:
        aw.set_fact_checker(None)
    assert ok


def _load_kharkiv(db, until):
    import sqlite3
    from datetime import timedelta
    from pathlib import Path
    if not Path(db).exists():
        import pytest
        pytest.skip("snapshot db is not on this machine")
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn = sqlite3.connect(":memory:")
    src.backup(conn)
    conn.row_factory = sqlite3.Row
    now = datetime.fromisoformat(until).replace(tzinfo=KYIV)
    pool = [d for d in aw.load_local(conn, now - timedelta(hours=16)) if (aw._item_dt(d) or now) <= now]
    news = [d for d in aw.load_local(conn, now.replace(hour=0, minute=0)) if (aw._item_dt(d) or now) <= now]
    return conn, now, pool, news


def test_rejection_chain_uses_verbatim_attacks_before_events_only(monkeypatch, caplog):
    import logging
    monkeypatch.setenv("CHRONICLE_AI", "0")
    conn, now, pool, news = _load_kharkiv("/workspace/chronicle-stale-2912/kharkiv.db", "2026-12-29T20:05:00")
    calls = []

    def checker(kind, title, body, sources):
        plain = title + " " + aw._plain(body)
        calls.append(plain)
        if "Люботин" in plain or "Київськ" in plain or "Сороків" in plain:
            # reject every full text (attacks together with the news lead); accept the attacks checked on their own
            if "Головні місцеві новини" in plain:
                return {"pass": False, "issues": ["Відомості про влучання біля приватного будинку прив'язані до 19:15"]}
            return {"pass": True, "issues": []}
        return {"pass": True, "issues": []}

    aw.set_fact_checker(checker)
    try:
        with caplog.at_level(logging.INFO):
            row = aw._chronicle_item_build("kharkiv-primary", "kharkiv", pool, now, {}, conn, news)
    finally:
        aw.set_fact_checker(None)
    assert row is not None
    body = row.get("content_html") or row.get("description") or ""
    assert "Київськ" in body or "Люботин" in body or "Сороків" in body
    assert "built " in caplog.text and "attacks" in caplog.text
    assert "…" not in (row.get("title") or "")


def test_events_only_only_after_attack_versions_fail(monkeypatch, caplog):
    import logging
    monkeypatch.setenv("CHRONICLE_AI", "0")
    conn, now, pool, news = _load_kharkiv("/workspace/chronicle-stale-2912/kharkiv.db", "2026-12-29T20:05:00")

    def checker(kind, title, body, sources):
        plain = title + " " + aw._plain(body)
        # every attack wording, including the verbatim official sentence of the Sorokivka strike
        if any(w in plain for w in ("Люботин", "Київськ", "Сороків", "Дергач", "FPV", "влучання", "удар")):
            return {"pass": False, "issues": ["атаки відхилено"]}
        return {"pass": True, "issues": []}

    aw.set_fact_checker(checker)
    try:
        with caplog.at_level(logging.INFO):
            row = aw._chronicle_item_build("kharkiv-primary", "kharkiv", pool, now, {}, conn, news)
    finally:
        aw.set_fact_checker(None)
    assert row is not None
    assert "0 attacks" in caplog.text
    body = row.get("content_html") or ""
    assert "Люботин" not in body


def test_writer_facts_carry_source_per_fact_and_parentheses_name_both_officials():
    conn, now, pool, news = _load_kharkiv("/workspace/chronicle-stale-2912/kharkiv.db", "2026-12-29T20:05:00")
    day = now.date()
    start = now.replace(hour=20, minute=0)
    captured = {}
    orig = atk.reconcile

    def hook(cs, pool_, family, day_, start_):
        out = orig(cs, pool_, family, day_, start_)
        captured["cs"] = out
        return out

    atk.reconcile = hook
    try:
        aw.set_fact_checker(lambda *a: {"pass": True, "issues": []})
        aw._chronicle_item_build("kharkiv-primary", "kharkiv", pool, now, {}, conn, news)
    finally:
        atk.reconcile = orig
        aw.set_fact_checker(None)
    facts = atk.writer_facts(captured["cs"], "kharkiv")
    age_lines = [ln for ln in facts.splitlines() if "40-річна жінка" in ln]
    assert age_lines and all("Синєгубов" in ln for ln in age_lines)
    ter = [ln for ln in facts.splitlines() if "приватного будинку, є двоє" in ln]
    assert ter and all("Терехов" in ln for ln in ter)
    kyiv = [c for c in captured["cs"] if c.get("district") == "Київський"]
    assert kyiv
    label = atk.merged_source_label(kyiv[0], "kharkiv")
    assert "Терехов" in label and "Синєгубов" in label


def test_odesa_fact_source_matches_channel_and_time():
    conn, now, pool, news = _load_kharkiv("/workspace/chronicle-stale-2912/odesa.db", "2026-12-29T20:05:00")
    captured = {}
    orig = atk.reconcile

    def hook(cs, pool_, family, day_, start_):
        out = orig(cs, pool_, family, day_, start_)
        captured["cs"] = out
        return out

    atk.reconcile = hook
    try:
        aw.set_fact_checker(lambda *a: {"pass": True, "issues": []})
        aw._chronicle_item_build("odesa-primary", "odesa", pool, now, {}, conn, news)
    finally:
        atk.reconcile = orig
        aw.set_fact_checker(None)
    seen = {}
    for c in captured.get("cs", []):
        for f in c.get("_facts") or []:
            p = f.get("post") or {}
            seen.setdefault(atk.hm(f["dt"]), set()).add(atk.fact_source_label(p, "odesa"))
    if "09:41" in seen:
        assert seen["09:41"] == {"начальник Одеської ОВА Олег Кіпер"}
    if "09:47" in seen:
        assert seen["09:47"] == {"Одеська обласна військова адміністрація"}
    if "13:00" in seen:
        assert seen["13:00"] == {"начальник Одеської ОВА Олег Кіпер"}
    if "13:01" in seen:
        assert seen["13:01"] == {"Одеська обласна військова адміністрація"}
    assert "09:41" in seen or "13:00" in seen


def test_fallback_puts_city_attacks_first_and_all_attacks_before_news(monkeypatch, caplog):
    import logging
    monkeypatch.setenv("CHRONICLE_AI", "0")
    conn, now, pool, news = _load_kharkiv("/workspace/chronicle-stale-2912/kharkiv.db", "2026-12-29T20:05:00")
    aw.set_fact_checker(lambda *a: {"pass": True, "issues": []})
    try:
        row = aw._chronicle_item_build("kharkiv-primary", "kharkiv", pool, now, {}, conn, news)
    finally:
        aw.set_fact_checker(None)
    body = row["content_html"]
    blocks_html = body[body.index("<p><strong>"):]
    i_liu = blocks_html.find("Люботин")
    i_kyiv = blocks_html.find("Київському районі")
    i_soro = blocks_html.find("Сороківк")
    i_der = blocks_html.find("Дергач")
    i_gas = blocks_html.find("Тарифи на розподіл газу")
    assert min(i_kyiv, i_soro, i_der, i_liu, i_gas) >= 0
    # Objectiv reverse-chronological layout: newest block first (19:49 Liubotyn -> 19:15 Kyivskyi -> 14:05 Sorokivka -> 13:19 Derhachi -> 09:11 gas)
    assert i_liu < i_kyiv < i_soro < i_der < i_gas


def test_oblast_heading_does_not_count_previous_day_deaths():
    from datetime import date
    day = date(2026, 12, 27)
    texts = ["27 грудня близько 00:50 російський безпілотник влучив у Миколаївці Другій: загинула 84-річна жінка. "
             "26 грудня орієнтовно о 22:10 удар по Новопавлівці: загинули 39-річна жінка та 47-річний чоловік."]
    assert aw._heading_mixes_previous_day("Внаслідок російських ударів загинули троє людей, ще двоє постраждали", texts, day)
    assert not aw._heading_mixes_previous_day("Внаслідок російських ударів загинули троє людей", ["27 грудня загинула жінка"], day)
    assert not aw._heading_mixes_previous_day("26 грудня загинули двоє людей", texts, day)


def test_legal_abbreviation_does_not_cut_sentence():
    sents = aw._sentences("Прокурор передав до суду обвинувальний акт за фактом умисного вбивства (ч. 1 ст. 115 КК України). Далі.")
    assert sents[0].endswith("КК України).")
    text = aw._verbatim_sentences({
        "title": "Задушив ременем і закопав біля дому: на Харківщині чоловіка судитимуть за вбивство знайомої",
        "content_text": "Задушив ременем і закопав біля дому: на Харківщині чоловіка судитимуть за вбивство знайомої. "
                         "Прокурор Чугуївської окружної прокуратури затвердив та передав до суду обвинувальний акт "
                         "стосовно 50-річного чоловіка за фактом умисного вбивства (ч. 1 ст. 115 КК України).",
    })
    assert "(ч. 1 ст. 115" in text
    assert not text.rstrip().endswith("(ч.")


def test_region_and_date_title_does_not_make_broken_heading():
    assert aw._dl_heading_from({"title": "Дніпропетровщина. 29 грудня"}) == ""
    assert aw._dl_heading_from({"title": "Харківщина: внаслідок російських ударів загинули троє людей"}).startswith("Внаслідок")


def test_joined_sentences_get_a_full_stop():
    assert atk.fix_joined_sentences("постраждали троє людей За даними слідства, 29 грудня") ==         "постраждали троє людей. За даними слідства, 29 грудня"


def test_heading_echo_is_removed():
    body = ("<h2>На Харківщині внаслідок влучання FPV-дрона в автомобіль постраждали троє людей</h2>\n"
            "<p>На Харківщині внаслідок влучання FPV-дрона в автомобіль постраждали троє людей. "
            "У селі Сороківка російський FPV-дрон влучив у цивільний автомобіль.</p>")
    out = atk.drop_heading_echo(body)
    assert out.count("На Харківщині внаслідок влучання FPV-дрона в автомобіль постраждали троє людей") == 1
    assert "Сороківка" in out


def _run_kh(monkeypatch, checker, caplog, db="/workspace/chronicle-stale-2912/kharkiv.db", region="kharkiv", until="2026-12-29T20:05:00"):
    import logging
    monkeypatch.setenv("CHRONICLE_AI", "0")
    conn, now, pool, news = _load_kharkiv(db, until)
    aw.set_fact_checker(checker)
    try:
        with caplog.at_level(logging.INFO):
            row = aw._chronicle_item_build(region + "-primary", region, pool, now, {}, conn, news)
    finally:
        aw.set_fact_checker(None)
    return row


def test_news_defect_does_not_remove_attacks(monkeypatch, caplog):
    def checker(kind, title, body, sources):
        plain = title + " " + aw._plain(body)
        has_attack = any(w in plain for w in ("Люботин", "Київськ", "Сороків", "Дергач"))
        if has_attack and "Головні місцеві новини" in plain:
            return {"pass": False, "issues": ["новина обірвана"]}
        if not has_attack and "повідомили" in plain:
            return {"pass": False, "issues": ["новина обірвана"]}
        return {"pass": True, "issues": []}
    row = _run_kh(monkeypatch, checker, caplog)
    assert row is not None
    body = row.get("content_html") or ""
    assert "Київськ" in body and "Люботин" in body and "Сороків" in body and "Дергач" in body
    assert "step=events-only" not in caplog.text


def test_one_bad_attack_does_not_remove_others(monkeypatch, caplog):
    def checker(kind, title, body, sources):
        plain = title + " " + aw._plain(body)
        if "Люботин" in plain:
            return {"pass": False, "issues": ["Люботин: хибна деталь"]}
        if "Головні місцеві новини" in plain and any(w in plain for w in ("Київськ", "Сороків", "Дергач")):
            return {"pass": False, "issues": ["повний текст відхилено"]}
        return {"pass": True, "issues": []}
    row = _run_kh(monkeypatch, checker, caplog)
    assert row is not None
    body = row.get("content_html") or ""
    assert "Київськ" in body and "Сороків" in body and "Дергач" in body
    assert "Люботин" not in body
    assert "step=events-only" not in caplog.text


def test_checker_error_does_not_publish_unchecked_text(monkeypatch, caplog):
    def checker(kind, title, body, sources):
        raise TimeoutError("checker timeout")
    row = _run_kh(monkeypatch, checker, caplog)
    assert row is None


def _capture_clusters(db, region):
    from pathlib import Path
    import pytest
    if not Path(db).exists():
        pytest.skip("snapshot db is not on this machine")
    conn, now, pool, news = _load_kharkiv(db, "2026-12-29T20:05:00")
    cap = {}
    orig = atk.reconcile

    def hook(cs, pool_, family, day, start):
        out = orig(cs, pool_, family, day, start)
        cap["cs"] = out
        return out

    atk.reconcile = hook
    aw.set_fact_checker(lambda *a: {"pass": True, "issues": []})
    try:
        aw._chronicle_item_build(region + "-primary", region, pool, now, {}, conn, news)
    finally:
        atk.reconcile = orig
        aw.set_fact_checker(None)
    return cap.get("cs", []), now


def test_dnipro_11_injured_source_is_ova_head_only():
    cs, now = _capture_clusters("/workspace/chronicle-stale-2912/dnipro.db", "dnipro")
    hit = [c for c in cs if "11 людей" in (c.get("line") or "")]
    assert hit
    label = atk.merged_source_label(hit[0], "dnipro")
    assert "Ганжа" in label
    assert "прокуратур" not in label.lower() and "ДСНС" not in label


def test_odesa_0941_and_1300_are_credited_to_ova_head():
    cs, now = _capture_clusters("/workspace/chronicle-stale-2912/odesa.db", "odesa")
    by_time = {atk.hm(c["dt"]): atk.merged_source_label(c, "odesa") for c in cs}
    assert "Кіпер" in by_time.get("09:41", "")
    assert "Кіпер" in by_time.get("13:00", "")
    # «Реактивний БПЛА в морі» is a threat notice without consequences: the junk filter drops it (30.12)
    assert not [c for c in cs if "БПЛА в морі" in (c.get("line") or "")]


def test_split_headline_is_one_complete_sentence_not_cut_in_time():
    c = {"dt": datetime(2026, 12, 29, 19, 15, tzinfo=KYIV),
         "line": "Зафіксовано влучання ворожого реактивного дрону у Київському районі міста біля приватного будинку. "
                  "О 19:59 повідомили, що 40-річна жінка, 64-річний чоловік та 50-річна жінка постраждали в Київському районі.",
         "rep": {}, "src": ""}
    t = atk.attack_headline(c, "kharkiv", datetime(2026, 12, 29).date())
    assert not re.search(r"\b\d{1,2}$|\b\d{1,2}:$|\.\s*О\s*\d{1,2}", t), t
    assert "приватного будинку" in t
