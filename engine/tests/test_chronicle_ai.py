"""AI daily chronicle: mocked OpenAI calls (success, post-check failures, API error) and the repeated-sentence rule."""
from datetime import datetime, timezone

from newsfeed import attack_wave as aw

UTC = timezone.utc


def kyiv(h, m):
    return datetime(2026, 12, 16, h, m, tzinfo=aw.KYIV).astimezone(UTC)


def _events():
    rows = [
        (7, 22, "Ворог завдав удару КАБ по Київському району Харкова.", "начальник Харківської ОВА Олег Синєгубов", "Київський"),
        (8, 31, "Ворог атакував Київський район Харкова двома ракетами.", "Харківський міський голова Ігор Терехов", "Київський"),
        (12, 1, "Ворожий «шахед» влучив у багатоповерховий будинок у Немишлянському районі Харкова.", "Харківський міський голова Ігор Терехов", "Немишлянський"),
        (12, 14, "«Шахед» атакував багатоповерховий житловий будинок у Салтівському районі Харкова.", "Харківський міський голова Ігор Терехов", "Салтівський"),
        (14, 46, "Ворог атакував Холодногірський район Харкова двома «бандеролями».", "Харківський міський голова Ігор Терехов", "Холодногірський"),
        (17, 39, "Ворожий «шахед» завдав удару по Київському району Харкова.", "Харківський міський голова Ігор Терехов", "Київський"),
    ]
    out = []
    for i, (h, m, line, src, d) in enumerate(rows):
        rep = {"key": f"L{i}", "feed_id": "tg-terekhov", "title": line, "content_text": line}
        out.append({"dt": kyiv(h, m), "line": line, "src": src, "district": d, "rep": rep, "approx": "",
                    "injured": False, "dead": False})
    return out


GOOD = """16 грудня внаслідок обстрілів Харкова загинули троє людей, щонайменше 26 людей дістали поранень, серед них — троє дітей. Про загиблих повідомила Харківська ОВА, про поранених у Харкові — поліція Харківщини.

О 07:22 начальник Харківської ОВА Олег Синєгубов повідомив про удар керованою авіабомбою по Київському району Харкова. О 08:31 міський голова Ігор Терехов повідомив, що ворог атакував Київський район двома ракетами, а згодом район знову опинився під ударом ворожого «шахеда». Рятувальники працювали на місцях влучань, комунальні служби допомагали мешканцям пошкоджених будинків і прибирали уламки з дворів та вулиць міста.

О 12:01 міський голова повідомив про влучання ворожого «шахеда» у багатоповерховий будинок у Немишлянському районі, а о 12:14 — про атаку ще одного «шахеда» на багатоповерховий житловий будинок у Салтівському районі. У будинках було пошкоджено квартири, вікна та балкони, на місцях працювали рятувальники і медики, які допомагали людям вибратися з пошкоджених помешкань та оглядали мешканців.

О 14:46 Ігор Терехов повідомив, що ворог атакував Холодногірський район двома «бандеролями». Унаслідок удару було пошкоджено житлові будинки та автомобілі, на місці працювали екстрені служби, а правоохоронці фіксували наслідки чергового обстрілу житлових кварталів міста протягом дня.

О 17:39 міський голова повідомив про удар ворожого «шахеда» по Київському району Харкова. На місці влучання працювали рятувальники, які перевіряли будинки та прилеглу територію, а містянам радили не нехтувати сигналами повітряної тривоги і проходити в укриття під час небезпеки.

Підсумок дня: загинули троє людей, щонайменше 26 людей дістали поранень, серед них — троє дітей."""

BAD = "Короткий текст без підсумку."

POOL = [
    {"key": "L90", "feed_id": "tg-synegubov", "publisher": "tg-synegubov",
     "title": "Загалом наразі відомо про 23 постраждалих внаслідок ворожого обстрілу Харкова",
     "content_text": "Загалом наразі відомо про 23 постраждалих внаслідок ворожого обстрілу Харкова.\nСеред них — одна дитина.\nНа жаль, троє людей загинули.",
     "published_at": kyiv(14, 25).strftime("%Y-%m-%d %H:%M:%S"), "extraction_status": "ok", "skip_reason": ""},
    {"key": "L91", "feed_id": "tg-police", "publisher": "tg-police",
     "title": "Внаслідок обстрілів Харкова є загиблі та постраждалі",
     "content_text": "Попередньо, вибухових поранень та гострої реакції на стрес отримали щонайменше 26 людей, серед яких троє дітей віком 4 місяці, 12 та 17 років.",
     "published_at": kyiv(19, 14).strftime("%Y-%m-%d %H:%M:%S"), "extraction_status": "ok", "skip_reason": ""},
]
D0 = datetime(2026, 12, 16, 0, 0, tzinfo=aw.KYIV)
START = datetime(2026, 12, 16, 20, 0, tzinfo=aw.KYIV)


def _setup(monkeypatch):
    monkeypatch.setenv("CHRONICLE_AI_TEST", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    aw._CHRON_AI_MEM.clear()


def _build():
    return aw.build_chronicle_article("kharkiv-primary", "kharkiv", D0.date(), _events(), POOL, D0, START,
                                      "Хроніка обстрілів за 16 грудня.", None)


def test_ai_success(monkeypatch):
    _setup(monkeypatch)
    calls = []

    def fake(prompt):
        calls.append(prompt)
        return GOOD

    monkeypatch.setattr(aw, "_chron_ai_call", fake)
    body = _build()
    assert body and body.startswith("<p>16 грудня") and "Підсумок дня" in body
    assert len(calls) == 1
    assert "gpt" not in body


def test_postcheck_fails_three_times_then_fallback(monkeypatch):
    _setup(monkeypatch)
    calls = []

    def fake(prompt):
        calls.append(prompt)
        return BAD

    monkeypatch.setattr(aw, "_chron_ai_call", fake)
    assert _build() is None
    assert len(calls) == 3


def test_api_error_falls_back(monkeypatch):
    _setup(monkeypatch)

    def boom(prompt):
        raise OSError("network")

    monkeypatch.setattr(aw, "_chron_ai_call", boom)
    assert _build() is None


def test_closing_summary_is_exempt_from_repeated_sentence_check():
    body = "\n".join(f"<p>{p}</p>" for p in GOOD.split("\n\n"))
    source = GOOD + " 07:22 08:31 12:01 12:14 14:46 17:39"
    tot = {"inj": 26, "dead": 3, "child": 3}
    probs = aw.chronicle_ai_postcheck(body, source, "Підсумок дня: загинули троє людей, щонайменше 26 людей дістали поранень.", tot, 6)
    assert not any(p.startswith("repeated sentence") for p in probs), probs
    # a repetition inside the body is still caught
    paras = GOOD.split("\n\n")
    paras.insert(2, paras[1])
    body2 = "\n".join(f"<p>{p}</p>" for p in paras)
    probs2 = aw.chronicle_ai_postcheck(body2, source, "", tot, 6)
    assert any(p.startswith("repeated sentence") for p in probs2)


def test_closing_summary_totals_must_match():
    bad_tail = GOOD.replace("Підсумок дня: загинули троє людей, щонайменше 26 людей", "Підсумок дня: загинули троє людей, 23 людей")
    body = "\n".join(f"<p>{p}</p>" for p in bad_tail.split("\n\n"))
    probs = aw.chronicle_ai_postcheck(body, GOOD + " 23", "", {"inj": 26, "dead": 3, "child": 3}, 6)
    assert any("summary missing injured 26" in p for p in probs), probs
