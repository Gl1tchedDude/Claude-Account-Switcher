"""
Claude Account Switcher - system tray app for Windows.

Claude Desktop keeps your login in a few data folders. Each account gets its own
saved copy of ALL of them. Switching = close Claude, rename folders (instant),
relaunch Claude.
"""
import sys as _sys, os as _os, traceback as _tb


def _crash(exc_type, exc, tb):
    text = "".join(_tb.format_exception(exc_type, exc, tb))
    try:
        d = _os.path.join(_os.environ.get("APPDATA", "."), "ClaudeSwitcher")
        _os.makedirs(d, exist_ok=True)
        open(_os.path.join(d, "error.log"), "w", encoding="utf-8").write(text)
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text[-1500:], "Claude Switcher crashed", 0x10)
    except Exception:
        pass


_sys.excepthook = _crash

import os
import sys
import json
import time
import shutil
import hashlib
import re
import queue
import threading
import subprocess
from collections import Counter
from pathlib import Path

import psutil
import pystray
from PIL import Image, ImageDraw, ImageFont
import tkinter as tk
import tkinter.font as tkfont

APPDATA = Path(os.environ["APPDATA"])
LOCALAPPDATA = Path(os.environ["LOCALAPPDATA"])

BASE = APPDATA / "ClaudeSwitcher"
PROFILES = BASE / "profiles"
CONFIG = BASE / "config.json"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "ClaudeSwitcher"
CFG_VERSION = 2

lock = threading.Lock()
cfg = {"v": CFG_VERSION, "active": None, "profiles": [], "targets": [], "colors": {}, "emails": {}}
icon = None


# ---------- config ----------
def load_cfg():
    global cfg
    if CONFIG.exists():
        loaded = json.loads(CONFIG.read_text(encoding="utf-8"))
        if loaded.get("v") != CFG_VERSION:
            # old format from an earlier version of this tool: set it aside, start fresh
            BASE.rename(BASE.with_name(f"ClaudeSwitcher.old-{int(time.time())}"))
            BASE.mkdir(parents=True, exist_ok=True)
        else:
            cfg = loaded
            cfg.setdefault("colors", {})
            cfg.setdefault("emails", {})


def reload_cfg():
    """Re-read config.json (the CLI or another instance may have changed it)."""
    global cfg
    try:
        if CONFIG.exists():
            loaded = json.loads(CONFIG.read_text(encoding="utf-8"))
            if loaded.get("v") == CFG_VERSION:
                loaded.setdefault("colors", {})
                loaded.setdefault("emails", {})
                cfg = loaded
    except (OSError, ValueError):
        pass


def save_cfg():
    BASE.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


# ---------- theme + UI ----------
BG, CARD, HOVER = "#090909", "#1A1A1A", "#232323"
FG, MUTED, ACCENT, BORDER, DANGER = "#FFFFFF", "#A3A3A3", "#A7EFC4", "#262626", "#FF897D"
ACCENT_H = "#C0FFD8"
CHROME = "#101010"
MONO = "Consolas"
FONT = "Segoe UI"
PALETTE = ["#D97757", "#4F7CAC", "#6A994E", "#9B5DE5", "#C2578B", "#2A9D8F",
           "#B08900", "#5C6BC0", "#3AA6C9", "#8E6E53"]

SC = 1.0  # display scale (1.0 = 100%); set once Tk is running


def S(n):
    return max(1, int(round(n * SC)))


def color_for(name):
    saved = cfg.get("colors", {}).get(name)
    if saved:
        return saved
    return PALETTE[int(hashlib.md5(name.encode()).hexdigest(), 16) % len(PALETTE)]


def ensure_colors():
    """Give every account its own colour (no two the same until the palette runs out)."""
    colors = cfg.setdefault("colors", {})
    for n in list(colors):
        if n not in cfg["profiles"]:
            del colors[n]
    for n in cfg["profiles"]:
        if n not in colors:
            free = [c for c in PALETTE if c not in colors.values()]
            colors[n] = free[0] if free else PALETTE[len(colors) % len(PALETTE)]
    save_cfg()


# --- smooth shapes: draw 4x bigger, shrink with LANCZOS = anti-aliased edges ---
_IMG = {}


def _photo(im):
    import io
    import base64
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return tk.PhotoImage(data=base64.b64encode(buf.getvalue()).decode("ascii"))


_PIL = {}


def rr_pil(w, h, r, fill, bg, border=None, bw=0):
    key = ("rrp", w, h, r, fill, bg, border, bw)
    if key not in _PIL:
        k = 4
        im = Image.new("RGB", (w * k, h * k), bg)
        d = ImageDraw.Draw(im)
        if border:
            d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=r * k, fill=border)
            d.rounded_rectangle((bw * k, bw * k, w * k - 1 - bw * k, h * k - 1 - bw * k),
                                radius=max(r - bw, 1) * k, fill=fill)
        else:
            d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=r * k, fill=fill)
        _PIL[key] = im.resize((w, h), Image.LANCZOS)
    return _PIL[key]


def rr_img(w, h, r, fill, bg, border=None, bw=0):
    """Rounded rectangle on a solid background colour."""
    key = ("rr", w, h, r, fill, bg, border, bw)
    if key not in _IMG:
        _IMG[key] = _photo(rr_pil(w, h, r, fill, bg, border, bw))
    return _IMG[key]


def chip_pil(dia, fill, ring, panel):
    key = ("chipp", dia, fill, ring, panel)
    if key not in _PIL:
        k = 4
        n = dia * k
        im = Image.new("RGB", (n, n), panel)
        d = ImageDraw.Draw(im)
        if ring:
            t, gap = 2 * k, 2 * k
            d.ellipse((0, 0, n - 1, n - 1), fill=ring)
            d.ellipse((t, t, n - 1 - t, n - 1 - t), fill=panel)
            d.ellipse((t + gap, t + gap, n - 1 - t - gap, n - 1 - t - gap), fill=fill)
        else:
            d.ellipse((0, 0, n - 1, n - 1), fill=fill)
        _PIL[key] = im.resize((dia, dia), Image.LANCZOS)
    return _PIL[key]


def chip_img(dia, fill, ring, panel):
    key = ("chip", dia, fill, ring, panel)
    if key not in _IMG:
        _IMG[key] = _photo(chip_pil(dia, fill, ring, panel))
    return _IMG[key]


