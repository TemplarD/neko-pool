"""Умный выбор: сервис/сайт → лучшая нода и подписка.

- smart_targets: цели (сервисы из pool.json + свои сайты) с URL для пробы и hosts для роутинга
- проба: Clash API member'ов — delay-тест нод с URL цели (минимальный ms = лучшая)
- smart_best: лучшая нода по каждому member'у, smart_assign: применённое назначение
- site_hits: частота сайтов (пишет smart-фронт)
- применение: PUT /proxies/proxy {"name": node} на выбранном member'е
"""
from __future__ import annotations

import fnmatch
import json
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import config, control

#: Домены известных сервисов (для роутинга «сервис → member»)
SERVICE_HOSTS = {
    "youtube": ["youtube.com", "youtu.be", "googlevideo.com", "ytimg.com", "ggpht.com",
                "youtubei.googleapis.com", "youtube-nocookie.com"],
    "instagram": ["instagram.com", "cdninstagram.com", "facebook.com", "fbcdn.net", "fbsbx.com"],
    "twitch": ["twitch.tv", "ttvnw.net", "jtvnw.net", "twitchcdn.net", "ext-twitch.tv"],
    "patreon": ["patreon.com", "patreonusercontent.com"],
    "boosty": ["boosty.to", "boosty.to"],
    "tiktok": ["tiktok.com", "tiktokcdn.com", "tiktokv.com", "byteoversea.com", "musical.ly"],
    "telegram": ["telegram.org", "t.me", "telegram.me", "telesco.pe", "cdn-telegram.org"],
    "discord": ["discord.com", "discord.gg", "discordapp.com", "discordapp.net"],
    "twitter": ["twitter.com", "x.com", "twimg.com"],
    "x": ["twitter.com", "x.com", "twimg.com"],
    "openai": ["openai.com", "chatgpt.com", "oaistatic.com", "oaiusercontent.com"],
    "claude": ["claude.ai", "anthropic.com"],
    "github": ["github.com", "githubusercontent.com"],
    "spotify": ["spotify.com", "scdn.co", "spotifycdn.com"],
    "netflix": ["netflix.com", "nflxvideo.net", "nflximg.net"],
}

#: Опорный URL для «живого» скана нод (когда нет кэша глубокого скана)
ALIVE_URL = "https://www.gstatic.com/generate_204"
ALIVE_TTL = 3600.0


class SmartError(Exception):
    """Ошибка умного выбора."""


# ---------------- цели ----------------

def hosts_from_url(url: str) -> list[str]:
    """youtube.com из https://www.youtube.com → ['youtube.com', 'www.youtube.com']."""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        host = ""
    if not host:
        return []
    parts = host.split(".")
    base = ".".join(parts[-2:]) if len(parts) >= 2 else host
    return sorted({base, host}) if base != host else [host]


def _target_hosts(name: str, url: str) -> list[str]:
    return SERVICE_HOSTS.get(name) or hosts_from_url(url)


