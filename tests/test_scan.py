"""Тесты: парсер member-логов sing-box и импорт services-scan.json."""
import json

import pytest

from nekopool import db
from nekopool.collector import Collector
from nekopool.parsers import parse_member_line


@pytest.fixture
def env(tmp_path):
    state = tmp_path / "state"
    data = tmp_path / "data"
    state.mkdir()
    (data / "members").mkdir(parents=True)
    conn = db.connect(tmp_path / "history.db")
    coll = Collector(conn, state, data, poll_interval=0)
    return conn, coll, state, data


def test_parse_member_line_error_with_bracket_tag():
    ev = parse_member_line(
        "+0300 2026-12-16 02:28:07 ERROR outbound/vless[🇱🇹 Lithuania, Vilnius | [BL] § 104]: "
        "initialize outbound/vless[🇱🇹 Lithuania, Vilnius | [BL] § 104]: unknown packet encoding: none")
    assert ev is not None
    assert ev["level"] == "ERROR"
    assert ev["tag"].startswith("🇱🇹 Lithuania")
    assert "unknown packet encoding" in ev["message"]


def test_parse_member_line_monitoring_result():
    ev = parse_member_line(
        "+0300 2026-12-17 22:19:06 WARN monitoring: MONITORING result "
        "🌐 Anycast-IP | 🇨🇦 🇬🇧 🇷🇺 | [BL] § 1147: failed: unexpected HTTP response status: 429")
    assert ev["level"] == "WARN"
    assert ev["tag"] == "🌐 Anycast-IP | 🇨🇦 🇬🇧 🇷🇺 | [BL] § 1147"
    assert ev["message"].startswith("failed:")
    assert "429" in ev["message"]


def test_parse_member_line_junk():
    assert parse_member_line("не строка лога") is None
    assert parse_member_line("") is None


def test_member_log_tail_import(env):
    conn, coll, state, data = env
    (state / "member-bl.log").write_text(
        "+0300 2026-12-16 02:28:07 ERROR outbound/vless[🇱🇹 LT | [BL] § 1]: boom\n"
        "+0300 2026-12-17 22:19:06 WARN monitoring: MONITORING result tag-x: failed: 429\n",
        encoding="utf-8")
    coll.poll_once()
    rows = conn.execute("SELECT member, level, tag FROM member_log_errors ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["member"] == "bl" and rows[0]["level"] == "ERROR"
    assert rows[1]["tag"] == "tag-x"


def test_services_scan_import_and_replacement(env):
    conn, coll, state, data = env
    scan = {"ts": 1000.0, "members": {
        "bl": {"nodes": 2, "elapsed": 1.0, "services": {
            "youtube": {"node-a": 311, "node-b": None},
            "twitch": {"node-a": 400, "node-b": 500},
        }},
        "n2": {"nodes": 1, "services": {"youtube": {"x": None}}},
    }}
    (state / "services-scan.json").write_text(json.dumps(scan))
    coll.poll_once()
    assert conn.execute("SELECT COUNT(*) FROM scan_nodes").fetchone()[0] == 5

    # новый скан заменяет старый (хранится только последний)
    scan["ts"] = 2000.0
    scan["members"]["bl"]["services"]["youtube"]["node-c"] = 100
    (state / "services-scan.json").write_text(json.dumps(scan))
    coll.poll_once()
    n = conn.execute("SELECT COUNT(*) FROM scan_nodes WHERE sub='bl'").fetchone()[0]
    assert n == 5  # youtube: a,b,c + twitch: a,b
    ts = conn.execute("SELECT MIN(ts) m FROM scan_nodes WHERE sub='bl'").fetchone()["m"]
    assert ts == 2000.0

    # покрытие: bl.youtube = 2 из 3 доступны
    cov = {r["service"]: dict(r) for r in conn.execute(
        "SELECT service, COUNT(*) total, SUM(ms IS NOT NULL) ok_n FROM scan_nodes WHERE sub='bl' GROUP BY service").fetchall()}
    assert cov["youtube"]["total"] == 3 and cov["youtube"]["ok_n"] == 2
