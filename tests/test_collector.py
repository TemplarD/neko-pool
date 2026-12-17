"""Тесты коллектора: инкрементальный tail, ротация, импорт state-файлов."""
import json
import os

import pytest

from nekopool import db
from nekopool.collector import Collector

TS = "2026-12-17 20:31:38"


@pytest.fixture
def env(tmp_path):
    state = tmp_path / "state"
    data = tmp_path / "data"
    (state).mkdir()
    (data / "members").mkdir(parents=True)
    conn = db.connect(tmp_path / "history.db")
    coll = Collector(conn, state, data, poll_interval=0)
    return conn, coll, state, data


def _write(state, name, text):
    (state / name).write_text(text, encoding="utf-8")


def test_tail_manager_log_incremental(env):
    conn, coll, state, data = env
    _write(state, "manager.log",
           f"{TS} manager: старт, 5 member'ов\n"
           f"{TS} check: bl:✓764ms ray:✗\n")
    coll.poll_once()
    assert conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM member_events").fetchone()[0] == 1

    # пририсовали строку — в БД добавилась только новая
    with open(state / "manager.log", "a", encoding="utf-8") as f:
        f.write(f"{TS} champion: bl (порт 12341, EMA 500ms)\n")
    coll.poll_once()
    assert conn.execute("SELECT COUNT(*) FROM champion_events").fetchone()[0] == 1
    # повторный опрос без изменений — без дублей
    coll.poll_once()
    assert conn.execute("SELECT COUNT(*) FROM champion_events").fetchone()[0] == 1


def test_truncation_resets_offset(env):
    conn, coll, state, data = env
    log = state / "manager.log"
    _write(state, "manager.log", f"{TS} check: bl:✓100ms\n")
    coll.poll_once()
    # ротация: файл заменён на новый КОРОЧЕ
    log.write_text("2026-12-17 21:00:00 check: bl:✓2ms\n", encoding="utf-8")
    coll.poll_once()
    assert conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0] == 2


def test_manager_log_1_imported_once(env):
    conn, coll, state, data = env
    _write(state, "manager.log.1", f"{TS} check: ray:✓50ms\n")
    coll.poll_once()
    coll.poll_once()
    assert conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0] == 1


def test_services_json_import(env):
    conn, coll, state, data = env
    _write(state, "services.json", json.dumps({
        "ts": 1797528743.0,
        "members": {"bl": {"youtube": {"ok": True, "ms": 435}, "twitch": {"ok": False, "ms": None}}},
    }))
    coll.poll_once()
    rows = conn.execute("SELECT member, service, ok, ms FROM service_checks ORDER BY service").fetchall()
    assert len(rows) == 2
    assert rows[0]["member"] == "bl"


def test_sources_and_members_import(env):
    conn, coll, state, data = env
    (data / "sources.json").write_text(json.dumps({"bl": "~/.local/share/x.json"}), encoding="utf-8")
    cfg = {"outbounds": [
        {"type": "selector", "tag": "выбор", "outbounds": ["нода1"]},
        {"type": "vless", "tag": "🇫🇷 FR | node", "server": "ex.com", "server_port": 443},
        {"type": "vmess", "tag": "🇳🇱 NL node", "server": "nl.com", "server_port": 80},
    ]}
    (data / "members" / "bl.json").write_text(json.dumps(cfg), encoding="utf-8")
    coll.poll_once()
    subs = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM subscriptions").fetchall()}
    assert subs["bl"]["source_kind"] == "file"
    assert subs["bl"]["node_count"] == 2
    nodes = conn.execute("SELECT country, type FROM nodes ORDER BY type").fetchall()
    assert len(nodes) == 2
    countries = {r["country"] for r in nodes}
    assert countries == {"FR", "NL"}
