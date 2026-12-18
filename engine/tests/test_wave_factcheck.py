"""Mandatory AI fact-check gate for wave summaries and the 20:00 AI chronicle; alert-banner image filter."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from newsfeed import attack_wave as aw

UTC = timezone.utc


def _wave():
    base = datetime(2026, 12, 16, 6, 0, tzinfo=UTC)
    items = []
    data = [
        (0, "tg-terekhov", "Ворог атакував Київський район Харкова",
         "Ворог атакував безпілотниками Київський район Харкова. Постраждали двоє людей, пошкоджено житловий будинок."),
        (10, "tg-terekhov", "Удар по Немишлянському району Харкова",
         "БпЛА влучив у багатоповерховий будинок у Немишлянському районі Харкова, виникла пожежа."),
        (20, "tg-synegubov", "Удар по Салтівському району Харкова",
         "Ворожий дрон атакував Салтівський район Харкова, пошкоджено вікна у житлових будинках."),
        (35, "tg-dsns", "Рятувальники працюють на місцях ударів",
         "Рятувальники ДСНС працюють на місцях влучань у Харкові, розбирають завали та гасять пожежу."),
    ]
    for i, (m, fid, t, txt) in enumerate(data):
        d = base + timedelta(minutes=m)
        items.append({"key": f"L{i}", "title": t, "content_text": txt, "published_at": d.isoformat(), "feed_id": fid,
                      "_first_dt": d, "canonical_url": f"https://t.me/{fid}/{i}",
                      "_members": [{"key": f"L{i}", "title": t, "content_text": txt, "published_at": d.isoformat(),
                                    "feed_id": fid, "canonical_url": f"https://t.me/{fid}/{i}"}]})
    return aw.split_waves(items)[0]


def _emit_rows(wave):
    emit = aw.summary_schedule(wave)[0][0]
    return aw.summaries_for("kharkiv", "kharkiv-primary", [wave], emit + timedelta(minutes=5))


@pytest.fixture(autouse=True)
def _reset_hook():
    yield
    aw.set_fact_checker(None)
    aw._LLM_CACHE.clear()


def test_fixture_wave_emits_summary_without_gate():
    rows = _emit_rows(_wave())
    assert len(rows) == 1


def test_factcheck_pass_publishes_summary():
    seen = []

    def ok(kind, title, body, sources):
        seen.append((kind, sources))
        return {"pass": True, "issues": []}

    aw.set_fact_checker(ok)
    rows = _emit_rows(_wave())
    assert len(rows) == 1 and rows[0]["title"].startswith("Підсумок атаки")
    assert seen and seen[0][0] == "wave"
    assert "Немишлянському" in seen[0][1] and "tg-dsns" in seen[0][1]


def test_factcheck_rejects_mixed_city_oblast_casualties_drops_summary():
    # like 17.12 wave 1438: Kupiansk (с. Плоске) casualties attributed to Kyivskyi district of Kharkiv
    aw.set_fact_checker(lambda kind, title, body, sources: json.dumps(
        {"pass": False, "issues": ["загиблого з с. Плоске Куп'янського району приписано Київському району Харкова"]}))
    assert _emit_rows(_wave()) == []
    assert aw.build_summary("kharkiv", _wave(), None) is None


def test_factcheck_reject_then_regeneration_passes(monkeypatch):
    calls = []

    def checker(kind, title, body, sources):
        calls.append(body)
        return {"pass": len(calls) > 1, "issues": [] if len(calls) > 1 else ["вигадка"]}

    fixed = ("Підсумок атаки: БпЛА атакували Харків", "<p>" + "Виправлений текст. " * 40 + "</p>")
    monkeypatch.setattr(aw, "_llm_summary", lambda *a, **k: fixed if k.get("feedback") else None)
    aw.set_fact_checker(checker)
    got = aw.build_summary("kharkiv", _wave(), None)
    assert got == fixed and len(calls) == 2


def test_factcheck_reject_regeneration_still_fails_drops(monkeypatch):
    monkeypatch.setattr(aw, "_llm_summary", lambda *a, **k: ("Підсумок атаки: x", "<p>" + "Знову вигадка. " * 40 + "</p>")
                        if k.get("feedback") else None)
    aw.set_fact_checker(lambda *a: {"pass": False, "issues": ["вигадка"]})
    assert aw.build_summary("kharkiv", _wave(), None) is None
    assert _emit_rows(_wave()) == []


@pytest.mark.parametrize("mode", ["error", "invalid_json", "bad_shape"])
def test_factcheck_api_error_or_invalid_json_fails_closed(mode):
    def checker(kind, title, body, sources):
        if mode == "error":
            raise OSError("network")
        if mode == "invalid_json":
            return "not json at all"
        return {"passed": "yes"}

    aw.set_fact_checker(checker)
    assert aw.build_summary("kharkiv", _wave(), None) is None
    assert _emit_rows(_wave()) == []


def test_production_without_api_key_fails_closed(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("WAVE_FACTCHECK", raising=False)
    assert aw.fact_check_active()
    assert aw.build_summary("kharkiv", _wave(), None) is None


def test_filler_phrase_rejected_without_ai_call():
    called = []
    aw.set_fact_checker(lambda *a: called.append(1) or {"pass": True, "issues": []})
    ok, issues = aw.run_fact_check("wave", "Підсумок атаки", "<p>Удар.</p><p>Наслідки та робота служб. "
                                   "Інформації про роботу служб у наведених даних немає.</p>", "src")
    assert not ok and not called


def test_cached_summary_is_only_reused_after_factcheck(tmp_path):
    from newsfeed import store

    c = store.connect(str(tmp_path / "c.db"))
    wave = _wave()
    aw.set_fact_checker(lambda *a: {"pass": False, "issues": ["x"]})
    assert aw.build_summary("kharkiv", wave, c) is None
    rows = c.execute("SELECT key FROM wave_summaries").fetchall() if c.execute(
        "SELECT name FROM sqlite_master WHERE name='wave_summaries'").fetchone() else []
    assert not [r for r in rows if str(r[0]).startswith("fc1:")]
    aw.set_fact_checker(lambda *a: {"pass": True, "issues": []})
    assert aw.build_summary("kharkiv", wave, c) is not None
    # a later API failure does not matter for an already verified, frozen summary
    aw.set_fact_checker(lambda *a: (_ for _ in ()).throw(OSError("down")))
    assert aw.build_summary("kharkiv", wave, c) is not None


def test_published_1438_filler_summary_not_reemitted(tmp_path):
    wave = _wave()
    emit = aw.summary_schedule(wave)[0][0]
    wid = aw.wave_id_for("kharkiv", wave)
    body = ("<p>17.12.2026 з 14:38 до 14:48 російські війська атакували Київський район Харкова БпЛА. За останніми "
            "даними, загинула одна людина та постраждала одна людина.</p><p>Київський район, близько 14:48. Російський "
            "FPV-дрон ударив по вулиці Жилярді, коли дорогою їхали цивільні автомобілі; вибух пролунав за кілька метрів "
            "від дороги. Відео з автомобільного реєстратора опублікував харківський адвокат.</p>"
            "<p>Наслідки та робота служб. Інформації про роботу служб у наведених даних немає.</p>")
    d = tmp_path / "kharkiv-primary"
    d.mkdir()
    (d / "news_feed.xml").write_text(
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>'
        "<title>Підсумок атаки: БпЛА вдарили по Київському району Харкова</title><link>"
        f"{aw.SITE}/wave/{wid}/summary</link><content:encoded>" + body.replace("<", "&lt;").replace(">", "&gt;")
        + "</content:encoded></item></channel></rss>", encoding="utf-8")
    rows = aw.summaries_for("kharkiv", "kharkiv-primary", [wave], emit + timedelta(minutes=5), None, None, tmp_path)
    assert rows == []


def test_alert_banner_excluded_from_wave_photos(monkeypatch):
    wave = _wave()
    wave[0]["lead_image"] = "https://nakypilo.ua/wp-content/uploads/2025/01/Alert-1024x324.png"
    wave[1]["lead_image"] = "https://example.com/photos/strike-1.jpg"
    wave[2]["images_json"] = json.dumps(["https://example.com/banners/tryvoha.png",
                                         "https://example.com/photos/strike-2-1024x683.jpg"])
    monkeypatch.setattr(aw, "_mirror_one", lambda u: u)
    imgs = aw._mirror_images(wave)
    assert imgs and all("Alert" not in u and "tryvoha" not in u for u in imgs)
    assert any("strike" in u for u in imgs)
    assert aw.is_alert_banner("https://x/Alert-1024x324.png")
    assert not aw.is_alert_banner("https://x/strike-2-1024x683.jpg")


# ------------------------------------------------------------------ 20:00 chronicle
def _chron_events():
    rows = [
        (7, 22, "Ворог завдав удару КАБ по Київському району Харкова.", "Київський"),
        (8, 31, "Ворог атакував Київський район Харкова двома ракетами.", "Київський"),
        (12, 1, "Ворожий «шахед» влучив у багатоповерховий будинок у Немишлянському районі Харкова.", "Немишлянський"),
        (12, 14, "«Шахед» атакував багатоповерховий житловий будинок у Салтівському районі Харкова.", "Салтівський"),
        (14, 46, "Ворог атакував Холодногірський район Харкова двома «бандеролями».", "Холодногірський"),
        (17, 39, "Ворожий «шахед» завдав удару по Київському району Харкова.", "Київський"),
    ]
    out = []
    for i, (h, m, line, d) in enumerate(rows):
        dt = datetime(2026, 12, 16, h, m, tzinfo=aw.KYIV).astimezone(UTC)
        rep = {"key": f"L{i}", "feed_id": "tg-terekhov", "title": line, "content_text": line,
               "published_at": dt.strftime("%Y-%m-%d %H:%M:%S")}
        out.append({"dt": dt, "line": line, "src": "Харківський міський голова Ігор Терехов", "district": d, "rep": rep})
    return out


GOOD = """16 грудня внаслідок обстрілів Харкова загинули троє людей, щонайменше 26 людей дістали поранень, серед них — троє дітей. Про загиблих повідомила Харківська ОВА, про поранених у Харкові — поліція Харківщини.

