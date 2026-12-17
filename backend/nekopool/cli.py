"""CLI: neko-pool app | status | collect-once."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import config, db
from .collector import Collector
from .probes import ProbeRunner


def _open():
    config.APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = db.connect(config.db_path())
    return conn


def cmd_collect_once() -> int:
    conn = _open()
    Collector(conn, config.POOL_STATE_DIR, config.POOL_DATA_DIR).poll_once()
    conn.close()
    return 0


def cmd_probes_once() -> int:
    conn = _open()
    runner = ProbeRunner(conn, config.probe_targets(),
                         interval=config.PROBE_INTERVAL, timeout=config.PROBE_TIMEOUT,
                         retention_days=config.CHECK_RETENTION_DAYS)
    for r in runner.run_once():
        mark = "✓" if r["ok"] else "✗"
        code = f" [{r['code']}]" if r["code"] else ""
        err = f" {r['error']}" if r["error"] else ""
        print(f"{mark} {r['name']}: {r['ms']:.0f} ms{code}{err}")
    conn.close()
    return 0


def cmd_status() -> int:
    conn = _open()
    Collector(conn, config.POOL_STATE_DIR, config.POOL_DATA_DIR).poll_once()
    now = time.time()
    day_ago = now - 86400

    champ = _read_json(config.POOL_STATE_DIR / "champion.json")
    services = _read_json(config.POOL_STATE_DIR / "services.json")

    print("=== NekoPool status ===")
    if champ:
        age = now - float(champ.get("ts") or 0)
        print(f"Чемпион: {champ.get('name')} (порт {champ.get('port')}, EMA {champ.get('ms')}ms, {age:.0f}с назад)")
    else:
        print("Чемпион: нет данных")

    # последний check по каждому member'у
    rows = conn.execute(
        """SELECT member, ok, latency_ms, ts FROM checks c1
           WHERE ts = (SELECT MAX(ts) FROM checks c2 WHERE c2.member = c1.member)""").fetchall()
    if rows:
        parts = []
        for r in sorted(rows, key=lambda r: r["member"]):
            mark = "✓" if r["ok"] else "✗"
            ms = f"{r['latency_ms']}ms" if r["latency_ms"] is not None else ""
            parts.append(f"{r['member']}: {mark}{ms}")
        print("Проверка: " + "  ".join(parts))

    # матрица сервисов
    if services and isinstance(services.get("members"), dict):
        ts = float(services.get("ts") or 0)
        print(f"Сервисы ({time.strftime('%H:%M:%S', time.localtime(ts))}):")
        for mname, svcs in services["members"].items():
            ok = sum(1 for v in svcs.values() if v.get("ok"))
            total = len(svcs)
            failed = [s for s, v in svcs.items() if not v.get("ok")]
            line = f"  {mname}: {ok}/{total}"
            if failed:
                line += f" (✗{','.join(failed)})"
            print(line)

    # счётчики за 24ч
    c = conn.execute("SELECT COUNT(*) FROM champion_events WHERE ts>?", (day_ago,)).fetchone()[0]
    r = conn.execute("SELECT COUNT(*) FROM rescan_events WHERE ts>?", (day_ago,)).fetchone()[0]
    e = conn.execute("SELECT COUNT(*) FROM rescan_events WHERE ts>? AND outcome LIKE 'exhausted%'",
                     (day_ago,)).fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
    s = conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0]
    print(f"За 24ч: смен чемпиона {c}, rescan {r} (исчерпано {e}); нод в БД: {n}, подписок: {s}")

    subs = conn.execute("SELECT name, source_kind, node_count FROM subscriptions ORDER BY name").fetchall()
    if subs:
        print("Подписки: " + ", ".join(f"{r['name']}({r['source_kind']}, {r['node_count']} нод)" for r in subs))

    # последние пробы LLM-эндпоинтов
    prows = conn.execute(
        """SELECT p.name, p.ok, p.ms, p.code, p.ts FROM probes p
           WHERE p.ts = (SELECT MAX(ts) FROM probes p2 WHERE p2.name = p.name)""").fetchall()
    if prows:
        parts = []
        for r in sorted(prows, key=lambda r: r["name"]):
            mark = "✓" if r["ok"] else "✗"
            age = now - float(r["ts"])
            ms = f"{r['ms']:.0f}ms" if r["ms"] is not None else ""
            parts.append(f"{r['name']}: {mark}{ms}({age:.0f}с)")
        print("LLM-пробы: " + "  ".join(parts))
    conn.close()
    return 0


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cmd_app() -> int:
    import threading
    import uvicorn

    from .api import create_app

    conn = _open()
    collector = Collector(conn, config.POOL_STATE_DIR, config.POOL_DATA_DIR,
                          poll_interval=config.POLL_INTERVAL)
    t = threading.Thread(target=collector.run_forever, daemon=True, name="collector")
    t.start()
    prober = ProbeRunner(conn, config.probe_targets(),
                         interval=config.PROBE_INTERVAL, timeout=config.PROBE_TIMEOUT,
                         retention_days=config.CHECK_RETENTION_DAYS)
    tp = threading.Thread(target=prober.run_forever, daemon=True, name="prober")
    tp.start()
    app = create_app()
    app.state.probe_runner = prober
    try:
        uvicorn.run(app, host="127.0.0.1", port=config.PORT, log_level="warning")
    finally:
        collector.stop()
        prober.stop()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="neko-pool",
                                 description="NekoPool — наблюдатель за VPN-пулом proxy-pool")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("app", help="запустить сервер мониторинга (по умолчанию :8790)")
    sub.add_parser("status", help="краткий статус в терминал")
    sub.add_parser("collect-once", help="один проход коллектора и выход")
    sub.add_parser("probes-once", help="один проход LLM-проб и выход")
    args = ap.parse_args(argv)
    if args.cmd == "app":
        return cmd_app()
    if args.cmd == "status":
        return cmd_status()
    if args.cmd == "collect-once":
        return cmd_collect_once()
    if args.cmd == "probes-once":
        return cmd_probes_once()
    return 2


if __name__ == "__main__":
    sys.exit(main())
