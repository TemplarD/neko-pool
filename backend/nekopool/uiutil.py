"""UI-хелперы без GTK (тестируемые): бейдж трея."""
from __future__ import annotations


def tray_badge(state, status) -> str:
    """Бейдж трея: «готовы/всего:чемпион», напр. «2/5:n1»."""
    subs = (state or {}).get("subscriptions") or []
    total = len(subs)
    ok_map = {m.get("member"): m.get("ok") for m in (status or {}).get("members") or []}
    ready = sum(1 for s in subs if s.get("enabled") and ok_map.get(s.get("name")) == 1)
    champ = ((status or {}).get("champion") or {}).get("name") or "—"
    return f"{ready}/{total}:{champ}"
