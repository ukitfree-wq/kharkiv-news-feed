"""Regression: 17.12.2026 false Kharkiv attack-wave summaries 1355 (130-char stub, «по Харкова», oblast
Kupiansk labelled as Kharkiv city) and 1438 (Kupiansk retellings + a Kyivskyi district FPV strike).
"""
from datetime import datetime, timezone
from pathlib import Path

from newsfeed import attack_wave as aw

UTC = timezone.utc

# Exact posts from the kharkiv-primary state (L) and the Kharkiv media peer export (P), 17.12.2026.
POSTS = {
    'L2884': {'feed_id': 'tg-prokuratura', 'title': 'На Куп’янщині внаслідок атаки БпЛА на авто загинула людина, є поранений', 'published_at': '2026-12-17 11:55:58', 'extraction_status': 'ok', 'skip_reason': '', 'content_text': 'На Куп’янщині внаслідок атаки БпЛА на авто загинула людина, є поранений\nЗа даними слідства, 17 грудня близько 12:00 у селі Плоске Куп’янського району російський безпілотник влучив у цивільний автомобіль.\nЗагинув 86-річний чоловік.\nЩе один чоловік, 66 років, зазнав вибухового поранення.\nЗа процесуального керівництва прокурорів розпочато досудове розслідування за фактом воєнного злочину, що спричинив загибель людини (ч. 2 ст. 438 КК України).', 'lead_image': 'https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/img/9e4f0f5edebd5b38f673.jpg', 'ever_published': 1, 'canonical_url': 'https://t.me/prokuratura_kharkiv/31707', 'source_url': 'https://t.me/prokuratura_kharkiv/31707'},
    'P6297': {'feed_id': 'dumka', 'title': 'Росіяни атакували цивільне авто на Куп’янщині: загинув чоловік', 'published_at': '2026-12-17 12:00:28', 'extraction_status': 'duplicate_semantic', 'skip_reason': 'cross:duplicate_semantic:of=peer:kharkiv-primary:2884;rule=cross:emb=0.969;kw=0.83;ent=1.00;emb=0.9689;kw=0.8291;ent=1.0;anchors=@плоск', 'content_text': 'У селі Плоске Харківської області внаслідок удару російського безпілотника по цивільному авто загинув 86-річний чоловік.\nПро це повідомила Харківська обласна прокуратура, передає "Думка".\nЗа даними слідства, 17 грудня близько 12:00 у селі Плоске Куп’янського району російський безпілотник влучив у цивільний автомобіль.\nУнаслідок атаки загинув 86-річний чоловік.\nЩе один цивільний, віком 66 років, отримав вибухове поранення.\nЗа процесуального керівництва прокурорів розпочато досудове розслідування за фактом воєнного злочину, що спричинив загибель людини (ч. 2 ст. 438 КК України).', 'lead_image': 'https://dumka.media/static/img/_/_/____8699_512x290.jpg', 'ever_published': 0, 'url': 'https://dumka.media/ukr/war/1797508830-rosiyani-atakuvali-tsivilne-avto-na-kup-yanshchini-zaginuv-cholovik', 'body_len': 583},
    'P6298': {'feed_id': 'atn', 'title': 'Російський дрон атакував цивільне авто на Харківщині, є загиблий та поранений', 'published_at': '2026-12-17 12:03:23', 'extraction_status': 'duplicate_semantic', 'skip_reason': 'duplicate_semantic:of=6297;rule=strong_embedding;emb=0.9757;kw=0.8128;ent=1.0;anchors=@плоск', 'content_text': '17 грудня російський безпілотник влучив у цивільний автомобіль у Куп’янському районі Харківської області. Внаслідок атаки загинув чоловік, ще один дістав поранення.\nПро це повідомили у Харківській обласній прокуратурі.\nАтака сталася близько 12:00 у селі Плоске.\nЗагиблому було 86 років. Ще один чоловік, віком 66 років, зазнав вибухового поранення.\nЗа процесуального керівництва прокурорів розпочато досудове розслідування за фактом воєнного злочину, що спричинив загибель людини (ч. 2 ст. 438 КК України).', 'lead_image': '', 'ever_published': 0, 'url': 'https://atn.ua/ukraine/rosijskyj-dron-atakuvav-tsyvilne-avto-na-kharkivshchyni-ie-zahyblyj-ta-poranenyj-533955', 'body_len': 506},
    'P6301': {'feed_id': '2day', 'title': 'Російський дрон поцілив в автівку — на Харківщині загинула людина', 'published_at': '2026-12-17 12:07:00', 'extraction_status': 'duplicate_semantic', 'skip_reason': 'duplicate_semantic:of=6298;rule=strong_embedding;emb=0.9709;kw=0.6166;ent=1.0;anchors=', 'content_text': "17 грудня росіяни атакували цивільний автомобіль у селі Плоске Куп'янського району.\nБлизько 12:00 російський безпілотник влучив в автомобіль, повідомили у Харківській обласній прокуратурі. Внаслідок атаки загинув 86-річний чоловік. Ще один чоловік віком 66 років отримав вибухове поранення.\nЗа фактом російського обстрілу правоохоронці розпочали розслідування за ч. 2 ст. 438 КК України (воєнний злочин, що спричинив загибель людини).\nРаніше\nKHARKIV Today\nписав, що 15 грудня російські FPV-дрони атакували два цивільні автомобілі у передмісті Харкова. У Руській Лозовій постраждав 59-річний водій. Ще одну автівку атакували на дорозі між Дергачами та Черкаською Лозовою, там обійшлося без постраждалих.", 'lead_image': 'https://2day.kh.ua/sites/default/files/styles/glavnoe/public/2026-07/opto_0.jpg?h=29234840&itok=bLwLWIVX', 'ever_published': 0, 'url': 'https://2day.kh.ua/ua/kharkow/na-kupyanshchyni-rosiyskyy-dron-atakuvav-avto-ye-zahyblyy', 'body_len': 702},
    'P6303': {'feed_id': 'status-quo', 'title': 'Двоє літніх чоловіків віком 86 і 66 років потрапили під удар російського безпілотника поблизу Куп’янська', 'published_at': '2026-12-17 12:15:00', 'extraction_status': 'duplicate_semantic', 'skip_reason': 'cross:duplicate_semantic:of=peer:kharkiv-primary:2884;rule=cross:emb=0.967;kw=0.58;ent=1.00;emb=0.9674;kw=0.5801;ent=1.0;anchors=', 'content_text': 'У Куп’янському районі російський безпілотник завдав удару по цивільному автомобілю в селі Плоске — одна людина загинула, одна отримала поранення. За даними слідства, атака сталася 17 грудня близько 12:00. Загинув 86-річний чоловік. 66-річний чоловік отримав вибухове поранення.\nЗа фактом військового злочину, що спричинив загибель людини, розпочато досудове розслідування. Провадження відкрито за ч. 2 ст. 438 КК України — порушення законів і звичаїв війни, що спричинило загибель людини. Розслідування ведеться під процесуальним керівництвом прокурорів.', 'lead_image': 'https://www.sq.com.ua/img/news/2026/12/17/Screenshot_482-sq.jpg', 'ever_published': 0, 'url': 'https://sq.com.ua/ukr/novini/17.12.2026/dvoje-litnix-colovikiv-vikom-86-i-66-rokiv-potrapili-pid-udar-rosiiskogo-bezpilotnika-poblizu-kupyanska', 'body_len': 554},
    'P6307': {'feed_id': 'dumka', 'title': 'Харківщина отримає від Кабміну додаткові кошти на резервне живлення для багатоповерхівок', 'published_at': '2026-12-17 12:03:16', 'extraction_status': 'held_cap', 'skip_reason': 'daily_cap:mid', 'content_text': 'Кабінет міністрів України пітримав рішення про виділення додаткових 150 млн грн із резервного фонду держбюджету на придбання незалежних джерел електроенергії для багатоквартирних будинків, серед яких і Харківщина. Про це повідомляють у Міністерстві економіки та довкілля України, передає "Думка". За даними міністерства, додаткове фінансування дозволить забезпечити резервним живленням ще близько 600 багатоквартирних будинків у Дніпропетровській, Запорізькій, Київській, Полтавській, Сумській та Харківській областях, а також у Києві. "В умовах постійних атак росії на українську енергетичну інфраструктуру важливо забезпечити безперебійну роботу критично важливих систем у житлових будинках. Навіть під час тривалих відключень електроенергії люди мають залишатися з теплом і водою. Додаткові 150 млн грн із резервного фонду держбюджету дозволять співвласникам ще майже 600 багатоквартирних будинків придбати обладнання для автономного енергозабезпечення та зменшити залежність від перебоїв з електропостачанням", - зазначив міністр економіки та довкілля України Олександр Кравченко. Розмір державної допомоги залежить від поверховості та технічних характеристик будинку та становить від 100 до 300 тис. грн. Так, у межах додаткового фінансування передбачене надання допомоги у розмірах: 100 тис. грн - для 88 будинків висотою до шести поверхів включно; 200 тис. грн - для 103 будинків від семи до шістнадцяти поверхів включно; 300 тис. грн - для 402 будинків від сімнадцяти поверхів, будинків із прибудованими, вбудованими або даховими котельнями, а також будинків від чотирьох до шістнадцяти поверхів, які мають три і більше під\'їздів. Загалом додаткове фінансування розраховане на 593 багатоквартирні будинки. Кошти на безповоротній основі спрямують Міністерству розвитку громад та територій України для подальшого надання державної допомоги. За даними Мінрозвитку, у межах реалізації програми вже схвалено 3 тис. 294 заяви на отримання державної допомоги на загальну суму майже 800 млн грн. Як відомо, експериментальний проєкт із надання державної допомоги на придбання незалежних джерел електроенергії для багатоквартирних будинків уряд запровадив у січні цього року. Головна мета - забезпечити безперебійну роботу систем життєзабезпечення будинків під час аварійних і планових відключень електроенергії. А подати заяву на отримання такої допомоги можна через держпортал "Дія". Новинит Харкова сьогодні: Міжнародні партнери передали обладнання для енергетики Харківщини', 'lead_image': 'https://dumka.media/static/img/b/5/b51855f3_0233_4da5_8318_7768bde5808b_512x290.jpg', 'ever_published': 0, 'url': 'https://dumka.media/ukr/suspilstvo/1797509797-harkivshchina-otrimae-vid-kabminu-dodatkovi-koshti-na-rezervne-zhivlennya-dlya-bagatopoverhivok', 'body_len': 2475},
    'P6311': {'feed_id': 'nakypilo', 'title': 'На Куп’янщині російський дрон атакував цивільне авто', 'published_at': '2026-12-17 12:38:04', 'extraction_status': 'duplicate_semantic', 'skip_reason': 'duplicate_semantic:of=6298;rule=strong_embedding;emb=0.9826;kw=0.7471;ent=1.0;anchors=', 'content_text': 'У селі Плоске Куп’янського району внаслідок російської атаки загинув чоловік, ще один зазнав поранення.\nПро це\nповідомила\nХарківська обласна прокуратура.\n17 грудня близько 12:00 російський безпілотник влучив у цивільний автомобіль.\nУнаслідок удару загинув 86-річний чоловік. Ще один чоловік, 66 років, зазнав вибухового поранення.', 'lead_image': 'https://nakypilo.ua/wp-content/uploads/2022/07/Alert-1024x324.png', 'ever_published': 0, 'url': 'https://nakypilo.ua/novyny/na-kupianshchyni-rosiiskyi-dron-atakuvav-tsyvilne-avto', 'body_len': 330},
    'P6313': {'feed_id': 'infocity', 'title': 'Російський дрон вдарив по авто на Харківщині: є загиблий та поранений', 'published_at': '2026-12-17 12:42:00', 'extraction_status': 'duplicate_semantic', 'skip_reason': 'duplicate_semantic:of=6298;rule=strong_embedding;emb=0.9748;kw=0.8358;ent=1.0;anchors=', 'content_text': '17 грудня близько 12:00 у селі Плоске Куп’янського району ворожий БпЛА влучив у цивільний автомобіль. Про це інформує\nІнфосіті\n.\nВнаслідок удару загинув 86-річний чоловік.\nЩе один чоловік, 66 років, зазнав вибухового поранення.\nЗа процесуального керівництва прокурорів розпочато досудове розслідування за фактом воєнного злочину, що спричинив загибель людини (ч. 2 ст. 438 КК України).\nОСТАННІ НОВИНИ', 'lead_image': 'https://infocity.kharkiv.ua/wp-content/uploads/2026/12/8569.jpg', 'ever_published': 0, 'url': 'https://infocity.kharkiv.ua/proisshestvija/rosijskyj-dron-vdaryv-po-avto-na-kharkivshchyni-ie-zahyblyj-ta-poranenyj', 'body_len': 513},
    'P6316': {'feed_id': 'dumka', 'title': 'Момент удару по Харкову 17 грудня потрапив на камеру – соцмережі', 'published_at': '2026-12-17 12:48:54', 'extraction_status': 'ok', 'skip_reason': '', 'content_text': 'У Харкові російський FPV-дрон 17 грудня атакував дорогу. Відео опублікував харківський адвокат, повідомляє "Думка". На відео з реєстратора в автомобіль потрапив момент удару по Харкову 17 грудня. Як стало відомо, російський FPV-дрон ударив по вулиці Жилярді у Київському районі в той момент, коли дорогою їхали цивільні автомобілі. https://www.facebook.com/Marzoniavvocato/videos/1232-%D0%BE%D0%B1%D1%8B%D1%87%D0%BD%D0%B0%D1%8F-%D1%85%D0%B0%D1%80%D1%8C%D0%BA%D0%BE%D0%B2%D1%81%D0%BA%D0%B0%D1%8F-%D1%83%D0%BB%D0%B8%D1%86%D0%B0-%D1%81%D0%BF%D1%83%D1%81%D0%BA-%D0%B6%D0%B8%D0%BB%D1%8F%D1%80%D0%B4%D0%B8-%D1%81%D0%BD%D0%B5%D0%B3-%D1%81%D0%BE%D0%BB%D0%BD%D1%86%D0%B5-%D0%BC%D0%B0%D1%88%D0%B8%D0%BD%D1%8B-%D0%B5%D0%B4%D1%83%D1%82-%D0%BF%D0%BE-%D0%B4%D0%B5%D0%BB%D0%B0%D0%BC123/1860769169387603/ "12:33 – вибух за кілька метрів від дороги. Водій проїжджає крізь дим. Злякатися він, швидше за все, не встиг. Злякається ввечері. Або вночі. Або через рік. Так тут виглядає звичайна поїздка на роботу. Майже п\'ять років", – написав адвокат.', 'lead_image': 'https://dumka.media/static/img/_/_/____8700_512x290.jpg', 'ever_published': 1, 'url': 'https://dumka.media/ukr/suspilstvo/1797511736-moment-udaru-po-harkovu-17-grudnya-potrapiv-na-kameru-sotsmerezhi', 'body_len': 572},
}


