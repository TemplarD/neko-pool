"""Тесты встроенного супервизора пула (Windows / NEKOPOOL_SUPERVISOR=1)."""
import json

from nekopool import config
from nekopool.pool_supervisor import PoolSupervisor, _Member, core_command


def test_core_command_variants():
    assert core_command("/opt/hiddify/HiddifyCli", "c.json", "d") == [
        "/opt/hiddify/HiddifyCli", "srun", "-c", "c.json", "-D", "d"]
    assert core_command(r"C:\NekoPool\core\sing-box.exe", "c.json", "d") == [
        r"C:\NekoPool\core\sing-box.exe", "run", "-c", "c.json", "-D", "d"]
    assert core_command("/usr/bin/mihomo", "c.json", "d")[:2] == ["/usr/bin/mihomo", "-f"]


def test_pick_champion(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "POOL_STATE_DIR", tmp_path)
    sup = PoolSupervisor()
    sup._members = {"a": _Member({"name": "a", "mixed_port": 12341}),
                    "b": _Member({"name": "b", "mixed_port": 12342})}
    sup._pick_champion({"a": (True, 100.0), "b": (True, 50.0)})
    d = json.loads((tmp_path / "champion.json").read_text())
    assert d["name"] == "b" and d["port"] == 12342 and d["ms"] == 50
    assert sup.state["champion"] == "b"
    # b умер → чемпион a (EMA у a был 100 → остаётся 100)
    sup._pick_champion({"a": (True, 100.0), "b": (False, None)})
    d = json.loads((tmp_path / "champion.json").read_text())
    assert d["name"] == "a"
    # все мертвы → чемпион не меняется
    sup._pick_champion({"a": (False, None), "b": (False, None)})
    assert json.loads((tmp_path / "champion.json").read_text())["name"] == "a"


def test_reload_respects_enabled_and_core(tmp_path, monkeypatch):
    pool_data = tmp_path / "pool"
    state = tmp_path / "state"
    app_data = tmp_path / "app"
    for d in (pool_data, state, app_data):
        d.mkdir(parents=True)
    monkeypatch.setattr(config, "POOL_DATA_DIR", pool_data)
    monkeypatch.setattr(config, "POOL_STATE_DIR", state)
    monkeypatch.setattr(config, "APP_DATA_DIR", app_data)
    from nekopool import control
    monkeypatch.setattr(control, "detect_hiddify", lambda: "")  # ядро как бы не установлено
    (pool_data / "pool.json").write_text(json.dumps({
        "front_port": 12335,
        "members": [
            {"name": "a", "mixed_port": 12341, "clash_port": 16761, "enabled": True},
            {"name": "b", "mixed_port": 12342, "clash_port": 16762, "enabled": False},
        ],
    }), encoding="utf-8")
    sup = PoolSupervisor()
    ok = sup._reload()
    assert ok is False  # ядра нет
    assert set(sup._members) == {"a"}
    assert sup._front_port == 12335
    assert sup.state["running"] is False and sup.state["core"] == ""