О 07:22 начальник Харківської ОВА Олег Синєгубов повідомив про удар керованою авіабомбою по Київському району Харкова. О 08:31 міський голова Ігор Терехов повідомив, що ворог атакував Київський район двома ракетами, а згодом район знову опинився під ударом ворожого «шахеда». Рятувальники працювали на місцях влучань, комунальні служби допомагали мешканцям пошкоджених будинків і прибирали уламки з дворів та вулиць міста.

О 12:01 міський голова повідомив про влучання ворожого «шахеда» у багатоповерховий будинок у Немишлянському районі, а о 12:14 — про атаку ще одного «шахеда» на багатоповерховий житловий будинок у Салтівському районі. У будинках було пошкоджено квартири, вікна та балкони, на місцях працювали рятувальники і медики, які допомагали людям вибратися з пошкоджених помешкань та оглядали мешканців.

О 14:46 Ігор Терехов повідомив, що ворог атакував Холодногірський район двома «бандеролями». Унаслідок удару було пошкоджено житлові будинки та автомобілі, на місці працювали екстрені служби, а правоохоронці фіксували наслідки чергового обстрілу житлових кварталів міста протягом дня.

О 17:39 міський голова повідомив про удар ворожого «шахеда» по Київському району Харкова. На місці влучання працювали рятувальники, які перевіряли будинки та прилеглу територію, а містянам радили не нехтувати сигналами повітряної тривоги і проходити в укриття під час небезпеки.

