#!/usr/bin/env bash
# Сборка .deb-пакета NekoPool.
#
# Требует: dpkg-deb, /usr/bin/python3 (с venv), сеть для pip (fastapi/uvicorn).
# Пакет собирается под Python текущей системы (/usr/bin/python3) и её архитектуру.
#
#   ./packaging/build_deb.sh            → dist/neko-pool_<ver>_<arch>.deb
#
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-/usr/bin/python3}"
ARCH="$(dpkg --print-architecture)"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$REPO/pyproject.toml" | head -1)"
PYSHORT="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
PYMAJ="$("$PY" -c 'import sys; print(sys.version_info[0])')"
PYMINOR="$("$PY" -c 'import sys; print(sys.version_info[1] + 1)')"

STAGE="$REPO/packaging/.build/neko-pool_${VERSION}_${ARCH}"
DIST="$REPO/dist"

echo "▸ NekoPool $VERSION → .deb ($ARCH, python$PYSHORT)"
rm -rf "$STAGE" "$DIST/neko-pool_${VERSION}_${ARCH}.deb"
mkdir -p "$STAGE/DEBIAN" "$STAGE/opt/neko-pool" \
         "$STAGE/usr/bin" "$STAGE/usr/share/applications" \
         "$STAGE/usr/share/metainfo" \
         "$STAGE/usr/share/icons/hicolor/scalable/apps" \
         "$STAGE/usr/share/neko-pool" "$STAGE/usr/lib/systemd/user" \
         "$STAGE/etc/xdg/autostart"

# 1. Изолированный venv с пакетом и зависимостями
"$PY" -m venv "$STAGE/opt/neko-pool/venv"
"$STAGE/opt/neko-pool/venv/bin/pip" install --quiet --disable-pip-version-check \
    "$REPO"

# 2. Чиним shebang'и скриптов venv (создавались для staging-пути)
grep -rlI -- "$STAGE" "$STAGE/opt/neko-pool/venv/bin" 2>/dev/null | while read -r f; do
    sed -i "s|$STAGE||g" "$f"
done

# 3. web-ассеты и иконка
cp -r "$REPO/web" "$STAGE/opt/neko-pool/web"
# 3a. документация (вкладка «Помощь»: справка + лог изменений)
mkdir -p "$STAGE/opt/neko-pool/docs"
cp "$REPO"/docs/*.md "$STAGE/opt/neko-pool/docs/"
cp "$REPO/CHANGELOG.md" "$STAGE/opt/neko-pool/CHANGELOG.md"
install -m 644 "$REPO/assets/neko-pool.svg" "$STAGE/usr/share/icons/hicolor/scalable/apps/neko-pool.svg"
install -m 644 "$REPO/assets/neko-pool.svg" "$STAGE/usr/share/neko-pool/neko-pool.svg"

# 4. Обёртка CLI
cat > "$STAGE/usr/bin/neko-pool" <<'EOF'
#!/bin/sh
export NEKOPOOL_WEB_DIR="${NEKOPOOL_WEB_DIR:-/opt/neko-pool/web}"
exec /opt/neko-pool/venv/bin/neko-pool "$@"
EOF
chmod 755 "$STAGE/usr/bin/neko-pool"

# 5. Desktop, автозапуск трея, systemd user unit
install -m 644 "$REPO/packaging/files/neko-pool.desktop" "$STAGE/usr/share/applications/"
install -m 644 "$REPO/packaging/files/io.github.templard.NekoPool.metainfo.xml" "$STAGE/usr/share/metainfo/"
install -m 644 "$REPO/packaging/files/neko-pool-tray.desktop" "$STAGE/etc/xdg/autostart/"
install -m 644 "$REPO/packaging/files/neko-pool.service" "$STAGE/usr/lib/systemd/user/"

# 6. DEBIAN/control
INSTALLED_KB="$("$PY" - <<PY
import os
total = 0
for root, _dirs, files in os.walk("$STAGE"):
    for fn in files:
        try:
            total += os.path.getsize(os.path.join(root, fn))
        except OSError:
            pass
print(max(1, total // 1024))
PY
)"

cat > "$STAGE/DEBIAN/control" <<EOF
Package: neko-pool
Version: $VERSION
Section: net
Priority: optional
Architecture: $ARCH
Installed-Size: $INSTALLED_KB
Depends: python3 (>= $PYSHORT), python3 (<< $PYMAJ.$PYMINOR), python3-gi, gir1.2-gtk-3.0, libayatana-appindicator3-1 | gir1.2-appindicator3-0.1
Recommends: fonts-dejavu-core
Suggests: hiddify, sing-box
Maintainer: TemplarD <85034279+TemplarD@users.noreply.github.com>
Homepage: https://github.com/TemplarD/neko-pool
Description: NekoPool - VPN pool control panel and watcher
 Web panel and tray for a local proxy pool (proxy-pool): champion/failover,
 subscriptions (file or URL, bulk add), active members, smart selection of the
 best node per service or site (pool.json targets + custom sites + frequent
 sites), LLM probes (llama.cpp / OpenRouter / TokenRouter), history and event
 timeline. Includes the neko-pool-mcp server for agent control.
EOF

# 7. postinst постинстал
cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
fi
cat <<'MSG'
NekoPool установлен.
  • трей и окно настроек:        neko-pool tray   (автозапуск — через настройки трея)
  • сервер/веб-панель :8790:     systemctl --user enable --now neko-pool
  • CLI:                         neko-pool help
  • MCP для агентов:             neko-pool-mcp
Для запуска пула нужен HiddifyCli (Hiddify) — путь задаётся в окне «Настройки».
MSG
EOF
chmod 755 "$STAGE/DEBIAN/postinst"

# 8. Сборка
mkdir -p "$DIST"
dpkg-deb --build --root-owner-group "$STAGE" "$DIST/neko-pool_${VERSION}_${ARCH}.deb"
echo "✓ готово: $DIST/neko-pool_${VERSION}_${ARCH}.deb"
