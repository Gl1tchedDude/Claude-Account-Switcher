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
import queue
import threading
import subprocess
from pathlib import Path

import psutil
import pystray
from PIL import Image, ImageDraw, ImageFont
import tkinter as tk

APPDATA = Path(os.environ["APPDATA"])
LOCALAPPDATA = Path(os.environ["LOCALAPPDATA"])

BASE = APPDATA / "ClaudeSwitcher"
PROFILES = BASE / "profiles"
CONFIG = BASE / "config.json"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "ClaudeSwitcher"
CFG_VERSION = 2

lock = threading.Lock()
cfg = {"v": CFG_VERSION, "active": None, "profiles": [], "targets": []}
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


def save_cfg():
    BASE.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


# ---------- theme + UI ----------
BG, CARD, HOVER = "#1c1b1a", "#262523", "#33312e"
FG, MUTED, ACCENT, BORDER, DANGER = "#f2efe9", "#9b958c", "#d97757", "#3a3835", "#e5645a"
FONT = "Segoe UI"
PALETTE = ["#D97757", "#4F7CAC", "#6A994E", "#9B5DE5", "#C2578B", "#2A9D8F", "#B08900", "#5C6BC0"]


def color_for(name):
    return PALETTE[int(hashlib.md5(name.encode()).hexdigest(), 16) % len(PALETTE)]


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
    def __init__(self, parent, text, command, accent=False, **kw):
        bg = ACCENT if accent else CARD
        hov = "#e58a6c" if accent else HOVER
        super().__init__(parent, text=text, bg=bg, fg=BG if accent else FG,
                         font=(FONT, 10, "bold" if accent else "normal"),
                         padx=14, pady=8, cursor="hand2", **kw)
        self.bind("<Enter>", lambda e: self.config(bg=hov))
        self.bind("<Leave>", lambda e: self.config(bg=bg))
        self.bind("<Button-1>", lambda e: command())


def _set_bg(widget, color):
    try:
        widget.config(bg=color)
    except tk.TclError:
        pass
    for c in widget.winfo_children():
        _set_bg(c, color)