def item(key):
    d = dict(POSTS[key])
    d["key"] = key
    d["content_html"] = ""
    return d


def waves_of(keys):
    items = [item(k) for k in keys]
    local = [x for x in items if x["key"].startswith("L")]
    peer = [x for x in items if x["key"].startswith("P")]
    pool = aw.wave_pool(local, peer)
    return pool, aw.split_waves(aw.collapse_retellings(aw.dedupe_reports(pool), "kharkiv"))


WAVE_1355 = ["L2884", "P6297", "P6307", "P6298", "P6301", "P6303"]
WAVE_1438 = ["P6311", "P6313", "P6316"]

STUB_1355 = ('<p><img alt="" src="https://ukitfree-wq.github.io/kharkiv-news-feed/kharkiv-primary/img/71468dab4b66bc167ba4.jpg"/></p>'
             '<p>17.12.2026 з 13:55 до 14:15 російські війська атакували Харків (БпЛА). За останніми даними, '
             'загинула одна людина та постраждала одна людина.</p>')


def test_funding_post_is_not_a_strike_report():
    d = item("P6307")
    assert aw.wave_exclusion_reason(d) == "policy_funding"
    pool, _ = waves_of(WAVE_1355)
    assert "P6307" not in {x["key"] for x in pool}
    for k in ("L2884", "P6297", "P6316"):
        assert aw.wave_exclusion_reason(item(k)) == "", k


