"""Тесты умного выбора: Clash API (мок), pick_best, assign, routes, smart-фронт."""
import json
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from nekopool import config, db, smart
from nekopool.smart_front import SmartFront


class ClashMock:
    """Мини-Clash API: /proxies/proxy (GET/PUT) и /proxies/{node}/delay."""

    def __init__(self, delays: dict[str, int]):
        self.delays = dict(delays)
        self.now = next(iter(self.delays), None)
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj=None):
                body = json.dumps(obj).encode() if obj is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urllib.parse.urlparse(self.path).path
                if path == "/proxies/proxy":
                    return self._send(200, {"type": "Selector", "now": outer.now,
                                            "all": list(outer.delays)})
                if path.startswith("/proxies/") and path.endswith("/delay"):
                    node = urllib.parse.unquote(path[len("/proxies/"):-len("/delay")])
                    ms = outer.delays.get(node)
                    if ms is None:
                        return self._send(503, {"message": "timeout"})
                    return self._send(200, {"delay": ms})
                self._send(404, {"message": "not found"})

            def do_PUT(self):
                path = urllib.parse.urlparse(self.path).path
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
                if path == "/proxies/proxy":
                    if data.get("name") in outer.delays:
                        outer.now = data["name"]
                        return self._send(204)
                    return self._send(400, {"message": "bad node"})
                self._send(404, {"message": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    pool_data = tmp_path / "proxy-pool"
    state = tmp_path / "state"
    app = tmp_path / "app"
    for d in (pool_data / "members", state, app):
        d.mkdir(parents=True)
    monkeypatch.setattr(config, "POOL_DATA_DIR", pool_data)
    monkeypatch.setattr(config, "POOL_STATE_DIR", state)
    monkeypatch.setattr(config, "APP_DATA_DIR", app)
    clash_a = ClashMock({"a1": 300, "a2": 150})
    clash_b = ClashMock({"b1": 120, "b2": 90})
    pool = {
        "front_port": 12335,
        "members": [
            {"name": "a", "config": str(pool_data / "members" / "a.json"),
             "mixed_port": 12341, "clash_port": clash_a.port, "enabled": True},
            {"name": "b", "config": str(pool_data / "members" / "b.json"),
             "mixed_port": 12342, "clash_port": clash_b.port, "enabled": True},
        ],
        "services": [{"name": "youtube", "url": "https://www.youtube.com"}],
    }
    (pool_data / "pool.json").write_text(json.dumps(pool))
    (state / "champion.json").write_text(json.dumps(
        {"port": 12341, "name": "a", "ms": 10, "ts": time.time()}))
    conn = db.connect(app / "history.db")
    yield SimpleNamespace(conn=conn, clash_a=clash_a, clash_b=clash_b, pool_data=pool_data,
                          state=state, app=app)
    conn.close()
    clash_a.close()
    clash_b.close()


def test_hosts_from_url():
    assert smart.hosts_from_url("https://www.youtube.com/watch") == ["www.youtube.com", "youtube.com"]
    assert smart.hosts_from_url("https://example.com") == ["example.com"]
    assert smart.hosts_from_url("not a url") == []
    assert "youtube.com" in smart.SERVICE_HOSTS["youtube"]


def test_ensure_targets(env):
    smart.ensure_targets(env.conn)
    rows = smart.list_targets(env.conn)
    assert len(rows) == 1 and rows[0]["name"] == "youtube"
    assert "youtube.com" in rows[0]["host_list"] and rows[0]["kind"] == "service"
    # повторный вызов не дублирует
    smart.ensure_targets(env.conn)
    assert len(smart.list_targets(env.conn)) == 1


def test_pick_best_selects_fastest(env):
    smart.ensure_targets(env.conn)
    p = smart.pick_best(env.conn, "youtube")
    assert p["best"] == {"member": "b", "node": "b2", "ms": 90}
    per = {e["member"]: e for e in p["per_member"]}
    assert per["a"]["node"] == "a2" and per["a"]["ms"] == 150
    rows = env.conn.execute("SELECT member, node, ms FROM smart_best WHERE target='youtube' ORDER BY ms").fetchall()
    assert [r["member"] for r in rows] == ["b", "a"]


def test_assign_sets_selector_and_routes(env):
    smart.ensure_targets(env.conn)
    r = smart.assign(env.conn, "youtube", "b", "b2", 90)
    assert r["member"] == "b"
    assert env.clash_b.now == "b2"
    routes = smart.routes(env.conn)
    assert ("youtube.com", 12342, "youtube") in routes
    assert smart.match_host(routes, "www.youtube.com") == 12342
    assert smart.match_host(routes, "rr1---sn.googlevideo.com") == 12342
    assert smart.match_host(routes, "example.com") is None


def test_assign_bad_member_or_node(env):
    with pytest.raises(smart.SmartError):
        smart.assign(env.conn, "youtube", "zzz", "b2")
    with pytest.raises(smart.SmartError):
        smart.assign(env.conn, "youtube", "b", "no-such-node")


def test_auto_assign_avoids_busy_and_champion(env):
    smart.ensure_targets(env.conn)
    smart.add_target(env.conn, "twitch2", "https://www.twitch.tv")
    p1 = smart.auto_assign(env.conn, "youtube")
    # b — лучший (90ms), не чемпион (чемпион a) → youtube на b
    assert p1["member"] == "b" and p1["node"] == "b2"
    p2 = smart.auto_assign(env.conn, "twitch2")
    # b занят → берём свободного a (хоть он и чемпион)
    assert p2["member"] == "a" and p2["node"] == "a2"


def test_add_remove_target(env):
    smart.add_target(env.conn, "mysite", "https://fonts.google.com", hosts="fonts.google.com,fonts.gstatic.com")
    t = [x for x in smart.list_targets(env.conn) if x["name"] == "mysite"][0]
    assert t["kind"] == "site" and "fonts.gstatic.com" in t["host_list"]
    with pytest.raises(smart.SmartError):
        smart.add_target(env.conn, "mysite", "https://x.com")
    smart.remove_target(env.conn, "mysite")
    with pytest.raises(smart.SmartError):
        smart.remove_target(env.conn, "mysite")
    # сервисы из pool.json теперь тоже удаляются — скрываются и не воскресают
    smart.ensure_targets(env.conn)
    assert any(x["name"] == "youtube" for x in smart.list_targets(env.conn))
    smart.remove_target(env.conn, "youtube")
    assert all(x["name"] != "youtube" for x in smart.list_targets(env.conn))
    smart.ensure_targets(env.conn)
    assert all(x["name"] != "youtube" for x in smart.list_targets(env.conn)), "скрытый сервис вернулся"
    # повторное добавление снимает скрытие
    smart.add_target(env.conn, "youtube", "https://www.youtube.com", kind="service")
    assert any(x["name"] == "youtube" for x in smart.list_targets(env.conn))
    smart.ensure_targets(env.conn)
    assert any(x["name"] == "youtube" for x in smart.list_targets(env.conn))


def test_traffic_counter_daily(env):
    tc = smart.TrafficCounter()
    now = 1_700_000_000.0
    tc.add(1000, ts=now)
    tc.add(500, ts=now)
    tc.add(2000, ts=now - 86400)          # вчера
    tc.add(700, ts=now - 3 * 86400)       # 3 дня назад
    tc.add(0)
    assert tc.flush(env.conn) == 3
    assert tc.flush(env.conn) == 0
    assert smart.traffic_for_days(env.conn, 1, now=now) == 1500
    assert smart.traffic_for_days(env.conn, 2, now=now) == 3500
    assert smart.traffic_for_days(env.conn, 4, now=now) == 4200
    assert smart.traffic_for_days(env.conn, 30, now=now) == 4200
    # повторный flush в тот же день аккумулируется
    tc.add(100, ts=now)
    tc.flush(env.conn)
    assert smart.traffic_for_days(env.conn, 1, now=now) == 1600


def test_hit_counter(env):
    hits = smart.HitCounter()
    hits.add("www.youtube.com")
    hits.add("youtube.com")
    hits.add("example.com")
    hits.add("WWW.Example.COM.")
    assert hits.flush(env.conn) == 2
    sites = {s["host"]: s["hits"] for s in smart.frequent_sites(env.conn)}
    assert sites == {"youtube.com": 2, "example.com": 2}
    assert hits.flush(env.conn) == 0


# ---------- smart-фронт ----------

def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _FakeHttpUpstream:
    """Отвечает на CONNECT '200' и шлёт 'UPSTREAM-OK'."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _handle(self, c):
        try:
            c.recv(65536)
            c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            time.sleep(0.05)
            c.sendall(b"UPSTREAM-OK")
            time.sleep(0.3)
        finally:
            c.close()

    def close(self):
        self.srv.close()


class _FakeSocksUpstream:
    """SOCKS5 no-auth сервер: принимает CONNECT, потом эхом отвечает ECHO:..."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    @staticmethod
    def _recv(c, n):
        b = b""
        while len(b) < n:
            d = c.recv(n - len(b))
            if not d:
                raise OSError()
            b += d
        return b

    def _handle(self, c):
        try:
            h = self._recv(c, 2)
            self._recv(c, h[1])
            c.sendall(b"\x05\x00")
            req = self._recv(c, 4)
            atyp = req[3]
            if atyp == 3:
                ln = self._recv(c, 1)[0]
                self._recv(c, ln)
            elif atyp == 1:
                self._recv(c, 4)
            elif atyp == 4:
                self._recv(c, 16)
            self._recv(c, 2)
            c.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)
            while True:
                d = c.recv(4096)
                if not d:
                    break
                c.sendall(b"ECHO:" + d)
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.srv.close()


def _recv_until(sock, needle, limit=65536):
    buf = b""
    while needle not in buf and len(buf) < limit:
        d = sock.recv(4096)
        if not d:
            break
        buf += d
    return buf


def test_smart_front_http_connect_routes_and_counts(env):
    up = _FakeHttpUpstream()
    hits = smart.HitCounter()
    front = SmartFront(port=_free_port(), hits=hits,
                       routes_fn=lambda: [("youtube.com", up.port, "youtube")])
    front.start()
    assert front.bound.wait(3)
    try:
        s = socket.create_connection(("127.0.0.1", front.port), timeout=5)
        s.sendall(b"CONNECT www.youtube.com:443 HTTP/1.1\r\nHost: www.youtube.com:443\r\n\r\n")
        data = _recv_until(s, b"UPSTREAM-OK")
        assert b"200 Connection established" in data and b"UPSTREAM-OK" in data
        s.close()
        assert front.stats["smart"] == 1 and front.stats["champion"] == 0
        hits.flush(env.conn)
        sites = {x["host"]: x["hits"] for x in smart.frequent_sites(env.conn)}
        assert sites.get("youtube.com") == 1
    finally:
        front.stop()
        up.close()


def test_smart_front_socks5(env):
    up = _FakeSocksUpstream()
    hits = smart.HitCounter()
    front = SmartFront(port=_free_port(), hits=hits,
                       routes_fn=lambda: [("youtube.com", up.port, "youtube")])
    front.start()
    assert front.bound.wait(3)
    try:
        s = socket.create_connection(("127.0.0.1", front.port), timeout=5)
        s.sendall(b"\x05\x01\x00")
        assert s.recv(2) == b"\x05\x00"
        host = b"www.youtube.com"
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + b"\x01\xbb")
        resp = s.recv(10)
        assert resp[0] == 5 and resp[1] == 0
        s.sendall(b"ping")
        assert s.recv(100) == b"ECHO:ping"
        s.close()
        assert front.stats["smart"] == 1
        hits.flush(env.conn)
        assert smart.frequent_sites(env.conn)[0]["host"] == "youtube.com"
    finally:
        front.stop()
        up.close()


