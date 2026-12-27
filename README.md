# NekoPool 🐱

Пульт и наблюдатель за VPN-пулом [proxy-pool](https://github.com/TemplarD/proxy-pool):
показывает, что происходит в пуле (история, чемпион, сервисы, LLM-пробы), **управляет** им
(подписки, активные member'ы, порт выхода, настройки), умеет **умно выбирать лучшую подписку
и ноду под сервис/сайт**, живёт в трее с окном настроек и отдаёт всё это агентам через MCP.

## Что умеет

- **Обзор**: чемпион (порт, EMA), счётчики за 24ч, sparkline задержек, матрица «member × сервис».
- **Хроника**: лента событий (champion / rescan / services / member) с фильтром.
- **Ноды**: все ноды подписок, фильтры по подписке/стране/поиску, статистика по странам и типам.
- **Скан нод**: покрытие сервисов (YouTube, Instagram, Twitch, Patreon, Boosty, TikTok) по нодам.
- **LLM**: активные пробы эндпоинтов — llama.cpp серверы Hermes, OpenRouter, TokenRouter и свои цели.
- **Пульт** (веб-вкладка + трей + MCP): подписки (файл/URL), добавление/удаление,
  авто-имя из имени файла/домена (top100.txt → `top100`, повторы → `top100-2`),
  массовое добавление списком (несколько адресов по одному в строке),
  число активных подписок, порт выхода (front_port), параметры пула, путь к HiddifyCli/ядру,
  запуск/остановка/перезапуск сервиса. URL-подписки: sing-box JSON, список ссылок
  `vless://…` или base64-список (конвертация через `HiddifyCli parse`).
- **Умный выбор**: для сервисов из `pool.json` и своих сайтов находит лучшую пару
  «подписка → нода» через Clash API delay-тесты, применяет селектор и маршрутизирует
  трафик через smart-фронт; собирает частые сайты из трафика.
- **Трей** (Linux GTK3): иконка с бейджем «готовы/всего:чемпион» (напр. `2/5:n1`),
  окно настроек с анимированной схемой пула: у рабочих нод — чип-флаг страны, адрес
  и пинг текущей ноды; плавная анимация, где **толщина линий = трафик** member'а
  (окно 20 с), а **число бегущих точек = число соединений**; вкладка «Статистика»
  как в вебе (чемпион, счётчики, sparkline members, сервисы, хроника, LLM-пробы,
  скан) с настраиваемыми блоками; порт выхода (front) настраивается и в трее;
  пинги/цвета в «Умном выборе»; на Windows — иконка в трее (pystray), настройки в веб-панели.
- **Исключения (bypass)**: `smart_bypass` — список хостов (`vk.com`, `*.userapi.com`),
  которые smart-фронт пускает **напрямую**, мимо пула. В вебе и трее — чипсы с ✕,
  добавление из строки ввода (через запятую/пробел/перенос) и редактор списком.
- **LLM-пробы**: цели (`probes.json`) настраиваются в веб-панели → «LLM»: добавить
  свой адрес (локальный llama.cpp/Ollama, провайдер, любой HTTP), удалить, сбросить
  к дефолтам, кнопка «Найти локальные» (скан 127.0.0.1: 8800–8810, 11434, 8000, 8080).
- **Частые сайты**: фильтр периода — пресеты от 10 сек до месяца и произвольный диапазон
  (календарь в вебе; история в `site_hit_log`, хранение 30 дней).
- **Язык**: ru/en для веба и трея (на лету), локализованные AppStream-метаданные и
  `.desktop` в `.deb`. (В control-файле .deb описание английское: Центр приложений
  Ubuntu портит кириллицу из control в «?», AppStream он для локальных .deb не читает.)
- **MCP-сервер** `neko-pool-mcp` (20 инструментов): агенты могут включать/выключать пул,
  менять настройки, добавлять подписки (в т.ч. списком), подбирать ноды, читать статус и логи.
- **Пакеты**: `.deb` для Ubuntu/Debian и Windows-установщик (NSIS, Windows 7+).

## Установка

### Linux: venv

```bash
git clone https://github.com/TemplarD/neko-pool && cd neko-pool
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/neko-pool app          # http://127.0.0.1:8790
.venv/bin/neko-pool tray         # иконка в трее + окно настроек (GTK3)
```

Требуется Python ≥ 3.10 (для трея — системный `python3-gi`/GTK3; `neko-pool tray` сам
перезапустится системным python3, если в venv нет PyGObject).

### Linux: .deb

```bash
./packaging/build_deb.sh          # → dist/neko-pool_<ver>_<arch>.deb
sudo dpkg -i dist/neko-pool_*.deb
neko-pool tray                    # или: systemctl --user enable --now neko-pool
```

Пакет ставит приложение в `/opt/neko-pool` (свой venv), `neko-pool` в `/usr/bin`,
.desktop, иконку, systemd user unit и автозапуск трея (`/etc/xdg/autostart`).

### Windows (7 / 10 / 11)

Сборка: `./windows/build_windows.sh` (нужны `makensis`, `curl`, python3) → `dist/NekoPool-Setup-<ver>.exe`.

Установщик ставит NekoPool в `%LOCALAPPDATA%\Programs\NekoPool` (без прав админа):
Python 3.8 embeddable + зависимости, веб-панель, трей (pystray) и ядро **sing-box**
(официальная сборка *legacy-windows-7*). Дополнительные компоненты:

- **Hiddify**: находит установленный Hiddify (Program Files / App Paths / реестр) или
  предлагает скачать и установить `Hiddify-Windows-Setup-x64.exe` в тихом режиме
  (`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`); путь сохраняется в настройки.
- **Автозапуск трея** при входе в Windows.
- Встроенный **супервизор пула** (членов пула поднимает сам `neko-pool app` через
  sing-box.exe — systemd на Windows не нужен).

### systemd (Linux, пользовательский юнит)

```bash
mkdir -p ~/.config/systemd/user
cp systemd/neko-pool.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now neko-pool.service
```

## Команды CLI

| Команда | Описание |
|---|---|
| `neko-pool app` | API + web-панель (:8790) + коллектор + пробы + умный выбор |
| `neko-pool tray` | трей и окно настроек (GTK3; Windows — pystray) |
| `neko-pool status` | краткая сводка в терминал |
| `neko-pool collect-once` | один проход коллектора |
| `neko-pool probes-once` | один проход LLM-проб |
| `neko-pool sub ls\|add NAME SRC\|rm NAME` | подписки (файл JSON или URL) |
| `neko-pool set KEY=VALUE …` | настройки приложения |
| `neko-pool pool state\|start\|stop\|restart\|apply` | сервис proxy-pool (apply = restart) |
| `neko-pool hiddify` | найденный HiddifyCli/ядро |
| `neko-pool smart targets\|pick NAME [--apply]\|assign T M N\|enable\|disable\|sites` | умный выбор |
| `neko-pool-mcp` | MCP-сервер (stdio) для агентов |

## Настройки

`~/.local/share/neko-pool/settings.json` (Linux) / `%LOCALAPPDATA%\neko-pool\settings.json` (Windows):

| ключ | смысл |
|---|---|
| `hiddify_bin` | путь к HiddifyCli / sing-box / mihomo (пусто = автопоиск) |
| `hiddify_app` | путь к GUI Hiddify (справочно) |
| `smart_enabled` | включён умный выбор (поднимает smart-фронт) |
| `smart_port` | порт smart-фронта (по умолчанию 12336) |
| `smart_interval_sec` | период перепроверки лучших нод (300) |
| `smart_top_k` | сколько кандидатов реально перепроверять (5) |
| `smart_auto_sites` | авто-изучение частых сайтов (true) |
| `auto_site_threshold` | обращений, после которых сайт «частый» (20) |
| `notifications`, `language` (ru/en), `theme`, `autostart` | прочее |

Параметры пула (в `pool.json`, меняются из «Пульт»/MCP): `front_port`, `check_interval_sec`,
`check_url`, `check_timeout_sec`, `service_check_interval_sec`, `services`, `members[].enabled`.

## Умный выбор: как работает

1. **Цели** (`smart_targets`): сервисы из `pool.json` (`youtube`, `instagram`, …) + свои сайты
   (имя, URL, домены для роутинга). Для известных сервисов домены встроены.
2. **Проба**: для каждой активной подписки (member) берутся кандидаты — прошлые победители →
   топ из `services-scan.json` → живой delay-скан; каждый кандидат проверяется через
   Clash API `GET /proxies/{node}/delay?url=<URL цели>`; лучший ms = лучшая нода.
3. **Назначение**: `PUT /proxies/proxy {"name": node}` на member'е + запись в `smart_assign`.
   Автовыбор избегает занятых членов и (если можно) чемпиона.
4. **Smart-фронт** (порт `smart_port`, SOCKS5/HTTP CONNECT/HTTP-прокси): по хосту из
   запроса находит цель по доменам и отправляет соединение на mixed-порт назначенного
   member'а; иначе — на чемпиона. Каждое обращение учитывается в `site_hits` (частые сайты).
5. **Раннер** раз в `smart_interval_sec` перепроверяет и переназначает; «Подобрать»
   в трее/вебе/MCP запускает подбор немедленно.

Ограничение: селектор `proxy` у member'а один на всех — назначение цели переключает его
для всего трафика этого member'а; поэтому цели распределяются по разным членам.

## API (кратко)

- `GET /api/status`, `/api/checks`, `/api/timeline`, `/api/nodes`, `/api/scan-coverage`,
  `/api/probes`, `/api/params` — наблюдение (как раньше).
- `GET /api/control/state`, `PUT /api/control/settings`, `POST /api/control/subscriptions`,
  `DELETE /api/control/subscriptions/{name}`, `POST /api/control/subscriptions/{name}/enabled`,
  `POST /api/control/active-count`, `POST /api/control/front-port`,
  `POST /api/control/pool-option`, `POST /api/control/service`, `GET /api/control/hiddify`.
- `GET /api/smart`, `POST /api/smart/enabled`, `POST/DELETE /api/smart/targets…`,
  `POST /api/smart/pick`, `POST /api/smart/assign`, `POST /api/smart/assign/clear`,
  `GET /api/smart/sites`, `POST /api/smart/reset-sites`.

Все POST/PUT/DELETE требуют заголовок `X-NekoPool-Client: 1` (CSRF-защита локального API).

## MCP для агентов

```
mcp_servers:
  neko-pool:
    command: /path/to/neko-pool/.venv/bin/neko-pool-mcp
    enabled: true
```

Инструменты: `pool_status`, `pool_control_state`, `pool_settings`, `pool_subscriptions`,
`pool_active_count`, `pool_front_port`, `pool_option`, `pool_service` (start/stop/restart),
`pool_hiddify`, `pool_smart`, `pool_smart_enabled`, `pool_smart_target`, `pool_smart_pick`,
`pool_smart_assign`, `pool_smart_sites`, `pool_smart_reset_sites`, `pool_probes`,
`pool_probes_run`, `pool_logs`, `pool_help`.

## Переменные окружения

| Переменная | По умолчанию | Смысл |
|---|---|---|
| `NEKOPOOL_POOL_STATE` | `~/.local/state/proxy-pool` | логи и снимки пула |
| `NEKOPOOL_POOL_DATA` | `~/.local/share/proxy-pool` | подписки и конфиги member'ов |
| `NEKOPOOL_DATA` | `~/.local/share/neko-pool` | своя БД и настройки |
| `NEKOPOOL_PORT` | `8790` | порт HTTP |
| `NEKOPOOL_POLL_INTERVAL` | `2.0` | период опроса коллектора, с |
| `NEKOPOOL_RETENTION_DAYS` | `90` | хранение сырых check-метрик |
| `NEKOPOOL_PROBE_INTERVAL` | `15.0` | период LLM-проб, с |
| `NEKOPOOL_PROBE_TIMEOUT` | `8.0` | таймаут одной пробы, с |
| `NEKOPOOL_SUPERVISOR` | — | `1` — включить встроенный супервизор пула (по умолчанию на Windows) |

## Совместимые ядра и клиенты

См. [docs/clients.md](docs/clients.md) — sing-box, HiddifyCli, Mihomo (Clash.Meta), Hiddify,
Clash Verge Rev, NekoRay/NekoBox, v2rayN, Karing и др.

## Тесты

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q
```

## Статус

v0.3.7 — анимация: ряд подписок в обычном режиме отцентрирован; переключатель
схемы — чипы «список / кольцо» (без крестика-выключателя); кольцевой режим по центру
окна: круг «Интернет» вписан в канву, подписи не выходят за него (R_net считается
по самых дальним подписям), кольца заполняются на полный круг (360°), внутри круга
мягкое пульсирующее свечение, уходит в фон к краю; скорость и объём трафика (≈ КБ/с,
КБ/окно, соединения) в углу; rich-подсказка на узле — статус, активная нода (тег),
страна/тип/адрес. Windows: pystray-трей под Wine стартует без ошибок (проверено).

v0.3.6 — анимация: узлы-подписки крупнее (+20%), размер адаптируется к количеству
(5–9 крупные, 100/1000 — мелкие точки, k_n = sqrt(14/n)); ширины подписей меряются
реально через Cairo text_extents — имена больше не наезжают друг на друга (1D-расталкивание
по кластерам); второй режим анимации «кольцо» (переключатель над анимацией): вход в
центре, подписки по кольцам (заполняются внутренние, затем следующие), интернет —
внешним кругом; сохраняется в settings.json (anim_mode). Windows-сборка: фикс
Python 3.8 (Optional[...] вместо X | None в роутах FastAPI) — проверено под Wine.

v0.3.5 — мягкое расталкивание в анимации: кластеры member'ов (круг, имя, чип+пинг,
адрес) и бейджи smart-сервисов расходятся с марджинами от наложений, при плотной
раскладке масштаб подбирается сам (k), рамка у поля ввода подписки в трее.

v0.3.4 — канва снова заполняет всё поле (масштабируются только элементы, без
«сжатой» картинки), под-вкладки-группы в «Статистике» (чипы переносятся строками),
LLM-пробы показывают только настроенные цели + редактор «Цели…»/«Найти локальные»
в трее, зелёные заголовки секций (трей+веб), рамка у полей ввода в вебе, «планшетный»
режим настроек (подпись сверху, поле на всю ширину), подсказка «данные с …» у частых
сайтов, проверена совместимость с mihomo (Clash.Meta) как ядром.

v0.3.3 — адаптивная анимация (масштабируется под окно) и адаптивные настройки
(1/2/3 колонки), подсказки в настройках (ru/en), фильтр периода «Частых сайтов»
(пресеты + календарь), исключения-чипсы с ✕ и редактором списка, настраиваемые цели
LLM-проб (CRUD в вебе + автопоиск локальных серверов), выделение имён в статистике,
зебра в списках, пинги на бейджах умного выбора, баннер «не применено», фикс 422 в
веб-пульте (Content-Type), 79 тестов.

v0.3.2 — плавная анимация с трафиком и числом соединений, front-порт в трее,
исключения smart-фронта (bypass), пинги/цвета в умном выборе, надёжнее выбор нод
(перебор кандидатов + второй шанс), фикс гонки при смене языка, WAL в SQLite
(меньше «database is locked» и фризов), фоновый опрос API в трее, английский
control-Description для Центра приложений.

v0.3.1 — URL-подписки (список ссылок/base64), авто-имена, массовое добавление, i18n ru/en
(веб+трей), вкладка «Статистика» в трее, флаг/адрес/пинг ноды в анимации, бейдж трея,
локализация .deb (AppStream), переключатель встроенного супервизора.

v0.3.0 — пульт управления, умный выбор, трей + окно настроек, MCP, .deb, Windows-установщик.
73 теста.