def test_media_retellings_of_kupiansk_incident_collapse_to_one_report():
    _, waves = waves_of(WAVE_1355)
    assert len(waves) == 1
    assert len(waves[0]) == 1
    assert aw.summary_schedule(waves[0]) == []


def test_false_wave_1355_is_not_emitted():
    _, waves = waves_of(WAVE_1355)
    rows = aw.summaries_for("kharkiv", "kharkiv-primary", waves, datetime(2026, 12, 17, 12, 40, tzinfo=UTC))
    assert rows == []


def test_false_wave_1438_is_not_emitted():
    # 2 retellings of the Kupiansk car strike + 1 FPV strike on Zhyliardi St (Kyivskyi district) = 2 incidents.
    _, waves = waves_of(WAVE_1438)
    assert all(len(w) < 3 for w in waves)
    rows = aw.summaries_for("kharkiv", "kharkiv-primary", waves, datetime(2026, 12, 17, 13, 15, tzinfo=UTC))
    assert rows == []


def _raw_wave_1355():
    items = [item(k) for k in WAVE_1355 if k != "P6307"]
    return aw.split_waves(aw.dedupe_reports(items))


def _published(tmp_path: Path, link: str, title: str, body: str) -> Path:
    d = tmp_path / "kharkiv-primary"
    d.mkdir(parents=True, exist_ok=True)
    (d / "news_feed.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        f'<channel><item><title>{title}</title><link>{link}</link><description><![CDATA[{body}]]></description>'
        f'<content:encoded><![CDATA[{body}]]></content:encoded></item></channel></rss>', encoding="utf-8")
    return tmp_path