def _draw_icon(d, kind, cx, cy, u, fg, cut):
    import math
    lw = max(2, int(u * 0.22))
    if kind == "play":
        d.polygon([(cx - 0.38 * u, cy - 0.55 * u), (cx - 0.38 * u, cy + 0.55 * u), (cx + 0.62 * u, cy)], fill=fg)
    elif kind == "prev":
        d.rectangle((cx - 0.62 * u, cy - 0.5 * u, cx - 0.42 * u, cy + 0.5 * u), fill=fg)
        d.polygon([(cx + 0.6 * u, cy - 0.5 * u), (cx + 0.6 * u, cy + 0.5 * u), (cx - 0.3 * u, cy)], fill=fg)
    elif kind == "next":
        d.rectangle((cx + 0.42 * u, cy - 0.5 * u, cx + 0.62 * u, cy + 0.5 * u), fill=fg)
        d.polygon([(cx - 0.6 * u, cy - 0.5 * u), (cx - 0.6 * u, cy + 0.5 * u), (cx + 0.3 * u, cy)], fill=fg)
    elif kind == "plus":
        t = 0.1 * u
        d.rounded_rectangle((cx - 0.6 * u, cy - t, cx + 0.6 * u, cy + t), radius=t, fill=fg)
        d.rounded_rectangle((cx - t, cy - 0.6 * u, cx + t, cy + 0.6 * u), radius=t, fill=fg)
    elif kind == "search":
        r = 0.5 * u
        ccx, ccy = cx - 0.12 * u, cy - 0.12 * u
        d.ellipse((ccx - r, ccy - r, ccx + r, ccy + r), outline=fg, width=lw)
        d.line((ccx + 0.7 * r, ccy + 0.7 * r, cx + 0.62 * u, cy + 0.62 * u), fill=fg, width=lw)
    elif kind == "pencil":
        th = math.radians(45)
        cs, sn = math.cos(th), math.sin(th)

        def R(x, y):
            return (cx + (x * cs - y * sn) * u, cy + (x * sn + y * cs) * u)

        d.polygon([R(-0.17, -0.62), R(0.17, -0.62), R(0.17, 0.3), R(-0.17, 0.3)], fill=fg)
        d.polygon([R(-0.17, 0.38), R(0.17, 0.38), R(0, 0.7)], fill=fg)
    elif kind == "trash":
        d.rectangle((cx - 0.62 * u, cy - 0.48 * u, cx + 0.62 * u, cy - 0.33 * u), fill=fg)
        d.rectangle((cx - 0.2 * u, cy - 0.7 * u, cx + 0.2 * u, cy - 0.48 * u), fill=fg)
        d.rounded_rectangle((cx - 0.46 * u, cy - 0.24 * u, cx + 0.46 * u, cy + 0.7 * u), radius=0.1 * u, fill=fg)
        for off in (-0.16, 0.16):
            d.rectangle((cx + off * u - 0.04 * u, cy - 0.08 * u, cx + off * u + 0.04 * u, cy + 0.52 * u), fill=cut)
    elif kind == "terminal":
        d.rounded_rectangle((cx - 0.62 * u, cy - 0.5 * u, cx + 0.62 * u, cy + 0.5 * u),
                            radius=0.14 * u, outline=fg, width=lw)
        d.line((cx - 0.32 * u, cy - 0.2 * u, cx - 0.04 * u, cy), fill=fg, width=lw)
        d.line((cx - 0.32 * u, cy + 0.2 * u, cx - 0.04 * u, cy), fill=fg, width=lw)
    elif kind == "windows":
        # four squares, 0.12u gap between them, spanning 1.0u in total
        for x0 in (-0.5 * u, 0.06 * u):
            for y0 in (-0.5 * u, 0.06 * u):
                d.rectangle((cx + x0, cy + y0, cx + x0 + 0.44 * u, cy + y0 + 0.44 * u), fill=fg)
    elif kind == "power":
        r = 0.55 * u
        box = (cx - r, cy - r + 0.08 * u, cx + r, cy + r + 0.08 * u)
        d.arc(box, 300, 360, fill=fg, width=lw)
        d.arc(box, 0, 240, fill=fg, width=lw)
        d.line((cx, cy - 0.72 * u, cx, cy - 0.02 * u), fill=fg, width=lw)


def ico_img(kind, w, h, shape, fill, fg, panel, outline=None, ow=0):
    """An icon on a rounded-square or circular button, anti-aliased."""
    key = ("ico", kind, w, h, shape, fill, fg, panel, outline, ow)
    if key not in _IMG:
        k = 4
        W, H = w * k, h * k
        im = Image.new("RGB", (W, H), panel)
        d = ImageDraw.Draw(im)

        def body(inset, color):
            box = (inset, inset, W - 1 - inset, H - 1 - inset)
            if shape == "circle":
                d.ellipse(box, fill=color)
            else:
                d.rounded_rectangle(box, radius=int(min(w, h) * 0.28 * k), fill=color)

        if outline:
            body(0, outline)
            body(ow * k, fill)
        else:
            body(0, fill)
        _draw_icon(d, kind, W / 2, H / 2, min(w, h) * k * 0.36, fg, fill)
        _IMG[key] = _photo(im.resize((w, h), Image.LANCZOS))
    return _IMG[key]


def btn_pil(kind, w, h, fill, fg, outline=None, ow=0):
    """Rounded button background with an icon on the left (the label is drawn on top)."""
    key = ("btnp", kind, w, h, fill, fg, outline, ow)
    if key not in _PIL:
        k = 4
        W, H = w * k, h * k
        im = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(im)
        r = S(10) * k
        if outline:
            d.rounded_rectangle((0, 0, W - 1, H - 1), radius=r, fill=outline)
            d.rounded_rectangle((ow * k, ow * k, W - 1 - ow * k, H - 1 - ow * k),
                                radius=max(r - ow * k, 1), fill=fill)
        else:
            d.rounded_rectangle((0, 0, W - 1, H - 1), radius=r, fill=fill)
        _draw_icon(d, kind, S(14) * k, H / 2, h * k * 0.32, fg, fill)
        _PIL[key] = im.resize((w, h), Image.LANCZOS)
    return _PIL[key]


