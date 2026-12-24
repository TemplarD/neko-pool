"""Мини-HTTP-клиент к API neko-pool (stdlib). Используется треем и MCP-сервером."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


class ApiError(Exception):
    """Ошибка API (сеть или код ответа)."""


class Client:
    def __init__(self, base: str = "http://127.0.0.1:8790", timeout: float = 8.0):
        self.base = base.rstrip("/")
        self.timeout = float(timeout)

    def _call(self, method: str, path: str, payload=None, params=None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if method != "GET":
            headers["X-NekoPool-Client"] = "1"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                j = json.loads(e.read().decode("utf-8", errors="replace"))
                detail = j.get("detail") or j.get("error") or ""
            except Exception:
                pass
            raise ApiError(f"HTTP {e.code}: {detail or e.reason}")
        except (urllib.error.URLError, OSError) as e:
            raise ApiError(f"нет связи с neko-pool ({self.base}): {e}")
        if not body:
            return {}
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError:
            return {"raw": body.decode("utf-8", errors="replace")}

    def get(self, path, **params):
        return self._call("GET", path, params=params)

    def post(self, path, payload=None):
        return self._call("POST", path, payload if payload is not None else {})

    def put(self, path, payload=None):
        return self._call("PUT", path, payload if payload is not None else {})

    def delete(self, path):
        return self._call("DELETE", path)


def default_client() -> Client:
    from . import config
    return Client(f"http://127.0.0.1:{config.PORT}")
