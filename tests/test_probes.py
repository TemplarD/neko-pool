"""LLM-пробы: семантика probe_target + ProbeRunner пишет в SQLite + config.probe_targets."""
import json
import threading

import pytest
from http.server import BaseHTTPRequestHandler, HTTPServer

from nekopool import config, db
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
