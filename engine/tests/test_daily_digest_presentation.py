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
        assert re.search(r"головн|підсумк|хроніка|чим жила|зведення|що сталося|за день", p, re.I), p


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
    assert new == aw.daily_title_prefix("kharkiv", d) + "ремонт водогону КП «Чугуїввода», пожежне авто Богодухівській громаді та вирок"
    assert _opener_of(new, "kharkiv", d)
    # idempotent: applying twice leaves the rotated title unchanged
    assert aw.apply_daily_title_variant(new, "kharkiv", d) == new
    # varied AI roundup markers are preserved as written
    varied = "Хроніка дня у Харкові: удари по підстанції та зміни руху транспорту"
    assert aw.apply_daily_title_variant(varied, "kharkiv", d) == varied


def test_fallback_titles_always_have_roundup_framing():
    news = [{"title": "Засудили очільницю окупаційного фонду", "content_text": ""},
            {"title": "Богодухівська громада отримала пожежне авто", "content_text": ""}]
    for fam in FAMS:
        for i in range(14):
            d = date(2026, 12, 15) + timedelta(days=i)
            t = aw.daily_fallback_title(fam, d, [], news)
            assert _opener_of(t, fam, d), t
            assert len(t) <= aw.DAILY_TITLE_MAX_HARD
            assert "Засудили очільницю" in t or "Богодухівська громада" in t


def test_title_problems_accept_every_variant():
    d = date(2026, 12, 21)
    for fam in FAMS:
        for p in aw.daily_title_prefixes(fam, d):
            t = p + "ремонт водогону, пожежне авто громаді та вирок"
            probs = aw.daily_title_problems(t, fam, d, "ремонт водогону пожежне авто громаді вирок")
            assert probs == [], (t, probs)
        bare = aw.daily_title_problems("Засудили очільницю фонду, громада отримала пожежне авто", fam, d, "")
        assert bare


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
    assert _opener_of(it["title"], "kharkiv", day), it["title"]
    body = it["content_html"]
    assert "<h2>" in body
    assert aw.DAILY_STRUCTURE_MARK not in body
    assert aw.DAILY_HIER_MARK not in body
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
    assert any("довічного" in h.lower() or "ув’язнення" in h.lower() or "покарання" in h.lower() for h in heads)
    assert any("водопроводу" in h.lower() or "чугуєві" in h.lower() for h in heads)
    assert aw.DAILY_STRUCTURE_MARK not in body


