"""Разбор строк manager.log в нормализованные события.

Форматы (проверены на живом логе 2026-12-17):
  2026-12-15 16:04:55 manager: старт, 5 member'ов, интервал 30с, front 12335
  2026-12-15 16:04:55 member bl: запущен pid=1763682 (порт 12341)
  2026-12-17 20:31:38 check: bl:✓764ms ray:✓983ms n1:✓698ms n2:✗ n3:✓1817ms
  2026-12-17 20:32:16 champion: n1 (порт 12343, EMA 1210ms)
  2026-12-17 20:32:23 services: bl:6/6 | ray:5/6(✗boosty) | ...
  2026-12-17 20:33:44 rescan n2: 0/188 нод прошли delay-тест за 12с
  2026-12-17 20:33:44 rescan n2: живых нод нет — member исчерпан
  ...            rescan n2: ни один топ-кандидат не прошёл реальную проверку — member исчерпан
  ...            rescan bl: селектор → '🌐 Anycast-IP | 🇨🇦 🇫🇮 | [BL] § 4' (реальный тест 483ms)
"""
from __future__ import annotations

import re
from datetime import datetime

TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(.*)$")

CHECK_MEMBER_RE = re.compile(r"([\w-]+):(✓|✗)(?:(\d+)ms)?")
CHAMP_RE = re.compile(r"^champion:\s*([\w-]+)\s*\(\s*порт\s*(\d+),\s*EMA\s*(\d+)ms\s*\)")
RESCAN_PASSED_RE = re.compile(r"^rescan\s+([\w-]+):\s*(\d+)/(\d+)\s*нод прошли delay-тест за\s*(\d+)с")
RESCAN_NO_LIVE_RE = re.compile(r"^rescan\s+([\w-]+):\s*живых нод нет\s*[—-]\s*member исчерпан")
RESCAN_NO_TOP_RE = re.compile(r"^rescan\s+([\w-]+):\s*ни один топ-кандидат не прошёл реальную проверку\s*[—-]\s*member исчерпан")
RESCAN_SELECTOR_RE = re.compile(r"^rescan\s+([\w-]+):\s*селектор\s*→\s*'(.*)'\s*\(реальный тест\s*(\d+)ms\)")
SERVICE_PART_RE = re.compile(r"([\w-]+):(\d+)/(\d+)(?:\((✗[\w,]+)\))?")
MEMBER_START_RE = re.compile(r"^member\s+([\w-]+):\s*запущен pid=(\d+)\s*\(порт\s*(\d+)\)")
MEMBER_ANY_RE = re.compile(r"^member\s+([\w-]+):\s*(.*)$")

#: строка лога sing-box member'а: "+0300 2026-12-16 02:28:07 ERROR ...", WARN "monitoring: MONITORING result TAG: failed: ..."
MEMBER_LOG_RE = re.compile(r"^\+\d{4}\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(\w+)\s+(.*)$")
BRACKET_TAG_RE = re.compile(r"\[(.*?)\]")
MONITOR_RESULT_RE = re.compile(r"MONITORING result\s+(.*?):\s*(failed|ok|success)\b[:\s]*(.*)", re.I)
#: ANSI-цвета в логах sing-box (\x1b[31mERROR\x1b[0m)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def parse_member_line(line: str) -> dict | None:
    """Строка member-лога sing-box -> {ts, level, tag, message} или None."""
    line = ANSI_RE.sub("", line.strip())
    m = MEMBER_LOG_RE.match(line)
    if not m:
        return None
    ts = _epoch(m.group(1))
    level, rest = m.group(2), m.group(3)
    tag, message = None, rest[:500]
    mm = MONITOR_RESULT_RE.search(rest)
    if mm:
        tag = mm.group(1).strip()
        message = f"{mm.group(2).lower()}: {mm.group(3).strip()}"[:500]
    else:
        mm2 = BRACKET_TAG_RE.search(rest)
        if mm2:
            tag = mm2.group(1)[:200]
    return {"ts": ts, "level": level, "tag": tag, "message": message}


def _epoch(ts_str: str) -> float:
    """'2026-12-17 20:31:38' (локальное время) -> epoch."""
    return datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").timestamp()


def parse_line(line: str) -> list[dict]:
    """Одна строка manager.log -> список событий (пусто, если строка не распознана)."""
    line = line.strip()
    if not line:
        return []
    m = TS_RE.match(line)
    if not m:
        return []
    ts = _epoch(m.group(1))
    body = m.group(2).strip()

    # check: bl:✓764ms ray:✓983ms ...
    if body.startswith("check:"):
        out = []
        for mm in CHECK_MEMBER_RE.finditer(body[len("check:"):]):
            out.append({
                "kind": "check",
                "ts": ts,
                "member": mm.group(1),
                "ok": 1 if mm.group(2) == "✓" else 0,
                "ms": int(mm.group(3)) if mm.group(3) else None,
            })
        return out

    # champion: n1 (порт 12343, EMA 1210ms)
    mm = CHAMP_RE.match(body)
    if mm:
        return [{"kind": "champion", "ts": ts, "member": mm.group(1),
                 "port": int(mm.group(2)), "ema_ms": int(mm.group(3))}]

    # rescan-варианты
    mm = RESCAN_PASSED_RE.match(body)
    if mm:
        return [{"kind": "rescan", "ts": ts, "member": mm.group(1), "outcome": "passed",
                 "nodes_passed": int(mm.group(2)), "nodes_total": int(mm.group(3)),
                 "duration_s": int(mm.group(4))}]
    mm = RESCAN_NO_LIVE_RE.match(body)
    if mm:
        return [{"kind": "rescan", "ts": ts, "member": mm.group(1), "outcome": "exhausted_no_live"}]
    mm = RESCAN_NO_TOP_RE.match(body)
    if mm:
        return [{"kind": "rescan", "ts": ts, "member": mm.group(1), "outcome": "exhausted_no_top"}]
    mm = RESCAN_SELECTOR_RE.match(body)
    if mm:
        return [{"kind": "rescan", "ts": ts, "member": mm.group(1), "outcome": "selector_set",
                 "selected_tag": mm.group(2), "real_test_ms": int(mm.group(3))}]

    # services: bl:6/6 | ray:5/6(✗boosty) | ...
    if body.startswith("services:"):
        out = []
        for mm in SERVICE_PART_RE.finditer(body[len("services:"):]):
            failed = ""
            if mm.group(4):
                failed = mm.group(4).lstrip("✗")
            out.append({"kind": "services", "ts": ts, "member": mm.group(1),
                        "ok_n": int(mm.group(2)), "total_n": int(mm.group(3)), "failed": failed})
        return out

    # member X: запущен pid=N (порт N) / прочие события member'а
    mm = MEMBER_START_RE.match(body)
    if mm:
        return [{"kind": "member_start", "ts": ts, "member": mm.group(1),
                 "pid": int(mm.group(2)), "port": int(mm.group(3))}]
    mm = MEMBER_ANY_RE.match(body)
    if mm:
        return [{"kind": "member_event", "ts": ts, "member": mm.group(1), "details": mm.group(2)}]

    # manager: старт, ...
    if body.startswith("manager:"):
        return [{"kind": "manager_event", "ts": ts, "details": body[len("manager:"):].strip()}]

    return []
