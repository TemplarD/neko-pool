"""Трей и окно настроек NekoPool (GTK3 + AyatanaAppIndicator/Gtk.StatusIcon).

Запуск: neko-pool tray (venv-обёртка перезапустит системным python3, где есть gi).
Окно: вкладки «Обзор» (анимация пула), «Подписки», «Умный выбор», «Настройки».
Данные — через локальный API neko-pool (client.Client).
"""
from __future__ import annotations

import cairo  # noqa: E402 — ради RadialGradient (pycairo есть вместе с GTK)
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from . import __version__, config  # noqa: E402
from .client import ApiError, Client  # noqa: E402
from .i18n import tr  # noqa: E402
from .uiutil import relax_x, tray_badge  # noqa: E402

APP_ID = "neko-pool"
APP_NAME = "NekoPool"


def zebra(idx: int, widget) -> "Gtk.Widget":
    """Обернуть строку списка в EventBox с лёгким фоном для нечётных строк."""
    eb = Gtk.EventBox()
    eb.set_visible_window(True)
    if idx % 2 == 1:
        eb.override_background_color(Gtk.StateFlags.NORMAL, Gdk.RGBA(1, 1, 1, 0.05))
    eb.add(widget)
    return eb


def zebra_box(box) -> None:
    """Переупаковать детей Gtk.Box: нечётные строки получают лёгкий фон."""
    kids = list(box.get_children())
    for i, ch in enumerate(kids):
        box.remove(ch)
        box.pack_start(zebra(i, ch), False, False, 0)


def apply_lang_tree(root, lang) -> None:
    """Перевести подписи виджетов (Label/Button/MenuItem, вкладки Notebook) по словарю."""
    def handle(w):
        if isinstance(w, Gtk.Label):
            cur, setter = w.get_text(), w.set_text
        elif isinstance(w, (Gtk.Button, Gtk.MenuItem)):
            cur, setter = w.get_label(), w.set_label
        else:
            return
        if cur is None:
            return
        src = getattr(w, "_i18n_src", None)
        expected = tr(lang, src) if src is not None else None
        if src is None or (cur != src and cur != expected):
            src = cur
            try:
                w._i18n_src = src
            except Exception:
                return
        new = tr(lang, src)
        if new and new != cur:
            setter(new)

    def walk(w):
        handle(w)
        if isinstance(w, Gtk.Notebook):
            for i in range(w.get_n_pages()):
                page = w.get_nth_page(i)
                tab = w.get_tab_label(page) if page is not None else None
                if tab is not None:
                    handle(tab)
        if isinstance(w, Gtk.Container):
            for ch in w.get_children():
                walk(ch)

    walk(root)


_CSS_DONE = False


def _install_css() -> None:
    """GTK-CSS: чипы под-вкладок статистики и зелёные заголовки секций."""
    global _CSS_DONE
    if _CSS_DONE:
        return
    screen = Gdk.Screen.get_default()
    if screen is None:
        return
    prov = Gtk.CssProvider()
    prov.load_from_data(b"""
.stat-chip { padding: 1px 10px; border-radius: 12px; }
.stat-chip:checked { color: #3fa576; font-weight: 700; border-color: #3fa576; }
.sect-title { color: #3fa576; font-weight: 700; }
.flash-on { color: #3fa576; font-weight: 700; background-color: rgba(63,165,118,0.28); }
""")
    Gtk.StyleContext.add_provider_for_screen(screen, prov, 600)
    _CSS_DONE = True


def parse_bypass(value: str) -> list[str]:
    """Строка исключений (через запятую/точку с запятой/переносы) → уникальный список хостов."""
    out: list[str] = []
    for tok in (value or "").replace("\n", ",").replace(";", ",").replace(" ", ",").split(","):
        t = re.sub(r"^https?://", "", tok.strip()).split("/")[0].strip().lower()
        if t and t not in out:
            out.append(t)
    return out


class Sparkline(Gtk.DrawingArea):
    """Мини-график задержек: точки [[ts, ok, ms], ...]."""

    def __init__(self, points, width=150, height=22):
        super().__init__()
        self.points = []
        for p in (points or [])[-240:]:
            ms = p[2] if len(p) > 2 else None
            ok = bool(p[1]) if len(p) > 1 else True
            self.points.append((ms, ok))
        self.set_size_request(width, height)
        self.connect("draw", self.on_draw)

    def on_draw(self, _w, cr):
        alloc = self.get_allocation()
        W, H = max(alloc.width, 20), max(alloc.height, 10)
        cr.set_source_rgba(0.35, 0.33, 0.55, 0.25)
        cr.set_line_width(1)
        cr.move_to(0, H - 1)
        cr.line_to(W, H - 1)
        cr.stroke()
        pts = [(i, ms) for i, (ms, ok) in enumerate(self.points) if ms is not None and ok]
        if not pts:
            return
        mx = max(ms for _, ms in pts) or 1
        n = max(1, len(self.points))
        cr.set_source_rgba(0.45, 0.80, 0.62, 0.95)
        cr.set_line_width(1.4)
        first = True
        for i, ms in pts:
            x = i * (W - 2) / max(1, n - 1) + 1
            y = H - 3 - (ms / mx) * (H - 6)
            if first:
                cr.move_to(x, y)
                first = False
            else:
                cr.line_to(x, y)
        cr.stroke()


def _icon_path() -> str:
    here = Path(__file__).resolve()
    for c in (here.parents[2] / "assets" / "neko-pool.svg",
              Path("/usr/share/neko-pool/neko-pool.svg"),
              Path.home() / ".local/share/neko-pool/neko-pool.svg"):
        if c.is_file():
            return str(c)
    return ""


def _sanitize_target_name(host: str) -> str:
    out = "".join(c if (c.isalnum() or c in "_-") else "-" for c in host.lower()).strip("-")
    return (out or "site")[:24]


# ============================ Анимация пула ============================

def fmt_speed(bps: float, lang: str = "ru") -> str:
    """Скорость (Б/с) → «1.2 КБ/с» (единицы локализуются)."""
    try:
        bps = float(bps or 0)
    except (TypeError, ValueError):
        bps = 0.0
    if bps >= 1024 * 1024:
        return f"{bps / 1024 / 1024:.2f} {tr(lang, 'МБ/с')}"
    if bps >= 1024:
        return f"{bps / 1024:.1f} {tr(lang, 'КБ/с')}"
    return f"{bps:.0f} {tr(lang, 'Б/с')}"


def fmt_bytes(n, lang: str = "ru") -> str:
    """Байты → «960 МБ» / «1.02 ГБ» (единицы локализуются)."""
    try:
        v = float(n or 0)
    except (TypeError, ValueError):
        v = 0.0
    if v >= 1024 ** 3:
        return f"{v / 1024 ** 3:.2f} {tr(lang, 'ГБ')}"
    if v >= 1024 ** 2:
        return f"{v / 1024 ** 2:.0f} {tr(lang, 'МБ')}"
    if v >= 1024:
        return f"{v / 1024:.0f} {tr(lang, 'КБ')}"
    return f"{v:.0f} {tr(lang, 'Б')}"


class _TextSafeCairo:
    """Обёртка над cairo.Context: сброс пути после show_text + тёмная обводка под текстом.

    1) cairo_show_text оставляет контуры глифов в текущем пути; следующие arc()/stroke()/fill()
       захватывают глифы (линия от надписи к кругу, клин-треугольник) — после текста new_path().
    2) Текст рисуется с тёмным «хало» (обводка фона), чтобы подписи читались, даже если
       частично перекрываются соседними (круговая анимация).
    """

    __slots__ = ("_cr", "_fs")

    def __init__(self, cr):
        self._cr = cr
        self._fs = 12.0

    def __getattr__(self, name):
        return getattr(self._cr, name)

    def set_font_size(self, size):
        try:
            self._fs = float(size)
        except (TypeError, ValueError):
            pass
        self._cr.set_font_size(size)

    def show_text(self, text):
        cr = self._cr
        cr.text_path(text)
        if text:
            cr.save()
            cr.set_source_rgba(0.065, 0.06, 0.115, 0.82)
            cr.set_line_width(max(1.6, self._fs * 0.27))
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.stroke_preserve()
            cr.restore()
        cr.fill()
        cr.new_path()

    def show_layout(self, layout):
        cr = self._cr
        cr.show_layout(layout)
        cr.new_path()


