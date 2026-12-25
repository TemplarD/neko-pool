"""Тесты контрольного слоя: подписки, настройки, порты, активные members."""
import json

import pytest

from nekopool import config, control


def _write_source(path, n=2):
    outbounds = [{"type": "selector", "tag": "proxy", "outbounds": []}]
    for i in range(n):
        outbounds.append({"type": "vless", "tag": f"node-{i}", "server": f"10.0.0.{i}",
                          "server_port": 443, "uuid": "x"})
    path.write_text(json.dumps({"outbounds": outbounds}), encoding="utf-8")
    return path


def _write_pool(pool_data, members=None, front=12335):
    members = members if members is not None else [
        {"name": "a", "config": str(pool_data / "members" / "a.json"),
         "mixed_port": 12341, "clash_port": 16761, "datadir": "/tmp/a", "enabled": True},
    ]
    (pool_data / "pool.json").write_text(json.dumps({
        "front_port": front, "members": members,
        "services": [{"name": "youtube", "url": "https://www.youtube.com"}]}), encoding="utf-8")
    for m in members:
        _write_source(pool_data / "members" / f"{m['name']}.json", 1)
    (pool_data / "sources.json").write_text(json.dumps({m["name"]: f"/src/{m['name']}.json"
                                                        for m in members}), encoding="utf-8")


@pytest.fixture
def env(tmp_path, monkeypatch):
    pool_data = tmp_path / "proxy-pool"
    app_data = tmp_path / "neko-pool"
    (pool_data / "members").mkdir(parents=True)
    app_data.mkdir(parents=True)
    monkeypatch.setattr(config, "POOL_DATA_DIR", pool_data)
    monkeypatch.setattr(config, "APP_DATA_DIR", app_data)
    _write_pool(pool_data)
    return pool_data, app_data


def test_add_file_subscription(env, tmp_path):
    pool_data, _ = env
    src = _write_source(tmp_path / "newsrc.json", 3)
    r = control.add_subscription("n2", str(src))
    assert r["nodes"] == 3
    assert r["mixed_port"] == 12342 and r["clash_port"] == 16762
    pool = json.loads((pool_data / "pool.json").read_text())
    assert [m["name"] for m in pool["members"]] == ["a", "n2"]
    assert control.load_sources()["n2"] == str(src.resolve())
    cfg = json.loads((pool_data / "members" / "n2.json").read_text())
    assert cfg["inbounds"][0]["listen_port"] == 12342
    sel = [o for o in cfg["outbounds"] if o["type"] == "selector"][0]
    assert len(sel["outbounds"]) == 3
    assert cfg["experimental"]["clash_api"]["external_controller"] == "127.0.0.1:16762"


def test_add_subscription_validation(env, tmp_path):
    with pytest.raises(control.ControlError):
        control.add_subscription("Bad Name!", "/tmp/x.json")
    with pytest.raises(control.ControlError):
        control.add_subscription("a", "/tmp/x.json")
    with pytest.raises(control.ControlError):
        control.add_subscription("b", str(tmp_path / "nope.json"))
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(control.ControlError):
        control.add_subscription("b", str(bad))
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"outbounds": [{"type": "selector", "tag": "proxy"}]}), encoding="utf-8")
    with pytest.raises(control.ControlError):
        control.add_subscription("b", str(empty))


def test_remove_subscription(env, tmp_path):
    pool_data, _ = env
    control.add_subscription("n2", str(_write_source(tmp_path / "s.json")))
    assert control.remove_subscription("n2")["removed"] is True
    assert [m["name"] for m in control.load_pool()["members"]] == ["a"]
    assert "n2" not in control.load_sources()
    assert not (pool_data / "members" / "n2.json").exists()
    with pytest.raises(control.ControlError):
        control.remove_subscription("nope")
    with pytest.raises(control.ControlError):  # последнюю нельзя
        control.remove_subscription("a")


def test_active_count_and_enabled(env, tmp_path):
    for n in ("n2", "n3"):
        control.add_subscription(n, str(_write_source(tmp_path / f"{n}.json")))
    r = control.set_active_count(2)
    assert r["active"] == 2 and r["total"] == 3
    assert len(r["enabled"]) == 2
    assert control.set_active_count(3)["enabled"] == ["a", "n2", "n3"]
    control.set_member_enabled("a", False)
    assert "a" not in [s["name"] for s in control.list_subscriptions() if s["enabled"]]
    with pytest.raises(control.ControlError):
        control.set_active_count(9)
    with pytest.raises(control.ControlError):
        control.set_member_enabled("zzz", True)


