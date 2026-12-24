"""Тесты MCP-сервера neko-pool: протокол, полнота инструментов, вызовы через API-мок."""
import json
from types import SimpleNamespace

from nekopool import mcp_server


class FakeClient:
    def __init__(self, data=None):
        self.data = data or {}
        self.calls = []

    def get(self, path, **params):
        self.calls.append(("GET", path, params))
        if path == "/api/status":
            return {"champion": {"name": "b", "ms": 90}, "members": [], "counts": {"nodes_total": 3}}
        if path == "/api/control/state":
            return {"service": {"state": "active"}, "pool": {"front_port": 12335},
                    "subscriptions": [{"name": "a", "enabled": True}],
                    "settings": {"smart_enabled": False}}
        if path == "/api/smart":
            return {"service": {"enabled": False}, "targets": [{"name": "youtube",
                    "assign_member": "b", "assign_node": "b2"}], "sites": [], "routes": []}
        if path == "/api/control/state":
            return {}
        return {}

    def post(self, path, payload=None):
        self.calls.append(("POST", path, payload))
        return {"ok": True, "path": path, "payload": payload}

    def put(self, path, payload=None):
        self.calls.append(("PUT", path, payload))
        return {"ok": True}

    def delete(self, path):
        self.calls.append(("DELETE", path, None))
        return {"ok": True}


def _call(monkeypatch, name, args=None):
    fake = FakeClient()
    monkeypatch.setattr(mcp_server, "default_client", lambda: fake)
    out = mcp_server.HANDLERS[name](args or {})
    return out, fake


def test_tools_and_handlers_complete():
    names = {t["name"] for t in mcp_server.TOOLS}
    assert names == set(mcp_server.HANDLERS)
    assert {"pool_status", "pool_subscriptions", "pool_service", "pool_smart_pick",
            "pool_settings", "pool_active_count", "pool_front_port"} <= names
    for t in mcp_server.TOOLS:
        assert t["description"] and "inputSchema" in t


def test_pool_status(monkeypatch):
    out, fake = _call(monkeypatch, "pool_status")
    d = json.loads(out)
    assert d["service"]["state"] == "active" and d["front_port"] == 12335
    assert d["active_subscriptions"] == ["a"]
    assert d["smart"]["assignments"] == {"youtube": "b:b2"}
    paths = [c[1] for c in fake.calls]
    assert "/api/status" in paths and "/api/control/state" in paths and "/api/smart" in paths


def test_settings_set(monkeypatch):
    out, fake = _call(monkeypatch, "pool_settings",
                      {"action": "set", "smart_enabled": True, "smart_port": 12399, "bogus": 1})
    assert fake.calls[-1][0] == "PUT" and fake.calls[-1][1] == "/api/control/settings"
    payload = fake.calls[-1][2]
    assert payload == {"smart_enabled": True, "smart_port": 12399}


def test_subscriptions_actions(monkeypatch):
    _, f1 = _call(monkeypatch, "pool_subscriptions", {"action": "add", "name": "n2", "source": "/tmp/s.json"})
    assert f1.calls[-1][0] == "POST" and f1.calls[-1][2] == {"name": "n2", "source": "/tmp/s.json"}
    _, f2 = _call(monkeypatch, "pool_subscriptions", {"action": "remove", "name": "n2"})
    assert f2.calls[-1] == ("DELETE", "/api/control/subscriptions/n2", None)
    _, f3 = _call(monkeypatch, "pool_subscriptions", {"action": "disable", "name": "n2"})
    assert f3.calls[-1][1].endswith("/n2/enabled") and f3.calls[-1][2] == {"enabled": False}


def test_service_and_smart(monkeypatch):
    _, f = _call(monkeypatch, "pool_service", {"action": "restart"})
    assert f.calls[-1][2] == {"action": "restart"}
    _, f = _call(monkeypatch, "pool_smart_pick", {"target": "youtube", "apply": True})
    assert f.calls[-1][0] == "POST" and f.calls[-1][1] == "/api/smart/pick"
    assert f.calls[-1][2] == {"target": "youtube", "apply": True}
    _, f = _call(monkeypatch, "pool_smart_assign", {"target": "youtube", "member": "b", "node": "b2"})
    assert f.calls[-1][1] == "/api/smart/assign"
    _, f = _call(monkeypatch, "pool_smart_assign", {"action": "clear", "target": "youtube"})
    assert f.calls[-1][1] == "/api/smart/assign/clear"


def test_protocol_roundtrip(monkeypatch, capsys):
    fake = FakeClient()
    monkeypatch.setattr(mcp_server, "default_client", lambda: fake)
    mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": "pool_help", "arguments": {}}})
    mcp_server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                       "params": {"name": "nope", "arguments": {}}})
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
    assert lines[0]["result"]["serverInfo"]["name"] == "neko-pool"
    assert len(lines[1]["result"]["tools"]) == len(mcp_server.TOOLS)
    assert "pool_status" in lines[2]["result"]["content"][0]["text"]
    assert lines[3]["result"]["isError"] is True


def test_pool_logs_tail(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    (state / "manager.log").write_text("\n".join(f"line{i}" for i in range(10)), encoding="utf-8")
    monkeypatch.setattr(mcp_server.config, "POOL_STATE_DIR", state)
    out = mcp_server.HANDLERS["pool_logs"]({"lines": 3})
    assert out == "line7\nline8\nline9"