def fade_frames(a, b, steps=4):
    """Pre-blended images from a to b, so hover colours can fade instead of snapping."""
    key = ("fr", id(a), id(b), steps)
    if key not in _IMG:
        _IMG[key] = [_photo(Image.blend(a, b, i / steps)) for i in range(steps + 1)]
    return _IMG[key]


class Fade:
    """Steps canvas items through frames (0 = normal, last = hovered) a little at a time."""

    def __init__(self, canvas, pairs, delay=18):
        self.c, self.pairs, self.delay = canvas, pairs, delay
        self.i, self.target, self.job = 0, 0, None

    def go(self, target):
        self.target = target
        if self.job is None:
            self._tick()

    def _tick(self):
        self.job = None
        if self.i == self.target:
            return
        self.i += 1 if self.target > self.i else -1
        try:
            for item, frames in self.pairs:
                self.c.itemconfig(item, image=frames[self.i])
            self.job = self.c.after(self.delay, self._tick)
        except tk.TclError:
            pass  # popup already closed


_ICON_CACHE = {}


def icon_img(kind, size, fg, bg):
    """A bare icon (no button background), anti-aliased."""
    key = ("icon", kind, size, fg, bg)
    if key not in _IMG:
        k = 4
        n = size * k
        im = Image.new("RGB", (n, n), bg)
        _draw_icon(ImageDraw.Draw(im), kind, n / 2, n / 2, size * k * 0.42, fg, bg)
        _IMG[key] = _photo(im.resize((size, size), Image.LANCZOS))
    return _IMG[key]


def icon_box_img(kind, size, fg, fill, bg, scale=0.6):
    """An icon inside a rounded grey keycap-style box, anti-aliased."""
    key = ("ibox", kind, size, fg, fill, bg, scale)
    if key not in _IMG:
        k = 4
        n = size * k
        im = Image.new("RGB", (n, n), bg)
        ImageDraw.Draw(im).rounded_rectangle((0, 0, n - 1, n - 1), radius=S(4) * k, fill=fill)
        _draw_icon(ImageDraw.Draw(im), kind, n / 2, n / 2, n * scale, fg, fill)
        _IMG[key] = _photo(im.resize((size, size), Image.LANCZOS))
    return _IMG[key]


def style_window(win, rounded=True):
    """Dark title bar + rounded corners on Windows 11 (silently ignored elsewhere)."""
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)
        if rounded:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)
    except Exception:
        pass


class Btn(tk.Label):
    """Rounded, anti-aliased text button (used in dialogs)."""

    def __init__(self, parent, text, command, accent=False, w=None, h=None, fs=10, bg=BG):
        w, h = w or S(96), h or S(38)
        fill, hov = (ACCENT, ACCENT_H) if accent else (CARD, HOVER)
        self._n = rr_img(w, h, S(10), fill, bg)
        self._h = rr_img(w, h, S(10), hov, bg)
        super().__init__(parent, image=self._n, text=text, compound="center",
                         fg=BG if accent else FG, bg=bg, bd=0, highlightthickness=0,
                         padx=0, pady=0, cursor="hand2",
                         font=(FONT, fs, "bold" if accent else "normal"))
        self.bind("<Enter>", lambda e: self.config(image=self._h))
        self.bind("<Leave>", lambda e: self.config(image=self._n))
        self.bind("<Button-1>", lambda e: command())


