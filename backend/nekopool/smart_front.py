"""Smart-фронт: локальный TCP-прокси с маршрутизацией по хосту.

Слушает smart_port (по умолчанию 12336) и понимает:
  - HTTP CONNECT host:port
  - HTTP-прокси запросы (GET http://host/... + Host)
  - SOCKS5 (no-auth, CONNECT, домен/IP)
Выбирает upstream: smart_assign цель → mixed_port member'а (таблица routes),
иначе champion (champion.json) — как обычный front proxy-pool.
Каждое обращение по хосту учитывается в HitCounter (частые сайты).
"""
from __future__ import annotations

import collections
import json
import socket
import struct
import threading
import time
import urllib.parse

from . import config, db, procattr, smart


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise OSError("eof")
        buf += chunk
    return buf


def _pump(a: socket.socket, b: socket.socket, entry: list | None = None) -> None:
    """Двусторонний пассивный проброс байтов; entry[4] += переданные байты."""
    def pipe(src, dst):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                if entry is not None:
                    entry[4] += len(data)
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    t = threading.Thread(target=pipe, args=(b, a), daemon=True)
    t.start()
    pipe(a, b)
    t.join(timeout=5)


def champion_port() -> int | None:
    try:
        d = json.loads((config.POOL_STATE_DIR / "champion.json").read_text(encoding="utf-8"))
        p = int(d.get("port"))
        return p or None
    except (OSError, ValueError, TypeError):
        return None


