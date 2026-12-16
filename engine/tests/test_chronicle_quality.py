"""Chronicle day totals (latest official figure, region isolation), non-event exclusions, nominative sources."""
from datetime import datetime, timezone

from newsfeed import attack_wave as aw

UTC = timezone.utc


def kyiv(h, m, day=16):
    return datetime(2026, 12, day, h, m, tzinfo=aw.KYIV).astimezone(UTC)


def item(i, feed, title, text, h, m):
    return {"key": f"L{i}", "id": i, "feed_id": feed, "title": title, "content_text": text,
            "published_at": kyiv(h, m).strftime("%Y-%m-%d %H:%M:%S"), "publisher": feed,
            "extraction_status": "ok", "skip_reason": ""}


KH = [
    item(1, "tg-synegubov", "На цю хвилину відомо про 6 постраждалих через ворожий обстріл Харкова",
         "На цю хвилину відомо про 6 постраждалих через ворожий обстріл Харкова.", 9, 42),
    item(2, "tg-synegubov", "Загалом наразі відомо про 23 постраждалих внаслідок ворожого обстрілу Харкова",
         "Загалом наразі відомо про 23 постраждалих внаслідок ворожого обстрілу Харкова.\nСеред них — одна дитина.\n"
         "На жаль, троє людей загинули.", 14, 25),
    item(3, "tg-police", "Внаслідок обстрілів Харкова є загиблі та постраждалі: поліція документує наслідки ударів ворога",
         "Під атакою військових рф перебували Салтівський, Немишлянський, Холодногірський та Київський райони міста.\n"
         "Попередньо, вибухових поранень та гострої реакції на стрес отримали щонайменше 26 людей, серед яких троє дітей "
         "віком 4 місяці, 12 та 17 років.", 19, 14),
]
D0 = datetime(2026, 12, 16, 0, 0, tzinfo=aw.KYIV)
START = datetime(2026, 12, 16, 20, 0, tzinfo=aw.KYIV)


def test_latest_official_total_wins_over_older_ova_figure():
    t = aw.chronicle_totals(KH, D0, START, "kharkiv")
    assert t["inj"] == 26 and t["dead"] == 3 and t["child"] == 3
    s = aw._chron_day_total(KH, D0, START, "kharkiv")
    assert "26" in s and "троє дітей" in s and "23" not in s


def test_totals_do_not_leak_between_regions():
    nat = dict(KH[2], key="L9", feed_id="tg-natpolice", publisher="Telegram-канал Національної поліції України")
    od = [nat, item(10, "tg-prokuratura", "Чергова ворожа атака на Одещину: постраждали троє людей",
                    "Унаслідок ворожої атаки загалом постраждали троє цивільних людей: 70-річна жінка та 70-річний чоловік, "
                    "а також 16-річний хлопець.", 19, 20)]
    t = aw.chronicle_totals(od, D0, START, "odesa")
    assert t["inj"] == 3
    dn = [item(11, "tg-dsns", "UPD: до 18 зросла кількість постраждалих внаслідок російських авіаударів по Запоріжжю 15 грудня",
               "UPD: до 18 зросла кількість постраждалих внаслідок російських авіаударів по Запоріжжю 15 грудня.", 8, 19)]
    assert aw.chronicle_totals(dn, D0, START, "dnipro")["inj"] is None


def test_peer_media_copies_do_not_set_totals():
    peer = dict(KH[2], key="P:kharkiv:5")
    assert aw.chronicle_totals([peer], D0, START, "kharkiv")["inj"] is None


def _c(line, title=""):
    return {"line": line, "rep": {"title": title}, "injured": bool("поранень" in line), "dead": False}


def test_non_event_lines_are_skipped():
    assert aw._chron_ai_skip(_c("Реактивний «шахед» рухався від Веселого в напрямку Левківки та Ізюма."))
    assert aw._chron_ai_skip(_c("Начальник поліції Харківщини Петро Токар розповів про безпекову ситуацію в регіоні, де ворог не знижує "
                                "інтенсивності атак."))
    assert aw._chron_ai_skip(_c("У всіх 15 громадах Криворізького району ситуація залишається стабільною та контрольованою."))
    assert aw._chron_ai_skip(_c("Вибухових поранень та гострої реакції на стрес зазнали щонайменше 26 людей, серед яких троє дітей."))
    assert not aw._chron_ai_skip(_c("Ворожий «шахед» завдав удару по Київському району."))
    assert not aw._chron_ai_skip(_c("Унаслідок ворожих атак було травмовано жінку 1965 року народження."))


def test_source_labels_are_nominative():
    cases = {
        "міського голови Нікополя Олександра Саюка": "міський голова Нікополя Олександр Саюк",
        "Марганецької міська рада": "Марганецька міська рада",
        "Дніпровського міського голови Бориса Філатова": "Дніпровський міський голова Борис Філатов",
        "начальника Золочівської СВА Віктора Коваленка": "начальник Золочівської СВА Віктор Коваленко",
        "начальник Харківської ОВА Олег Синєгубов": "начальник Харківської ОВА Олег Синєгубов",
        "Харківський міський голова Ігор Терехов": "Харківський міський голова Ігор Терехов",
        "поліція Харківщини": "поліція Харківщини",
    }
    for src, want in cases.items():
        assert aw.nominative_label(src) == want, src


def test_quoted_officials_ukrzaliznytsia_and_posylayuchys_na():
    a = aw._quoted_official({"title": "", "content_text": "Про це повідомив голова правління «Укрзалізниці» Олександр Перцовський.", "_members": []})
    b = aw._quoted_official({"title": "", "content_text": "Про це повідомляє видання, посилаючись на секретаря Білгород-Дністровської міської ради "
                             "Олександра Скалозуба.", "_members": []})
    assert a == "голова правління «Укрзалізниці» Олександр Перцовський"
    assert b == "секретар Білгород-Дністровської міської ради Олександр Скалозуб"