def test_front_port(env):
    pool_data, _ = env
    assert control.set_front_port(12399)["front_port"] == 12399
    assert json.loads((pool_data / "pool.json").read_text())["front_port"] == 12399
    for bad in (80, 70000, 12341, 16761, config.PORT):
        with pytest.raises(control.ControlError):
            control.set_front_port(bad)


def test_pool_option(env):
    assert control.set_pool_option("check_interval_sec", "45")["value"] == 45
    assert json.loads((config.POOL_DATA_DIR / "pool.json").read_text())["check_interval_sec"] == 45
    with pytest.raises(control.ControlError):
        control.set_pool_option("check_interval_sec", 1)
    with pytest.raises(control.ControlError):
        control.set_pool_option("nope", 5)


def test_settings_roundtrip(env):
    cur = control.save_settings({"smart_enabled": "true", "smart_port": "12400", "language": "en"})
    assert cur["smart_enabled"] is True and cur["smart_port"] == 12400 and cur["language"] == "en"
    assert control.settings()["smart_port"] == 12400
    with pytest.raises(control.ControlError):
        control.save_settings({"unknown_key": 1})
    with pytest.raises(control.ControlError):
        control.save_settings({"smart_port": 80})
    with pytest.raises(control.ControlError):
        control.save_settings({"language": "de"})


def test_detect_hiddify(env, tmp_path):
    fake = tmp_path / "HiddifyCli"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    control.save_settings({"hiddify_bin": str(fake)})
    assert control.detect_hiddify() == str(fake)
    control.save_settings({"hiddify_bin": ""})
    # системный /opt/hiddify/HiddifyCli есть на машине разработчика, но не в CI
    assert control.detect_hiddify() == "" or control.detect_hiddify().endswith("HiddifyCli")


def test_snapshot(env):
    s = control.snapshot()
    assert s["pool"]["front_port"] == 12335
    assert len(s["subscriptions"]) == 1 and s["subscriptions"][0]["name"] == "a"
    assert "service" in s and "hiddify" in s and "settings" in s


def test_auto_name_from_file(env, tmp_path):
    src = _write_source(tmp_path / "top100.txt")
    r = control.add_subscription("", str(src))
    assert r["name"] == "top100"
    r2 = control.add_subscription("", str(src))
    assert r2["name"] == "top100-2"


def test_bulk_add_subscriptions(env, tmp_path):
    a = _write_source(tmp_path / "first.json")
    b = _write_source(tmp_path / "second.json")
    res = control.add_subscriptions(f"{a}\n# комментарий\n\n{b}\n/tmp/definitely-missing.json")
    assert [x["name"] for x in res["added"]] == ["first", "second"]
    assert len(res["errors"]) == 1 and "definitely-missing" in res["errors"][0]["source"]
    with pytest.raises(control.ControlError):
        control.add_subscriptions("  \n# только комментарий\n")


def test_maybe_b64():
    import base64
    links = "vless://abc@1.2.3.4:443?type=tcp#n1\nvless://def@1.2.3.5:443#n2"
    assert "vless://" in control._maybe_b64(links)
    assert "vless://" in control._maybe_b64(base64.b64encode(links.encode()).decode())
    assert control._maybe_b64("just random text") == "just random text"


def test_url_subscription_json(env):
    import http.server
    import json as _json
    import threading
    payload = _json.dumps({"outbounds": [
        {"type": "vless", "tag": "node-a", "server": "1.2.3.4", "server_port": 443, "uuid": "x"},
    ]}).encode()

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/subs/top100.txt"
        r = control.add_subscription("", url)
        assert r["name"] == "top100" and r["nodes"] == 1
        assert r["source"].endswith("top100.json")
    finally:
        srv.shutdown()
        srv.server_close()


def test_url_subscription_bad_format(env):
    import http.server
    import threading
    payload = b"just some text without links"

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/subs/bad.txt"
        with pytest.raises(control.ControlError):
            control.add_subscription("", url)
    finally:
        srv.shutdown()
        srv.server_close()