# ------------------------------------------------------------------ 22.12.2026 hierarchy, chronology & live headlines
def test_hierarchy_city_first_then_major_oblast_then_remaining_oblast():
    day = date(2026, 12, 22)
    att_city = {
        "rep": {"title": "Удар БпЛА по Індустріальному району Харкова",
                "content_text": "Близько 10:20 ворожий дрон влучив в Індустріальному районі Харкова.",
                "feed_id": "tg-terekhov", "published_at": _kyiv(10, 25).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "Удар БпЛА по Індустріальному району Харкова.",
        "dt": _kyiv(10, 25),
    }
    att_major = {
        "rep": {"title": "Удар по Чугуєву: 11 постраждалих, серед них діти",
                "content_text": "О 12:30 окупанти вдарили по Чугуєву, 11 постраждалих, серед них троє дітей.",
                "feed_id": "tg-synegubov", "published_at": _kyiv(12, 35).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "Окупанти вдарили по Чугуєву: 11 постраждалих, серед них троє дітей.",
        "dt": _kyiv(12, 35),
    }
    att_other = {
        "rep": {"title": "Обстріл Золочева: пошкоджено будинок",
                "content_text": "О 14:30 у Золочеві внаслідок влучання пошкоджено приватний будинок.",
                "feed_id": "tg-zolochiv", "published_at": _kyiv(14, 35).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "У Золочеві пошкоджено приватний будинок.",
        "dt": _kyiv(14, 35),
    }
    # Deliberately give oblast attacks before city attack in the input body
    body = "\n".join([
        "<p>У Харкові та області сталися російські удари, у Чугуєві постраждали 11 людей.</p>",
        "<p>О 12:30 окупанти вдарили по Чугуєву, 11 постраждалих, серед них троє дітей.</p>",
        "<p>О 14:30 у Золочеві внаслідок влучання пошкоджено приватний будинок.</p>",
        "<p>Близько 10:20 ворожий дрон влучив в Індустріальному районі Харкова.</p>",
    ])
    out = aw._daily_strip_marks(
        aw.structure_daily_hierarchy(body, [], "kharkiv", day, [att_major, att_other, att_city])
    )
    assert out.index("Індустріальному районі Харкова") < out.index("<h2>") < out.index("Чугуєву")
    assert out.index("Чугуєву") < out.index("Золочеві")
    assert out.count("<h2>") >= 2


def test_hierarchy_intra_section_chronological_order():
    day = date(2026, 12, 22)
    att_late = {
        "rep": {"title": "Удар по Салтівському району Харкова о 15:10",
                "content_text": "О 15:10 ворожий БпЛА влучив у Салтівському районі Харкова.",
                "feed_id": "tg-terekhov", "published_at": _kyiv(15, 15).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "О 15:10 удар по Салтівському району Харкова.",
        "dt": _kyiv(15, 15),
    }
    att_early = {
        "rep": {"title": "Удар по Київському району Харкова о 09:05",
                "content_text": "О 09:05 ворожий БпЛА влучив у Київському районі Харкова.",
                "feed_id": "tg-terekhov", "published_at": _kyiv(9, 10).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "О 09:05 удар по Київському району Харкова.",
        "dt": _kyiv(9, 10),
    }
    body = "\n".join([
        "<p>Протягом дня Харків зазнав двох атак дронів у Київському та Салтівському районах.</p>",
        "<p>О 15:10 ворожий БпЛА влучив у Салтівському районі Харкова.</p>",
        "<p>О 09:05 ворожий БпЛА влучив у Київському районі Харкова.</p>",
    ])
    out = aw._daily_strip_marks(
        aw.structure_daily_hierarchy(body, [], "kharkiv", day, [att_late, att_early])
    )
    assert out.index("Київському районі Харкова") < out.index("Салтівському районі Харкова")


def test_title_problems_accept_varied_roundup_markers_and_reject_bare_titles():
    day = date(2026, 12, 22)
    src = "22 грудня Харків Чугуїв удар ракетами підстанція 11 постраждалих"
    good_titles = [
        "Головне за день у Харкові 22 грудня: удар по підстанції та 11 постраждалих у Чугуєві",
        "Хроніка дня у Харкові: удари по підстанції та обстріл Чугуєва",
        "Підсумки дня на Харківщині, 22 грудня: удари по підстанції та Чугуєву",
        "Що сталося в Харкові та області 22 грудня: удар по підстанції та обстріл Чугуєва",
    ]
    for good in good_titles:
        assert aw.daily_title_problems(good, "kharkiv", day, src) == [], good
    assert aw.daily_title_problems("Удар по підстанції в Харкові та обстріл Чугуєва", "kharkiv", day, src)
    assert aw.daily_title_problems("Обстріли 22 грудня: хроніка дня", "kharkiv", day, src)


def test_quiet_day_thematic_h2_sections_city_first():
    day = date(2026, 12, 22)
    news = [
        {"title": "У Валківській громаді відбулися громадські слухання щодо бюджету",
         "content_text": "Валківська міська рада провела слухання щодо проєкту бюджету.",
         "feed_id": "tg-valky", "published_at": _kyiv(10, 0).strftime("%Y-%m-%d %H:%M:%S")},
        {"title": "У Харкові через аварію на водогоні перекрили воду на Сумській",
         "content_text": "КП Харківводоканал проводить аварійний ремонт на вулиці Сумській у Харкові.",
         "feed_id": "tg-vodokanal", "published_at": _kyiv(12, 0).strftime("%Y-%m-%d %H:%M:%S")},
    ]
    body = "\n".join([
        "<p>22 грудня у Харкові ремонтували водогін, а у Валківській громаді обговорили бюджет.</p>",
        "<p>У Валківській громаді відбулися громадські слухання щодо бюджету.</p>",
        "<p>У Харкові через аварію на водогоні перекрили воду на Сумській.</p>",
    ])
    out = aw._daily_strip_marks(aw.structure_daily_hierarchy(body, news, "kharkiv", day, None))
    assert "<h2>Комунальні питання</h2>" in out
    assert "<h2>Рішення місцевої влади</h2>" in out
    assert out.index("<h2>Комунальні питання</h2>") < out.index("<h2>Рішення місцевої влади</h2>")


def test_fact_source_items_prioritizes_same_day_attacks_and_merged_reps_over_yesterday_pool():
    day22 = datetime(2026, 12, 22, 15, 53, tzinfo=aw.KYIV).astimezone(UTC)
    day21 = datetime(2026, 12, 21, 9, 0, tzinfo=aw.KYIV).astimezone(UTC)
    old_pool = [
        {"title": f"Вчорашня новина {i}", "content_text": "Деталі вчорашньої події.", "published_at": day21.strftime("%Y-%m-%d %H:%M:%S")}
        for i in range(100)
    ]
    merged_followup = {
        "title": "Станом на зараз маємо чотирьох поранених",
        "content_text": "У Чугуєві четверо поранених внаслідок обстрілу.",
        "published_at": datetime(2026, 12, 22, 12, 37, tzinfo=aw.KYIV).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
    }
    chuhuiv_11 = {
        "title": "У Чугуєві внаслідок ворожих ударів постраждали 11 людей, серед них троє дітей",
        "content_text": "За даними слідства, 22 грудня у Чугуєві постраждали 11 людей, серед них троє дітей.",
        "published_at": day22.strftime("%Y-%m-%d %H:%M:%S"),
    }
    rep = {
        "title": "Окупанти атакували Чугуїв",
        "content_text": "Попередньо, влучання у багатоквартирний будинок.",
        "published_at": datetime(2026, 12, 22, 11, 57, tzinfo=aw.KYIV).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
    }
    cs = [{"rep": rep, "merged_reps": [merged_followup]}]
    sources = aw._chronicle_fact_sources(cs, old_pool + [chuhuiv_11])
    assert "чотирьох поранених" in sources
    assert "11 людей" in sources


def test_attack_filters_drop_holiday_greetings_last_week_recap_and_empty_stub():
    day = date(2026, 12, 22)
    greeting_t = "Енергетики - люди, від роботи яких залежить світло в наших оселях"
    greeting_x = "В умовах повномасштабної війни ваша робота пов'язана з постійними викликами. Російські обстріли пошкоджують енергетичну інфраструктуру."
    assert aw.chron_offtopic_reason(greeting_t, greeting_x, day)
    evac = {
        "title": "Минулого тижня з небезпечних районів Харківщини евакуйовано 207 людей",
        "content_text": "Щодня рятувальники працюють, аби вивезти людей із-під загрози ворожих обстрілів.",
        "published_at": _kyiv(9, 26, day=22).strftime("%Y-%m-%d %H:%M:%S"),
    }
    assert aw._chron_about_past(evac)
    assert aw._chron_nonevent_line("Інформація щодо ворожих обстрілів в Ізюмській ТГ - начальник Ізюмської МВА Сергій Федченко.")


def test_chron_totals_text_uses_postrazhdaly_when_source_reports_affected():
    d0 = datetime(2026, 12, 22, 0, 0, tzinfo=aw.KYIV)
    start = datetime(2026, 12, 22, 20, 0, tzinfo=aw.KYIV)
    pool = [{
        "title": "У Чугуєві внаслідок ворожих ударів постраждали 11 людей, серед них троє дітей",
        "content_text": "За даними слідства, 22 грудня внаслідок ударів по Чугуєву постраждали 11 людей, серед них троє дітей.",
        "feed_id": "tg-synegubov",
        "source_url": "https://t.me/synegubov/99999",
        "published_at": _kyiv(15, 53, day=22).strftime("%Y-%m-%d %H:%M:%S"),
    }]
    txt, tot = aw._chron_totals_text(pool, d0, start, "kharkiv", [])
    assert "11 людей постраждали" in txt, (txt, tot)
    assert "дістали поранень" not in txt


def test_major_oblast_h2_updates_stale_casualty_count_from_section_paragraphs():
    day = date(2026, 12, 22)
    att_city = {
        "rep": {"title": "Удар по Салтівському району Харкова",
                "content_text": "Ворог вдарив бойовим дроном по Салтівському району Харкова.",
                "feed_id": "tg-terekhov", "published_at": _kyiv(15, 9, day=22).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "По Салтівському району Харкова завдано удару бойовим дроном.",
        "dt": _kyiv(15, 9, day=22),
        "district": "Салтівський",
    }
    att_chuhuiv_early = {
        "rep": {"title": "Харківщина: внаслідок російської атаки по Чугуєву постраждали 6 людей, серед них 2 дітей",
                "content_text": "Через обстріл Чугуєва постраждали 6 людей, серед них 2 дітей, виникли пожежі.",
                "feed_id": "tg-dsns", "published_at": _kyiv(14, 11, day=22).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "Внаслідок російської атаки по Чугуєву постраждали 6 людей, серед них 2 дітей.",
        "dt": _kyiv(14, 11, day=22),
    }
    att_zolochiv = {
        "rep": {"title": "Обстріл Золочева: пошкоджено будинок",
                "content_text": "Близько 12:30 російські війська атакували домоволодіння у Золочеві.",
                "feed_id": "tg-zolochiv", "published_at": _kyiv(14, 34, day=22).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "У Золочеві пошкоджено приватний будинок.",
        "dt": _kyiv(14, 34, day=22),
    }
    body = "\n".join([
        "<p>У Чугуєві внаслідок обстрілу постраждали 11 людей, серед них троє дітей.</p>",
        "<p>22 грудня повідомили про атаки на Харків і населені пункти області. У Чугуєві постраждали 11 людей, серед них — троє дітей. Про постраждалих також повідомляли в інших населених пунктах.</p>",
        "<p>Про удар бойовим дроном по Салтівському району Харкова повідомив міський голова Ігор Терехов.</p>",
        "<p>Як повідомили в ДСНС, через обстріл Чугуєва виникли пожежі. Пізніше Харківська обласна прокуратура повідомила про 11 постраждалих у Чугуєві, серед них — троє дітей.</p>",
        "<p>Близько 12:30 російські війська атакували домоволодіння у Золочеві.</p>",
        "<p>Підсумок дня: у Чугуєві постраждали 11 людей, серед них — троє дітей.</p>",
    ])
    out = aw._daily_strip_marks(
        aw.structure_daily_hierarchy(body, [], "kharkiv", day, [att_chuhuiv_early, att_zolochiv, att_city])
    )
    # (a) No stale "6 людей, серед них 2 дітей" in <h2>
    assert "<h2>Обстріл Чугуєва: 11 постраждалих, серед них троє дітей</h2>" in out, out
    assert "постраждали 6 людей" not in out
    # (c) Duplicate boilerplate attack-block intro dropped
    assert "22 грудня повідомили про атаки на Харків і населені пункти області" not in out


def test_kharkiv_city_attack_and_transit_stay_in_top_city_block():
    day = date(2026, 12, 22)
    att_ind = {
        "rep": {"title": "Ворог знову завдав удару по Індустріальному району",
                "content_text": "Ворог знову завдав удару по Індустріальному району Харкова.",
                "feed_id": "tg-terekhov", "published_at": _kyiv(10, 20, day=22).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "Ворог завдав удару по Індустріальному району.",
        "dt": _kyiv(10, 20, day=22),
        "district": "Індустріальний",
    }
    att_chuhuiv = {
        "rep": {"title": "Окупанти атакували Чугуїв: 11 постраждалих",
                "content_text": "У Чугуєві внаслідок ударів постраждали 11 людей, серед них троє дітей.",
                "feed_id": "tg-synegubov", "published_at": _kyiv(12, 31, day=22).strftime("%Y-%m-%d %H:%M:%S")},
        "line": "У Чугуєві постраждали 11 людей.",
        "dt": _kyiv(12, 31, day=22),
    }
    news_transit = {
        "title": "Наземний громадський електротранспорт тимчасово курсує з обмеженнями через перебої в електропостачанні",
        "content_text": "Трамваї №6 і 30 курсують від вокзалу Харків-Пасажирський до парку Машинобудівників.",
        "feed_id": "tg-citykharkiv",
        "published_at": _kyiv(15, 0, day=22).strftime("%Y-%m-%d %H:%M:%S"),
    }
    news_oblast = {
        "title": "У Валківській громаді відбулися громадські слухання щодо бюджету",
        "content_text": "Валківська міська рада провела слухання щодо проєкту бюджету на 2027 рік.",
        "feed_id": "tg-valky",
        "published_at": _kyiv(14, 0, day=22).strftime("%Y-%m-%d %H:%M:%S"),
    }
    body = "\n".join([
        "<p>У Чугуєві постраждали 11 людей, у Харкові обмежили рух електротранспорту.</p>",
        "<p>Харківський міський голова Ігор Терехов повідомив про одну поранену людину внаслідок обстрілу Індустріального району.</p>",
        "<p>У Чугуєві внаслідок ударів постраждали 11 людей, серед них троє дітей.</p>",
        f"<h2>{aw.DAILY_OTHER_HEADER}</h2>",
        "<p>Харківська міська рада повідомила про тимчасові обмеження руху наземного електротранспорту.</p>",
        "<p>У Валківській громаді відбулися громадські слухання щодо проєкту бюджету на 2027 рік.</p>",
    ])
    out = aw._daily_strip_marks(
        aw.structure_daily_hierarchy(body, [news_transit, news_oblast], "kharkiv", day, [att_ind, att_chuhuiv])
    )
    first_h2 = out.index("<h2>")
    # Both Kharkiv city attack (Industrialnyi) AND Kharkiv city transit MUST appear BEFORE the first <h2> (Chuhuiv)
    assert out.index("Індустріального району") < first_h2, out
    assert out.index("Харківська міська рада повідомила") < first_h2, out
    assert out.index("Чугуєві внаслідок ударів") > first_h2, out
    assert out.index("Валківській громаді") > out.index("Чугуєві внаслідок ударів"), out
