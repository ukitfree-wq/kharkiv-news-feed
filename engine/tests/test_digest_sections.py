"""Live «головне за день» chronicles: non-local sections are checked like titles (18.12.2026)."""
import sqlite3

import pytest

from newsfeed import generic_topics as g
from newsfeed.digest_sections import backfill_digest_sections, filter_digest, split_sections

IMG = '<p><img alt="" src="https://ukitfree-wq.github.io/kharkiv-news-feed/img/7a9db80e594b870a787d.webp"/></p>\n'
CRIMEA = (
    '<div><p><em><span><span>Основні новини доби – у хроніці МГ «Об’єктив»: Кримський міст атакували '
    'Сили оборони України.</span></span></em></p><h4><span><span>07:36</span></span></h4>'
    '<h2>СОУ добивають Кримський міст: пошкоджена залізнична арка</h2><p>Вранці 18 грудня '
    '<a href="https://www.objectiv.tv/uk/objectively/2026/12/18/sou-dobivayut-krimskij-mist-poshkodzhena-zaliznichna-arka/">'
    'стало відомо</a>, що українські військові знову масовано атакували міст над Керченською протокою.</p>'
    '<p>“Повідомляється про пошкодження залізничної арки. Рух поїздів зупинено”, – написав Стерненко.</p></div>'
)
LOCAL = (
    '<h4><span><span>07:15</span></span></h4><h2><span><span>Вночі та вранці безпілотники кружляли над '
    'Харківщиною</span></span></h2><p><span><span>О 00:58 Повітряні сили ЗСУ написали про ударний '
    'безпілотник, який летів на Харків із півночі.</span></span></p>'
)
TITLE = 'Новини Харкова 18 грудня 2026 року – головне за день'
URL = 'https://www.objectiv.tv/uk/objectively/2026/12/18/novini-harkova-18-grudnya-2026-roku-golovne-za-den/'


@pytest.fixture(autouse=True)
def kharkiv_media(monkeypatch):
    monkeypatch.delenv("NEWSFEED_CONFIG", raising=False)
    g._PLACES.clear()
    yield
    g._PLACES.clear()


def test_split_sections_keeps_time_stamp_with_heading():
    prefix, secs = split_sections(IMG + CRIMEA)
    assert len(secs) == 1
    assert secs[0][0] == 'СОУ добивають Кримський міст: пошкоджена залізнична арка'
    assert secs[0][1].startswith('<h4>')
    assert 'хроніці' in prefix


def test_crimean_bridge_only_chronicle_is_dropped():
    new_html, dropped, all_dropped = filter_digest(TITLE, IMG + CRIMEA, URL, 'kharkiv')
    assert all_dropped and new_html is None
    assert dropped == ['СОУ добивають Кримський міст: пошкоджена залізнична арка']


def test_local_chronicle_untouched():
    html = IMG + '<div><p><em>Основні новини доби – у хроніці МГ «Об’єктив»: як минула ніч.</em></p>' + LOCAL + '</div>'
    assert filter_digest('Новини Харкова 16 грудня 2026 року – головне за день', html, '', 'kharkiv') == (None, [], False)


def test_mixed_chronicle_loses_only_non_local_section():
    html = IMG + '<div><p><em>Основні новини доби – у хроніці МГ «Об’єктив»: як минула ніч.</em></p>' + LOCAL + '</div>'
    crimea_sec = split_sections(CRIMEA)[1][0][1]
    mixed = html.replace('</div>', crimea_sec + '</div>')
    new_html, dropped, all_dropped = filter_digest(TITLE, mixed, URL, 'kharkiv')
    assert not all_dropped and new_html is not None
    assert 'Кримський міст' not in new_html and 'Керченською' not in new_html
    assert 'безпілотники кружляли над' in new_html
    assert new_html.count('<div') == new_html.count('</div>')


def test_regular_article_with_h2_not_touched():
    html = '<h2>СОУ добивають Кримський міст</h2><p>Текст</p>'
    assert filter_digest('Якась звичайна новина', html, 'https://example.com/a', 'kharkiv') == (None, [], False)


@pytest.mark.parametrize('cfg', ['regions/lviv/config.yaml', 'regions/world/config.yaml'])
def test_lviv_and_world_exempt(monkeypatch, cfg):
    monkeypatch.setenv('NEWSFEED_CONFIG', cfg)
    g._PLACES.clear()
    assert filter_digest('Головні новини дня', IMG + CRIMEA, URL, cfg.split('/')[1]) == (None, [], False)


def _db(rows):
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute('CREATE TABLE articles (id INTEGER PRIMARY KEY, title TEXT, source_url TEXT, canonical_url TEXT,'
                 ' content_html TEXT, content_text TEXT, content_len INTEGER, extraction_status TEXT, skip_reason TEXT)')
    for i, (title, url, html, status) in enumerate(rows, 1):
        conn.execute('INSERT INTO articles VALUES (?,?,?,?,?,?,?,?,?)', (i, title, url, url, html, '', 0, status, ''))
    return conn


def test_backfill_marks_stored_chronicle_not_news():
    conn = _db([(TITLE, URL, IMG + CRIMEA, 'ok'),
                ('Удар трьох БПЛА по Ізюму', 'https://example.com/izyum', '<p>Ізюм</p>', 'ok')])
    rows = conn.execute('SELECT * FROM articles').fetchall()
    assert backfill_digest_sections(conn, rows, 'kharkiv') == 1
    got = {r['id']: (r['extraction_status'], r['skip_reason']) for r in conn.execute('SELECT * FROM articles')}
    assert got[1] == ('not_news', 'not_news:digest_non_local')
    assert got[2][0] == 'ok'
