"""Супервизор пула для Windows (и опционально Linux): members на sing-box / HiddifyCli.

Повторяет логику Linux-сервиса proxy-pool-manager внутри процесса neko-pool:
  - читает pool.json (members, front_port, интервалы, services)
  - запускает ядро для каждого enabled member'а: `sing-box run -c cfg -D dir`
    (или `HiddifyCli srun -c cfg -D dir`, если в пути «hiddifycli»; mihomo: `-f cfg -d dir`)
  - каждые check_interval_sec проверяет живой трафик через mixed-порт, пишет champion.json
  - TCP-фронт на front_port → чемпион (каждое новое соединение)
  - при 3 фейлах — rescan через Clash API (delay-скан + переключение селектора)
  - матрица сервисов → services.json

Пишет те же файлы состояния, что и proxy-pool (на Windows — %LOCALAPPDATA%\\proxy-pool).
Включается: os.name == "nt" (всегда) или NEKOPOOL_SUPERVISOR=1.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, control


def _log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    try:
        p = config.POOL_STATE_DIR / "manager.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def core_command(binary: str, cfg: str, datadir: str) -> list[str]:
    """Команда запуска ядра по имени бинарника."""
    name = Path(binary).name.lower()
    if "hiddifycli" in name or name.startswith("hiddify-cli"):
        return [binary, "srun", "-c", cfg, "-D", datadir]
    if "mihomo" in name or "clash" in name:
        return [binary, "-f", cfg, "-d", datadir]
    return [binary, "run", "-c", cfg, "-D", datadir]


def _resolve_core() -> str:
    s = control.settings()
    cur = str(s.get("hiddify_bin") or "").strip()
    if cur and Path(cur).is_file():
        return cur
    det = control.detect_hiddify()
    if det:
        return det
    # Windows: sing-box рядом с приложением
    if os.name == "nt":
        for c in (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "NekoPool" / "core" / "sing-box.exe",
                  Path(os.environ.get("ProgramFiles", "")) / "NekoPool" / "core" / "sing-box.exe"):
            if c.is_file():
                return str(c)
    return ""

def _popup_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


class _Member:
    def __init__(self, spec: dict):
        self.spec = spec
        self.name = spec["name"]
        self.proc: subprocess.Popen | None = None
        self.fails = 0
        self.ema_ms: float | None = None
        self.rescan_ts = 0.0
        self._last_restart = 0.0

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


class PoolSupervisor(threading.Thread):
    """Фон: члены пула + health-check + champion + TCP-фронт."""

    def __init__(self, poll: float = 1.0):
        super().__init__(name="pool-supervisor", daemon=True)
        self.poll = poll
        self._stop_evt = threading.Event()
        self._members: dict[str, _Member] = {}
        self._core = ""
        self._front_sock: socket.socket | None = None
        self._front_port: int | None = None
        self._last_champion: str | None = None
        self._last_svc = 0.0
        self.state = {"running": False, "champion": None, "core": "", "members": {}}

    # ---------- служебное ----------
    def _champion_port(self) -> int | None:
        try:
            d = json.loads((config.POOL_STATE_DIR / "champion.json").read_text(encoding="utf-8"))
            p = d.get("port")
            return p if isinstance(p, int) else None
        except (OSError, ValueError):
            return None

    def _ensure(self, m: _Member) -> None:
        if m.alive():
            return
        now = time.time()
        if now - m._last_restart < 10:
            return
        m._last_restart = now
        cfg = m.spec.get("config") or str(config.POOL_DATA_DIR / "members" / f"{m.name}.json")
        datadir = Path(m.spec.get("datadir") or (config.POOL_DATA_DIR / "data" / m.name))
        datadir.mkdir(parents=True, exist_ok=True)
        try:
            cmd = core_command(self._core, str(cfg), str(datadir))
            m.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      **_popup_kwargs())
            _log(f"member {m.name}: запущен pid={m.proc.pid} ({Path(self._core).name})")
        except OSError as e:
            _log(f"member {m.name}: не удалось запустить {self._core}: {e}")

    @staticmethod
    def _check_member(m: _Member, url: str, timeout: float) -> tuple[bool, float | None]:
        port = m.spec.get("mixed_port")
        if not port:
            return False, None
        handler = urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{port}",
                                               "https": f"http://127.0.0.1:{port}"})
        opener = urllib.request.build_opener(handler)
        t0 = time.time()
        try:
            r = opener.open(url, timeout=timeout)
            r.read(256)
            r.close()
            return True, (time.time() - t0) * 1000
        except urllib.error.HTTPError:
            return True, (time.time() - t0) * 1000
        except Exception:
            return False, None

    @staticmethod
    def _check_service(port: int, url: str, timeout: float) -> tuple[bool, float | None]:
        handler = urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{port}",
                                               "https": f"http://127.0.0.1:{port}"})
        opener = urllib.request.build_opener(handler)
        t0 = time.time()
        try:
            r = opener.open(url, timeout=timeout)
            r.read(128)
            r.close()
            return True, (time.time() - t0) * 1000
        except urllib.error.HTTPError:
            return True, (time.time() - t0) * 1000
        except Exception:
            return False, None

    def _run_service_checks(self, services, timeout: float) -> None:
        results = {name: {} for name in self._members}
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {}
            for m in self._members.values():
                for svc in services:
                    futs[ex.submit(self._check_service, m.spec["mixed_port"], svc["url"], timeout)] = (m.name, svc["name"])
            for fut, (mname, sname) in futs.items():
                try:
                    ok, ms = fut.result()
                except Exception:
                    ok, ms = False, None
                results[mname][sname] = {"ok": ok, "ms": round(ms) if ms else None}
        _write_json_atomic(config.POOL_STATE_DIR / "services.json",
                           {"ts": time.time(), "members": results})

    def _rescan(self, m: _Member, url: str, timeout: float) -> None:
        clash = m.spec.get("clash_port")
        if not clash:
            return
        base = f"http://127.0.0.1:{clash}"
        try:
            with urllib.request.urlopen(f"{base}/proxies/proxy", timeout=5) as r:
                nodes = json.load(r).get("all") or []
        except Exception as e:
            _log(f"rescan {m.name}: clash api недоступен: {e}")
            return
        if not nodes:
            return

        def delay_test(name):
            u = (f"{base}/proxies/{urllib.parse.quote(name, safe='')}/delay"
                 f"?timeout=2500&url={urllib.parse.quote('https://www.gstatic.com/generate_204', safe='')}")
            try:
                with urllib.request.urlopen(u, timeout=6) as r:
                    return name, json.load(r).get("delay", 999999)
            except Exception:
                return name, 999999

        with ThreadPoolExecutor(max_workers=24) as ex:
            results = list(ex.map(delay_test, nodes))
        alive = sorted([(n, d) for n, d in results if d < 999999], key=lambda t: t[1])
        _log(f"rescan {m.name}: {len(alive)}/{len(nodes)} нод прошли delay-тест")
        if not alive:
            _log(f"rescan {m.name}: живых нод нет — member исчерпан")
            return

        def set_sel(name):
            req = urllib.request.Request(f"{base}/proxies/proxy",
                                         data=json.dumps({"name": name}).encode(),
                                         headers={"Content-Type": "application/json"}, method="PUT")
            urllib.request.urlopen(req, timeout=5).read()

        best = None
        for name, _ in alive[:5]:
            try:
                set_sel(name)
                time.sleep(0.4)
                ok, ms = self._check_member(m, url, timeout)
                if ok and (best is None or ms < best[1]):
                    best = (name, ms)
            except Exception:
                pass
        if best:
            try:
                set_sel(best[0])
                _log(f"rescan {m.name}: селектор → '{best[0]}' (реальный тест {best[1]:.0f}ms)")
            except Exception:
                pass

    def _pick_champion(self, results: dict[str, tuple[bool, float | None]]) -> None:
        alive = []
        for name, (ok, ms) in results.items():
            if ok and ms is not None:
                m = self._members[name]
                m.ema_ms = ms if m.ema_ms is None else round(0.3 * ms + 0.7 * m.ema_ms)
                alive.append((m.ema_ms, name))
        if not alive:
            return
        alive.sort()
        best_ms, best_name = alive[0]
        _write_json_atomic(config.POOL_STATE_DIR / "champion.json",
                           {"port": self._members[best_name].spec["mixed_port"],
                            "name": best_name, "ms": best_ms, "ts": time.time()})
        self.state["champion"] = best_name
        if best_name != self._last_champion:
            _log(f"champion: {best_name} (порт {self._members[best_name].spec['mixed_port']}, EMA {best_ms:.0f}ms)")
            self._last_champion = best_name

    # ---------- TCP-фронт ----------
    def _front_loop(self, port: int) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", port))
            srv.listen(128)
        except OSError as e:
            _log(f"front: не удалось занять порт {port}: {e}")
            return
        self._front_sock = srv
        _log(f"front: слушает 127.0.0.1:{port}")
        while not self._stop_evt.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            threading.Thread(target=self._front_handle, args=(conn,), daemon=True).start()

    def _front_handle(self, conn: socket.socket) -> None:
        p = self._champion_port()
        if not p:
            conn.close()
            return
        try:
            up = socket.create_connection(("127.0.0.1", p), timeout=10)
            up.settimeout(None)
        except OSError:
            conn.close()
            return

        def pipe(a, b):
            try:
                while True:
                    data = a.recv(65536)
                    if not data:
                        break
                    b.sendall(data)
            except OSError:
                pass
            finally:
                for s in (a, b):
                    try:
                        s.close()
                    except OSError:
                        pass

        t = threading.Thread(target=pipe, args=(up, conn), daemon=True)
        t.start()
        pipe(conn, up)

    # ---------- основной цикл ----------
    def _reload(self) -> bool:
        pool = control.load_pool()
        self._core = _resolve_core()
        specs = [m for m in pool.get("members") or [] if m.get("enabled", True)]
        old = self._members
        self._members = {}
        for spec in specs:
            m = old.get(spec["name"]) or _Member(spec)
            m.spec = spec
            self._members[spec["name"]] = m
        # остановить убранные
        for name, m in old.items():
            if name not in self._members and m.alive() and m.proc:
                try:
                    m.proc.terminate()
                except OSError:
                    pass
        self._front_port = int(pool.get("front_port") or 12335)
        self.state["running"] = bool(self._members) and bool(self._core)
        self.state["core"] = self._core
        self.state["members"] = {n: {"alive": m.alive(), "mixed_port": m.spec.get("mixed_port")}
                                 for n, m in self._members.items()}
        if not self._core:
            _log("supervisor: ядро не найдено (настройка hiddify_bin / sing-box.exe)")
        return bool(self._members and self._core)

    def run(self) -> None:
        _log("supervisor: старт")
        while not self._stop_evt.is_set():
            try:
                self._run_cycle()
            except Exception as e:  # noqa
                _log(f"supervisor error: {e}")
            self._stop_evt.wait(self.poll)

    def _run_cycle(self) -> None:
        if not self._reload():
            self._stop_evt.wait(5)
            return
        pool = control.load_pool()
        interval = float(pool.get("check_interval_sec") or 30)
        url = pool.get("check_url") or "https://api.telegram.org"
        timeout = float(pool.get("check_timeout_sec") or 8)
        services = pool.get("services") or []
        svc_interval = float(pool.get("service_check_interval_sec") or 300)
        if self._front_sock is None and self._front_port:
            threading.Thread(target=self._front_loop, args=(self._front_port,), daemon=True).start()

        for m in self._members.values():
            self._ensure(m)
        results: dict[str, tuple[bool, float | None]] = {}
        with ThreadPoolExecutor(max_workers=len(self._members)) as ex:
            futs = {ex.submit(self._check_member, m, url, timeout): m for m in self._members.values()}
            for fut, m in futs.items():
                try:
                    results[m.name] = fut.result()
                except Exception:
                    results[m.name] = (False, None)
        for name, (ok, _ms) in results.items():
            m = self._members[name]
            if ok:
                m.fails = 0
            else:
                m.fails += 1
                if m.fails >= 3 and time.time() - m.rescan_ts > 600:
                    m.rescan_ts = time.time()
                    threading.Thread(target=self._rescan, args=(m, url, timeout), daemon=True).start()
        if services and time.time() - self._last_svc >= svc_interval:
            self._last_svc = time.time()
            threading.Thread(target=self._run_service_checks, args=(services, timeout), daemon=True).start()
        self._pick_champion(results)
        status = " ".join(f"{n}:{'✓' if results[n][0] else '✗'}"
                          f"{'' if results[n][1] is None else f'{results[n][1]:.0f}ms'}"
                          for n in self._members)
        _log(f"check: {status}")
        # сон до следующей проверки (шагами, чтобы реагировать на stop)
        deadline = time.time() + interval
        while time.time() < deadline and not self._stop_evt.is_set():
            self._stop_evt.wait(min(1.0, max(0.1, deadline - time.time())))

    def stop(self) -> None:
        self._stop_evt.set()
        if self._front_sock is not None:
            try:
                self._front_sock.close()
            except OSError:
                pass
        for m in self._members.values():
            if m.alive() and m.proc is not None:
                try:
                    m.proc.terminate()
                except OSError:
                    pass
