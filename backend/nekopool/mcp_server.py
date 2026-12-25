"""NekoPool MCP server (stdio, stdlib only).

Управление VPN-пулом для агентов: подписки, порты, число активных подписок,
умный выбор (сервис/сайт → лучшая нода), настройки, сервис proxy-pool
(start/stop/restart), пробы, лог менеджера.
Все операции — через локальный HTTP API neko-pool (127.0.0.1:8790).

Подключение в Hermes (~/.hermes/profiles/<profile>/config.yaml):
  mcp_servers:
    neko-pool:
      command: /path/to/neko-pool/.venv/bin/neko-pool-mcp
      enabled: true
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from . import config
from .client import ApiError, default_client


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


# ---------------- инструменты ----------------

def t_help(_args):
    return (
        "NekoPool MCP — управление VPN-пулом:\n"
        "  pool_status — чемпион, members, активные подписки, умный выбор\n"
        "  pool_control_state — полный срез (pool.json, настройки, подписки, сервис)\n"
        "  pool_settings — получить/изменить настройки приложения (hiddify_bin, smart_*, language, …)\n"
        "  pool_subscriptions — список/добавить (файл или URL)/удалить/вкл-выкл подписку\n"
        "  pool_active_count — сколько подписок активно (n)\n"
        "  pool_front_port — порт выхода (front_port)\n"
        "  pool_option — параметры пула (check_interval_sec, check_url, check_timeout_sec, service_check_interval_sec)\n"
        "  pool_service — start | stop | restart proxy-pool (применить изменения)\n"
        "  pool_hiddify — найти HiddifyCli\n"
        "  pool_smart — состояние умного выбора (цели, назначения, частые сайты)\n"
        "  pool_smart_enabled — вкл/выкл умный выбор\n"
        "  pool_smart_target — добавить/удалить/вкл-выкл цель (сервис или сайт)\n"
        "  pool_smart_pick — подобрать лучшую ноду для цели (apply=true — сразу назначить)\n"
        "  pool_smart_assign — назначить/сбросить цель на member:node\n"
        "  pool_smart_sites — частые сайты (по трафику через умный порт)\n"
        "  pool_probes — последние LLM-пробы; pool_probes_run — прогнать сейчас\n"
        "  pool_logs — хвост manager.log")


def t_status(_args):
    c = default_client()
    st = c.get("/api/status")
    ctl = c.get("/api/control/state")
    sm = c.get("/api/smart")
    assignments = {t["name"]: f"{t.get('assign_member')}:{t.get('assign_node')}"
                   for t in (sm.get("targets") or []) if t.get("assign_member")}
    return _j({
        "service": ctl.get("service"),
        "front_port": (ctl.get("pool") or {}).get("front_port"),
        "champion": st.get("champion"),
        "members": st.get("members"),
        "active_subscriptions": [s["name"] for s in (ctl.get("subscriptions") or []) if s.get("enabled")],
        "smart": {
            "enabled": (ctl.get("settings") or {}).get("smart_enabled"),
            "service": sm.get("service"),
            "assignments": assignments,
        },
        "counts": st.get("counts"),
    })


def t_state(_args):
    return _j(default_client().get("/api/control/state"))


def t_settings(args):
    c = default_client()
    action = args.get("action") or "get"
    if action == "get":
        return _j(c.get("/api/control/state").get("settings"))
    keys = list(config.DEFAULT_SETTINGS)
    payload = {k: args[k] for k in keys if k in args}
    if not payload:
        return "нет настроек для изменения (укажите ключи: " + ", ".join(keys) + ")"
    return _j(c.put("/api/control/settings", payload))


def t_subscriptions(args):
    c = default_client()
    action = (args.get("action") or "list").lower()
    if action == "list":
        return _j(c.get("/api/control/state").get("subscriptions"))
    if action == "add":
        src = str(args.get("source") or "")
        if args.get("sources") is not None or "\n" in src.strip():
            return _j(c.post("/api/control/subscriptions",
                             {"sources": args.get("sources") if args.get("sources") is not None else src}))
        payload = {"name": args.get("name", ""), "source": src}
        return _j(c.post("/api/control/subscriptions", payload))
    if action == "remove":
        return _j(c.delete(f"/api/control/subscriptions/{args.get('name', '')}"))
    if action in ("enable", "disable"):
        en = action == "enable"
        return _j(c.post(f"/api/control/subscriptions/{args.get('name', '')}/enabled",
                         {"enabled": en}))
    return "action: list | add | remove | enable | disable"


def t_active_count(args):
    return _j(default_client().post("/api/control/active-count", {"n": int(args.get("n", 0))}))


def t_front_port(args):
    return _j(default_client().post("/api/control/front-port", {"port": int(args["port"])}))


def t_option(args):
    return _j(default_client().post("/api/control/pool-option",
                                    {"key": args.get("key", ""), "value": args.get("value")}))


def t_service(args):
    return _j(default_client().post("/api/control/service", {"action": args.get("action", "")}))


def t_hiddify(_args):
    return _j(default_client().get("/api/control/hiddify"))


def t_smart(_args):
    c = default_client()
    sm = c.get("/api/smart")
    return _j({
        "service": sm.get("service"),
        "routes": sm.get("routes"),
        "targets": [{k: v for k, v in t.items() if k not in ("host_list",)} for t in sm.get("targets") or []],
        "sites": sm.get("sites"),
        "threshold": sm.get("threshold"),
    })


def t_smart_enabled(args):
    return _j(default_client().post("/api/smart/enabled", {"enabled": bool(args.get("enabled"))}))


def t_smart_target(args):
    c = default_client()
    action = (args.get("action") or "add").lower()
    name = args.get("name", "")
    if action == "add":
        payload = {"name": name, "url": args.get("url", "")}
        if args.get("hosts"):
            payload["hosts"] = args["hosts"]
        return _j(c.post("/api/smart/targets", payload))
    if action == "remove":
        return _j(c.delete(f"/api/smart/targets/{name}"))
    if action in ("enable", "disable"):
        return _j(c.post(f"/api/smart/targets/{name}/enabled", {"enabled": action == "enable"}))
    return "action: add | remove | enable | disable"


def t_smart_pick(args):
    return _j(default_client().post("/api/smart/pick", {
        "target": args.get("target", ""), "apply": bool(args.get("apply", False))}))


def t_smart_assign(args):
    c = default_client()
    if (args.get("action") or "assign") == "clear":
        return _j(c.post("/api/smart/assign/clear", {"target": args.get("target", "")}))
    return _j(c.post("/api/smart/assign", {
        "target": args.get("target", ""), "member": args.get("member", ""),
        "node": args.get("node", ""), "ms": args.get("ms")}))


def t_smart_sites(args):
    return _j(default_client().get("/api/smart/sites",
                                   limit=int(args.get("limit", 50)),
                                   min_hits=int(args.get("min_hits", 1))))


def t_smart_reset_sites(_args):
    return _j(default_client().post("/api/smart/reset-sites", {}))


def t_probes(_args):
    return _j(default_client().get("/api/probes", hours=float(_args.get("hours", 24))))


def t_probes_run(_args):
    return _j(default_client().post("/api/probes/run", {}))


def t_logs(args):
    lines = int(args.get("lines", 60))
    p = config.POOL_STATE_DIR / "manager.log"
    try:
        text = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return f"не читается {p}: {e}"
    return "\n".join(text[-lines:])


# ---------------- описания инструментов ----------------

_O = {"type": "object", "properties": {}}
_S = lambda name: name

_SETTING_PROPS = {
    "hiddify_bin": {"type": "string", "description": "путь к HiddifyCli"},
    "hiddify_app": {"type": "string", "description": "путь к GUI Hiddify"},
    "smart_enabled": {"type": "boolean"},
    "smart_port": {"type": "integer", "description": "порт smart-фронта (1024..65535)"},
    "smart_interval_sec": {"type": "integer", "description": "период перепроверки (10..86400)"},
    "smart_top_k": {"type": "integer", "description": "сколько кандидатов проверять (1..50)"},
    "smart_auto_sites": {"type": "boolean"},
    "auto_site_threshold": {"type": "integer"},
    "notifications": {"type": "boolean"},
    "language": {"type": "string", "enum": ["ru", "en"]},
    "theme": {"type": "string"},
    "autostart": {"type": "boolean"},
}

TOOLS = [
    {"name": "pool_help", "description": "Список возможностей NekoPool MCP.",
     "inputSchema": _O},
    {"name": "pool_status", "description": "Сводка: сервис, front-порт, чемпион, members, активные подписки, умный выбор.",
     "inputSchema": _O},
    {"name": "pool_control_state", "description": "Полный срез управления: pool.json, настройки, подписки, hiddify, сервис.",
     "inputSchema": _O},
    {"name": "pool_settings", "description": "Получить/изменить настройки приложения NekoPool.",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["get", "set"]},
                                                      **_SETTING_PROPS}}},
    {"name": "pool_subscriptions", "description": "Подписки: list | add (name — необязательно, source=путь/URL; можно sources — несколько строк по одной) | remove | enable | disable.",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "add", "remove", "enable", "disable"]},
         "name": {"type": "string"}, "source": {"type": "string", "description": "путь к JSON или URL подписки"},
         "sources": {"type": "string", "description": "несколько адресов через перевод строки (для массового добавления)"}}}},
    {"name": "pool_active_count", "description": "Задать число активных подписок (member'ов пула).",
     "inputSchema": {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}},
    {"name": "pool_front_port", "description": "Задать порт выхода (front_port, куда подключаются приложения).",
     "inputSchema": {"type": "object", "properties": {"port": {"type": "integer"}}, "required": ["port"]}},
    {"name": "pool_option", "description": "Параметр пула: check_interval_sec | check_url | check_timeout_sec | service_check_interval_sec.",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}, "value": {"type": "string"}},
                     "required": ["key", "value"]}},
    {"name": "pool_service", "description": "Управление сервисом proxy-pool: start | stop | restart (применить изменения).",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["start", "stop", "restart", "status"]}},
                     "required": ["action"]}},
    {"name": "pool_hiddify", "description": "Найти HiddifyCli (автодетект) и показать используемый путь.",
     "inputSchema": _O},
    {"name": "pool_smart", "description": "Умный выбор: цели (сервисы/сайты), лучшие ноды, назначения, маршруты, частые сайты.",
     "inputSchema": _O},
    {"name": "pool_smart_enabled", "description": "Включить/выключить умный выбор (smart-фронт на smart_port).",
     "inputSchema": {"type": "object", "properties": {"enabled": {"type": "boolean"}}, "required": ["enabled"]}},
    {"name": "pool_smart_target", "description": "Цели умного выбора: add (name, url, hosts?) | remove | enable | disable.",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["add", "remove", "enable", "disable"]},
         "name": {"type": "string"}, "url": {"type": "string"}, "hosts": {"type": "string"}},
         "required": ["action", "name"]}},
    {"name": "pool_smart_pick", "description": "Подобрать лучшую ноду для цели (пробы через Clash API); apply=true — сразу назначить.",
     "inputSchema": {"type": "object", "properties": {"target": {"type": "string"}, "apply": {"type": "boolean"}},
                     "required": ["target"]}},
    {"name": "pool_smart_assign", "description": "Назначить цель на member:node (или action=clear — сбросить).",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["assign", "clear"]},
         "target": {"type": "string"}, "member": {"type": "string"}, "node": {"type": "string"}},
         "required": ["target"]}},
    {"name": "pool_smart_sites", "description": "Частые сайты (частота обращений через умный порт).",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}, "min_hits": {"type": "integer"}}}},
    {"name": "pool_smart_reset_sites", "description": "Сбросить статистику частых сайтов.", "inputSchema": _O},
    {"name": "pool_probes", "description": "Последние LLM-пробы (llama.cpp серверы, OpenRouter, TokenRouter) + серии.",
     "inputSchema": {"type": "object", "properties": {"hours": {"type": "number"}}}},
    {"name": "pool_probes_run", "description": "Прогнать LLM-пробы сейчас.", "inputSchema": _O},
    {"name": "pool_logs", "description": "Хвост manager.log (логи proxy-pool).",
     "inputSchema": {"type": "object", "properties": {"lines": {"type": "integer"}}}},
]

HANDLERS = {
    "pool_help": t_help,
    "pool_status": t_status,
    "pool_control_state": t_state,
    "pool_settings": t_settings,
    "pool_subscriptions": t_subscriptions,
    "pool_active_count": t_active_count,
    "pool_front_port": t_front_port,
    "pool_option": t_option,
    "pool_service": t_service,
    "pool_hiddify": t_hiddify,
    "pool_smart": t_smart,
    "pool_smart_enabled": t_smart_enabled,
    "pool_smart_target": t_smart_target,
    "pool_smart_pick": t_smart_pick,
    "pool_smart_assign": t_smart_assign,
    "pool_smart_sites": t_smart_sites,
    "pool_smart_reset_sites": t_smart_reset_sites,
    "pool_probes": t_probes,
    "pool_probes_run": t_probes_run,
    "pool_logs": t_logs,
}


# ---------------- MCP (stdio JSON-RPC) ----------------

def send(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg) -> None:
    if not isinstance(msg, dict):
        return
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": msg.get("params", {}).get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "neko-pool", "version": "0.3.0"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = msg.get("params", {})
        name = params.get("name")
        args = params.get("arguments") or {}
        fn = HANDLERS.get(name)
        if not fn:
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": f"unknown tool: {name}"}], "isError": True}})
            return
        try:
            text = fn(args)
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": str(text)}], "isError": False}})
        except (ApiError, Exception) as e:  # noqa: BLE001
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}})
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method in ("notifications/initialized", "notifications/cancelled"):
        pass
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}})


def main() -> int:
    inp = sys.stdin.buffer
    while True:
        line = inp.readline()
        if not line:
            break
        if line.lower().startswith(b"content-length:"):
            try:
                n = int(line.split(b":", 1)[1].strip())
                inp.readline()
                data = inp.read(n)
                handle(json.loads(data.decode("utf-8")))
            except Exception:
                continue
        else:
            try:
                handle(json.loads(line.decode("utf-8")))
            except Exception:
                continue
    return 0


if __name__ == "__main__":
    sys.exit(main())