def test_published_stub_1355_is_not_reemitted(tmp_path):
    # Even if the wave were still formed from the raw (uncollapsed) reports, the frozen stub is dropped.
    waves = _raw_wave_1355()
    assert any(aw.summary_schedule(w) for w in waves)
    wid = aw.wave_id_for("kharkiv", waves[0])
    root = _published(tmp_path, f"{aw.SITE}/wave/{wid}/summary",
                      "Підсумок атаки: БпЛА вдарили по Харкова: є загиблий та є поранені", STUB_1355)
    rows = aw.summaries_for("kharkiv", "kharkiv-primary", waves, datetime(2026, 12, 17, 12, 40, tzinfo=UTC),
                            None, None, root)
    assert rows == []


def test_stub_detection():
    assert aw.summary_stub_reason(STUB_1355).startswith("short:")
    rich = "<p>" + "Лід про атаку. " * 20 + "</p><p>" + "Деталі удару по району. " * 20 + "</p>"
    assert aw.summary_stub_reason(rich) == ""
    one_para = "<p>" + "Одне речення без деталей. " * 40 + "</p>"
    assert aw.summary_stub_reason(one_para) == "no_detail_paragraphs"


def test_oblast_strike_is_not_labelled_kharkiv_city():
    waves = _raw_wave_1355()
    title, body = aw.build_summary("kharkiv", waves[0], None)
    assert "Куп'янщин" in title and "Харкова" not in title and "Харкову" not in title
    assert "атакували Куп'янщину" in body
    assert "атакували Харків" not in body
    assert "Плоске" in body and "86" in body


def test_grammar_po_dative_all_regions():
    base = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    expect = {"kharkiv": ("по Харкову", "Харкова"), "odesa": ("по Одесі", "Одеси"), "dnipro": ("по Дніпру", "Дніпра")}
    for fam, (good, bad) in expect.items():
        city = {"kharkiv": "Харкові", "odesa": "Одесі", "dnipro": "Дніпрі"}[fam]
        reps = []
        for i in range(3):
            reps.append({"key": f"X{i}", "feed_id": "tg-oda", "title": f"Ворог атакував дроном, влучання {i}",
                         "content_text": f"У {city} ворог атакував безпілотником житловий будинок, пошкоджено вікна, влучання {i}.",
                         "published_at": base.replace(minute=5 * i).strftime("%Y-%m-%d %H:%M:%S"),
                         "canonical_url": f"https://t.me/x/{i}"})
        waves = aw.split_waves(aw.dedupe_reports(reps))
        title, body = aw.build_summary(fam, waves[0], None)
        assert good in title, (fam, title)
        assert f"по {bad}" not in title, (fam, title)
        legacy = aw.wave_title(fam, waves[0], waves[0][0])
        assert f"по {bad}" not in legacy, (fam, legacy)
