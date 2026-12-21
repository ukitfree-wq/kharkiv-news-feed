"""21.12.2026 daily digest presentation: rotating roundup title openers (7 variants per region, never the same on two
consecutive days, always a roundup framing) and thematic <h2> sections after the intro lead. Small synthetic sets and
today's (21.12) Kharkiv / Odesa digest examples only."""
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from newsfeed import attack_wave as aw
from newsfeed import store

UTC = timezone.utc
FAMS = ["kharkiv", "odesa", "dnipro"]


def _opener_of(title: str, fam: str, day: date) -> str:
    return next((p for p in aw.daily_title_prefixes(fam, day) if title.startswith(p)), "")


# ------------------------------------------------------------------ title openers
@pytest.mark.parametrize("fam", FAMS)
def test_seven_openers_per_region(fam):
    opts = aw.DAILY_OPENERS[fam]
    assert len(opts) == 7 and len(set(opts)) == 7
    day = date(2026, 12, 21)
    prefixes = aw.daily_title_prefixes(fam, day)
    assert len(prefixes) == 7
    for p in prefixes:
        assert "21 грудня" in p and p.endswith(": ")
        # roundup framing, never bare headlines
        assert re.search(r"головн|підсумк|чим жила|зведення|що сталося|за день", p, re.I), p


@pytest.mark.parametrize("fam", FAMS)
def test_consecutive_days_never_repeat_opener_and_all_variants_used(fam):
    start = date(2026, 12, 1)
    seq = []
    for i in range(35):
        d = start + timedelta(days=i)
        p = aw.daily_title_prefix(fam, d)
        seq.append(aw.DAILY_OPENERS[fam].index(next(o for o in aw.DAILY_OPENERS[fam]
                                                    if o.format(d=f"{d.day} {aw.MONTHS_GEN[d.month - 1]}") + ": " == p)))
    assert all(a != b for a, b in zip(seq, seq[1:]))
    for w in range(0, 35, 7):
        assert sorted(seq[w:w + 7]) == list(range(7))
    # year boundary 31.12 -> 01.01 too
    assert aw.daily_title_prefix(fam, date(2026, 12, 31)).split(",")[0].split(" 31")[0] != \
        aw.daily_title_prefix(fam, date(2027, 1, 1)).split(",")[0].split(" 1 січня")[0]


def test_regions_use_different_openers_on_the_same_day():
    d = date(2026, 12, 21)
    idx = []
    for fam in FAMS:
        p = aw.daily_title_prefix(fam, d)
        idx.append([o.format(d="21 грудня") + ": " for o in aw.DAILY_OPENERS[fam]].index(p))
    assert len(set(idx)) == 3


def test_apply_variant_replaces_canonical_rubric_and_keeps_tail():
    d = date(2026, 12, 21)
    raw = "Головне за день у Харкові 21 грудня: ремонт водогону КП «Чугуїввода», пожежне авто Богодухівській громаді та вирок"
    new = aw.apply_daily_title_variant(raw, "kharkiv", d)
    assert new == aw.daily_title_prefix("kharkiv", d) + raw.split(": ", 1)[1]
    assert _opener_of(new, "kharkiv", d)
    # idempotent: applying twice does not stack openers
    assert aw.apply_daily_title_variant(new, "kharkiv", d) == new
    # non-digest titles are untouched
    assert aw.apply_daily_title_variant("Обстріли Харківщини: хроніка дня", "kharkiv", d) == "Обстріли Харківщини: хроніка дня"


def test_fallback_titles_always_have_roundup_framing():
    news = [{"title": "Засудили очільницю окупаційного фонду", "content_text": ""},
            {"title": "Богодухівська громада отримала пожежне авто", "content_text": ""}]
    for fam in FAMS:
        for i in range(14):
            d = date(2026, 12, 15) + timedelta(days=i)
            t = aw.daily_fallback_title(fam, d, [], news)
            assert _opener_of(t, fam, d), t
            assert ": " in t


def test_title_problems_accept_every_variant():
    d = date(2026, 12, 21)
    for fam in FAMS:
        for p in aw.daily_title_prefixes(fam, d):
            t = p + "ремонт водогону, пожежне авто громаді та вирок"
            probs = aw.daily_title_problems(t, fam, d, "ремонт водогону пожежне авто громаді вирок")
            assert not any("must start" in x for x in probs), (t, probs)
        bad = aw.daily_title_problems("Засудили очільницю фонду, громада отримала пожежне авто", fam, d, "")
        assert any("must start" in x for x in bad)