def test_smart_front_falls_back_to_champion(env):
    up = _FakeHttpUpstream()
    (env.state / "champion.json").write_text(json.dumps(
        {"port": up.port, "name": "a", "ms": 10, "ts": time.time()}))
    front = SmartFront(port=_free_port(), hits=smart.HitCounter(), routes_fn=lambda: [])
    front.start()
    assert front.bound.wait(3)
    try:
        s = socket.create_connection(("127.0.0.1", front.port), timeout=5)
        s.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
        data = _recv_until(s, b"UPSTREAM-OK")
        assert b"UPSTREAM-OK" in data
        s.close()
        assert front.stats["champion"] == 1 and front.stats["smart"] == 0
    finally:
        front.stop()
        up.close()


def test_smart_runner_respects_disabled(env, monkeypatch):
    smart.ensure_targets(env.conn)
    from nekopool import control
    monkeypatch.setattr(config, "DEFAULT_SETTINGS", dict(config.DEFAULT_SETTINGS, smart_enabled=False))
    runner = smart.SmartRunner(env.conn, interval=1)
    out = runner.run_once()
    assert out["enabled"] is False and out["picked"] == []


def test_match_bypass():
    b = "vk.com, *.rutube.ru, .ok.ru, 127.0.0.1, *.userapi.com"
    assert smart.match_bypass(b, "vk.com") is True
    assert smart.match_bypass(b, "www.vk.com") is False
    assert smart.match_bypass(b, "rutube.ru") is True
    assert smart.match_bypass(b, "cdn.rutube.ru") is True
    assert smart.match_bypass(b, "ok.ru") is True
    assert smart.match_bypass(b, "video.ok.ru") is True
    assert smart.match_bypass(b, "127.0.0.1") is True
    assert smart.match_bypass(b, "api.userapi.com") is True
    assert smart.match_bypass(b, "notvk.com") is False
    assert smart.match_bypass("", "vk.com") is False


