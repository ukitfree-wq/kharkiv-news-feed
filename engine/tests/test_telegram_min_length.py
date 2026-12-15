"""Telegram-only minimum body length (output.telegram_min_body_chars)."""
from __future__ import annotations

import glob

import yaml

from newsfeed import min_length as ml
from newsfeed.store import connect

THIN_TITLE = 'Комунальники монтують новорічні декорації в саду ім. Шевченка'
THIN_TEXT = (THIN_TITLE + '. Зокрема, вони прикрашають головну ялинку саду та розміщують живі ялинки біля будинків '
             'казкового містечка. Крім того, декоратори вже прикрасили дерева вздовж озер і зараз оздоблюють альтанки.')
ATTACK_TITLE = 'На Купʼянщині внаслідок ворожого удару загинув мирний мешканець'
ATTACK_TEXT = (ATTACK_TITLE + '\nЗа даними слідства, 11 грудня близько 15:00 у селі Старовірівка Куп’янського району '
               'російський FPV-дрон влучив в автомобіль «ВАЗ».\nЗагинув 78-річний чоловік.\nЗа процесуального керівництва '
               'прокурорів розпочато досудове розслідування за фактом воєнного злочину.')
GRID_TITLE = 'За інформацією Ізюмського РЕМ, наразі в звʼязку з пошкодженнями електромережі знеструмлені абоненти'
GRID_TEXT = (GRID_TITLE + '\nцентральної частини м.Ізюм (включно з районом Нижнього міста),\nчастини району Гончарівки.\n'
             'Складність пошкоджень не дозволяє виконати роботи сьогодні, в темний час доби. Роботи по відновленню '
             'електропостачання будуть продовжені завтра. Просимо з розумінням поставитись до тимчасових незручностей.')
LONG_TEXT = 'Харківська міська рада повідомила про рішення сесії та його наслідки для громади. ' * 9


def test_thin_telegram_post_dropped():
    n = ml.body_length('', THIN_TEXT)
    assert 250 <= n < 550
    assert ml.telegram_min_length_reason(THIN_TITLE, '', THIN_TEXT, 550, 250) == f'not_news:tg_too_short:{n}'


def test_long_telegram_post_kept():
    assert ml.body_length('', LONG_TEXT) >= 550
    assert ml.telegram_min_length_reason('Сесія', '', LONG_TEXT, 550, 250) == ''


def test_short_attack_report_exempt():
    assert 250 <= ml.body_length('', ATTACK_TEXT) < 550
    assert ml.telegram_min_length_reason(ATTACK_TITLE, '', ATTACK_TEXT, 550, 250) == ''


def test_attack_report_below_general_floor_not_exempt():
    assert ml.telegram_min_length_reason('Ворог завдав удару', '', 'Ворог завдав удару по Харкову.', 550, 250) != ''


def test_grid_damage_outage_exempt_as_service_notice():
    # 15.12.2026: emergency power-cut notices (here: grid damage) are service notices and are
    # exempt from the Telegram minimum (see tests/test_service_notice_exemption.py).
    assert ml.body_length('', GRID_TEXT) < 550
    assert ml.telegram_min_length_reason(GRID_TITLE, '', GRID_TEXT, 550, 250) == ''


def test_safety_advice_mentioning_fire_not_exempt():
    assert not ml.is_incident_report('Правила пожежної безпеки під час відключень світла')
    assert not ml.is_incident_report('Пам’ять, що живе в серцях: згадуємо загиблих захисників')


def test_generic_title_attack_lead_exempt():
    assert ml.is_incident_report('Про поточну ситуацію з місця події розповів заступник міського голови',
                                 'Наразі на місці ворожого удару працюють співробітники районної адміністрації, '
                                 'які фіксують пошкодження.')


def test_operational_summary_exempt():
    assert ml.telegram_min_length_reason('Оперативна інформація по Куп’янському району станом на 10:00', '',
                                         'Оперативна інформація. Обстрілів не було.', 550, 250) == ''


def test_zero_disables():
    assert ml.telegram_min_length_reason(THIN_TITLE, '', THIN_TEXT, 0, 250) == ''


def test_config_only_primary_feeds_550():
    for f in ['config.yaml'] + sorted(glob.glob('regions/*/config.yaml')):
        out = yaml.safe_load(open(f, encoding='utf-8')).get('output') or {}
        if 'primary' in f:
            assert int(out.get('telegram_min_body_chars') or 0) == 550, f
        else:
            assert not out.get('telegram_min_body_chars'), f


def test_backfill_only_telegram_rows(tmp_path):
    conn = connect(tmp_path / 'state.db')
    rows = [
        (1, THIN_TITLE, THIN_TEXT, 'https://t.me/kharkivcity/1'),
        (2, THIN_TITLE, THIN_TEXT, 'https://www.example.com/news/1'),
        (3, ATTACK_TITLE, ATTACK_TEXT, 'https://t.me/prokuratura_kharkiv/2'),
        (4, 'Сесія', LONG_TEXT, 'https://t.me/kharkivcity/3'),
    ]
    for id_, title, text, url in rows:
        conn.execute(
            "INSERT INTO articles (id, title, content_text, content_html, published_at, extraction_status, skip_reason, "
            "source_url, canonical_url, url_hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (id_, title, text, '', '2026-12-10 11:30:00', 'ok', '', url, url, f'h{id_}'))
    conn.commit()
    cands = [dict(r) for r in conn.execute('SELECT * FROM articles')]
    assert ml.backfill_telegram_min_length(conn, cands, 550, 250) == 1
    got = {r[0]: (r[1], r[2] or '') for r in conn.execute('SELECT id, extraction_status, skip_reason FROM articles')}
    assert got[1][0] == 'not_news' and got[1][1].startswith('not_news:tg_too_short:')
    assert got[2][0] == 'ok' and got[3][0] == 'ok' and got[4][0] == 'ok'
