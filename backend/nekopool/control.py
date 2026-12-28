"""Управление пулом proxy-pool: настройки, подписки, порты, сервис.

Пишет в ~/.local/share/proxy-pool/{pool.json,sources.json,members/*.json}
и ~/.local/share/neko-pool/settings.json. Сам сервис НЕ перезапускает —
для применения изменений есть явный restart (кнопка «Применить» / CLI / MCP).
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config

#: Имя подписки: строчные буквы, цифры, _ и -
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")

#: Типы outbounds, которые не являются нодами
NON_NODE_TYPES = {
    "selector", "urltest", "direct", "block", "bypass",
    "balancer", "dns", "shell", "load_balance",
}


class ControlError(Exception):
    """Ошибка валидации или состояния пула."""


# ---------- атомарная работа с json ----------

def _read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json_atomic(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------- pool.json / sources.json ----------

def load_pool() -> dict:
    pool = _read_json(config.POOL_DATA_DIR / "pool.json", None)
    if not isinstance(pool, dict):
        pool = {"front_port": 12335, "members": [], "services": []}
    pool.setdefault("members", [])
    pool.setdefault("services", [])
    pool.setdefault("front_port", 12335)
    return pool


def save_pool(pool: dict) -> None:
    _write_json_atomic(config.POOL_DATA_DIR / "pool.json", pool)


def load_sources() -> dict:
    src = _read_json(config.POOL_DATA_DIR / "sources.json", {})
    return src if isinstance(src, dict) else {}


def save_sources(sources: dict) -> None:
    _write_json_atomic(config.POOL_DATA_DIR / "sources.json", sources)


# ---------- settings.json ----------

def settings() -> dict:
    """Текущие настройки: дефолты + settings.json."""
    cur = dict(config.DEFAULT_SETTINGS)
    data = _read_json(config.settings_file(), {})
    if isinstance(data, dict):
        for k in cur:
            if k in data:
                cur[k] = data[k]
    return cur


def _coerce(key: str, value):
    default = config.DEFAULT_SETTINGS[key]
    if isinstance(default, bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on", "да", "вкл")
        return bool(value)
    if isinstance(default, int):
        try:
            return int(value)
        except (TypeError, ValueError):
            raise ControlError(f"'{key}' должно быть числом")
    if isinstance(default, str):
        return str(value)
    return value


def save_settings(updates: dict) -> dict:
    """Обновить известные настройки и вернуть итоговый словарь."""
    cur = settings()
    for k, v in (updates or {}).items():
        if k not in config.DEFAULT_SETTINGS:
            raise ControlError(f"неизвестная настройка: {k}")
        cur[k] = _coerce(k, v)
    if not (1024 <= int(cur["smart_port"]) <= 65535):
        raise ControlError("smart_port должен быть 1024..65535")
    if not (10 <= int(cur["smart_interval_sec"]) <= 86400):
        raise ControlError("smart_interval_sec должен быть 10..86400")
    if not (1 <= int(cur["smart_top_k"]) <= 50):
        raise ControlError("smart_top_k должен быть 1..50")
    if cur["language"] not in ("ru", "en"):
        raise ControlError("language: ru | en")
    if cur.get("anim_mode") not in ("list", "ring"):
        raise ControlError("anim_mode: list | ring")
    if not (0 <= int(cur.get("history_max_mb") or 0) <= 1000000):
        raise ControlError("history_max_mb должен быть 0..1000000 (0 — без лимита)")
    if not (0 <= int(cur.get("logs_max_mb") or 0) <= 100000):
        raise ControlError("logs_max_mb должен быть 0..100000 (0 — без лимита)")
    if "traffic_period_days" in cur and not (1 <= int(cur["traffic_period_days"] or 0) <= 365):
        raise ControlError("traffic_period_days должен быть 1..365")
    _write_json_atomic(config.settings_file(), cur)
    return cur


# ---------- Hiddify ----------

def _hiddify_candidates() -> list[str]:
    cands = []
    s = settings()
    if s.get("hiddify_bin"):
        cands.append(str(s["hiddify_bin"]))
    env = os.environ.get("NEKOPOOL_HIDDIFY")
    if env:
        cands.append(env)
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""),
                     os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramData", "")):
            if base:
                cands.append(str(Path(base) / "Hiddify" / "HiddifyCli.exe"))
                cands.append(str(Path(base) / "Hiddify" / "hiddify-cli.exe"))
                cands.append(str(Path(base) / "Programs" / "Hiddify" / "HiddifyCli.exe"))
                cands.append(str(Path(base) / "Programs" / "NekoPool" / "core" / "sing-box.exe"))
                cands.append(str(Path(base) / "NekoPool" / "core" / "sing-box.exe"))
        for name in ("HiddifyCli.exe", "hiddify.exe", "sing-box.exe", "mihomo.exe"):
            w = shutil.which(name)
            if w:
                cands.append(w)
    else:
        for name in ("HiddifyCli", "hiddify-cli", "sing-box", "mihomo"):
            w = shutil.which(name)
            if w:
                cands.append(w)
        cands += ["/opt/hiddify/HiddifyCli", "/usr/lib/hiddify/HiddifyCli"]
    if shutil.which("hiddify"):
        cands.append(shutil.which("hiddify"))
    return cands


def detect_hiddify() -> str:
    """Первый найденный HiddifyCli (или sing-box/mihomo как ядро) — либо пустая строка."""
    for c in _hiddify_candidates():
        try:
            p = Path(c)
            if not p.is_file() or (os.name != "nt" and not os.access(p, os.X_OK)):
                continue
            nm = p.name.lower()
            if "cli" in nm or "sing-box" in nm or "mihomo" in nm or os.name == "nt":
                return str(p)
        except OSError:
            continue
    return ""


def hiddify_path_for_run() -> str:
    """Бинарник для запуска: настройка → автодетект → дефолт платформы."""
    s = settings()
    if s.get("hiddify_bin") and Path(str(s["hiddify_bin"])).is_file():
        return str(s["hiddify_bin"])
    found = detect_hiddify()
    if found:
        return found
    return "HiddifyCli.exe" if os.name == "nt" else "/opt/hiddify/HiddifyCli"


# ---------- member config builder ----------

def count_nodes(cfg: dict) -> int:
    n = 0
    for o in (cfg or {}).get("outbounds") or []:
        if not isinstance(o, dict):
            continue
        if o.get("type") in NON_NODE_TYPES or not o.get("tag") or o.get("server") is None:
            continue
        n += 1
    return n


def build_member_config(source_path: str | Path, name: str, mixed_port: int,
                        clash_port: int, out_path: str | Path | None = None) -> int:
    """Собрать sing-box конфиг member'а из подписки-источника. Возвращает число нод."""
    src = _read_json(Path(source_path).expanduser(), None)
    if not isinstance(src, dict):
        raise ControlError(f"{name}: источник не читается как JSON: {source_path}")
    nodes, seen = [], set()
    for o in src.get("outbounds") or []:
        if not isinstance(o, dict):
            continue
        t, tag = o.get("type"), o.get("tag")
        if not tag or t in NON_NODE_TYPES or tag in seen or o.get("server") is None:
            continue
        seen.add(tag)
        nodes.append(o)
    if not nodes:
        raise ControlError(f"{name}: в источнике нет нод")
    lan_cidrs = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
                 "169.254.0.0/16", "224.0.0.0/4", "0.0.0.0", "fc00::/7", "fe80::/10",
                 "::1", "ff00::/8", "::"]
    cfg = {
        "log": {"level": "warn", "timestamp": True},
        "dns": {"servers": [{"type": "local", "tag": "dns-local", "prefer_go": True}],
                "final": "dns-local", "strategy": "prefer_ipv4"},
        "inbounds": [{"type": "mixed", "tag": "mixed-in",
                      "listen": "127.0.0.1", "listen_port": int(mixed_port)}],
        "outbounds": [{"type": "selector", "tag": "proxy",
                       "outbounds": [n["tag"] for n in nodes]}] + nodes,
        "route": {"rules": [{"action": "sniff"},
                            {"ip_cidr": lan_cidrs, "outbound": "direct"}],
                  "final": "proxy"},
        "experimental": {"clash_api": {"external_controller": f"127.0.0.1:{int(clash_port)}"}},
    }
    out = Path(out_path) if out_path else (config.POOL_DATA_DIR / "members" / f"{name}.json")
    _write_json_atomic(out, cfg)
    return len(nodes)


