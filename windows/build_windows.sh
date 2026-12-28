#!/usr/bin/env bash
# Сборка Windows-установщика NekoPool (NSIS + Python 3.8 embeddable + sing-box legacy Win7).
#
# Требует: makensis (apt install nsis), curl, python3 (+pip, сеть для wheels).
#   ./windows/build_windows.sh      → dist/NekoPool-Setup-<ver>.exe
#
# Python 3.8.10 embeddable — последняя ветка Python для Windows 7.
# sing-box «legacy-windows-7» — официальная сборка ядра под Windows 7+ (работает и на 10/11).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-/usr/bin/python3}"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$REPO/pyproject.toml" | head -1)"
BUILD="$REPO/windows/.build"
CACHE="$BUILD/cache"
DIST="$REPO/dist"
SINGBOX_VER="${SINGBOX_VER:-1.14.11}"
SINGBOX_URL="https://github.com/SagerNet/sing-box/releases/download/v${SINGBOX_VER}/sing-box-${SINGBOX_VER}-windows-amd64-legacy-windows-7.zip"
PYURL="https://www.python.org/ftp/python/3.8.10/python-3.8.10-embed-amd64.zip"

echo "▸ NekoPool $VERSION → Windows installer (nsis)"
rm -rf "$BUILD/python" "$BUILD/app" "$BUILD/web" "$BUILD/assets" "$BUILD/core" "$BUILD/docs"
mkdir -p "$CACHE" "$BUILD/python" "$BUILD/app" "$BUILD/web" "$BUILD/assets" "$BUILD/core" "$BUILD/docs" "$DIST"

# --- 1. Python 3.8.10 embeddable -------------------------------------------
echo "▸ Python 3.8.10 embeddable"
if [ ! -f "$CACHE/python-embed.zip" ]; then
    curl -fsSL -o "$CACHE/python-embed.zip" "$PYURL"
fi
"$PY" - "$CACHE/python-embed.zip" "$BUILD/python" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    z.extractall(sys.argv[2])
PY

# --- 2. Зависимости под cp38 / win_amd64 -----------------------------------
echo "▸ wheels (cp38, win_amd64)"
# pip не учитывает маркеры при --python-version — условные зависимости (exceptiongroup,
# colorama) перечисляем явно.
"$PY" -m pip download --quiet --disable-pip-version-check --dest "$CACHE/wheels" \
    --only-binary=:all: --platform win_amd64 --python-version 38 \
    --implementation cp --abi cp38 \
    "fastapi==0.115.6" "uvicorn==0.30.6" "pydantic==2.9.2" \
    "pystray==0.19.5" "pillow==10.4.0" \
    "exceptiongroup==1.2.2" "colorama==0.4.6"
"$PY" - "$CACHE/wheels" "$BUILD/python/Lib/site-packages" <<'PY'
import sys, zipfile, pathlib
dst = pathlib.Path(sys.argv[2]); dst.mkdir(parents=True, exist_ok=True)
wheels = sorted(pathlib.Path(sys.argv[1]).glob("*.whl"))
for whl in wheels:
    with zipfile.ZipFile(whl) as z:
        z.extractall(dst)
print("  распаковано wheels:", len(wheels))
PY

cat > "$BUILD/python/python38._pth" <<'EOF'
python38.zip
.
Lib\site-packages
..\app
import site
EOF

# --- 3. Приложение ----------------------------------------------------------
echo "▸ приложение"
cp -r "$REPO/backend/nekopool" "$BUILD/app/nekopool"
rm -rf "$BUILD/app/nekopool/__pycache__"
cp -r "$REPO/web" "$BUILD/web"
cp "$REPO"/docs/*.md "$BUILD/docs/"
cp "$REPO/CHANGELOG.md" "$BUILD/CHANGELOG.md"
cp "$REPO/assets/neko-pool.svg" "$BUILD/assets/neko-pool.svg"
cp "$REPO/windows/write_settings.py" "$BUILD/app/write_settings.py"
cat > "$BUILD/app/neko-pool.py" <<'EOF'
"""NekoPool launcher для Windows: pythonw neko-pool.py [app|tray|status|...]"""
import os
import sys

# python-embeddable с ._pth игнорирует каталог скрипта — добавляем его в sys.path сами
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from nekopool.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
EOF

# --- 4. Ядро sing-box (legacy Windows 7) ------------------------------------
echo "▸ ядро sing-box $SINGBOX_VER (legacy Windows 7)"
if [ ! -f "$CACHE/sing-box.exe" ]; then
    curl -fsSL -o "$CACHE/sing-box.zip" "$SINGBOX_URL"
    "$PY" - "$CACHE/sing-box.zip" "$CACHE/sing-box.exe" <<'PY'
import sys, zipfile, shutil
with zipfile.ZipFile(sys.argv[1]) as z:
    name = [n for n in z.namelist() if n.lower().endswith("sing-box.exe")][0]
    with z.open(name) as src, open(sys.argv[2], "wb") as dst:
        shutil.copyfileobj(src, dst)
    print("  извлечён:", name)
PY
fi
cp "$CACHE/sing-box.exe" "$BUILD/core/sing-box.exe"

# --- 5. NSIS -----------------------------------------------------------------
echo "▸ makensis"
makensis -V2 -DVERSION="$VERSION" -DSRC_DIR="$BUILD" \
    -DOUT_FILE="$DIST/NekoPool-Setup-${VERSION}.exe" "$REPO/windows/installer.nsi"

echo "✓ готово: $DIST/NekoPool-Setup-${VERSION}.exe"
ls -la "$DIST"/NekoPool-Setup-*.exe