class PoolCanvas(Gtk.DrawingArea):
    """Живая картинка: приложения → вход :front → members (чемпион пульсирует) → интернет."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.set_size_request(380, 190)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._hits: list = []      # (x, y, w, h, tooltip) — device-координаты
        self._geo = (0.0, 0.0, 1.0)
        self._tip = None
        # drag&drop узлов: перетаскивание с пружинным возвратом
        self._node_hits: list = []          # [(idx, x, y, r)] — центры узлов (базовые)
        self._node_dbg: list = []
        self._drag_idx = None
        self._drag_grab = (0.0, 0.0)
        self._drag_off = (0.0, 0.0)
        self._springs: dict = {}            # idx → (dx0, dy0, t0)
        self.add_events(Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK
                        | Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.set_has_tooltip(True)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("leave-notify-event", self._on_leave)
        self.connect("button-press-event", self._on_press)
        self.connect("button-release-event", self._on_release)
        self.connect("draw", self.on_draw)

    def _node_offsets(self, t):
        """Смещения узлов: активное перетаскивание + пружинный возврат после отпускания."""
        offs = {}
        for idx in list(self._springs):
            dx0, dy0, t0 = self._springs[idx]
            e = t - t0
            if e < 0 or e > 1.7:
                self._springs.pop(idx, None)
                continue
            env = math.exp(-4.2 * e) * math.cos(6.5 * e)
            offs[idx] = (dx0 * env, dy0 * env)
        if self._drag_idx is not None:
            offs[self._drag_idx] = self._drag_off
        return offs

    DRIFT_AMP = 1.5

    def _drift(self, t, targets, seps, freeze=None):
        """Постоянный лёгкий дрейф узлов: притяжение к удачному месту + покачивание
        + мягкое отталкивание близких соседей. Сглаживает скачки при смене подписей/имён.

        targets: [(key, (tx, ty))]; seps: радиус отталкивания на узел; freeze: ключи,
        которые сейчас тянут мышкой (их позицию не меняем).
        """
        dt = t - getattr(self, "_dyn_t", t)
        if dt <= 0 or dt > 1.0:
            dt = 0.05
        self._dyn_t = t
        st = getattr(self, "_dyn_state", None)
        if st is None:
            st = {}
            self._dyn_state = st
        freeze = freeze or ()
        out = {}
        kk = 1.0 - math.exp(-dt * 3.0)
        # ограничение скорости: даже при перестройке раскладки узлы плавно «плывут»,
        # а не прыгают на новое место за пару кадров
        max_step = max(16.0, 150.0 * min(dt, 0.2))
        for key, (tx, ty) in targets:
            cur = st.get(key)
            if cur is None:
                cur = [tx, ty]
                st[key] = cur
            if key not in freeze:
                ph = (hash(key) % 628) / 100.0
                wx = self.DRIFT_AMP * math.sin(t * 0.8 + ph)
                wy = self.DRIFT_AMP * 0.7 * math.sin(t * 1.15 + ph * 1.7 + 1.1)
                nx_ = cur[0] + (tx + wx - cur[0]) * kk
                ny_ = cur[1] + (ty + wy - cur[1]) * kk
                dx_, dy_ = nx_ - cur[0], ny_ - cur[1]
                dd = math.hypot(dx_, dy_)
                if dd > max_step:
                    sc_ = max_step / dd
                    dx_ *= sc_; dy_ *= sc_
                cur[0] += dx_
                cur[1] += dy_
            out[key] = cur
        # отталкивание близких соседей (свип по x, чтобы не O(n²) на 1000 подписок)
        n = len(targets)
        if 2 <= n <= 300 and seps:
            order = sorted(range(n), key=lambda i: out[targets[i][0]][0])
            max_sep = max(seps)
            for a in range(n):
                ka = targets[order[a]][0]
                pa = out[ka]
                for b in range(a + 1, n):
                    kb = targets[order[b]][0]
                    pb = out[kb]
                    dx = pb[0] - pa[0]
                    if dx > max_sep:
                        break
                    dy = pb[1] - pa[1]
                    d = math.hypot(dx, dy)
                    min_d = seps[order[a]] + seps[order[b]]
                    if 0.01 < d < min_d:
                        push = (min_d - d) * 0.5
                        ux_, uy_ = dx / d, dy / d
                        pa[0] -= ux_ * push
                        pa[1] -= uy_ * push
                        pb[0] += ux_ * push
                        pb[1] += uy_ * push
        keep = {k for k, _ in targets}
        for k in list(st):
            if k not in keep:
                st.pop(k, None)
        return out

    def _on_press(self, _w, ev):
        if ev.button != 1:
            return False
        for (idx, nx, ny, nr) in self._node_hits:
            pick = max(nr, 16.0)
            if (ev.x - nx) ** 2 + (ev.y - ny) ** 2 <= pick * pick:
                self._drag_idx = idx
                self._drag_grab = (ev.x - nx, ev.y - ny)
                self._drag_off = (0.0, 0.0)
                self._springs.pop(idx, None)
                if self._tip is not None:
                    self._tip = None
                    self.set_tooltip_text(None)
                return True
        return False

    def _on_release(self, _w, ev):
        if self._drag_idx is None:
            return False
        idx = self._drag_idx
        dx, dy = self._drag_off
        if math.hypot(dx, dy) > 3.0:
            self._springs[idx] = (dx, dy, time.time())
        self._drag_idx = None
        self._drag_off = (0.0, 0.0)
        self.queue_draw()
        return True

    def _on_motion(self, _w, ev):
        if self._drag_idx is not None:
            base = None
            for (idx, nx, ny, nr) in self._node_hits:
                if idx == self._drag_idx:
                    base = (nx, ny)
                    break
            if base is not None:
                dx = ev.x - base[0] - self._drag_grab[0]
                dy = ev.y - base[1] - self._drag_grab[1]
                # тянем по всему полю анимации: центр узла остаётся в пределах канвы
                w_ = float(self.get_allocated_width() or 0)
                h_ = float(self.get_allocated_height() or 0)
                if w_ > 16 and h_ > 16:
                    nx_ = max(6.0, min(w_ - 6.0, base[0] + dx))
                    ny_ = max(6.0, min(h_ - 6.0, base[1] + dy))
                    dx, dy = nx_ - base[0], ny_ - base[1]
                self._drag_off = (dx, dy)
                self.queue_draw()
            return False
        try:
            ox, oy, k = self._geo
            lx = (ev.x - ox) / k
            ly = (ev.y - oy) / k
        except Exception:
            return False
        for (x, y, w, h, tip) in self._hits:
            if x <= lx <= x + w and y <= ly <= y + h:
                if self._tip != tip:
                    self._tip = tip
                    self.set_tooltip_text(tip)
                return False
        if self._tip is not None:
            self._tip = None
            self.set_tooltip_text(None)
        return False

    def _on_leave(self, *_a):
        if self._tip is not None:
            self._tip = None
            self.set_tooltip_text(None)
        return False

    @staticmethod
    def _flag_color(code: str):
        """Цвет чипа-флажка по коду страны (детерминированно)."""
        palette = [(0.30, 0.50, 0.85), (0.75, 0.30, 0.30), (0.30, 0.65, 0.45),
                   (0.80, 0.60, 0.25), (0.55, 0.40, 0.75), (0.30, 0.62, 0.72)]
        h = sum(ord(c) for c in (code or "??")) * 7
        return palette[h % len(palette)]

    @staticmethod
    def _round_rect(cr, x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    @staticmethod
    def _bez(p0, p1, p2, p3, s):
        """Точка на кубической безье при параметре s (0..1)."""
        mt = 1.0 - s
        return (mt ** 3 * p0[0] + 3 * mt * mt * s * p1[0] + 3 * mt * s * s * p2[0] + s ** 3 * p3[0],
                mt ** 3 * p0[1] + 3 * mt * mt * s * p1[1] + 3 * mt * s * s * p2[1] + s ** 3 * p3[1])

    @staticmethod
    def _tw(cr, text: str, size: float) -> float:
        """Ширина текста в Cairo (шрифт — жирный DejaVu Sans, выбран в on_draw)."""
        cr.set_font_size(size)
        return float(cr.text_extents(text)[2])

    def _fmt_speed(self, bps: float) -> str:
        """Скорость в Б/с → читаемо (Б/с, КБ/с, МБ/с), с локалью."""
        return fmt_speed(bps, getattr(self.app, "lang", "ru"))

    def _traffic_summary(self, traffic, tmembers, smart) -> str:
        """Строка у анимации: скорость · объём за окно · соединения · объём за период (дни)."""
        lang = getattr(self.app, "lang", "ru")
        total_b = sum(int(v.get("bytes") or 0) for v in tmembers.values())
        win_s = float(traffic.get("window_s") or 20)
        speed = total_b / win_s if win_s > 0 else 0.0
        parts = [f"≈ {fmt_speed(speed, lang)}",
                 f"{fmt_bytes(total_b, lang)}/{win_s:.0f}{tr(lang, 'с')}",
                 f"{tr(lang, 'соед:')} {int(traffic.get('active') or 0)}"]
        tp = (smart or {}).get("traffic_period") or {}
        try:
            days_ = int(tp.get("days") or 0)
            bytes_ = int(tp.get("bytes") or 0)
        except (TypeError, ValueError):
            days_, bytes_ = 0, 0
        if days_ > 0:
            parts.append(f"{tr(lang, 'за')} {days_} {tr(lang, 'дн:')} {fmt_bytes(bytes_, lang)}")
        return " · ".join(parts)

    def tr_lang(self, text: str) -> str:
        return tr(getattr(self.app, "lang", "ru"), text)

    @staticmethod
    def _node_col(enabled, alive):
        if not enabled:
            return (0.45, 0.45, 0.5, 0.55)
        if alive is False:
            return (0.85, 0.30, 0.35, 1)
        if alive is None:
            return (0.82, 0.68, 0.33, 1)   # жёлтый: проверок нет → в пуле не запущен
        return (0.36, 0.78, 0.58, 1)

    def _draw_node_circle(self, cr, x, y, r, inf, is_champ, t, km):
        """Круг подписки: пульс чемпиона, заливка, цветное кольцо по статусу."""
        enabled, alive = inf["enabled"], inf["alive"]
        if is_champ and enabled:
            pp = 0.5 + 0.5 * math.sin(t * 3.0)
            cr.set_source_rgba(0.93, 0.78, 0.35, 0.25 + 0.35 * pp)
            cr.arc(x, y, r + (6 + 4 * pp) * km, 0, 2 * math.pi)
            cr.fill()
        cr.set_source_rgba(0.10, 0.09, 0.17, 1)
        cr.arc(x, y, r, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(*self._node_col(enabled, alive))
        cr.set_line_width(max(0.6, (3 if is_champ else 2) * km))
        cr.arc(x, y, r * 0.88, 0, 2 * math.pi)
        cr.stroke()

    def _draw_chip_row(self, cr, inf, cx_text, top_y, km, align="center"):
        """Чип-флаг страны + пинг. cx_text — центр (или край при align), top_y — верх чипа."""
        cw = 20 * km
        h = 13 * km
        ping_txt = inf["ping_txt"]
        pw = self._tw(cr, ping_txt, 8.5 * km) if ping_txt else 0.0
        total = cw + ((4 * km + pw) if ping_txt else 0.0)
        if align == "left":
            sx = cx_text
        elif align == "right":
            sx = cx_text - total
        else:
            sx = cx_text - total / 2.0
        self._round_rect(cr, sx, top_y, cw, h, 4 * km)
        cr.set_source_rgba(*self._flag_color(inf["country"] or "??"), 0.95)
        cr.fill()
        cr.set_source_rgba(0.97, 0.97, 1.0, 1.0)
        ct = inf["country"] or "??"
        ctw = self._tw(cr, ct, 7.8 * km)
        cr.move_to(sx + (cw - ctw) / 2, top_y + h * 0.78)
        cr.show_text(ct)
        if ping_txt:
            cr.set_font_size(8.5 * km)
            cr.set_source_rgba(0.63, 0.85, 0.68, 0.95)
            cr.move_to(sx + cw + 4 * km, top_y + h * 0.78)
            cr.show_text(ping_txt)

    def on_draw(self, _w, _cr):
        """Анимация пула: два режима — «список» (вход слева) и «кольцо» (вход в центре)."""
        cr = _TextSafeCairo(_cr)
        alloc = self.get_allocation()
        W, H = max(alloc.width, 320), max(alloc.height, 160)
        t = time.time()
        self._hits = []
        self._node_hits = []
        self._geo = (0.0, 0.0, 1.0)
        self._round_rect(cr, 0.5, 0.5, W - 1, H - 1, 16)
        cr.set_source_rgba(0.095, 0.09, 0.16, 1.0)
        cr.fill_preserve()
        cr.set_source_rgba(0.32, 0.27, 0.5, 0.55)
        cr.set_line_width(1)
        cr.stroke()
        # всё содержимое клипуем по скруглённой канве: градиент/волны не вылезают в углы
        cr.save()
        self._round_rect(cr, 0, 0, W, H, 16)
        cr.clip()
        cr.select_font_face("DejaVu Sans", 0, 1)

        st = self.app.state or {}
        status = self.app.status or {}
        smart = self.app.smart or {}
        current = getattr(self.app, "current", None) or {}
        subs = st.get("subscriptions") or []
        champ = status.get("champion") or {}
        champ_name = champ.get("name")
        front = (st.get("pool") or {}).get("front_port") or "—"
        members_state = {m.get("member"): m for m in (status.get("members") or [])}
        lang = getattr(self.app, "lang", "ru")
        k_raw = max(0.55, min(min(W / 640.0, H / 300.0), 1.35))

        # ---- инфо по member'ам (единицы k): реальные ширины текста через Cairo ----
        n_subs = len(subs)
        # размер узлов адаптируется к количеству: 5-9 — крупные, 100/1000 — мелкие
        k_n = max(0.10, min(1.20, math.sqrt(14.0 / max(1, n_subs))))
        R1 = 20.0      # базовый радиус круга подписки (было 17 — «чуть больше»)
        CH1 = 20.0     # чип-флаг
        note_txt = tr(lang, "не в пуле")
        infos1 = []
        for s in subs:
            nm = str(s.get("name") or "")
            ms_ = members_state.get(nm) or {}
            en_ = bool(s.get("enabled"))
            al_ = bool(ms_.get("ok")) if ms_ else None
            ci_ = (current or {}).get(nm) or {}
            srv_ = str(ci_.get("server") or "")
            if len(srv_) > 13:
                srv_ = srv_[:12] + "…"
            pg_ = ms_.get("latency_ms")
            ping_txt_ = f"{pg_} ms" if pg_ is not None else ""
            country_ = str(ci_.get("country") or "")[:2].upper()
            name_w1 = self._tw(cr, nm, 10.5)
            ping_w1 = self._tw(cr, ping_txt_, 8.5) if ping_txt_ else 0.0
            node_w1 = CH1 + ((4.0 + ping_w1) if ping_txt_ else 0.0)
            st_txt = ((("✓ в пуле" + (f" · {ms_.get('latency_ms')} ms" if ms_.get("latency_ms") is not None else ""))
                       if al_ else "✗ не отвечает") if al_ is not None else self.tr_lang("проверок нет"))
            tip_lines = [f"{nm} — " + (self.tr_lang("включена") if en_ else self.tr_lang("выключена")) + f" · {st_txt}"]
            if ci_.get("node"):
                tip_lines.append(self.tr_lang("нода") + f": {ci_.get('node')}")
                loc = ""
                if ci_.get("server"):
                    loc = str(ci_.get("server")) + (f":{ci_.get('port')}" if ci_.get("port") else "")
                meta = [x for x in (str(ci_.get("country") or ""), str(ci_.get("type") or "")) if x]
                tail = " · ".join(meta + ([loc] if loc else []))
                if tail:
                    tip_lines.append(tail)
            elif en_:
                tip_lines.append(self.tr_lang("нода не выбрана"))
            infos1.append({
                "name": nm, "enabled": en_, "alive": al_, "ci": ci_,
                "country": country_, "server": srv_, "ping_txt": ping_txt_,
                "has_node": bool(ci_.get("node")),
                "name_w1": name_w1,
                "node_w1": node_w1 if (ci_.get("node") and en_ and al_ is not False) else 0.0,
                "addr_w1": self._tw(cr, srv_, 8.3) if srv_ else 0.0,
                "star_w1": self._tw(cr, self.tr_lang("★ чемпион"), 9.5) if nm == champ_name else 0.0,
                "note_w1": self._tw(cr, note_txt, 8.5) if (en_ and al_ is None) else 0.0,
                "tip": "\n".join(tip_lines),
            })

        # цели умного выбора → бейджи (label, tooltip, ширина при k=1)
        targets = [tt for tt in (smart.get("targets") or []) if tt.get("assign_member")]
        by_member: dict[str, list] = {}
        for tt in targets:
            ams = tt.get("assign_ms")
            label = str(tt["name"]) + (f" {ams} ms" if ams is not None else "")
            hosts = tt.get("host_list") or []
            tip = (f"{tt['name']}: {tt.get('assign_member')}:{tt.get('assign_node')}"
                   + (f" ({ams} ms)" if ams is not None else "")
                   + (f"\nURL: {tt.get('url')}" if tt.get("url") else "")
                   + (f"\nhosts: {', '.join(hosts[:6])}" if hosts else ""))
            by_member.setdefault(tt["assign_member"], []).append(
                (label, tip, self._tw(cr, label, 9.5) + 12.0))

        ctx = {
            "W": W, "H": H, "t": t, "k_raw": k_raw, "subs": subs, "infos1": infos1,
            "k_n": k_n, "R1": R1, "CH1": CH1, "champ": champ, "champ_name": champ_name,
            "front": front, "members_state": members_state, "note_txt": note_txt,
            "by_member": by_member, "smart": smart, "current": current,
        }
        ctx["offs"] = self._node_offsets(t)
        mode_ = getattr(self.app, "anim_mode", "list") or "list"
        if getattr(self, "_dyn_mode", None) != mode_:
            self._dyn_mode = mode_
            self._dyn_state = {}
            self._dyn_t = t
            self._prio_prev = {}
        if mode_ == "ring":
            self._draw_ring(cr, ctx)
        else:
            self._draw_list(cr, ctx)
        cr.restore()

    def _draw_header(self, cr, ctx, k):
        """Верхняя строка: приложения → вход, чемпион."""
        cr.set_source_rgba(0.80, 0.78, 0.95, 0.95)
        cr.set_font_size(13 * k)
        cr.move_to(18 * k, 26 * k)
        cr.show_text(f"{self.tr_lang('Приложения')} → 127.0.0.1:{ctx['front']}")
        cr.set_font_size(11.5 * k)
        cr.set_source_rgba(0.62, 0.59, 0.82, 0.95)
        champ = ctx["champ"]
        if ctx["champ_name"]:
            ms = champ.get("ms")
            cr.move_to(18 * k, 45 * k)
            cr.show_text(f"{self.tr_lang('чемпион')}: {ctx['champ_name']}"
                         + (f" · EMA {ms} ms" if ms is not None else ""))
        else:
            cr.move_to(18 * k, 45 * k)
            cr.show_text(self.tr_lang("чемпион: нет данных"))

    # ---------------- режим «список» (вход слева, подписки в ряд) ----------------

    def _draw_list(self, cr, ctx):
        W, H, t, k_raw = ctx["W"], ctx["H"], ctx["t"], ctx["k_raw"]
        subs, infos1, k_n = ctx["subs"], ctx["infos1"], ctx["k_n"]
        R1, CH1, by_member = ctx["R1"], ctx["CH1"], ctx["by_member"]
        champ_name, front = ctx["champ_name"], ctx["front"]
        cnt = len(subs)

        def _halves(show_node_, show_addr_, mb_=0):
            hs = []
            for inf in infos1:
                h = R1
                h = max(h, inf["name_w1"] / 2.0, inf["star_w1"] / 2.0, inf["note_w1"] / 2.0)
                if mb_:
                    # бейджи привязаны к узлу — их ширина входит в «полуширину» соседа,
                    # поэтому relax_x раздвигает сами узлы, а бейджи едут вместе с ними
                    for _b in (by_member.get(inf["name"]) or [])[:mb_]:
                        h = max(h, _b[2] / 2.0)
                if show_node_ and inf["node_w1"]:
                    h = max(h, inf["node_w1"] / 2.0)
                    if show_addr_ and inf["server"]:
                        h = max(h, inf["addr_w1"] / 2.0)
                hs.append(h + 2.0)
            return hs

        k = k_raw
        show_node, show_addr, max_badges = False, False, 0
        h1 = _halves(False, False, 0)
        chosen_ = False
        for sn_, sa_ in ((True, True), (True, False), (False, False)):
            for mb_ in ((3, 2, 1, 0) if sn_ else (0,)):
                h1_ = _halves(sn_, sa_, mb_)
                need_d = k_n * sum(2.0 * h for h in h1_) + 348.0
                k_fit = min(k_raw, W / need_d if need_d > 0 else k_raw)
                if (sn_, sa_) != (False, False) and k_fit * k_n < 0.55:
                    continue
                if mb_ > 0 and k_fit * k_n < 0.48:
                    continue
                k = max(0.55, k_fit)
                show_node, show_addr, max_badges, h1 = sn_, sa_, mb_, h1_
                chosen_ = True
                break
            if chosen_:
                break
        km = k * k_n
        text_ok = km >= 0.42
        if not text_ok:
            show_node = show_addr = False
            max_badges = 0
            h1 = [R1 for _ in range(cnt)]
        halves = [h * km for h in h1]

        bx, by, bw, bh = 18 * k, 60 * k, 150 * k, 34 * k
        self._draw_header(cr, ctx, k)
        # контейнер входа
        self._round_rect(cr, bx, by, bw, bh, 10 * k)
        cr.set_source_rgba(0.42, 0.30, 0.74, 0.9)
        cr.fill()
        cr.set_source_rgba(0.95, 0.94, 1.0, 1.0)
        cr.set_font_size(12 * k)
        cr.move_to(bx + 12 * k, by + 22 * k)
        cr.show_text(self.tr_lang("вход") + " :" + str(front))

        # симметричные поля слева/справа (небольшой зазор от бокса входа) →
        # ряд подписок ровно по центру окна
        x0 = bx + bw + 6 * k
        x1 = max(x0 + 60 * k, W - x0)
        yc = max(110 * k, min(H - 102 * k, H * 0.55))

        infos = []
        for inf in infos1:
            d = dict(inf)
            d["name_w"] = inf["name_w1"] * km
            d["node_w"] = inf["node_w1"] * km
            d["addr_w"] = inf["addr_w1"] * km
            d["badges"] = [(lbl, tip, w1 * km) for lbl, tip, w1 in (by_member.get(inf["name"]) or [])]
            infos.append(d)

        desired = [x0 + (x1 - x0) * (idx / max(1, cnt - 1) if cnt > 1 else 0.5)
                   for idx in range(cnt)]
        # если даже круги не влезают по ширине (100/1000 подписок) — ужимаем масштаб узлов
        total_h = sum(2.0 * h for h in halves)
        span_w = x1 - x0
        if cnt and total_h > span_w + 1e-6 and span_w > 0:
            fit = span_w / total_h
            km *= fit
            halves = [h * fit for h in halves]
            text_ok = False
            show_node = show_addr = False
            max_badges = 0
        xs = relax_x(desired, halves, x0, x1) if cnt else []
        # постоянный лёгкий дрейф: притяжение к удачному месту + покачивание + отталкивание
        freeze_ = set()
        if self._drag_idx is not None and 0 <= self._drag_idx < cnt:
            freeze_.add(str(subs[self._drag_idx].get("name") or ""))
        keys_ = [str(subs[i].get("name") or "") for i in range(cnt)]
        dyn_ = self._drift(t, [(keys_[i], (xs[i], yc)) for i in range(cnt)],
                          [max(8.0, halves[i]) for i in range(cnt)], freeze_)
        xs = [dyn_[keys_[i]][0] for i in range(cnt)]
        ys = [dyn_[keys_[i]][1] for i in range(cnt)]
        pts = [(xs[idx], ys[idx], subs[idx]) for idx in range(cnt)]
        self._dbg = {"xs": list(xs), "halves": list(halves), "x0": x0, "x1": x1,
                     "show_node": show_node, "show_addr": show_addr,
                     "max_badges": max_badges, "badge_pos": {}, "W": W, "H": H,
                     "k": k, "km": km, "k_n": k_n, "mode": "list"}

        # ---- линии от входа к members: толщина — трафик, точки — соединения ----
        traffic = ctx["smart"].get("traffic") or {}
        tmembers = traffic.get("members") or {}
        offs = ctx.get("offs") or {}
        for idx_l, (x, y, s) in enumerate(pts):
            name = s.get("name")
            dxl, dyl = offs.get(idx_l, (0.0, 0.0))
            xx, yy = x + dxl, y + dyl
            stt = tmembers.get(name) or {}
            conns = int(stt.get("conns") or 0)
            nbytes = int(stt.get("bytes") or 0)
            if conns > 0:
                alpha = min(0.85, 0.30 + 0.12 * math.log2(1 + nbytes / 512.0))
                lw = 1.4 + min(4.5, 1.1 * math.log2(1 + nbytes / 1024.0))
                col = (0.55, 0.50, 0.92, alpha)
            else:
                lw = 1.3
                col = (0.45, 0.40, 0.75, 0.16)
            p0 = (bx + bw - 8 * k, by + bh)
            # «ниточка»: в покое — плавная дуга от бокса к базовой позиции узла,
            # а при перетаскивании опорные точки тянутся за узлом (изгиб зависит
            # от направления, в которое утащили)
            rest3 = (x, y - 16 * k)
            now3 = (xx, yy - 16 * k)
            dxr, dyr = rest3[0] - p0[0], rest3[1] - p0[1]
            distr = math.hypot(dxr, dyr) or 1.0
            uxr, uyr = dxr / distr, dyr / distr
            perpr = (-uyr, uxr)
            bulgr = min(34 * k, 0.22 * distr) + 2.5 * k * math.sin(t * 1.7 + x * 0.05)
            c1r = (p0[0] + dxr * 0.33 + perpr[0] * bulgr, p0[1] + dyr * 0.33 + perpr[1] * bulgr)
            c2r = (p0[0] + dxr * 0.67 + perpr[0] * bulgr, p0[1] + dyr * 0.67 + perpr[1] * bulgr)
            disp = (now3[0] - rest3[0], now3[1] - rest3[1])
            p1 = (c1r[0] + disp[0] * 0.35, c1r[1] + disp[1] * 0.35)
            p2 = (c2r[0] + disp[0] * 0.75, c2r[1] + disp[1] * 0.75)
            p3 = now3
            cr.set_source_rgba(*col)
            cr.set_line_width(max(0.8, lw * k))
            cr.move_to(*p0)
            cr.curve_to(p1[0], p1[1], p2[0], p2[1], p3[0], p3[1])
            cr.stroke()
            if conns > 0 and text_ok:
                ndots = max(1, min(9, conns))
                spd = 0.35 + min(0.8, nbytes / 400000.0)
                for kk in range(ndots):
                    ph = (t * spd + kk / ndots + (x % 7) * 0.07) % 1.0
                    px, py = self._bez(p0, p1, p2, p3, ph)
                    cr.set_source_rgba(0.80, 0.70, 1.0, 0.9 * (1 - abs(ph - 0.5)))
                    cr.arc(px, py, (2.0 + (0.6 if nbytes > 30000 else 0.0)) * k, 0, 2 * math.pi)
                    cr.fill()
        if traffic:
            cr.set_font_size(10 * k)
            cr.set_source_rgba(0.55, 0.80, 0.70, 0.9)
            txt = self._traffic_summary(traffic, tmembers, ctx.get("smart") or {})
            tw_ = self._tw(cr, txt, 10 * k)
            tx = W - tw_ - 16 * k
            if tx > 200 * k:
                cr.move_to(tx, 26 * k)
                cr.show_text(txt)

        for idx, (x, y, s) in enumerate(pts):
            inf = infos[idx]
            name = inf["name"]
            is_champ = name == champ_name
            self._node_hits.append((idx, x, y, R1 * km))
            dx_, dy_ = offs.get(idx, (0.0, 0.0))
            x = x + dx_
            y = y + dy_
            self._draw_node_circle(cr, x, y, R1 * km, inf, is_champ, t, km)
            hh = max(R1 * km, (inf["name_w"] / 2 if text_ok else 0.0))
            self._hits.append((x - hh, y - R1 * km, 2 * hh, 2 * R1 * km + (18 * km if text_ok else 0), inf["tip"]))
            if text_ok:
                cr.set_font_size(10.5 * km)
                cr.set_source_rgba(0.90, 0.88, 1.0, 0.95 if inf["enabled"] else 0.5)
                cr.move_to(x - inf["name_w"] / 2, y + (R1 + 16) * km)
                cr.show_text(name)
            if is_champ and text_ok:
                cr.set_font_size(9.5 * km)
                cr.set_source_rgba(0.93, 0.78, 0.35, 0.95)
                star_txt = self.tr_lang("★ чемпион")
                sw_ = self._tw(cr, star_txt, 9.5 * km)
                cr.move_to(x - sw_ / 2, y - (R1 + 7) * km)
                cr.show_text(star_txt)
            if inf["enabled"] and inf["alive"] is None and text_ok:
                cr.set_font_size(8.5 * km)
                cr.set_source_rgba(0.82, 0.68, 0.33, 0.95)
                nw = self._tw(cr, ctx["note_txt"], 8.5 * km)
                cr.move_to(x - nw / 2, y + (R1 + 30) * km)
                cr.show_text(ctx["note_txt"])
            if show_node and inf["has_node"] and inf["enabled"] and inf["alive"] is not False:
                self._draw_chip_row(cr, inf, x, y + (R1 + 22) * km, km, align="center")
                if show_addr and inf["server"]:
                    cr.set_font_size(8.3 * km)
                    cr.set_source_rgba(0.80, 0.78, 0.93, 0.9)
                    cr.move_to(x - inf["addr_w"] / 2, y + (R1 + 44.5) * km)
                    cr.show_text(inf["server"])

        # ---- бегущие точки: вход → чемпион (если трафика ещё нет) ----
        if not tmembers and text_ok:
            for idx_c, (x, y, s) in enumerate(pts):
                if s.get("name") != champ_name:
                    continue
                dxc, dyc = offs.get(idx_c, (0.0, 0.0))
                for kk in range(5):
                    ph = (t * 0.55 + kk * 0.2) % 1.0
                    px = bx + bw + (x + dxc - bx - bw) * ph
                    py = (by + bh) + (y + dyc - 16 * k - by - bh) * ph + math.sin(ph * math.pi) * 14 * k
                    cr.set_source_rgba(0.75, 0.62, 1.0, 0.85 * (1 - abs(ph - 0.5)))
                    cr.arc(px, py, 2.4 * k, 0, 2 * math.pi)
                    cr.fill()

        # ---- бейджи умного выбора: расталкиваются по строкам ----
        text_scale = 1.0 if text_ok else 0.0
        badge_pos: dict = {}
        if max_badges and text_ok:
            cr.set_font_size(9.5 * km)
            for idx in range(cnt):
                for r in range(min(max_badges, len(infos[idx]["badges"]))):
                    badge_pos[(idx, r)] = xs[idx]     # привязаны к центру подписки
        if text_ok:
            for idx in range(cnt):
                dxb, dyb = offs.get(idx, (0.0, 0.0))
                x, y = xs[idx] + dxb, ys[idx] + dyb
                for r, (tn, tip, tw) in enumerate(infos[idx]["badges"][:max_badges]):
                    tx = x - tw / 2
                    ty = y + (R1 + 61) * km + r * 16 * km
                    self._round_rect(cr, tx, ty, tw, 13 * km, 5 * km)
                    cr.set_source_rgba(0.25, 0.55, 0.45, 0.75)
                    cr.fill()
                    cr.set_source_rgba(0.92, 0.97, 0.95, 1)
                    cr.set_font_size(9.5 * km)
                    cr.move_to(tx + 6 * km, ty + 10 * km)
                    cr.show_text(tn)
                    self._hits.append((tx, ty, tw, 15 * km, tip))
        self._dbg["badge_pos"] = dict(badge_pos)

        # ---- интернет справа: линия от чемпиона + бегущие точки ----
        champ_pt = None
        for idx_c, (x, y, s) in enumerate(pts):
            if s.get("name") == champ_name:
                dxc, dyc = offs.get(idx_c, (0.0, 0.0))
                champ_pt = (x + dxc, y + dyc)
                break
        ix, iy = W - 84 * k, 88 * k
        if champ_pt is not None:
            cx0, cy0 = champ_pt
            cr.set_source_rgba(0.45, 0.40, 0.75, 0.25)
            cr.set_line_width(1.6 * k)
            cr.move_to(cx0, cy0)
            cr.curve_to(cx0 + 40 * k, cy0 - 40 * k, ix - 40 * k, iy + 20 * k, ix, iy)
            cr.stroke()
            for kk in range(4):
                ph = (t * 0.7 + kk * 0.25) % 1.0
                px = cx0 + (ix - cx0) * ph
                py = cy0 + (iy - cy0) * ph - math.sin(ph * math.pi) * 14 * k
                cr.set_source_rgba(0.55, 0.80, 1.0, 0.85 * (1 - abs(ph - 0.5)))
                cr.arc(px, py, 2.2 * k, 0, 2 * math.pi)
                cr.fill()
            cr.arc(ix, iy, 6.5 * k, 0, 2 * math.pi)
            cr.set_source_rgba(0.55, 0.80, 1.0, 0.9)
            cr.fill()
        cr.set_source_rgba(0.62, 0.59, 0.82, 0.9)
        cr.set_font_size(11.5 * k)
        net_txt = self.tr_lang("Интернет")
        itw = self._tw(cr, net_txt, 11.5 * k)
        cr.move_to(W - itw - 20 * k, 70 * k)
        cr.show_text(net_txt)

    # ---------------- режим «кольцо» (вход в центре, подписки вокруг) ----------------

    @staticmethod
    def _ring_layout(subs_infos, ks, detail, R1, CH1_full, R_max, badges_w1=None, prio=None):
        """Разложить узлы по концентрическим кольцам (заполняя внутренние первыми).

        detail: 0 — только круги; 1 — имя; 2 — имя + чип/пинг; 3 — + адрес.
        prio: приоритет узла (больше — раньше, ближе к центру).
        Возвращает (rings, R_net) где rings = [(r, [(idx, angle), ...]), ...] или None.
        """
        n = len(subs_infos)
        if n == 0:
            return [], None
        R = R1 * ks
        rc = (R1 + 8) * ks
        lines = (1 if detail >= 1 else 0) + (1 if detail >= 2 else 0) + (1 if detail >= 3 else 0)
        step = max(2 * R1 + 10, 2 * R1 + lines * 13 + 8) * ks
        rings = []
        if prio:
            remaining = sorted(range(n), key=lambda i: (-(prio[i] if i < len(prio) else 0),
                                                         str(subs_infos[i].get("name") or "")))
        else:
            remaining = list(range(n))
        r = rc + (R1 + 14) * ks
        while remaining and r <= R_max - 4:
            arc_cap = 2 * math.pi * r
            taken, slots, used = [], [], 0.0
            for i in remaining:
                inf = subs_infos[i]
                w = 2 * R1
                if detail >= 1:
                    w = max(w, inf["name_w1"])
                if detail >= 2 and inf["node_w1"]:
                    w = max(w, inf["node_w1"])
                if detail >= 3 and inf["server"] and inf["addr_w1"]:
                    w = max(w, inf["addr_w1"])
                bw_ = (badges_w1 or {}).get(inf["name"]) or []
                if detail >= 2 and bw_:
                    w = max(w, max(bw_[:2]))
                slot = (w + 14.0) * ks
                if taken and used + slot > arc_cap:
                    break
                taken.append(i)
                slots.append(slot)
                used += slot
            if not taken:
                break
            # растягиваем слоты на ВЕСЬ круг (360°), чтобы кольцо было полным,
            # а не «полумесяцем» (когда узлов меньше ёмкости дуги)
            scale = arc_cap / used if used > 0 else 1.0
            cur = 0.0
            items = []
            for i, slot in zip(taken, slots):
                sl = slot * scale
                ang = -math.pi / 2 + (cur + sl / 2.0) / r
                items.append((i, ang))
                cur += sl
            rings.append((r, items))
            for i in taken:
                remaining.remove(i)
            r += step
        if remaining:
            return None

        # внешний круг «Интернет» должен вместить и узлы, и их подписи
        need_r = rc
        for r_j, items in rings:
            for idx, ang in items:
                inf = subs_infos[idx]
                uy = math.sin(ang)
                if detail == 0:
                    ext = 0.0
                elif abs(uy) > 0.5:
                    bw_ = (badges_w1 or {}).get(inf["name"]) or []
                    mb_ = min(2, len(bw_)) * 16.5 if detail >= 2 and bw_ else 0.0
                    if uy > 0:      # подпись снизу от узла
                        ext = 11.0 + (17.0 if detail >= 2 and inf["node_w1"] else 0.0) \
                                    + (11.0 if detail >= 3 and inf["server"] else 0.0) + mb_ + 2.0
                    else:           # сверху
                        ext = 4.0 + 10.5 + ((4.0 + 13.0) if detail >= 2 and inf["node_w1"] else 0.0) \
                                    + ((3.0 + 8.3) if detail >= 3 and inf["server"] else 0.0) + mb_ + 2.0
                else:               # вбок
                    w = inf["name_w1"]
                    if detail >= 2 and inf["node_w1"]:
                        w = max(w, inf["node_w1"])
                    if detail >= 3 and inf["addr_w1"]:
                        w = max(w, inf["addr_w1"])
                    bw_ = (badges_w1 or {}).get(inf["name"]) or []
                    if detail >= 2 and bw_:
                        w = max(w, max(bw_[:2]))
                    ext = 6.0 + w + 2.0
                need_r = max(need_r, r_j + (R1 + ext) * ks)
        R_net = need_r + 10.0 * ks
        if R_net > R_max + 1e-6:
            return None
        return rings, R_net

    def _draw_ring(self, cr, ctx):
        W, H, t, k_raw = ctx["W"], ctx["H"], ctx["t"], ctx["k_raw"]
        subs, infos1, k_n = ctx["subs"], ctx["infos1"], ctx["k_n"]
        R1, CH1 = ctx["R1"], ctx["CH1"]
        champ_name, front = ctx["champ_name"], ctx["front"]
        n = len(subs)

        cx = W / 2.0
        cy = H / 2.0
        R_max = min(W / 2.0, H / 2.0) - 8.0

        # ---- подбор масштаба: уменьшаем узлы, пока кольца не влезут ----
        best = None
        traffic = ctx["smart"].get("traffic") or {}
        tmembers = traffic.get("members") or {}
        # приоритет узла: чем больше трафик/соединения — тем ближе к центру (внутренние кольца);
        # «красные» (не отвечает/выключена) — в конец, наружу. Квантизация лог-шкалой, чтобы
        # мелкие колебания трафика не тасовали кольца постоянно.
        prios = {}
        prev_p = getattr(self, "_prio_prev", None)
        if prev_p is None:
            prev_p = {}
            self._prio_prev = prev_p
        for i_, inf_ in enumerate(infos1):
            tm_ = tmembers.get(inf_["name"]) or {}
            b_ = int(tm_.get("bytes") or 0)
            c_ = int(tm_.get("conns") or 0)
            if not inf_["enabled"] or inf_["alive"] is False:
                raw_ = -1
            elif b_ > 0 or c_ > 0:
                raw_ = 1 + int(min(40, math.log2(1.0 + b_ + c_ * 2048)))
            else:
                raw_ = 0
            # гистерезис ±1: мелкие колебания трафика не тасуют кольца
            old_ = prev_p.get(inf_["name"])
            if old_ is not None and abs(raw_ - old_) <= 1:
                raw_ = old_
            prev_p[inf_["name"]] = raw_
            prios[i_] = raw_
        by_member = ctx.get("by_member") or {}
        badges_w1 = {inf["name"]: [b[2] for b in (by_member.get(inf["name"]) or [])] for inf in infos1}
        ks_c = k_raw * 1.05 * max(0.5, min(1.0, k_n))
        if ks_c > k_raw * 1.05:
            ks_c = k_raw * 1.05
        for _ in range(48):
            ks = ks_c
            if ks < 0.04:
                break
            detail = 3 if ks >= 0.85 else (2 if ks >= 0.58 else (1 if ks >= 0.40 else 0))
            lay = self._ring_layout(infos1, ks, detail, R1, CH1, R_max, badges_w1, prios)
            if lay is not None:
                best = (ks, detail, lay[0], lay[1])
                break
            ks_c *= 0.86

        # центр «вход»
        rc = (R1 + 8) * (best[0] if best else 0.6)
        cr.set_source_rgba(0.42, 0.30, 0.74, 0.92)
        cr.arc(cx, cy, rc, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(0.95, 0.94, 1.0, 1.0)
        f1 = max(5.0, 11.5 * (best[0] if best else 0.6))
        cr.set_font_size(f1)
        s1 = self.tr_lang("вход")
        w1 = cr.text_extents(s1)[2]
        cr.move_to(cx - w1 / 2, cy - rc * 0.10)
        cr.show_text(s1)
        cr.set_font_size(max(4.5, 10.0 * (best[0] if best else 0.6)))
        s2 = ":" + str(front)
        w2 = cr.text_extents(s2)[2]
        cr.move_to(cx - w2 / 2, cy + rc * 0.55)
        cr.show_text(s2)

        if n == 0:
            cr.set_source_rgba(0.62, 0.59, 0.82, 0.9)
            cr.set_font_size(11 * k_raw)
            cr.move_to(cx + rc + 14 * k_raw, cy + 4 * k_raw)
            cr.show_text(self.tr_lang("подписок нет"))
            self._dbg = {"mode": "ring", "W": W, "H": H}
            return
        if best is None:
            # экстремально много подписей: просто точки по окружности
            ks, detail, rings, R_net = 0.05, 0, [], min(R_max, R_max)
            items = []
            rr = R_max * 0.6
            for i in range(n):
                ang = -math.pi / 2 + 2 * math.pi * i / n
                items.append((i, ang))
            rings = [(rr, items)]
        else:
            ks, detail, rings, R_net = best

        Rpx = R1 * ks
        km = ks
        label_boxes: list = []
        pos: dict = {}

        for r, items in rings:
            for idx, ang in items:
                pos[idx] = (cx + r * math.cos(ang), cy + r * math.sin(ang), ang, r)
        offs = ctx.get("offs") or {}
        freeze_ = set()
        if self._drag_idx is not None and 0 <= self._drag_idx < n:
            freeze_.add(str(subs[self._drag_idx].get("name") or ""))
        keys_ = {i: str(subs[i].get("name") or "") for i in pos}
        dyn_ = self._drift(t, [(keys_[i], (pos[i][0], pos[i][1])) for i in sorted(pos)],
                          [Rpx * 1.1] * len(pos), freeze_)
        adj = {i: (dyn_[keys_[i]][0] + offs.get(i, (0.0, 0.0))[0],
                   dyn_[keys_[i]][1] + offs.get(i, (0.0, 0.0))[1])
               for i in pos}

        # ---- линии от центра к узлам (конец линии идёт за перетаскиваемым узлом) ----
        for idx, (x, y, ang, r) in pos.items():
            ax, ay = adj[idx]
            dxn, dyn = ax - cx, ay - cy
            distn = math.hypot(dxn, dyn) or 1.0
            ux, uy = dxn / distn, dyn / distn
            tm = tmembers.get(subs[idx].get("name")) or {}
            conns = int(tm.get("conns") or 0)
            nbytes = int(tm.get("bytes") or 0)
            if conns > 0:
                alpha = min(0.85, 0.30 + 0.12 * math.log2(1 + nbytes / 512.0))
                lw = 1.4 + min(4.5, 1.1 * math.log2(1 + nbytes / 1024.0))
                col = (0.55, 0.50, 0.92, alpha)
            else:
                lw = 1.3
                col = (0.45, 0.40, 0.75, 0.16)
            # эластичная «ниточка»: опорные точки — как в покое (радиально от входа),
            # при перетаскивании тянутся за узлом → изгиб зависит от направления
            bx0, by0 = pos[idx][0], pos[idx][1]
            ux0, uy0 = math.cos(ang), math.sin(ang)
            p0r = (cx + rc * ux0, cy + rc * uy0)
            p3r = (bx0 - Rpx * 1.05 * ux0, by0 - Rpx * 1.05 * uy0)
            dxr, dyr = p3r[0] - p0r[0], p3r[1] - p0r[1]
            distr = math.hypot(dxr, dyr) or 1.0
            perpr = (-uy0, ux0)
            offr = 0.14 * distr * math.sin(t * 0.4 + idx)
            c1r = (p0r[0] + dxr * 0.33 + perpr[0] * offr, p0r[1] + dyr * 0.33 + perpr[1] * offr)
            c2r = (p0r[0] + dxr * 0.67 + perpr[0] * offr, p0r[1] + dyr * 0.67 + perpr[1] * offr)
            p0 = (cx + rc * ux, cy + rc * uy)
            p3 = (ax - Rpx * 1.05 * ux, ay - Rpx * 1.05 * uy)
            lend = (p3[0] - p3r[0], p3[1] - p3r[1])
            lstart = (p0[0] - p0r[0], p0[1] - p0r[1])
            c1 = (c1r[0] + lend[0] * 0.33 + lstart[0] * 0.60, c1r[1] + lend[1] * 0.33 + lstart[1] * 0.60)
            c2 = (c2r[0] + lend[0] * 0.72 + lstart[0] * 0.25, c2r[1] + lend[1] * 0.72 + lstart[1] * 0.25)
            cr.set_source_rgba(*col)
            cr.set_line_width(max(0.7, lw * max(0.6, ks)))
            cr.move_to(*p0)
            cr.curve_to(c1[0], c1[1], c2[0], c2[1], p3[0], p3[1])
            cr.stroke()
            if conns > 0 and detail >= 1:
                ndots = max(1, min(9, conns))
                spd = 0.35 + min(0.8, nbytes / 400000.0)
                for kk in range(ndots):
                    ph = (t * spd + kk / ndots + idx * 0.07) % 1.0
                    px, py = self._bez(p0, c1, c2, p3, ph)
                    cr.set_source_rgba(0.80, 0.70, 1.0, 0.9 * (1 - abs(ph - 0.5)))
                    cr.arc(px, py, (2.0 + (0.6 if nbytes > 30000 else 0.0)) * max(0.6, min(1.0, ks)),
                           0, 2 * math.pi)
                    cr.fill()

        # ---- узлы + подписи (наружу от круга) ----
        for idx in range(n):
            if idx not in pos:
                continue
            x, y, ang, r = pos[idx]
            self._node_hits.append((idx, x, y, Rpx))
            x, y = adj[idx]
            inf = infos1[idx]
            name = inf["name"]
            is_champ = name == champ_name
            ux, uy = math.cos(ang), math.sin(ang)
            self._draw_node_circle(cr, x, y, Rpx, inf, is_champ, t, km)
            self._hits.append((x - Rpx, y - Rpx, 2 * Rpx, 2 * Rpx, inf["tip"]))
            if detail < 1:
                continue
            cr.set_source_rgba(0.90, 0.88, 1.0, 0.95 if inf["enabled"] else 0.5)
            fs = 10.5 * ks
            cr.set_font_size(fs)
            nw = inf["name_w1"] * ks
            if abs(uy) > 0.5:
                # сверху/снизу от круга
                sgn = 1.0 if uy > 0 else -1.0
                base = y + sgn * (Rpx + 11 * ks) if uy > 0 else y - Rpx - 4 * ks
                cr.set_source_rgba(0.90, 0.88, 1.0, 0.95 if inf["enabled"] else 0.5)
                cr.set_font_size(fs)
                cr.move_to(x - nw / 2, base)
                cr.show_text(name)
                label_boxes.append((x - nw / 2, base - fs, x + nw / 2, base, name))
                if detail >= 2 and inf["node_w1"] and inf["enabled"] and inf["alive"] is not False:
                    chip_top = base + 4 * ks if uy > 0 else base - fs - 4 * ks - 13 * ks
                    self._draw_chip_row(cr, inf, x, chip_top, km)
                    nw_chip = inf["node_w1"] * ks
                    label_boxes.append((x - nw_chip / 2, chip_top, x + nw_chip / 2, chip_top + 13 * ks, "chip:" + name))
                    if detail >= 3 and inf["server"]:
                        cr.set_font_size(8.3 * ks)
                        cr.set_source_rgba(0.80, 0.78, 0.93, 0.9)
                        ay = chip_top + 13 * ks + 11 * ks if uy > 0 else chip_top - 3 * ks
                        aw = inf["addr_w1"] * ks
                        cr.move_to(x - aw / 2, ay)
                        cr.show_text(inf["server"])
                        label_boxes.append((x - aw / 2, ay - 8.3 * ks, x + aw / 2, ay, "addr:" + name))
            else:
                # слева/справа — вбок
                left = ux < 0
                tx = x - Rpx - 6 * ks if left else x + Rpx + 6 * ks
                align = "right" if left else "left"
                cr.set_source_rgba(0.90, 0.88, 1.0, 0.95 if inf["enabled"] else 0.5)
                cr.set_font_size(fs)
                cr.move_to(tx - nw if left else tx, y - 2 * ks)
                cr.show_text(name)
                label_boxes.append((tx - nw if left else tx, y - 2 * ks - fs, tx if left else tx + nw, y - 2 * ks, name))
                if detail >= 2 and inf["node_w1"] and inf["enabled"] and inf["alive"] is not False:
                    self._draw_chip_row(cr, inf, tx, y + 3 * ks, km, align=align)
                if detail >= 3 and inf["server"]:
                    cr.set_font_size(8.3 * ks)
                    cr.set_source_rgba(0.80, 0.78, 0.93, 0.9)
                    aw = inf["addr_w1"] * ks
                    cr.move_to(tx - aw if left else tx, y + 29 * ks)
                    cr.show_text(inf["server"])
            if is_champ and detail >= 1:
                cr.set_font_size(9.5 * ks)
                cr.set_source_rgba(0.93, 0.78, 0.35, 0.95)
                star_txt = self.tr_lang("★ чемпион")
                sw_ = self._tw(cr, star_txt, 9.5 * ks)
                if abs(uy) <= 0.5:
                    cr.move_to(x - sw_ / 2, y - Rpx - 15 * ks)
                elif uy < 0:      # узел сверху — звезда под ним (имя уже над кругом)
                    cr.move_to(x - sw_ / 2, y + Rpx + 34 * ks)
                else:
                    cr.move_to(x - sw_ / 2, y - Rpx - 17 * ks)
                cr.show_text(star_txt)
            # бейджи умных целей (как в списке)
            bws = by_member.get(name) or []
            if detail >= 2 and bws:
                has_chip = bool(inf["node_w1"] and inf["enabled"] and inf["alive"] is not False)
                has_addr = bool(detail >= 3 and inf["server"])
                for r_b, (tn, tip, tw1) in enumerate(bws[:2]):
                    tw = tw1 * ks
                    if abs(uy) > 0.5:
                        if uy > 0:
                            ty0 = y + Rpx + 14 * ks
                            if has_chip:
                                ty0 += 17 * ks
                            if has_addr:
                                ty0 += 12 * ks
                            ty = ty0 + r_b * 16 * ks
                        else:
                            top = y - Rpx - 14.5 * ks
                            if has_chip:
                                top -= 17 * ks
                            if has_addr:
                                top -= 11.5 * ks
                            ty = top - (r_b + 1) * 16 * ks
                        tx = x - tw / 2
                    else:
                        left = ux < 0
                        ty = y + 31 * ks + r_b * 16 * ks
                        tx = (x - Rpx - 6 * ks - tw) if left else (x + Rpx + 6 * ks)
                    self._round_rect(cr, tx, ty, tw, 13 * ks, 5 * ks)
                    cr.set_source_rgba(0.25, 0.55, 0.45, 0.75)
                    cr.fill()
                    cr.set_source_rgba(0.92, 0.97, 0.95, 1)
                    cr.set_font_size(9.5 * ks)
                    cr.move_to(tx + 6 * ks, ty + 10 * ks)
                    cr.show_text(tn)
                    self._hits.append((tx, ty, tw, 15 * ks, tip))
                    label_boxes.append((tx, ty, tx + tw, ty + 13 * ks, "badge:" + tn))

        # ---- внешний круг «Интернет» (без линии чемпиона) ----
        pulse = 0.5 + 0.5 * math.sin(t * 0.9)
        cr.set_source_rgba(0.45, 0.62, 0.90, 0.35 + 0.20 * pulse)
        cr.set_line_width(max(1.0, (1.3 + 0.5 * pulse) * ks))
        cr.arc(cx, cy, R_net, 0, 2 * math.pi)
        cr.stroke()
        cr.set_source_rgba(0.62, 0.70, 0.92, 0.95)
        f_net = max(5.0, 11.5 * ks)
        cr.set_font_size(f_net)
        net_txt = self.tr_lang("Интернет")
        itw = cr.text_extents(net_txt)[2]
        cr.move_to(cx - itw / 2, cy - R_net - 5 * ks)
        cr.show_text(net_txt)
        # ---- вокруг круга: живое свечение-градиент, зависит от скорости ----
        # скорость сглаживаем (EMA), поэтому интенсивность плавно переходит к новому значению
        spd_target = 0.0
        if traffic:
            spd_target = sum(int(v.get("bytes") or 0) for v in tmembers.values()) / max(1.0, float(traffic.get("window_s") or 20))
        if getattr(self, "_spd_ema", None) is None:
            self._spd_ema = spd_target
        else:
            dts = t - getattr(self, "_spd_t", t)
            if dts <= 0 or dts > 1.0:
                dts = 0.06
            self._spd_ema += (spd_target - self._spd_ema) * (1.0 - math.exp(-dts * 1.5))
        self._spd_t = t
        lvl = min(1.0, math.log2(1.0 + max(0.0, self._spd_ema) / 1024.0) / 8.0)   # 0..1 (лог. шкала)
        breath = 0.88 + 0.12 * math.sin(t * 0.9)
        a0 = (0.09 + 0.27 * lvl) * breath
        col_r = 0.42 + 0.10 * lvl
        col_g = 0.45 + 0.25 * lvl
        col_b = 0.88 - 0.16 * lvl
        halo = R_net + (26.0 + 110.0 * lvl) * ks
        grad = cairo.RadialGradient(cx, cy, R_net, cx, cy, halo)
        grad.add_color_stop_rgba(0.0, col_r, col_g, col_b, a0)
        grad.add_color_stop_rgba(0.45, col_r, col_g, col_b, a0 * 0.45)
        grad.add_color_stop_rgba(1.0, col_r, col_g, col_b, 0.0)
        cr.save()
        # ВАЖНО: new_path — иначе в контуре остаются глифы надписи «Интернет»
        # (show_text добавляет их в текущий путь), и even-odd заливает клин-«треугольник»
        cr.new_path()
        cr.arc(cx, cy, halo, 0, 2 * math.pi)
        cr.close_path()
        cr.new_sub_path()
        cr.arc_negative(cx, cy, R_net, 2 * math.pi, 0)
        cr.close_path()
        cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
        cr.set_source(grad)
        cr.fill()
        cr.restore()

        # ---- скорость и объём трафика в углу (снаружи круга) ----
        if traffic:
            txt = self._traffic_summary(traffic, tmembers, ctx.get("smart") or {})
            cr.set_font_size(10 * k_raw)
            cr.set_source_rgba(0.55, 0.80, 0.70, 0.9)
            tw_ = self._tw(cr, txt, 10 * k_raw)
            cr.move_to(W - tw_ - 16 * k_raw, 26 * k_raw)
            cr.show_text(txt)
        # заголовок — поверх всего, чтобы читался
        self._draw_header(cr, ctx, k_raw)
        self._dbg = {"mode": "ring", "W": W, "H": H, "ks": ks, "detail": detail,
                     "rings": [(r, len(it)) for r, it in rings], "R_net": R_net,
                     "cx": cx, "cy": cy, "n": n, "labels": label_boxes}


# ============================ Окно настроек ============================

class SettingsWindow(Gtk.Window):
    def __init__(self, app):
        self.lang = getattr(app, "lang", "ru")
        super().__init__(title=tr(self.lang, "NekoPool — пульт VPN-пула"))
        self.app = app
        _install_css()
        self.set_default_size(780, 680)
        self.connect("delete-event", self._on_delete)
        self._loading = False
        self._sig_subs = None
        self._sig_targets = None
        self._sig_sites = None
        self._stats_ver = -1
        self._pending_lang = None
        self._pending_lang_ts = 0.0
        self._lang_dirty = False
        self._pending_anim = None
        self._pending_anim_ts = 0.0

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        outer.set_border_width(10)
        self.add(outer)

        head = Gtk.Box(spacing=8)
        self.lbl_head = Gtk.Label(label="подключение к neko-pool…")
        self.lbl_head.set_xalign(0)
        self.lbl_head.set_use_markup(True)
        self.lbl_head.set_line_wrap(True)
        self.lbl_head.set_max_width_chars(60)
        head.pack_start(self.lbl_head, True, True, 0)
        btn_ref = Gtk.Button(label="Обновить")
        btn_ref.connect("clicked", lambda *_: self.app.refresh_now())
        head.pack_end(btn_ref, False, False, 0)
        outer.pack_start(head, False, False, 0)

        self.nb = Gtk.Notebook()
        outer.pack_start(self.nb, True, True, 0)

        self._build_tab_overview()
        self._build_tab_stats()
        self._build_tab_subs()
        self._build_tab_smart()
        self._build_tab_settings()
        self._build_tab_help()

        self.lbl_msg = Gtk.Label(label="")
        self.lbl_msg.set_xalign(0)
        self.lbl_msg.set_line_wrap(True)
        outer.pack_start(self.lbl_msg, False, False, 0)
        apply_lang_tree(self, self.lang)
        self._anim_id = GLib.timeout_add(60, self._anim_tick)
        self.connect("destroy", self._on_win_destroy)
        self.connect("size-allocate", self._on_size_allocate)

    def _on_win_destroy(self, *_a):
        try:
            GLib.source_remove(self._anim_id)
        except Exception:
            pass

    def _anim_tick(self):
        """Плавная анимация канвы (~16 к/с) независимо от опроса API."""
        try:
            if self.nb.get_current_page() == 0 and not getattr(self.app, "lite_mode", False):
                self.canvas.queue_draw()
        except Exception:
            pass
        return True

    def t(self, s: str) -> str:
        return tr(self.lang, s)

    # ---------------- вкладка Обзор ----------------
    def _build_tab_overview(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(8)
        topbar = Gtk.Box(spacing=6)
        lbl_anim = Gtk.Label(label="Схема:")
        lbl_anim.set_opacity(0.75)
        topbar.pack_start(lbl_anim, False, False, 0)
        self.btn_anim_list = Gtk.ToggleButton(label=self.t("список"))
        self.btn_anim_list.get_style_context().add_class("stat-chip")
        self.btn_anim_list.set_tooltip_text(self.t("обычная схема: вход слева, подписки в ряд"))
        self.btn_anim_list.connect("toggled", self._on_anim_toggle, "list")
        topbar.pack_start(self.btn_anim_list, False, False, 0)
        self.btn_anim_ring = Gtk.ToggleButton(label=self.t("кольцо"))
        self.btn_anim_ring.get_style_context().add_class("stat-chip")
        self.btn_anim_ring.set_tooltip_text(self.t(
            "кольцевая схема: вход в центре, подписки по кольцам, интернет — внешний круг"))
        self.btn_anim_ring.connect("toggled", self._on_anim_toggle, "ring")
        topbar.pack_start(self.btn_anim_ring, False, False, 0)
        topbar.set_halign(Gtk.Align.START)
        self.anim_topbar = topbar
        box.pack_start(topbar, False, False, 0)
        self.canvas = PoolCanvas(self.app)
        # текстовый обзор для слабых ПК (lite_mode): без анимации, просто таблица
        self.lite_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.lite_label = Gtk.Label(label="")
        self.lite_label.set_xalign(0)
        self.lite_label.set_yalign(0)
        self.lite_label.set_use_markup(True)
        self.lite_label.set_line_wrap(True)
        self.lite_label.set_selectable(True)
        sw_lite = Gtk.ScrolledWindow()
        sw_lite.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw_lite.add(self.lite_label)
        self.lite_box.pack_start(sw_lite, True, True, 0)
        self.ov_stack = Gtk.Stack()
        self.ov_stack.add_named(self.canvas, "anim")
        self.ov_stack.add_named(self.lite_box, "lite")
        self.ov_box = Gtk.Box(spacing=6)
        self.ov_box.pack_start(self.ov_stack, True, True, 0)
        # индикаторы сбоку от анимации: чем сейчас работает пул — службой или супервизором
        self.mode_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.mode_box.set_valign(Gtk.Align.START)
        self.lbl_mode_svc = Gtk.Label(label="")
        self.lbl_mode_svc.get_style_context().add_class("stat-chip")
        self.lbl_mode_svc.set_tooltip_text(self.t(
            "Служба пула (systemd --user proxy-pool.service): отдельный процесс под systemd — работает, "
            "даже когда трей закрыт; автозапуск при входе; перезапуск при падении. Загорается, когда "
            "пул работает через службу."))
        self.lbl_mode_sup = Gtk.Label(label="")
        self.lbl_mode_sup.get_style_context().add_class("stat-chip")
        self.lbl_mode_sup.set_tooltip_text(self.t(
            "Встроенный супервизор NekoPool: менеджер пула работает внутри приложения (трея), systemd не "
            "нужен; останавливается вместе с приложением. На Windows используется всегда. Загорается, "
            "когда пул работает через супервизор."))
        self.mode_box.pack_start(self.lbl_mode_svc, False, False, 0)
        self.mode_box.pack_start(self.lbl_mode_sup, False, False, 0)
        self.ov_box.pack_start(self.mode_box, False, False, 0)
        box.pack_start(self.ov_box, True, True, 0)

        self.lbl_svc = Gtk.Label(label="")
        self.lbl_svc.set_xalign(0)
        self.lbl_svc.set_line_wrap(True)
        box.pack_start(self.lbl_svc, False, False, 0)

        self.lbl_applied = Gtk.Label(label="")
        self.lbl_applied.set_xalign(0)
        self.lbl_applied.set_use_markup(True)
        self.lbl_applied.set_no_show_all(True)
        box.pack_start(self.lbl_applied, False, False, 0)

        bar = Gtk.Box(spacing=8)
        self.btn_apply = Gtk.Button(label="Применить")
        self.btn_apply.set_tooltip_text(self.t("Применить изменения (перезапуск пула)"))
        self.btn_apply.connect("clicked", self._on_apply)
        bar.pack_start(self.btn_apply, False, False, 0)
        self.btn_start = Gtk.Button(label="Запустить")
        self.btn_start.set_tooltip_text(self.t("Запустить пул"))
        self.btn_start.connect("clicked", self._on_start)
        bar.pack_start(self.btn_start, False, False, 0)
        self.btn_stop = Gtk.Button(label="Остановить")
        self.btn_stop.set_tooltip_text(self.t("Остановить пул"))
        self.btn_stop.connect("clicked", self._on_stop)
        bar.pack_start(self.btn_stop, False, False, 0)
        box.pack_start(bar, False, False, 0)

        self.lbl_hint = Gtk.Label(label="Изменения подписок/порта/настроек сохраняются в конфиг пула "
                                        "и вступают в силу после «Применить» (перезапуск proxy-pool).")
        self.lbl_hint.set_xalign(0)
        self.lbl_hint.set_line_wrap(True)
        self.lbl_hint.set_opacity(0.65)
        box.pack_start(self.lbl_hint, False, False, 0)
        self.nb.append_page(box, Gtk.Label(label="Обзор"))

    # ---------------- вкладка Статистика (компактно, как веб) ----------------
    def _build_tab_stats(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(8)
        top = Gtk.Box(spacing=8)
        top.pack_start(Gtk.Label(label="Период:"), False, False, 0)
        self.combo_period = Gtk.ComboBoxText()
        for h, lab in ((1, "1ч"), (6, "6ч"), (24, "24ч"), (72, "72ч")):
            self.combo_period.append(str(h), lab)
        self.combo_period.connect("changed", self._on_period_changed)
        top.pack_start(self.combo_period, False, False, 0)
        self.lbl_stats_head = Gtk.Label(label="")
        self.lbl_stats_head.set_opacity(0.65)
        top.pack_start(self.lbl_stats_head, True, True, 0)
        box.pack_start(top, False, False, 0)

        self._stat_chips: dict = {}
        self._stats_filter = None          # None = «Общая» (все блоки)
        self._sig_stat_blocks = None
        self._chips_w = 0

        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        # под-вкладки-группы статистики — внутри прокрутки, чтобы не держать минимум окна
        self.stats_chips_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        inner.pack_start(self.stats_chips_rows, False, False, 0)
        self.stats_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        inner.pack_start(self.stats_box, False, False, 0)
        sw.add(inner)
        box.pack_start(sw, True, True, 0)
        self.nb.append_page(box, Gtk.Label(label="Статистика"))

    def _on_period_changed(self, combo):
        if self._loading:
            return
        pid = combo.get_active_id()
        if pid:
            self.app.set_period(int(pid))

    def _stats_section(self, title, widget):
        exp = Gtk.Expander()
        lbl = Gtk.Label(label=title)
        lbl.get_style_context().add_class("sect-title")
        lbl.set_xalign(0)
        exp.set_label_widget(lbl)
        exp.set_expanded(True)
        exp.add(widget)
        self.stats_box.pack_start(exp, False, False, 0)

    @staticmethod
    def _sect(text: str) -> Gtk.Label:
        """Заголовок секции — зелёным, чтобы отличался от строк значений."""
        lbl = Gtk.Label(label=text)
        lbl.get_style_context().add_class("sect-title")
        lbl.set_xalign(0)
        return lbl

    def _show(self, key: str) -> bool:
        """Показывать ли блок при выбранной под-вкладке (None = «Общая»)."""
        return self._stats_filter in (None, key)

    def _rebuild_stat_chips(self, blocks) -> None:
        for ch in list(self.stats_chips_rows.get_children()):
            self.stats_chips_rows.remove(ch)
        chips = [(None, "Общая")] + [(k, t) for k, t in
                                     (("champion", "Чемпион"), ("counters", "Счётчики"),
                                      ("members", "Members"), ("services", "Сервисы"),
                                      ("timeline", "Хроника"), ("llm", "LLM-пробы"),
                                      ("scan", "Скан нод")) if k in blocks]
        self._stat_chips = {}
        for key, title in chips:
            b = Gtk.ToggleButton(label=self.t(title))
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.get_style_context().add_class("stat-chip")
            b.set_tooltip_text(self.t("показать только эту группу"))
            b.set_active(self._stats_filter == key)
            b.connect("toggled", self._on_chip_toggle, key)
            self._stat_chips[key] = b
        self._layout_stat_chips(self.get_allocation().width or 600)
        self.stats_chips_rows.show_all()

    def _layout_stat_chips(self, width: int):
        """Разложить чипы по строкам (перенос при нехватке ширины)."""
        if not self._stat_chips:
            return
        for ch in list(self.stats_chips_rows.get_children()):
            for sub in list(ch.get_children()):
                ch.remove(sub)          # отвязать чипы от старой строки
            self.stats_chips_rows.remove(ch)
        avail = max(220, (width or 600) - 28)
        row = Gtk.Box(spacing=6)
        used = 0
        for key, b in self._stat_chips.items():
            bw = b.get_preferred_width()[0] + 6
            if used and used + bw > avail:
                self.stats_chips_rows.pack_start(row, False, False, 0)
                row = Gtk.Box(spacing=6)
                used = 0
            row.pack_start(b, False, False, 0)
            used += bw
        if row.get_children():
            self.stats_chips_rows.pack_start(row, False, False, 0)
        self.stats_chips_rows.show_all()

    def _on_chip_toggle(self, btn, key):
        if self._loading:
            return
        if not btn.get_active():
            self._loading = True
            btn.set_active(True)
            self._loading = False
            return
        self._loading = True
        for k, b in self._stat_chips.items():
            b.set_active(k == key)
        self._loading = False
        self._stats_filter = key
        self._stats_ver = -1
        self._update_stats()

    def _on_probes_run(self, *_):
        def do():
            self.app.client.post("/api/probes/run")
        self._bg(do, "LLM-пробы запущены — обновится через пару секунд")

    def _on_probes_detect(self, *_):
        box = {"n": 0}

        def do():
            r = self.app.client.post("/api/probes/detect-local", {"add": True})
            box["n"] = len(r.get("found") or [])

        def after():
            n = box["n"]
            self._note((self.t("найдено локальных LLM-серверов") + f": {n}") if n
                       else self.t("локальные LLM-серверы не найдены"))
        self._bg(do, "поиск локальных LLM-серверов завершён", on_ok=after)

    def _on_edit_probes(self, *_):
        try:
            cur = (self.app.client.get("/api/probes/targets") or {}).get("targets") or []
        except ApiError as e:
            self._note(str(e), True)
            return
        dlg = Gtk.Dialog(title=tr(self.lang, "Цели LLM-проб"), transient_for=self, modal=True)
        dlg.add_buttons(tr(self.lang, "Отмена"), Gtk.ResponseType.CANCEL,
                        tr(self.lang, "Применить"), Gtk.ResponseType.OK)
        dlg.set_default_size(480, 360)
        area = dlg.get_content_area()
        area.set_border_width(8)
        note = Gtk.Label(label=tr(self.lang, "По одному в строке: «имя URL». URL — http:// или https://."))
        note.set_xalign(0)
        note.set_line_wrap(True)
        note.set_max_width_chars(52)
        area.pack_start(note, False, False, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        tv = Gtk.TextView()
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        sw.set_shadow_type(Gtk.ShadowType.IN)
        tv.get_buffer().set_text("\n".join(f"{t.get('name', '')} {t.get('url', '')}" for t in cur))
        sw.add(tv)
        area.pack_start(sw, True, True, 0)
        area.show_all()
        resp = dlg.run()
        buf = tv.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        dlg.destroy()
        if resp != Gtk.ResponseType.OK:
            return
        targets = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) >= 2:
                targets.append({"name": parts[0], "url": parts[1]})
        def do():
            self.app.client.put("/api/probes/targets", {"targets": targets})
        self._bg(do, "цели LLM-проб сохранены")

    @staticmethod
    def _dim(txt):
        lbl = Gtk.Label(label=txt)
        lbl.set_xalign(0)
        lbl.set_opacity(0.7)
        return lbl

    def _update_stats(self):
        app = self.app
        ver = getattr(app, "stats_version", 0)
        if ver == self._stats_ver:
            return
        self._stats_ver = ver
        for ch in self.stats_box.get_children():
            self.stats_box.remove(ch)
        stats = getattr(app, "stats", None) or {}
        status = app.status or {}
        settings = (app.state or {}).get("settings") or {}
        blocks = {b.strip() for b in str(settings.get("tray_stats_blocks") or "").split(",") if b.strip()}
        sig = ",".join(sorted(blocks))
        if sig != self._sig_stat_blocks:
            self._sig_stat_blocks = sig
            self._rebuild_stat_chips(blocks)
        period = getattr(app, "period", 24)
        if self.combo_period.get_active_id() != str(period):
            self._loading = True
            if not self.combo_period.set_active_id(str(period)):
                self.combo_period.set_active_id("24")
            self._loading = False
        self.lbl_stats_head.set_text(f"{self.t('период')}: {period} ч · {time.strftime('%H:%M:%S')}")

        # --- чемпион ---
        champ = status.get("champion") or {}
        if "champion" in blocks and self._show("champion"):
            w = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            if champ:
                age = max(0, int(time.time() - float(champ.get("ts") or 0)))
                lbl = Gtk.Label()
                lbl.set_xalign(0)
                lbl.set_markup(f"<span foreground='#b9a7ff' weight='bold'>{GLib.markup_escape_text(str(champ.get('name') or '—'))}</span> · "
                               f"{self.t('порт')} {champ.get('port')} · EMA {champ.get('ms')} ms · {age} с")
                w.pack_start(lbl, False, False, 0)
            else:
                w.pack_start(self._dim("нет данных"), False, False, 0)
            self._stats_section(self.t("Чемпион"), w)

        # --- счётчики ---
        counts = status.get("counts") or {}
        if "counters" in blocks and self._show("counters"):
            lbl = Gtk.Label()
            lbl.set_xalign(0)
            lbl.set_text(
                f"{self.t('смен чемпиона')}: {counts.get('champion_switches_24h', '—')} · "
                f"rescan: {counts.get('rescans_24h', '—')} · "
                f"{self.t('исчерпано')}: {counts.get('exhausted_24h', '—')} · "
                f"{self.t('нод в БД')}: {counts.get('nodes_total', '—')} · "
                f"{self.t('подписок')}: {counts.get('subscriptions', '—')}")
            self._stats_section(self.t("Счётчики"), lbl)

        # --- members + спарклайны ---
        if "members" in blocks and self._show("members"):
            w = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            series = ((stats.get("checks") or {}).get("series") or {})
            mrows = status.get("members") or []
            for m in mrows:
                row = Gtk.Box(spacing=8)
                ok = bool(m.get("ok"))
                name_l = Gtk.Label()
                name_l.set_xalign(0)
                name_l.set_size_request(170, -1)
                name_l.set_markup(
                    f"<span foreground='#b9a7ff' weight='bold'>{GLib.markup_escape_text(str(m.get('member')))}</span> "
                    f"<span foreground='{'#7bd88f' if ok else '#ff7b7b'}'>{'✓' if ok else '✗'}</span>"
                    + (f" {m.get('latency_ms')} ms" if m.get("latency_ms") is not None else ""))
                row.pack_start(name_l, False, False, 0)
                row.pack_start(Sparkline(series.get(m.get("member")) or []), True, True, 0)
                w.pack_start(row, False, False, 0)
            if not mrows:
                w.pack_start(self._dim("нет данных"), False, False, 0)
            zebra_box(w)
            self._stats_section(self.t("Members") + " — " + self.t("история задержек по member'ам за период"), w)

        # --- матрица сервисов ---
        svcs = status.get("services") or {}
        if "services" in blocks and self._show("services"):
            w = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            snames = []
            for mm in svcs.values():
                for sn in (mm or {}):
                    if sn not in snames:
                        snames.append(sn)
            for mname, mm in svcs.items():
                mm = mm or {}
                parts = [f"<span foreground='#b9a7ff' weight='bold'>{GLib.markup_escape_text(str(mname))}</span>"]
                for sn in snames[:8]:
                    v = mm.get(sn) or {}
                    col = "#7bd88f" if v.get("ok") else "#ff7b7b"
                    parts.append(f"{GLib.markup_escape_text(sn)} "
                                 f"<span foreground='{col}'>{'✓' if v.get('ok') else '✗'}</span>")
                lbl = Gtk.Label()
                lbl.set_xalign(0)
                lbl.set_markup("  ".join(parts))
                w.pack_start(lbl, False, False, 0)
            if not svcs:
                w.pack_start(self._dim("нет данных"), False, False, 0)
            zebra_box(w)
            self._stats_section(self.t("Сервисы") + " — " + self.t("матрица сервисов (последняя проверка)"), w)

        # --- хроника ---
        if "timeline" in blocks and self._show("timeline"):
            w = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            events = stats.get("timeline") or []
            for e in events[:15]:
                lbl = Gtk.Label()
                lbl.set_xalign(0)
                hm = f"<small>{time.strftime('%H:%M:%S', time.localtime(e.get('ts') or 0))}</small>  "
                mem = str(e.get("member") or "")
                txs = str(e.get("text") or "")
                if mem and txs.startswith(mem):
                    rest = txs[len(mem):].lstrip(" →:")
                    lbl.set_markup(hm + f"<span foreground='#b9a7ff' weight='bold'>{GLib.markup_escape_text(mem)}</span> "
                                   + GLib.markup_escape_text(rest))
                else:
                    lbl.set_markup(hm + GLib.markup_escape_text(txs))
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                lbl.set_tooltip_text(txs)
                w.pack_start(lbl, False, False, 0)
            if not events:
                w.pack_start(self._dim("пусто"), False, False, 0)
            zebra_box(w)
            self._stats_section(self.t("Хроника событий") + " — " + self.t("последние события"), w)

        # --- LLM-пробы: только настроенные цели (probes.json) + управление ---
        if "llm" in blocks and self._show("llm"):
            w = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            pdata = stats.get("probes") or {}
            latest = {t.get("name"): t for t in (pdata.get("targets") or [])}
            conf = pdata.get("configured") or []
            for c in conf:
                name = str(c.get("name") or "?")
                lt = latest.get(name) or {}
                if lt:
                    ok = bool(lt.get("ok"))
                    state = f"<span foreground='{'#7bd88f' if ok else '#ff7b7b'}'>{'✓' if ok else '✗'}</span>"
                    ms = f" · {lt['ms']:.0f} ms" if lt.get("ms") is not None else ""
                    code = f" [{lt.get('code')}]" if lt.get("code") else ""
                else:
                    state = "<span foreground='#8a8494'>—</span>"
                    ms = code = ""
                lbl = Gtk.Label()
                lbl.set_xalign(0)
                lbl.set_markup(f"{state} <span foreground='#b9a7ff' weight='bold'>"
                               f"{GLib.markup_escape_text(name)}</span>{ms}{code} "
                               f"<small>({GLib.markup_escape_text(str(c.get('kind') or ''))})</small>")
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                lbl.set_tooltip_text(str(c.get("url") or ""))
                w.pack_start(lbl, False, False, 0)
            if not conf:
                w.pack_start(self._dim(self.t("целей нет — нажмите «Цели…»")), False, False, 0)
            brow = Gtk.Box(spacing=6)
            b_run = Gtk.Button(label=self.t("Пробить"))
            b_run.connect("clicked", self._on_probes_run)
            brow.pack_start(b_run, False, False, 0)
            b_det = Gtk.Button(label=self.t("Найти локальные"))
            b_det.set_tooltip_text(self.t("скан 127.0.0.1: llama.cpp / Ollama"))
            b_det.connect("clicked", self._on_probes_detect)
            brow.pack_start(b_det, False, False, 0)
            b_ed = Gtk.Button(label=self.t("Цели…"))
            b_ed.connect("clicked", self._on_edit_probes)
            brow.pack_start(b_ed, False, False, 0)
            w.pack_start(brow, False, False, 0)
            zebra_box(w)
            self._stats_section(self.t("LLM-пробы") + " — " + self.t("цели настраиваются кнопкой «Цели…»"), w)

        # --- скан ---
        if "scan" in blocks and self._show("scan"):
            w = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            cov = stats.get("coverage") or []
            for c in cov[:16]:
                tot = c.get("total") or 0
                okn = c.get("ok_n") or 0
                pct = (100.0 * okn / tot) if tot else 0
                av = f"~{c.get('avg_ms'):.0f} ms" if c.get("avg_ms") is not None else "—"
                lbl = Gtk.Label()
                lbl.set_xalign(0)
                lbl.set_markup(f"<span foreground='#b9a7ff' weight='bold'>{GLib.markup_escape_text(str(c.get('member')))}</span>"
                               f" · {GLib.markup_escape_text(str(c.get('service')))} · {okn}/{tot} ({pct:.0f}%) · {av}")
                w.pack_start(lbl, False, False, 0)
            if not cov:
                w.pack_start(self._dim("скан ещё не выполнялся"), False, False, 0)
            zebra_box(w)
            self._stats_section(self.t("Скан нод") + " — " + self.t("покрытие сервисов по нодам"), w)

        self.stats_box.show_all()

    # ---------------- вкладка Подписки ----------------
    def _build_tab_subs(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(8)

        act = Gtk.Box(spacing=8)
        act.pack_start(Gtk.Label(label="Активных подписок:"), False, False, 0)
        self.spin_active = Gtk.SpinButton()
        self.spin_active.set_range(0, 99)
        self.spin_active.set_increments(1, 1)
        self.spin_active.connect("value-changed", self._on_active_changed)
        act.pack_start(self.spin_active, False, False, 0)
        self.lbl_active_total = Gtk.Label(label="")
        act.pack_start(self.lbl_active_total, False, False, 0)
        box.pack_start(act, False, False, 0)

        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_min_content_height(140)
        self.subs_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sw.add(self.subs_box)
        box.pack_start(sw, True, True, 0)

        add = Gtk.Frame()
        add.set_label_widget(self._sect("Добавить подписку"))
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        v.set_border_width(8)
        r1 = Gtk.Box(spacing=6)
        r1.pack_start(Gtk.Label(label="Имя (необязательно):"), False, False, 0)
        self.ent_name = Gtk.Entry()
        self.ent_name.set_placeholder_text("авто: имя файла / домен")
        self.ent_name.set_width_chars(18)
        r1.pack_start(self.ent_name, False, False, 0)
        v.pack_start(r1, False, False, 0)
        v.pack_start(Gtk.Label(label="URL или путь (можно несколько строк):"), False, False, 0)
        sw_src = Gtk.ScrolledWindow()
        sw_src.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw_src.set_min_content_height(56)
        sw_src.set_shadow_type(Gtk.ShadowType.IN)   # видимая рамка поля ввода подписки
        self.ent_source = Gtk.TextView()
        self.ent_source.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.ent_source.set_left_margin(4)
        self.ent_source.set_top_margin(2)
        sw_src.add(self.ent_source)
        v.pack_start(sw_src, False, False, 0)
        btn_add = Gtk.Button(label="Добавить")
        btn_add.set_halign(Gtk.Align.START)
        btn_add.connect("clicked", self._on_add_sub)
        v.pack_start(btn_add, False, False, 0)
        add.add(v)
        box.pack_start(add, False, False, 0)

        self.nb.append_page(box, Gtk.Label(label="Подписки"))

    # ---------------- вкладка Умный выбор ----------------
    def _build_tab_smart(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(8)

        top = Gtk.Box(spacing=10)
        self.sw_smart = Gtk.Switch()
        self.sw_smart.connect("state-set", self._on_smart_toggle)
        top.pack_start(self.sw_smart, False, False, 0)
        lbl_smart_title = Gtk.Label(label="Умный выбор: лучшая подписка и нода под сервис/сайт")
        lbl_smart_title.get_style_context().add_class("sect-title")
        lbl_smart_title.set_line_wrap(True)
        lbl_smart_title.set_max_width_chars(30)
        top.pack_start(lbl_smart_title, True, True, 0)
        top.pack_start(Gtk.Label(label="  порт:"), False, False, 0)
        self.spin_smart_port = Gtk.SpinButton()
        self.spin_smart_port.set_range(1024, 65535)
        self.spin_smart_port.set_increments(1, 1)
        self.spin_smart_port.connect("value-changed", self._on_smart_port_changed)
        top.pack_start(self.spin_smart_port, False, False, 0)
        box.pack_start(top, False, False, 0)

        self.lbl_smart_state = Gtk.Label(label="")
        self.lbl_smart_state.set_xalign(0)
        self.lbl_smart_state.set_line_wrap(True)
        self.lbl_smart_state.set_max_width_chars(60)
        box.pack_start(self.lbl_smart_state, False, False, 0)

        byp = Gtk.Box(spacing=6)
        byp.pack_start(Gtk.Label(label="Исключения (напрямую):"), False, False, 0)
        self.ent_bypass = Gtk.Entry()
        self.ent_bypass.set_placeholder_text("*.vk.com, vk.com, …")
        self.ent_bypass.set_width_chars(12)
        self.ent_bypass.set_hexpand(True)
        self.ent_bypass.connect("activate", self._on_add_bypass)
        byp.pack_start(self.ent_bypass, True, True, 0)
        b_byp = Gtk.Button(label="Добавить")
        b_byp.connect("clicked", self._on_add_bypass)
        byp.pack_start(b_byp, False, False, 0)
        b_byp_list = Gtk.Button(label="Список…")
        b_byp_list.set_tooltip_text("открыть список для ручного редактирования")
        b_byp_list.connect("clicked", self._on_edit_bypass)
        byp.pack_start(b_byp_list, False, False, 0)
        box.pack_start(byp, False, False, 0)

        sw_bp = Gtk.ScrolledWindow()
        sw_bp.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        sw_bp.set_min_content_height(30)
        self.bypass_box = Gtk.Box(spacing=6)
        sw_bp.add(self.bypass_box)
        box.pack_start(sw_bp, False, False, 0)
        self._bypass_list: list[str] = []
        self._bypass_sig = None

        box.pack_start(self._sect("Цели (сервисы из pool.json + свои сайты):"), False, False, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(110)
        self.targets_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sw.add(self.targets_box)
        box.pack_start(sw, True, True, 0)

        add = Gtk.Box(spacing=6)
        self.ent_t_name = Gtk.Entry()
        self.ent_t_name.set_placeholder_text("имя цели")
        self.ent_t_name.set_width_chars(12)
        add.pack_start(self.ent_t_name, False, False, 0)
        self.ent_t_url = Gtk.Entry()
        self.ent_t_url.set_placeholder_text("URL сайта (https://example.com)")
        add.pack_start(self.ent_t_url, True, True, 0)
        b_add_t = Gtk.Button(label="Добавить цель")
        b_add_t.connect("clicked", self._on_add_target)
        add.pack_start(b_add_t, False, False, 0)
        box.pack_start(add, False, False, 0)

        sites_head = Gtk.Box(spacing=6)
        lbl_sites = self._sect("Частые сайты (из трафика через умный порт):")
        lbl_sites.set_line_wrap(True)
        sites_head.pack_start(lbl_sites, True, True, 0)
        sites_head.pack_start(Gtk.Label(label="период:"), False, False, 0)
        self.combo_sites_period = Gtk.ComboBoxText()
        for key, lab in (("all", "вся история"), ("10s", "10 сек"), ("1m", "минута"),
                         ("5m", "5 мин"), ("15m", "15 мин"), ("45m", "45 мин"),
                         ("3h", "3 часа"), ("12h", "12 ч"), ("24h", "24 ч"),
                         ("7d", "неделя"), ("30d", "месяц")):
            self.combo_sites_period.append(key, lab)
        self.combo_sites_period.set_active_id("all")
        self.combo_sites_period.connect("changed", self._on_sites_period)
        sites_head.pack_start(self.combo_sites_period, False, False, 0)
        self.btn_smart_gear = Gtk.Button(label="⚙")
        self.btn_smart_gear.get_style_context().add_class("stat-chip")
        self.btn_smart_gear.set_tooltip_text(self.t("настройки: лимит истории и логов (из истории частых сайтов)"))
        self.btn_smart_gear.connect("clicked", self._on_goto_history)
        sites_head.pack_start(self.btn_smart_gear, False, False, 0)
        box.pack_start(sites_head, False, False, 0)
        sw2 = Gtk.ScrolledWindow()
        sw2.set_min_content_height(70)
        self.sites_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sw2.add(self.sites_box)
        box.pack_start(sw2, True, True, 0)

        self.nb.append_page(box, Gtk.Label(label="Умный выбор"))

    # ---------------- вкладка Настройки ----------------
    def _build_tab_settings(self):
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(8)
        box.set_valign(Gtk.Align.START)
        sw.add(box)

        def make_grid():
            g = Gtk.Grid(column_spacing=8, row_spacing=6)
            g.set_border_width(8)
            g.set_valign(Gtk.Align.START)
            return g

        def mk_item(text_label, widget):
            lbl = Gtk.Label(label=text_label) if text_label else None
            if lbl is not None:
                lbl.set_xalign(0)
                lbl.set_line_wrap(True)     # подписи переносятся → нет горизонтальной прокрутки
            return (lbl, widget)

        def mk_sub(text):
            """Подзаголовок подкатегории (зелёный, на всю ширину строки)."""
            lbl = self._sect(text)
            lbl.set_margin_top(6)
            lbl._full_row = True
            return (None, lbl)

        # ---- Hiddify ----
        frame_h = Gtk.Frame()
        frame_h.set_label_widget(self._sect("Hiddify"))
        vh = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.grid_h = make_grid()
        self.ent_hiddify = Gtk.Entry()
        self.ent_hiddify.set_placeholder_text("автопоиск: /opt/hiddify/HiddifyCli")
        self.ent_hiddify.set_width_chars(42)
        b_find = Gtk.Button(label="Найти")
        b_find.connect("clicked", self._on_hiddify_find)
        self._items_h = [mk_item("Путь к HiddifyCli / Hiddify:", self.ent_hiddify), (None, b_find)]
        vh.pack_start(self.grid_h, False, False, 0)
        self.lbl_hiddify = Gtk.Label(label="")
        self.lbl_hiddify.set_xalign(0)
        self.lbl_hiddify.set_line_wrap(True)
        self.lbl_hiddify.set_max_width_chars(60)
        self.lbl_hiddify.set_margin_start(8)
        vh.pack_start(self.lbl_hiddify, False, False, 0)
        frame_h.add(vh)
        box.pack_start(frame_h, False, False, 0)

        # ---- Параметры пула ----
        frame_p = Gtk.Frame()
        frame_p.set_label_widget(self._sect("Параметры пула (pool.json)"))
        self.grid_p = make_grid()
        self.spin_check_int = Gtk.SpinButton()
        self.spin_check_int.set_range(5, 3600)
        self.spin_check_to = Gtk.SpinButton()
        self.spin_check_to.set_range(2, 120)
        self.ent_check_url = Gtk.Entry()
        self.ent_check_url.set_width_chars(34)
        self.spin_svc_int = Gtk.SpinButton()
        self.spin_svc_int.set_range(30, 86400)
        self.spin_front = Gtk.SpinButton()
        self.spin_front.set_range(1024, 65535)
        self._items_p = [
            mk_sub("Проверки"),
            mk_item("Интервал проверки, с:", self.spin_check_int),
            mk_item("Таймаут проверки, с:", self.spin_check_to),
            mk_item("Check URL:", self.ent_check_url),
            mk_item("Проверка сервисов, с:", self.spin_svc_int),
            mk_sub("Выход"),
            mk_item("Порт выхода (front):", self.spin_front),
        ]
        frame_p.add(self.grid_p)
        box.pack_start(frame_p, False, False, 0)

        # ---- Настройки приложения ----
        frame_a = Gtk.Frame()
        frame_a.set_label_widget(self._sect("Настройки приложения"))
        self.grid_a = make_grid()
        self.spin_smart_int = Gtk.SpinButton()
        self.spin_smart_int.set_range(10, 86400)
        self.spin_smart_topk = Gtk.SpinButton()
        self.spin_smart_topk.set_range(1, 50)
        self.spin_threshold = Gtk.SpinButton()
        self.spin_threshold.set_range(1, 100000)
        self.combo_lang = Gtk.ComboBoxText()
        self.combo_lang.append_text("ru")
        self.combo_lang.append_text("en")
        self.combo_lang.connect("changed", self._on_lang_changed)
        self.chk_notify = Gtk.CheckButton(label="Уведомления")
        self.chk_autostart = Gtk.CheckButton(label="Автозапуск")
        self.chk_supervisor = Gtk.CheckButton(label="Супервизор пула")
        self.blk_checks = {}
        for key, lab in (("champion", "Чемпион"), ("counters", "Счётчики"), ("members", "Members"),
                         ("services", "Сервисы"), ("timeline", "Хроника событий"),
                         ("llm", "LLM-пробы"), ("scan", "Скан нод")):
            self.blk_checks[key] = Gtk.CheckButton(label=lab)
        self.spin_tray_period = Gtk.SpinButton()
        self.spin_tray_period.set_range(1, 720)
        self.spin_tray_refresh = Gtk.SpinButton()
        self.spin_tray_refresh.set_range(2, 600)
        self.spin_hist_mb = Gtk.SpinButton()
        self.spin_hist_mb.set_range(0, 1000000)
        self.spin_hist_mb.set_increments(50, 500)
        self.spin_logs_mb = Gtk.SpinButton()
        self.spin_logs_mb.set_range(0, 100000)
        self.spin_logs_mb.set_increments(5, 50)
        self.spin_traffic_days = Gtk.SpinButton()
        self.spin_traffic_days.set_range(1, 365)
        self.spin_traffic_days.set_increments(1, 7)
        self.chk_lite = Gtk.CheckButton(label="Текстовый режим")
        self.lbl_storage = Gtk.Label(label="")
        self.lbl_storage.set_xalign(0)
        self.lbl_storage.set_line_wrap(True)
        for sp_ in (self.spin_check_int, self.spin_check_to, self.spin_svc_int, self.spin_smart_int,
                    self.spin_smart_topk, self.spin_threshold, self.spin_tray_period, self.spin_tray_refresh,
                    self.spin_hist_mb, self.spin_logs_mb, self.spin_traffic_days, self.spin_smart_port):
            sp_.set_width_chars(8)
        # подписи чекбоксов — с многоточием и ограничением ширины, чтобы не наезжали на соседей
        for cb_ in (self.chk_notify, self.chk_autostart, self.chk_supervisor, self.chk_lite,
                    *self.blk_checks.values()):
            lab_ = cb_.get_child()
            if isinstance(lab_, Gtk.Label):
                lab_.set_ellipsize(Pango.EllipsizeMode.END)
                lab_.set_max_width_chars(20)
        self._item_hist = mk_item("Лимит истории, МБ (0 — без лимита):", self.spin_hist_mb)
        self._items_a = [
            mk_sub("Умный выбор"),
            mk_item("Умный: интервал, с:", self.spin_smart_int),
            mk_item("Топ-K кандидатов:", self.spin_smart_topk),
            mk_item("Порог «частого» сайта:", self.spin_threshold),
            mk_sub("Интерфейс"),
            mk_item("Язык:", self.combo_lang),
            (None, self.chk_notify),
            (None, self.chk_lite),
            mk_sub("Трей и статистика"),
            (None, self.chk_autostart),
            (None, self.chk_supervisor),
            mk_item("Период статистики, ч:", self.spin_tray_period),
            mk_item("Обновление статистики, с:", self.spin_tray_refresh),
            mk_sub("Блоки вкладки «Статистика»"),
        ] + [(None, cb) for cb in self.blk_checks.values()] + [
            mk_sub("Хранение и трафик"),
            self._item_hist,
            mk_item("Лимит логов, МБ (0 — без лимита):", self.spin_logs_mb),
            mk_item("Период трафика, дн:", self.spin_traffic_days),
            (None, self.lbl_storage),
        ]
        frame_a.add(self.grid_a)
        box.pack_start(frame_a, False, False, 0)

        # ---- Служба пула (systemd --user): установить / удалить / вкл-выкл ----
        frame_s = Gtk.Frame()
        frame_s.set_label_widget(self._sect("Служба пула (systemd --user)"))
        vs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        vs.set_border_width(8)
        self.lbl_pool_unit = Gtk.Label(label="")
        self.lbl_pool_unit.set_xalign(0)
        self.lbl_pool_unit.set_line_wrap(True)
        self.lbl_pool_unit.set_selectable(True)
        vs.pack_start(self.lbl_pool_unit, False, False, 0)
        row_s = Gtk.Box(spacing=6)
        row_s.set_halign(Gtk.Align.START)
        self.btn_unit_install = Gtk.Button(label=self.t("Установить службу"))
        self.btn_unit_install.set_tooltip_text(self.t(
            "Создать systemd-юнит службы пула (~/.config/systemd/user/proxy-pool.service), "
            "включить автозапуск и запустить."))
        self.btn_unit_install.connect("clicked", lambda *_: self._on_pool_unit("install"))
        row_s.pack_start(self.btn_unit_install, False, False, 0)
        self.btn_unit_remove = Gtk.Button(label=self.t("Удалить службу"))
        self.btn_unit_remove.set_tooltip_text(self.t(
            "Остановить службу, отключить автозапуск и удалить её юнит."))
        self.btn_unit_remove.connect("clicked", lambda *_: self._on_pool_unit("remove"))
        row_s.pack_start(self.btn_unit_remove, False, False, 0)
        self.btn_unit_toggle = Gtk.ToggleButton(label=self.t("Включить"))
        self.btn_unit_toggle.set_tooltip_text(self.t(
            "Включить / отключить службу пула: включение — автозапуск при входе + запуск сейчас; "
            "отключение — остановка и снятие автозапуска. Служба (systemd --user proxy-pool.service) — "
            "отдельный процесс под systemd: работает, даже когда трей закрыт, и перезапускается systemd."))
        self.btn_unit_toggle.connect("toggled", self._on_pool_unit_toggle)
        row_s.pack_start(self.btn_unit_toggle, False, False, 0)
        vs.pack_start(row_s, False, False, 0)
        self.lbl_pool_unit_hint = Gtk.Label(label=self.t(
            "Служба пула (systemd --user proxy-pool.service) — отдельный процесс: работает, даже когда "
            "трей закрыт, автозапуск при входе, перезапуск при падении. Встроенный супервизор — менеджер "
            "пула внутри NekoPool (трея): без systemd, но живёт только пока запущен трей/приложение. "
            "Они заменяют друг друга — включайте что-то одно."))
        self.lbl_pool_unit_hint.set_xalign(0)
        self.lbl_pool_unit_hint.set_line_wrap(True)
        self.lbl_pool_unit_hint.set_opacity(0.7)
        vs.pack_start(self.lbl_pool_unit_hint, False, False, 0)
        frame_s.add(vs)
        box.pack_start(frame_s, False, False, 0)

        self._set_cols = 0
        self._relayout_scheduled = False
        self._relayout_settings(980)
        for w, tip in (
            (self.ent_hiddify, "Путь к бинарю HiddifyCli (Linux) или sing-box.exe (Windows), которым пул проверяет ноды и сервисы. Пусто — автопоиск."),
            (self.spin_check_int, "Как часто пул опрашивает member'ов (Clash API) и обновляет задержки нод, секунды."),
            (self.spin_check_to, "Таймаут одной проверки ноды/сервиса, секунды."),
            (self.ent_check_url, "URL проверки доступности через ноду (ожидается HTTP 204)."),
            (self.spin_svc_int, "Как часто проверяются сервисы (YouTube, Telegram, …) по каждой ноде, секунды."),
            (self.spin_front, "Главный порт выхода пула — на него направляют приложения (по умолчанию 12335). После смены нажмите «Применить»."),
            (self.spin_smart_int, "Интервал автоматического подбора лучшей ноды для целей умного выбора, секунды."),
            (self.spin_smart_topk, "Сколько лучших кандидатов проверяется при подборе ноды для цели."),
            (self.spin_threshold, "Минимум обращений к сайту, чтобы он считался «частым» и предлагался как цель."),
            (self.combo_lang, "Язык интерфейса NekoPool (трей и веб-панель)."),
            (self.chk_notify, "Показывать уведомления о событиях пула (смена чемпиона, падения сервисов и т.п.)."),
            (self.chk_autostart, "Запускать трей NekoPool автоматически при входе в систему."),
            (self.chk_lite, "Облегчённый режим для слабых ПК: вместо анимации — текстовая таблица подписок, "
                            "статусов, активных нод и умных целей. Анимация канвы отключается."),
            (self.spin_hist_mb, "Максимальный размер истории (history.db), МБ. При превышении старые записи "
                                "удаляются. 0 — без ограничения."),
            (self.spin_logs_mb, "Максимальный размер каждого *.log пула, МБ. При превышении старые записи "
                                "замещаются новыми (файл подрезается). 0 — без ограничения."),
            (self.spin_traffic_days, "За сколько дней показывать суммарный объём трафика рядом со скоростью в анимации."),
            (self.chk_supervisor, "Встроенный супервизор: менеджер пула запускается внутри NekoPool (трея) и "
                                  "держится, пока запущено приложение — systemd не нужен. Альтернатива — служба "
                                  "пула (systemd --user proxy-pool.service): отдельный процесс, живёт без трея, "
                                  "автозапуск при входе, перезапуск при падении. Включайте что-то одно. "
                                  "На Windows используется всегда."),
        ):
            w.set_tooltip_text(self.t(tip))
        self.combo_sites_period.set_tooltip_text(self.t(
            "За какой период считать частые сайты (по логу обращений через умный порт)."))
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        page.pack_start(sw, True, True, 0)
        bar_s = Gtk.Box(spacing=8)
        bar_s.set_border_width(8)
        self.btn_save_all = Gtk.Button(label=self.t("Сохранить изменения"))
        self.btn_save_all.set_tooltip_text(self.t(
            "Сохранить всё: параметры пула (pool.json) и настройки приложения. Кнопка всегда видна "
            "внизу справа, вне прокрутки."))
        self.btn_save_all.connect("clicked", self._on_save_all)
        bar_s.pack_end(self.btn_save_all, False, False, 0)
        page.pack_start(bar_s, False, False, 0)
        self.nb.append_page(page, Gtk.Label(label="Настройки"))

    def _settings_cols_need(self, cols: int) -> int:
        """Какой минимум ширины нужен гридам настроек при данном числе колонок."""
        need = 0
        for grid, items in ((getattr(self, "grid_h", None), getattr(self, "_items_h", [])),
                            (getattr(self, "grid_p", None), getattr(self, "_items_p", [])),
                            (getattr(self, "grid_a", None), getattr(self, "_items_a", []))):
            if grid is None or not items:
                continue
            rows: dict = {}
            row, col = 0, 0
            for lbl, w in items:
                if getattr(w, "_full_row", False):
                    col = 0
                    row += 1
                    need = max(need, w.get_preferred_width()[0] + 14)
                    continue
                if col >= cols:
                    col = 0
                    row += 1
                rows[row] = rows.get(row, 0) + ((lbl.get_preferred_width()[0] + 6) if lbl is not None else 0) \
                    + w.get_preferred_width()[0] + 18
                col += 1
            if rows:
                need = max(need, max(rows.values()))
        return need

    def _pick_settings_cols(self, width: int) -> int:
        """3/2/1 колонок — столько, сколько реально влезает по ширине (без h-прокрутки).

        Запас (110/70 px) — на рамки, отступы и заголовки секций, чтобы колонки не
        распирали окно и его можно было сузить (иначе min-width окна запирает 3 колонки).
        """
        need3 = self._settings_cols_need(3)
        if need3 and need3 <= width - 110:
            return 3
        need2 = self._settings_cols_need(2)
        if need2 and need2 <= width - 70:
            return 2
        return 1

    def _relayout_settings(self, width: int):
        """Адаптивная вёрстка настроек: колонки по фактической ширине виджетов."""
        self._layout_settings(self._pick_settings_cols(width))

    def _build_tab_help(self):
        """Вкладка «Помощь»: о программе, версия, лог изменений и справка."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(14)

        frame_about = Gtk.Frame()
        frame_about.set_label_widget(self._sect(self.t("О программе")))
        va = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        va.set_border_width(10)
        lbl_name = Gtk.Label()
        lbl_name.set_markup(f"<big><b>NekoPool {GLib.markup_escape_text(__version__)}</b></big>")
        lbl_name.set_xalign(0)
        va.pack_start(lbl_name, False, False, 0)
        lbl_ver = Gtk.Label(label=f"{self.t('Версия')}: {__version__}")
        lbl_ver.set_xalign(0)
        lbl_ver.set_selectable(True)
        va.pack_start(lbl_ver, False, False, 0)
        lbl_desc = Gtk.Label()
        lbl_desc.set_xalign(0)
        lbl_desc.set_line_wrap(True)
        lbl_desc.set_max_width_chars(78)
        lbl_desc.set_text(self.t(
            "NekoPool — пульт управления и наблюдатель за VPN-пулом proxy-pool: живая схема пула "
            "(анимация «список» и «кольцо» или текстовый режим), статистика (чемпион, задержки, "
            "сервисы, хроника, LLM-пробы, скан нод), подписки (файлы и URL, массовое добавление "
            "списком), умный выбор лучшей ноды под сервис/сайт с отдельным smart-фронтом и "
            "исключениями, настройки пула и приложения, лимиты истории и логов, служба systemd "
            "или встроенный супервизор, трей, веб-панель и MCP-сервер для агентов."))
        va.pack_start(lbl_desc, False, False, 0)
        link = Gtk.LinkButton(uri="https://github.com/TemplarD/neko-pool",
                              label="github.com/TemplarD/neko-pool")
        link.set_halign(Gtk.Align.START)
        va.pack_start(link, False, False, 0)
        frame_about.add(va)
        box.pack_start(frame_about, False, False, 0)

        frame_docs = Gtk.Frame()
        frame_docs.set_label_widget(self._sect(self.t("Документация")))
        vd = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        vd.set_border_width(10)
        row = Gtk.Box(spacing=8)
        row.set_halign(Gtk.Align.START)
        btn_log = Gtk.Button(label=self.t("Лог изменений"))
        btn_log.set_tooltip_text(self.t("Открыть окно с логом изменений версий (CHANGELOG.md)."))
        btn_log.connect("clicked", lambda *_: self._show_doc("CHANGELOG.md", self.t("Лог изменений")))
        row.pack_start(btn_log, False, False, 0)
        btn_help = Gtk.Button(label=self.t("Справка"))
        btn_help.set_tooltip_text(self.t(
            "Открыть справку: о программе, как всё устроено и описание разделов управления."))
        btn_help.connect("clicked", lambda *_: self._show_doc(
            "HELP.en.md" if getattr(self.app, "lang", "ru") == "en" else "HELP.md", self.t("Справка")))
        row.pack_start(btn_help, False, False, 0)
        vd.pack_start(row, False, False, 0)
        lbl_docs = Gtk.Label()
        lbl_docs.set_xalign(0)
        lbl_docs.set_line_wrap(True)
        lbl_docs.set_max_width_chars(78)
        lbl_docs.set_opacity(0.75)
        lbl_docs.set_text(self.t(
            "«Лог изменений» — история версий (CHANGELOG.md). «Справка» — подробное руководство: "
            "сначала в общем виде, затем по разделам управления (обзор, статистика, подписки, "
            "умный выбор, настройки, служба пула)."))
        vd.pack_start(lbl_docs, False, False, 0)
        frame_docs.add(vd)
        box.pack_start(frame_docs, False, False, 0)

        self.nb.append_page(box, Gtk.Label(label=self.t("Помощь")))

    def _show_doc(self, filename: str, title: str):
        """Окно с текстом документа из пакета/репозитория (CHANGELOG.md, docs/HELP*.md)."""
        path = config.docs_file(filename)
        text = ""
        if path is not None:
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                text = ""
        if not text:
            text = self.t("Файл документации не найден в пакете.")
        dlg = Gtk.Dialog(title=title, transient_for=self, modal=False)
        dlg.set_default_size(780, 640)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_cursor_visible(False)
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        tv.set_left_margin(14)
        tv.set_right_margin(14)
        tv.set_top_margin(10)
        tv.set_bottom_margin(10)
        tv.get_buffer().set_text(text)
        sw.add(tv)
        dlg.get_content_area().pack_start(sw, True, True, 0)
        dlg.add_button(self.t("Закрыть"), Gtk.ResponseType.CLOSE)
        dlg.connect("response", lambda d, *_: d.destroy())
        dlg.show_all()

    def _layout_settings(self, cols: int):
        if cols == getattr(self, "_set_cols", None):
            return
        self._set_cols = cols
        for grid, items in ((self.grid_h, self._items_h), (self.grid_p, self._items_p),
                            (self.grid_a, self._items_a)):
            for ch in list(grid.get_children()):
                grid.remove(ch)
            row = 0
            col = 0
            for lbl, w in items:
                if getattr(w, "_full_row", False):
                    if col != 0:
                        row += 1
                        col = 0
                    grid.attach(w, 0, row, cols * 2, 1)
                    row += 1
                    continue
                is_chk_ = isinstance(w, Gtk.CheckButton)
                w.set_hexpand(not is_chk_)
                if is_chk_:
                    w.set_halign(Gtk.Align.START)
                if cols == 1:
                    if lbl is not None:
                        grid.attach(lbl, 0, row, 1, 1)
                        row += 1
                        if not is_chk_:
                            w.set_halign(Gtk.Align.FILL)
                        grid.attach(w, 0, row, 1, 1)
                        row += 1
                    else:
                        grid.attach(w, 0, row, 1, 1)
                        row += 1
                else:
                    if col >= cols:
                        col = 0
                        row += 1
                    if lbl is not None:
                        grid.attach(lbl, col * 2, row, 1, 1)
                        grid.attach(w, col * 2 + 1, row, 1, 1)
                    else:
                        grid.attach(w, col * 2, row, 2, 1)
                    col += 1
            grid.show_all()
            grid.queue_resize()

    def _on_size_allocate(self, _w, alloc):
        """Не перекладываем грид прямо в size-allocate (аллокация уже идёт) — через idle."""
        cols = self._pick_settings_cols(alloc.width)
        if cols != getattr(self, "_set_cols", None) and not getattr(self, "_relayout_scheduled", False):
            self._relayout_scheduled = True
            GLib.idle_add(self._relayout_idle, cols)
        if abs(alloc.width - getattr(self, "_chips_w", 0)) > 40 and getattr(self, "_stat_chips", None):
            self._chips_w = alloc.width
            GLib.idle_add(self._layout_stat_chips, alloc.width)

    def _relayout_idle(self, cols):
        self._relayout_scheduled = False
        self._layout_settings(cols)
        return False

    # ---------------- обновление вида ----------------
    def update_view(self):
        app = self.app
        if app.last_error:
            self.lbl_head.set_markup(f"<span foreground='#ff7b7b'>нет связи: {GLib.markup_escape_text(app.last_error)}</span>")
        else:
            st = app.state or {}
            status = app.status or {}
            svc = (st.get("service") or {}).get("state") or "?"
            champ = (status.get("champion") or {})
            port = (st.get("pool") or {}).get("front_port")
            champ_txt = f"{champ.get('name')} · {champ.get('ms')} ms" if champ else "—"
            self.lbl_head.set_markup(
                f"<b>proxy-pool:</b> {svc}   <b>порт:</b> {port}   <b>чемпион:</b> {champ_txt}")
            self.lbl_svc.set_text(
                f"сервис: {svc} · front-порт: {port} · подписок: "
                f"{sum(1 for s in (st.get('subscriptions') or []) if s.get('enabled'))}/"
                f"{len(st.get('subscriptions') or [])}")
            if st.get("pool_applied") is False:
                self.lbl_applied.set_markup(
                    "<span foreground='#f7c77d'>⚠ "
                    + GLib.markup_escape_text(self.t("есть неприменённые изменения — нажмите «Применить»"))
                    + "</span>")
                self.lbl_applied.show()
            else:
                self.lbl_applied.hide()
            self._update_mode_indicators(st)

        self._update_subs()
        self._update_smart()
        self._update_settings_fields()
        self._update_stats()
        self._render_lite_text()
        if not getattr(self.app, "lite_mode", False):
            self.canvas.queue_draw()
        apply_lang_tree(self, self.lang)

    def _update_mode_indicators(self, st):
        """Индикаторы у анимации: чем сейчас работает пул — службой или встроенным супервизором."""
        pu = st.get("pool_unit") or {}
        sup = st.get("supervisor") or {}
        mode = (st.get("service") or {}).get("mode")
        sup_act = bool(mode == "supervisor" and sup.get("alive", False))
        svc_act = bool(pu.get("active") == "active") and not sup_act
        for lbl_, on_, txt_ in ((getattr(self, "lbl_mode_svc", None), svc_act, "служба"),
                                (getattr(self, "lbl_mode_sup", None), sup_act, "супервизор")):
            if lbl_ is None:
                continue
            col_ = "#7bd88f" if on_ else "#8a86a8"
            dot_ = "●" if on_ else "○"
            lbl_.set_markup(f"<span foreground='{col_}'>{dot_} {GLib.markup_escape_text(self.t(txt_))}</span>")

    def _update_subs(self):
        st = self.app.state or {}
        subs = st.get("subscriptions") or []
        sig = json.dumps([[s.get("name"), s.get("enabled"), s.get("nodes"), s.get("source")] for s in subs])
        if sig != self._sig_subs:
            self._sig_subs = sig
            for ch in self.subs_box.get_children():
                self.subs_box.remove(ch)
            self._loading = True
            try:
                for i, s in enumerate(subs):
                    row = Gtk.Box(spacing=6)
                    chk = Gtk.CheckButton()
                    chk.set_active(bool(s.get("enabled")))
                    chk.connect("toggled", self._on_sub_toggled, s.get("name"))
                    row.pack_start(chk, False, False, 0)
                    col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                    top = Gtk.Label()
                    top.set_markup(f"<b>{GLib.markup_escape_text(str(s.get('name')))}</b>  "
                                   f"нод: {s.get('nodes')}  ·  mixed {s.get('mixed_port')} / clash {s.get('clash_port')}")
                    top.set_xalign(0)
                    src = Gtk.Label()
                    src.set_markup(f"<small>{GLib.markup_escape_text(str(s.get('source') or '—'))}</small>")
                    src.set_xalign(0)
                    src.set_ellipsize(Pango.EllipsizeMode.END)
                    src.set_max_width_chars(40)
                    src.set_tooltip_text(str(s.get("source") or ""))
                    col.pack_start(top, False, False, 0)
                    col.pack_start(src, False, False, 0)
                    row.pack_start(col, True, True, 0)
                    bdel = Gtk.Button(label="Удалить")
                    bdel.connect("clicked", self._on_del_sub, s.get("name"))
                    row.pack_start(bdel, False, False, 0)
                    self.subs_box.pack_start(zebra(i, row), False, False, 0)
                self.subs_box.show_all()
            finally:
                self._loading = False
        enabled = sum(1 for s in subs if s.get("enabled"))
        self._loading = True
        try:
            self.spin_active.set_range(0, max(1, len(subs)))
            self.spin_active.set_value(enabled)
        finally:
            self._loading = False
        self.lbl_active_total.set_text(f"из {len(subs)}")

    def _update_smart(self):
        smart = self.app.smart or {}
        svc = smart.get("service") or {}
        st = self.app.state or {}
        settings = st.get("settings") or {}
        self._loading = True
        try:
            self.sw_smart.set_active(bool(settings.get("smart_enabled")))
            if not self.spin_smart_port.has_focus():
                self.spin_smart_port.set_value(int(settings.get("smart_port") or 12336))
        finally:
            self._loading = False
        if svc.get("enabled"):
            state = "работает" if svc.get("front_running") else "запускается"
            bind = "порт слушается" if svc.get("front_bound") else (svc.get("front_error") or "порт не слушается")
            stats = svc.get("stats") or {}
            traffic = smart.get("traffic") or {}
            tr_bytes = sum(int(v.get("bytes") or 0) for v in (traffic.get("members") or {}).values())
            direct = f", напрямую {stats.get('direct')}" if stats.get("direct") else ""
            self.lbl_smart_state.set_text(
                f"smart-фронт: {state} · 127.0.0.1:{svc.get('port')} · {bind} · "
                f"соединений: {stats.get('connections', 0)} "
                f"(smart {stats.get('smart', 0)}, чемпион {stats.get('champion', 0)}{direct}) · "
                f"активных: {traffic.get('active', stats.get('active', 0))} · {tr_bytes / 1024:.0f} КБ")
        else:
            self.lbl_smart_state.set_text("smart-выбор выключен")
        bp = str(smart.get("bypass") or "")
        if bp != self._bypass_sig:
            self._bypass_sig = bp
            self._bypass_list = parse_bypass(bp)
            self._render_bypass_chips(self._bypass_list)

        targets = smart.get("targets") or []
        health = smart.get("health") or {}
        sig = json.dumps([[t.get("name"), t.get("enabled"), t.get("assign_member"), t.get("assign_node"),
                           t.get("assign_ms"),
                           [(b.get("member"), b.get("node"), b.get("ms")) for b in (t.get("best") or [])]]
                          for t in targets] + [t.get("url") for t in targets] + [health])
        if sig != self._sig_targets:
            self._sig_targets = sig
            for ch in self.targets_box.get_children():
                self.targets_box.remove(ch)
            for i, t in enumerate(targets):
                row = Gtk.Box(spacing=6)

                def mcol(m):
                    return "#7bd88f" if health.get(m) else "#ff7b7b"

                b = (t.get("best") or [])
                if b:
                    bm = b[0].get("member")
                    best_txt = (f"<span foreground='{mcol(bm)}'>{GLib.markup_escape_text(str(bm))}</span>:"
                                f"{GLib.markup_escape_text(str(b[0].get('node')))} "
                                f"<span foreground='#7bd88f'>{b[0].get('ms')} ms</span>")
                else:
                    best_txt = "—"
                asg = t.get("assign_member")
                if asg:
                    as_ms = t.get("assign_ms")
                    as_txt = (f" → <span foreground='{mcol(asg)}'>{GLib.markup_escape_text(str(asg))}</span>:"
                              f"{GLib.markup_escape_text(str(t.get('assign_node')))}"
                              + (f" <span foreground='#7bd88f'>{as_ms} ms</span>" if as_ms is not None else ""))
                else:
                    as_txt = ""
                lbl = Gtk.Label()
                lbl.set_markup(f"<b>{GLib.markup_escape_text(str(t.get('name')))}</b> "
                               f"<small>({GLib.markup_escape_text(str(t.get('kind') or ''))})</small>  "
                               f"лучшая: {best_txt}{as_txt}")
                lbl.set_xalign(0)
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                lbl.set_max_width_chars(44)
                if t.get("url"):
                    lbl.set_tooltip_text(str(t.get("url")))
                row.pack_start(lbl, True, True, 0)
                bp = Gtk.Button(label="Подобрать")
                bp.connect("clicked", self._on_pick, t.get("name"))
                row.pack_start(bp, False, False, 0)
                if asg:
                    bc = Gtk.Button(label="Сбросить")
                    bc.connect("clicked", self._on_clear_assign, t.get("name"))
                    row.pack_start(bc, False, False, 0)
                if t.get("kind") == "site":
                    bd = Gtk.Button(label="✕")
                    bd.connect("clicked", self._on_del_target, t.get("name"))
                    row.pack_start(bd, False, False, 0)
                self.targets_box.pack_start(zebra(i, row), False, False, 0)
            self.targets_box.show_all()

        sites = smart.get("sites") or []
        sigs = json.dumps([[s.get("host"), s.get("hits")] for s in sites])
        if sigs != self._sig_sites:
            self._sig_sites = sigs
            for ch in self.sites_box.get_children():
                self.sites_box.remove(ch)
            for i, s in enumerate(sites[:20]):
                row = Gtk.Box(spacing=6)
                lbl = Gtk.Label()
                aps = s.get("apps") or []
                app_names = ", ".join(str(a.get("app")) for a in aps[:3] if a.get("app"))
                app_markup = (f"<span foreground='#8a86a8'> · {GLib.markup_escape_text(app_names)}</span>"
                              if app_names else "")
                lbl.set_markup(f"{GLib.markup_escape_text(str(s.get('host')))} — "
                               f"<b>{s.get('hits')}</b> обр.{app_markup}")
                if aps:
                    lbl.set_tooltip_text("приложения: " + ", ".join(
                        f"{a.get('app') or '—'} ({a.get('hits')})" for a in aps))
                lbl.set_xalign(0)
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                row.pack_start(lbl, True, True, 0)
                ba = Gtk.Button(label="+ цель")
                ba.connect("clicked", self._on_site_to_target, s.get("host"))
                row.pack_start(ba, False, False, 0)
                self.sites_box.pack_start(zebra(i, row), False, False, 0)
            if not sites:
                self.sites_box.pack_start(Gtk.Label(label="пока пусто — трафик через умный порт ещё не шёл"), False, False, 0)
            self.sites_box.show_all()

    def _on_sites_period(self, combo):
        pid = combo.get_active_id() or "all"
        if pid == getattr(self.app, "sites_period", "all"):
            return
        self.app.sites_period = pid
        self.app.refresh_now()

    def _on_pool_unit(self, action):
        """Установить / удалить службу пула (systemd --user)."""
        msgs = {"install": "служба пула установлена и запущена", "remove": "служба пула удалена"}
        self._bg(lambda: self.app.client.post("/api/control/pool-unit", {"action": action}),
                 msgs.get(action, "служба пула: готово"))

    def _on_pool_unit_toggle(self, btn):
        """Включить (автозапуск + старт) или выключить (стоп + отключить) службу пула."""
        if getattr(self, "_loading", False):
            return
        action = "enable" if btn.get_active() else "disable"
        self._bg(lambda: self.app.client.post("/api/control/pool-unit", {"action": action}),
                 "служба пула включена" if action == "enable" else "служба пула выключена")

    def _on_goto_history(self, *_):
        """Шестерёнка у «соединений»: открыть Настройки и подсветить лимит истории."""
        self.nb.set_current_page(4)
        self._flash_hist_tick = 0
        self._flash_history_step()

    def _flash_history_step(self):
        """Мигание строки «Лимит истории, МБ» (12 шагов × 260 мс)."""
        n = getattr(self, "_flash_hist_tick", 0)
        widgets = [self._item_hist[0], self.spin_hist_mb]
        if n >= 12:
            for w in widgets:
                w.get_style_context().remove_class("flash-on")
            self._flash_hist_tick = 0
            return False
        on = (n % 2) == 0
        for w in widgets:
            sc = w.get_style_context()
            if on:
                sc.add_class("flash-on")
            else:
                sc.remove_class("flash-on")
        self._flash_hist_tick = n + 1
        GLib.timeout_add(260, self._flash_history_step)
        return False

    def _fmt_bytes(self, n) -> str:
        """Байты → «960 МБ» / «1.02 ГБ» (единицы локализуются)."""
        return fmt_bytes(n, self.lang)

    def _update_storage_info(self, st):
        """Строка «История: 960 МБ (лимит …) · логи: …» — обновляем нечасто (каждые ~15 с или при сдвиге >5 МБ)."""
        storage = st.get("storage") or {}
        db_b = int(storage.get("db_bytes") or 0)
        logs_b = int(storage.get("logs_bytes") or 0)
        now = time.time()
        prev = getattr(self, "_storage_prev", None)
        if prev is not None and (now - prev[2] < 15
                                 and abs(db_b - prev[0]) < 5 * 1048576
                                 and abs(logs_b - prev[1]) < 2 * 1048576):
            return
        self._storage_prev = (db_b, logs_b, now)
        settings = st.get("settings") or {}
        hl = int(settings.get("history_max_mb") or 0)
        ll = int(settings.get("logs_max_mb") or 0)
        lim_db = f"лимит {hl} МБ" if hl else "без лимита"
        lim_lg = f"лимит {ll} МБ/файл" if ll else "без лимита"
        self.lbl_storage.set_markup(
            f"<b>История (БД):</b> {self._fmt_bytes(db_b)} · {lim_db}   ·   "
            f"<b>логи пула:</b> {self._fmt_bytes(logs_b)} · {lim_lg}")

    def _apply_lite_mode(self, lite: bool):
        """Включить/выключить облегчённый текстовый обзор (без анимации)."""
        lite = bool(lite)
        if getattr(self.app, "lite_mode", False) != lite:
            self.app.lite_mode = lite
        if getattr(self, "_lite_shown", None) == lite:
            return
        self._lite_shown = lite
        if lite:
            self.ov_stack.set_visible_child_name("lite")
            self.anim_topbar.hide()
            self._render_lite_text()
        else:
            self.ov_stack.set_visible_child_name("anim")
            self.anim_topbar.show_all()

    def _render_lite_text(self):
        """Текстовая таблица вместо анимации: подписки, статусы, активные ноды, умные цели."""
        if not getattr(self.app, "lite_mode", False):
            return
        app = self.app
        st = app.state or {}
        status = app.status or {}
        smart = app.smart or {}
        cur = app.current or {}
        subs = st.get("subscriptions") or []
        mstate = {m.get("member"): m for m in (status.get("members") or [])}
        champ = status.get("champion") or {}
        esc = GLib.markup_escape_text
        svc = (st.get("service") or {}).get("state") or "?"
        port = (st.get("pool") or {}).get("front_port")
        lines = ["<b>Обзор · текстовый режим (анимация отключена)</b>",
                 f"сервис: {esc(str(svc))} · вход: 127.0.0.1:{esc(str(port))} · подписок: {len(subs)}"]
        if champ:
            lines.append(f"чемпион: <b>{esc(str(champ.get('name')))}</b> · {esc(str(champ.get('ms')))} ms")
        lines.append("")
        lines.append("<span font_family='monospace'><b>подписка         статус        активная нода         умные цели</b>")
        targets = smart.get("targets") or []
        for sb in subs:
            nm = str(sb.get("name") or "")
            if not sb.get("enabled"):
                lines.append(f"{esc(nm):<17} выключена")
                continue
            m = mstate.get(nm) or {}
            if m.get("ok") is None:
                stat = "нет проверок"
            elif m.get("ok"):
                stat = f"✓ {m.get('latency_ms') if m.get('latency_ms') is not None else '?'} ms"
            else:
                stat = "✗ не отвечает"
            ci = cur.get(nm) or {}
            node = str(ci.get("node") or "—")
            if len(node) > 20:
                node = node[:19] + "…"
            tg = [t for t in targets if t.get("assign_member") == nm]
            tg_txt = ", ".join(str(t.get("name")) + (f" {t.get('assign_ms')}ms" if t.get("assign_ms") is not None else "")
                               for t in tg)
            lines.append(f"{esc(nm):<17} {esc(stat):<13} {esc(node):<21} {esc(tg_txt)}")
        lines.append("</span>")
        tr = smart.get("traffic") or {}
        if tr:
            tbv = sum(int(v.get("bytes") or 0) for v in (tr.get("members") or {}).values())
            ws = float(tr.get("window_s") or 20)
            lines.append("")
            lines.append(f"{self.t('трафик за')} {ws:.0f} {self.t('с')}: {self._fmt_bytes(tbv)} · "
                         f"≈ {fmt_speed(tbv / ws if ws else 0, self.lang)}"
                         f" · соединений: {int(tr.get('active') or 0)}")
        if targets:
            lines.append("")
            lines.append("<b>Умные цели:</b>")
            for t in targets:
                lines.append("  " + esc(str(t.get("name"))) + f" → {esc(str(t.get('assign_member')))}:{esc(str(t.get('assign_node') or ''))}"
                             + (f" ({t.get('assign_ms')} ms)" if t.get("assign_ms") is not None else ""))
        self.lite_label.set_markup("\n".join(lines))

    def _update_settings_fields(self):
        st = self.app.state or {}
        settings = st.get("settings") or {}
        pool = st.get("pool") or {}
        hid = st.get("hiddify") or {}
        for w in (self.ent_hiddify, self.spin_check_int, self.spin_check_to, self.ent_check_url,
                  self.spin_svc_int, self.spin_smart_int, self.spin_smart_topk, self.spin_threshold,
                  self.combo_lang, self.chk_notify, self.chk_autostart):
            if w.has_focus():
                continue
        if not self.ent_hiddify.has_focus():
            self.ent_hiddify.set_text(str(settings.get("hiddify_bin") or ""))
        self.lbl_hiddify.set_text(
            f"найден: {hid.get('detected') or '—'} · будет использован: {hid.get('run') or '—'}")
        if not self.spin_check_int.has_focus():
            self.spin_check_int.set_value(int(pool.get("check_interval_sec") or 30))
        if not self.spin_check_to.has_focus():
            self.spin_check_to.set_value(int(pool.get("check_timeout_sec") or 8))
        if not self.ent_check_url.has_focus():
            self.ent_check_url.set_text(str(pool.get("check_url") or ""))
        if not self.spin_svc_int.has_focus():
            self.spin_svc_int.set_value(int(pool.get("service_check_interval_sec") or 300))
        if not self.spin_front.has_focus():
            self.spin_front.set_value(int(pool.get("front_port") or 12335))
        if not self.spin_smart_int.has_focus():
            self.spin_smart_int.set_value(int(settings.get("smart_interval_sec") or 300))
        if not self.spin_smart_topk.has_focus():
            self.spin_smart_topk.set_value(int(settings.get("smart_top_k") or 5))
        if not self.spin_threshold.has_focus():
            self.spin_threshold.set_value(int(settings.get("auto_site_threshold") or 20))
        if not self.chk_notify.has_focus():
            self.chk_notify.set_active(bool(settings.get("notifications")))
        if not self.chk_autostart.has_focus():
            self.chk_autostart.set_active(bool(settings.get("autostart")))
        if not self.spin_hist_mb.has_focus():
            self.spin_hist_mb.set_value(int(settings.get("history_max_mb") or 0))
        if not self.spin_logs_mb.has_focus():
            self.spin_logs_mb.set_value(int(settings.get("logs_max_mb") or 0))
        if not self.spin_traffic_days.has_focus():
            self.spin_traffic_days.set_value(int(settings.get("traffic_period_days") or 7))
        if not self.chk_lite.has_focus():
            self.chk_lite.set_active(bool(settings.get("lite_mode")))
        self._update_storage_info(st)
        self._apply_lite_mode(bool(settings.get("lite_mode")))
        pu = st.get("pool_unit") or {}
        if pu:
            inst = bool(pu.get("installed"))
            en = bool(pu.get("enabled"))
            act = str(pu.get("active") or "absent")
            st_txt = "установлена" if inst else "не установлена"
            if inst:
                st_txt += f" · автозапуск: {'да' if en else 'нет'} · {'активна' if act == 'active' else act}"
            if not pu.get("manager") and not inst:
                st_txt += " · proxy-pool-manager не найден"
            self.lbl_pool_unit.set_markup(
                f"<b>Служба пула:</b> {GLib.markup_escape_text(st_txt)}"
                f"<span foreground='#8a86a8'>  {GLib.markup_escape_text(str(pu.get('path') or ''))}</span>")
            self._loading = True
            self.btn_unit_install.set_sensitive(not inst)
            self.btn_unit_remove.set_sensitive(inst)
            self.btn_unit_toggle.set_sensitive(inst)
            self.btn_unit_toggle.set_label(self.t("Отключить") if en else self.t("Включить"))
            self.btn_unit_toggle.set_active(en)
            self._loading = False
        if not self.chk_supervisor.has_focus():
            self.chk_supervisor.set_active(bool(settings.get("supervisor_enabled")))
        mode = settings.get("anim_mode") or "list"
        if getattr(self, "_pending_anim", None):
            if mode == self._pending_anim or time.time() - getattr(self, "_pending_anim_ts", 0) > 8:
                self._pending_anim = None
            else:
                mode = self._pending_anim      # ждём подтверждения сервера, не откатываем
        if getattr(self.app, "anim_mode", "list") != mode:
            self.app.anim_mode = mode
            try:
                self.canvas.queue_draw()
            except Exception:
                pass
        want_ring = mode == "ring"
        if getattr(self, "btn_anim_ring", None) is not None:
            if (self.btn_anim_ring.get_active() != want_ring
                    or self.btn_anim_list.get_active() == want_ring):
                self._loading = True
                self.btn_anim_list.set_active(not want_ring)
                self.btn_anim_ring.set_active(want_ring)
                self._loading = False
        blocks = {b.strip() for b in str(settings.get("tray_stats_blocks") or "").split(",")}
        for key, cb in self.blk_checks.items():
            if not cb.has_focus():
                cb.set_active(key in blocks)
        if not self.spin_tray_period.has_focus():
            self.spin_tray_period.set_value(int(settings.get("tray_period_hours") or 24))
        if not self.spin_tray_refresh.has_focus():
            self.spin_tray_refresh.set_value(int(settings.get("tray_refresh_sec") or 5))
        lang = settings.get("language") or "ru"
        if self._pending_lang:
            # сохранение языка в пути — не откатывать выбор пользователя в комбобоксе
            if lang == self._pending_lang or time.time() - self._pending_lang_ts > 10:
                self._pending_lang = None
        if (not self._pending_lang and not self._lang_dirty
                and self.combo_lang.get_active_text() != lang):
            self.combo_lang.set_active(0 if lang == "ru" else 1)

    def _on_anim_toggle(self, btn, mode):
        if getattr(self, "_loading", False):
            return
        cur = getattr(self.app, "anim_mode", "list") or "list"
        if not btn.get_active():
            # не даём снять оба переключателя
            if cur == mode:
                self._loading = True
                btn.set_active(True)
                self._loading = False
            return
        if cur == mode:
            return
        self._loading = True
        self.btn_anim_list.set_active(mode == "list")
        self.btn_anim_ring.set_active(mode == "ring")
        self._loading = False
        self.app.anim_mode = mode
        self._pending_anim = mode
        self._pending_anim_ts = time.time()
        self._bg(lambda: self.app.client.put("/api/control/settings", {"anim_mode": mode}),
                 "режим анимации сохранён")
        try:
            self.canvas.queue_draw()
        except Exception:
            pass

    # ---------------- действия ----------------
    def _note(self, text, error=False):
        self.lbl_msg.set_markup(
            f"<span foreground='{'#ff7b7b' if error else '#7bd88f'}'>{GLib.markup_escape_text(self.t(text))}</span>")

    def _bg(self, fn, ok_msg: str | None = None, on_ok=None):
        """Выполнить fn в потоке; on_ok/сообщение — в главном потоке (GTK безопасно)."""
        def done():
            if ok_msg:
                self._note(ok_msg)
            if on_ok is not None:
                try:
                    on_ok()
                except Exception:
                    pass
            self.app.refresh_now()
            return False

        def worker():
            try:
                fn()
                GLib.idle_add(done)
            except Exception as e:  # noqa
                GLib.idle_add(lambda: (self._note(f"ошибка: {e}", True), False)[1])
        threading.Thread(target=worker, daemon=True).start()

    def _on_lang_changed(self, combo):
        if not self._loading:
            self._lang_dirty = True

    def _on_apply(self, *_):
        self._bg(lambda: self.app.client.post("/api/control/service", {"action": "restart"}),
                 "proxy-pool перезапущен — изменения применены")

    def _on_start(self, *_):
        self._bg(lambda: self.app.client.post("/api/control/service", {"action": "start"}),
                 "proxy-pool запущен")

    def _on_stop(self, *_):
        self._bg(lambda: self.app.client.post("/api/control/service", {"action": "stop"}),
                 "proxy-pool остановлен")

    def _on_active_changed(self, spin):
        if self._loading:
            return
        n = int(spin.get_value())
        self._bg(lambda: self.app.client.post("/api/control/active-count", {"n": n}),
                 f"активных подписок: {n}")

    def _on_sub_toggled(self, chk, name):
        if self._loading:
            return
        en = chk.get_active()
        self._bg(lambda: self.app.client.post(f"/api/control/subscriptions/{name}/enabled", {"enabled": en}),
                 f"{name}: {'включена' if en else 'выключена'}")

    def _on_del_sub(self, _b, name):
        self._bg(lambda: self.app.client.delete(f"/api/control/subscriptions/{name}"),
                 f"подписка {name} удалена")

    def _on_add_sub(self, *_):
        name = self.ent_name.get_text().strip()
        buf = self.ent_source.get_buffer()
        source = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
        if not source:
            self._note(self.t("нужен путь/URL подписки"), True)
            return
        bulk = "\n" in source

        def do():
            if bulk:
                self.app.client.post("/api/control/subscriptions", {"sources": source})
            else:
                self.app.client.post("/api/control/subscriptions", {"name": name, "source": source})

        def cleared():
            self.ent_name.set_text("")
            buf.set_text("")
        self._bg(do, "подписки добавлены (примените изменения)" if bulk
                 else "подписка добавлена (примените изменения)", on_ok=cleared)

    def _on_smart_toggle(self, sw, state):
        if self._loading:
            return False
        en = bool(state)
        self._bg(lambda: self.app.client.post("/api/smart/enabled", {"enabled": en}),
                 f"умный выбор: {'включён' if en else 'выключен'}")
        return False

    def _on_smart_port_changed(self, spin):
        if self._loading:
            return
        port = int(spin.get_value())
        self._bg(lambda: self.app.client.put("/api/control/settings", {"smart_port": port}),
                 f"порт smart-фронта: {port}")

    def _on_add_bypass(self, *_):
        add = parse_bypass(self.ent_bypass.get_text())
        if not add:
            return
        cur = list(self._bypass_list)
        for x in add:
            if x not in cur:
                cur.append(x)
        self.ent_bypass.set_text("")
        self._save_bypass(cur)

    def _save_bypass(self, items: list[str]):
        val = ", ".join(items)
        self._bypass_sig = val
        self._bypass_list = list(items)
        self._render_bypass_chips(self._bypass_list)

        def do():
            self.app.client.put("/api/control/settings", {"smart_bypass": val})
        self._bg(do, "исключения сохранены")

    def _render_bypass_chips(self, items: list[str]):
        for ch in self.bypass_box.get_children():
            self.bypass_box.remove(ch)
        if not items:
            lbl = Gtk.Label(label="исключений нет")
            lbl.set_xalign(0)
            self.bypass_box.pack_start(lbl, False, False, 0)
        for it in items:
            fr = Gtk.Frame()
            hb = Gtk.Box(spacing=2)
            lbl = Gtk.Label(label=it)
            hb.pack_start(lbl, False, False, 0)
            bx = Gtk.Button(label="✕")
            bx.set_relief(Gtk.ReliefStyle.NONE)
            bx.set_tooltip_text(f"убрать {it}")
            bx.connect("clicked", self._on_remove_bypass, it)
            hb.pack_start(bx, False, False, 0)
            fr.add(hb)
            self.bypass_box.pack_start(fr, False, False, 0)
        self.bypass_box.show_all()

    def _on_remove_bypass(self, _b, item):
        self._save_bypass([x for x in self._bypass_list if x != item])

    def _on_edit_bypass(self, *_):
        dlg = Gtk.Dialog(title="Исключения (напрямую)", transient_for=self, modal=True)
        dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Применить", Gtk.ResponseType.OK)
        dlg.set_default_size(420, 320)
        area = dlg.get_content_area()
        area.set_border_width(8)
        note = Gtk.Label(label="По одному хосту в строке или через запятую. Шаблоны: *.vk.com, vk.com")
        note.set_xalign(0)
        note.set_line_wrap(True)
        note.set_max_width_chars(50)
        area.pack_start(note, False, False, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        tv = Gtk.TextView()
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        sw.set_shadow_type(Gtk.ShadowType.IN)
        tv.get_buffer().set_text("\n".join(self._bypass_list))
        sw.add(tv)
        area.pack_start(sw, True, True, 0)
        area.show_all()
        resp = dlg.run()
        buf = tv.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        dlg.destroy()
        if resp == Gtk.ResponseType.OK:
            self._save_bypass(parse_bypass(text))

    def _on_pick(self, _b, target):
        self._note(f"подбираю лучшую ноду для {target}…")

        def do():
            r = self.app.client.post("/api/smart/pick", {"target": target, "apply": True})
            b = r.get("best")
            return r
        self._bg(lambda: self.app.client.post("/api/smart/pick", {"target": target, "apply": True}),
                 f"{target}: подбор выполнен (лучшая нода назначена)")

    def _on_clear_assign(self, _b, target):
        self._bg(lambda: self.app.client.post("/api/smart/assign/clear", {"target": target}),
                 f"{target}: назначение сброшено")

    def _on_del_target(self, _b, name):
        self._bg(lambda: self.app.client.delete(f"/api/smart/targets/{name}"),
                 f"цель {name} удалена")

    def _on_add_target(self, *_):
        name = self.ent_t_name.get_text().strip().lower()
        url = self.ent_t_url.get_text().strip()
        if not name or not url:
            self._note("нужны имя и URL цели", True)
            return

        def do():
            self.app.client.post("/api/smart/targets", {"name": name, "url": url})

        def cleared():
            self.ent_t_name.set_text("")
            self.ent_t_url.set_text("")
        self._bg(do, f"цель {name} добавлена", on_ok=cleared)

    def _on_site_to_target(self, _b, host):
        name = _sanitize_target_name(host)

        def do():
            self.app.client.post("/api/smart/targets",
                                 {"name": name, "url": f"https://{host}/", "hosts": host})
        self._bg(do, f"сайт {host} добавлен как цель {name}")

    def _on_hiddify_find(self, *_):
        found = {}

        def do():
            r = self.app.client.get("/api/control/hiddify")
            found["path"] = r.get("detected") or ""

        def apply_found():
            self.ent_hiddify.set_text(found.get("path") or "")
        self._bg(do, "автопоиск Hiddify выполнен", on_ok=apply_found)

    def _on_save_all(self, *_):
        """Общая кнопка «Сохранить изменения» (внизу справа): пул + настройки приложения."""
        self._on_save_pool(quiet=True)
        self._on_save_app(quiet=True)
        self._note(self.t("настройки сохранены: пул и приложение"))

    def _on_save_pool(self, *_, quiet: bool = False):
        calls = [
            ("check_interval_sec", int(self.spin_check_int.get_value())),
            ("check_timeout_sec", int(self.spin_check_to.get_value())),
            ("service_check_interval_sec", int(self.spin_svc_int.get_value())),
        ]
        url = self.ent_check_url.get_text().strip()
        front = int(self.spin_front.get_value())
        cur_front = ((self.app.state or {}).get("pool") or {}).get("front_port")

        def do():
            for k, v in calls:
                self.app.client.post("/api/control/pool-option", {"key": k, "value": v})
            if url:
                self.app.client.post("/api/control/pool-option", {"key": "check_url", "value": url})
            if front != cur_front:
                self.app.client.post("/api/control/front-port", {"port": front})
        self._bg(do, None if quiet else "параметры пула сохранены (примените изменения)")

    def _on_save_app(self, *_, quiet: bool = False):
        payload = {
            "hiddify_bin": self.ent_hiddify.get_text().strip(),
            "smart_interval_sec": int(self.spin_smart_int.get_value()),
            "smart_top_k": int(self.spin_smart_topk.get_value()),
            "auto_site_threshold": int(self.spin_threshold.get_value()),
            "language": self.combo_lang.get_active_text() or "ru",
            "notifications": bool(self.chk_notify.get_active()),
            "autostart": bool(self.chk_autostart.get_active()),
            "supervisor_enabled": bool(self.chk_supervisor.get_active()),
            "tray_stats_blocks": ",".join(k for k, cb in self.blk_checks.items() if cb.get_active()),
            "tray_period_hours": int(self.spin_tray_period.get_value()),
            "tray_refresh_sec": int(self.spin_tray_refresh.get_value()),
            "history_max_mb": int(self.spin_hist_mb.get_value()),
            "logs_max_mb": int(self.spin_logs_mb.get_value()),
            "traffic_period_days": int(self.spin_traffic_days.get_value()),
            "lite_mode": bool(self.chk_lite.get_active()),
        }
        self._apply_autostart(payload["autostart"])
        self._pending_lang = payload["language"]
        self._pending_lang_ts = time.time()

        def do():
            self.app.client.put("/api/control/settings", payload)

        def saved():
            self._lang_dirty = False
            self._pending_lang = None
        self._bg(do, None if quiet else "настройки сохранены", on_ok=saved)

    def _apply_autostart(self, on: bool):
        """Создать/удалить ~/.config/autostart/neko-pool-tray.desktop."""
        autostart = Path.home() / ".config" / "autostart" / "neko-pool-tray.desktop"
        if not on:
            try:
                autostart.unlink()
            except OSError:
                pass
            return
        exe = shutil.which("neko-pool")
        if not exe:
            cand = Path.home() / "projects" / "neko-pool" / ".venv" / "bin" / "neko-pool"
            exe = str(cand) if cand.exists() else "neko-pool"
        autostart.parent.mkdir(parents=True, exist_ok=True)
        autostart.write_text(
            "[Desktop Entry]\nType=Application\nName=NekoPool tray\n"
            f"Exec={exe} tray\nIcon=neko-pool\nTerminal=false\nX-GNOME-Autostart-enabled=true\n",
            encoding="utf-8")

    def _on_delete(self, *_a):
        self.hide()
        return True


# ============================ Трей ============================

class TrayApp:
    def __init__(self):
        self.client = Client(f"http://127.0.0.1:{config.PORT}", timeout=2.5)
        self.state = None
        self.status = None
        self.smart = None
        self.current = None
        self.stats = None
        self.stats_version = 0
        self.stats_ts = 0.0
        self.period = None
        self.anim_mode = "list"
        self.lite_mode = False
        self.sites_period = "all"
        self.lang = "ru"
        self.last_error = None
        self.window = SettingsWindow(self)
        self._indicator = None
        self._status_icon = None
        self._menu = None
        self._mi_status = None
        self._mi_smart = None
        self._mi_toggle = None
        self._app_spawned = False
        self._init_tray()
        self.window.show_all()
        GLib.timeout_add(1500, self._tick)
        self._tick()
        if self.last_error:
            self._ensure_app()

    def reload_window(self):
        """Пересоздать окно (смена языка и пр.)."""
        old = self.window
        vis = old.get_visible()
        self.window = SettingsWindow(self)
        self.window.show_all()
        if not vis:
            self.window.hide()
        old.destroy()

    def set_period(self, hours: int):
        """Сменили период статистики (из окна) — запомнить и обновить."""
        self.period = int(hours)
        self.stats_ts = 0.0

        def put():
            try:
                self.client.put("/api/control/settings", {"tray_period_hours": int(hours)})
            except ApiError:
                pass
        threading.Thread(target=put, daemon=True).start()
        self.refresh_now()

    def _ensure_app(self):
        """API недоступен — один раз попробовать поднять `neko-pool app` в фоне."""
        if self._app_spawned:
            return
        self._app_spawned = True
        exe = shutil.which("neko-pool")
        if not exe:
            cand = Path.home() / "projects" / "neko-pool" / ".venv" / "bin" / "neko-pool"
            exe = str(cand) if cand.exists() else ""
        if not exe:
            return
        try:
            subprocess.Popen([exe, "app"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError:
            pass

    # ---- трей ----
    def _build_menu(self):
        menu = Gtk.Menu()
        self._mi_status = Gtk.MenuItem(label="NekoPool")
        self._mi_status.set_sensitive(False)
        menu.append(self._mi_status)
        menu.append(Gtk.SeparatorMenuItem())
        it = Gtk.MenuItem(label="Показать окно")
        it.connect("activate", lambda *_: self.show_window())
        menu.append(it)
        self._mi_toggle = Gtk.MenuItem(label="Остановить пул")
        self._mi_toggle.connect("activate", lambda *_: self._toggle_pool())
        menu.append(self._mi_toggle)
        self._mi_smart = Gtk.CheckMenuItem(label="Умный выбор")
        self._mi_smart.connect("activate", self._on_menu_smart)
        menu.append(self._mi_smart)
        menu.append(Gtk.SeparatorMenuItem())
        q = Gtk.MenuItem(label="Выход")
        q.connect("activate", lambda *_: self.quit())
        menu.append(q)
        menu.show_all()
        return menu

    def _init_tray(self):
        icon = _icon_path()
        try:
            gi.require_version("AyatanaAppIndicator3", "0.1")
            from gi.repository import AyatanaAppIndicator3 as AppInd
            ind = AppInd.Indicator.new(APP_ID, "neko-pool",
                                       AppInd.IndicatorCategory.APPLICATION_STATUS)
            if icon:
                ind.set_icon_theme_path(os.path.dirname(icon))
            ind.set_status(AppInd.IndicatorStatus.ACTIVE)
            ind.set_title(APP_NAME)
            self._menu = self._build_menu()
            ind.set_menu(self._menu)
            self._indicator = ind
            return
        except Exception:
            pass
        try:
            if icon:
                st = Gtk.StatusIcon.new_from_file(icon)
            else:
                st = Gtk.StatusIcon.new_from_icon_name("network-workgroup")
            st.set_tooltip_text(APP_NAME)
            st.connect("activate", lambda *_: self.show_window())
            self._menu = self._build_menu()
            st.connect("popup-menu", lambda *_a: self._menu.popup_at_pointer(None))
            st.set_visible(True)
            self._status_icon = st
        except Exception:
            self._status_icon = None

    def show_window(self):
        self.window.show_all()
        self.window.present()

    def _toggle_pool(self):
        if self.last_error:
            return
        svc = ((self.state or {}).get("service") or {}).get("state")
        action = "stop" if svc == "active" else "start"
        threading.Thread(target=lambda: self._safe_post("/api/control/service", {"action": action}),
                         daemon=True).start()

    def _on_menu_smart(self, item):
        en = bool(item.get_active())
        threading.Thread(target=lambda: self._safe_post("/api/smart/enabled", {"enabled": en}),
                         daemon=True).start()

    def _safe_post(self, path, payload):
        try:
            self.client.post(path, payload)
        except ApiError:
            pass
        GLib.idle_add(lambda: (self.refresh_now(), False)[1])

    def quit(self, *_):
        try:
            if hasattr(Gtk, "main_quit"):
                Gtk.main_quit()
        except Exception:
            pass
        os._exit(0)

    # ---- опрос API ----
    def refresh_now(self):
        self._tick()
        return False

    def _tick(self):
        """Запустить фоновый опрос API — UI и анимация не блокируются."""
        if getattr(self, "_fetching", False):
            return True
        self._fetching = True
        threading.Thread(target=self._fetch_worker, daemon=True).start()
        return True

    def _fetch_worker(self):
        out = {"err": None, "state": None, "status": None, "smart": None,
               "current": None, "stats": None}
        try:
            out["state"] = self.client.get("/api/control/state")
            out["status"] = self.client.get("/api/status")
            out["smart"] = self.client.get("/api/smart", sites_period=getattr(self, "sites_period", "all"))
            try:
                out["current"] = self.client.get("/api/current-nodes")
            except ApiError:
                pass
            settings = (out["state"] or {}).get("settings") or {}
            refresh = float(settings.get("tray_refresh_sec") or 5)
            if time.time() - self.stats_ts >= refresh:
                hrs = self.period or 24
                try:
                    out["stats"] = {
                        "checks": self.client.get("/api/checks", hours=hrs),
                        "timeline": self.client.get("/api/timeline", limit=15, hours=hrs),
                        "probes": self.client.get("/api/probes", hours=hrs),
                        "coverage": self.client.get("/api/scan-coverage"),
                    }
                except ApiError:
                    pass
        except ApiError as e:
            out["err"] = str(e)
        GLib.idle_add(self._apply_tick, out)

    def _apply_tick(self, out):
        self._fetching = False
        if out.get("err"):
            self.last_error = out["err"]
        else:
            self.last_error = None
            self.state = out.get("state")
            self.status = out.get("status")
            self.smart = out.get("smart")
            if out.get("current") is not None:
                self.current = out["current"]
            if out.get("stats") is not None:
                self.stats = out["stats"]
                self.stats_version += 1
                self.stats_ts = time.time()
            settings = (self.state or {}).get("settings") or {}
            new_lang = settings.get("language") or "ru"
            if new_lang != self.lang:
                self.lang = new_lang
                self.reload_window()
            if self.period is None:
                self.period = int(settings.get("tray_period_hours") or 24)
        try:
            self.window.update_view()
            badge = tray_badge(self.state, self.status) if not self.last_error else "—/—:—"
            if self._indicator is not None:
                try:
                    self._indicator.set_label(badge, badge)
                except Exception:
                    pass
            if self._status_icon is not None:
                try:
                    self._status_icon.set_tooltip_text(f"{APP_NAME}: {badge}")
                except Exception:
                    pass
            if self._menu is not None:
                apply_lang_tree(self._menu, self.lang)
            if self._mi_status is not None:
                if self.last_error:
                    self._mi_status.set_label(tr(self.lang, "NekoPool: нет связи"))
                else:
                    self._mi_status.set_label(f"NekoPool: {badge}")
                    svc = ((self.state or {}).get("service") or {}).get("state") or "?"
                    if self._mi_toggle is not None:
                        self._mi_toggle.set_label(tr(self.lang, "Остановить пул" if svc == "active"
                                                     else "Запустить пул"))
                    if self._mi_smart is not None:
                        st = (self.state or {}).get("settings") or {}
                        self._mi_smart.set_active(bool(st.get("smart_enabled")))
        except Exception:
            pass
        if self.last_error and not self._app_spawned:
            self._ensure_app()
        return False


def run_tray() -> int:
    """Точка входа трея."""
    try:
        res = Gtk.init_check(sys.argv)
        ok = res[0] if isinstance(res, tuple) else bool(res)
    except Exception:
        ok = True
    if not ok:
        print("GTK: нет дисплея — трей не запустить", file=sys.stderr)
        return 1
    app = TrayApp()
    Gtk.main()
    return 0