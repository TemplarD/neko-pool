"""Тесты синхронизации нод из sing-box конфигов."""
import json

import pytest

from nekopool import db
from nekopool.nodesync import country_from_tag, node_identity, sync_member_config, sync_sources


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "h.db")
    yield c
    c.close()


def test_country_from_tag():
    assert country_from_tag("🌐 Anycast-IP | 🇨🇦 🇫🇮 | [BL] § 4") == "CA"
    assert country_from_tag("🇳🇱 NL node") == "NL"
    assert country_from_tag("no flags here") is None


def test_identity_stable_and_unique():
    assert node_identity("vless", "ex.com", 443) == node_identity("vless", "ex.com", 443)
    assert node_identity("vless", "ex.com", 443) != node_identity("vmess", "ex.com", 443)


def test_sync_member_config(conn, tmp_path):
    cfg = {"outbounds": [
        {"type": "selector", "tag": "выбор", "outbounds": ["a", "b"]},
        {"type": "urltest", "tag": "auto"},
        {"type": "vless", "tag": "🇫🇷 FR node", "server": "fi.ex", "server_port": 443},
        {"type": "vmess", "tag": "🇩🇪 DE node", "server": "de.ex", "server_port": 8443},
        {"type": "shadowsocks", "tag": "🇳🇱 NL node", "server": "nl.ex", "server_port": 8388},
    ]}
    p = tmp_path / "bl.json"
    p.write_text(json.dumps(cfg))
    n = sync_member_config(conn, "bl", p, now=1000.0)
    assert n == 3
    rows = conn.execute("SELECT tag, country, type FROM nodes ORDER BY country").fetchall()
    assert {r["country"] for r in rows} == {"FR", "DE", "NL"}
    sub = conn.execute("SELECT name, node_count FROM subscriptions").fetchone()
    assert sub["name"] == "bl" and sub["node_count"] == 3

    # повторный синк не дублирует ноды, обновляет last_seen
    n2 = sync_member_config(conn, "bl", p, now=2000.0)
    assert n2 == 3
    assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 3
    ls = conn.execute("SELECT MIN(last_seen) m FROM nodes").fetchone()["m"]
    assert ls == 2000.0


def test_sync_sources(conn):
    p = tmp_path_sources = None
    import pathlib, tempfile, os
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"bl": "~/.local/share/ppool/members/bl.json",
                   "ray": "https://example.com/sub.txt"}, f)
        p = f.name
    sync_sources(conn, p, now=5.0)
    rows = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM subscriptions").fetchall()}
    assert rows["bl"]["source_kind"] == "file"
    assert rows["ray"]["source_kind"] == "url"
    os.unlink(p)


def test_missing_config_is_silent(conn, tmp_path):
    assert sync_member_config(conn, "x", tmp_path / "nope.json") == 0
