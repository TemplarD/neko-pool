"""Пути и настройки. Личных данных в коде нет — всё через Path.home() и env-переменные."""
from __future__ import annotations

import json
import os
from pathlib import Path

HOME = Path.home()

if os.name == "nt":
    _LOCALAPP = Path(os.environ.get("LOCALAPPDATA") or (HOME / "AppData" / "Local"))
    _DEF_APP_DATA = _LOCALAPP / "neko-pool"
    _DEF_POOL_DATA = _LOCALAPP / "proxy-pool"
    _DEF_POOL_STATE = _LOCALAPP / "proxy-pool" / "state"
else:
    _DEF_APP_DATA = HOME / ".local/share/neko-pool"
    _DEF_POOL_DATA = HOME / ".local/share/proxy-pool"
    _DEF_POOL_STATE = HOME / ".local/state/proxy-pool"

#: Состояние proxy-pool (manager.log, member-*.log, services.json, champion.json, services-scan.json)
POOL_STATE_DIR = Path(os.environ.get("NEKOPOOL_POOL_STATE", str(_DEF_POOL_STATE)))
#: Данные proxy-pool (sources.json, members/*.json, pool.json)
POOL_DATA_DIR = Path(os.environ.get("NEKOPOOL_POOL_DATA", str(_DEF_POOL_DATA)))
#: Данные самого приложения (history.db)
APP_DATA_DIR = Path(os.environ.get("NEKOPOOL_DATA", str(_DEF_APP_DATA)))

def _find_web_dir() -> Path:
    """Каталог web: env → рядом с пакетом → репо → системные пути."""
    env = os.environ.get("NEKOPOOL_WEB_DIR")
    here = Path(__file__).resolve()
    cands: list[Path] = []
    if env:
        cands.append(Path(env))
    cands.append(here.parent / "web")
    if len(here.parents) >= 3:
        cands.append(here.parents[2] / "web")
    cands += [Path("/opt/neko-pool/web"), Path("/usr/share/neko-pool/web")]
    for c in cands:
        if (c / "index.html").is_file():
            return c
    return here.parents[2] / "web" if len(here.parents) >= 3 else here.parent / "web"


WEB_DIR = _find_web_dir()


def docs_file(name: str) -> Path | None:
    """Найти файл документации (CHANGELOG.md, docs/HELP.md) в репо/пакете."""
    env = os.environ.get("NEKOPOOL_DOCS")
    cands: list[Path] = []
    if env:
        cands.append(Path(env) / name)
    cands += [WEB_DIR.parent / "docs" / name,      # репо/docs, /opt/neko-pool/docs
              WEB_DIR.parent / name,               # репо/CHANGELOG.md, /opt/neko-pool/CHANGELOG.md
              Path(__file__).resolve().parent.parent.parent / "docs" / name,
              Path("/usr/share/doc/neko-pool") / name]
    seen = set()
    for c in cands:
        try:
            c = c.resolve()
        except OSError:
            continue
        if c in seen:
            continue
        seen.add(c)
        if c.is_file():
            return c
    return None

PORT = int(os.environ.get("NEKOPOOL_PORT", "8790"))
POLL_INTERVAL = float(os.environ.get("NEKOPOOL_POLL_INTERVAL", "2.0"))
#: Сколько дней хранить сырые check-метрики (потом роллап в checks_daily)
CHECK_RETENTION_DAYS = int(os.environ.get("NEKOPOOL_RETENTION_DAYS", "90"))
#: Активные пробы LLM-эндпоинтов (llama.cpp серверы, OpenRouter, TokenRouter, свои)
PROBE_INTERVAL = float(os.environ.get("NEKOPOOL_PROBE_INTERVAL", "15.0"))
PROBE_TIMEOUT = float(os.environ.get("NEKOPOOL_PROBE_TIMEOUT", "8.0"))


def db_path() -> Path:
    return APP_DATA_DIR / "history.db"


def probes_file() -> Path:
    """Свой список целей проб: APP_DATA_DIR/probes.json (переопределяет дефолты)."""
    return APP_DATA_DIR / "probes.json"


#: Настройки приложения (настраиваются из трея/веба/MCP)
DEFAULT_SETTINGS = {
    "hiddify_bin": "",           # путь к HiddifyCli; пусто = автопоиск
    "hiddify_app": "",           # путь к GUI Hiddify (не обязательно)
    "smart_enabled": False,      # умный выбор «сервис/сайт → лучшая нода»
    "smart_port": 12336,         # порт smart-фронта (отдельный от front_port)
    "smart_interval_sec": 300,   # период перепроверки лучших нод
    "smart_top_k": 5,            # сколько топ-кандидатов реально перепроверять
    "smart_auto_sites": True,    # авто-изучать частые сайты из SNI
    "auto_site_threshold": 20,   # обращений, после которых сайт считается частым
    "notifications": False,      # уведомления о смене чемпиона/событиях
    "language": "ru",            # язык интерфейса: ru | en
    "theme": "dark",             # тема интерфейса
    "autostart": False,          # автозапуск приложения при входе
    "supervisor_enabled": False, # встроенный супервизор пула вместо proxy-pool.service (Linux; Windows — всегда)
    "smart_bypass": "",          # исключения smart-фронта: хосты напрямую (через запятую, * маска: *.vk.com,vk.com)
    "tray_stats_blocks": "champion,counters,members,services,timeline,llm,scan",  # блоки вкладки «Статистика» в трее
    "tray_period_hours": 24,     # период статистики в трее, ч
    "tray_refresh_sec": 5,       # обновление статистики в трее, с
    "anim_mode": "list",         # режим анимации в трее: list (вход слева) | ring (кольцо)
    "lite_mode": False,          # облегчённый текстовый режим обзора (без анимации) для слабых ПК
    "traffic_period_days": 7,    # период для показа объёма трафика в анимации (дней)
    "history_max_mb": 0,         # лимит размера истории (history.db), МБ; 0 = без лимита
    "logs_max_mb": 20,           # лимит размера *.log (на файл), МБ; 0 = без лимита
}


def settings_file() -> Path:
    """Пользовательские настройки: APP_DATA_DIR/settings.json."""
    return APP_DATA_DIR / "settings.json"


def probe_targets() -> list[dict]:
    """Цели проб: probes.json пользователя (создаётся из дефолтов при первом обращении)."""
    from .probes import DEFAULT_TARGETS, load_targets_file, save_targets_file
    p = probes_file()
    if not p.is_file():
        seed = [dict(t) for t in DEFAULT_TARGETS]
        try:
            save_targets_file(p, seed)
        except OSError:
            pass
        return seed
    loaded = load_targets_file(p)
    if loaded:
        return loaded
    return list(DEFAULT_TARGETS)
