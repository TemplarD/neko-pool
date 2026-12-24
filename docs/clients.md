# Совместимые ядра и клиенты

NekoPool работает не только с HiddifyCli. Пул строится на **sing-box-совместимых конфигах**
(mixed-inbound + selector `proxy` + `experimental.clash_api`), поэтому в качестве ядра
member'а подходит любой бинарник, понимающий такой конфиг и имеющий Clash API
(`/proxies`, `/proxies/{node}/delay`).

## Ядра (запускает супервизор/менеджер)

| Ядро | Команда запуска | Clash API | Заметки |
|---|---|---|---|
| **HiddifyCli** (sing-box fork) | `HiddifyCli srun -c cfg -D dir` | ✓ | проверено, `/opt/hiddify/HiddifyCli` (Linux), входит в Hiddify Debian/AppImage |
| **sing-box** (SagerNet) | `sing-box run -c cfg -D dir` | ✓ | есть сборки под Windows (в т.ч. `legacy-windows-7`), macOS, Linux, Android |
| **Mihomo** (Clash.Meta) | `mihomo -f cfg -d dir` | ✓ | понимает Clash YAML; наш формат — sing-box JSON, поэтому нужен sing-box-совместимый конфиг |
| Xray-core (v2rayN и др.) | `xray run -c cfg` | — (gRPC API) | напрямую не поддержан: другой формат и нет Clash API |

Выбор ядра — настройка `hiddify_bin` (путь к бинарнику). Супервизор определяет команду
по имени файла: `*hiddifycli*` → `srun`, `*mihomo*`/`*clash*` → `-f`, иначе → `run`
(sing-box). На Linux менеджер `proxy-pool-manager` исторически запускает HiddifyCli;
встроенный супервизор (`NEKOPOOL_SUPERVISOR=1`, на Windows — всегда) поддерживает все три.

## Клиенты-источники профилей/подписок

NekoPool умеет брать подписки двумя способами: файл sing-box JSON или URL
(скачивается `HiddifyCli build -c <url>` и сохраняется как локальный JSON).

| Клиент | Платформы | Где взять готовый sing-box JSON / подписку |
|---|---|---|
| **Hiddify** (hiddify-app) | Windows, Linux, macOS, Android, iOS | Linux: `~/.local/share/app.hiddify.com/configs/*.json` — готовые конфиги профилей; на Windows установщик NekoPool находит Hiddify и запоминает путь |
| **Clash Verge Rev** | Windows, macOS, Linux | экспорт профиля; подписки Clash YAML |
| **NekoRay / NekoBox** | Windows, Linux, Android | профили в JSON/подписки |
| **v2rayN** | Windows | подписки (base64-список ссылок) — URL-подписка подходит |
| **Karing** | Windows, Android, iOS, macOS | подписки sing-box-совместимые |
| **Throne** (ex-Nekoray) | Windows, Linux | sing-box ядро «под капотом» |
| **Mihomo Party / FlClash** | Windows, macOS, Linux, Android | Clash/Mihomo-профили |
| **Streisand** | iOS | sing-box ядро |

Типовые форматы подписок:

- **sing-box JSON** (Hiddify, Karing, Throne) — берётся напрямую как файл-источник.
- **Список ссылок vless://, vmess://, trojan://, ss://, hysteria2://** (base64) — URL-подписка:
  NekoPool вызывает `HiddifyCli build -c <url>` (он умеет парсить ссылки) и получает JSON.
- **Clash YAML** — не нативный формат NekoPool; конвертируйте через Hiddify/Clash или
  укажите в качестве ядра Mihomo с Clash-конфигом (не покрыто текущим билдером конфигов).

## Как использовать другой клиент

1. Установите клиент-источник (например, Hiddify) и добавьте в него подписку.
2. В NekoPool (трей → «Подписки» / веб «Пульт» / MCP `pool_subscriptions add`) укажите
   имя и путь к JSON-конфигу профиля (или URL подписки).
3. Ядро для запуска member'ов — путь к `HiddifyCli`/`sing-box`/`mihomo` в настройке
   `hiddify_bin` (или автопоиск).

## Что уже проверено

- HiddifyCli 5.9.15 (Ubuntu 24.04, `/opt/hiddify/HiddifyCli`) — пул 5 подписок.
- sing-box 1.14.11 (legacy-windows-7) — в Windows-установщике NekoPool.
- Формат конфигов member'ов совместим с sing-box 1.11+ (`route.rules` с `action: sniff`,
  `experimental.clash_api`).
