"""Тесты обслуживания истории: лимит размера БД (prune_history), лимит логов (cap_log_files),
новые настройки (history_max_mb / logs_max_mb / lite_mode)."""
from __future__ import annotations

import time

from nekopool import config, db


def test_new_settings_defaults_and_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DATA_DIR", tmp_path)
    from nekopool import control
    s = control.settings()
    assert s["lite_mode"] is False
    assert s["history_max_mb"] == 0
    assert s["logs_max_mb"] == 20
    s2 = control.save_settings({"history_max_mb": 500, "logs_max_mb": 10, "lite_mode": True})
    assert s2["history_max_mb"] == 500 and s2["logs_max_mb"] == 10 and s2["lite_mode"] is True
    assert control.settings()["history_max_mb"] == 500
    try:
        control.save_settings({"history_max_mb": -1})
        assert False, "ожидалась ошибка"
    except control.ControlError:
        pass
    try:
        control.save_settings({"logs_max_mb": -5})
        assert False, "ожидалась ошибка"
    except control.ControlError:
        pass


def test_prune_history_frees_space_and_keeps_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DATA_DIR", tmp_path)
    conn = db.connect(tmp_path / "history.db")
    now = time.time()
    rows = []
    for i in range(4000):
        rows.append((now - 86400 * 10 + i, f"m{i % 5}", 1, 100, "W" * 300))
    conn.executemany("INSERT INTO member_log_errors(ts, member, level, tag, message) VALUES(?,?, 'WARN', ?, ?)",
                     [(r[0], r[1], "tag", r[4]) for r in rows])
    conn.executemany("INSERT INTO checks(ts, member, ok, latency_ms) VALUES(?,?,?,?)",
                     [(r[0], r[1], 1, r[3]) for r in rows[:2000]])
    conn.commit()
    before = db.db_files_bytes()
    assert before > 1_000_000
    res = db.prune_history(conn, max_bytes=900_000)
    assert res["deleted"] > 0, res
    assert db.db_files_bytes() <= 900_000, (res, db.db_files_bytes())
    # свежие записи остались (последние 30 не тронуты)
    left = conn.execute("SELECT COUNT(*), MAX(ts) FROM member_log_errors").fetchone()
    assert left[0] >= 1 and left[1] == rows[-1][0]
    # повторный вызов при уже достигнутом лимите ничего не удаляет
    res2 = db.prune_history(conn, max_bytes=900_000)
    assert res2["deleted"] == 0
    # 0 = без лимита
    res3 = db.prune_history(conn, max_bytes=0)
    assert res3["deleted"] == 0


def test_cap_log_files_keeps_tail(tmp_path):
    log = tmp_path / "manager.log"
    lines = [f"line {i:06d} " + "x" * 95 + "\n" for i in range(30000)]   # ~3 МБ
    log.write_text("".join(lines))
    size_before = log.stat().st_size
    assert size_before > 1024 * 1024
    # имитируем дописывающий процесс (O_APPEND) — fd открыт до обрезки
    with open(log, "a") as appender:
        cut = db.cap_log_files(tmp_path, max_mb=1)
        assert cut == 1
        size_after = log.stat().st_size
        assert size_after <= 1024 * 1024
        # хвост сохранён: последняя строка на месте
        text = log.read_text()
        assert text.endswith(lines[-1])
        assert text.startswith("line ")
        # дописывание после обрезки работает (старые замещаются новыми)
        appender.write("new line after cap\n")
    assert log.read_text().endswith("new line after cap\n")
    # файл меньше лимита не трогаем
    log2 = tmp_path / "small.log"
    log2.write_text("ok\n")
    assert db.cap_log_files(tmp_path, max_mb=1) == 0
    assert log2.read_text() == "ok\n"
    # лимит 0 — выключено
    big = tmp_path / "big.log"
    big.write_text("a" * 2_000_000)
    assert db.cap_log_files(tmp_path, max_mb=0) == 0
    assert big.stat().st_size == 2_000_000


def test_storage_info_reports_sizes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "POOL_STATE_DIR", tmp_path)
    conn = db.connect(tmp_path / "history.db")
    conn.execute("INSERT INTO member_log_errors(ts, member, level, tag, message) VALUES(?,?,?,?,?)",
                 (time.time(), "bl", "WARN", "t", "m"))
    conn.commit()
    (tmp_path / "manager.log").write_text("x" * 5000)
    info = db.storage_info()
    assert info["db_bytes"] > 0 and info["logs_bytes"] == 5000
