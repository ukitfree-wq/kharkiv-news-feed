"""Dead-air release of held daily_cap:mid items (volume_control.py)."""
import json
import shutil
from datetime import datetime, timedelta, timezone

from newsfeed import volume_control as vc
from tests.test_volume_control import add, make_db, rows_of

NOW = datetime(2026, 12, 16, 11, 5, tzinfo=timezone.utc)  # 13:05 Kyiv


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def setup(tmp_path, own_emit_min, peer_emit_min, own_release_min=None, peer_release_min=None):
    fp = tmp_path / "fp"
    fp.mkdir(exist_ok=True)
    own = {"last_emit": iso(NOW - timedelta(minutes=own_emit_min))}
    peer = {"last_emit": iso(NOW - timedelta(minutes=peer_emit_min))}
    if own_release_min is not None:
        own["last_dead_air_release"] = iso(NOW - timedelta(minutes=own_release_min))
    if peer_release_min is not None:
        peer["last_dead_air_release"] = iso(NOW - timedelta(minutes=peer_release_min))
    (fp / "odesa.json").write_text(json.dumps(own))
    (fp / "odesa-primary.json").write_text(json.dumps(peer))
    conn = make_db()
    for i in range(40):  # above pace -> mid items are held
        add(conn, 100 + i, f"Новина номер {i} про життя міста", "dumka",
            (datetime(2026, 12, 16, 5, 0) + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"), ever=1)
    add(conn, 1, "В Одесі погодили отримання 13 автобусів від Румунії як гуманітарну допомогу", "intent",
        "2026-12-16 10:41:00")
    add(conn, 2, "До Одеси прибув Вифлеємський вогонь миру", "on-od", "2026-12-16 10:15:00")
    add(conn, 3, "У громаді підбили підсумки роботи комунальників", "grad", "2026-12-16 10:00:00")
    conn.execute("UPDATE articles SET skip_reason = 'daily_cap:low' WHERE id = 3")
    conn.commit()
    return conn


CFG = {"region_id": "odesa", "volume_control": {"peer_file": "fp/odesa-primary.json"}}
RET = {"max_age_days": 3}


def run(conn, tmp_path, now=NOW):
    vc.restore_held(conn)
    return vc.apply_caps(conn, rows_of(conn), CFG, tmp_path, now, RET)


def test_release_when_pair_silent_20_min(tmp_path):
    conn = setup(tmp_path, 35, 60)
    kept, st = run(conn, tmp_path)
    ids = {r["id"] for r in kept}
    assert 1 in ids and 2 not in ids and 3 not in ids  # newest held mid only, never low
    assert st.get("vc_dead_air_release") == 1
    assert tuple(conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id = 1").fetchone()) == ("ok", "")


def test_no_release_when_peer_emitted_recently(tmp_path):
    conn = setup(tmp_path, 35, 10)
    kept, st = run(conn, tmp_path)
    assert 1 not in {r["id"] for r in kept}
    assert "vc_dead_air_release" not in st


def test_no_release_when_own_emitted_recently(tmp_path):
    conn = setup(tmp_path, 5, 60)
    kept, st = run(conn, tmp_path)
    assert 1 not in {r["id"] for r in kept}


def test_at_most_one_release_per_20_min_per_pair(tmp_path):
    conn = setup(tmp_path, 35, 60, peer_release_min=10)
    kept, st = run(conn, tmp_path)
    assert 1 not in {r["id"] for r in kept}
    conn = setup(tmp_path, 35, 60, peer_release_min=25)
    kept, st = run(conn, tmp_path)
    assert 1 in {r["id"] for r in kept}


def test_new_item_this_run_means_no_dead_air(tmp_path):
    conn = setup(tmp_path, 35, 60)
    add(conn, 4, "Росіяни вдарили ракетами по Одесі", "intent", "2026-12-16 11:00:00")
    kept, st = run(conn, tmp_path)
    ids = {r["id"] for r in kept}
    assert 4 in ids and 1 not in ids


def test_state_roundtrip_limits_next_release(tmp_path):
    conn = setup(tmp_path, 35, 60)
    kept, st = run(conn, tmp_path)
    assert 1 in {r["id"] for r in kept}
    out = tmp_path / "export.json"
    out.write_text("{}")
    vc.write_published_today(conn, out, NOW)
    payload = json.loads(out.read_text())
    assert payload["last_dead_air_release"] == iso(NOW)
    shutil.copy(out, tmp_path / "fp" / "odesa.json")
    # next run 5 minutes later: item 1 already published, item 2 still held, but release was just made
    conn.execute("UPDATE articles SET ever_published = 1 WHERE id = 1")
    conn.commit()
    kept, st = run(conn, tmp_path, NOW + timedelta(minutes=5))
    assert 2 not in {r["id"] for r in kept}
    kept, st = run(conn, tmp_path, NOW + timedelta(minutes=21))
    assert 2 in {r["id"] for r in kept}



def test_release_prefers_freshest_and_expires_older_than_3_5h(tmp_path):
    conn = setup(tmp_path, 35, 60)
    # NOW = 11:05 UTC. id 5 is 4 h old -> expired; id 1 (10:41) is the freshest good one.
    add(conn, 5, "Стара новина про благоустрій міста", "grad", "2026-12-16 07:00:00")
    conn.execute("UPDATE articles SET extraction_status = 'held_cap', skip_reason = 'daily_cap:mid' WHERE id = 5")
    conn.commit()
    kept, st = run(conn, tmp_path)
    ids = {r["id"] for r in kept}
    assert 1 in ids and 5 not in ids
    assert tuple(conn.execute("SELECT extraction_status, skip_reason FROM articles WHERE id = 5").fetchone()) == (
        ("not_news", "daily_cap_expired:mid"))


def test_no_release_when_only_old_held_items(tmp_path):
    conn = setup(tmp_path, 35, 60)
    conn.execute("UPDATE articles SET published_at = '2026-12-16 06:30:00' WHERE id IN (1, 2, 3)")
    conn.commit()
    kept, st = run(conn, tmp_path)
    assert not ({1, 2, 3} & {r["id"] for r in kept})
    assert "vc_dead_air_release" not in st
