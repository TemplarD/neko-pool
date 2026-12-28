"""FastAPI: API поверх истории SQLite + управление пулом."""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from pathlib import Path

from fastapi import Body, FastAPI, Query
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, control, db, smart
from . import probes as probes_mod
from .control import ControlError


def _read_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _rows(sql: str, params=()) -> list[dict]:
    conn = db.connect(config.db_path())
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


_nodeinfo_cache: dict = {}


def _member_node_info(member: str, tag: str) -> Optional[dict]:
    """Параметры ноды (server/port/type/country) из конфига member'а по тегу.

    Таблица nodes дедуплицирует ноды по hash (общий тег для разных подписок может
    перезаписываться), поэтому для «текущей ноды» читаем конфиг файлом (кэш по mtime).
    """
    from .nodesync import country_from_tag
    p = config.POOL_DATA_DIR / "members" / f"{member}.json"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return None
    c = _nodeinfo_cache.get(member)
    if not c or c[0] != mtime:
        idx: dict = {}
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        for ob in cfg.get("outbounds") or []:
            if isinstance(ob, dict) and ob.get("tag") and ob.get("server") is not None:
                idx[ob["tag"]] = {"server": ob.get("server"), "port": ob.get("server_port"),
                                  "type": ob.get("type"),
                                  "country": country_from_tag(ob.get("tag") or "")}
        _nodeinfo_cache[member] = (mtime, idx)
        c = _nodeinfo_cache[member]
    return c[1].get(tag)


