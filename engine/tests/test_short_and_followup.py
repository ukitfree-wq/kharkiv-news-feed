"""Minimum source-body length (output.min_body_chars) and follow-up updates (dedup:update_followup)."""
from __future__ import annotations

import glob

import hashlib

import numpy as np
import yaml

from newsfeed import min_length as ml
from newsfeed import update_followup as uf
from newsfeed.store import connect

VERB_HTML = ('<p>На щастя, постраждалих немає.</p>\n<p>Наразі з’ясовуємо обставини події.</p>\n'
             '<p><a href="https://t.me/vkarabanov">Віталій Карабанов | начальник Балаклійської МВА</a></p>\n'
             '<p>Джерело: <a href="https://t.me/balakleyamer/42107">Telegram-канал Балаклійської міської військової адміністрації</a></p>')
VERB_TEXT = ('Сьогодні ввечері на території Вербівського старостинського округу пролунав вибух.\n'
             'На щастя, постраждалих немає.\nНаразі з’ясовуємо обставини події.\n'
             'Віталій Карабанов | начальник Балаклійської МВА')
FOLLOW_TITLE = 'Кількість постраждалих внаслідок ворожої атаки по Одесі зросла до пʼяти людей'
FOLLOW_TEXT = FOLLOW_TITLE + '. З них троє госпіталізовані у стані середньої тяжкості. Усім постраждалим надається необхідна медична допомога.'
EARLIER_386_TITLE = 'За попередніми даними, троє людей постраждали внаслідок вечірньої атаки ворога по Одещині'
EARLIER_386_TEXT = (EARLIER_386_TITLE + '. Двоє з них госпіталізовані.\nПошкоджено фасад девʼятиповерхового житлового будинку, '
                    'з послідуючим загоранням балкону однієї з квартир. За іншою адресою пошкоджено адміністративну будівлю '
                    'приватної компанії. Пожежі наразі ліквідовані. На місці працюють усі екстрені служби.')
DNIPRO_CORRECTION = 'Внаслідок атаки на Дніпро пошкоджено підприємство, пожежа в багатоповерхівці не підтвердилася'


# ---------------------------------------------------------------- minimum length
def test_verbivskyi_post_length_excludes_signature_and_source():
    lines = ml.body_lines(VERB_HTML, VERB_TEXT)
    assert lines[0].startswith('Сьогодні ввечері на території Вербівського')  # opening line kept
    assert not any('Карабанов' in l or l.startswith('Джерело') for l in lines)
    assert ml.body_length(VERB_HTML, VERB_TEXT) == 146
    assert ml.min_length_reason('', VERB_HTML, VERB_TEXT, 250) == 'not_news:too_short:146'


def test_odesa_followup_length():
    assert ml.body_length('', FOLLOW_TEXT) == len(FOLLOW_TEXT)
    assert ml.min_length_reason(FOLLOW_TITLE, '', FOLLOW_TEXT, 250) == f'not_news:too_short:{len(FOLLOW_TEXT)}'


def test_inline_source_and_captions_not_counted():
    text = ('Фото t.me/kharkiv_pfc\nЛьвівські «Карпати» здобули виїзну перемогу. Джерело: Telegram-канал клубу')
    html = ('<div><figure><img src="x.jpg"/><figcaption><b>Фото</b> t.me/kharkiv_pfc</figcaption></figure>'
            '<p>Львівські «Карпати» здобули виїзну перемогу.</p></div>')
    assert ml.body_lines(html, text) == ['Львівські «Карпати» здобули виїзну перемогу.']
    meme = 'ФОТО: соц мережі\n' * 5
    assert ml.body_length('', meme) == 0


def test_operational_summary_exempt():
    assert ml.min_length_reason('Оперативна інформація по Ізюмському району', '', 'Коротко.', 250) == ''


def test_threshold_zero_disables():
    assert ml.min_length_reason('x', VERB_HTML, VERB_TEXT, 0) == ''


def test_config_threshold_regional_only():
    # 22.12.2026 (user decision): site feeds need >= 450 chars of body, so 2-3 sentence stubs
    # from media sites (dumka.media Saltivskyi drone flash, 277 chars) stay out. Official
    # Telegram *-primary feeds keep 250 so short attack flashes / waves remain intact.
    for f in ['config.yaml'] + sorted(glob.glob('regions/*/config.yaml')):
        out = yaml.safe_load(open(f, encoding='utf-8')).get('output')
        if 'world' in f:
            assert not out
        elif f.endswith('-primary/config.yaml'):
            assert out and int(out['min_body_chars']) == 250, f
        else:
            assert out and int(out['min_body_chars']) == 450, f