class SmartFront(threading.Thread):
    """Сервер на smart_port. routes_fn() → [(suffix, port, target)]."""

    def __init__(self, port: int | None = None, db_path=None, hits: smart.HitCounter | None = None,
                 routes_fn=None, traffic: "smart.TrafficCounter | None" = None):
        super().__init__(name="smart-front", daemon=True)
        self.port = int(port or 12336)
        self.db_path = db_path
        self.hits = hits or smart.HitCounter()
        self.traffic = traffic or smart.TrafficCounter()
        self._routes_fn = routes_fn
        self._stop_evt = threading.Event()
        self._srv: socket.socket | None = None
        self._lock = threading.Lock()
        self._routes_cache: tuple[float, list] = (0.0, [])
        self._bypass_cache: tuple[float, str] = (0.0, "")
        self.recent = collections.deque(maxlen=4000)  # [ts, host, port, kind, bytes, app]
        self._tls = threading.local()   # app-клиент текущего соединения (на поток)
        self.stats = {"connections": 0, "smart": 0, "champion": 0, "direct": 0,
                      "errors": 0, "active": 0, "bytes": 0}
        self.bound = threading.Event()

    def _new_entry(self, host: str, port: int | None, kind: str) -> list:
        e = [time.time(), host, port, kind, 0, getattr(self._tls, "app", "")]
        self.recent.append(e)
        self._tls.entry = e       # для подсчёта байт за день по завершении соединения
        return e

    def _bypass_now(self) -> str:
        now = time.time()
        ts, val = self._bypass_cache
        if now - ts > 2.0:
            try:
                from . import control
                val = str(control.settings().get("smart_bypass") or "")
            except Exception:
                val = val or ""
            self._bypass_cache = (now, val)
        return val

    # ---------- маршруты ----------
    def _routes(self) -> list:
        now = time.time()
        with self._lock:
            ts, cached = self._routes_cache
            if now - ts < 3.0:
                return cached
        try:
            if self._routes_fn is not None:
                routes = self._routes_fn()
            else:
                conn = db.connect(self.db_path or config.db_path())
                try:
                    routes = smart.routes(conn)
                finally:
                    conn.close()
        except Exception:
            routes = []
        with self._lock:
            self._routes_cache = (now, routes)
        return routes

    def pick_upstream(self, host: str) -> tuple[int | None, str]:
        if smart.match_bypass(self._bypass_now(), host):
            return None, "direct"
        port = smart.match_host(self._routes(), host)
        if port:
            return port, "smart"
        return champion_port(), "champion"

    # ---------- сервер ----------
    def run(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("127.0.0.1", self.port))
            srv.listen(128)
        except OSError as e:
            self.stats["errors"] += 1
            self.error = str(e)
            return
        self._srv = srv
        self.bound.set()
        while not self._stop_evt.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            self.stats["connections"] += 1
            self.stats["active"] += 1
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()
        try:
            srv.close()
        except OSError:
            pass

    def stop(self) -> None:
        self._stop_evt.set()
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass

    # ---------- соединение ----------
    def _handle(self, conn: socket.socket) -> None:
        try:
            # какое приложение открыло соединение (по локальному порту клиента, /proc)
            try:
                self._tls.app = procattr.app_for_peer(conn.getpeername())
            except OSError:
                self._tls.app = ""
            conn.settimeout(20)
            first = conn.recv(1, socket.MSG_PEEK)
            if not first:
                return
            if first[0] == 0x05:
                self._handle_socks5(conn)
            else:
                self._handle_http(conn)
        except (OSError, struct.error):
            pass
        finally:
            self.stats["active"] = max(0, self.stats["active"] - 1)
            try:
                e = getattr(self._tls, "entry", None)
                if e is not None and len(e) > 4 and e[4]:
                    self.traffic.add(e[4])
            except Exception:
                pass
            self._tls.app = ""
            self._tls.entry = None
            try:
                conn.close()
            except OSError:
                pass

    def _connect(self, upstream_port: int) -> socket.socket:
        up = socket.create_connection(("127.0.0.1", upstream_port), timeout=10)
        up.settimeout(None)
        return up

    def _note(self, host: str, kind: str) -> None:
        if host:
            self.hits.add(host, getattr(self._tls, "app", ""))
        if kind == "smart":
            self.stats["smart"] += 1
        elif kind == "champion":
            self.stats["champion"] += 1
        elif kind == "direct":
            self.stats["direct"] += 1

    # ---------- HTTP ----------
    def _handle_http(self, conn: socket.socket) -> None:
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 65536:
            chunk = conn.recv(4096)
            if not chunk:
                return
            buf += chunk
        if b"\r\n\r\n" not in buf:
            return
        head, rest = buf.split(b"\r\n\r\n", 1)
        lines = head.split(b"\r\n")
        parts = lines[0].decode("latin1").split(" ")
        if len(parts) < 3:
            return
        method, target = parts[0], parts[1]
        host = ""
        if method.upper() == "CONNECT":
            if target.startswith("["):  # [::1]:443
                host = target[1:].split("]", 1)[0]
            else:
                host = target.rsplit(":", 1)[0]
        else:
            try:
                host = urllib.parse.urlparse(target).hostname or ""
            except ValueError:
                host = ""
            if not host:
                for ln in lines[1:]:
                    if ln.lower().startswith(b"host:"):
                        host = ln.split(b":", 1)[1].strip().decode("latin1")
                        break
        host = host.strip().lower()
        port, kind = self.pick_upstream(host)
        if kind == "direct":
            dport = 443
            if method.upper() == "CONNECT":
                try:
                    dport = int(target.rsplit(":", 1)[1])
                except (IndexError, ValueError):
                    dport = 443
            else:
                try:
                    dport = urllib.parse.urlparse(target).port or 80
                except ValueError:
                    dport = 80
            try:
                up = socket.create_connection((host, dport), timeout=10)
            except OSError:
                self.stats["errors"] += 1
                try:
                    conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                except OSError:
                    pass
                return
            self._note(host, "direct")
            entry = self._new_entry(host, dport, "direct")
            try:
                if method.upper() == "CONNECT":
                    conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    if rest:
                        up.sendall(rest)
                else:
                    u = urllib.parse.urlsplit(target)
                    path = u.path or "/"
                    if u.query:
                        path += "?" + u.query
                    head2 = (f"{method} {path} {parts[2]}".encode("latin1") + b"\r\n"
                             + b"\r\n".join(lines[1:]))
                    up.sendall(head2 + b"\r\n\r\n" + rest)
                conn.settimeout(None)
                _pump(conn, up, entry)
            finally:
                try:
                    up.close()
                except OSError:
                    pass
            return
        if not port:
            try:
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        try:
            up = self._connect(port)
        except OSError:
            self.stats["errors"] += 1
            try:
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        self._note(host, kind)
        entry = self._new_entry(host, port, kind)
        try:
            up.sendall(head + b"\r\n\r\n" + rest)
            conn.settimeout(None)
            _pump(conn, up, entry)
        finally:
            try:
                up.close()
            except OSError:
                pass

    # ---------- SOCKS5 ----------
    def _handle_socks5(self, conn: socket.socket) -> None:
        ver, nmethods = _recv_exact(conn, 2)
        if ver != 5 or nmethods == 0:
            return
        _recv_exact(conn, nmethods)
        conn.sendall(b"\x05\x00")  # no auth
        ver, cmd, _rsv, atyp = _recv_exact(conn, 4)
        if ver != 5:
            return
        if atyp == 1:
            addr = _recv_exact(conn, 4)
            tail_addr = bytes([atyp]) + addr
            host = socket.inet_ntoa(addr)
        elif atyp == 3:
            ln = _recv_exact(conn, 1)[0]
            addr = _recv_exact(conn, ln)
            tail_addr = bytes([atyp, ln]) + addr
            host = addr.decode("latin1", errors="replace")
        elif atyp == 4:
            addr = _recv_exact(conn, 16)
            tail_addr = bytes([atyp]) + addr
            host = socket.inet_ntop(socket.AF_INET6, addr)
        else:
            return
        port_bytes = _recv_exact(conn, 2)
        if cmd != 1:  # только CONNECT
            conn.sendall(b"\x05\x07\x00\x01" + b"\x00" * 6)
            return
        host = host.strip().lower()
        port, kind = self.pick_upstream(host)
        if kind == "direct":
            dport = int.from_bytes(port_bytes, "big")
            try:
                up = socket.create_connection((host, dport), timeout=10)
            except OSError:
                self.stats["errors"] += 1
                conn.sendall(b"\x05\x05\x00\x01" + b"\x00" * 6)
                return
            try:
                self._note(host, "direct")
                entry = self._new_entry(host, dport, "direct")
                conn.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)
                conn.settimeout(None)
                _pump(conn, up, entry)
            finally:
                try:
                    up.close()
                except OSError:
                    pass
            return
        if not port:
            conn.sendall(b"\x05\x05\x00\x01" + b"\x00" * 6)
            return
        try:
            up = self._connect(port)
        except OSError:
            self.stats["errors"] += 1
            conn.sendall(b"\x05\x05\x00\x01" + b"\x00" * 6)
            return
        try:
            up.sendall(b"\x05\x01\x00")
            r = _recv_exact(up, 2)
            if r[0] != 5 or r[1] != 0:
                conn.sendall(b"\x05\x01\x00\x01" + b"\x00" * 6)
                return
            up.sendall(b"\x05\x01\x00" + tail_addr + port_bytes)
            head = _recv_exact(up, 4)
            rep, oatyp = head[1], head[3]
            if oatyp == 1:
                tail = _recv_exact(up, 4 + 2)
            elif oatyp == 3:
                ln = _recv_exact(up, 1)
                tail = ln + _recv_exact(up, ln[0] + 2)
            elif oatyp == 4:
                tail = _recv_exact(up, 16 + 2)
            else:
                tail = b""
            conn.sendall(head + tail)
            if rep != 0:
                return
            self._note(host, kind)
            entry = self._new_entry(host, port, kind)
            conn.settimeout(None)
            _pump(conn, up, entry)
        finally:
            try:
                up.close()
            except OSError:
                pass


