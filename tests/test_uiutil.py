"""Тесты uiutil (бейдж трея) и i18n."""
from nekopool import i18n
from nekopool.uiutil import tray_badge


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
