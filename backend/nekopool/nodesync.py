"""Синхронизация нод и подписок из конфигов members/*.json и sources.json.

Идентичность ноды = sha256(type|server|server_port) — uuid и прочие секреты НЕ храним.
Страна извлекается из флагов-эмодзи в теге ноды (🇷🇺 → RU).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

#: Типы аутбаундов, которые не являются нодами
SKIP_TYPES = {"selector", "urltest", "direct", "block", "dns", "shell"}

FLAG_RE = re.compile(r"[\U0001F1E6-\U0001F1FF]{2}")


def country_from_tag(tag: str) -> str | None:
    """Первая пара флаг-эмодзи в теге -> двухбуквенный код страны."""
    m = FLAG_RE.search(tag or "")
    if not m:
        return None
    pair = m.group(0)
    return "".join(chr(ord(c) - 0x1F1E6 + ord("A")) for c in pair)


def node_identity(type_: str, server: str, port) -> str:
    return hashlib.sha256(f"{type_}|{server}|{port}".encode()).hexdigest()


def sync_member_config(conn, name: str, cfg_path: str | Path, now: float | None = None) -> int:
    """Прочитать sing-box конфиг member'а -> таблица nodes. Возвращает число нод."""
    now = now if now is not None else time.time()
    try:
        cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    rows = []
    for ob in cfg.get("outbounds") or []:
        if not isinstance(ob, dict):
            continue
        t = ob.get("type")
        if not t or t in SKIP_TYPES:
            continue
        server = ob.get("server")
        port = ob.get("server_port")
        if server is None:
            continue
        tag = ob.get("tag") or ""
        rows.append((
            node_identity(t, str(server), port), name, tag, t,
            str(server), port, country_from_tag(tag), now, now,
        ))
    if rows:
        conn.executemany(
            """INSERT INTO nodes(node_hash, sub, tag, type, server, server_port, country, first_seen, last_seen)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(node_hash) DO UPDATE SET tag=excluded.tag, last_seen=excluded.last_seen""",
            rows,
        )
    conn.execute(
        """INSERT INTO subscriptions(name, node_count, first_seen, last_seen)
           VALUES(?,?,?,?)
           ON CONFLICT(name) DO UPDATE SET node_count=excluded.node_count, last_seen=excluded.last_seen""",
        (name, len(rows), now, now),
    )
    return len(rows)


def sync_sources(conn, sources_path: str | Path, now: float | None = None) -> None:
    """sources.json (имя -> путь/URL) -> таблица subscriptions."""
    now = now if now is not None else time.time()
    try:
        sources = json.loads(Path(sources_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(sources, dict):
        return
    for name, src in sources.items():
        src = str(src)
        kind = "file" if (src.startswith("~") or src.startswith("/")) else "url"
        conn.execute(
            """INSERT INTO subscriptions(name, source_kind, source_path, first_seen, last_seen)
               VALUES(?,?,?,?,?)
               ON CONFLICT(name) DO UPDATE SET source_kind=excluded.source_kind,
                 source_path=excluded.source_path, last_seen=excluded.last_seen""",
            (name, kind, src, now, now),
        )
