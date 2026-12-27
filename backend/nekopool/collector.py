"""Пассивный коллектор: инкрементальный tail manager.log + импорт state-файлов.

Ничего не пишет в proxy-pool — только читает. Состояние tail'а (inode, offset)
хранится в collector_state, поэтому перезапуск приложения не теряет метрики.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from . import parsers
from .nodesync import sync_member_config, sync_sources


class Collector:
    def __init__(self, conn, pool_state: str | Path, pool_data: str | Path,
                 poll_interval: float = 2.0):
        self.conn = conn
        self.pool_state = Path(pool_state)
        self.pool_data = Path(pool_data)
        self.poll_interval = poll_interval
        self._buf: dict[str, str] = {}
        self._stopped = False
        self._poll_count = 0

    # --- состояние tail'а ---
    def _get_state(self, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM collector_state WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def _set_state(self, key: str, value) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO collector_state(key, value) VALUES(?,?)",
            (key, str(value)))

    # --- tail одного файла ---
    def _tail(self, path: Path, on_line) -> None:
        key = f"tail:{path}"
        try:
            st = os.stat(path)
        except OSError:
            return
        inode, offset = st.st_ino, 0
        prev = self._get_state(key)
        if prev:
            try:
                inode_s, offset_s = prev.split(":")
                if int(inode_s) == st.st_ino:
                    offset = int(offset_s)
                    if offset > st.st_size:      # файл усечён (ротация)
                        offset = 0
            except ValueError:
                offset = 0
        try:
            with open(path, "rb") as f:
                if offset:
                    f.seek(offset)
                data = f.read()
                new_offset = f.tell()
        except OSError:
            return
        if data:
            text = self._buf.get(str(path), "") + data.decode("utf-8", errors="replace")
            lines = text.split("\n")
            self._buf[str(path)] = lines.pop()  # хвост — неполная строка
            for line in lines:
                if line.strip():
                    on_line(line)
        self._set_state(key, f"{st.st_ino}:{new_offset}")

    # --- импорт JSON-файла по изменению mtime ---
    def _import_json(self, path: Path, handler) -> None:
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return
        key = f"mtime:{path}"
        if self._get_state(key) == f"{mtime}":
            return
        try:
            import json
            handler(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return
        self._set_state(key, f"{mtime}")

    # --- обработчики событий manager.log ---
    def _on_manager_line(self, line: str) -> None:
        for ev in parsers.parse_line(line):
            kind = ev["kind"]
            if kind == "check":
                self.conn.execute(
                    "INSERT INTO checks(ts, member, ok, latency_ms) VALUES(?,?,?,?)",
                    (ev["ts"], ev["member"], ev["ok"], ev["ms"]))
            elif kind == "champion":
                self.conn.execute(
                    "INSERT INTO champion_events(ts, member, port, ema_ms) VALUES(?,?,?,?)",
                    (ev["ts"], ev["member"], ev["port"], ev["ema_ms"]))
            elif kind == "rescan":
                self.conn.execute(
                    """INSERT INTO rescan_events(ts, member, outcome, nodes_total, nodes_passed,
                       duration_s, selected_tag, real_test_ms) VALUES(?,?,?,?,?,?,?,?)""",
                    (ev["ts"], ev["member"], ev["outcome"], ev.get("nodes_total"),
                     ev.get("nodes_passed"), ev.get("duration_s"),
                     ev.get("selected_tag"), ev.get("real_test_ms")))
            elif kind == "services":
                self.conn.execute(
                    "INSERT INTO service_matrix(ts, member, ok_n, total_n, failed) VALUES(?,?,?,?,?)",
                    (ev["ts"], ev["member"], ev["ok_n"], ev["total_n"], ev["failed"]))
            elif kind in ("member_start", "member_event", "manager_event"):
                self.conn.execute(
                    "INSERT INTO member_events(ts, member, kind, details) VALUES(?,?,?,?)",
                    (ev["ts"], ev.get("member") or "", kind,
                     str(ev.get("details") or ev.get("port") or "")))

    def _on_services_snapshot(self, data: dict) -> None:
        ts = float(data.get("ts") or time.time())
        members = data.get("members") or {}
        rows = [(ts, mname, svc, 1 if v.get("ok") else 0, v.get("ms"))
                for mname, services in members.items()
                for svc, v in (services or {}).items() if isinstance(v, dict)]
        if rows:
            self.conn.executemany(
                "INSERT INTO service_checks(ts, member, service, ok, ms) VALUES(?,?,?,?,?)", rows)

    def _on_member_line(self, member: str, line: str) -> None:
        ev = parsers.parse_member_line(line)
        if not ev:
            return
        self.conn.execute(
            "INSERT INTO member_log_errors(ts, member, level, tag, message) VALUES(?,?,?,?,?)",
            (ev["ts"], member, ev["level"], ev["tag"], ev["message"]))

    def _on_services_scan(self, data: dict) -> None:
        """services-scan.json: {ts, members: {name: {nodes, elapsed, services: {svc: {tag: ms|null}}}}}
        Храним только ПОСЛЕДНИЙ скан на member'а (старые удаляем)."""
        ts = float(data.get("ts") or time.time())
        members = data.get("members") or {}
        for mname, minfo in members.items():
            if not isinstance(minfo, dict):
                continue
            services = minfo.get("services") or {}
            node_count = int(minfo.get("nodes") or 0)
            cur = self.conn.execute(
                "INSERT INTO scan_imports(ts, node_count, member) VALUES(?,?,?)",
                (ts, node_count, mname))
            scan_id = cur.lastrowid
            self.conn.execute(
                "DELETE FROM scan_imports WHERE member=? AND scan_id<?", (mname, scan_id))
            self.conn.execute("DELETE FROM scan_nodes WHERE sub=?", (mname,))
            rows = [(scan_id, tag, mname, svc, ms, ts)
                    for svc, tag_ms in services.items()
                    for tag, ms in (tag_ms or {}).items()]
            if rows:
                self.conn.executemany(
                    "INSERT INTO scan_nodes(scan_id, node_key, sub, service, ms, ts) VALUES(?,?,?,?,?,?)",
                    rows)

    # --- один цикл опроса ---
    def poll_once(self) -> None:
        self._poll_count += 1
        # manager.log (+ ротированный .1 один раз)
        self._tail(self.pool_state / "manager.log", self._on_manager_line)
        ml1 = self.pool_state / "manager.log.1"
        if ml1.exists() and self._get_state("imported:tail:manager.log.1") is None:
            self._tail(ml1, self._on_manager_line)
            self._set_state("imported:tail:manager.log.1", "1")
        # member-логи sing-box (ошибки/предупреждения по нодам)
        members_dir_logs = self.pool_state
        if members_dir_logs.is_dir():
            for p in sorted(members_dir_logs.glob("member-*.log")):
                mname = p.stem[len("member-"):]
                self._tail(p, lambda line, m=mname: self._on_member_line(m, line))
        # снимки состояния
        self._import_json(self.pool_state / "services.json", self._on_services_snapshot)
        self._import_json(self.pool_state / "services-scan.json", self._on_services_scan)
        # конфиги members -> nodes
        members_dir = self.pool_data / "members"
        if members_dir.is_dir():
            for p in sorted(members_dir.glob("*.json")):
                try:
                    mtime = os.stat(p).st_mtime
                except OSError:
                    continue
                key = f"mtime:{p}"
                if self._get_state(key) != f"{mtime}":
                    sync_member_config(self.conn, p.stem, p)
                    self._set_state(key, f"{mtime}")
        # источники подписок
        self._import_json(self.pool_data / "sources.json",
                          lambda data: sync_sources(self.conn, self.pool_data / "sources.json"))
        #.retention: чистим member_log_errors старше 7 дней (~раз в 10 минут)
        if self._poll_count % 300 == 0:
            self.conn.execute("DELETE FROM member_log_errors WHERE ts < ?", (time.time() - 7 * 86400,))
        self.conn.commit()
        # лимиты размера истории и логов (настройки history_max_mb / logs_max_mb; ~раз в 5 минут)
        if self._poll_count % 150 == 0:
            self._maintenance()

    def _maintenance(self) -> None:
        """Обрезка истории под лимит (МБ) и подрезка разросшихся *.log (старые замещаются)."""
        from . import db as _db
        try:
            from . import control as _control
            st = _control.settings()
        except Exception:
            return
        hm = int(st.get("history_max_mb") or 0)
        if hm > 0:
            try:
                if _db.db_files_bytes() > hm * 1024 * 1024:
                    _db.prune_history(self.conn, hm * 1024 * 1024)
            except Exception as e:
                print(f"[neko-pool] prune history error: {e}", file=sys.stderr)
        lm = int(st.get("logs_max_mb") or 0)
        if lm > 0:
            try:
                _db.cap_log_files(None, lm)
            except Exception:
                pass

    def run_forever(self) -> None:
        while not self._stopped:
            try:
                self.poll_once()
            except Exception as e:  # не убивать цикл из-за одной ошибки
                import sys
                print(f"[neko-pool] collector error: {e}", file=sys.stderr)
            time.sleep(self.poll_interval)

    def stop(self) -> None:
        self._stopped = True