# ------------------------------------------------------------------ sections
KH_EVENTS = [
    ("У Чугуєві 21 грудня ремонтують аварійну ділянку водопроводу: КП «Чугуїввода»",
     "Чугуївська міська рада оприлюднила повідомлення КП «Чугуїввода» про аварійно-ремонтні роботи на водопровідній мережі."),
    ("Богодухівська громада отримала пожежний автомобіль від німецької організації",
     "Богодухівська міська територіальна громада отримала від німецької організації WATER FOR UKRAINE e.V. пожежний автомобіль MAN."),
    ("Златопіль: роз’яснення «Харківобленерго» про графіки аварійних відключень електроенергії",
     "Златопільський міський голова оприлюднив роз’яснення про графіки аварійних відключень електроенергії."),
    ("До максимального покарання засуджено очільницю окупаційного «пенсійного фонду» у Куп’янську",
     "Очільницю окупаційного «пенсійного фонду» у Куп’янську засудили до максимального покарання, повідомила Харківська обласна прокуратура."),
    ("Поліцейські Харківщини вивчали досвід колег із Дніпра щодо роботи із затриманими",
     "17 грудня представники поліції Харківщини відвідали ізолятор тимчасового тримання № 1 у Дніпропетровській області."),
]
KH_BODY = (
    "<p>На Харківщині повідомили про ремонт водогону, отримання пожежного автомобіля та вирок колишній очільниці окупаційного "
    "фонду. Також оприлюднили роз’яснення щодо аварійних відключень електроенергії та розповіли про обмін досвідом поліцейських.</p>\n"
    "<p>Чугуївська міська рада оприлюднила повідомлення КП «Чугуїввода» про аварійно-ремонтні роботи на водопровідній мережі "
    "21 грудня. Водопостачання відновлять після завершення робіт.</p>\n"
    "<p>Богодухівська міська територіальна громада отримала від німецької організації WATER FOR UKRAINE e.V. Пожежний автомобіль "
    "MAN із захисним спорядженням. Як повідомила Богодухівська міська рада, його використовуватимуть для пожежної безпеки.</p>\n"
    "<p>Златопільський міський голова Микола Бакшеєв оприлюднив роз’яснення «Харківобленерго» про графіки аварійних відключень "
    "електроенергії. Вони не містять годин початку та завершення.</p>\n"
    "<p>Очільницю окупаційного «пенсійного фонду» у Куп’янську засудили до максимального покарання, повідомила Харківська обласна "
    "прокуратура. За даними прокуратури, 38-річна жінка погодилася співпрацювати з окупантами.</p>\n"
    "<p>17 грудня представники поліції Харківщини відвідали ізолятор тимчасового тримання № 1 у Дніпропетровській області. "
    "Як повідомила поліція Харківщини, вони ознайомилися з умовами перебування затриманих.</p>"
)
OD_EVENTS = [
    ("Фінансова підтримка для бізнесу від служби зайнятості: що доступно підприємцям",
     "Одеська міська рада розповіла про програми Державної служби зайнятості для бізнесу: гранти, компенсації."),
    ("Поліція затримала організатора незаконного виїзду чоловіків за кордон",
     "Поліція Одещини повідомила про затримання 25-річного одесита, якого підозрюють в організації незаконного виїзду."),
    ("Бухгалтерці повідомили про підозру у привласненні понад 5 млн грн підприємства",
     "Поліція Одещини повідомила про підозру 34-річній бухгалтерці з Одеси у привласненні понад 5 млн грн."),
    ("17-річний мотоцикліст постраждав у ДТП в Ширяєвому Березівського району",
     "У селищі Ширяєве Березівського району в ДТП постраждав 17-річний мотоцикліст."),
    ("ДТП зі швидкою допомогою поблизу Усатового: постраждали дві жінки",
     "Поблизу села Усатове Одеського району автомобіль швидкої допомоги в’їхав у відбійник."),
]
OD_BODY = (
    "<p>На Одещині повідомили про підтримку бізнесу, затримання та підозри, а також про дві дорожньо-транспортні пригоди.</p>\n"
    "<p>21 грудня Одеська міська рада розповіла про програми Державної служби зайнятості для бізнесу: гранти, компенсації за "
    "облаштування робочих місць і навчання персоналу.</p>\n"
    "<p>Поліція Одещини повідомила про затримання 25-річного одесита, якого підозрюють в організації незаконного виїзду "
    "чоловіків за кордон.</p>\n"
    "<p>Поліція Одещини повідомила про підозру 34-річній бухгалтерці з Одеси у привласненні понад 5 млн грн підприємства, "
    "на якому вона працювала.</p>\n"
    "<p>У селищі Ширяєве Березівського району в ДТП постраждав 17-річний мотоцикліст.</p>\n"
    "<p>Поблизу села Усатове Одеського району автомобіль швидкої допомоги в’їхав у відбійник, постраждали дві жінки.</p>"
)


