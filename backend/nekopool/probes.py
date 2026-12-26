"""Активные пробы LLM-эндпоинтов: локальные серверы Hermes (llama.cpp), OpenRouter, TokenRouter, свои цели.

Семантика ok: любой HTTP-ответ (включая 401/403/429/5xx) = сервер жив (ok=1), код пишем в code.
Сетевая ошибка/таймаут = ok=0. Так провайдер с ключом не «падает» в метриках без причины.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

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


#: Порты, где обычно слушают локальные LLM-серверы (llama.cpp, Ollama и пр.)
DETECT_PORTS: list[int] = [8800, 8801, 8802, 8803, 8804, 8805, 8806, 8807, 8808, 8809, 8810,
                           11434, 8000, 8080]
DETECT_PATHS = (("/health", "llama"), ("/api/tags", "ollama"), ("/v1/models", "llm"))
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def guess_kind(url: str) -> str:
    """Тип цели по хосту: локальный сервер (hermes-local) или внешний провайдер (llm-provider)."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return "hermes-local" if host in _LOCAL_HOSTS else "llm-provider"


def normalize_target(name: str, url: str, kind: str = "") -> dict:
    """Проверить и нормализовать цель пробы. ValueError — с текстом для UI."""
    name = (name or "").strip()
    url = (url or "").strip()
    if not name:
        raise ValueError("нужно имя цели")
    if not re.match(r"^https?://[^\s]+$", url):
        raise ValueError("URL должен начинаться с http:// или https://")
    return {"name": name[:48], "url": url[:400],
            "kind": (kind or "").strip()[:24] or guess_kind(url)}


def load_targets_file(path) -> list[dict]:
    """Прочитать probes.json (список целей); [] если файла нет/битый."""
    p = Path(path)
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    out = []
    for t in data:
        if isinstance(t, dict) and t.get("url") and t.get("name"):
            out.append({"name": str(t["name"])[:48], "url": str(t["url"])[:400],
                        "kind": str(t.get("kind") or "")[:24]})
    return out


def save_targets_file(path, targets: list[dict]) -> None:
    """Атомарно записать probes.json."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(list(targets), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def detect_local(ports: list[int] | None = None, timeout: float = 0.5) -> list[dict]:
    """Найти локальные LLM-сервисы: /health (llama.cpp), /api/tags (Ollama), /v1/models."""
    ports = DETECT_PORTS if ports is None else list(ports)

    def check(port: int):
        for path, tag in DETECT_PATHS:
            url = f"http://127.0.0.1:{port}{path}"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "neko-pool probe-detect"})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if 200 <= resp.status < 300:
                        return {"name": f"{tag}-{port}", "url": url, "kind": "hermes-local"}
            except Exception:  # noqa: BLE001 — просто пробуем следующий путь
                continue
        return None

    with ThreadPoolExecutor(max_workers=min(16, max(1, len(ports)))) as ex:
        return [r for r in ex.map(check, ports) if r]
