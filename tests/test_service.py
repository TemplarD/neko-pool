"""Тесты службы пула: установка/удаление/вкл-выкл systemd --user юнита proxy-pool."""
from __future__ import annotations

import os

import pytest

from nekopool import control


def _setup(tmp_path, monkeypatch, manager="/usr/bin/env python3 %h/.local/bin/proxy-pool-manager"):
    monkeypatch.setattr(control, "_user_unit_dir", lambda: tmp_path / "systemd" / "user")
    monkeypatch.setattr(control, "_pool_manager_cmd", lambda: manager)
    monkeypatch.setattr(control, "load_pool", lambda: {"front_port": 12335})
    calls: list = []
    monkeypatch.setattr(control, "_systemctl",
                        lambda *a, timeout=25.0: (calls.append(tuple(a)) or (0, "", "")))
    monkeypatch.setattr(control, "pool_service_state", lambda unit="proxy-pool": "active")
    monkeypatch.setattr(control.shutil, "which", lambda x: "/usr/bin/systemctl")
    return calls


@pytest.mark.skipif(os.name == "nt", reason="systemd только Linux")
def test_pool_unit_install_enable_disable_remove(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch)
    info = control.pool_unit_info()
    assert info["installed"] is False and info["enabled"] is False and info["active"] == "absent"
    assert info["manager"].startswith("/usr/bin/env python3")

    res = control.pool_unit("install")
    assert res["ok"] is True and res["installed"] is True
    p = control.pool_unit_path()
    txt = p.read_text(encoding="utf-8")
    assert "ExecStart=/usr/bin/env python3 %h/.local/bin/proxy-pool-manager" in txt
    assert "WantedBy=default.target" in txt and "Restart=always" in txt
    assert ("daemon-reload",) in calls
    assert ("enable", "--now", "proxy-pool") in calls
    assert res["active"] == "active" and res["enabled"] is False   # симлинка ещё нет — enabling только через systemctl

    # systemd создал бы симлинк enabled → проверяем чтение состояния
    wants = p.parent / "default.target.wants"
    wants.mkdir(parents=True, exist_ok=True)
    (wants / "proxy-pool.service").symlink_to(p)
    assert control.pool_unit_info()["enabled"] is True

    control.pool_unit("disable")
    assert ("disable", "--now", "proxy-pool") in calls
    control.pool_unit("enable")
    assert calls.count(("enable", "--now", "proxy-pool")) == 2

    res = control.pool_unit("remove")
    assert res["ok"] is True and res["installed"] is False
    assert not p.exists()
    assert calls.count(("disable", "--now", "proxy-pool")) == 2
    assert calls.count(("daemon-reload",)) == 2

    with pytest.raises(control.ControlError):
        control.pool_unit("enable")       # уже не установлена
    with pytest.raises(control.ControlError):
        control.pool_unit("bogus")
    with pytest.raises(control.ControlError):
        control.pool_unit("bogus2")


@pytest.mark.skipif(os.name == "nt", reason="systemd только Linux")
def test_pool_unit_install_requires_manager(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, manager="")
    info = control.pool_unit_info()
    assert info["manager"] == ""
    with pytest.raises(control.ControlError):
        control.pool_unit("install")
    assert not control.pool_unit_path().exists()