Підсумок дня: загинули троє людей, щонайменше 26 людей дістали поранень, серед них — троє дітей."""

POOL = [
    {"key": "L91", "feed_id": "tg-police", "publisher": "tg-police",
     "title": "Внаслідок обстрілів Харкова є загиблі та постраждалі",
     "content_text": "Попередньо, вибухових поранень та гострої реакції на стрес отримали щонайменше 26 людей, серед яких троє дітей віком 4 місяці, 12 та 17 років. На жаль, троє людей загинули.",
     "published_at": datetime(2026, 12, 16, 19, 14, tzinfo=aw.KYIV).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
     "extraction_status": "ok", "skip_reason": ""},
]


def _chron(monkeypatch, gen, checker):
    monkeypatch.setenv("CHRONICLE_AI_TEST", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    aw._CHRON_AI_MEM.clear()
    monkeypatch.setattr(aw, "_chron_ai_call", gen)
    aw.set_fact_checker(checker)
    d0 = datetime(2026, 12, 16, 0, 0, tzinfo=aw.KYIV)
    start = datetime(2026, 12, 16, 20, 0, tzinfo=aw.KYIV)
    return aw.build_chronicle_article("kharkiv-primary", "kharkiv", d0.date(), _chron_events(), POOL, d0, start,
                                      "Хроніка обстрілів за 16 грудня.", None)


def test_chronicle_factcheck_pass(monkeypatch):
    kinds = []
    body = _chron(monkeypatch, lambda p: GOOD, lambda kind, *a: kinds.append(kind) or {"pass": True, "issues": []})
    assert body and "Підсумок дня" in body and kinds == ["chronicle"]


def test_chronicle_factcheck_reject_then_retry_passes(monkeypatch):
    prompts, checks = [], []

    def gen(p):
        prompts.append(p)
        return GOOD

    def checker(kind, title, body, sources):
        checks.append(sources)
        return {"pass": len(checks) > 1, "issues": [] if len(checks) > 1 else ["місце не збігається"]}

    body = _chron(monkeypatch, gen, checker)
    assert body and len(prompts) == 2 and "ФАКТЧЕКІНГ" in prompts[1] and "місце не збігається" in prompts[1]
    assert "Немишлянському" in checks[0]


def test_chronicle_factcheck_reject_twice_falls_back_to_template(monkeypatch):
    body = _chron(monkeypatch, lambda p: GOOD, lambda *a: {"pass": False, "issues": ["вигадка"]})
    assert body is None  # caller keeps the deterministic line-list chronicle


def test_chronicle_factcheck_error_falls_back_to_template(monkeypatch):
    def boom(*a):
        raise OSError("down")

    assert _chron(monkeypatch, lambda p: GOOD, boom) is None
    assert _chron(monkeypatch, lambda p: GOOD, lambda *a: "{bad json") is None