def test_pick_best_retries_when_prev_best_dies(env):
    smart.ensure_targets(env.conn)
    p1 = smart.pick_best(env.conn, "youtube")
    assert p1["best"] == {"member": "b", "node": "b2", "ms": 90}
    # b2 умер: старый код брал только prev-кандидата (b2) и member b выпадал
    env.clash_b.delays["b2"] = None
    env.clash_b.delays["b1"] = 110
    p2 = smart.pick_best(env.conn, "youtube")
    assert p2["best"] == {"member": "b", "node": "b1", "ms": 110}


def test_pick_best_no_live_nodes(env):
    smart.ensure_targets(env.conn)
    for d in (env.clash_a.delays, env.clash_b.delays):
        for k in list(d):
            d[k] = None
    p = smart.pick_best(env.conn, "youtube")
    assert p["best"] is None
    assert all("node" not in e for e in p["per_member"])


class _EchoServer:
    """Прямой TCP-эхо-сервер (цель для bypass-соединения)."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    @staticmethod
    def _handle(c):
        try:
            while True:
                d = c.recv(4096)
                if not d:
                    break
                c.sendall(b"DIRECT:" + d)
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.srv.close()


def test_smart_front_bypass_goes_direct(env, monkeypatch):
    from nekopool import control as ctl
    echo = _EchoServer()
    monkeypatch.setattr(ctl, "settings", lambda: {"smart_bypass": "127.0.0.1"})
    front = SmartFront(port=_free_port(), hits=smart.HitCounter(),
                       routes_fn=lambda: [("youtube.com", echo.port, "youtube")])
    front.start()
    assert front.bound.wait(3)
    try:
        # HTTP CONNECT напрямую
        s = socket.create_connection(("127.0.0.1", front.port), timeout=5)
        s.sendall(f"CONNECT 127.0.0.1:{echo.port} HTTP/1.1\r\nHost: 127.0.0.1:{echo.port}\r\n\r\n".encode())
        data = _recv_until(s, b"200 ")
        assert b"200 Connection Established" in data
        s.sendall(b"hi")
        assert s.recv(100) == b"DIRECT:hi"
        s.close()
        assert front.stats["direct"] == 1 and front.stats["smart"] == 0
        # SOCKS5 напрямую
        s = socket.create_connection(("127.0.0.1", front.port), timeout=5)
        s.sendall(b"\x05\x01\x00")
        assert s.recv(2) == b"\x05\x00"
        host = b"127.0.0.1"
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + echo.port.to_bytes(2, "big"))
        resp = s.recv(10)
        assert resp[0] == 5 and resp[1] == 0
        s.sendall(b"yo")
        assert s.recv(100) == b"DIRECT:yo"
        s.close()
        assert front.stats["direct"] == 2
        time.sleep(0.2)
        ev = [e for e in front.recent if e[3] == "direct"]
        assert len(ev) == 2 and all(e[4] >= 2 for e in ev)
    finally:
        front.stop()
        echo.close()


def test_site_hit_log_period(tmp_path):
    conn = db.connect(tmp_path / "sm.db")
    hc = smart.HitCounter()
    hc.add("a.com"); hc.add("a.com"); hc.add("b.com")
    assert hc.flush(conn) == 2
    conn.execute("UPDATE site_hit_log SET ts = ts - 7200")  # состарим на 2 часа
    conn.commit()
    hc.add("b.com"); hc.flush(conn)
    all_sites = smart.frequent_sites(conn, limit=10, min_hits=1)
    assert {s["host"]: s["hits"] for s in all_sites} == {"a.com": 2, "b.com": 2}
    now = time.time()
    recent = smart.frequent_sites(conn, limit=10, min_hits=1, since=now - 60)
    assert len(recent) == 1 and recent[0]["host"] == "b.com" and recent[0]["hits"] == 1
    since, until = smart.period_bounds("1m", now=now)
    assert since == now - 60 and until == now
    assert smart.period_bounds("all") == (None, None)
    assert smart.period_bounds("custom", from_ts=10.0, to_ts=20.0) == (10.0, 20.0)
    smart.reset_site_hits(conn)
    assert smart.frequent_sites(conn) == []


def test_hit_counter_tracks_apps(env):
    """Частые сайты: приложение-клиент учитывается в истории (site_app_hits + app в логе)."""
    hc = smart.HitCounter()
    hc.add("youtube.com", "firefox")
    hc.add("youtube.com", "firefox")
    hc.add("youtube.com", "chrome")
    hc.add("vk.com", "telegram-desktop")
    hc.flush(env.conn)
    now = time.time()
    rows = smart.frequent_sites(env.conn, limit=10, min_hits=1)
    yt = next(r for r in rows if r["host"] == "youtube.com")
    assert yt["hits"] == 3
    apps = {a["app"]: a["hits"] for a in yt["apps"]}
    assert apps == {"firefox": 2, "chrome": 1}, apps
    vk = next(r for r in rows if r["host"] == "vk.com")
    assert vk["apps"] == [{"app": "telegram-desktop", "hits": 1}]
    # за период (из лога) — тоже с приложениями
    rows_p = smart.frequent_sites(env.conn, limit=10, min_hits=1, since=now - 60)
    yt_p = next(r for r in rows_p if r["host"] == "youtube.com")
    assert {a["app"] for a in yt_p["apps"]} == {"firefox", "chrome"}
    # сброс чистит и site_app_hits
    smart.reset_site_hits(env.conn)
    assert env.conn.execute("SELECT COUNT(*) FROM site_app_hits").fetchone()[0] == 0


def test_procattr_self_lookup():
    """procattr находит имя процесса по порту своего же сокета (Linux)."""
    import os as _os
    if _os.name == "nt":
        return
    import socket as _s
    from nekopool import procattr
    srv = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0)); srv.listen(1)
    port = srv.getsockname()[1]
    cli = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
    cli.connect(("127.0.0.1", port))
    conn, _ = srv.accept()
    name = procattr.app_for_peer(cli.getsockname())
    print("peer:", cli.getsockname(), "→ app:", name)
    assert name != "", "приложение не определено"
    assert "python" in name.lower(), name
    for x in (conn, cli, srv):
        x.close()