class UI:
    """All windows live on one dedicated Tk thread; other threads talk to it via call()."""

    def __init__(self):
        self.q = queue.Queue()
        self.popup = None
        self.last_close = 0
        ready = threading.Event()
        threading.Thread(target=self._run, args=(ready,), daemon=True).start()
        ready.wait()

    def _run(self, ready):
        global SC
        self.root = tk.Tk()
        self.root.withdraw()
        try:
            SC = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        except Exception:
            SC = 1.0
        self.root.after(40, self._poll)
        ready.set()
        self.root.mainloop()

    def _poll(self):
        try:
            while True:
                fn, ev, box = self.q.get_nowait()
                try:
                    box.append(fn())
                except Exception:
                    box.append(None)
                ev.set()
        except queue.Empty:
            pass
        self.root.after(40, self._poll)

    def call(self, fn, wait=True):
        ev, box = threading.Event(), []
        self.q.put((fn, ev, box))
        if wait:
            ev.wait()
        return box[0] if box else None

    # ----- dialogs -----
    def _dialog(self, title):
        d = tk.Toplevel(self.root)
        d.title(title)
        d.configure(bg=BG)
        d.attributes("-topmost", True)
        d.attributes("-alpha", 0.0)
        d.resizable(False, False)
        return d

    def _show(self, d, focus=None):
        style_window(d)
        d.update_idletasks()
        w, h = d.winfo_reqwidth(), d.winfo_reqheight()
        d.geometry(f"+{(d.winfo_screenwidth() - w) // 2}+{(d.winfo_screenheight() - h) // 3}")
        try:
            d.wait_visibility()
            d.grab_set()
        except tk.TclError:
            pass
        (focus or d).focus_force()

        def fade(i=1):
            try:
                d.attributes("-alpha", min(1.0, i / 7))
            except tk.TclError:
                return
            if i < 7:
                d.after(16, lambda: fade(i + 1))

        fade()
        d.wait_window()

    def _rounded_entry(self, parent, w, default):
        h = S(42)
        c = tk.Canvas(parent, width=w, height=h, bg=BG, highlightthickness=0, bd=0)
        idle = rr_img(w, h, S(10), CARD, BG, "#3a3a3a", S(1))
        focus = rr_img(w, h, S(10), CARD, BG, ACCENT, S(2))
        bgid = c.create_image(0, 0, image=idle, anchor="nw")
        e = tk.Entry(c, bg=CARD, fg=FG, insertbackground=FG, relief="flat", bd=0,
                     highlightthickness=0, font=(FONT, 12))
        c.create_window(S(14), h // 2, window=e, anchor="w", width=w - S(28))
        e.bind("<FocusIn>", lambda _: c.itemconfig(bgid, image=focus))
        e.bind("<FocusOut>", lambda _: c.itemconfig(bgid, image=idle))
        c._refs = (idle, focus)
        e.insert(0, default)
        e.select_range(0, "end")
        return c, e

    def input_dialog(self, title, prompt, default=""):
        d, result = self._dialog(title), [""]
        f = tk.Frame(d, bg=BG, padx=S(24), pady=S(22))
        f.pack()
        tk.Label(f, text=prompt, bg=BG, fg=FG, font=(FONT, 10), justify="left",
                 wraplength=S(340)).pack(anchor="w")
        box, e = self._rounded_entry(f, S(340), default)
        box.pack(pady=(S(12), S(18)))

        def ok(*_):
            result[0] = e.get()
            d.destroy()

        row = tk.Frame(f, bg=BG)
        row.pack(anchor="e")
        Btn(row, "Cancel", d.destroy).pack(side="left", padx=(0, S(8)))
        Btn(row, "OK", ok, accent=True).pack(side="left")
        d.bind("<Return>", ok)
        d.bind("<Escape>", lambda e: d.destroy())
        self._show(d, e)
        return result[0]

    def confirm_dialog(self, title, text):
        d, result = self._dialog(title), [False]
        f = tk.Frame(d, bg=BG, padx=S(24), pady=S(22))
        f.pack()
        tk.Label(f, text=text, bg=BG, fg=FG, font=(FONT, 10), justify="left",
                 wraplength=S(340)).pack(anchor="w", pady=(0, S(18)))

        def yes():
            result[0] = True
            d.destroy()

        row = tk.Frame(f, bg=BG)
        row.pack(anchor="e")
        Btn(row, "Cancel", d.destroy).pack(side="left", padx=(0, S(8)))
        Btn(row, "Yes, delete", yes, accent=True, w=S(112)).pack(side="left")
        d.bind("<Escape>", lambda e: d.destroy())
        self._show(d)
        return result[0]

    def message_dialog(self, title, text, error=False, mono=False):
        d = self._dialog(title)
        f = tk.Frame(d, bg=BG, padx=S(24), pady=S(22))
        f.pack()
        if error:
            tk.Label(f, text="Something went wrong", bg=BG, fg=DANGER,
                     font=(FONT, 11, "bold")).pack(anchor="w", pady=(0, S(8)))
        tk.Label(f, text=text, bg=BG, fg=FG, justify="left", wraplength=S(480),
                 font=("Consolas", 9) if mono else (FONT, 10)).pack(anchor="w", pady=(0, S(18)))
        Btn(f, "Close", d.destroy, accent=True).pack(anchor="e")
        d.bind("<Escape>", lambda e: d.destroy())
        d.bind("<Return>", lambda e: d.destroy())
        self._show(d)

    # ----- popup (account list in the music-player colours) -----
    def toggle_popup(self):
        if self.popup is not None:
            self.close_popup()
        elif time.time() - self.last_close > 0.35:  # tray click that just closed it
            self.open_popup()

    def close_popup(self, animate=True):
        p = self.popup
        if p is None:
            return
        self.popup = None
        self.last_close = time.time()
        if not animate:
            try:
                p.destroy()
            except tk.TclError:
                pass
            return
        steps = 6

        def step(i=1):
            try:
                p.attributes("-alpha", max(0.0, 1 - i / steps))
            except tk.TclError:
                return
            if i < steps:
                p.after(14, lambda: step(i + 1))
            else:
                try:
                    p.destroy()
                except tk.TclError:
                    pass

        step()

    def _rebuild(self):
        """Redraw without any animation (used after a toggle)."""
        self.close_popup(animate=False)
        self.open_popup(animate=False)

    def _maybe_close(self):
        if self.popup is None:
            return
        try:
            f = self.popup.focus_get()
        except KeyError:
            f = None
        if f is None:
            self.close_popup()

    def _work_area(self):
        try:
            import ctypes
            from ctypes import wintypes
            r = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(r), 0)
            return r.left, r.top, r.right, r.bottom
        except Exception:
            return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight() - 48

    def _keycap(self, c, right, cy, text, bgcol, mint=False):
        """Small mono key label, right edge at x=right, centred on cy. Returns its width."""
        w, h = S(7 * len(text) + 10), S(18)
        fill, fg = ("#0c3322", ACCENT) if mint else ("#262626", MUTED)
        img = rr_img(w, h, S(4), fill, bgcol)
        c._refs.append(img)
        c.create_image(right - w, cy - h // 2, image=img, anchor="nw", state="disabled")
        c.create_text(right - w // 2, cy, text=text, fill=fg, font=(MONO, 8), state="disabled")
        return w

    def _link(self, c, x, cy, label, keys, cb, on=False, icon=None):
        """Footer text link: label, optional small icon after it, optional keybind keycap."""
        lf = tkfont.Font(family=FONT, size=8)
        lw = lf.measure(label)
        box = S(18) if icon else 0
        kw = S(7 * len(keys) + 10) if keys else 0
        total = lw + ((S(6) + box) if icon else 0) + ((S(6) + kw) if keys else 0)
        col_n = ACCENT if on else FG
        hit = c.create_rectangle(x - S(4), cy - S(11), x + total + S(4), cy + S(11),
                                 fill=CHROME, outline="")
        text = c.create_text(x, cy, text=label, anchor="w", fill=col_n,
                             font=(FONT, 8), state="disabled")
        ic = None
        if icon:
            n_img = icon_box_img(icon, box, col_n, "#262626", CHROME)
            h_img = icon_box_img(icon, box, ACCENT, "#262626", CHROME)
            ic = c.create_image(x + lw + S(6), cy - box // 2, image=n_img, anchor="nw", state="disabled")
        if keys:
            self._keycap(c, x + total, cy, keys, CHROME)

        st = {"col": col_n, "n": n_img if ic else None, "h": h_img if ic else None}
        if ic:
            self._auto_state = {"c": c, "text": text, "ic": ic, "icon": icon, "box": box, "st": st}

        def enter(e):
            c.itemconfig(text, fill=ACCENT)
            if ic:
                c.itemconfig(ic, image=st["h"])
            c.config(cursor="hand2")

        def leave(e):
            c.itemconfig(text, fill=st["col"])
            if ic:
                c.itemconfig(ic, image=st["n"])
            c.config(cursor="")

        c.tag_bind(hit, "<Enter>", enter)
        c.tag_bind(hit, "<Leave>", leave)
        c.tag_bind(hit, "<Button-1>", lambda e: cb())
        return total

    def _pick(self, name, active):
        if name == active:
            self._act(launch_claude)
        else:
            self._act(switch_to, name)

    def open_popup(self, animate=True):
        reload_cfg()
        refresh()
        names, active = cfg["profiles"], cfg["active"]
        n = len(names)
        emails = cfg.get("emails", {})
        auto_on = autostart_enabled()

        p = tk.Toplevel(self.root)
        self.popup = p
        p.overrideredirect(True)
        p.attributes("-topmost", True)
        if animate:
            p.attributes("-alpha", 0.0)
        p.configure(bg=BORDER)

        W, PAD = S(340), S(12)
        inner = W - 2 * PAD
        SB = S(34)
        RH, RG, D = S(38), S(5), S(24)
        TOP_H = S(8) + SB + S(6)
        MID_H = S(26) + max(n, 1) * RH + (max(n, 1) - 1) * RG + S(10)
        BOT_H = S(28)

        body = tk.Frame(p, bg=BG)
        body.pack(padx=1, pady=1)
        top = tk.Canvas(body, width=W, height=TOP_H, bg=CHROME, highlightthickness=0, bd=0)
        mid = tk.Canvas(body, width=W, height=MID_H, bg=BG, highlightthickness=0, bd=0)
        bot = tk.Canvas(body, width=W, height=BOT_H, bg=CHROME, highlightthickness=0, bd=0)
        for cv in (top, mid, bot):
            cv.pack(fill="x")
            cv._refs = []

        # --- search bar ---
        sy = S(8)
        top._refs.append(rr_img(inner, SB, S(10), CARD, CHROME, BORDER, S(1)))
        top.create_image(PAD, sy, image=top._refs[-1], anchor="nw")
        top._refs.append(ico_img("terminal", S(16), S(16), "rr", CARD, MUTED, CARD))
        top.create_image(PAD + S(10), sy + (SB - S(16)) // 2, image=top._refs[-1], anchor="nw")
        ent = tk.Entry(top, bg=CARD, fg=FG, insertbackground=ACCENT, relief="flat", bd=0,
                       highlightthickness=0, font=(FONT, 9))
        top.create_window(PAD + S(34), sy + SB // 2, window=ent, anchor="w",
                          width=inner - S(100))
        self._keycap(top, PAD + inner - S(10), sy + SB // 2, "Alt+C", CARD)
        ph = top.create_text(PAD + S(34), sy + SB // 2,
                             text="Switch account...",
                             anchor="w", fill=MUTED, font=(FONT, 9), state="disabled")

        def visible():
            q = ent.get().strip().lower()
            return [nm for nm in names
                    if not q or q in nm.lower() or q in (emails.get(nm) or "").lower()]

        # --- account list ---
        name_font = tkfont.Font(family=FONT, size=9, weight="bold")

        def draw_rows():
            mid.delete("all")
            mid._refs = []
            mid.create_text(PAD, S(10), text="CLAUDE ACCOUNTS", anchor="w", fill=MUTED,
                            font=(FONT, 8, "bold"))
            mid.create_text(PAD + inner, S(10), text=f"Press 1-{min(n, 9)} to switch",
                            anchor="e", fill=MUTED, font=(MONO, 7))
            q = ent.get().strip().lower()
            y = S(26)
            for i, name in enumerate(names):
                em = emails.get(name)
                if q and q not in name.lower() and q not in (em or "").lower():
                    continue
                is_active = name == active
                tag = f"row{i}"
                border, bw_ = (ACCENT, S(2)) if is_active else (None, 0)
                f_bg = fade_frames(rr_pil(inner, RH, S(10), CARD, BG, border, bw_),
                                   rr_pil(inner, RH, S(10), HOVER, BG, border, bw_))
                bg = mid.create_image(PAD, y, image=f_bg[0], anchor="nw", tags=tag)
                cy = y + RH // 2
                ax = PAD + S(10)
                mid.create_image(ax, y + (RH - D) // 2, image=chip_img(D, color_for(name), None, CARD),
                                 anchor="nw", state="disabled")
                mid.create_text(ax + D // 2, cy, text=name[:1].upper(), fill="white",
                                font=(FONT, 9, "bold"), state="disabled")
                tx = ax + D + S(8)
                mid.create_text(tx, cy, text=name, anchor="w", fill=FG,
                                font=(FONT, 9, "bold"), state="disabled")
                if em:
                    mid.create_text(tx + name_font.measure(name) + S(8), cy, text=em, anchor="w",
                                    fill=MUTED, font=(MONO, 7), state="disabled")
                kw = self._keycap(mid, PAD + inner - S(10), cy, str(i + 1), CARD, mint=is_active)
                if is_active:
                    mid.create_text(PAD + inner - S(10) - kw - S(8), cy, text="\u25cf Active",
                                    anchor="e", fill=ACCENT, font=(FONT, 8, "bold"), state="disabled")

                fader = Fade(mid, [(bg, f_bg)])
                last = len(f_bg) - 1
                mid.tag_bind(tag, "<Enter>", lambda e, f=fader, l=last: (f.go(l), mid.config(cursor="hand2")))
                mid.tag_bind(tag, "<Leave>", lambda e, f=fader: (f.go(0), mid.config(cursor="")))
                mid.tag_bind(tag, "<Button-1>", lambda e, nm=name: self._pick(nm, active))
                mid.tag_bind(tag, "<Button-3>",
                             lambda e, nm=name: self._act(remove_account, nm) if nm != active else None)
                y += RH + RG

        def on_change(e=None):
            top.itemconfigure(ph, text="" if ent.get() else "Switch account...")
            draw_rows()

        draw_rows()

        # --- footer: plain text links with keybind labels ---
        items = [("Add", "^N", lambda: self._act(add_account), False, None),
                 ("Rename", "^R", lambda: self._act(rename_active), False, None),
                 ("Diagnostics", "^D", lambda: self._act(show_info), False, None),
                 ("Autostart", None, self._toggle_auto, auto_on, "windows")]
        lf = tkfont.Font(family=FONT, size=8)
        widths = [lf.measure(lbl) + ((S(6) + S(18)) if ic else 0)
                  + ((S(6) + S(7 * len(k) + 10)) if k else 0)
                  for lbl, k, _, _, ic in items]
        gap = (inner - sum(widths)) // (len(items) - 1)
        x, cy = PAD, BOT_H // 2
        for (label, keys, cb, on, ic), wdt in zip(items, widths):
            self._link(bot, x, cy, label, keys, cb, on=on, icon=ic)
            x += wdt + gap

        # --- keyboard ---
        def digit(k):
            def h(e):
                if ent.get():
                    return None
                idx = int(k) - 1
                if idx < n:
                    self._pick(names[idx], active)
                    return "break"
                return None
            return h

        def enter_first(e):
            vis = visible()
            if vis:
                self._pick(vis[0], active)
            return "break"

        hotkeys = {"<Control-n>": lambda: self._act(add_account),
                   "<Control-r>": lambda: self._act(rename_active),
                   "<Control-d>": lambda: self._act(show_info)}
        for seq, fn in hotkeys.items():
            ent.bind(seq, lambda e, fn=fn: (fn(), "break")[1])
            p.bind(seq, lambda e, fn=fn: fn())
        for k in "123456789":
            ent.bind(f"<Key-{k}>", digit(k))
        ent.bind("<Return>", enter_first)
        ent.bind("<KeyRelease>", on_change)
        ent.bind("<Escape>", lambda e: self.close_popup())
        p.bind("<Escape>", lambda e: self.close_popup())

        p.update_idletasks()
        w, h = p.winfo_reqwidth(), p.winfo_reqheight()
        l, t, r, b = self._work_area()
        fx, fy = r - w - S(8), b - h - S(8)
        off = S(14) if animate else 0
        p.geometry(f"{w}x{h}+{fx}+{fy + off}")
        style_window(p)
        p.bind("<FocusOut>", lambda e: p.after(150, self._maybe_close))
        p.focus_force()
        ent.focus_force()
        if animate:
            self._animate_in(p, fx, fy, off)

    def _animate_in(self, p, x, y, off, steps=9):
        """Fade in while sliding up into place (ease-out)."""
        def step(i=1):
            if self.popup is not p:
                return
            e = 1 - (1 - i / steps) ** 3
            try:
                p.attributes("-alpha", e)
                p.geometry(f"+{x}+{int(y + off * (1 - e))}")
            except tk.TclError:
                return
            if i < steps:
                p.after(15, lambda: step(i + 1))

        step()

    def _act(self, fn, *args):
        self.close_popup()
        run_async(fn, *args)

    def _toggle_auto(self):
        toggle_autostart()
        on = autostart_enabled()  # read the real state back from the registry
        a = getattr(self, "_auto_state", None)
        if not a:
            return
        col = ACCENT if on else FG
        st = a["st"]
        st["col"] = col
        st["n"] = icon_box_img(a["icon"], a["box"], col, "#262626", CHROME)
        st["h"] = icon_box_img(a["icon"], a["box"], ACCENT, "#262626", CHROME)
        try:
            a["c"].itemconfig(a["text"], fill=col)
            a["c"].itemconfig(a["ic"], image=st["n"])
        except tk.TclError:
            pass


ui = None


def ask(title, prompt, default=""):
    return (ui.call(lambda: ui.input_dialog(title, prompt, default)) or "").strip()


def confirm(title, text):
    return bool(ui.call(lambda: ui.confirm_dialog(title, text)))


def notify(msg):
    try:
        icon.notify(msg, "Claude Switcher")
    except Exception:
        pass


# ---------- processes ----------
def claude_procs():
    """Claude *Desktop* processes. Skips Claude Code CLI (also claude.exe)."""
    found = []
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info["name"] or "").lower() != "claude.exe":
                continue
            exe = (p.exe() or "").lower().replace("/", "\\")
            if any(x in exe for x in ("\\.local\\", "node_modules", "\\.claude\\", "\\npm\\")):
                continue
            found.append(p)
        except psutil.Error:
            pass
    return found


def running_user_data_dir():
    for p in claude_procs():
        try:
            for arg in p.cmdline():
                if arg.startswith("--user-data-dir="):
                    return Path(arg.split("=", 1)[1].strip('"'))
        except psutil.Error:
            pass
    return None


def open_file_roots():
    """Folders (2 levels under AppData) that Claude currently has files open in."""
    roots = set()
    for p in claude_procs():
        try:
            for f in p.open_files():
                path = Path(f.path)
                for base in (APPDATA, LOCALAPPDATA):
                    try:
                        rel = path.relative_to(base)
                    except ValueError:
                        continue
                    if rel.parts and rel.parts[0].lower() in ("temp", "anthropicclaude"):
                        continue
                    roots.add(str(base / Path(*rel.parts[:2])))
        except (psutil.Error, OSError):
            pass
    return sorted(roots)


def stop_claude():
    procs = claude_procs()
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(procs, timeout=3)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=3)
    time.sleep(0.25)
    left = claude_procs()
    if left:
        raise RuntimeError(
            f"Could not close Claude ({len(left)} process(es) still running). "
            "Quit Claude from Task Manager and try again.")


def launch_claude():
    exe = LOCALAPPDATA / "AnthropicClaude" / "claude.exe"
    if exe.exists():
        subprocess.Popen([str(exe)], close_fds=True,
                         creationflags=0x00000208)  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        os.startfile("claude://")


# ---------- data folders ----------
def detect_targets():
    c = []
    d = running_user_data_dir()
    if d and d.exists():
        c.append(d)
    r = APPDATA / "Claude"
    if r.exists():
        c.append(r)
    l = LOCALAPPDATA / "Claude"
    if l.exists():
        c.append(l)
    try:
        for pkg in (LOCALAPPDATA / "Packages").glob("*Claude*"):
            for sub in (("LocalCache", "Roaming", "Claude"), ("LocalCache", "Local", "Claude")):
                cand = pkg.joinpath(*sub)
                if cand.exists():
                    c.append(cand)
    except OSError:
        pass
    return c


def update_targets():
    known = [t.lower() for t in cfg["targets"]]
    for t in detect_targets():
        if str(t).lower() not in known:
            cfg["targets"].append(str(t))
            known.append(str(t).lower())
    save_cfg()
    return [Path(t) for t in cfg["targets"]]


def key(path):
    return hashlib.md5(str(path).lower().encode()).hexdigest()[:8]


def move(src, dst):
    last = None
    for _ in range(40):
        try:
            os.replace(src, dst)
            return
        except OSError as e:
            last = e
            time.sleep(0.25)
    raise last


def set_aside(path):
    """Keep a stale folder under a new name (retrying while Windows lets go of it)."""
    if path.exists():
        move(path, path.with_name(f"{path.name}.old-{int(time.time())}"))


def swap_out(targets, stash):
    """Move the live data folders into the stash folder of the account we're leaving."""
    reuse = False
    if stash.exists():
        try:
            reuse = not any(stash.iterdir())  # empty leftover: just use it
        except OSError:
            reuse = False
    if not reuse:
        try:
            set_aside(stash)
        except OSError:
            raise RuntimeError(
                f"Windows won't release this folder:\n{stash}\n\n"
                "Close any File Explorer window or program that has it open, "
                "then try again.")
        stash.mkdir(parents=True)
    for t in targets:
        if t.exists():
            move(t, stash / key(t))


def swap_in(targets, profile_dir):
    found = False
    for t in targets:
        src = profile_dir / key(t)
        if src.exists():
            move(src, t)
            found = True
    try:
        profile_dir.rmdir()  # tidy up: nothing left in it now
    except OSError:
        pass
    return found


def rollback(targets, stash):
    for t in targets:
        s = stash / key(t)
        if s.exists():
            if t.exists():
                set_aside(t)
            move(s, t)


def safe_name(name):
    return all(c not in name for c in '\\/:*?"<>|') and name not in (".", "..")


# ---------- account email (best effort) ----------
_EMAIL_B = re.compile(rb"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63})*\.[A-Za-z]{2,24}")
_EMAIL_S = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63})*\.[A-Za-z]{2,24}")
_BAD_TLD = {"png", "jpg", "jpeg", "gif", "svg", "webp", "js", "css", "json", "map", "ico", "woff", "woff2"}
_BAD_BITS = ("noreply", "no-reply", "donotreply", "@sentry", "@example.", "@users.noreply")
_SCAN_DIRS = ("Local Storage", "Session Storage", "IndexedDB", "logs")


def _email_ok(e):
    e = e.lower()
    return e.rsplit(".", 1)[-1] not in _BAD_TLD and not any(b in e for b in _BAD_BITS)


def scan_for_email(dirs):
    """Look through Claude's data folders for the most common email address."""
    counts = Counter()
    budget = 150  # max files to read
    for d in dirs:
        for root, dnames, fnames in os.walk(d):
            rel = Path(root).relative_to(d)
            if rel.parts and rel.parts[0] not in _SCAN_DIRS:
                dnames[:] = []
                continue
            for fn in fnames:
                if not rel.parts and not fn.lower().endswith((".json", ".log", ".txt")):
                    continue
                if budget <= 0:
                    break
                try:
                    fp = Path(root) / fn
                    if fp.stat().st_size > 3_000_000:
                        continue
                    data = fp.read_bytes()
                except OSError:
                    continue
                budget -= 1
                for m in _EMAIL_B.findall(data):
                    e = m.decode("ascii", "ignore").lower()
                    if _email_ok(e):
                        counts[e] += 1
                if b"@\x00" in data:  # UTF-16 storage
                    for off in (0, 1):
                        chunk = data[off:]
                        chunk = chunk[: len(chunk) - (len(chunk) % 2)]
                        for e in _EMAIL_S.findall(chunk.decode("utf-16le", "ignore")):
                            if _email_ok(e):
                                counts[e.lower()] += 1
    return counts.most_common(1)[0][0] if counts else None


def get_email(name, force=False):
    """Email for an account: set by you, remembered earlier, or found in its saved data.
    A failed search is remembered for a day so switching stays fast."""
    emails = cfg.setdefault("emails", {})
    if emails.get(name):
        return emails[name]
    miss = cfg.setdefault("email_miss", {})
    if not force and time.time() - miss.get(name, 0) < 86400:
        return None
    if name == cfg["active"]:
        dirs = [Path(t) for t in cfg["targets"] if Path(t).exists()]
    else:
        pd = PROFILES / name
        dirs = [x for x in pd.glob("*") if x.is_dir()] if pd.exists() else []
    found = scan_for_email(dirs)
    if found:
        emails[name] = found
        miss.pop(name, None)
    else:
        miss[name] = time.time()
    save_cfg()
    return found


def set_email(name, email):
    if name not in cfg["profiles"]:
        raise RuntimeError(f"No account named '{name}'.")
    if email:
        cfg.setdefault("emails", {})[name] = email.strip()
    else:
        cfg.setdefault("emails", {}).pop(name, None)
    save_cfg()


# ---------- actions ----------
import contextlib


@contextlib.contextmanager
def op_lock(timeout=90):
    """One account operation at a time, across the tray app AND cswitch.exe."""
    with lock:  # threads inside this process
        BASE.mkdir(parents=True, exist_ok=True)
        f = open(BASE / "switch.lock", "a+b")
        try:
            if f.tell() == 0 and os.path.getsize(BASE / "switch.lock") == 0:
                f.write(b"0")
                f.flush()
            import msvcrt
            end = time.time() + timeout
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.time() > end:
                        raise RuntimeError("Another account switch is still running. Try again in a moment.")
                    time.sleep(0.2)
            try:
                yield
            finally:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        finally:
            f.close()


def switch_to(name, launch=True):
    with op_lock():
        reload_cfg()
        if name == cfg["active"]:
            if launch:
                launch_claude()
            return
        try:
            get_email(cfg["active"])  # remember who is leaving while their data is still live
        except Exception:
            pass
        targets = update_targets()
        stash = PROFILES / cfg["active"]
        target = PROFILES / name
        stop_claude()
        PROFILES.mkdir(parents=True, exist_ok=True)
        swap_out(targets, stash)
        try:
            had_login = swap_in(targets, target)
        except Exception:
            rollback(targets, stash)
            raise
        cfg["active"] = name
        save_cfg()
        refresh()
        if launch:
            launch_claude()
        if not had_login:
            notify(f"No saved login for '{name}' - log in and it will be saved.")


def add_account(name=None, launch=True):
    """Stash the current login and start a fresh (logged-out) account called `name`."""
    if name is None:  # tray app: ask in a dialog
        name = ask("Add account", "Name for the NEW account (you'll log in fresh):")
    name = (name or "").strip()
    if not name:
        return
    with op_lock():
        reload_cfg()
        if not safe_name(name) or name.lower() in [n.lower() for n in cfg["profiles"]]:
            raise RuntimeError(f"Invalid or duplicate account name: '{name}'")
        try:
            get_email(cfg["active"])
        except Exception:
            pass
        targets = update_targets()
        stop_claude()
        PROFILES.mkdir(parents=True, exist_ok=True)
        swap_out(targets, PROFILES / cfg["active"])
        cfg["profiles"].append(name)
        cfg["active"] = name
        ensure_colors()
        refresh()
        if launch:
            launch_claude()
    notify(f"Log in to '{name}' in Claude. It is saved automatically when you switch away.")


def remove_account(name, ask_first=True):
    with op_lock():
        reload_cfg()
        if name == cfg["active"]:
            raise RuntimeError("Switch to another account before removing this one.")
        if name not in cfg["profiles"]:
            raise RuntimeError(f"No account named '{name}'.")
    if ask_first and not confirm("Remove account", f"Delete the saved login for '{name}'?"):
        return
    with op_lock():
        reload_cfg()
        shutil.rmtree(PROFILES / name, ignore_errors=True)
        if name in cfg["profiles"]:
            cfg["profiles"].remove(name)
        cfg.setdefault("emails", {}).pop(name, None)
        ensure_colors()
        refresh()


def rename_active():
    old = cfg["active"]
    new = ask("Rename", f"New name for '{old}':", old)
    if not new or new == old:
        return
    if not safe_name(new) or new in cfg["profiles"]:
        notify("Invalid or duplicate name.")
        return
    with op_lock():
        cfg["profiles"][cfg["profiles"].index(old)] = new
        cfg["active"] = new
        if old in cfg.setdefault("emails", {}):
            cfg["emails"][new] = cfg["emails"].pop(old)
        if old in cfg.setdefault("colors", {}):
            cfg["colors"][new] = cfg["colors"].pop(old)  # keep the same colour
        ensure_colors()
        refresh()


# ---------- start with Windows ----------
def autostart_enabled():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def toggle_autostart():
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if autostart_enabled():
            winreg.DeleteValue(k, APP_NAME)
        else:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, f'"{sys.executable}"')


