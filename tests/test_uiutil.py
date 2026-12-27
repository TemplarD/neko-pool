"""Тесты uiutil (бейдж трея, расталкивание) и i18n."""
from nekopool import i18n
from nekopool.uiutil import relax_x, tray_badge


def test_relax_x_keeps_margin():
    # два тесных кластера в центре — расходятся на halfw+halfw, сохраняя центр пары
    xs = relax_x([100.0, 110.0], [30.0, 30.0], 0.0, 300.0)
    assert xs[1] - xs[0] >= 60.0 - 1e-6
    assert abs((xs[0] + xs[1]) / 2 - 105.0) < 0.01


def test_relax_x_soft_pull_to_natural():
    # широкие позиции не двигаются: естественные позиции сохраняются
    xs = relax_x([50.0, 150.0, 250.0], [20.0, 20.0, 20.0], 0.0, 300.0)
    assert xs == [50.0, 150.0, 250.0]


def test_relax_x_clamps_bounds():
    # левый кластер не уходит за lo
    xs = relax_x([10.0, 12.0, 14.0], [20.0, 20.0, 20.0], 0.0, 400.0)
    assert xs[0] >= 20.0 - 1e-6
    assert all(xs[i + 1] - xs[i] >= 40.0 - 1e-6 for i in range(2))


def test_relax_x_shrinks_when_too_wide():
    # суммарно не влезают — ужимаются в границы
    xs = relax_x([50.0, 100.0, 150.0, 200.0], [50.0, 50.0, 50.0, 50.0], 0.0, 200.0)
    assert min(xs) >= 0 and max(xs) <= 200


def test_tray_badge():
    state = {"subscriptions": [
        {"name": "a", "enabled": True}, {"name": "b", "enabled": True},
        {"name": "c", "enabled": False}, {"name": "d", "enabled": True},
        {"name": "e", "enabled": True}]}
    status = {"members": [{"member": "a", "ok": 1}, {"member": "b", "ok": 0},
                          {"member": "d", "ok": 1}, {"member": "e", "ok": 0}],
              "champion": {"name": "a"}}
    assert tray_badge(state, status) == "2/5:a"
    assert tray_badge(None, None) == "0/0:—"
    # выключенная подписка с ok=1 не считается «готовой»
    st2 = {"subscriptions": [{"name": "c", "enabled": False}],
           "members": [{"member": "c", "ok": 1}], "champion": {"name": "c"}}
    assert tray_badge(st2, {"members": [{"member": "c", "ok": 1}], "champion": {"name": "c"}}) == "0/1:c"


def test_i18n():
    i18n.clear_cache()
    assert i18n.tr("ru", "Обзор") == "Обзор"
    assert i18n.tr("", "Обзор") == "Обзор"
    assert i18n.tr("en", "Обзор") == "Overview"
    assert i18n.tr("en", "Пульт") == "Control"
    assert i18n.tr("en", "нет такого ключа") == "нет такого ключа"