def _news(evs):
    return [{"title": t, "content_text": x} for t, x in evs]


def _sections(body: str) -> list[tuple[str, list[str]]]:
    out = []
    for b in aw._daily_split_blocks(body):
        if aw._daily_is_section_block(b):
            out.append((aw._daily_plain(b), []))
        elif out:
            out[-1][1].append(b)
        else:
            out.append(("", [b]))
    return out


def _paras(body):
    return [b for b in aw._daily_split_blocks(body) if b.startswith("<p")]


def _structure(body, evs, fam):
    return aw.structure_daily_body(body, _news(evs), fam, date(2026, 12, 21), False).replace(
        aw.DAILY_STRUCTURE_MARK + "\n", "", 1)


def test_today_kharkiv_digest_gets_thematic_sections_after_lead():
    out = _structure(KH_BODY, KH_EVENTS, "kharkiv")
    blocks = aw._daily_split_blocks(out)
    assert blocks[0] == _paras(KH_BODY)[0]  # intro lead stays first
    assert blocks[1].startswith("<h2>")
    secs = dict((h, ps) for h, ps in _sections(out) if h)
    assert {"Суди та правоохоронці", "Комунальні питання"} <= set(secs)
    court = " ".join(secs["Суди та правоохоронці"])
    assert "Куп’янську засудили" in court
    util = " ".join(secs["Комунальні питання"])
    assert "Чугуїввода" in util
    assert "Богодухівська" in " ".join(secs.get("Громади області", []))
    # no paragraph lost or duplicated
    assert sorted(_paras(out)) == sorted(_paras(KH_BODY))
    assert aw.DAILY_STRUCTURE_MARK not in out


def test_today_odesa_digest_gets_thematic_sections_after_lead():
    out = _structure(OD_BODY, OD_EVENTS, "odesa")
    blocks = aw._daily_split_blocks(out)
    assert blocks[0] == _paras(OD_BODY)[0]
    secs = dict((h, ps) for h, ps in _sections(out) if h)
    assert "Надзвичайні події та ДТП" in secs and "Суди та правоохоронці" in secs
    dtp = " ".join(secs["Надзвичайні події та ДТП"])
    assert "Ширяєве" in dtp and "Усатове" in dtp
    court = " ".join(secs["Суди та правоохоронці"])
    assert "затримання 25-річного" in court and "бухгалтерці" in court
    assert sorted(_paras(out)) == sorted(_paras(OD_BODY))


def test_structure_is_idempotent():
    once = aw.structure_daily_body(KH_BODY, _news(KH_EVENTS), "kharkiv", date(2026, 12, 21), False)
    twice = aw.structure_daily_body(once, _news(KH_EVENTS), "kharkiv", date(2026, 12, 21), False)
    assert twice == once
    stripped = once.replace(aw.DAILY_STRUCTURE_MARK + "\n", "", 1)
    again = aw.structure_daily_body(stripped, _news(KH_EVENTS), "kharkiv", date(2026, 12, 21), False)
    assert again.replace(aw.DAILY_STRUCTURE_MARK + "\n", "", 1) == stripped


def test_fallback_line_list_is_grouped_and_gets_a_lead():
    d = date(2026, 12, 21)
    news = []
    for i, (t, x) in enumerate(KH_EVENTS):
        news.append({"title": t, "content_text": x, "published_at": f"2026-12-21 {8 + i:02d}:10:00"})
    body = aw.compose_daily_body(None, aw.daily_fallback_lead("kharkiv", d), aw.daily_fallback_news_html(news, "kharkiv"))
    out = aw.structure_daily_body(body, news, "kharkiv", d, False).replace(aw.DAILY_STRUCTURE_MARK + "\n", "", 1)
    blocks = aw._daily_split_blocks(out)
    assert blocks[0].startswith("<p>Головні місцеві новини")
    heads = [aw._daily_plain(b) for b in blocks if aw._daily_is_section_block(b)]
    assert len(heads) >= 2
    assert sum(1 for b in blocks if "повідомили:" in b) == len(KH_EVENTS)