# ---------- tray ----------
def make_icon(name):
    S = 256  # draw big, shrink for smooth edges
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((10, 10, S - 10, S - 10), radius=70, fill=color_for(name))
    font = None
    for f in ("seguisb.ttf", "arialbd.ttf"):
        try:
            font = ImageFont.truetype(f, 160)
            break
        except OSError:
            pass
    if font is None:
        font = ImageFont.load_default()
    d.text((S / 2, S / 2 + 6), (name[:1] or "?").upper(), fill="white", font=font, anchor="mm")
    return img.resize((64, 64), Image.LANCZOS)


def refresh():
    if icon:
        icon.icon = make_icon(cfg["active"])
        icon.title = f"Claude: {cfg['active']}"
        icon.update_menu()


def report_error(e):
    text = _tb.format_exc()
    try:
        BASE.mkdir(parents=True, exist_ok=True)
        (BASE / "error.log").write_text(text, encoding="utf-8")
    except Exception:
        pass
    msg = f"{e}\n\nFull details: {BASE / 'error.log'}"
    ui.call(lambda: ui.message_dialog("Claude Switcher", msg, error=True), wait=False)


def run_async(fn, *args):
    def wrapper():
        try:
            fn(*args)
        except Exception as e:
            report_error(e)
    threading.Thread(target=wrapper, daemon=True).start()


