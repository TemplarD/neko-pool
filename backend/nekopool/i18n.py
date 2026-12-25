"""Мини-i18n для трея/бэкенда: словарь ru→en лежит в web/i18n.json (общий с веб-панелью)."""
from __future__ import annotations

import json

from . import config

_CACHE: dict | None = None


def load_i18n() -> dict:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    data: dict = {}
    try:
        p = config.WEB_DIR / "i18n.json"
        loaded = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}
    _CACHE = data
    return _CACHE


def clear_cache() -> None:
    global _CACHE
    _CACHE = None


def tr(lang: str, text: str) -> str:
    """Перевести русскую строку на lang (для ru/неизвестного — вернуть как есть)."""
    if not lang or lang == "ru" or not text:
        return text
    return load_i18n().get(lang, {}).get(text, text)
