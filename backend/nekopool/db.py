"""SQLite: схема и подключение (WAL, busy_timeout)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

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
  hits INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_site_hit_log_ts ON site_hit_log(ts);
CREATE TABLE IF NOT EXISTS member_nodes(
  member TEXT NOT NULL,
  node TEXT NOT NULL,
  delay_ms INTEGER,
  ts REAL,
  PRIMARY KEY(member, node)
);
"""


MIGRATIONS = [
    # (таблица, колонка, объявление) — для уже созданных БД
    ("scan_imports", "member", "TEXT"),
    ("scan_nodes", "sub", "TEXT"),
    ("scan_nodes", "ts", "REAL"),
]


SCHEMA_VERSION = 2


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
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.commit()
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, decl in MIGRATIONS:
        cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
