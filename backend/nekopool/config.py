"""Пути и настройки. Личных данных в коде нет — всё через Path.home() и env-переменные."""
from __future__ import annotations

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


def db_path() -> Path:
    return APP_DATA_DIR / "history.db"