def show_info():
    procs = claude_procs()
    tl = "\n".join(f"  {'OK      ' if Path(t).exists() else 'missing '}{t}" for t in cfg["targets"]) or "  (none)"
    ol = "\n".join("  " + r for r in open_file_roots()) or "  (Claude not running / nothing found)"
    msg = (f"Active: {cfg['active']}\nAccounts: {', '.join(cfg['profiles'])}\n\n"
           f"Folders being swapped:\n{tl}\n\n"
           f"Folders Claude has files open in right now:\n{ol}\n\n"
           f"Claude processes: {len(procs)}")
    ui.call(lambda: ui.message_dialog("Diagnostics", msg, mono=True), wait=False)


def _switch_action(n):
    def action(icon_, item):
        run_async(switch_to, n)
    return action


def _checked(n):
    def checked(item):
        return cfg["active"] == n
    return checked


def build_menu():
    switch_items = [pystray.MenuItem(n, _switch_action(n), checked=_checked(n), radio=True)
                    for n in cfg["profiles"]]
    return [
        pystray.MenuItem("Open switcher", lambda *_: ui.call(ui.toggle_popup, wait=False), default=True),
        pystray.MenuItem("Switch to", pystray.Menu(*switch_items)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open Claude", lambda *_: launch_claude()),
        pystray.MenuItem("Quit", lambda i, item: i.stop()),
    ]


# ---------- global hotkey (Alt+C) ----------
def start_hotkey():
    def loop():
        try:
            import ctypes
            from ctypes import wintypes
            u32 = ctypes.windll.user32
            MOD_ALT, MOD_NOREPEAT, VK_C, WM_HOTKEY = 0x0001, 0x4000, 0x43, 0x0312
            if not u32.RegisterHotKey(None, 1, MOD_ALT | MOD_NOREPEAT, VK_C):
                ui.call(lambda: ui.message_dialog(
                    "Claude Switcher",
                    "Couldn't register the Alt+C hotkey. Another app is probably using it.\n"
                    "The tray icon still works."), wait=False)
                return
            msg = wintypes.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY:
                    ui.call(ui.toggle_popup, wait=False)
        except Exception:
            pass

    threading.Thread(target=loop, daemon=True).start()


def first_run():
    name = ask("Claude Switcher",
               "Name the account Claude is logged into right now\n(e.g. Personal, Work):",
               "Account 1") or "Account 1"
    if not safe_name(name):
        name = "Account 1"
    cfg["active"] = name
    cfg["profiles"] = [name]
    save_cfg()
    update_targets()


def main():
    global icon, ui
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
    except Exception:
        pass
    ui = UI()
    BASE.mkdir(parents=True, exist_ok=True)
    load_cfg()
    if not cfg["active"]:
        first_run()
    ensure_colors()
    start_hotkey()
    icon = pystray.Icon(APP_NAME, make_icon(cfg["active"]), f"Claude: {cfg['active']}",
                        menu=pystray.Menu(lambda: build_menu()))
    icon.run()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _crash(*sys.exc_info())
