"""CLI: neko-pool app | status | collect-once | probes-once | sub | set | pool | hiddify | tray."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import config, control, db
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
    prober = ProbeRunner(_open(), config.probe_targets(),
                         interval=config.PROBE_INTERVAL, timeout=config.PROBE_TIMEOUT,
                         retention_days=config.CHECK_RETENTION_DAYS)
    tp = threading.Thread(target=prober.run_forever, daemon=True, name="prober")
    tp.start()
    app = create_app()
    app.state.probe_runner = prober
    from .smart_front import SmartService
    smart_service = SmartService(_open())
    smart_service.start()
    app.state.smart_service = smart_service
    supervisor = None
    if (os.name == "nt" or os.environ.get("NEKOPOOL_SUPERVISOR") == "1"
            or control.settings().get("supervisor_enabled")):
        from .pool_supervisor import PoolSupervisor
        supervisor = PoolSupervisor()
        supervisor.start()
        app.state.supervisor = supervisor
        if os.name != "nt" and control.pool_service_state() == "active":
            print("[neko-pool] ⚠ встроенный супервизор включён, но proxy-pool.service ещё активен — "
                  "остановите его: systemctl --user disable --now proxy-pool", file=sys.stderr)
    try:
        uvicorn.run(app, host="127.0.0.1", port=config.PORT, log_level="warning")
    finally:
        collector.stop()
        prober.stop()
        smart_service.stop()
        if supervisor is not None:
            supervisor.stop()
    return 0


def cmd_sub(args) -> int:
    try:
        if args.action == "ls":
            for s in control.list_subscriptions():
                mark = "✓" if s["enabled"] else "·"
                print(f"{mark} {s['name']:<8} нод {s['nodes']:>5}  mixed:{s['mixed_port']}  "
                      f"clash:{s['clash_port']}  {s['source']}")
            act = sum(1 for s in control.list_subscriptions() if s["enabled"])
            print(f"активных: {act}/{len(control.list_subscriptions())}")
        elif args.action == "add":
            if not args.name and not args.source:
                # список из stdin (по строке): neko-pool sub add < list.txt
                res = control.add_subscriptions(sys.stdin.read())
                for a in res["added"]:
                    print(f"✓ {a['name']}: {a['nodes']} нод (mixed:{a['mixed_port']}, clash:{a['clash_port']})")
                for e in res["errors"]:
                    print(f"✗ {e['source']}: {e['error']}", file=sys.stderr)
                print("  изменения вступят после: neko-pool pool restart (или кнопка «Применить»)")
                return 0 if not res["errors"] else 1
            if args.source:
                name, src = args.name, args.source
            else:  # один аргумент — это источник, имя авто
                name, src = "", args.name
            r = control.add_subscription(name, src)
            print(f"✓ добавлена '{r['name']}': {r['nodes']} нод, mixed:{r['mixed_port']}, clash:{r['clash_port']}")
            print("  изменения вступят после: neko-pool pool restart (или кнопка «Применить»)")
        elif args.action == "rm":
            control.remove_subscription(args.name)
            print(f"✓ удалена '{args.name}' (примените: neko-pool pool restart)")
    except control.ControlError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_set(args) -> int:
    updates = {}
    for kv in args.pairs:
        if "=" not in kv:
            print(f"ошибка: '{kv}' — нужен формат key=value", file=sys.stderr)
            return 1
        k, v = kv.split("=", 1)
        updates[k.strip()] = v
    try:
        cur = control.save_settings(updates)
    except control.ControlError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(json.dumps({k: cur[k] for k in updates}, ensure_ascii=False, indent=2))
    return 0


def cmd_pool(args) -> int:
    try:
        if args.action == "state":
            print(control.pool_service_state())
        elif args.action == "apply":
            r = control.pool_service("restart")
            print(("✓ применено" if r["ok"] else "✗ ошибка") + f" — {r['state']} {r['message']}")
            return 0 if r["ok"] else 1
        else:
            r = control.pool_service(args.action)
            print(("✓" if r["ok"] else "✗") + f" {r['action']}: {r['state']} {r['message']}")
            return 0 if r["ok"] else 1
    except control.ControlError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_hiddify() -> int:
    d = control.detect_hiddify()
    run = control.hiddify_path_for_run()
    print(f"обнаружен: {d or '—'}")
    print(f"используется: {run}")
    return 0


def cmd_smart(args) -> int:
    from . import smart as smart_mod
    conn = _open()
    try:
        if args.action in ("enable", "disable"):
            control.save_settings({"smart_enabled": args.action == "enable"})
            print(f"умный выбор: {args.action}d (фронт поднимется в течение ~5с)")
        elif args.action == "sites":
            for s in smart_mod.frequent_sites(conn, limit=50):
                print(f"{s['hits']:>6}  {s['host']}")
        elif args.action == "targets":
            smart_mod.ensure_targets(conn)
            for t in smart_mod.list_targets(conn):
                a = t.get("assign_member")
                line = f"{'✓' if t['enabled'] else '·'} {t['name']:<12} {t['url']}"
                if a:
                    line += f"  → {a}:{t['assign_node']} ({t.get('assign_ms')}ms)"
                print(line)
        elif args.action == "pick":
            if not args.name:
                print("нужно имя цели: neko-pool smart pick youtube [--apply]", file=sys.stderr)
                return 2
            p = smart_mod.pick_best(conn, args.name)
            for e in p["per_member"]:
                if e.get("node"):
                    print(f"  {e['member']:<6} {e['node']}  {e['ms']}ms  (проверено {e['checked']}, живых {e['live']})")
                else:
                    print(f"  {e['member']:<6} — нет живых (проверено {e['checked']})")
            b = p.get("best")
            print(f"лучшая: {b['member']}:{b['node']} ({b['ms']}ms)" if b else "лучшая: не найдена")
            if args.apply and b:
                a = smart_mod.auto_assign(conn, args.name, p)
                print(f"назначено: {a['target']} → {a['member']}:{a['node']} ({a['ms']}ms)")
        elif args.action == "assign":
            if not (args.name and args.member and args.node):
                print("формат: neko-pool smart assign TARGET MEMBER NODE", file=sys.stderr)
                return 2
            r = smart_mod.assign(conn, args.name, args.member, args.node)
            print(f"✓ {r['target']} → {r['member']}:{r['node']}")
    except (control.ControlError, smart_mod.SmartError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


def cmd_tray() -> int:
    if os.name == "nt":
        from .tray_win import run_tray_win
        return run_tray_win()
    try:
        import gi  # noqa: F401
    except ImportError:
        # в venv нет PyGObject — запускаем системным python3, где есть GTK
        import subprocess
        env = dict(os.environ)
        backend = str(Path(__file__).resolve().parents[1])
        env["PYTHONPATH"] = backend + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
        code = "from nekopool.cli import main; import sys; sys.exit(main(['tray']))"
        return subprocess.call([py, "-c", code], env=env)
    from .tray import run_tray
    return run_tray()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="neko-pool",
                                 description="NekoPool — наблюдатель и пульт управления VPN-пулом")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("app", help="запустить сервер мониторинга (по умолчанию :8790)")
    sub.add_parser("status", help="краткий статус в терминал")
    sub.add_parser("collect-once", help="один проход коллектора и выход")
    sub.add_parser("probes-once", help="один проход LLM-проб и выход")
    sub.add_parser("tray", help="икона в трее + окно настроек (GTK3)")

    sp = sub.add_parser("sub", help="подписки: ls | add | rm")
    sp.add_argument("action", choices=["ls", "add", "rm"])
    sp.add_argument("name", nargs="?")
    sp.add_argument("source", nargs="?", help="путь к JSON-подписке или URL")

    st = sub.add_parser("set", help="настройки: key=value ...")
    st.add_argument("pairs", nargs="+")

    pp = sub.add_parser("pool", help="сервис proxy-pool: state | start | stop | restart | apply")
    pp.add_argument("action", choices=["state", "start", "stop", "restart", "apply"], nargs="?",
                    default="state")

    sub.add_parser("hiddify", help="показать найденный HiddifyCli")

    sm = sub.add_parser("smart", help="умный выбор: targets | pick | assign | enable | disable | sites")
    sm.add_argument("action", choices=["targets", "pick", "assign", "enable", "disable", "sites"])
    sm.add_argument("name", nargs="?")
    sm.add_argument("member", nargs="?")
    sm.add_argument("node", nargs="?")
    sm.add_argument("--apply", action="store_true", help="сразу назначить лучшую ноду")

    args = ap.parse_args(argv)
    if args.cmd == "app":
        return cmd_app()
    if args.cmd == "status":
        return cmd_status()
    if args.cmd == "collect-once":
        return cmd_collect_once()
    if args.cmd == "probes-once":
        return cmd_probes_once()
    if args.cmd == "tray":
        return cmd_tray()
    if args.cmd == "sub":
        return cmd_sub(args)
    if args.cmd == "set":
        return cmd_set(args)
    if args.cmd == "pool":
        return cmd_pool(args)
    if args.cmd == "hiddify":
        return cmd_hiddify()
    if args.cmd == "smart":
        return cmd_smart(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
