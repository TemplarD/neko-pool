"""Активные пробы LLM-эндпоинтов: локальные серверы Hermes (llama.cpp), OpenRouter, TokenRouter, свои цели.

Семантика ok: любой HTTP-ответ (включая 401/403/429/5xx) = сервер жив (ok=1), код пишем в code.
Сетевая ошибка/таймаут = ok=0. Так провайдер с ключом не «падает» в метриках без причины.
"""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

#: цели по умолчанию — без личных данных: localhost-порты и публичные API
DEFAULT_TARGETS: list[dict] = [
    {"name": "llama-secgemma", "kind": "hermes-local", "url": "http://127.0.0.1:8801/health"},
    {"name": "llama-qwen4vk", "kind": "hermes-local", "url": "http://127.0.0.1:8805/health"},
    {"name": "openrouter", "kind": "llm-provider", "url": "https://openrouter.ai/api/v1/models"},
    {"name": "tokenrouter", "kind": "llm-provider", "url": "https://api.tokenrouter.io/v1/models"},
]


def probe_target(target: dict, timeout: float = 8.0) -> dict:
    """Одна проба цели {'name','kind','url'} -> результат с метриками."""
    url = str(target.get("url") or "")
    t0 = time.perf_counter()
    ok, code, err = 0, None, None
    if not url:
        err = "no url"
    else:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "neko-pool/0.2 probe"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = resp.status
                ok = 1
        except urllib.error.HTTPError as e:
            # сервер ответил — он жив, даже если 401/403/429/5xx
            code = e.code
            ok = 1
        except Exception as e:  # URLError, timeout, ConnectionRefused...
            err = f"{type(e).__name__}: {e}"[:200]
    ms = (time.perf_counter() - t0) * 1000
    return {
        "ts": time.time(),
        "name": str(target.get("name") or "?"),
        "kind": str(target.get("kind") or ""),
        "url": url,
        "ok": ok,
        "ms": round(ms, 1),
        "code": code,
        "error": err,
    }


class ProbeRunner:
    """Фоновый пробер: раз в interval опрашивает все цели параллельно, пишет пачкой в SQLite."""

    def __init__(self, conn, targets: list[dict] | None = None,
                 interval: float = 15.0, timeout: float = 8.0, retention_days: int = 90):
        self._conn = conn
        self.targets = list(targets if targets is not None else DEFAULT_TARGETS)
        self.interval = max(1.0, float(interval))
        self.timeout = float(timeout)
        self.retention_s = retention_days * 86400
        self._stop = threading.Event()
        self._last_prune = 0.0

    def run_once(self) -> list[dict]:
        if not self.targets:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(self.targets))) as ex:
            results = list(ex.map(lambda t: probe_target(t, self.timeout), self.targets))
        self._conn.executemany(
            "INSERT INTO probes(ts, name, kind, url, ok, ms, code, error) VALUES(?,?,?,?,?,?,?,?)",
            [(r["ts"], r["name"], r["kind"], r["url"], r["ok"], r["ms"], r["code"], r["error"])
             for r in results])
        self._conn.commit()
        now = time.time()
        if now - self._last_prune > 3600:
            self._conn.execute("DELETE FROM probes WHERE ts < ?", (now - self.retention_s,))
            self._conn.commit()
            self._last_prune = now
        return results

    def run_forever(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as e:  # noqa: BLE001 — фоновый поток не роняем
                print(f"probe error: {e}", flush=True)
            self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()
