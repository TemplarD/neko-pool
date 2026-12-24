# NekoPool для Windows

Установщик `NekoPool-Setup-<ver>.exe` (NSIS, Unicode). Работает на Windows 7 SP1+, 10, 11.

## Что внутри

- **Python 3.8.10 embeddable** (последняя ветка Python для Windows 7) + зависимости
  (fastapi, uvicorn, pydantic, pystray, Pillow, …) — ничего доустанавливать не нужно.
- **NekoPool**: веб-панель (:8790), MCP-сервер (`neko-pool-mcp`), встроенный
  супервизор пула (`nekopool.pool_supervisor`), трей (`pystray`).
- **Ядро sing-box** — официальная сборка `legacy-windows-7` (кладётся в `core\sing-box.exe`).
- Веб-интерфейс и иконка.

## Установка

Запустите установщик (права администратора не нужны, ставится в
`%LOCALAPPDATA%\Programs\NekoPool`). Компоненты:

1. **NekoPool** (обязательно) — файлы, ярлыки в меню «Пуск», запись в «Удаление программ».
2. **Ядро sing-box (Windows 7+, рекомендуется)** — `core\sing-box.exe`.
3. **Hiddify: найти установленный или скачать** — ищет Hiddify (`Program Files\Hiddify`,
   `%LOCALAPPDATA%\Programs\Hiddify`, App Paths реестра). Если не найден — предлагает
   скачать `Hiddify-Windows-Setup-x64.exe` (GitHub releases, ~51 МБ) и установить тихо
   (`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-`). Найденный путь сохраняется в
   `%LOCALAPPDATA%\neko-pool\settings.json` (`hiddify_bin`/`hiddify_app`).
4. **Автозапуск трея** — `HKCU\...\Run\NekoPool` → `pythonw.exe neko-pool.py tray`.

После установки (галочка на финише) запускается трей: иконка в области уведомлений,
клик — открыть веб-панель `http://127.0.0.1:8790` (вкладка «Пульт» — все настройки).
Если API ещё не поднят, трей сам запускает `neko-pool app` в фоне
(`pythonw.exe -m nekopool app` без окна консоли).

## Как это работает на Windows

- Данные: `%LOCALAPPDATA%\neko-pool` (настройки, история) и `%LOCALAPPDATA%\proxy-pool`
  (`pool.json`, `members\`, состояние).
- Встроенный **супервизор** (`nekopool/pool_supervisor.py`) заменяет Linux-сервис
  proxy-pool: запускает членов пула через `sing-box.exe run -c ... -D ...` (или
  HiddifyCli.exe, если он есть), проверяет живой трафик, пишет `champion.json`,
  держит TCP-фронт на `front_port` (12335) и делает rescan через Clash API.
- Умный выбор и smart-фронт (`smart_port`, 12336) работают так же, как на Linux.

## Сборка установщика (на Linux)

```bash
sudo apt install nsis        # makensis
./windows/build_windows.sh   # → dist/NekoPool-Setup-<ver>.exe
```

Скрипт:

1. качает `python-3.8.10-embed-amd64.zip` (кеш в `windows/.build/cache`);
2. качает wheels под `cp38 / win_amd64` (`fastapi 0.115.6`, `uvicorn 0.30.6`,
   `pydantic 2.9.2`, `pystray 0.19.5`, `pillow 10.4.0`, `exceptiongroup`, `colorama` —
   условные зависимости pip при `--python-version` не учитывает, поэтому они явно);
3. собирает `windows/.build/{python,app,web,assets,core}`;
4. качает `sing-box-<ver>-windows-amd64-legacy-windows-7.zip`, достаёт `sing-box.exe`;
5. запускает `makensis windows/installer.nsi`.

Переменные: `SINGBOX_VER` (по умолчанию 1.14.11), `PYTHON` (по умолчанию `/usr/bin/python3`).

## Ограничения и что не проверено

- Установщик **не запускался на реальной Windows** (сборка и структура проверены на Linux:
  PE-заголовок NSIS, состав файлов через `7z`, наличие всех wheel'ов). Wine в окружении
  сборки не завёлся.
- Hiddify не публикует CLI для Windows (`hiddify-lib-windows-amd64` — это библиотека),
  поэтому ядром по умолчанию идёт **sing-box.exe**; если в папке Hiddify найдётся
  `HiddifyCli.exe`, установщик предпочтёт его.
- `Hiddify-Setup.exe` качается с GitHub при установке — нужен интернет; при неудаче
  установщик сообщит и продолжит без Hiddify.
- Автозапуск и трей — только для текущего пользователя (установка без прав админа).
