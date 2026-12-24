"""Трей для Windows (pystray + Pillow): иконка в области уведомлений и меню.

Меню: статус, «Открыть панель» (браузер), «Умный выбор» (галка), «Старт/стоп пула»,
«Выход». Окно настроек на Windows — веб-панель (http://127.0.0.1:8790, вкладка «Пульт»).
Если API недоступен, трей сам запускает `neko-pool app` в фоне.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import webbrowser

from . import config
from .client import ApiError, Client


def _icon_image():
    """Иконка: фиолетовый квадрат + кошачья морда (Pillow)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((3, 3, 60, 60), radius=14, fill=(108, 75, 182, 255))
    d.polygon([(14, 31), (21, 11), (30, 24)], fill=(245, 243, 255, 255))
    d.polygon([(50, 31), (43, 11), (34, 24)], fill=(245, 243, 255, 255))
    d.ellipse((15, 21, 49, 55), fill=(245, 243, 255, 255))
    d.ellipse((23, 33, 28, 38), fill=(59, 45, 105, 255))
    d.ellipse((36, 33, 41, 38), fill=(59, 45, 105, 255))
    d.arc((26, 38, 38, 48), start=20, end=160, fill=(59, 45, 105, 255), width=2)
    return img


def _spawn_app() -> None:
    """Поднять `neko-pool app` без окна консоли (если API недоступен)."""
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen([sys.executable, "-m", "nekopool", "app"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
    except OSError:
        pass


def run_tray_win() -> int:
    import pystray
    from pystray import Menu, MenuItem

    client = Client(f"http://127.0.0.1:{config.PORT}", timeout=2.5)
    state = {"status": "подключение…", "smart": False, "service": "?", "failed": False}

    def refresh() -> None:
        try:
            st = client.get("/api/status")
            ctl = client.get("/api/control/state")
            champ = (st.get("champion") or {}).get("name") or "—"
            state["service"] = (ctl.get("service") or {}).get("state") or "?"
            state["smart"] = bool((ctl.get("settings") or {}).get("smart_enabled"))
            state["status"] = f"{state['service']} · {champ}"
            state["failed"] = False
        except ApiError:
            state["status"] = "нет связи"
            state["failed"] = True

    def poller() -> None:
        first = True
        while True:
            refresh()
            if state["failed"] and first:
                _spawn_app()
                first = False
            time.sleep(2.5)

    def open_panel(icon=None, item=None):
        webbrowser.open(f"http://127.0.0.1:{config.PORT}/")

    def post(path: str, payload: dict) -> None:
        try:
            client.post(path, payload)
        except ApiError:
            pass
        time.sleep(0.4)
        refresh()

    def toggle_smart(icon=None, item=None):
        threading.Thread(target=post, args=("/api/smart/enabled", {"enabled": not state["smart"]}),
                         daemon=True).start()

    def toggle_pool(icon=None, item=None):
        action = "stop" if state["service"] == "active" else "start"
        threading.Thread(target=post, args=("/api/control/service", {"action": action}),
                         daemon=True).start()

    def quit_(icon=None, item=None):
        icon.stop()

    menu = Menu(
        MenuItem(lambda item: f"NekoPool: {state['status']}", None, enabled=False),
        Menu.SEPARATOR,
        MenuItem("Открыть панель", open_panel, default=True),
        MenuItem("Умный выбор", toggle_smart, checked=lambda item: state["smart"]),
        MenuItem(lambda item: "Остановить пул" if state["service"] == "active" else "Запустить пул",
                 toggle_pool),
        Menu.SEPARATOR,
        MenuItem("Выход", quit_),
    )
    icon = pystray.Icon("neko-pool", _icon_image(), "NekoPool", menu)
    threading.Thread(target=poller, daemon=True).start()
    icon.run()
    return 0