def ensure_targets(conn) -> None:
    """Добавить/обновить цели из pool.json['services'] (кроме скрытых пользователем)."""
    pool = control.load_pool()
    try:
        hidden = {r["name"] for r in conn.execute("SELECT name FROM smart_hidden").fetchall()}
    except Exception:
        hidden = set()
    for svc in pool.get("services") or []:
        if not isinstance(svc, dict):
            continue
        name = str(svc.get("name") or "").strip().lower()
        url = str(svc.get("url") or "").strip()
        if not name or not url or name in hidden:
            continue
        hosts = ",".join(_target_hosts(name, url))
        row = conn.execute("SELECT hosts FROM smart_targets WHERE name=?", (name,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO smart_targets(name,url,hosts,kind,enabled,ts) VALUES(?,?,?,?,1,?)",
                (name, url, hosts, "service", time.time()))
        elif not (row["hosts"] or "").strip() or row["hosts"] != hosts:
            conn.execute("UPDATE smart_targets SET hosts=?, url=? WHERE name=?", (hosts, url, name))
    conn.commit()


def list_targets(conn) -> list[dict]:
    rows = conn.execute("""
        SELECT t.name, t.url, t.hosts, t.kind, t.enabled, t.ts,
               a.member AS assign_member, a.node AS assign_node, a.ms AS assign_ms, a.ts AS assign_ts
        FROM smart_targets t LEFT JOIN smart_assign a ON a.target = t.name
        ORDER BY t.kind, t.name""").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        d["host_list"] = [h for h in (d.get("hosts") or "").split(",") if h]
        best = conn.execute(
            "SELECT member, node, ms, ts FROM smart_best WHERE target=? ORDER BY ms ASC",
            (r["name"],)).fetchall()
        d["best"] = [dict(b) for b in best]
        out.append(d)
    return out


def add_target(conn, name: str, url: str = "", hosts: str | list[str] | None = None,
               kind: str = "site") -> dict:
    name = (name or "").strip().lower()
    if not control.NAME_RE.match(name):
        raise SmartError("имя цели: строчные латинские буквы/цифры/_- (до 24 символов)")
    url = (url or "").strip()
    if not url and not hosts:
        raise SmartError("нужен URL или домен цели")
    if isinstance(hosts, (list, tuple)):
        hosts = ",".join(str(h).strip().lower() for h in hosts if str(h).strip())
    hosts = (hosts or "").strip().lower() or ",".join(hosts_from_url(url))
    if not url:
        url = "https://" + hosts.split(",")[0].strip() + "/"
    if conn.execute("SELECT 1 FROM smart_targets WHERE name=?", (name,)).fetchone():
        raise SmartError(f"цель '{name}' уже существует")
    try:
        conn.execute("DELETE FROM smart_hidden WHERE name=?", (name,))   # пересоздание снимает скрытие
    except Exception:
        pass
    conn.execute("INSERT INTO smart_targets(name,url,hosts,kind,enabled,ts) VALUES(?,?,?,?,1,?)",
                 (name, url, hosts, kind, time.time()))
    conn.commit()
    return {"name": name, "url": url, "hosts": hosts, "kind": kind}


def remove_target(conn, name: str) -> dict:
    """Удалить цель любого типа; сервис из pool.json — скрыть, чтобы ensure_targets не вернул."""
    row = conn.execute("SELECT kind FROM smart_targets WHERE name=?", (name,)).fetchone()
    if row is None:
        conn.execute("DELETE FROM smart_best WHERE target=?", (name,))
        conn.execute("DELETE FROM smart_assign WHERE target=?", (name,))
        conn.commit()
        raise SmartError(f"цель '{name}' не найдена")
    conn.execute("DELETE FROM smart_targets WHERE name=?", (name,))
    conn.execute("DELETE FROM smart_best WHERE target=?", (name,))
    conn.execute("DELETE FROM smart_assign WHERE target=?", (name,))
    if row["kind"] == "service":
        try:
            conn.execute("INSERT OR REPLACE INTO smart_hidden(name, ts) VALUES(?, ?)", (name, time.time()))
        except Exception:
            pass
    conn.commit()
    return {"name": name, "removed": True}


# ---------------- суточный трафик ----------------

class TrafficCounter:
    """Буфер трафика по дням: add() из потока фронта, flush() — в SQLite (traffic_daily)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._days: dict[int, int] = {}

    def add(self, nbytes: int, ts: float | None = None) -> None:
        try:
            n = int(nbytes or 0)
        except (TypeError, ValueError):
            return
        if n <= 0:
            return
        day = int((time.time() if ts is None else float(ts)) // 86400)
        with self._lock:
            self._days[day] = self._days.get(day, 0) + n

    def flush(self, conn) -> int:
        with self._lock:
            days, self._days = self._days, {}
        if not days:
            return 0
        conn.executemany(
            "INSERT INTO traffic_daily(day, bytes) VALUES(?,?) "
            "ON CONFLICT(day) DO UPDATE SET bytes = bytes + excluded.bytes",
            list(days.items()))
        conn.commit()
        return len(days)


def traffic_for_days(conn, days: int, now: float | None = None) -> int:
    """Суммарный трафик (байты) за последние `days` дней (включая сегодня), из traffic_daily."""
    now = time.time() if now is None else now
    try:
        d = max(1, int(days))
    except (TypeError, ValueError):
        d = 7
    d0 = int(now // 86400) - (d - 1)
    try:
        row = conn.execute("SELECT COALESCE(SUM(bytes), 0) FROM traffic_daily WHERE day >= ?",
                           (d0,)).fetchone()
    except Exception:
        return 0
    return int(row[0] or 0)


def set_target_enabled(conn, name: str, enabled: bool) -> dict:
    cur = conn.execute("UPDATE smart_targets SET enabled=? WHERE name=?", (1 if enabled else 0, name))
    conn.commit()
    if cur.rowcount == 0:
        raise SmartError(f"цель '{name}' не найдена")
    return {"name": name, "enabled": bool(enabled)}


# ---------------- Clash API ----------------

def _clash_get(port: int, path: str, timeout: float = 6.0):
    with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}{path}", timeout=timeout) as r:
        return json.load(r)


def clash_nodes(clash_port: int, selector: str = "proxy", timeout: float = 5.0) -> tuple[list[str], str | None]:
    d = _clash_get(clash_port, f"/proxies/{urllib.parse.quote(selector, safe='')}", timeout=timeout)
    nodes = [n for n in (d.get("all") or []) if isinstance(n, str)]
    return nodes, d.get("now")


def clash_delay(clash_port: int, node: str, url: str, timeout_ms: int = 4000) -> int | None:
    q = urllib.parse.urlencode({"timeout": int(timeout_ms), "url": url})
    path = f"/proxies/{urllib.parse.quote(node, safe='')}/delay?{q}"
    try:
        d = _clash_get(clash_port, path, timeout=timeout_ms / 1000.0 + 4)
    except Exception:
        return None
    ms = d.get("delay")
    return int(ms) if isinstance(ms, (int, float)) else None


def clash_set_selector(clash_port: int, node: str, selector: str = "proxy") -> bool:
    req = urllib.request.Request(
        f"http://127.0.0.1:{int(clash_port)}/proxies/{urllib.parse.quote(selector, safe='')}",
        data=json.dumps({"name": node}).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="PUT")
    try:
        urllib.request.urlopen(req, timeout=5).read()
        return True
    except Exception:
        return False


# ---------------- кандидаты нод ----------------

_scan_cache: dict = {"mtime": None, "data": {}}


def _scan_data() -> dict:
    p = config.POOL_STATE_DIR / "services-scan.json"
    try:
        m = p.stat().st_mtime
    except OSError:
        return {}
    if _scan_cache.get("mtime") != m:
        try:
            _scan_cache["data"] = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _scan_cache["data"] = {}
        _scan_cache["mtime"] = m
    return _scan_cache.get("data") or {}


def scan_candidates(member: str, target_name: str | None = None) -> list[str]:
    """Топ-ноды member'а из последнего глубокого скана (по минимальному ms)."""
    data = _scan_data()
    m = (data.get("members") or {}).get(member) or {}
    svcs = m.get("services") or {}
    if not svcs:
        return []
    chosen = {}
    if target_name and target_name in svcs:
        chosen = svcs.get(target_name) or {}
    if not chosen:
        for nodes_map in svcs.values():
            for node, ms in (nodes_map or {}).items():
                if ms is None:
                    continue
                if node not in chosen or ms < chosen[node]:
                    chosen[node] = ms
    good = sorted(((n, ms) for n, ms in chosen.items() if ms is not None), key=lambda t: t[1])
    return [n for n, _ in good[:40]]


def ensure_member_alive(conn, member: str, clash_port: int, ttl: float = ALIVE_TTL,
                        timeout_ms: int = 2500) -> int:
    """Живой delay-скан всех нод member'а (если в кэше member_nodes устарело)."""
    row = conn.execute("SELECT MAX(ts) FROM member_nodes WHERE member=?", (member,)).fetchone()
    if row and row[0] and time.time() - float(row[0]) < ttl:
        return 0
    try:
        nodes, _ = clash_nodes(clash_port)
    except Exception:
        return 0
    if not nodes:
        return 0
    t0 = time.time()

    def probe(node):
        return node, clash_delay(clash_port, node, ALIVE_URL, timeout_ms)

    with ThreadPoolExecutor(max_workers=32) as ex:
        results = list(ex.map(probe, nodes))
    now = time.time()
    conn.executemany(
        "INSERT OR REPLACE INTO member_nodes(member, node, delay_ms, ts) VALUES(?,?,?,?)",
        [(member, n, ms, now) for n, ms in results])
    conn.commit()
    return len([1 for _, ms in results if ms is not None])


def _bypass_patterns(bypass: str) -> list[str]:
    txt = str(bypass or "").replace("\n", ",").replace(" ", ",").replace(";", ",")
    return [p.strip().lower().rstrip(".") for p in txt.split(",") if p.strip()]


def match_bypass(bypass: str, host: str) -> bool:
    """Хост в списке исключений smart-фронта (идёт напрямую, мимо пула).

    Маски: «vk.com» — точно этот хост; «*.vk.com» — сам домен и поддомены;
    «.vk.com» — то же; полный fnmatch (напр. «*.userapi.com», «127.0.0.1»).
    """
    if not bypass or not host:
        return False
    host = str(host).strip().lower().rstrip(".")
    for pat in _bypass_patterns(bypass):
        if pat.startswith("*."):
            base = pat[2:]
            if host == base or host.endswith("." + base):
                return True
        elif pat.startswith("."):
            if host == pat[1:] or host.endswith(pat):
                return True
        elif fnmatch.fnmatchcase(host, pat):
            return True
    return False


def _candidates(conn, target_name: str, member: str, clash_port: int, out: list[str], top_n: int) -> list[str]:
    """Кандидаты для пробы цели: прошлые лучшие → скан-кэш → живые member_nodes → конфиг."""
    if out:
        return out[:top_n]
    seen: list[str] = []

    def add(seq):
        for n in seq:
            if n and n not in seen:
                seen.append(n)

    prev = conn.execute(
        "SELECT node FROM smart_best WHERE target=? AND member=? ORDER BY ms ASC",
        (target_name, member)).fetchall()
    add([r["node"] for r in prev])
    add(scan_candidates(member, target_name))
    if len(seen) < top_n:
        rows = conn.execute(
            "SELECT node FROM member_nodes WHERE member=? AND delay_ms IS NOT NULL "
            "ORDER BY ts DESC, delay_ms ASC LIMIT 40", (member,)).fetchall()
        add([r["node"] for r in rows])
    if len(seen) < top_n:
        try:
            nodes, _ = clash_nodes(clash_port)
            add(nodes[:40])
        except Exception:
            pass
    return seen[:top_n]


# ---------------- выбор и назначение ----------------

def pick_best(conn, target: str, top_k: int | None = None, timeout_ms: int = 4000) -> dict:
    """Проверить кандидатов по URL цели через Clash API и выбрать лучшую ноду."""
    row = conn.execute("SELECT * FROM smart_targets WHERE name=?", (target,)).fetchone()
    if row is None:
        raise SmartError(f"цель '{target}' не найдена")
    url = row["url"] or ""
    if not url:
        raise SmartError(f"у цели '{target}' нет URL")
    top_k = int(top_k or control.settings().get("smart_top_k") or 5)
    subs = {s["name"]: s for s in control.list_subscriptions() if s["enabled"]}
    if not subs:
        raise SmartError("нет активных подписок")

    # 1) кандидаты (может писать в БД member_nodes) — строго в основном потоке
    plan: list[tuple[str, int, list[str]]] = []
    for name, sub in subs.items():
        clash_port = int(sub.get("clash_port") or 0)
        if not clash_port:
            continue
        cands = _candidates(conn, target, name, clash_port, [], top_k)
        plan.append((name, clash_port, list(dict.fromkeys(cands))[:top_k]))

    # 2) параллельные delay-пробы (без обращения к БД из воркеров)
    jobs = [(name, clash_port, node) for name, clash_port, cands in plan for node in cands]

    def pr(job):
        name, clash_port, node = job
        return job, clash_delay(clash_port, node, url, timeout_ms)

    results_by_member: dict[str, list] = {name: [] for name, _, _ in plan}
    if jobs:
        with ThreadPoolExecutor(max_workers=min(32, len(jobs))) as ex:
            for (name, _cp, node), ms in ex.map(pr, jobs):
                results_by_member[name].append((node, ms))

    # 2b) второй шанс: у member'а все кандидаты умерли → добрать живых из member_nodes/конфига
    need = [name for name, _, cands in plan
            if cands and not any(ms is not None for _, ms in (results_by_member.get(name) or []))]
    extra_jobs: list[tuple[str, int, str]] = []
    for name, clash_port, _cands in plan:
        if name not in need:
            continue
        tried = {n for n, _ in (results_by_member.get(name) or [])}
        rows = conn.execute(
            "SELECT node FROM member_nodes WHERE member=? AND delay_ms IS NOT NULL "
            "ORDER BY delay_ms ASC LIMIT 60", (name,)).fetchall()
        extra = [r["node"] for r in rows if r["node"] not in tried][:max(top_k, 5)]
        if not extra:
            try:
                nodes, _ = clash_nodes(clash_port)
            except Exception:
                nodes = []
            extra = [n for n in nodes if n not in tried][:max(top_k, 5)]
        extra_jobs += [(name, clash_port, n) for n in extra]
    if extra_jobs:
        with ThreadPoolExecutor(max_workers=min(32, len(extra_jobs))) as ex:
            for (name, _cp, node), ms in ex.map(pr, extra_jobs):
                results_by_member[name].append((node, ms))

    # 3) итоги и запись — в основном потоке
    per_member: list[dict] = []
    now = time.time()
    for name, _cp, cands in plan:
        results = results_by_member.get(name) or []
        ok = sorted(((n, ms) for n, ms in results if ms is not None), key=lambda t: t[1])
        entry = {"member": name, "checked": len(results),
                 "live": sum(1 for _, ms in results if ms is not None)}
        if ok:
            entry.update(node=ok[0][0], ms=ok[0][1])
            conn.execute(
                "INSERT OR REPLACE INTO smart_best(target, member, node, ms, ts) VALUES(?,?,?,?,?)",
                (target, name, ok[0][0], ok[0][1], now))
        per_member.append(entry)
    conn.commit()
    alive = [e for e in per_member if e.get("node")]
    alive.sort(key=lambda e: e["ms"])
    best = {"member": alive[0]["member"], "node": alive[0]["node"], "ms": alive[0]["ms"]} if alive else None
    return {"target": target, "url": url, "best": best, "per_member": per_member, "ts": now}


def assign(conn, target: str, member: str, node: str, ms: int | None = None) -> dict:
    """Применить назначение: переключить селектор member'а на node и запомнить."""
    subs = {s["name"]: s for s in control.list_subscriptions()}
    if member not in subs:
        raise SmartError(f"member '{member}' не найден")
    clash_port = int(subs[member].get("clash_port") or 0)
    if not clash_port:
        raise SmartError(f"у member '{member}' нет clash_port")
    ok = clash_set_selector(clash_port, node)
    if not ok:
        raise SmartError(f"Clash API member'а {member} не принял переключение на '{node}'")
    now = time.time()
    conn.execute(
        "INSERT OR REPLACE INTO smart_assign(target, member, node, ms, ts) VALUES(?,?,?,?,?)",
        (target, member, node, ms, now))
    conn.commit()
    return {"target": target, "member": member, "node": node, "ms": ms, "ts": now}


def auto_assign(conn, target: str, pick: dict | None = None) -> dict | None:
    """Выбрать лучшую ноду и назначить, избегая конфликтов member'ов."""
    p = pick or pick_best(conn, target)
    alive = [e for e in (p.get("per_member") or []) if e.get("node")]
    if not alive:
        return None
    alive.sort(key=lambda e: e["ms"])
    busy = {r["member"] for r in conn.execute(
        "SELECT member FROM smart_assign WHERE target<>?", (target,)).fetchall()}
    champ = None
    try:
        cj = json.loads((config.POOL_STATE_DIR / "champion.json").read_text(encoding="utf-8"))
        champ = cj.get("name")
    except (OSError, ValueError):
        pass

    def rank(e):
        return (1 if e["member"] in busy else 0,
                1 if e["member"] == champ else 0,
                e["ms"])
    chosen = sorted(alive, key=rank)[0]
    return assign(conn, target, chosen["member"], chosen["node"], chosen["ms"])


def clear_assignment(conn, target: str) -> dict:
    cur = conn.execute("DELETE FROM smart_assign WHERE target=?", (target,))
    conn.commit()
    return {"target": target, "cleared": bool(cur.rowcount)}


# ---------------- роутинг для smart-фронта ----------------

def routes(conn) -> list[tuple[str, int, str]]:
    """[(host_suffix, mixed_port, target)] — отсортировано от длинных суффиксов к коротким."""
    subs = {s["name"]: s for s in control.list_subscriptions()}
    rows = conn.execute("""
        SELECT t.hosts, a.target, a.member
        FROM smart_targets t JOIN smart_assign a ON a.target = t.name
        WHERE t.enabled = 1""").fetchall()
    out = []
    for r in rows:
        sub = subs.get(r["member"])
        if not sub or not sub.get("mixed_port"):
            continue
        for host in (r["hosts"] or "").split(","):
            host = host.strip().lower()
            if host:
                out.append((host, int(sub["mixed_port"]), r["target"]))
    out.sort(key=lambda t: len(t[0]), reverse=True)
    return out


def match_host(routes_list: list[tuple[str, int, str]], host: str) -> int | None:
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return None
    for suffix, port, _ in routes_list:
        if host == suffix or host.endswith("." + suffix):
            return port
    return None


# ---------------- частота сайтов ----------------

class HitCounter:
    """Буфер обращений по хостам: add() из потоков фронта, flush() — в SQLite."""

    def __init__(self):
        self._lock = threading.Lock()
        self._counts: dict[tuple, int] = {}      # (host, app) → hits

    def add(self, host: str, app: str = "") -> None:
        host = (host or "").strip().lower().rstrip(".")
        if host.startswith("www."):
            host = host[4:]
        if not host:
            return
        app = (app or "").strip()[:40]
        with self._lock:
            self._counts[(host, app)] = self._counts.get((host, app), 0) + 1

    def flush(self, conn) -> int:
        with self._lock:
            counts, self._counts = self._counts, {}
        if not counts:
            return 0
        now = time.time()
        host_tot: dict[str, int] = {}
        for (h, _a), n in counts.items():
            host_tot[h] = host_tot.get(h, 0) + n
        conn.executemany(
            """INSERT INTO site_hits(host, hits, first_ts, last_ts) VALUES(?,?,?,?)
               ON CONFLICT(host) DO UPDATE SET hits = hits + excluded.hits,
                 last_ts = excluded.last_ts""",
            [(h, n, now, now) for h, n in host_tot.items()])
        conn.executemany(
            "INSERT INTO site_hit_log(ts, host, app, hits) VALUES(?,?,?,?)",
            [(now, h, a, n) for (h, a), n in counts.items()])
        conn.executemany(
            """INSERT INTO site_app_hits(host, app, hits, first_ts, last_ts) VALUES(?,?,?,?,?)
               ON CONFLICT(host, app) DO UPDATE SET hits = hits + excluded.hits,
                 last_ts = excluded.last_ts""",
            [(h, a, n, now, now) for (h, a), n in counts.items()])
        # чистка лога старше 30 дней (раз в час, по первому вызову после часа)
        if now - getattr(self, "_last_prune", 0.0) > 3600:
            conn.execute("DELETE FROM site_hit_log WHERE ts < ?", (now - 30 * 86400,))
            self._last_prune = now
        conn.commit()
        return len(host_tot)


def frequent_sites(conn, limit: int = 50, min_hits: int = 1,
                   since: float | None = None, until: float | None = None) -> list[dict]:
    """Частые сайты. Без since/until — вся история (site_hits); иначе — из site_hit_log за период."""
    if since is None and until is None:
        rows = conn.execute(
            "SELECT host, hits, first_ts, last_ts FROM site_hits WHERE hits>=? ORDER BY hits DESC LIMIT ?",
            (int(min_hits), int(limit))).fetchall()
        out = [dict(r) for r in rows]
        hosts = [r["host"] for r in out]
        apps: dict[str, list] = {}
        if hosts:
            qs = ",".join("?" * len(hosts))
            try:
                for a in conn.execute(
                        f"SELECT host, app, hits FROM site_app_hits WHERE host IN ({qs}) "
                        "AND app<>'' ORDER BY hits DESC", hosts):
                    if len(apps.setdefault(a["host"], [])) < 3:
                        apps[a["host"]].append({"app": a["app"], "hits": a["hits"]})
            except Exception:
                pass
        for r in out:
            r["apps"] = apps.get(r["host"], [])
        return out
    cond = ["ts >= ?"]
    params: list = [float(since) if since is not None else 0.0]
    if until is not None:
        cond.append("ts <= ?")
        params.append(float(until))
    where = " AND ".join(cond)
    rows = conn.execute(
        "SELECT host, SUM(hits) AS hits, MIN(ts) AS first_ts, MAX(ts) AS last_ts FROM site_hit_log "
        f"WHERE {where} GROUP BY host HAVING SUM(hits) >= ? "
        "ORDER BY hits DESC LIMIT ?", params + [int(min_hits), int(limit)]).fetchall()
    out = [dict(r) for r in rows]
    apps: dict[str, list] = {}
    try:
        for a in conn.execute(
                f"SELECT host, app, SUM(hits) AS hits FROM site_hit_log WHERE {where} "
                "AND app IS NOT NULL AND app<>'' GROUP BY host, app ORDER BY hits DESC", params):
            if len(apps.setdefault(a["host"], [])) < 3:
                apps[a["host"]].append({"app": a["app"], "hits": a["hits"]})
    except Exception:
        pass
    for r in out:
        r["apps"] = apps.get(r["host"], [])
    return out


PERIOD_SECONDS = {
    "10s": 10, "1m": 60, "5m": 300, "15m": 900, "45m": 2700,
    "3h": 10800, "12h": 43200, "24h": 86400, "7d": 604800, "30d": 2592000,
}


def period_bounds(period: str | None, now: float | None = None,
                  from_ts: float | None = None, to_ts: float | None = None):
    """Период для фильтра статистики → (since, until); (None, None) = вся история."""
    now = time.time() if now is None else now
    if period in (None, "", "all"):
        return None, None
    if period == "custom":
        return from_ts, (to_ts if to_ts is not None else now)
    sec = PERIOD_SECONDS.get(period)
    if sec is None:
        return None, None
    return now - sec, now


def reset_site_hits(conn) -> None:
    conn.execute("DELETE FROM site_hits")
    conn.execute("DELETE FROM site_hit_log")
    try:
        conn.execute("DELETE FROM site_app_hits")
    except Exception:
        pass
    conn.commit()


# ---------------- фоновый раннер ----------------

class SmartRunner(threading.Thread):
    """Фон: обновляет цели, по интервалу перепроверяет лучшие ноды и назначения."""

    def __init__(self, conn, interval: float | None = None, hits: HitCounter | None = None,
                 tick_cb=None, traffic: "TrafficCounter | None" = None):
        super().__init__(name="smart-runner", daemon=True)
        self.conn = conn
        self.interval = float(interval or control.settings().get("smart_interval_sec") or 300)
        self.hits = hits or HitCounter()
        self.traffic = traffic or TrafficCounter()
        self.tick_cb = tick_cb
        self._stop_evt = threading.Event()
        self._wake = threading.Event()
        self._force: set[str] = set()
        self._lock = threading.Lock()

    def stop(self) -> None:
        self._stop_evt.set()
        self._wake.set()

    def request_pick(self, target: str) -> None:
        with self._lock:
            self._force.add(target)
        self._wake.set()

    def run_once(self, force: bool = False) -> dict:
        ensure_targets(self.conn)
        self.hits.flush(self.conn)
        try:
            self.traffic.flush(self.conn)
        except Exception:
            pass
        st = control.settings()
        summary = {"enabled": bool(st.get("smart_enabled")), "picked": [], "assigned": []}
        if not st.get("smart_enabled"):
            return summary
        rows = self.conn.execute("SELECT name FROM smart_targets WHERE enabled=1").fetchall()
        with self._lock:
            forced, self._force = self._force, set()
        for r in rows:
            t = r["name"]
            if not force and t not in forced:
                row = self.conn.execute(
                    "SELECT MAX(ts) FROM smart_best WHERE target=?", (t,)).fetchone()
                if row and row[0] and time.time() - float(row[0]) < self.interval:
                    continue
            try:
                p = pick_best(self.conn, t)
            except Exception as e:  # не роняем цикл
                summary.setdefault("errors", []).append(f"{t}: {e}")
                continue
            summary["picked"].append({"target": t, "best": p.get("best")})
            if st.get("smart_enabled"):
                cur = self.conn.execute(
                    "SELECT member, node FROM smart_assign WHERE target=?", (t,)).fetchone()
                best = p.get("best")
                if best and (cur is None or cur["member"] != best["member"] or cur["node"] != best["node"]):
                    try:
                        auto_assign(self.conn, t, p)
                        summary["assigned"].append({"target": t, **best})
                    except Exception as e:
                        summary.setdefault("errors", []).append(f"{t} assign: {e}")
        return summary

    def run(self) -> None:
        last_flush = time.time()
        while not self._stop_evt.is_set():
            try:
                if self.tick_cb is not None:
                    self.tick_cb()
            except Exception:
                pass
            try:
                force = bool(self._force)
                self.run_once(force=force)
            except Exception as e:
                import sys
                print(f"[neko-pool] smart runner error: {e}", file=sys.stderr)
            timeout = 5.0
            self._wake.wait(timeout)
            self._wake.clear()
            if time.time() - last_flush > 10:
                try:
                    self.hits.flush(self.conn)
                    self.traffic.flush(self.conn)
                except Exception:
                    pass
                last_flush = time.time()