# ---------- подписки ----------

def _download(url: str, timeout: float = 40.0) -> bytes:
    """Скачать URL подписки (User-Agent как у клиентов, лимит 25 МБ)."""
    req = urllib.request.Request(url, headers={"User-Agent": "NekoPool/0.4 (subscription fetch)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read(25 * 1024 * 1024)
    except Exception as e:  # urllib.error / OSError / timeout
        raise ControlError(f"не удалось скачать {url}: {e}")
    if not data:
        raise ControlError(f"пустой ответ от {url}")
    return data


def _maybe_b64(text: str) -> str:
    """Если это base64 от списка ссылок — декодировать; иначе вернуть как есть."""
    t = text.strip()
    if "://" in t:
        return t
    try:
        pad = t + "=" * (-len(t) % 4)
        d = base64.b64decode(pad, validate=False).decode("utf-8", "replace")
        if "://" in d:
            return d
    except Exception:
        pass
    return t


def _parse_links(links_text: str) -> dict:
    """Список ссылок (vless://, vmess://, trojan://, ss://, hysteria2:// …) → sing-box JSON.

    Конвертирует `HiddifyCli parse <файл> -o parsed.json` (вывод относительный от -D!).
    """
    binp = hiddify_path_for_run()
    if not (Path(binp).is_file() or shutil.which(binp)):
        raise ControlError("для списков ссылок нужен HiddifyCli (не найден)")
    with tempfile.TemporaryDirectory(prefix="nekopool_parse_") as td:
        src = Path(td) / "links.txt"
        src.write_text(links_text, encoding="utf-8")
        out = Path(td) / "parsed.json"
        try:
            r = subprocess.run([binp, "-D", td, "parse", str(src), "-o", "parsed.json"],
                               capture_output=True, text=True, timeout=240)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ControlError(f"HiddifyCli parse: {e}")
        if r.returncode != 0 or not out.is_file():
            msg = (r.stderr or r.stdout or "").strip().splitlines()
            raise ControlError("HiddifyCli parse: " + (msg[-1][:200] if msg else "ошибка"))
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ControlError(f"HiddifyCli parse: плохой JSON: {e}")


def _fetch_url_subscription(name: str, url: str, timeout: float = 120.0) -> Path:
    """URL-подписка → локальный sing-box JSON (subs/<name>.json).

    Поддержка: sing-box JSON (outbounds), список ссылок vless://…, base64-список ссылок.
    """
    text = _download(url).decode("utf-8", "replace")
    parsed = None
    try:
        j = json.loads(text)
        if isinstance(j, dict) and j.get("outbounds"):
            parsed = j
    except ValueError:
        parsed = None
    if parsed is None:
        links = _maybe_b64(text)
        if "://" not in links:
            raise ControlError("формат не распознан: ожидается sing-box JSON, "
                               "список vless://… или base64-список ссылок")
        parsed = _parse_links(links)
    if count_nodes(parsed) == 0:
        raise ControlError("в подписке нет нод")
    subs_dir = config.POOL_DATA_DIR / "subs"
    subs_dir.mkdir(parents=True, exist_ok=True)
    target = subs_dir / f"{name}.json"
    _write_json_atomic(target, parsed)
    return target


def _next_ports(pool: dict) -> tuple[int, int]:
    members = pool.get("members") or []
    mixed = max([int(m.get("mixed_port") or 0) for m in members] + [12340]) + 1
    clash = max([int(m.get("clash_port") or 0) for m in members] + [16760]) + 1
    used = {int(m.get("mixed_port") or 0) for m in members} | {int(m.get("clash_port") or 0) for m in members}
    while mixed in used or mixed > 65000:
        mixed += 1
    while clash in used or clash > 65000:
        clash += 1
    return mixed, clash


def list_subscriptions() -> list[dict]:
    """Слитый взгляд: members пула + sources.json + размер конфига."""
    pool = load_pool()
    sources = load_sources()
    out = []
    for m in pool.get("members") or []:
        name = m.get("name")
        if not name:
            continue
        cfg_path = Path(m.get("config") or (config.POOL_DATA_DIR / "members" / f"{name}.json"))
        cfg = _read_json(cfg_path, {}) or {}
        out.append({
            "name": name,
            "enabled": bool(m.get("enabled", True)),
            "source": sources.get(name, ""),
            "mixed_port": m.get("mixed_port"),
            "clash_port": m.get("clash_port"),
            "nodes": count_nodes(cfg) if cfg else 0,
            "config_exists": cfg_path.is_file(),
        })
    return out


def _auto_name(source: str, taken: set[str]) -> str:
    """Имя подписки из имени файла/URL: top100.txt → top100, URL без имени → домен + номер."""
    if source.startswith(("http://", "https://")):
        try:
            p = urllib.parse.urlparse(source)
        except ValueError:
            p = None
        stem = Path(urllib.parse.unquote(p.path)).stem if p and p.path else ""
        if stem and stem.lower() not in ("index", "sub", "subscription"):
            base = stem
        else:
            base = (p.hostname or "sub").split(".")[0] if p else "sub"
    else:
        base = Path(source).stem or "sub"
    slug = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:20].strip("-") or "sub"
    name = slug
    i = 2
    while name in taken:
        suffix = f"-{i}"
        name = slug[:24 - len(suffix)].rstrip("-") + suffix
        i += 1
    return name


def add_subscription(name: str = "", source: str = "", enabled: bool = True) -> dict:
    """Добавить подписку: файл (JSON sing-box) или URL. name пустое → авто-имя."""
    name = (name or "").strip().lower()
    source = (source or "").strip()
    if not source:
        raise ControlError("нужен путь к файлу или URL подписки")
    pool = load_pool()
    sources = load_sources()
    taken = {m.get("name") for m in pool.get("members") or []} | set(sources)
    if not name:
        name = _auto_name(source, taken)
    if not NAME_RE.match(name):
        raise ControlError("имя подписки: строчные латинские буквы/цифры/_- (до 24 символов)")
    if name in taken:
        raise ControlError(f"подписка '{name}' уже существует")

    if source.startswith(("http://", "https://")):
        path = _fetch_url_subscription(name, source)
    else:
        p = Path(source).expanduser()
        if not p.is_file():
            raise ControlError(f"файл подписки не найден: {source}")
        path = p.resolve()
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ControlError(f"источник не JSON: {e}")
    if count_nodes(cfg) == 0:
        raise ControlError("в источнике нет нод (outbounds с type/server/tag)")

    mixed, clash = _next_ports(pool)
    cfg_path = config.POOL_DATA_DIR / "members" / f"{name}.json"
    n = build_member_config(path, name, mixed, clash, cfg_path)
    sources[name] = str(path)
    pool["members"].append({
        "name": name,
        "config": str(cfg_path),
        "mixed_port": mixed,
        "clash_port": clash,
        "datadir": str(config.POOL_DATA_DIR / "data" / name),
        "enabled": bool(enabled),
    })
    save_sources(sources)
    save_pool(pool)
    return {"name": name, "source": str(path), "nodes": n,
            "mixed_port": mixed, "clash_port": clash}


def add_subscriptions(text_or_list) -> dict:
    """Массовое добавление: строки (URL/пути, по одной в строке) → подписки с авто-именами."""
    if isinstance(text_or_list, str):
        lines = text_or_list.splitlines()
    else:
        lines = [str(x) for x in (text_or_list or [])]
    items = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
    added, errors = [], []
    for src in items:
        try:
            added.append(add_subscription("", src))
        except ControlError as e:
            errors.append({"source": src, "error": str(e)})
    if not items:
        raise ControlError("список пуст — нужны URL или пути по одной строке")
    return {"added": added, "errors": errors}


def remove_subscription(name: str) -> dict:
    pool = load_pool()
    members = pool.get("members") or []
    if not any(m.get("name") == name for m in members):
        raise ControlError(f"подписка '{name}' не найдена")
    if len(members) <= 1:
        raise ControlError("нельзя удалить последнюю подписку")
    pool["members"] = [m for m in members if m.get("name") != name]
    sources = load_sources()
    sources.pop(name, None)
    save_sources(sources)
    save_pool(pool)
    try:
        (config.POOL_DATA_DIR / "members" / f"{name}.json").unlink()
    except OSError:
        pass
    return {"name": name, "removed": True}


def set_member_enabled(name: str, enabled: bool) -> dict:
    pool = load_pool()
    for m in pool.get("members") or []:
        if m.get("name") == name:
            m["enabled"] = bool(enabled)
            save_pool(pool)
            return {"name": name, "enabled": bool(enabled)}
    raise ControlError(f"подписка '{name}' не найдена")


def set_active_count(n: int) -> dict:
    """Ровно n активных подписок: уже включённые сохраняются, остальные по порядку."""
    pool = load_pool()
    members = pool.get("members") or []
    if not members:
        raise ControlError("в пуле нет подписок")
    n = int(n)
    if n < 0 or n > len(members):
        raise ControlError(f"активных может быть 0..{len(members)}")
    enabled_names = [m["name"] for m in members if m.get("enabled", True)]
    order = enabled_names + [m["name"] for m in members if m["name"] not in enabled_names]
    chosen = set(order[:n])
    for m in members:
        m["enabled"] = m["name"] in chosen
    save_pool(pool)
    return {"active": n, "total": len(members),
            "enabled": [m["name"] for m in members if m.get("enabled")]}


# ---------- параметры пула ----------

POOL_OPTION_RANGES = {
    "check_interval_sec": (5, 3600),
    "check_timeout_sec": (2, 120),
    "service_check_interval_sec": (30, 86400),
}


def set_front_port(port: int) -> dict:
    port = int(port)
    if not (1024 <= port <= 65535):
        raise ControlError("порт должен быть 1024..65535")
    pool = load_pool()
    if port == config.PORT:
        raise ControlError(f"порт {port} занят веб-панелью neko-pool")
    for m in pool.get("members") or []:
        if port in (m.get("mixed_port"), m.get("clash_port")):
            raise ControlError(f"порт {port} занят member'ом {m.get('name')}")
    old = pool.get("front_port")
    pool["front_port"] = port
    save_pool(pool)
    return {"front_port": port, "old": old}


def set_pool_option(key: str, value) -> dict:
    if key == "check_url":
        v = str(value or "").strip()
        if not v.startswith(("http://", "https://")):
            raise ControlError("check_url: нужен http(s):// URL")
        pool = load_pool()
        old = pool.get(key)
        pool[key] = v
        save_pool(pool)
        return {"key": key, "value": v, "old": old}
    if key not in POOL_OPTION_RANGES:
        raise ControlError(f"неизвестный параметр пула: {key}")
    lo, hi = POOL_OPTION_RANGES[key]
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise ControlError(f"{key}: нужно число")
    if not lo <= v <= hi:
        raise ControlError(f"{key}: допустимо {lo}..{hi}")
    pool = load_pool()
    old = pool.get(key)
    pool[key] = v
    save_pool(pool)
    return {"key": key, "value": v, "old": old}


# ---------- сервис proxy-pool ----------

def _systemctl(*args, timeout: float = 25.0):
    if not shutil.which("systemctl"):
        return 127, "", "systemctl недоступен"
    try:
        r = subprocess.run(["systemctl", "--user", *args], capture_output=True,
                           text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def pool_service_state(unit: str = "proxy-pool") -> str:
    code, out, _ = _systemctl("is-active", unit, timeout=8)
    return out or ("unknown" if code else "inactive")


def pool_applied(unit: str = "proxy-pool") -> bool | None:
    """Применены ли правки pool.json (mtime <= старт юнита proxy-pool).

    False — pool.json менялся ПОСЛЕ старта сервиса (нужно «Применить»).
    None — сервис не активен/недоступен (Windows, супервизор) — баннер не нужен.
    """
    if os.name == "nt":
        return None
    try:
        state = pool_service_state(unit)
        if state != "active":
            return None
        code, out, _ = _systemctl("show", unit, "-p", "ExecMainStartTimestampMonotonic",
                                  "--value", timeout=5)
        if code != 0 or not out or out == "0":
            return None
        mono_us = int(out.strip())
        try:
            with open("/proc/uptime", encoding="ascii") as f:
                uptime = float(f.read().split()[0])
        except (OSError, ValueError, IndexError):
            return None
        start_epoch = time.time() - (uptime - mono_us / 1e6)
        try:
            mtime = (config.POOL_DATA_DIR / "pool.json").stat().st_mtime
        except OSError:
            return None
        return mtime <= start_epoch + 2.0
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


# ---------- служба пула: установка / удаление / вкл-выкл systemd --user юнита ----------

POOL_UNIT = "proxy-pool"


def _user_unit_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user"


def pool_unit_path(unit: str = POOL_UNIT) -> Path:
    """Путь к юзер-юниту службы пула (~/.config/systemd/user/proxy-pool.service)."""
    return _user_unit_dir() / f"{unit}.service"


def _pool_manager_cmd() -> str:
    """Команда запуска менеджера пула (proxy-pool-manager); пусто — не найден."""
    cand = shutil.which("proxy-pool-manager")
    if not cand:
        p = Path.home() / ".local" / "bin" / "proxy-pool-manager"
        if p.exists():
            cand = str(p)
    if not cand:
        return ""
    home = str(Path.home())
    shown = cand.replace(home, "%h", 1) if cand.startswith(home + "/") else cand
    return f"/usr/bin/env python3 {shown}"


def _unit_enabled_fs(unit: str = POOL_UNIT) -> bool:
    """Включён ли юнит (симлинк в *.wants) — без запуска systemctl."""
    d = _user_unit_dir()
    for sub in ("default.target.wants", "multi-user.target.wants", "graphical-session.target.wants",
                "basic.target.wants"):
        try:
            if (d / sub / f"{unit}.service").exists():
                return True
        except OSError:
            pass
    return False


def pool_unit_info(unit: str = POOL_UNIT) -> dict:
    """Состояние службы пула: установлена / включена (автозапуск) / активна."""
    p = pool_unit_path(unit)
    inst = p.exists()
    try:
        port = int((load_pool() or {}).get("front_port") or 12335)
    except Exception:
        port = 12335
    return {
        "unit": unit, "path": str(p), "installed": inst,
        "enabled": _unit_enabled_fs(unit) if inst else False,
        "active": pool_service_state(unit) if inst else "absent",
        "manager": _pool_manager_cmd(),
        "port": port,
    }


def _pool_unit_text(port: int, cmd: str) -> str:
    return (
        "[Unit]\n"
        f"Description=Proxy pool: multi-subscription proxy with auto-failover (front {port})\n"
        "StartLimitIntervalSec=0\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={cmd}\n"
        "Restart=always\n"
        "RestartSec=5\n"
        "Environment=PYTHONUNBUFFERED=1\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def pool_unit(action: str, unit: str = POOL_UNIT) -> dict:
    """install | remove | enable | disable — управление службой пула (systemd --user).

    install — создать юнит (если ещё нет), включить автозапуск и запустить;
    remove — остановить, отключить и удалить юнит; enable/disable — вкл/выкл с запуском/остановкой.
    """
    if os.name == "nt":
        raise ControlError("служба пула — только Linux (systemd --user)")
    if not shutil.which("systemctl"):
        raise ControlError("systemctl не найден")
    p = pool_unit_path(unit)
    info = pool_unit_info(unit)
    if action == "install":
        cmd = info.get("manager") or ""
        if not cmd:
            raise ControlError("менеджер пула (proxy-pool-manager) не найден")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(_pool_unit_text(info.get("port") or 12335, cmd), encoding="utf-8")
        _systemctl("daemon-reload", timeout=15)
        _systemctl("enable", "--now", unit, timeout=30)
        return {"ok": True, "action": action, **pool_unit_info(unit)}
    if action == "remove":
        _systemctl("disable", "--now", unit, timeout=30)
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        _systemctl("daemon-reload", timeout=15)
        return {"ok": True, "action": action, **pool_unit_info(unit)}
    if action == "enable":
        if not p.exists():
            raise ControlError("служба пула не установлена")
        _systemctl("enable", "--now", unit, timeout=30)
        return {"ok": True, "action": action, **pool_unit_info(unit)}
    if action == "disable":
        if not p.exists():
            raise ControlError("служба пула не установлена")
        _systemctl("disable", "--now", unit, timeout=30)
        return {"ok": True, "action": action, **pool_unit_info(unit)}
    raise ControlError("action: install | remove | enable | disable")


def pool_service(action: str, unit: str = "proxy-pool") -> dict:
    """start | stop | restart юнита proxy-pool. Явное действие пользователя!"""
    if action not in ("start", "stop", "restart"):
        raise ControlError("action: start | stop | restart")
    code, out, err = _systemctl(action, unit)
    return {"ok": code == 0, "action": action, "unit": unit,
            "message": (out or err)[:300], "state": pool_service_state(unit)}


def snapshot() -> dict:
    """Полный срез для трея/веба/MCP."""
    pool = load_pool()
    return {
        "pool": {
            "front_port": pool.get("front_port"),
            "check_interval_sec": pool.get("check_interval_sec"),
            "check_url": pool.get("check_url"),
            "check_timeout_sec": pool.get("check_timeout_sec"),
            "service_check_interval_sec": pool.get("service_check_interval_sec"),
            "services": pool.get("services") or [],
        },
        "settings": settings(),
        "subscriptions": list_subscriptions(),
        "hiddify": {"detected": detect_hiddify(), "run": hiddify_path_for_run(),
                    "configured": settings().get("hiddify_bin") or ""},
        "service": {"unit": "proxy-pool", "state": pool_service_state()},
        "pool_unit": pool_unit_info(),
        "storage": _storage_info(),
    }


def _storage_info() -> dict:
    """Размер истории (БД) и логов для панели настроек."""
    try:
        from . import db as _db
        return _db.storage_info()
    except Exception:
        return {"db_bytes": 0, "logs_bytes": 0}