class SmartService:
    """Управляет раннером и фронтом: старт/стоп, включение, тик."""

    def __init__(self, conn=None, start_threads: bool = True):
        self.conn = conn
        self.hits = smart.HitCounter()
        self.traffic = smart.TrafficCounter()
        self.runner: smart.SmartRunner | None = None
        self.front: SmartFront | None = None
        self._lock = threading.Lock()
        self._threads = start_threads

    def start(self) -> None:
        """Поднять фон (раннер + фронт, если smart_enabled)."""
        try:
            smart.ensure_targets(self.conn)
        except Exception:
            pass
        if self.runner is None and self._threads:
            self.runner = smart.SmartRunner(self.conn, hits=self.hits, tick_cb=self.sync_front,
                                            traffic=self.traffic)
            self.runner.start()
        self.sync_front()

    def sync_front(self) -> None:
        """Перечитать настройки: включить/выключить smart-фронт."""
        from . import control
        st = control.settings()
        want = bool(st.get("smart_enabled"))
        with self._lock:
            f = self.front
            if want and f is None:
                self.front = SmartFront(port=int(st.get("smart_port") or 12336), hits=self.hits,
                                        traffic=self.traffic)
                if self._threads:
                    self.front.start()
            elif want and f is not None and f.port != int(st.get("smart_port") or 12336):
                f.stop()
                self.front = SmartFront(port=int(st.get("smart_port") or 12336), hits=self.hits,
                                        traffic=self.traffic)
                if self._threads:
                    self.front.start()
            elif not want and f is not None:
                f.stop()
                self.front = None
        if want and self.runner is not None:
            self.runner._wake.set()

    def stop(self) -> None:
        if self.runner is not None:
            self.runner.stop()
        with self._lock:
            if self.front is not None:
                self.front.stop()
                self.front = None

    def status(self) -> dict:
        from . import control
        st = control.settings()
        f = self.front
        return {
            "enabled": bool(st.get("smart_enabled")),
            "port": int(st.get("smart_port") or 12336),
            "front_running": bool(f is not None and f.is_alive()),
            "front_bound": bool(f is not None and f.bound.is_set()),
            "front_error": getattr(f, "error", None) if f is not None else None,
            "stats": dict(f.stats) if f is not None else None,
            "champion_port": champion_port(),
        }