def _bind_all(widget, event, fn):
    widget.bind(event, fn, add="+")
    for c in widget.winfo_children():
        _bind_all(c, event, fn)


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
        self.root = tk.Tk()
        self.root.withdraw()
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
        d.wait_window()

    def input_dialog(self, title, prompt, default=""):
        d, result = self._dialog(title), [""]
        f = tk.Frame(d, bg=BG, padx=22, pady=20)
        f.pack()
        tk.Label(f, text=prompt, bg=BG, fg=FG, font=(FONT, 10), justify="left",
                 wraplength=340).pack(anchor="w")
        e = tk.Entry(f, bg=CARD, fg=FG, insertbackground=FG, relief="flat", font=(FONT, 12),
                     highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT)
        e.pack(fill="x", pady=(12, 16), ipady=7)
        e.insert(0, default)
        e.select_range(0, "end")

        def ok(*_):
            result[0] = e.get()
            d.destroy()

        row = tk.Frame(f, bg=BG)
        row.pack(anchor="e")
        Btn(row, "Cancel", d.destroy).pack(side="left", padx=(0, 8))
        Btn(row, "OK", ok, accent=True).pack(side="left")
        d.bind("<Return>", ok)
        d.bind("<Escape>", lambda e: d.destroy())
        self._show(d, e)
        return result[0]

    def confirm_dialog(self, title, text):
        d, result = self._dialog(title), [False]
        f = tk.Frame(d, bg=BG, padx=22, pady=20)
        f.pack()
        tk.Label(f, text=text, bg=BG, fg=FG, font=(FONT, 10), justify="left",
                 wraplength=340).pack(anchor="w", pady=(0, 18))

        def yes():
            result[0] = True
            d.destroy()

        row = tk.Frame(f, bg=BG)
        row.pack(anchor="e")
        Btn(row, "Cancel", d.destroy).pack(side="left", padx=(0, 8))
        Btn(row, "Yes, delete", yes, accent=True).pack(side="left")
        d.bind("<Escape>", lambda e: d.destroy())
        self._show(d)
        return result[0]

    def message_dialog(self, title, text, error=False, mono=False):
        d = self._dialog(title)
        f = tk.Frame(d, bg=BG, padx=22, pady=20)
        f.pack()
        if error:
            tk.Label(f, text="Something went wrong", bg=BG, fg=DANGER,
                     font=(FONT, 11, "bold")).pack(anchor="w", pady=(0, 8))
        tk.Label(f, text=text, bg=BG, fg=FG, justify="left", wraplength=460,
                 font=("Consolas", 9) if mono else (FONT, 10)).pack(anchor="w", pady=(0, 18))
        Btn(f, "Close", d.destroy, accent=True).pack(anchor="e")
        d.bind("<Escape>", lambda e: d.destroy())
        d.bind("<Return>", lambda e: d.destroy())
        self._show(d)

    # ----- popup -----
    def toggle_popup(self):
        if self.popup is not None:
            self.close_popup()
        elif time.time() - self.last_close > 0.35:  # tray click that just closed it
            self.open_popup()

    def close_popup(self):
        if self.popup is not None:
            try:
                self.popup.destroy()
            except tk.TclError:
                pass
            self.popup = None
            self.last_close = time.time()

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

    def open_popup(self):
        p = tk.Toplevel(self.root)
        self.popup = p
        p.overrideredirect(True)
        p.attributes("-topmost", True)
        p.configure(bg=BORDER)
        body = tk.Frame(p, bg=BG)
        body.pack(padx=1, pady=1)
        inner = tk.Frame(body, bg=BG, padx=14, pady=14)
        inner.pack()
        tk.Frame(inner, width=310, height=1, bg=BG).pack()

        head = tk.Frame(inner, bg=BG)
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text="Claude accounts", bg=BG, fg=FG, font=(FONT, 13, "bold")).pack(anchor="w")
        tk.Label(head, text="Click an account to switch", bg=BG, fg=MUTED,
                 font=(FONT, 9)).pack(anchor="w")

        for name in cfg["profiles"]:
            self._row(inner, name, name == cfg["active"])

        Btn(inner, "+  Add account", lambda: self._act(add_account), accent=True).pack(
            fill="x", pady=(10, 6))
        foot = tk.Frame(inner, bg=BG)
        foot.pack(fill="x")
        foot.columnconfigure((0, 1, 2), weight=1, uniform="f")
        Btn(foot, "Rename", lambda: self._act(rename_active)).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        Btn(foot, "Diagnostics", lambda: self._act(show_info)).grid(row=0, column=1, sticky="ew", padx=2)
        Btn(foot, "Autostart " + ("ON" if autostart_enabled() else "OFF"),
            self._toggle_auto).grid(row=0, column=2, sticky="ew", padx=(4, 0))

        p.update_idletasks()
        w, h = p.winfo_reqwidth(), p.winfo_reqheight()
        l, t, r, b = self._work_area()
        p.geometry(f"{w}x{h}+{r - w - 12}+{b - h - 12}")
        style_window(p)
        p.bind("<Escape>", lambda e: self.close_popup())
        p.bind("<FocusOut>", lambda e: p.after(150, self._maybe_close))
        p.focus_force()

    def _row(self, parent, name, active):
        row = tk.Frame(parent, bg=CARD, highlightthickness=1,
                       highlightbackground=ACCENT if active else CARD)
        row.pack(fill="x", pady=3)
        av = tk.Canvas(row, width=40, height=40, bg=CARD, highlightthickness=0)
        av.create_oval(2, 2, 38, 38, fill=color_for(name), outline="")
        av.create_text(20, 20, text=name[:1].upper(), fill="white", font=(FONT, 13, "bold"))
        av.pack(side="left", padx=(10, 10), pady=8)
        txt = tk.Frame(row, bg=CARD)
        txt.pack(side="left", fill="x", expand=True)
        tk.Label(txt, text=name, bg=CARD, fg=FG, font=(FONT, 11, "bold"), anchor="w").pack(anchor="w")
        tk.Label(txt, text="Active" if active else "Click to switch", bg=CARD,
                 fg=ACCENT if active else MUTED, font=(FONT, 9), anchor="w").pack(anchor="w")
        if not active:
            x = tk.Label(row, text="\u2715", bg=CARD, fg=MUTED, font=(FONT, 10), padx=12, cursor="hand2")
            x.pack(side="right")
            x.bind("<Enter>", lambda e: x.config(fg=DANGER))
            x.bind("<Leave>", lambda e: x.config(fg=MUTED))
            x.bind("<Button-1>", lambda e: self._act(remove_account, name))
            row.config(cursor="hand2")
            _bind_all(row, "<Enter>", lambda e: _set_bg(row, HOVER))
            _bind_all(row, "<Leave>", lambda e: _set_bg(row, CARD))
            for w in (row, av, txt, *txt.winfo_children()):
                w.bind("<Button-1>", lambda e: self._act(switch_to, name))

    def _act(self, fn, *args):
        self.close_popup()
        run_async(fn, *args)

    def _toggle_auto(self):
        toggle_autostart()
        self.close_popup()
        self.open_popup()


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
    for p in psutil.process_iter(["name", "exe"]):
        try:
            if (p.info["name"] or "").lower() != "claude.exe":
                continue
            exe = (p.info["exe"] or "").lower().replace("/", "\\")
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
    time.sleep(0.8)
    left = claude_procs()
    if left:
        raise RuntimeError(
            f"Could not close Claude ({len(left)} process(es) still running). "
            "Quit Claude from Task Manager and try again.")