def test_mixed_day_keeps_attacks_block_and_uses_h3_inside_other_events():
    d = date(2026, 12, 21)
    news = [{"title": t, "content_text": x, "published_at": f"2026-12-21 {9 + i:02d}:00:00"}
            for i, (t, x) in enumerate(KH_EVENTS[:4])]
    attack = "<p>Упродовж 21 грудня на Харківщині зафіксовано атаки БпЛА.</p>\n<p><strong>О 01:30:</strong> ворог атакував Київський район.</p>"
    body = aw.compose_daily_body(attack, "", aw.daily_fallback_news_html(news, "kharkiv"))
    out = aw.structure_daily_body(body, news, "kharkiv", d, True).replace(aw.DAILY_STRUCTURE_MARK + "\n", "", 1)
    assert out.startswith("<p>Упродовж 21 грудня на Харківщині зафіксовано атаки БпЛА.</p>")
    assert "<h2>Інші головні події дня</h2>" in out
    assert out.index("Київський район") < out.index("<h2>Інші головні події дня</h2>")
    assert "<h3>" in out
    assert "<p><strong>Інші головні події дня</strong></p>" not in out


def test_attacks_only_body_is_not_touched():
    body = "<p>Упродовж дня атаки.</p>\n<p><strong>О 01:30:</strong> удар.</p>\n<p><strong>О 15:10:</strong> удар.</p>"
    assert aw.structure_daily_body(body, [{"title": "x"}], "kharkiv", date(2026, 12, 21), True) == body


def test_body_with_photos_is_never_reshuffled():
    body = KH_BODY + '\n<figure><img src="https://x/y.jpg"/></figure>'
    assert aw.structure_daily_body(body, _news(KH_EVENTS), "kharkiv", date(2026, 12, 21), False) == body


# ------------------------------------------------------------------ end to end (small synthetic DB)
def _kyiv(h, m, day=21):
    return datetime(2026, 12, day, h, m, tzinfo=aw.KYIV).astimezone(UTC)


def test_chronicle_item_quiet_day_has_rotating_opener_and_sections(tmp_path, monkeypatch):
    monkeypatch.setenv("CHRONICLE_AI", "0")
    aw.set_fact_checker(None)
    c = store.connect(str(tmp_path / "q.db"))
    for i, (t, x) in enumerate(KH_EVENTS):
        c.execute(
            "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, publisher, published_at, "
            "extraction_status, content_text, ever_published, skip_reason, lead_image) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (300 + i, f"https://t.me/tg-src/{300 + i}", f"https://t.me/tg-src/{300 + i}", "tg-kharkivoda", t, "src",
             _kyiv(8 + i, 15).strftime("%Y-%m-%d %H:%M:%S"), "ok", x, 1, "", ""))
    c.commit()
    pool = aw.load_local(c, _kyiv(0, 0))
    it = aw.chronicle_item("kharkiv-primary", "kharkiv", pool, _kyiv(20, 5))
    assert it is not None
    day = date(2026, 12, 21)
    assert it["title"].startswith(aw.daily_title_prefix("kharkiv", day)), it["title"]
    body = it["content_html"]
    assert aw.DAILY_STRUCTURE_MARK not in body
    assert "<!--" not in body



def test_chronicle_item_sections_present(tmp_path, monkeypatch):
    monkeypatch.setenv("CHRONICLE_AI", "0")
    c = store.connect(str(tmp_path / "q2.db"))
    for i, (t, x) in enumerate(KH_EVENTS):
        c.execute(
            "INSERT INTO articles (id, source_url, canonical_url, feed_id, title, publisher, published_at, "
            "extraction_status, content_text, ever_published, skip_reason, lead_image) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (300 + i, f"https://t.me/tg-src/{300 + i}", f"https://t.me/tg-src/{300 + i}", "tg-kharkivoda", t, "src",
             _kyiv(8 + i, 15).strftime("%Y-%m-%d %H:%M:%S"), "ok", x, 1, "", ""))
    c.commit()
    it = aw.chronicle_item("kharkiv-primary", "kharkiv", aw.load_local(c, _kyiv(0, 0)), _kyiv(20, 5))
    assert it is not None
    body = it["content_html"]
    blocks = aw._daily_split_blocks(body)
    assert blocks[0].startswith("<p>") and not aw._daily_is_section_block(blocks[0])
    heads = [aw._daily_plain(b) for b in blocks if aw._daily_is_section_block(b)]
    assert len(heads) >= 2, body
    assert "Суди та правоохоронці" in heads and "Комунальні питання" in heads
    assert aw.DAILY_STRUCTURE_MARK not in body
