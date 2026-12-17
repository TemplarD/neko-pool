"""Тесты парсера manager.log — все реальные форматы строк."""
from nekopool.parsers import parse_line

TS = "2026-12-17 20:31:38"


def _line(body: str) -> str:
    return f"{TS} {body}"


def test_check_line_multi_member():
    evs = parse_line(_line("check: bl:✓764ms ray:✓983ms n1:✓698ms n2:✗ n3:✓1817ms"))
    assert len(evs) == 5
    assert evs[0] == {"kind": "check", "ts": evs[0]["ts"], "member": "bl", "ok": 1, "ms": 764}
    assert evs[3] == {**evs[3], "member": "n2", "ok": 0, "ms": None}
    assert all(e["kind"] == "check" for e in evs)


def test_champion_line():
    evs = parse_line(_line("champion: n1 (порт 12343, EMA 1210ms)"))
    assert len(evs) == 1
    e = evs[0]
    assert e["kind"] == "champion" and e["member"] == "n1"
    assert e["port"] == 12343 and e["ema_ms"] == 1210


def test_rescan_passed():
    evs = parse_line(_line("rescan n2: 0/188 нод прошли delay-тест за 12с"))
    assert evs[0]["kind"] == "rescan"
    assert evs[0]["outcome"] == "passed"
    assert evs[0]["nodes_passed"] == 0 and evs[0]["nodes_total"] == 188
    assert evs[0]["duration_s"] == 12


def test_rescan_exhausted_variants():
    e1 = parse_line(_line("rescan n2: живых нод нет — member исчерпан"))[0]
    assert e1["outcome"] == "exhausted_no_live" and e1["member"] == "n2"
    e2 = parse_line(_line("rescan bl: ни один топ-кандидат не прошёл реальную проверку — member исчерпан"))[0]
    assert e2["outcome"] == "exhausted_no_top"


def test_rescan_selector():
    e = parse_line(_line("rescan bl: селектор → '🌐 Anycast-IP | 🇨🇦 🇫🇮 | [BL] § 4' (реальный тест 483ms)"))[0]
    assert e["outcome"] == "selector_set"
    assert e["selected_tag"].startswith("🌐 Anycast-IP")
    assert e["real_test_ms"] == 483


def test_services_line():
    evs = parse_line(_line("services: bl:6/6 | ray:5/6(✗boosty) | n2:0/6(✗youtube,instagram,twitch,patreon,boosty,tiktok)"))
    assert len(evs) == 3
    assert evs[0] == {**evs[0], "member": "bl", "ok_n": 6, "total_n": 6, "failed": ""}
    assert evs[1]["failed"] == "boosty"
    assert evs[2]["failed"] == "youtube,instagram,twitch,patreon,boosty,tiktok"


def test_member_start():
    e = parse_line(_line("member bl: запущен pid=1763682 (порт 12341)"))[0]
    assert e["kind"] == "member_start" and e["pid"] == 1763682 and e["port"] == 12341


def test_manager_start():
    e = parse_line(_line("manager: старт, 5 member'ов, интервал 30с, front 12335"))[0]
    assert e["kind"] == "manager_event" and "старт" in e["details"]


def test_unknown_line_ignored():
    assert parse_line("просто текст без таймстемпа") == []
    assert parse_line("") == []
    # строка с таймстемпом, но неизвестным содержимым — не должна ронять парсер
    parse_line("2026-12-17 20:31:38 что-то невиданное: хрясь")


def test_ts_epoch_local():
    import time as _t
    from datetime import datetime
    evs = parse_line(_line("manager: старт"))
    expected = datetime.strptime(TS, "%Y-%m-%d %H:%M:%S").timestamp()
    assert abs(evs[0]["ts"] - expected) < 1