def launch_claude():
    exe = LOCALAPPDATA / "AnthropicClaude" / "claude.exe"
    if exe.exists():
        subprocess.Popen([str(exe)], close_fds=True)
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
    if path.exists():
        path.rename(path.with_name(f"{path.name}.old-{int(time.time())}"))


def swap_out(targets, stash):
    """Move the live data folders into the stash folder of the account we're leaving."""
    set_aside(stash)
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


# ---------- actions ----------
def switch_to(name):
    with lock:
        if name == cfg["active"]:
            launch_claude()
            return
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
        launch_claude()
        if not had_login:
            notify(f"No saved login for '{name}' - log in and it will be saved.")


def add_account():
    name = ask("Add account", "Name for the NEW account (you'll log in fresh):")
    if not name:
        return
    if not safe_name(name) or name in cfg["profiles"]:
        notify("Invalid or duplicate name.")
        return
    with lock:
        targets = update_targets()
        stop_claude()
        PROFILES.mkdir(parents=True, exist_ok=True)
        swap_out(targets, PROFILES / cfg["active"])
        cfg["profiles"].append(name)
        cfg["active"] = name
        save_cfg()
        refresh()
        launch_claude()
    notify(f"Log in to '{name}' in Claude. It is saved automatically when you switch away.")


def remove_account(name):
    if name == cfg["active"]:
        notify("Switch to another account before removing this one.")
        return
    if not confirm("Remove account", f"Delete the saved login for '{name}'?"):
        return
    with lock:
        shutil.rmtree(PROFILES / name, ignore_errors=True)
        cfg["profiles"].remove(name)
        save_cfg()
        refresh()


def rename_active():
    old = cfg["active"]
    new = ask("Rename", f"New name for '{old}':", old)
    if not new or new == old:
        return
    if not safe_name(new) or new in cfg["profiles"]:
        notify("Invalid or duplicate name.")
        return
    with lock:
        cfg["profiles"][cfg["profiles"].index(old)] = new
        cfg["active"] = new
        save_cfg()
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
    icon = pystray.Icon(APP_NAME, make_icon(cfg["active"]), f"Claude: {cfg['active']}",
                        menu=pystray.Menu(lambda: build_menu()))
    icon.run()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _crash(*sys.exc_info())
