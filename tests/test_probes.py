"""LLM-пробы: семантика probe_target + ProbeRunner пишет в SQLite + config.probe_targets."""
import json
import threading

import pytest
from http.server import BaseHTTPRequestHandler, HTTPServer

from nekopool import config, db, probes
from nekopool.probes import ProbeRunner, probe_target


class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/unauth":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b"denied")
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def srv():
    s = HTTPServer(("127.0.0.1", 0), _H)
    t = threading.Thread(target=s.serve_forever, daemon=True)
    t.start()
    yield s.server_address[1]
    s.shutdown()


def test_probe_ok(srv):
    r = probe_target({"name": "x", "kind": "test", "url": f"http://127.0.0.1:{srv}/health"}, timeout=5)
    assert r["ok"] == 1 and r["code"] == 200 and r["ms"] >= 0 and r["error"] is None


def test_probe_http_error_still_reachable(srv):
    """401 = сервер жив, но требует авторизацию — ok=1, код сохранён."""
    r = probe_target({"name": "x", "url": f"http://127.0.0.1:{srv}/unauth"}, timeout=5)
    assert r["ok"] == 1 and r["code"] == 401


def test_probe_connection_refused():
    r = probe_target({"name": "dead", "url": "http://127.0.0.1:1/"}, timeout=2)
    assert r["ok"] == 0 and r["error"] and r["ms"] >= 0


def test_probe_no_url():
    r = probe_target({"name": "nourl", "url": ""}, timeout=2)
    assert r["ok"] == 0 and r["error"] == "no url"


def test_runner_writes_db(tmp_path, srv):
    conn = db.connect(tmp_path / "t.db")
    runner = ProbeRunner(conn, [
        {"name": "a", "kind": "k", "url": f"http://127.0.0.1:{srv}/"},
        {"name": "b", "kind": "k", "url": "http://127.0.0.1:1/"},
    ], interval=1, timeout=2)
    res = runner.run_once()
    assert len(res) == 2
    rows = conn.execute("SELECT name, ok, code FROM probes ORDER BY name").fetchall()
    assert [r["name"] for r in rows] == ["a", "b"]
    assert rows[0]["ok"] == 1 and rows[1]["ok"] == 0


def test_targets_default_and_override(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DATA_DIR", tmp_path)
    assert len(config.probe_targets()) >= 4  # дефолты без файла
    (tmp_path / "probes.json").write_text(
        json.dumps([{"name": "mine", "kind": "custom", "url": "http://127.0.0.1:9/"}]), encoding="utf-8")
    t = config.probe_targets()
    assert len(t) == 1 and t[0]["name"] == "mine"


def test_targets_seed_file_created(tmp_path, monkeypatch):
    """При первом обращении без probes.json — файл создаётся из дефолтов (миграция без потерь)."""
    monkeypatch.setattr(config, "APP_DATA_DIR", tmp_path)
    t = config.probe_targets()
    assert (tmp_path / "probes.json").is_file()
    seeded = probes.load_targets_file(tmp_path / "probes.json")
    assert [x["name"] for x in seeded] == [x["name"] for x in t]


def test_normalize_target():
    t = probes.normalize_target("  my ", "http://127.0.0.1:8801/health")
    assert t == {"name": "my", "url": "http://127.0.0.1:8801/health", "kind": "hermes-local"}
    t2 = probes.normalize_target("openrouter", "https://openrouter.ai/api/v1/models")
    assert t2["kind"] == "llm-provider"
    with pytest.raises(ValueError):
        probes.normalize_target("", "http://127.0.0.1:1/health")
    with pytest.raises(ValueError):
        probes.normalize_target("x", "ftp://example.com/x")
    with pytest.raises(ValueError):
        probes.normalize_target("x", "not a url")


def test_targets_file_roundtrip(tmp_path):
    p = tmp_path / "probes.json"
    assert probes.load_targets_file(p) == []
    items = [{"name": "a", "kind": "hermes-local", "url": "http://127.0.0.1:1/health"}]
    probes.save_targets_file(p, items)
    assert probes.load_targets_file(p) == items
    p.write_text("not json", encoding="utf-8")
    assert probes.load_targets_file(p) == []


def test_detect_local_finds_server(srv):
    found = probes.detect_local(ports=[srv], timeout=1.0)
    assert found and found[0]["name"] == f"llama-{srv}"
    assert found[0]["url"] == f"http://127.0.0.1:{srv}/health"
    assert found[0]["kind"] == "hermes-local"


def test_detect_local_none():
    assert probes.detect_local(ports=[1], timeout=0.2) == []
