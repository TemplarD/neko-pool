"""SQLite: схема и подключение (WAL, busy_timeout), обслуживание истории."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  member TEXT NOT NULL,
  ok INTEGER NOT NULL,
  latency_ms INTEGER
);
CREATE INDEX IF NOT EXISTS ix_checks_member_ts ON checks(member, ts);
CREATE INDEX IF NOT EXISTS ix_checks_ts ON checks(ts);

CREATE TABLE IF NOT EXISTS checks_daily(
  member TEXT NOT NULL,
  day INTEGER NOT NULL,
  n INTEGER NOT NULL DEFAULT 0,
  ok_n INTEGER NOT NULL DEFAULT 0,
  avg_ms INTEGER,
  p50_ms INTEGER,
  p95_ms INTEGER,
  PRIMARY KEY (member, day)
);

CREATE TABLE IF NOT EXISTS champion_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  member TEXT NOT NULL,
  port INTEGER,
  ema_ms INTEGER
);
CREATE INDEX IF NOT EXISTS ix_champion_ts ON champion_events(ts);

CREATE TABLE IF NOT EXISTS rescan_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  member TEXT NOT NULL,
  outcome TEXT NOT NULL,
  nodes_total INTEGER,
  nodes_passed INTEGER,
  duration_s INTEGER,
  selected_tag TEXT,
  real_test_ms INTEGER
);
CREATE INDEX IF NOT EXISTS ix_rescan_ts ON rescan_events(ts);

CREATE TABLE IF NOT EXISTS service_matrix(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  member TEXT NOT NULL,
  ok_n INTEGER,
  total_n INTEGER,
  failed TEXT
);
CREATE INDEX IF NOT EXISTS ix_service_matrix_ts ON service_matrix(ts);

CREATE TABLE IF NOT EXISTS service_checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  member TEXT NOT NULL,
  service TEXT NOT NULL,
  ok INTEGER NOT NULL,
  ms INTEGER
);
CREATE INDEX IF NOT EXISTS ix_service_checks_ts ON service_checks(ts);

CREATE TABLE IF NOT EXISTS member_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  member TEXT NOT NULL,
  kind TEXT NOT NULL,
  details TEXT
);
CREATE INDEX IF NOT EXISTS ix_member_events_ts ON member_events(ts);

CREATE TABLE IF NOT EXISTS subscriptions(
  name TEXT PRIMARY KEY,
  source_kind TEXT,
  source_path TEXT,
  node_count INTEGER NOT NULL DEFAULT 0,
  first_seen REAL,
  last_seen REAL
);

CREATE TABLE IF NOT EXISTS nodes(
  node_hash TEXT PRIMARY KEY,
  sub TEXT,
  tag TEXT,
  type TEXT,
  server TEXT,
  server_port INTEGER,
  country TEXT,
  first_seen REAL,
  last_seen REAL,
  checks_ok INTEGER NOT NULL DEFAULT 0,
  checks_fail INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_nodes_sub ON nodes(sub);
CREATE INDEX IF NOT EXISTS ix_nodes_country ON nodes(country);

CREATE TABLE IF NOT EXISTS node_sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  node_hash TEXT NOT NULL,
  started_at REAL NOT NULL,
  ended_at REAL,
  outcome TEXT,
  checks_ok INTEGER NOT NULL DEFAULT 0,
  checks_fail INTEGER NOT NULL DEFAULT 0,
  avg_ms INTEGER
);
CREATE INDEX IF NOT EXISTS ix_node_sessions_hash ON node_sessions(node_hash);

CREATE TABLE IF NOT EXISTS scan_imports(
  scan_id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  node_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS member_log_errors(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  member TEXT NOT NULL,
  level TEXT,
  tag TEXT,
  message TEXT
);
CREATE INDEX IF NOT EXISTS ix_mle_ts ON member_log_errors(ts);
CREATE INDEX IF NOT EXISTS ix_mle_member_ts ON member_log_errors(member, ts);

CREATE TABLE IF NOT EXISTS scan_nodes(
  scan_id INTEGER NOT NULL,
  node_key TEXT NOT NULL,
  service TEXT,
  ok INTEGER,
  ms INTEGER
);
CREATE INDEX IF NOT EXISTS ix_scan_nodes_scan ON scan_nodes(scan_id);
CREATE INDEX IF NOT EXISTS ix_scan_nodes_key ON scan_nodes(node_key);

CREATE TABLE IF NOT EXISTS collector_state(
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS probes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  name TEXT NOT NULL,
  kind TEXT,
  url TEXT,
  ok INTEGER NOT NULL,
  ms REAL,
  code INTEGER,
  error TEXT
);
CREATE INDEX IF NOT EXISTS ix_probes_name_ts ON probes(name, ts);
CREATE INDEX IF NOT EXISTS ix_probes_ts ON probes(ts);

-- умный выбор: цели (сервисы/сайты), лучшие ноды, назначения, частота сайтов
CREATE TABLE IF NOT EXISTS smart_targets(
  name TEXT PRIMARY KEY,
  url TEXT,
  hosts TEXT,
  kind TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  ts REAL
);
CREATE TABLE IF NOT EXISTS smart_best(
  target TEXT NOT NULL,
  member TEXT NOT NULL,
  node TEXT NOT NULL,
  ms INTEGER,
  ts REAL NOT NULL,
  PRIMARY KEY(target, member)
);
CREATE TABLE IF NOT EXISTS smart_assign(
  target TEXT PRIMARY KEY,
  member TEXT NOT NULL,
  node TEXT NOT NULL,
  ms INTEGER,
  ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS site_hits(
  host TEXT PRIMARY KEY,
  hits INTEGER NOT NULL DEFAULT 0,
  first_ts REAL,
  last_ts REAL
);
CREATE TABLE IF NOT EXISTS site_hit_log(
  ts REAL NOT NULL,
  host TEXT NOT NULL,
  hits INTEGER NOT NULL,
  app TEXT
);
CREATE INDEX IF NOT EXISTS idx_site_hit_log_ts ON site_hit_log(ts);
-- обращения по (хост × приложение): из какого приложения шёл трафик к сайту
-- суточный трафик через smart-фронт (day = int(ts // 86400), UTC) — для «объём за N дней»
CREATE TABLE IF NOT EXISTS traffic_daily(
  day INTEGER PRIMARY KEY,
  bytes INTEGER NOT NULL DEFAULT 0
);
-- скрытые (удалённые пользователем) сервис-цели: ensure_targets их не воскрешает
CREATE TABLE IF NOT EXISTS smart_hidden(
  name TEXT PRIMARY KEY,
  ts REAL
);
CREATE TABLE IF NOT EXISTS site_app_hits(
  host TEXT NOT NULL,
  app TEXT NOT NULL DEFAULT '',
  hits INTEGER NOT NULL DEFAULT 0,
  first_ts REAL,
  last_ts REAL,
  PRIMARY KEY(host, app)
);
CREATE TABLE IF NOT EXISTS member_nodes(
  member TEXT NOT NULL,
  node TEXT NOT NULL,
  delay_ms INTEGER,
  ts REAL,
  PRIMARY KEY(member, node)
);

-- быстрые «последние» значения (обновляются триггерами): /api/status, /api/probes и CLI
-- не зависят от размера истории (при 1 ГБ БД и 1000 нод — мгновенно)
CREATE TABLE IF NOT EXISTS latest_checks(
  member TEXT PRIMARY KEY,
  ts REAL NOT NULL,
  ok INTEGER NOT NULL,
  latency_ms INTEGER
);
CREATE TABLE IF NOT EXISTS latest_probes(
  name TEXT PRIMARY KEY,
  ts REAL NOT NULL,
  kind TEXT,
  url TEXT,
  ok INTEGER NOT NULL,
  ms REAL,
  code INTEGER,
  error TEXT
);
CREATE TRIGGER IF NOT EXISTS trg_checks_latest AFTER INSERT ON checks
BEGIN
  INSERT OR REPLACE INTO latest_checks(member, ts, ok, latency_ms)
  SELECT NEW.member, NEW.ts, NEW.ok, NEW.latency_ms
  WHERE NEW.ts >= COALESCE((SELECT ts FROM latest_checks WHERE member = NEW.member), 0);
END;
CREATE TRIGGER IF NOT EXISTS trg_probes_latest AFTER INSERT ON probes
BEGIN
  INSERT OR REPLACE INTO latest_probes(name, ts, kind, url, ok, ms, code, error)
  SELECT NEW.name, NEW.ts, NEW.kind, NEW.url, NEW.ok, NEW.ms, NEW.code, NEW.error
  WHERE NEW.ts >= COALESCE((SELECT ts FROM latest_probes WHERE name = NEW.name), 0);
END;
"""


