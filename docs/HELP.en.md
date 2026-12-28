# NekoPool — Help

This document is shown by the "Help" button on the Help tab (tray and web panel).
Russian version — `HELP.md`.

---

## 1. About

**NekoPool** is the control panel and observer for the [proxy-pool](https://github.com/TemplarD/proxy-pool)
VPN pool. The pool keeps several subscriptions (node sources), continuously checks
nodes and services through each of them and routes application traffic via the best
"subscription → node" pair (called the **champion**).

NekoPool shows what is going on in the pool and lets you control it:

- a live pool diagram (animated "list" and "ring" modes, or a text mode);
- statistics: champion, counters, latencies, services, event timeline, LLM probes,
  node scan;
- subscriptions: files and URLs, bulk add (list), auto-names, active subscription
  count, front port;
- **smart pick**: best "subscription → node" pair per service/site, a separate
  smart front with routing and bypass exceptions;
- pool and app settings, history/log size limits, and the way the pool manager is
  run — **systemd service** or **built-in supervisor**;
- tray (Linux GTK3, Windows pystray), web panel and an MCP server for agents.

Version and repository links are on the Help tab → About.

---

## 2. How it works

### 2.1. Pool, subscriptions, members, nodes

- **Subscription** — a node source: a file (sing-box JSON, a list of `vless://…`
  links, base64 list) or a URL. URL subscriptions are converted by the core
  (`HiddifyCli parse`).
- **Member** — a running core instance (sing-box/HiddifyCli or mihomo) for one
  subscription, with its own local Clash API. The pool polls it to learn node
  latencies.
- **Active subscriptions** — how many subscriptions are kept running at once (0…N).
  The rest are just stored.
- **Champion** — the member with the best (lowest) latency to the check URL; apps
  send traffic through its **front port** (default `12335`).
- **Services** — targets from `pool.json` (YouTube, Instagram, Telegram, …): the
  pool checks service availability through every node.

### 2.2. Smart pick

- **Targets** — services from `pool.json` plus your own sites (domains/hosts).
  Every `smart_interval_sec` the top-K candidates across all subscriptions are
  delay-tested through the Clash API, the best "member → node" pair is selected,
  the member selector is switched and the target is routed to the smart front.
- **Smart front** (port `smart_port`, default `12336`) — a local HTTP proxy:
  it maps Host to a target, uses the assigned member:node and proxies traffic.
  Unknown hosts go through the champion.
- **Bypass** — hosts (`vk.com`, `*.userapi.com`) that the smart front sends
  directly, bypassing the pool.
- **Frequent sites** — built from smart front hits (host, hit count, client app
  detected via /proc); one click turns a site into a target. A removed service
  target stays hidden until you add it again with the same name.

### 2.3. Traffic and connections

- The canvas counts bytes and connections per member in real time: line thickness
  = traffic (20 s window), moving dots = connections.
- Next to speed the **traffic volume for a period** is shown — number of days is
  set in settings ("Traffic period, days", 1…365). Daily totals live in the
  `traffic_daily` table (UTC days) and are pruned with history.

### 2.4. LLM probes

Probe targets (`probes.json`): local Hermes llama.cpp servers, OpenRouter,
TokenRouter and custom HTTP endpoints. Probes show availability, latency and
success/failure streaks. The web panel has a target editor and "Find local".

### 2.5. History, DB and logs

- `history.db` (SQLite, WAL) stores checks, probes, hits and traffic. Live views
  read fast `latest_*` tables, so they do not depend on history size.
- **History limit, MB** — when exceeded the oldest rows are deleted, then VACUUM.
  0 = unlimited.
- **Log limit, MB** — every pool `*.log` file is trimmed (old records are replaced
  by new ones). 0 = unlimited.
- Current DB/log sizes are shown in settings (refreshed rarely).

### 2.6. Pool service or built-in supervisor

Two mutually exclusive ways to keep `proxy-pool-manager` running:

| | Pool service (systemd --user) | Built-in supervisor |
|---|---|---|
| Process owner | systemd, unit `proxy-pool.service` | NekoPool (tray/app) |
| Lives without tray | yes | no |
| Autostart on login | yes (when enabled) | while tray runs with the checkbox |
| Restart on crash | systemd | supervisor |
| Windows | not available | always used |

Settings buttons: "Install service" / "Remove service" / "Enable" ↔ "Disable".
Indicators next to the animation ("● service" / "● supervisor") show which one is
actually running.

---

## 3. Controls

### 3.1. Overview

- **Animation**: pool diagram. Two modes — "list" (subscriptions in a row, entry
  on the left, internet on the right) and "ring" (entry in the centre,
  subscriptions on rings, internet as the outer circle). Switch with the chips
  under the title.
- **On a node**: subscription name, status circle (colour = state), active node
  (tag), country flag/type/address and ping. Line thickness = traffic, dots =
  connections.
- **Smart badges** under a subscription: smart targets pinned to this node, with
  ping.
- **Drag subscriptions** anywhere over the field: connecting threads bend after
  the node and it springs back gently when released. Nodes drift slightly all the
  time (preferred spot + sway + repulsion), so renamed/reloaded data never makes
  the layout jump.
- **Ring**: nodes with traffic/connections get priority and move to inner rings;
  idle "red" nodes are pushed outward; priorities use hysteresis to avoid jitter.
- **Speed/traffic**: `≈ speed · volume/window · conns: N · for D days: X` at the
  bottom left.
- **Mode indicators** to the right of the animation: "● service" / "● supervisor".
- **Text mode** ("Text overview mode" setting): a plain table of subscriptions,
  statuses, active nodes and smart targets for weak PCs, no animation.

### 3.2. Statistics

Blocks (toggleable in settings): champion, counters, members, services, event
timeline, LLM probes, node scan. Sub-tab chips wrap onto new lines.

### 3.3. Subscriptions

- Add a subscription: a file path or a URL. **Bulk**: one address per line.
  Auto-name from file/domain (`top100.txt` → `top100`, duplicates → `top100-2`).
- Subscriptions table: name, source (link), nodes, status; remove.
- **Active subscriptions** — how many members to keep.
- **Front port** — where applications should connect.
- The "Apply" button restarts the pool with the new parameters.

### 3.4. Smart pick

- Targets: services and sites, status, best node, assignment; add/remove (any
  target can be removed; a service from `pool.json` becomes hidden and stays
  hidden until you add it again).
- **Frequent sites**: hosts by hit count, client app, period filter; the ⚙ button
  jumps to the history limit; add a site as a target in one click.
- **Bypass exceptions**: chips with ✕ + input field and list editor.
- **Smart front**: enable/disable, port; hint on pointing apps to it.

### 3.5. Settings

Everything is grouped into subcategories:

- **Checks** (pool): check interval and timeout, check URL, service check period.
- **Output**: front port.
- **Hiddify**: core path (HiddifyCli / sing-box.exe), auto-detect.
- **Smart pick**: interval, top-K, "frequent site" threshold.
- **Interface**: language, notifications, text mode.
- **Tray and statistics**: autostart, built-in supervisor, stats period/refresh,
  Statistics tab blocks.
- **Storage and traffic**: history limit, log limit, traffic period (days),
  current sizes.
- **Pool service (systemd --user)**: install/remove/enable.

The shared **"Save changes"** button is always at the bottom right, outside the
scroll area — it saves both pool parameters and app settings. Every item has a
tooltip.

### 3.6. Help

- "About": version, purpose, repository link.
- **"Changelog"** — a window with `CHANGELOG.md`.
- **"Help"** — this document in a window.

### 3.7. CLI, API and MCP (briefly)

```bash
neko-pool app                 # web panel http://127.0.0.1:8790
neko-pool tray                # tray + window (GTK3)
neko-pool status | subs | smart ...   # see neko-pool --help
```

The `neko-pool-mcp` MCP server exposes status, subscriptions, settings and smart
pick tools to agents. Web API — `http://127.0.0.1:8790/api/...`.

---

## 4. FAQ

- **A site does not open through the pool** — check that the app points to the
  front port (12335) or the smart port (12336) for smart routing; that the
  champion is alive; that the service is not in bypass; that nodes see the service
  (node scan / services).
- **The pool stops by itself / does not start** — enable only one of: the service
  ("Enable" button) or the supervisor; the indicators next to the animation show
  which one works.
- **Low disk space** — set history and log limits; current sizes are shown in
  settings.
- **Animation is slow** — turn on "Text overview mode".
- **Where are the logs** — data directory (`~/.local/share/proxy-pool/` on Linux),
  `manager.log`, `member-*.log`.
