"""Dnipro port of the Kharkiv rules (16.12.2026): main feed + dnipro-primary."""
from pathlib import Path

import numpy as np
import pytest
import yaml

from newsfeed import volume_control as vc
from newsfeed import primary_filter as pf
from newsfeed.semantic_dedup import Idf, make_doc, score_pair, settings

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent


def _cfg(rel):
    return yaml.safe_load((ROOT / rel).read_text(encoding="utf-8"))


def test_dnipro_pair_configs():
    main = _cfg("regions/dnipro/config.yaml")
    prim = _cfg("regions/dnipro-primary/config.yaml")
    assert main["region_id"] == "dnipro" and prim["region_id"] == "dnipro-primary"
    for cfg in (main, prim):
        sem = cfg["dedup"]["semantic"]
        for k in ("topic_enabled", "date_shared_ok", "bulletin_enabled", "dsns_summary_enabled",
                  "cross_enabled", "victim_sig_enabled", "late_enabled"):
            assert sem.get(k) is True, k
        assert float(sem["lookback_hours"]) >= 108
        assert "соборн" in sem["victim_districts"]
        assert cfg["cross_dedup"]["hours"] >= 108
        v = cfg["volume_control"]
        assert (v["weekday_cap"], v["weekend_cap"], v["community_channel_cap"]) == (60, 30, 2)
    assert main["cross_dedup"]["export_hours"] >= 108
    assert main["cross_dedup"]["peers"][0]["file"] == "fp/dnipro-primary.json"
    assert prim["cross_dedup"]["peers"][0]["file"] == "fp/dnipro.json"
    assert main["volume_control"]["peer_file"] == "fp/dnipro-primary.json"
    assert prim["volume_control"]["peer_file"] == "fp/dnipro.json"
    assert prim["output"]["telegram_min_body_chars"] == 550


def test_primary_channels_unique_and_uncapped_exist():
    feeds = _cfg("regions/dnipro-primary/feeds.yaml")["feeds"]
    ids = [f["id"] for f in feeds]
    chans = [f["channel"].lower() for f in feeds]
    assert len(ids) == len(set(ids)) and len(chans) == len(set(chans))
    for f in feeds:
        assert f["type"] == "telegram" and f["url"] == "https://t.me/s/" + f["channel"]
    unc = _cfg("regions/dnipro-primary/config.yaml")["volume_control"]["uncapped_channels"]
    assert set(unc) <= set(ids)
    top = {f["id"] for f in feeds if f.get("tg_min_chars") == 400}
    assert {"tg-oda", "tg-filatov", "tg-city", "tg-vilkul"} <= top
    assert {"tg-cek", "tg-nikopol-mayor", "tg-kryvyirih-rva", "tg-lukashuk"} <= set(ids)
    assert {"tg-cek", "tg-nikopol-mayor"} <= set(unc) and not ({"tg-kryvyirih-rva", "tg-lukashuk"} & set(unc))
    nat = {f["id"]: f.get("require_text_re") for f in feeds}
    assert nat["tg-dsns"] and nat["tg-sbu"]