DUMKA_SALTIV_TITLE = 'Росіяни вдарили бойовим дроном по Салтівському району Харкова'
DUMKA_SALTIV_HTML = chr(10).join([
    '<p><img alt="" src="https://dumka.media/static/img/_/_/____8721_512x290.jpg"/></p>',
    '<div>',
    '<p>Російські війська завдали удару бойовим безпілотником по Салтівському району Харкова.</p>',
    '<p>Як передає "Думка", про це у своєму телеграм-каналі написав мер Харкова Ігор Терехов.</p>',
    '<p>За його даними, російські війська атакували Салтівський район міста бойовим дроном.</p>',
    '<p>Наслідки уточнюються.</p>',
    '</div>',
])


def test_dumka_saltivskyi_drone_stub_rejected_by_site_feed_threshold():
    n = ml.body_length(DUMKA_SALTIV_HTML)
    assert n == 277
    kh = int(yaml.safe_load(open('config.yaml', encoding='utf-8'))['output']['min_body_chars'])
    assert kh == 450
    assert ml.min_length_reason(DUMKA_SALTIV_TITLE, DUMKA_SALTIV_HTML, '', kh) == f'not_news:too_short:{n}'
    # It used to pass the old 250 floor (padded by the attribution line).
    assert ml.min_length_reason(DUMKA_SALTIV_TITLE, DUMKA_SALTIV_HTML, '', 250) == ''
    # A normal site story above 450 is kept.
    ok_html = '<p>' + ('Пілоти бригади вперше застосували в бою новий перехоплювач дронів. ' * 8) + '</p>'
    assert ml.body_length(ok_html) >= 450
    assert ml.min_length_reason('Бригада збила дрон', ok_html, '', kh) == ''


def _db(tmp_path):
    conn = connect(tmp_path / 'state.db')
    return conn


def _insert(conn, id_, title, text, published, status='ok', skip='', url=None):
    conn.execute(
        "INSERT INTO articles (id, title, content_text, content_html, published_at, extraction_status, skip_reason, "
        "canonical_url, url_hash) VALUES (?,?,?,?,?,?,?,?,?)",
        (id_, title, text, '', published, status, skip, url or f'https://example.com/{id_}', f'h{id_}'))
    conn.commit()


def test_backfill_min_length_marks_stored_rows(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, 1, 'Вибух', VERB_TEXT, '2026-12-10 19:02:57')
    _insert(conn, 2, 'Довга новина', 'Текст. ' * 80, '2026-12-10 19:10:00')
    rows = [dict(r) for r in conn.execute('SELECT * FROM articles')]
    assert ml.backfill_min_length(conn, rows, 250) == 1
    got = {r[0]: (r[1], r[2]) for r in conn.execute('SELECT id, extraction_status, skip_reason FROM articles')}
    assert got[1] == ('not_news', 'not_news:too_short:146')
    assert got[2][0] == 'ok'


# ---------------------------------------------------------------- follow-up updates
class FakeEmbedder:
    """Deterministic vectors: same event -> same direction."""

    def __init__(self, groups):
        self.groups = groups

    def embed(self, texts, batch=16):
        out = []
        for i, t in enumerate(texts):
            g = next((k for k, keys in self.groups.items() if any(x in t for x in keys)), f'other{i}')
            rng = np.random.default_rng(int(hashlib.md5(g.encode()).hexdigest()[:8], 16) % (2**32))
            v = rng.normal(size=32).astype('float32')
            out.append(v / np.linalg.norm(v))
        return out


def test_update_markers():
    assert uf.update_marker(FOLLOW_TITLE).startswith('casualty_count')
    assert uf.update_marker('У Харкові кількість загиблих зросла до трьох')
    assert uf.update_marker('Оновлено: графіки відключень')
    assert not uf.update_marker(DNIPRO_CORRECTION)
    assert not uf.update_marker('ОВА спростувала інформацію про пожежу, кількість постраждалих')
    assert not uf.update_marker('Уточнення: кількість постраждалих не зросла')
    assert not uf.update_marker('Харків 8 грудня : троє загиблих в Ізюмі, ще 21 постраждала')


FILLER = [
    ('У Харкові відкрили виставку сучасного мистецтва', 'У галереї на Сумській представили роботи молодих художників.'),
    ('Львівські трамваї змінять маршрути у вихідні', 'Через ремонт колії трамваї курсуватимуть інакше.'),
    ('Дніпро отримав нові автобуси від партнерів', 'Місто отримало десять автобусів для комунального перевізника.'),
    ('Одеський зоопарк поповнився рідкісними птахами', 'До зоопарку привезли пару рідкісних сов.'),
    ('Синоптики прогнозують потепління наприкінці тижня', 'Температура повітря зросте до плюс п’яти.'),
    ('У Кривому Розі відремонтували школу', 'У школі замінили вікна та оновили спортзал.'),
    ('Депутати Харківської облради підтримали програму', 'Програма передбачає підтримку малого бізнесу.'),
    ('Театр ляльок у Львові показав прем’єру', 'Нова вистава розповідає про пригоди котика.'),
]