MIGRATIONS = [
    # (таблица, колонка, объявление) — для уже созданных БД
    ("scan_imports", "member", "TEXT"),
    ("scan_nodes", "sub", "TEXT"),
    ("scan_nodes", "ts", "REAL"),
    ("site_hit_log", "app", "TEXT"),
]


SCHEMA_VERSION = 5


def connect(path: str | Path) -> sqlite3.Connection:
    """Открыть (и при необходимости создать) БД со схемой.

    WAL + большой busy_timeout: конкурентные читатели/писатель не ловят
    «database is locked». executescript(SCHEMA) выполняется только при
    создании/обновлении схемы (user_version), а не на каждом connect —
    иначе каждый запрос API брал бы write-lock.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.OperationalError:
        pass
    try:
        ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.OperationalError:
        ver = 0
    if ver < SCHEMA_VERSION:
        conn.executescript(SCHEMA)
        _migrate(conn)
        if ver < 3:
            _backfill_latest(conn)
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.commit()
    return conn


def _backfill_latest(conn: sqlite3.Connection) -> None:
    """Разовое заполнение latest_checks / latest_probes из истории (миграция на схему v3)."""
    try:
        conn.execute("""INSERT OR REPLACE INTO latest_checks(member, ts, ok, latency_ms)
            SELECT c.member, c.ts, c.ok, c.latency_ms FROM checks c
            JOIN (SELECT member, MAX(ts) AS mts FROM checks GROUP BY member) m
              ON c.member = m.member AND c.ts = m.mts""")
        conn.execute("""INSERT OR REPLACE INTO latest_probes(name, ts, kind, url, ok, ms, code, error)
            SELECT p.name, p.ts, p.kind, p.url, p.ok, p.ms, p.code, p.error FROM probes p
            JOIN (SELECT name, MAX(ts) AS mts FROM probes GROUP BY name) m
              ON p.name = m.name AND p.ts = m.mts""")
    except sqlite3.Error:
        pass


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, decl in MIGRATIONS:
        cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


# ===================== обслуживание истории =====================

#: таблицы истории с колонкой ts — их обрезаем при нехватке места (старые записи первыми)
HISTORY_TABLES = (
    "member_log_errors", "checks", "probes", "service_checks", "service_matrix",
    "site_hit_log", "champion_events", "rescan_events", "member_events",
    "scan_imports", "scan_nodes",
)


def db_files_bytes() -> int:
    """Суммарный размер файлов БД (history.db + -wal + -shm)."""
    total = 0
    p = config.db_path()
    for q in (p, Path(str(p) + "-wal"), Path(str(p) + "-shm")):
        try:
            total += q.stat().st_size
        except OSError:
            pass
    return total


def logs_bytes(directory: str | Path | None = None) -> int:
    """Суммарный размер *.log в каталоге состояния proxy-pool."""
    total = 0
    d = Path(directory) if directory is not None else config.POOL_STATE_DIR
    try:
        for q in d.glob("*.log"):
            try:
                total += q.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total


def storage_info() -> dict:
    """Размеры для настроек: история (БД) и логи."""
    return {"db_bytes": db_files_bytes(), "logs_bytes": logs_bytes()}


def prune_history(conn: sqlite3.Connection, max_bytes: int, keep_tail: int = 30) -> dict:
    """Обрезать самые старые записи истории, чтобы файл БД влез в max_bytes (0 — без лимита).

    Удаляем долю строк пропорционально по всем таблицам истории (ORDER BY ts ASC — старые
    первыми), затем VACUUM возвращает место ОС. Последние keep_tail строк каждой таблицы
    не трогаем, чтобы свежие данные остались.
    """
    before = db_files_bytes()
    res = {"before": before, "after": before, "deleted": 0, "vacuumed": False}
    if max_bytes <= 0 or before <= max_bytes:
        return res
    target = int(max_bytes * 0.90)
    for _ in range(3):
        cur = db_files_bytes()
        if cur <= max_bytes:
            break
        counts = []
        for tname in HISTORY_TABLES:
            try:
                n = conn.execute(f'SELECT COUNT(*) FROM "{tname}"').fetchone()[0]
            except sqlite3.Error:
                continue
            if n > 0:
                counts.append((tname, int(n)))
        total_rows = sum(n for _, n in counts)
        if not total_rows:
            break
        frac = min(0.95, max(0.02, (cur - target) / float(cur)))
        for tname, n in counts:
            del_n = min(int(n * frac), max(0, n - min(n, keep_tail)))
            if del_n <= 0:
                continue
            try:
                conn.execute(
                    f'DELETE FROM "{tname}" WHERE rowid IN '
                    f'(SELECT rowid FROM "{tname}" ORDER BY ts ASC LIMIT ?)', (del_n,))
            except sqlite3.Error:
                continue
            res["deleted"] += del_n
        conn.commit()
        try:
            conn.execute("VACUUM")
            res["vacuumed"] = True
        except sqlite3.Error:
            pass
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
    res["after"] = db_files_bytes()
    return res


def cap_log_files(directory: str | Path | None = None, max_mb: int = 0, keep_ratio: float = 0.8) -> int:
    """Ограничить размер *.log: при превышении оставить хвост (in-place, без переименования).

    Файл остаётся тем же inode: процесс, пишущий с O_APPEND (logging FileHandler и т.п.),
    продолжает дописывать новые записи в конец, старые «замещаются» новыми.
    Возвращает число подрезанных файлов.
    """
    if not max_mb or int(max_mb) <= 0:
        return 0
    d = Path(directory) if directory is not None else config.POOL_STATE_DIR
    limit = int(max_mb) * 1024 * 1024
    cut = 0
    try:
        files = list(d.glob("*.log"))
    except OSError:
        return 0
    for q in files:
        try:
            sz = q.stat().st_size
        except OSError:
            continue
        if sz <= limit:
            continue
        keep = max(1024, int(limit * keep_ratio))
        try:
            with open(q, "r+b") as f:
                f.seek(sz - keep)
                tail = f.read(keep)
                nl = tail.find(b"\n")
                if 0 <= nl < len(tail) - 1:
                    tail = tail[nl + 1:]
                f.seek(0)
                f.write(tail)
                f.truncate(len(tail))
            cut += 1
        except OSError:
            continue
    return cut
