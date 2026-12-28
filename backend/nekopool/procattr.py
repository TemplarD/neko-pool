"""Определение приложения-клиента (процесса) по локальному TCP-соединению (Linux /proc).

Как это работает: на Linux сокет каждого процесса виден как симлинк
/proc/<pid>/fd/<n> → socket:[inode]. В /proc/net/tcp{,6} у каждой строки есть
local_address (ip:port) и inode. Для принятого соединения peer = (ip, client_port);
ищем в /proc/net/tcp строку с таким локальным портом → inode → владелец → com процесса.
"""
from __future__ import annotations

import os
import time

_CACHE = {"ts": 0.0, "ports": {}, "miss_ts": 0.0}
_MISS_TTL = 0.25    # не чаще 4 перестроек /proc в секунду при промахах


def _parse_tcp_files():
    rows = []
    for fn in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(fn, encoding="ascii", errors="replace") as f:
                next(f, None)
                for ln in f:
                    p = ln.split()
                    if len(p) < 10:
                        continue
                    try:
                        _lip, lport_hex = p[1].split(":")
                        _rip, _rport_hex = p[2].split(":")
                        lport = int(lport_hex, 16)
                        inode = p[9]
                    except (ValueError, IndexError):
                        continue
                    if inode and inode != "0":
                        rows.append((lport, inode))
        except OSError:
            continue
    return rows


def _inode_owners() -> dict:
    """inode сокета → имя процесса (comm)."""
    owners: dict = {}
    try:
        pids = [d for d in os.listdir("/proc") if d.isdigit()]
    except OSError:
        return owners
    for pid in pids:
        fddir = f"/proc/{pid}/fd"
        try:
            fds = os.listdir(fddir)
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(f"{fddir}/{fd}")
            except OSError:
                continue
            if link.startswith("socket:[") and link.endswith("]"):
                ino = link[8:-1]
                if ino not in owners:
                    try:
                        with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
                            owners[ino] = f.read().strip()
                    except OSError:
                        owners[ino] = ""
    return owners


def _build() -> dict:
    owners = _inode_owners()
    ports: dict = {}
    for lport, inode in _parse_tcp_files():
        nm = owners.get(inode) or ""
        if nm and lport not in ports:
            ports[lport] = nm
    return ports


def app_for_peer(peer) -> str:
    """Имя процесса-клиента по peer=(ip, port) принятого соединения; '' — не определено."""
    if not peer or os.name == "nt" or not os.path.isdir("/proc/net"):
        return ""
    try:
        port = int(peer[1])
    except (TypeError, ValueError, IndexError):
        return ""
    now = time.time()
    ports = _CACHE["ports"]
    name = ports.get(port, "")
    if name:
        return name
    # промах: перечитываем /proc (с ограничением частоты), затем ещё раз ищем порт
    if now - _CACHE["miss_ts"] >= _MISS_TTL:
        _CACHE["miss_ts"] = now
        _CACHE["ts"] = now
        _CACHE["ports"] = ports = _build()
        name = ports.get(port, "")
    return name