def _fill(conn):
    # A realistic corpus: with a handful of docs no stem can reach the "distinctive" IDF (3.5).
    items = [(t, x) for t, x in FILLER for _ in range(12)]
    for k, (t, x) in enumerate(items):
        _insert(conn, 900 + k, f'{t} ({k})', x, f'2026-12-0{7 + k % 3} {k % 24:02d}:00:00')


def _follow_db(tmp_path, earlier_status='ok', earlier_skip=''):
    conn = _db(tmp_path)
    _insert(conn, 386, EARLIER_386_TITLE, EARLIER_386_TEXT, '2026-12-10 18:41:37', earlier_status, earlier_skip)
    _insert(conn, 397, FOLLOW_TITLE, FOLLOW_TEXT, '2026-12-10 19:38:37')
    _fill(conn)
    return conn


def test_odesa_followup_dropped(tmp_path):
    conn = _follow_db(tmp_path)
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles WHERE id=397")]
    emb = FakeEmbedder({'odesa_attack': ['постраждал']})
    dropped = uf.backfill_update_followups(conn, rows, [], emb, {})
    assert len(dropped) == 1 and dropped[0][0] == 397
    r = conn.execute('SELECT extraction_status, skip_reason FROM articles WHERE id=397').fetchone()
    assert r[0] == 'duplicate_semantic' and r[1].startswith('dedup:update_followup:of=386')


def test_earlier_dropped_as_too_short_still_counts(tmp_path):
    conn = _follow_db(tmp_path, 'not_news', 'not_news:too_short:362')
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles WHERE id=397")]
    emb = FakeEmbedder({'odesa_attack': ['постраждал']})
    assert len(uf.backfill_update_followups(conn, rows, [], emb, {})) == 1


def test_cross_feed_peer_reference(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, 397, FOLLOW_TITLE, FOLLOW_TEXT, '2026-12-10 19:38:37')
    _fill(conn)
    peer = {'id': 'peer:odesa:4561', 'title': EARLIER_386_TITLE, 'content_text': EARLIER_386_TEXT,
            'published_at': '2026-12-10 18:41:37'}
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles WHERE id=397")]
    emb = FakeEmbedder({'odesa_attack': ['постраждал']})
    dropped = uf.backfill_update_followups(conn, rows, [peer], emb, {})
    assert len(dropped) == 1 and 'of=peer:odesa:4561' in dropped[0][2]


def test_correction_not_dropped(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, 4182, 'Зайнялась пожежа в багатоповерхівці: в ОВА повідомили перші наслідки атаки на Дніпро',
            'Увечері 10 грудня російські війська атакують Дніпро. Після ворожого удару в одній із багатоповерхівок, '
            'попередньо, виникла пожежа. Про це повідомив начальник Дніпропетровської ОВА Олександр Ганжа.',
            '2026-12-10 18:43:45')
    _insert(conn, 4193, DNIPRO_CORRECTION,
            'Фахівці обстежили місця влучань у Дніпрі. Попередня інформація про займання в житловій багатоповерхівці, '
            'на щастя, не підтвердилася — пошкоджень зазнало підприємство. Про це повідомив голова Дніпропетровської '
            'ОВА Олександр Ганжа.', '2026-12-10 19:15:19')
    _fill(conn)
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles WHERE id=4193")]
    emb = FakeEmbedder({'dnipro': ['атак']})
    assert uf.backfill_update_followups(conn, rows, [], emb, {}) == []


def test_marker_without_similar_earlier_kept(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, 1, 'У Львові відкрили нову бібліотеку', 'Відкриття бібліотеки у Львові.', '2026-12-10 17:00:00')
    _insert(conn, 2, FOLLOW_TITLE, FOLLOW_TEXT, '2026-12-10 19:38:37')
    _fill(conn)
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles WHERE id=2")]
    emb = FakeEmbedder({})
    assert uf.backfill_update_followups(conn, rows, [], emb, {}) == []


def test_earlier_more_than_6h_not_reference(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, 386, EARLIER_386_TITLE, EARLIER_386_TEXT, '2026-12-10 10:00:00')
    _insert(conn, 397, FOLLOW_TITLE, FOLLOW_TEXT, '2026-12-10 19:38:37')
    _fill(conn)
    rows = [dict(r) for r in conn.execute("SELECT * FROM articles WHERE id=397")]
    emb = FakeEmbedder({'odesa_attack': ['постраждал']})
    assert uf.backfill_update_followups(conn, rows, [], emb, {}) == []