def test_workflow_has_dnipro_primary_job_before_media():
    wf = yaml.safe_load((REPO / ".github/workflows/update-feed.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    assert jobs["update-dnipro"]["needs"] == "update-dnipro-primary"
    env = {}
    for st in jobs["update-dnipro-primary"]["steps"]:
        env.update(st.get("env") or {})
    assert env["STATE_BRANCH"] == "state-dnipro-primary" and env["FP_DEST"] == "fp/dnipro-primary.json"
    env = {}
    for st in jobs["update-dnipro"]["steps"]:
        env.update(st.get("env") or {})
    assert env["FP_DEST"] == "fp/dnipro.json"


def test_volume_control_regions():
    assert {"dnipro", "dnipro-primary"} <= vc.KH_REGIONS
    assert "lviv" not in vc.KH_REGIONS  # Odesa joined the volume model 16.12.2026 (test_odesa_port.py)
    assert vc.is_primary_region("dnipro-primary") and not vc.is_primary_region("dnipro")
    row = {"title": "ЗАПРОШУЄМО НА ЗАХІД У ПАЛАЦІ КУЛЬТУРИ", "content_text": "", "feed_id": "tg-pavlohrad",
           "canonical_url": "https://t.me/pavlogradmrada/1"}
    assert vc.drop_reason(row, "dnipro-primary") == "not_news:allcaps_post"
    assert vc.drop_reason(row, "lviv") == ""


@pytest.mark.parametrize("title,expected", [
    ("Філатов: міська рада ухвалила рішення про безкоштовний проїзд для військових", "high"),
    ("Ганжа: на Нікопольщині через атаку дронів поранено двох людей", "high"),
    ("Вілкул: ситуація зі світлом у Кривому Розі стабілізується", "high"),
    ("У Дніпрі відкрили новий сквер", "mid"),
])
def test_priority_dnipro_names(title, expected):
    assert vc.priority_of(title) == expected


def test_dsns_stub_and_routine_rules_on_for_dnipro_primary():
    text = ("Дніпропетровська область: оперативна інформація станом на 07:00 16 грудня\n"
            "Протягом доби рятувальники здійснили 25 оперативних виїздів: 12 – на ліквідацію пожеж\n"
            "Детальніше на нашому сайті: https://dsns.gov.ua/x")
    assert pf.dsns_stub_reason("", text, "dnipro-primary") == "not_news:dsns_stub"
    assert pf.dsns_stub_reason("", text, "lviv") == ""
    assert pf.kharkiv_routine_reason("Вітаємо з Днем Сухопутних військ!", "", "dnipro-primary") == "not_news:kh_greeting"
    assert pf.kharkiv_routine_reason("У Дніпрі внаслідок атаки дронів пошкоджено будинок", "", "dnipro-primary") == ""


S = settings({"victim_sig_enabled": True, "cross_enabled": True, "skip_same_source": True,
              "victim_districts": _cfg("regions/dnipro/config.yaml")["dedup"]["semantic"]["victim_districts"]})
A_T = "У Дніпрі внаслідок удару дрона постраждала дитина: поліція документує наслідки атаки"
A_X = ("Ввечері 15 грудня рф атакувала Дніпро безпілотником. Удар припав на Соборний район міста. "
       "Внаслідок атаки постраждала 12-річна дівчинка. Слідчі відкрили кримінальне провадження.")
B_T = "Внаслідок атаки на Дніпро 12-річна дівчинка отримала поранення"
B_X = ("Росіяни атакували Дніпро дронами. У Соборному районі поранено 12-річну дівчинку, її госпіталізували. "
       "Про це повідомив начальник Дніпропетровської ОВА Олександр Ганжа.")


def _score(ta, xa, tb, xb, s=S, emb=0.94):
    a = make_doc(1, ta, xa, "2026-12-15 19:56:48", "tg-police")
    b = make_doc(2, tb, xb, "2026-12-15 17:45:55", "peer:dnipro:dnepr-info")
    a.emb = np.array([1.0, 0.0]); b.emb = np.array([emb, (1 - emb * emb) ** 0.5])
    return score_pair(a, b, Idf([a, b]), s)


def test_victim_signature_with_dnipro_districts():
    r = _score(A_T, A_X, B_T, B_X)
    assert r["duplicate"] and r["rule"].startswith("victim_sig"), r
    other = B_X.replace("Соборному", "Чечелівському")
    assert not _score(A_T, A_X, B_T, other)["rule"].startswith("victim_sig")


# --- fixes after the first Dnipro check (16.12.2026) ---
def test_dnipro_adjective_forms_are_local(monkeypatch):
    from newsfeed import generic_topics as g
    monkeypatch.setenv("NEWSFEED_CONFIG", "regions/dnipro/config.yaml")
    g._PLACES.clear()
    title = "Криворізькі гвардійці – перші на Всеукраїнських змаганнях операторів НРК"
    text = title + "\nОператори НРК 21-ї окремої бригади ЦОТО НГУ вибороли перше місце\nТочність керування"
    assert g.origin_only_reason(title, text) == ""
    g._PLACES.clear()


def test_weekly_and_daily_weather_not_same_story():
    from newsfeed.semantic_dedup import _weather_dates_differ, make_doc
    a = make_doc(1, "Сніг, ожеледиця та морози: якою буде погода в Україні та Дніпрі 15–20 грудня", "", "2026-12-14 14:30:00", "a")
    b = make_doc(2, "Мокрий сніг із дощем та ожеледь: якою буде погода на Дніпропетровщині у вівторок, 15 грудня", "", "2026-12-14 13:12:00", "b")
    c = make_doc(3, "Якою буде погода у Дніпрі 15 грудня", "", "2026-12-14 13:12:00", "c")
    assert _weather_dates_differ(a, b)
    assert not _weather_dates_differ(b, c)


def test_dnipro_primary_calendar_and_inform_posts():
    from newsfeed import primary_filter as pf
    assert pf.kharkiv_routine_reason("Що відзначають в Україні та світі 16 грудня", "", "dnipro-primary") == "not_news:dp_calendar"
    assert pf.kharkiv_routine_reason("Відділ розвитку підприємництва інформує", "До уваги суб'єктів господарювання", "dnipro-primary") == "not_news:dp_inform_notice"
    assert pf.kharkiv_routine_reason("КП «Дніпроводоканал» інформує", "Тимчасово припинено водопостачання на вул. Робоча", "dnipro-primary") == ""
    assert pf.kharkiv_routine_reason("Що відзначають в Україні та світі 16 грудня", "", "kharkiv-primary") == ""


def test_same_source_story_option_only_dnipro_primary():
    assert _cfg("regions/dnipro-primary/config.yaml")["dedup"]["semantic"].get("same_source_story") is True
    assert not _cfg("regions/kharkiv-primary/config.yaml")["dedup"]["semantic"].get("same_source_story")


def test_police_shooter_posts_merge_within_channel():
    from newsfeed.semantic_dedup import score_pair, Idf
    s = settings({"topic_enabled": True, "skip_same_source": True, "same_source_story": True})
    a = make_doc(1, "Сьогодні вранці поліцейські Дніпропетровщини ліквідували чоловіка, якого розшукували за вбивство двох поліцейських та військовослужбовця",
                 "Сьогодні вранці аеророзвідники виявили озброєного чоловіка. Поліцейські батальйону поліції особливого призначення його ліквідували.",
                 "2026-12-16 06:32:21", "tg-police")
    b = make_doc(2, "На Дніпропетровщині поліцейські спецпідрозділу ліквідували стрільця, причетного до вбивства військовослужбовця та двох поліцейських",
                 "16 грудня близько 07:00 чоловік повернувся за місцем свого проживання. Поліцейські застосували заходи та ліквідували стрільця.",
                 "2026-12-16 06:50:13", "tg-police")
    a.emb = np.array([1.0, 0.0]); b.emb = np.array([0.929, (1 - 0.929 ** 2) ** 0.5])
    tv = lambda d: np.array([1.0, 0.0]) if d is a else np.array([0.952, (1 - 0.952 ** 2) ** 0.5])
    r = score_pair(a, b, Idf([a, b]), s, title_vec=tv)
    assert r["duplicate"] and r["rule"].startswith("same_source_samestory"), r
    r = score_pair(a, b, Idf([a, b]), settings({"topic_enabled": True, "skip_same_source": True}), title_vec=tv)
    assert not r["duplicate"]



@pytest.mark.parametrize("title,expected", [
    ("Яких фахівців навчатимуть за бюджет у коледжах Кам’янського: рішення уряду", "mid"),
    ("У Кривому Розі автобус No8 тимчасово змінив маршрут: дві зупинки не працюватимуть", "mid"),
    ("На Ігрені у Дніпрі після смерті господаря залишилися близько 50 кіз: чим завершилася історія", "mid"),
    ("Станіслав ЯСКЕВИЧ з Кривого Рогу поліг в бою на Донеччині", "high"),
    ("Майже 40 маршрутів без оплати: який транспорт у Дніпрі став безкоштовним", "high"),
    ("Міськрада ухвалила бюджет на 2027 рік", "high"),
])
def test_dnipro_priority_sanity(title, expected):
    from newsfeed import volume_control as vc
    assert vc.priority_of(title, region_id="dnipro") == expected


def test_shooter_cross_outlet_duplicate_is_merged_by_current_code():
    """16.12: the pair was published at 08:38/09:22 Kyiv, before the Dnipro port (11:14); the
    current semantic check merges it (strong_embedding), so no extra rule is needed."""
    from newsfeed.semantic_dedup import score_pair, Idf
    s = settings({"topic_enabled": True, "skip_same_source": True})
    a = make_doc(1, "У Кам’янському районі завершилася спецоперація: підозрюваного у вбивстві ліквідували",
                 "На Дніпропетровщині завершилася спеціальна поліцейська операція з розшуку чоловіка, якого підозрювали "
                 "у вбивстві військовослужбовця та двох поліцейських. Поліцейські ліквідували його.",
                 "2026-12-16 06:36:00", "kamenskoe-city")
    b = make_doc(2, "Після вбивства військового та двох поліцейських стрільця ліквідували на Дніпропетровщині",
                 "На Дніпропетровщині завершилася масштабна операція з пошуку озброєного чоловіка, якого підозрювали "
                 "у вбивстві військовослужбовця та двох правоохоронців. Спецпризначенці ліквідували нападника.",
                 "2026-12-16 07:15:56", "kr-informator")
    a.emb = np.array([1.0, 0.0]); b.emb = np.array([0.9564, (1 - 0.9564 ** 2) ** 0.5])
    r = score_pair(a, b, Idf([a, b]), s)
    assert r["duplicate"], r