def create_app() -> FastAPI:
    app = FastAPI(title="NekoPool", docs_url="/api/docs", openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def _write_guard(request, call_next):
        """Запись в API — только с заголовком X-NekoPool-Client: 1 (CSRF-защита локального API)."""
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
            if request.headers.get("x-nekopool-client") != "1":
                return JSONResponse({"detail": "нужен заголовок X-NekoPool-Client: 1"}, status_code=403)
        return await call_next(request)

    def _control(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ControlError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    @app.get("/api/control/state")
    def control_state():
        snap = control.snapshot()
        sup = getattr(app.state, "supervisor", None)
        snap["service"]["mode"] = "supervisor" if sup is not None else "systemd"
        if sup is not None:
            snap["supervisor"] = dict(getattr(sup, "state", {}), alive=sup.is_alive())
            if sup.is_alive():
                snap["service"]["state"] = "active"
            snap["pool_applied"] = None
        else:
            snap["pool_applied"] = control.pool_applied()
        return snap

    @app.put("/api/control/settings")
    def control_settings(payload: dict = Body(...)):
        return _control(control.save_settings, payload)

    @app.post("/api/control/subscriptions")
    def control_add_subscription(payload: dict = Body(...)):
        src = str(payload.get("source") or "")
        bulk = payload.get("sources") if payload.get("sources") is not None else ("\n" in src.strip() or None)
        if bulk:
            return _control(control.add_subscriptions,
                            payload.get("sources") if payload.get("sources") is not None else src)
        return _control(control.add_subscription, payload.get("name", ""), src)

    @app.delete("/api/control/subscriptions/{name}")
    def control_del_subscription(name: str):
        return _control(control.remove_subscription, name)

    @app.post("/api/control/subscriptions/{name}/enabled")
    def control_sub_enabled(name: str, payload: dict = Body(...)):
        return _control(control.set_member_enabled, name, bool(payload.get("enabled", True)))

    @app.post("/api/control/active-count")
    def control_active_count(payload: dict = Body(...)):
        return _control(control.set_active_count, payload.get("n", 0))

    @app.post("/api/control/front-port")
    def control_front_port(payload: dict = Body(...)):
        return _control(control.set_front_port, payload.get("port", 0))

    @app.post("/api/control/pool-option")
    def control_pool_option(payload: dict = Body(...)):
        return _control(control.set_pool_option, payload.get("key", ""), payload.get("value"))

    @app.post("/api/control/service")
    def control_service(payload: dict = Body(...)):
        action = payload.get("action", "")
        if getattr(app.state, "supervisor", None) is not None or os.name == "nt":
            return _safe(_supervisor_action, action)
        return _control(control.pool_service, action)

    @app.get("/api/control/pool-unit")
    def control_pool_unit_info():
        return _safe(control.pool_unit_info)

    @app.post("/api/control/pool-unit")
    def control_pool_unit(payload: dict = Body(...)):
        return _control(control.pool_unit, payload.get("action", ""))

    def _supervisor_action(action: str):
        """Управление встроенным супервизором (Windows / NEKOPOOL_SUPERVISOR=1)."""
        from .pool_supervisor import PoolSupervisor
        sup = getattr(app.state, "supervisor", None)
        if action == "status":
            alive = bool(sup is not None and sup.is_alive())
            return {"ok": True, "action": "status", "state": "active" if alive else "inactive",
                    "supervisor": True}
        if action == "stop":
            if sup is not None:
                sup.stop()
            app.state.supervisor = None
            return {"ok": True, "action": "stop", "state": "inactive", "supervisor": True}
        if action in ("start", "restart"):
            if sup is not None:
                sup.stop()
            sup = PoolSupervisor()
            sup.start()
            app.state.supervisor = sup
            return {"ok": True, "action": action, "state": "active", "supervisor": True}
        raise ControlError("action: start | stop | restart | status")

    @app.get("/api/control/hiddify")
    def control_hiddify():
        return {"detected": control.detect_hiddify(), "run": control.hiddify_path_for_run(),
                "configured": control.settings().get("hiddify_bin") or ""}

    # ---------- умный выбор: сервис/сайт → лучшая нода ----------

    def _safe(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ControlError, smart.SmartError, ValueError) as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    def _smart_db():
        return db.connect(config.db_path())

    def _smart_service():
        return getattr(app.state, "smart_service", None)

    def _member_health() -> dict:
        day_ago = time.time() - 86400
        rows = _rows("SELECT member, ok FROM latest_checks WHERE ts >= ?", (day_ago,))
        return {r["member"]: int(r.get("ok") or 0) for r in rows}

    def _traffic_snapshot() -> dict:
        """Трафик через smart-фронт за последние 20 с: по member'ам и хостам."""
        svc = _smart_service()
        front = getattr(svc, "front", None) if svc is not None else None
        if front is None:
            return {}
        now = time.time()
        ports: dict = {}
        for s in control.list_subscriptions():
            try:
                ports[int(s.get("mixed_port") or 0)] = s.get("name")
            except (TypeError, ValueError):
                pass
        members: dict = {}
        hosts: dict = {}
        for ev in list(front.recent):
            try:
                ts, host, port, kind, nbytes = ev[0], ev[1], ev[2], ev[3], ev[4]
            except (IndexError, TypeError):
                continue
            if now - float(ts or 0) > 20.0:
                continue
            m = ports.get(port) if isinstance(port, int) else None
            if m is None:
                m = "direct" if kind == "direct" else (kind or "?")
            e = members.setdefault(m, {"conns": 0, "bytes": 0})
            e["conns"] += 1
            e["bytes"] += int(nbytes or 0)
            he = hosts.setdefault(str(host), {"conns": 0, "bytes": 0, "apps": set()})
            he["conns"] += 1
            he["bytes"] += int(nbytes or 0)
            try:
                if len(ev) > 5 and ev[5]:
                    he["apps"].add(str(ev[5]))
            except (IndexError, TypeError):
                pass
        host_list = []
        for h, v in hosts.items():
            host_list.append({"host": h, "conns": v["conns"], "bytes": v["bytes"],
                              "apps": sorted(v.get("apps") or [])})
        return {
            "active": int(front.stats.get("active") or 0),
            "window_s": 20,
            "members": members,
            "hosts": sorted(host_list, key=lambda x: x["bytes"], reverse=True)[:12],
        }

    def _traffic_period(conn) -> dict:
        """Объём трафика за период (дней из настроек) — для подписи у анимации."""
        try:
            days = int(control.settings().get("traffic_period_days") or 7)
        except Exception:
            days = 7
        return {"days": days, "bytes": smart.traffic_for_days(conn, days)}

    @app.get("/api/smart")
    def smart_state(sites_period: str = "all", from_ts: Optional[float] = None, to_ts: Optional[float] = None):
        conn = _smart_db()
        try:
            smart.ensure_targets(conn)
            svc = _smart_service()
            since, until = smart.period_bounds(sites_period, from_ts=from_ts, to_ts=to_ts)
            return {
                "service": svc.status() if svc else {},
                "targets": smart.list_targets(conn),
                "sites": smart.frequent_sites(conn, limit=30, min_hits=1, since=since, until=until),
                "sites_period": sites_period,
                "traffic_period": _traffic_period(conn),
                "threshold": control.settings().get("auto_site_threshold"),
                "routes": [{"suffix": s, "port": p, "target": t} for s, p, t in smart.routes(conn)],
                "health": _member_health(),
                "traffic": _traffic_snapshot(),
                "bypass": control.settings().get("smart_bypass") or "",
            }
        finally:
            conn.close()

    @app.post("/api/smart/enabled")
    def smart_enabled(payload: dict = Body(...)):
        def do():
            val = control.save_settings({"smart_enabled": bool(payload.get("enabled"))})
            svc = _smart_service()
            if svc:
                svc.sync_front()
            return {"ok": True, "enabled": val["smart_enabled"],
                    "service": svc.status() if svc else {}}
        return _safe(do)

    @app.post("/api/smart/targets")
    def smart_add_target(payload: dict = Body(...)):
        def do():
            conn = _smart_db()
            try:
                return smart.add_target(conn, payload.get("name", ""), payload.get("url", ""),
                                        payload.get("hosts"))
            finally:
                conn.close()
        return _safe(do)

    @app.delete("/api/smart/targets/{name}")
    def smart_del_target(name: str):
        def do():
            conn = _smart_db()
            try:
                return smart.remove_target(conn, name)
            finally:
                conn.close()
        return _safe(do)

    @app.post("/api/smart/targets/{name}/enabled")
    def smart_target_enabled(name: str, payload: dict = Body(...)):
        def do():
            conn = _smart_db()
            try:
                return smart.set_target_enabled(conn, name, bool(payload.get("enabled", True)))
            finally:
                conn.close()
        return _safe(do)

    @app.post("/api/smart/pick")
    def smart_pick(payload: dict = Body(...)):
        def do():
            conn = _smart_db()
            try:
                target = payload.get("target") or ""
                p = smart.pick_best(conn, target)
                if payload.get("apply") and p.get("best"):
                    a = smart.auto_assign(conn, target, p)
                    p["assigned"] = a
                    svc = _smart_service()
                    if svc and svc.front is not None:
                        svc.front._routes_cache = (0.0, [])
                return p
            finally:
                conn.close()
        return _safe(do)

    @app.post("/api/smart/assign")
    def smart_assign(payload: dict = Body(...)):
        def do():
            conn = _smart_db()
            try:
                return smart.assign(conn, payload.get("target", ""), payload.get("member", ""),
                                    payload.get("node", ""), payload.get("ms"))
            finally:
                conn.close()
        return _safe(do)

    @app.post("/api/smart/assign/clear")
    def smart_assign_clear(payload: dict = Body(...)):
        conn = _smart_db()
        try:
            return smart.clear_assignment(conn, payload.get("target", ""))
        finally:
            conn.close()

    @app.get("/api/smart/sites")
    def smart_sites(limit: int = 50, min_hits: int = 1, period: str = "all",
                    from_ts: Optional[float] = None, to_ts: Optional[float] = None):
        conn = _smart_db()
        try:
            since, until = smart.period_bounds(period, from_ts=from_ts, to_ts=to_ts)
            return {"sites": smart.frequent_sites(conn, limit=limit, min_hits=min_hits,
                                                  since=since, until=until),
                    "period": period, "since": since, "until": until,
                    "threshold": control.settings().get("auto_site_threshold")}
        finally:
            conn.close()

    @app.post("/api/smart/reset-sites")
    def smart_reset_sites():
        conn = _smart_db()
        try:
            smart.reset_site_hits(conn)
            svc = _smart_service()
            if svc:
                svc.hits._counts = {}
            return {"ok": True}
        finally:
            conn.close()

    @app.get("/api/status")
    def status():
        now = time.time()
        day_ago = now - 86400
        champ = _read_json(config.POOL_STATE_DIR / "champion.json")
        services = _read_json(config.POOL_STATE_DIR / "services.json")
        latest = _rows("SELECT member, ok, latency_ms, ts FROM latest_checks WHERE ts >= ?", (day_ago,))
        counts = {
            "champion_switches_24h": _rows("SELECT COUNT(*) n FROM champion_events WHERE ts>?", (day_ago,))[0]["n"],
            "rescans_24h": _rows("SELECT COUNT(*) n FROM rescan_events WHERE ts>?", (day_ago,))[0]["n"],
            "exhausted_24h": _rows("SELECT COUNT(*) n FROM rescan_events WHERE ts>? AND outcome LIKE 'exhausted%'", (day_ago,))[0]["n"],
            "nodes_total": _rows("SELECT COUNT(*) n FROM nodes")[0]["n"],
            "subscriptions": _rows("SELECT COUNT(*) n FROM subscriptions")[0]["n"],
        }
        return {
            "now": now,
            "champion": champ,
            "members": sorted(latest, key=lambda r: r["member"]),
            "services": (services or {}).get("members"),
            "counts": counts,
        }

    _cn_cache = {"ts": 0.0, "data": {}}

    @app.get("/api/current-nodes")
    def current_nodes():
        """Текущая нода каждого member'а (Clash API `now`) + её параметры из БД."""
        now = time.time()
        if _cn_cache["data"] and now - _cn_cache["ts"] < 3.0:
            return _cn_cache["data"]
        subs = control.list_subscriptions()

        def probe(s):
            name = s.get("name")
            info = {"member": name, "enabled": bool(s.get("enabled")), "node": None,
                    "server": None, "port": None, "country": None, "type": None}
            cp = s.get("clash_port")
            if cp:
                try:
                    _nodes, cur = smart.clash_nodes(int(cp), timeout=1.5)
                    info["node"] = cur
                except Exception:
                    pass
            if info["node"]:
                ni = _member_node_info(name, info["node"])
                if ni:
                    info.update(server=ni.get("server"), port=ni.get("port"),
                                country=ni.get("country"), type=ni.get("type"))
            return info

        out = {}
        if subs:
            with ThreadPoolExecutor(max_workers=min(8, max(1, len(subs)))) as ex:
                for info in ex.map(probe, subs):
                    out[info["member"]] = info
        _cn_cache["ts"], _cn_cache["data"] = now, out
        return out

    @app.get("/api/checks")
    def checks(member: Optional[str] = None, hours: float = 24, limit: int = 5000):
        since = time.time() - hours * 3600
        if member:
            rows = _rows("SELECT ts, ok, latency_ms FROM checks WHERE member=? AND ts>=? ORDER BY ts DESC LIMIT ?",
                         (member, since, limit))
            return {"member": member, "points": [[r["ts"], r["ok"], r["latency_ms"]] for r in rows]}
        rows = _rows("SELECT member, ts, ok, latency_ms FROM checks WHERE ts>=? ORDER BY ts ASC LIMIT ?",
                     (since, limit))
        series: dict[str, list] = {}
        for r in rows:
            series.setdefault(r["member"], []).append([r["ts"], r["ok"], r["latency_ms"]])
        return {"series": series}

    @app.get("/api/champion-history")
    def champion_history(hours: float = 24):
        since = time.time() - hours * 3600
        return _rows("SELECT ts, member, port, ema_ms FROM champion_events WHERE ts>=? ORDER BY ts ASC LIMIT 5000", (since,))

    @app.get("/api/rescans")
    def rescans(hours: float = 24, member: Optional[str] = None):
        since = time.time() - hours * 3600
        if member:
            return _rows("SELECT * FROM rescan_events WHERE ts>=? AND member=? ORDER BY ts DESC LIMIT 2000", (since, member))
        return _rows("SELECT * FROM rescan_events WHERE ts>=? ORDER BY ts DESC LIMIT 2000", (since,))

    @app.get("/api/timeline")
    def timeline(limit: int = 300, hours: float = 24, kind: Optional[str] = None, member: Optional[str] = None):
        since = time.time() - hours * 3600
        queries = [
            ("champion", "SELECT ts, member, 'champion' AS kind, member || ' → чемпион (порт ' || COALESCE(port, '?') || ', EMA ' || COALESCE(ema_ms, '?') || 'ms)' AS text FROM champion_events"),
            ("rescan", "SELECT ts, member, 'rescan' AS kind, member || ': ' || outcome || COALESCE(' ' || nodes_passed || '/' || nodes_total || ' нод за ' || duration_s || 'с', '') AS text FROM rescan_events"),
            ("services", "SELECT ts, member, 'services' AS kind, member || ': ' || COALESCE(ok_n, '?') || '/' || COALESCE(total_n, '?') || COALESCE(' (✗' || failed || ')', '') AS text FROM service_matrix"),
            ("member", "SELECT ts, COALESCE(member, '') AS member, 'member' AS kind, COALESCE(member, '') || ': ' || kind || COALESCE(' ' || details, '') AS text FROM member_events"),
        ]
        events: list[dict] = []
        for name, sel in queries:
            if kind and kind != name:
                continue
            cond = ["ts >= ?"]
            params: list = [since]
            if member:
                cond.append("member = ?")
                params.append(member)
            params.append(limit)
            events.extend(_rows(f"{sel} WHERE {' AND '.join(cond)} ORDER BY ts DESC LIMIT ?", params))
        events.sort(key=lambda e: e["ts"], reverse=True)
        return events[:limit]

    @app.get("/api/subscriptions")
    def subscriptions():
        return _rows("SELECT * FROM subscriptions ORDER BY name")

    @app.get("/api/nodes")
    def nodes(sub: Optional[str] = None, country: Optional[str] = None, q: Optional[str] = None,
              limit: int = 200, offset: int = 0):
        where, params = [], []
        if sub:
            where.append("sub=?"); params.append(sub)
        if country:
            where.append("country=?"); params.append(country)
        if q:
            where.append("(tag LIKE ? OR server LIKE ?)"); params.extend([f"%{q}%", f"%{q}%"])
        w = ("WHERE " + " AND ".join(where)) if where else ""
        rows = _rows(f"SELECT node_hash, sub, tag, type, server, server_port, country, first_seen, last_seen FROM nodes {w} ORDER BY last_seen DESC LIMIT ? OFFSET ?",
                     (*params, limit, offset))
        total = _rows(f"SELECT COUNT(*) n FROM nodes {w}", tuple(params))[0]["n"]
        return {"total": total, "nodes": rows}

    @app.get("/api/nodes-stats")
    def nodes_stats():
        by_country = _rows("SELECT COALESCE(country,'?') country, COUNT(*) n FROM nodes GROUP BY country ORDER BY n DESC LIMIT 30")
        by_type = _rows("SELECT type, COUNT(*) n FROM nodes GROUP BY type ORDER BY n DESC LIMIT 30")
        by_sub = _rows("SELECT sub, COUNT(*) n FROM nodes GROUP BY sub ORDER BY sub")
        return {"by_country": by_country, "by_type": by_type, "by_sub": by_sub}

    @app.get("/api/service-matrix")
    def service_matrix(hours: float = 24):
        since = time.time() - hours * 3600
        return _rows("SELECT ts, member, ok_n, total_n, failed FROM service_matrix WHERE ts>=? ORDER BY ts ASC LIMIT 5000", (since,))

    @app.get("/api/scan-coverage")
    def scan_coverage():
        return _rows(
            """SELECT sub AS member, service, COUNT(*) AS total,
                       SUM(CASE WHEN ms IS NOT NULL THEN 1 ELSE 0 END) AS ok_n,
                       AVG(ms) AS avg_ms
               FROM scan_nodes GROUP BY sub, service ORDER BY sub, service""")

    @app.get("/api/node-scan")
    def node_scan(q: str = "", limit: int = 100):
        return _rows(
            "SELECT sub, node_key, service, ms, ts FROM scan_nodes WHERE node_key LIKE ? ORDER BY sub, node_key, service LIMIT ?",
            (f"%{q}%", limit))

    @app.get("/api/member-errors")
    def member_errors(member: Optional[str] = None, hours: float = 24, limit: int = 500):
        since = time.time() - hours * 3600
        if member:
            return _rows("SELECT ts, member, level, tag, message FROM member_log_errors WHERE member=? AND ts>=? ORDER BY ts DESC LIMIT ?",
                         (member, since, limit))
        return _rows("SELECT ts, member, level, tag, message FROM member_log_errors WHERE ts>=? ORDER BY ts DESC LIMIT ?", (since, limit))

    @app.get("/api/probes")
    def probes(hours: float = 24):
        """Последний результат по каждой цели + серия точек для спарклайна."""
        since = time.time() - hours * 3600
        latest = _rows("SELECT ts, name, kind, url, ok, ms, code, error FROM latest_probes")
        hist = _rows("SELECT name, ts, ok, ms FROM probes WHERE ts>=? ORDER BY ts ASC LIMIT 20000", (since,))
        series: dict[str, list] = {}
        for r in hist:
            series.setdefault(r["name"], []).append([r["ts"], r["ok"], r["ms"]])
        # прореживаем серии для спарклайнов (≤240 точек на цель): ответ ~в 10 раз легче,
        # при 1000 целях / больших историях не тормозит сериализацию JSON
        for nm_, pts_ in list(series.items()):
            if len(pts_) > 240:
                step_ = len(pts_) / 240.0
                series[nm_] = [pts_[int(i * step_)] for i in range(239)] + [pts_[-1]]
        return {"targets": latest, "series": series, "configured": _probe_targets()}

    @app.post("/api/probes/run")
    def probes_run():
        """Мгновенный цикл проб (кнопка в UI)."""
        runner = getattr(app.state, "probe_runner", None)
        if runner is None:
            return {"ok": False, "error": "пробер не запущен"}
        results = runner.run_once()
        return {"ok": True, "probed": len(results)}

    def _probe_targets() -> list[dict]:
        runner = getattr(app.state, "probe_runner", None)
        t = getattr(runner, "targets", None) if runner is not None else None
        if t is not None:
            return [dict(x) for x in t]
        return list(config.probe_targets())

    def _set_probe_targets(targets: list[dict]) -> None:
        probes_mod.save_targets_file(config.probes_file(), targets)
        runner = getattr(app.state, "probe_runner", None)
        if runner is not None:
            runner.targets = [dict(x) for x in targets]

    @app.get("/api/probes/targets")
    def probes_targets():
        return {"targets": _probe_targets(), "file": str(config.probes_file())}

    @app.post("/api/probes/targets")
    def probes_targets_add(payload: dict = Body(...)):
        def do():
            t = probes_mod.normalize_target(payload.get("name", ""), payload.get("url", ""),
                                        payload.get("kind", ""))
            cur = _probe_targets()
            if any(x.get("name") == t["name"] for x in cur):
                raise ControlError(f"цель «{t['name']}» уже есть")
            cur.append(t)
            _set_probe_targets(cur)
            return {"ok": True, "targets": cur}
        return _safe(do)

    @app.put("/api/probes/targets")
    def probes_targets_put(payload: dict = Body(...)):
        def do():
            items = payload.get("targets")
            if not isinstance(items, list):
                raise ControlError("нужен список targets")
            out, seen = [], set()
            for it in items:
                if not isinstance(it, dict):
                    continue
                t = probes_mod.normalize_target(it.get("name", ""), it.get("url", ""), it.get("kind", ""))
                if t["name"] in seen:
                    continue
                seen.add(t["name"])
                out.append(t)
            _set_probe_targets(out)
            return {"ok": True, "targets": out}
        return _safe(do)

    @app.delete("/api/probes/targets/{name}")
    def probes_targets_del(name: str):
        def do():
            cur = _probe_targets()
            new = [x for x in cur if x.get("name") != name]
            if len(new) == len(cur):
                raise ControlError("цель не найдена")
            _set_probe_targets(new)
            return {"ok": True, "targets": new}
        return _safe(do)

    @app.post("/api/probes/targets/reset")
    def probes_targets_reset():
        def do():
            seed = [dict(t) for t in probes_mod.DEFAULT_TARGETS]
            _set_probe_targets(seed)
            return {"ok": True, "targets": seed}
        return _safe(do)

    @app.post("/api/probes/detect-local")
    def probes_detect_local(add: bool = False):
        def do():
            found = probes_mod.detect_local()
            added = 0
            if add and found:
                cur = _probe_targets()
                have_u = {x.get("url") for x in cur}
                have_n = {x.get("name") for x in cur}
                for f in found:
                    if f["url"] in have_u or f["name"] in have_n:
                        continue
                    cur.append(f)
                    have_u.add(f["url"]); have_n.add(f["name"])
                    added += 1
                if added:
                    _set_probe_targets(cur)
            return {"ok": True, "found": found, "added": added, "targets": _probe_targets()}
        return _safe(do)

    @app.get("/api/help")
    def api_help(lang: str = "ru"):
        """О программе для вкладки «Помощь»: версия, справка и лог изменений (текстом)."""
        from . import __version__

        def _read(name: str) -> str:
            fp = config.docs_file(name)
            if fp is None:
                return ""
            try:
                return fp.read_text(encoding="utf-8")
            except OSError:
                return ""

        help_name = "HELP.en.md" if (lang or "").lower().startswith("en") else "HELP.md"
        return {"version": __version__, "help": _read(help_name), "changelog": _read("CHANGELOG.md"),
                "repo": "https://github.com/TemplarD/neko-pool"}

    @app.get("/api/params")
    def params():
        sources = _read_json(config.POOL_DATA_DIR / "sources.json") or {}
        members = []
        mdir = config.POOL_DATA_DIR / "members"
        if mdir.is_dir():
            for p in sorted(mdir.glob("*.json")):
                st = p.stat()
                members.append({"name": p.stem, "size": st.st_size, "mtime": st.st_mtime})
        pool_json = _read_json(config.POOL_DATA_DIR / "pool.json")
        return {
            "sources": sources,
            "members": members,
            "pool_json": pool_json,
            "app": {"port": config.PORT, "retention_days": config.CHECK_RETENTION_DAYS,
                    "db": str(config.db_path()), "poll_interval": config.POLL_INTERVAL},
        }

    app.mount("/", StaticFiles(directory=str(config.WEB_DIR), html=True), name="web")
    return app
