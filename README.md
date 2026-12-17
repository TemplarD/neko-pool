# NekoPool 🐱

Наблюдатель за VPN-пулом [proxy-pool](https://github.com/TemplarD) — отдельное лёгкое приложение,
которое не вмешивается в работу пула, а только читает его состояние и строит историю:
метрики нод, смены чемпиона, rescan'ы, покрытие сервисов по нодам и ошибки member'ов.

## Что показывает

- **Обзор**: текущий чемпион (порт, EMA-задержка), счётчики за 24ч (смены чемпиона, rescan'ы,
  исчерпанные member'ы, ноды, подписки), sparkline-графики задержек по каждому member'у,
  тепловая матрица «member × сервис».
- **Хроника**: единая лента событий (champion / rescan / services / member) с фильтром по типу и периоду.
- **Ноды**: все ноды из всех подписок с фильтром по подписке, стране и поиску по тегу/серверу;
  статистика по странам, типам и подпискам.
- **Скан нод**: покрытие сервисов (YouTube, Instagram, Twitch, Patreon, Boosty, TikTok) по нодам —
  сколько нод доступно для каждого сервиса, средний ms; ошибки member'ов sing-box с тегом ноды.
- **LLM**: активные пробы эндпоинтов — локальные серверы Hermes (llama.cpp), OpenRouter,
  TokenRouter и свои цели: жив/мёртв, задержка ms, HTTP-код, sparkline за 24ч.
- **Подписки**: источники (файл/URL), количество нод, время последнего обновления.
- **Параметры**: сводка конфигурации, источников и pool.json.

Все таблицы интерактивные: клик по заголовку — сортировка (числа учитываются как числа),
в длинных таблицах (хроника, ошибки) — фильтер по тексту и sticky-шапка.

## Архитектура

```
proxy-pool (существует)          NekoPool (наблюдатель)
  manager.log        ──tail──▶  коллектор ──▶ SQLite (история)
  member-*.log       ──tail──▶    │
  services.json       ──mtime──▶   ├──▶ FastAPI (read-only JSON API)
  services-scan.json  ──mtime──▶   │
  members/*.json      ──mtime──▶   └──▶ статическая web-панель (vanilla JS)
```

Коллектор только **читает** состояние пула — ничего не меняет и не перезапускает.
SQLite пишется пачками, ретенция настраивается.

## Установка

```bash
git clone https://github.com/TemplarD/neko-pool && cd neko-pool
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/neko-pool app          # http://127.0.0.1:8790
```

Требуется Python ≥ 3.10. Личные данные не используются: все пути резолвятся
через `Path.home()` и переменные окружения.

### Команды

| Команда | Описание |
|---|---|
| `neko-pool app` | API + web-панель на порту 8790 |
| `neko-pool status` | краткая сводка из БД |
| `neko-pool collect-once` | один проход коллектора (для cron/timer) |
| `neko-pool probes-once` | один проход LLM-проб (для cron/timer) |

### Настройка через окружение

| Переменная | По умолчанию | Смысл |
|---|---|---|
| `NEKOPOOL_POOL_STATE` | `~/.local/state/proxy-pool` | логи и снимки пула |
| `NEKOPOOL_POOL_DATA` | `~/.local/share/proxy-pool` | подписки и конфиги member'ов |
| `NEKOPOOL_DATA` | `~/.local/share/neko-pool` | своя БД приложения |
| `NEKOPOOL_PORT` | `8790` | порт HTTP |
| `NEKOPOOL_POLL_INTERVAL` | `2.0` | период опроса, с |
| `NEKOPOOL_RETENTION_DAYS` | `90` | хранение сырых check-метрик |
| `NEKOPOOL_PROBE_INTERVAL` | `15.0` | период LLM-проб, с |
| `NEKOPOOL_PROBE_TIMEOUT` | `8.0` | таймаут одной пробы, с |

### LLM-пробы и свои цели

По умолчанию пробуются: локальные llama.cpp серверы Hermes (`:8801/health`, `:8805/health`),
OpenRouter и TokenRouter (публичные `/v1/models` — могут отвечать 401 без ключа, это считается
«жив»: любой HTTP-ответ = эндпоинт доступен, код сохраняется в БД).

Свой список целей — файл `~/.local/share/neko-pool/probes.json` (переопределяет дефолты):

```json
[
  {"name": "llama-secgemma", "kind": "hermes-local", "url": "http://127.0.0.1:8801/health"},
  {"name": "openrouter", "kind": "llm-provider", "url": "https://openrouter.ai/api/v1/models"},
  {"name": "мой-сервер", "kind": "custom", "url": "https://example.com/health"}
]
```

### systemd (пользовательский юнит)

```bash
mkdir -p ~/.config/systemd/user
cp systemd/neko-pool.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now neko-pool.service
```

## Тесты

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q
```

## Идеи: подбор нод под сервис

Глубокий скан (`services-scan.json`) меряет задержки до каждого сервиса с каждой ноды.
На этом строится «маршрутизация по сервисам»:

- **Тепловая карта «нода × сервис»** — какие ноды тянут YouTube/Instagram/Twitch/Patreon/Boosty/TikTok
  быстрее всего; сразу видно, где сервис заблокирован на уровне ноды (ms = null).
- **Топ-N нод по сервису** — для каждого сервиса выбираются самые быстрые ноды;
  можно отдавать их в отдельные исходящие группы пула (per-service routing).
- **Эвристика «сервис → страна»** — если у сервиса системно лучше отвечает регион,
  коллектор подсказывает, к каким member'ам привязать трафик этого сервиса.
- **Аномалии скана** — нода, у которой внезапно пропал один сервис при живых остальных,
  помечается как «капризная» и не попадает в топ без ручной проверки.

## Статус

v0.2.0 — MVP + LLM-пробы (llama.cpp / OpenRouter / TokenRouter / свои цели) + интерактивные
таблицы (сортировка по клику, текстовый фильтр, sticky-шапка). 31 тест.
