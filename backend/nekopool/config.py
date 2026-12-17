"""Пути и настройки. Личных данных в коде нет — всё через Path.home() и env-переменные."""
from __future__ import annotations

import json
import os
from pathlib import Path

HOME = Path.home()

#: Состояние proxy-pool (manager.log, member-*.log, services.json, champion.json, services-scan.json)
POOL_STATE_DIR = Path(os.environ.get("NEKOPOOL_POOL_STATE", str(HOME / ".local/state/proxy-pool")))
#: Данные proxy-pool (sources.json, members/*.json, pool.json)
POOL_DATA_DIR = Path(os.environ.get("NEKOPOOL_POOL_DATA", str(HOME / ".local/share/proxy-pool")))
#: Данные самого приложения (history.db)
APP_DATA_DIR = Path(os.environ.get("NEKOPOOL_DATA", str(HOME / ".local/share/neko-pool")))

WEB_DIR = Path(__file__).resolve().parents[2] / "web"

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


def probe_targets() -> list[dict]:
    """Цели проб: probes.json пользователя, иначе дефолтные из probes.DEFAULT_TARGETS."""
    from .probes import DEFAULT_TARGETS
    p = probes_file()
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return [t for t in data if isinstance(t, dict) and t.get("url")]
        except ValueError:
            pass
    return list(DEFAULT_TARGETS)
