"""Заполнить settings.json путями ядра и приложения Hiddify (запускает установщик NSIS).

  python.exe write_settings.py <путь к sing-box.exe|HiddifyCli.exe> [<путь к hiddify.exe>]
"""
import json
import os
import sys
from pathlib import Path


def main() -> int:
    core = sys.argv[1] if len(sys.argv) > 1 else ""
    happ = sys.argv[2] if len(sys.argv) > 2 else ""
    base = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "neko-pool"
    base.mkdir(parents=True, exist_ok=True)
    p = base / "settings.json"
    data = {}
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    if core and Path(core).is_file():
        data["hiddify_bin"] = core
    if happ and Path(happ).is_file():
        low = happ.lower()
        if low.endswith(("hiddifycli.exe", "hiddify-cli.exe")):
            data.setdefault("hiddify_bin", happ)   # если sing-box не выбран
        else:
            data["hiddify_app"] = happ
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("settings:", p)
    print("hiddify_bin:", data.get("hiddify_bin", ""))
    print("hiddify_app:", data.get("hiddify_app", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
