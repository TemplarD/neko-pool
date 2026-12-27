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

def relax_x(desired: list[float], halfw: list[float], lo: float, hi: float,
            iters: int = 80) -> list[float]:
    """1D-расталкивание центров: соседние кластеры не ближе halfw[i]+halfw[i+1].

    Элементы «стремятся» к естественным позициям desired (мягкая пружина), расходятся
    при столкновении и прижимаются к границам [lo, hi]. Если пружины не смогли
    уместиться — жёсткая упаковка с марджинами, оптимально по сдвигу. Если суммарно
    не влезают — равномерно ужимаются по доступной ширине.
    """
    xs = list(desired)
    n = len(xs)
    if n == 0:
        return xs
    span = hi - lo
    total = sum(2 * h for h in halfw)
    if total > span and span > 0:
        kk = span / total
        cur = lo
        for i in range(n):
            xs[i] = cur + halfw[i] * kk
            cur += 2 * halfw[i] * kk
        return xs

    def clamp():
        for i in range(n):
            xi_lo, xi_hi = lo + halfw[i], hi - halfw[i]
            if xi_lo > xi_hi:
                xs[i] = (lo + hi) / 2.0
            elif xs[i] < xi_lo:
                xs[i] = xi_lo
            elif xs[i] > xi_hi:
                xs[i] = xi_hi

    clamp()
    for _ in range(iters):
        for i in range(n):
            xs[i] += (desired[i] - xs[i]) * 0.2
        for i in range(n - 1):
            need = halfw[i] + halfw[i + 1]
            gap = xs[i + 1] - xs[i]
            if gap < need:
                push = (need - gap) / 2.0
                xs[i] -= push
                xs[i + 1] += push
        clamp()

    ok = (all(xs[i + 1] - xs[i] >= halfw[i] + halfw[i + 1] - 1e-6 for i in range(n - 1))
          and xs[0] - halfw[0] >= lo - 1e-6 and xs[-1] + halfw[-1] <= hi + 1e-6)
    if not ok:
        # жёсткая упаковка: зазоры ровно по марджинам, сдвиг минимальный к xs
        prefix = [0.0]
        for i in range(n - 1):
            prefix.append(prefix[-1] + halfw[i] + halfw[i + 1])
        t0 = sum(xs[i] - prefix[i] for i in range(n)) / n
        t0 = max(lo + halfw[0], min(t0, hi - halfw[n - 1] - prefix[-1]))
        xs = [t0 + prefix[i] for i in range(n)]
    return xs
