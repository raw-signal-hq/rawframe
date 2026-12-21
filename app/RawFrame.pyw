"""RawFrame - the desktop app for the local GPU enhancer (no console, no browser page).

Add videos from this PC, choose the target FPS / model / quality / encoder and watch the queue
render; results are saved to Videos\\RawFrame. The same window runs the render server the
RawFrame extension talks to (service.HOST, service.PORT) and lists the videos it sends, by name, with
progress, time left, Cancel and Retry. The options are the same ones the extension's popup shows:
a change on either side appears on the other.
Closing the window keeps the engine running in the notification area; Quit is in the icon's menu.
"""
import ctypes
import http.client
import json
import math
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
import winreg
from pathlib import Path
from tkinter import filedialog, messagebox

import preview
import service
import tools_setup
import updater

HERE = Path(__file__).resolve().parent
ASSET_DIR = Path(getattr(sys, "_MEIPASS", HERE))
TITLE = "RawFrame"
# One address for both cases: TikTok shows its QR-code sign-in here when signed out,
# and goes straight to the upload page when already signed in.
TIKTOK = "https://www.tiktok.com/login/qrcode?redirect_url=https%3A%2F%2Fwww.tiktok.com%2Ftiktokstudio%2Fupload"
STAGES = {"queued": "Waiting", "patch": "Patching", "upload": "Receiving", "extract": "Extracting", "interpolate": "Interpolating",
          "encode": "Encoding", "verify": "Checking", "done": "Done", "error": "Failed"}
ENCODERS = {
    "h264_nvenc": "H.264", "hevc_nvenc": "H.265", "av1_nvenc": "AV1",
    "h264_amf": "H.264", "hevc_amf": "H.265",
    "h264_qsv": "H.264", "hevc_qsv": "H.265",
    "libx264": "CPU",
}
# The window is drawn as a console: a panel with keys, a knob, readouts and a recessed bay for the queue.
BG, CARD, TRACK, TEXT, SUB = "#1b1b18", "#161613", "#2b2b25", "#e9e6dc", "#8f8c80"
ACCENT, ACCENT_HI, RED, GREEN, HOVER = "#d7ff3e", "#e8ff8a", "#ff5a3d", "#d7ff3e", "#3a3a33"
WELL, EDGE, KEY, KEY_HOT, KEY_DOWN, BEVEL = "#0c0c0a", "#050504", "#292925", "#32322c", "#20201d", "#4a4a41"
TICK, LAMP_GLOW, LCD_DIM, SLOT, CARD_EDGE, SEG_OFF = "#6a6a60", "#56661a", "#8ea030", "#5d6b1f", "#26261f", "#26261f"
FONT, MONO, LEGEND = "Segoe UI", "Cascadia Mono", "Bahnschrift"

user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)
user32.FindWindowW.restype = user32.GetParent.restype = user32.SetWindowLongPtrW.restype = ctypes.c_void_p
user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.GetParent.argtypes = user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, WNDPROC]
user32.CallWindowProcW.restype = ctypes.c_ssize_t
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
shell32.DragAcceptFiles.argtypes = [ctypes.c_void_p, ctypes.c_bool]
shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
shell32.DragFinish.argtypes = [ctypes.c_void_p]


kernel32 = ctypes.windll.kernel32
kernel32.GetModuleHandleW.restype = ctypes.c_void_p
kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", ctypes.c_uint), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
                ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", ctypes.c_wchar_p), ("lpszClassName", ctypes.c_wchar_p)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("hWnd", ctypes.c_void_p), ("uID", ctypes.c_uint),
                ("uFlags", ctypes.c_uint), ("uCallbackMessage", ctypes.c_uint), ("hIcon", ctypes.c_void_p),
                ("szTip", ctypes.c_wchar * 128), ("dwState", ctypes.c_uint32), ("dwStateMask", ctypes.c_uint32),
                ("szInfo", ctypes.c_wchar * 256), ("uVersion", ctypes.c_uint), ("szInfoTitle", ctypes.c_wchar * 64),
                ("dwInfoFlags", ctypes.c_uint32), ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", ctypes.c_void_p)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint), ("wParam", ctypes.c_size_t),
                ("lParam", ctypes.c_ssize_t), ("time", ctypes.c_uint32), ("pt", POINT)]


user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.restype = user32.LoadImageW.restype = user32.CreatePopupMenu.restype = ctypes.c_void_p
user32.CreateWindowExW.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_void_p, ctypes.c_void_p]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
user32.TranslateMessage.argtypes = user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
user32.AppendMenuW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p]
user32.TrackPopupMenu.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_void_p, ctypes.c_void_p]
user32.DestroyMenu.argtypes = user32.DestroyWindow.argtypes = [ctypes.c_void_p]
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.RegisterWindowMessageW.argtypes = [ctypes.c_wchar_p]
user32.RegisterWindowMessageW.restype = ctypes.c_uint
shell32.Shell_NotifyIconW.argtypes = [ctypes.c_uint32, ctypes.POINTER(NOTIFYICONDATAW)]


class Tray:
    """RawFrame's icon in the notification area, with Open and Quit.

    Windows reports clicks to a hidden window of its own, on a thread of its own. That thread never
    touches tkinter: it only writes "open" / "quit" into `events`, which the app's refresh loop reads.
    `ok` says whether Windows accepted the icon; without it the window's X closes the app as before.
    """
    MESSAGE = 0x8001  # WM_APP + 1: what Windows posts for a click on the icon

    def __init__(self, icon, tip):
        self.icon_path, self.tip = str(icon), tip
        self.events, self.ok, self.hwnd = [], False, None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        self.ready.wait(5)

    def data(self):
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd, data.uID = self.hwnd, 1
        data.uFlags = 0x1 | 0x2 | 0x4  # NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = self.MESSAGE
        data.hIcon = self.icon
        data.szTip = self.tip[:127]
        return data

    def add(self):
        self.ok = bool(shell32.Shell_NotifyIconW(0, ctypes.byref(self.data())))  # NIM_ADD
        return self.ok

    def menu(self, hwnd):
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, 0, 1, "Open RawFrame")
        user32.AppendMenuW(menu, 0x800, 0, None)  # MF_SEPARATOR
        user32.AppendMenuW(menu, 0, 2, "Quit RawFrame (stops the engine)")
        point = POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(hwnd)  # or the menu stays open when the user clicks elsewhere
        choice = user32.TrackPopupMenu(menu, 0x0100 | 0x0080 | 0x0002, point.x, point.y, 0, hwnd, None)
        user32.PostMessageW(hwnd, 0, 0, 0)
        user32.DestroyMenu(menu)
        if choice in (1, 2):
            self.events.append("open" if choice == 1 else "quit")

    def run(self):
        try:
            restart = user32.RegisterWindowMessageW("TaskbarCreated")  # Explorer came back: add the icon again

            def proc(hwnd, msg, wparam, lparam):
                try:
                    if msg == self.MESSAGE:
                        click = lparam & 0xFFFF
                        if click in (0x0202, 0x0203):  # left button up / double click
                            self.events.append("open")
                        elif click == 0x0205:  # right button up
                            self.menu(hwnd)
                        return 0
                    if msg == restart:
                        self.add()
                        return 0
                    if msg == 0x0010:  # WM_CLOSE
                        user32.DestroyWindow(hwnd)
                        return 0
                    if msg == 0x0002:  # WM_DESTROY
                        user32.PostQuitMessage(0)
                        return 0
                except Exception:
                    service.log.exception("tray icon")
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self.proc = WNDPROC(proc)  # must stay referenced
            instance = kernel32.GetModuleHandleW(None)
            name = f"RawFrameTray{os.getpid()}"
            wc = WNDCLASSW()
            wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self.proc, instance, name
            user32.RegisterClassW(ctypes.byref(wc))
            self.hwnd = user32.CreateWindowExW(0, name, "RawFrame tray", 0, 0, 0, 0, 0, None, None, instance, None)
            size = user32.GetSystemMetrics(49)  # SM_CXSMICON
            self.icon = user32.LoadImageW(None, self.icon_path, 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
            if self.hwnd and self.icon:
                self.add()
        except Exception:
            service.log.exception("tray icon could not be made")
        finally:
            self.ready.set()
        if not self.hwnd:
            return
        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def remove(self):
        if self.hwnd:
            shell32.Shell_NotifyIconW(2, ctypes.byref(self.data()))  # NIM_DELETE
            user32.PostMessageW(self.hwnd, 0x0010, 0, 0)
            self.ok = False


def chrome_path():
    """Where Chrome is installed (the extension lives there), or None."""
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            return winreg.QueryValue(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")
        except OSError:
            pass
    return None


def show_running_app():
    """Bring the window of an already-running copy to the front (out of the tray if it is there);
    False when the engine on the port has no window."""
    try:
        conn = http.client.HTTPConnection(service.HOST, service.PORT, timeout=3)
        conn.request("POST", "/show", headers={"Content-Length": "0"})
        if json.loads(conn.getresponse().read()).get("window"):
            return True
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        pass
    hwnd = user32.FindWindowW("TkTopLevel", TITLE)  # a copy from before /show existed
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    return True


def stop_windowless_server():
    """End a render server that runs without this window (console or another tool) and free the port."""
    found = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"(Get-NetTCPConnection -LocalPort {service.PORT} -State Listen).OwningProcess"],
        capture_output=True, text=True, creationflags=service.NO_WINDOW)
    for pid in set(found.stdout.split()):
        subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True, creationflags=service.NO_WINDOW)
    deadline = time.monotonic() + 5
    while service.port_owner() and time.monotonic() < deadline:
        time.sleep(0.2)


def accept_drops(root, inbox):
    """Let Explorer drop files anywhere on the window; their paths are appended to inbox.

    Returns the hook, which must stay referenced. The hook runs inside the window's message
    dispatch and must not call tkinter there (that corrupts tkinter's thread state and kills
    the process), so it only fills the list; the window's refresh loop picks the paths up.
    """
    hwnd = user32.GetParent(root.winfo_id())  # the top-level frame; drops on child widgets reach it too
    old = None

    def proc(h, msg, wparam, lparam):
        if msg == 0x0233:  # WM_DROPFILES
            try:
                for i in range(shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)):
                    buf = ctypes.create_unicode_buffer(shell32.DragQueryFileW(wparam, i, None, 0) + 1)
                    shell32.DragQueryFileW(wparam, i, buf, len(buf))
                    inbox.append(buf.value)
                shell32.DragFinish(wparam)
            except Exception:
                service.log.exception("drop failed")
            return 0
        return user32.CallWindowProcW(old, h, msg, wparam, lparam)

    hook = WNDPROC(proc)
    old = user32.SetWindowLongPtrW(hwnd, -4, hook)  # GWLP_WNDPROC
    shell32.DragAcceptFiles(hwnd, True)
    return hook


def rounded(canvas, x0, y0, x1, y1, r, **kw):
    """A rectangle with rounded corners, as one smoothed polygon."""
    return canvas.create_polygon((x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1,
                                  x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0), smooth=True, **kw)


class Key(tk.Canvas):
    """A console key: a bevelled cap with a label, and a lamp bar when the key is one of a set of choices."""

    def __init__(self, parent, px, label, command, caption="", lamp=True, cap=False, big=False, bg=BG):
        super().__init__(parent, width=px(40), height=px(56 if big else 36 if lamp else 34), bg=bg, highlightthickness=1,
                         highlightbackground=bg, highlightcolor=ACCENT, takefocus=1, cursor="hand2")
        self.px, self.label, self.caption, self.command = px, label, caption, command
        self.lamp, self.cap, self.big, self.lit, self.hot = lamp, cap, big, False, False
        self.bind("<Configure>", lambda e: self.paint())
        for event in ("<Button-1>", "<space>", "<Return>"):
            self.bind(event, self.press)
        self.bind("<Enter>", lambda e: self.warm(True))
        self.bind("<Leave>", lambda e: self.warm(False))

    def press(self, _event=None):
        self.focus_set()
        self.command()

    def warm(self, hot):
        self.hot = hot
        self.paint()

    def light(self, lit):
        self.lit = lit
        self.paint()

    def set_label(self, label, cap=None):
        self.label = label
        if cap is not None:
            self.cap = cap
        self.paint()

    def paint(self):
        px, w, h = self.px, self.winfo_width(), self.winfo_height()
        if w < 8:
            return  # not laid out yet
        self.delete("all")
        down, e = (px(1) if self.lit else 0), 2  # a lit key sits pressed; e leaves room for the focus ring
        rounded(self, e, e, w - e, h - e, px(6), fill=EDGE)
        if self.cap:
            face, shine, ink = (ACCENT_HI if self.hot else ACCENT), "#f3ffb8", "#10120a"
        elif self.lit:
            face, shine, ink = KEY_DOWN, EDGE, TEXT
        else:
            face, shine, ink = (KEY_HOT if self.hot else KEY), BEVEL, TEXT
        rounded(self, e + 1, e + 1 + down, w - e - 1, h - e - px(3) + down, px(5), fill=face)
        self.create_line(e + px(6), e + 2 + down, w - e - px(6), e + 2 + down, fill=shine)
        if self.lamp:
            cx, y = w // 2, e + px(6) + down
            if self.lit:
                self.create_rectangle(cx - px(10), y - 1, cx + px(10), y + px(3) + 1, fill=LAMP_GLOW, width=0)
            self.create_rectangle(cx - px(9), y, cx + px(9), y + px(3), fill=ACCENT if self.lit else WELL, width=0)
        mid = (h + (px(8) if self.lamp else 0)) // 2 - px(1) + down
        if self.big:
            self.create_text(w // 2, mid - px(6), text=self.label, font=(LEGEND, 15, "bold"), fill=ink)
            self.create_text(w // 2, mid + px(12), text=self.caption, font=(LEGEND, 8), fill=SUB)
        else:
            self.create_text(w // 2, mid, text=self.label, font=(LEGEND, 9, "bold"), fill=ink)


class Knob(tk.Canvas):
    """A rotary control for a whole number, one tick per value. Drag, the wheel or the arrow keys turn it."""

    def __init__(self, parent, px, var, low, high, bg=BG):
        self.size = px(64)
        super().__init__(parent, width=self.size, height=self.size, bg=bg, highlightthickness=1, highlightbackground=bg,
                         highlightcolor=ACCENT, takefocus=1, cursor="hand2")
        self.px, self.var, self.low, self.high = px, var, low, high
        var.trace_add("write", lambda *_: self.paint())
        for event in ("<Button-1>", "<B1-Motion>"):
            self.bind(event, self.drag)
        self.bind("<MouseWheel>", lambda e: self.step(1 if e.delta > 0 else -1))
        for key, by in (("<Left>", -1), ("<Down>", -1), ("<Right>", 1), ("<Up>", 1)):
            self.bind(key, lambda e, by=by: self.step(by))
        self.paint()

    def point(self, value, radius):
        angle = math.radians(-135 + 270 * (value - self.low) / max(1, self.high - self.low))  # 0 is straight up
        return self.size / 2 + radius * math.sin(angle), self.size / 2 - radius * math.cos(angle)

    def turn(self, value):
        value = max(self.low, min(self.high, value))
        try:
            changed = value != self.var.get()
        except tk.TclError:
            changed = True
        if changed:
            self.var.set(value)

    def drag(self, event):
        self.focus_set()
        c = self.size / 2
        angle = max(-135.0, min(135.0, math.degrees(math.atan2(event.x - c, c - event.y))))
        self.turn(round(self.low + (angle + 135) / 270 * (self.high - self.low)))

    def step(self, by):
        try:
            self.turn(self.var.get() + by)
        except tk.TclError:
            pass
        return "break"  # the wheel turns the knob, not the queue

    def paint(self):
        try:
            value = self.var.get()
        except tk.TclError:
            return
        px, c = self.px, self.size / 2
        self.delete("all")
        for tick in range(self.low, self.high + 1):
            (x0, y0), (x1, y1) = self.point(tick, c - 2), self.point(tick, c - px(7))
            self.create_line(x0, y0, x1, y1, fill=ACCENT if tick == value else TICK, width=px(2) if tick == value else 1)
        r = c - px(10)
        self.create_oval(c - r, c - r + px(3), c + r, c + r + px(3), fill=EDGE, outline=EDGE)
        self.create_oval(c - r, c - r, c + r, c + r, fill=KEY, outline=EDGE)
        self.create_arc(c - r + 2, c - r + 2, c + r - 2, c + r - 2, start=35, extent=110, style="arc", outline=BEVEL)
        (x0, y0), (x1, y1) = self.point(value, r - px(4)), self.point(value, r - px(15))
        self.create_line(x0, y0, x1, y1, fill=ACCENT, width=px(3), capstyle="round")


class App:
    def __init__(self, root, server):
        self.root, self.server = root, server
        self.px = px = lambda n: round(n * root.winfo_fpixels("1i") / 96)  # layout pixels follow the display scale
        self.width = px(376)  # the queue column, inside the bay
        self.cards = {}  # job id -> widgets of its row in the queue
        self.staged = []  # clips added in this window, waiting for the user to press Run
        self.cleared = set()
        self.dropped = []  # paths dropped on the window, filled by the drop hook
        self.tray = None  # set by main(); without it the X closes the app
        self.syncing = False  # True while options are being copied in from the engine
        self.closing = False
        root.configure(bg=BG, padx=px(16), pady=px(14))
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)

        body = tk.Frame(root, bg=BG)
        body.pack()
        left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="n")
        tk.Frame(left, bg=BG, width=px(236), height=1).pack()  # holds the column's width
        bay = tk.Frame(body, bg=WELL, padx=px(10), pady=px(10), highlightthickness=1, highlightbackground=EDGE)
        bay.grid(row=0, column=1, sticky="n", padx=(px(14), 0))

        head = tk.Frame(left, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="R A W F R A M E", font=(LEGEND, 12, "bold"), fg=TEXT, bg=BG).pack(side="left")
        backend_tag = "TRT" if service.active_backend() == "trt" else "VK"
        tk.Label(head, text=f"{service.GPU_NAME} · {backend_tag}", font=(MONO, 8), fg=ACCENT, bg=BG).pack(side="right")
        lamp = tk.Canvas(head, width=px(10), height=px(10), bg=BG, highlightthickness=0)
        lamp.create_oval(1, 1, px(10) - 2, px(10) - 2, fill=ACCENT, outline=LAMP_GLOW)
        lamp.pack(side="right", padx=(0, px(5)))

        # Only the rife-v4 family can render to an exact frame count, which the chain needs.
        models = service.list_models()
        detected_encoders = service.detect_encoders()
        # The options live in the engine (settings.json): the extension's popup reads and changes the
        # same ones, so this window shows them and follows them (see pull_options).
        saved, self.options_at = service.current_options()
        self.fps = self.segmented(left, "Target", [("120", "120", "fps"), ("60", "60", "fps"), ("patch", "Patch", "only")],
                                  saved["fps"], big=True)
        # One-click presets tuned for clean gameplay uploads
        self.legend(left, "Preset")
        preset_row = tk.Frame(left, bg=BG)
        preset_row.pack(fill="x")
        for idx, (pkey, plabel) in enumerate((("clean", "Clean"), ("tiktok", "TikTok"), ("4k", "4K AI"), ("patch", "Patch"))):
            preset_row.columnconfigure(idx, weight=1, uniform="preset")
            Key(preset_row, px, plabel, lambda k=pkey: self.apply_preset(k)).grid(
                row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else px(5), 0))
        self.legend(left, "Quality")
        quality = tk.Frame(left, bg=BG)
        quality.pack(fill="x")
        self.cq = tk.IntVar(value=saved["cq"])
        Knob(quality, px, self.cq, service.MIN_CQ, service.MAX_CQ).pack(side="left")
        lcd = tk.Frame(quality, bg=WELL, padx=px(10), pady=px(6), highlightthickness=1, highlightbackground=EDGE)
        lcd.pack(side="left", fill="x", expand=True, padx=(px(12), 0))
        readout = tk.Label(lcd, font=(MONO, 15), fg=ACCENT, bg=WELL, anchor="w")
        readout.pack(fill="x")
        tk.Label(lcd, text="lower is better", font=(MONO, 8), fg=LCD_DIM, bg=WELL, anchor="w").pack(fill="x")
        show_cq = lambda *_: readout.configure(text=f"CQ {self.cq.get()}")
        self.cq.trace_add("write", show_cq)
        show_cq()
        model_labels = [(m, "v4.25L" if m == "rife-v4.25-lite" else m.removeprefix("rife-"), "") for m in models]
        self.model = self.segmented(left, "RIFE model", model_labels, saved["model"])
        enc_choices = [(key, ENCODERS.get(key, key), "") for key in detected_encoders]
        enc_init = saved["encoder"] if saved["encoder"] in detected_encoders else detected_encoders[0]
        self.encoder = self.segmented(left, "Encoder", enc_choices, enc_init)
        self.enhance = self.segmented(left, "Clarity + Deband", [("0", "Off", ""), ("1", "On", "")],
                                      str(int(saved.get("enhance", 0))))
        fx_row = tk.Frame(left, bg=BG)
        fx_row.pack(fill="x")
        fx_row.columnconfigure((0, 1), weight=1, uniform="fx")
        fx_l = tk.Frame(fx_row, bg=BG)
        fx_l.grid(row=0, column=0, sticky="ew", padx=(0, px(5)))
        fx_r = tk.Frame(fx_row, bg=BG)
        fx_r.grid(row=0, column=1, sticky="ew", padx=(px(5), 0))
        self.upscale = self.segmented(fx_l, "AI Upscale", [("0", "Off", ""), ("2", "2x", "")],
                                      str(int(saved.get("upscale", 0))))
        self.look = self.segmented(fx_r, "TikTok Look", [("none", "Off", ""), ("tiktok", "Pro", "")],
                                   str(saved.get("look", "none")))
        for var in (self.fps, self.model, self.encoder, self.cq, self.enhance, self.upscale, self.look):
            var.trace_add("write", self.options_changed)

        drop = tk.Canvas(bay, width=self.width, height=px(62), bg=WELL, highlightthickness=0, cursor="hand2")
        drop.pack()
        drop.create_rectangle(1, 1, self.width - 2, px(62) - 2, outline=SLOT, dash=(4, 3))
        drop.create_text(self.width // 2, px(23), text="Drop videos here", font=(LEGEND, 12, "bold"), fill=TEXT)
        drop.create_text(self.width // 2, px(43), text="or click to choose mp4, mov, mkv, webm", font=(FONT, 8), fill=SUB)
        drop.bind("<Button-1>", lambda e: self.choose())

        self.list = tk.Canvas(bay, width=self.width, height=px(360), bg=WELL, highlightthickness=0)
        self.list.pack(pady=px(8))
        self.rows = tk.Frame(self.list, bg=WELL)
        self.list.create_window(0, 0, window=self.rows, anchor="nw", width=self.width)
        self.rows.bind("<Configure>", lambda e: self.list.configure(scrollregion=(0, 0, self.width, e.height)))
        root.bind_all("<MouseWheel>", self.scroll)
        self.empty = tk.Label(self.rows, text="No videos yet. Drop some above, adjust your options, then press Run.",
                              font=(FONT, 9), fg=SUB, bg=WELL, pady=px(24), wraplength=self.width - px(24))
        self.empty.pack(fill="x")

        self.run_key = Key(bay, px, "Run", self.run_staged, lamp=False, cap=False, bg=WELL)
        self.run_key.pack(fill="x", pady=(0, px(6)))
        Key(bay, px, "Open TikTok upload page", self.open_tiktok, lamp=False, cap=True, bg=WELL).pack(fill="x")
        foot = tk.Frame(bay, bg=WELL)
        foot.pack(fill="x", pady=(px(6), 0))
        foot.columnconfigure((0, 1), weight=1, uniform="foot")
        Key(foot, px, "Open output folder", self.open_folder, lamp=False, bg=WELL).grid(row=0, column=0, sticky="ew")
        Key(foot, px, "Clear finished", self.clear, lamp=False, bg=WELL).grid(row=0, column=1, sticky="ew", padx=(px(6), 0))

        tk.Label(root, text=f"Engine on {service.HOST}:{service.PORT}. Saved to {service.OUTPUT_DIR} with the RawFrame patch "
                            "applied and checked. Everything runs on this PC. Closing this window keeps the engine running "
                            "in the notification area; right-click its icon to quit.", font=(FONT, 8), fg=SUB, bg=BG,
                 anchor="w", justify="left", wraplength=px(236) + px(14) + self.width + px(20)
                 ).pack(fill="x", pady=(px(10), 0))
        self.update_info = None
        self.update_lbl = tk.Label(root, text="", font=(MONO, 8, "bold"), fg=ACCENT, bg=BG, cursor="hand2", anchor="w")
        self.update_lbl.bind("<Button-1>", lambda e: self.open_update())
        updater.check_async(service.VERSION, lambda info: setattr(self, "update_info", info))
        self.refresh()

    def open_update(self):
        if self.update_info and self.update_info.get("url"):
            import webbrowser
            webbrowser.open(self.update_info["url"])

    def apply_preset(self, key):
        preset = service.PRESETS.get(key)
        if not preset:
            return
        self.syncing = True
        try:
            for var, field in ((self.fps, "fps"), (self.model, "model"), (self.encoder, "encoder"), (self.cq, "cq")):
                if field in preset:
                    var.set(preset[field])
            if "enhance" in preset:
                self.enhance.set(str(int(preset["enhance"])))
            if "upscale" in preset:
                self.upscale.set(str(int(preset["upscale"])))
            if "look" in preset:
                self.look.set(str(preset["look"]))
        finally:
            self.syncing = False
        self.options_changed()

    def options_changed(self, *_):
        """An option was changed in this window: it becomes the shared one (and is saved)."""
        if self.syncing:
            return
        try:
            chosen = {
                "fps": self.fps.get(), "model": self.model.get(), "encoder": self.encoder.get(),
                "cq": self.cq.get(), "enhance": int(self.enhance.get()),
                "upscale": int(self.upscale.get()), "look": self.look.get(),
            }
        except (tk.TclError, ValueError):
            return
        _, self.options_at = service.set_options(chosen)
        self.update_staged_summary()

    def pull_options(self):
        """The extension's popup changed an option: show it here."""
        current, at = service.current_options()
        if at == self.options_at:
            return
        self.syncing = True
        try:
            for var, key in ((self.fps, "fps"), (self.model, "model"), (self.encoder, "encoder"), (self.cq, "cq")):
                if var.get() != current[key]:
                    var.set(current[key])
            enh = str(int(current.get("enhance", 0)))
            if self.enhance.get() != enh:
                self.enhance.set(enh)
            up = str(int(current.get("upscale", 0)))
            if self.upscale.get() != up:
                self.upscale.set(up)
            lk = str(current.get("look", "none"))
            if self.look.get() != lk:
                self.look.set(lk)
        finally:
            self.syncing = False
        self.options_at = at
        self.update_staged_summary()

    def legend(self, parent, text):
        """The small engraved caption over a group of controls."""
        tk.Label(parent, text=text, font=(LEGEND, 8), fg=SUB, bg=BG, anchor="w").pack(fill="x", pady=(self.px(12), self.px(5)))

    def segmented(self, parent, caption, options, value, big=False):
        """A legend over a row of keys, one of them lit; returns the variable holding the choice."""
        px, var = self.px, tk.StringVar(value=value)
        self.legend(parent, caption)
        line = tk.Frame(parent, bg=BG)
        line.pack(fill="x")
        keys = {}
        for index, (key, label, small) in enumerate(options):
            line.columnconfigure(index, weight=1, uniform="key")
            keys[key] = Key(line, px, label, lambda key=key: var.set(key), caption=small, big=big)
            keys[key].grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else px(6), 0))

        def paint(*_):
            for key, widget in keys.items():
                widget.light(key == var.get())

        var.trace_add("write", paint)
        paint()
        return var

    # -- adding videos ------------------------------------------------------
    def choose(self):
        self.add(filedialog.askopenfilenames(
            parent=self.root, title="Choose videos",
            filetypes=[("Videos", "*.mp4 *.mov *.mkv *.webm *.m4v"), ("All files", "*.*")]))

    def staged_summary(self):
        """Short description of the currently selected options shown on staged (not-yet-run) clips."""
        fps = self.fps.get()
        if fps == "patch":
            return "Patch only  ·  press Run to start"
        enc = ENCODERS.get(self.encoder.get(), self.encoder.get())
        model = self.model.get().removeprefix("rife-")
        enh = "  ·  +Clarity" if self.enhance.get() == "1" else ""
        up = "  ·  2×AI" if self.upscale.get() == "2" else ""
        lk = "  ·  TikTok" if self.look.get() == "tiktok" else ""
        return f"{fps} fps  ·  {model}  ·  {enc}  ·  CQ {self.cq.get()}{enh}{up}{lk}  ·  press Run"

    def update_staged_summary(self):
        if not self.staged:
            return
        text = self.staged_summary()
        for item in self.staged:
            item["detail"].configure(text=text)

    def update_run_key(self):
        count = len(self.staged)
        if count:
            self.run_key.set_label(f"Run ({count} clip{'s' if count != 1 else ''})", cap=True)
        else:
            self.run_key.set_label("Run", cap=False)

    def add(self, paths):
        """Stage clips so the user can adjust options before pressing Run."""
        existing = {item["path"] for item in self.staged}
        for path in map(Path, paths):
            if path.is_file() and path not in existing:
                existing.add(path)
                self.empty.pack_forget()
                self.staged.append(self.staged_card(path))
        self.update_run_key()

    def staged_card(self, path):
        px, inner = self.px, self.width - self.px(22)
        frame = tk.Frame(self.rows, bg=CARD, padx=px(10), pady=px(8), highlightthickness=1, highlightbackground=SLOT)
        others = [w for w in self.rows.winfo_children() if w is not frame and w.winfo_manager()]
        frame.pack(fill="x", pady=(0, px(8)), **({"before": others[0]} if others else {}))
        top = tk.Frame(frame, bg=CARD)
        top.pack(fill="x")
        name = path.name or "video"
        tk.Label(top, text=name if len(name) <= 26 else name[:23] + "...", font=(FONT, 9, "bold"), fg=TEXT,
                 bg=CARD, anchor="w").pack(side="left")
        tk.Label(top, text="READY", font=(MONO, 8, "bold"), fg=ACCENT, bg=CARD, anchor="e").pack(side="right")
        low = tk.Frame(frame, bg=CARD)
        low.pack(fill="x", pady=(px(5), 0))
        item = {"path": path, "frame": frame, "detail": None}
        tk.Button(low, text="Remove", command=lambda: self.unstage(item), font=(FONT, 8, "underline"), relief="flat",
                  bd=0, cursor="hand2", padx=0, pady=0, fg=TEXT, bg=CARD, activebackground=CARD,
                  activeforeground=RED).pack(side="right", anchor="n", padx=(px(8), 0))
        tk.Button(low, text="Preview", command=lambda: self.preview_clip(path), font=(FONT, 8, "underline"), relief="flat",
                  bd=0, cursor="hand2", padx=0, pady=0, fg=ACCENT, bg=CARD, activebackground=CARD,
                  activeforeground=ACCENT_HI).pack(side="right", anchor="n", padx=(px(8), 0))
        detail = tk.Label(low, text=self.staged_summary(), font=(FONT, 8), fg=SUB, bg=CARD, anchor="w",
                          justify="left", wraplength=inner - px(108))
        detail.pack(side="left", fill="x")
        item["detail"] = detail
        return item

    def preview_clip(self, path):
        preview.open_preview(
            self.root, path,
            enhance=(self.enhance.get() == "1"),
            upscale=(self.upscale.get() == "2"),
            look=self.look.get(),
            style_fn=style_titlebar,
        )

    def unstage(self, item):
        if item in self.staged:
            self.staged.remove(item)
            item["frame"].destroy()
            self.update_run_key()
            if not self.cards and not self.staged:
                self.empty.pack(fill="x")

    def run_staged(self):
        """Start enhancing every staged clip with the options currently selected in the window."""
        if not self.staged:
            return
        queued, self.staged[:] = list(self.staged), []
        for item in queued:
            item["frame"].destroy()
        self.update_run_key()
        for item in queued:
            self.submit(item["path"])

    def submit(self, src):
        """Queue one file from this PC on the same render worker the extension's videos use."""
        # the handler-names choice has no control in this window: it is taken as the popup left it
        service.submit(src, src.name, {"fps": self.fps.get(), "model": self.model.get(),
                                       "encoder": self.encoder.get(), "cq": self.cq.get(),
                                       "coremedia": service.current_options()[0].get("coremedia", 0),
                                       "enhance": int(self.enhance.get()),
                                       "upscale": int(self.upscale.get()),
                                       "look": self.look.get()})

    def cancel(self, job):
        """Stop one video: a waiting one is dropped, a rendering one has its current step killed."""
        service.cancel_job(job)

    def retry(self, job):
        """Run a failed or cancelled video again; its old row gives way to the new one."""
        if service.retry_job(job) and job.id in self.cards:
            self.cards.pop(job.id)["frame"].destroy()
            self.cleared.add(job.id)

    # -- queue display ------------------------------------------------------
    def card(self, job):
        px, inner = self.px, self.width - self.px(22)
        frame = tk.Frame(self.rows, bg=CARD, padx=px(10), pady=px(8), highlightthickness=1, highlightbackground=CARD_EDGE)
        others = [w for w in self.rows.winfo_children() if w is not frame and w.winfo_manager()]
        frame.pack(fill="x", pady=(0, px(8)), **({"before": others[0]} if others else {}))  # newest on top
        top = tk.Frame(frame, bg=CARD)
        top.pack(fill="x")
        name = job.name or "video"
        tk.Label(top, text=name if len(name) <= 26 else name[:23] + "...", font=(FONT, 9, "bold"), fg=TEXT,
                 bg=CARD, anchor="w").pack(side="left")
        if job.source == "extension":
            tk.Label(top, text="EXTENSION", font=(MONO, 7), fg=SUB, bg=CARD).pack(side="left", padx=(px(8), 0), pady=(px(2), 0))
        state = tk.Label(top, font=(MONO, 8, "bold"), bg=CARD, anchor="e")
        state.pack(side="right")
        # the meter: a row of lamps, lit up to the job's progress
        bar = tk.Canvas(frame, width=inner, height=px(8), bg=CARD, highlightthickness=0)
        bar.pack(pady=(px(6), px(5)))
        ticks = [bar.create_rectangle(x, 0, x + px(6), px(8), width=0, fill=SEG_OFF) for x in range(0, inner, px(8))]
        low = tk.Frame(frame, bg=CARD)
        low.pack(fill="x")
        button = tk.Button(low, text="Cancel", command=lambda: self.cancel(job), font=(FONT, 8, "underline"), relief="flat",
                           bd=0, cursor="hand2", padx=0, pady=0, fg=TEXT, bg=CARD, activebackground=CARD,
                           activeforeground=RED)
        button.pack(side="right", anchor="n", padx=(px(8), 0))
        detail = tk.Label(low, font=(FONT, 8), fg=SUB, bg=CARD, anchor="w", justify="left", wraplength=inner - px(52))
        detail.pack(side="left", fill="x")
        return {"frame": frame, "button": button, "state": state, "bar": bar, "ticks": ticks, "detail": detail,
                "inner": inner, "shown": None, "finished": False}

    @staticmethod
    def clock(seconds):
        return f"{seconds // 60}:{seconds % 60:02d}"

    def refresh(self):
        if self.closing:
            return
        if self.dropped:
            paths, self.dropped[:] = list(self.dropped), []
            self.add(paths)
        self.pull_options()
        if self.update_info and not self.update_lbl.winfo_manager():
            self.update_lbl.configure(text=f"Update available: v{self.update_info['version']}  (click to download)")
            self.update_lbl.pack(fill="x", pady=(self.px(6), 0))
        if service.SHOW.is_set():  # a second start of the app, or the extension, asked for the window
            service.SHOW.clear()
            self.show()
        while self.tray and self.tray.events:
            event = self.tray.events.pop(0)
            if event == "open":
                self.show()
            elif event == "quit":
                self.show()
                self.quit()
        if self.closing:
            return  # the window may already be gone
        for job in service.snapshot():
            if job.id in self.cleared:
                continue
            if job.id not in self.cards:
                self.empty.pack_forget()
                self.cards[job.id] = self.card(job)
            card = self.cards[job.id]
            if job.stage == "done":
                r = job.result or {}
                if r.get("backend") and r.get("elapsed_s") is not None:
                    tag = "TRT" if r["backend"] == "trt" else "VK" if r["backend"] == "vulkan" else "ENC"
                    mb = (r.get("size") or 0) / (1024 * 1024)
                    stats = f"{tag} · {r['elapsed_s']:.1f}s · {r.get('render_fps', 0)} fps · {mb:.1f} MB"
                    shown = ("Done", GREEN, 100, f"{stats}\nSaved: {job.detail}", "")
                else:
                    shown = ("Done", GREEN, 100, f"Saved: {job.detail}", "")
            elif job.stage == "error":
                again = bool(job.spec) and Path(job.spec["src"]).is_file()
                shown = ("Failed", RED, 100, job.detail, "Retry" if again else "")
            else:
                left, position = job.eta(), service.queue_position(job.id)[0]
                percent = "" if job.percent is None else f"  {job.percent}%"
                waiting = f"  ·  {position} ahead" if job.stage == "queued" and position else ""
                timing = f"  ·  about {self.clock(left)} left" if left is not None else ""
                shown = (STAGES.get(job.stage, job.stage) + percent, ACCENT, job.overall(),
                         (job.detail or "") + waiting + timing, "Cancel")
            if shown != card["shown"]:
                card["shown"], card["finished"] = shown, job.stage in ("done", "error")
                card["state"].configure(text=shown[0], fg=shown[1])
                if not shown[4]:
                    card["button"].pack_forget()
                elif shown[4] == "Retry":
                    card["button"].configure(text="Retry", command=lambda job=job: self.retry(job), activeforeground=ACCENT)
                lit = round(len(card["ticks"]) * shown[2] / 100)
                for index, tick in enumerate(card["ticks"]):
                    card["bar"].itemconfigure(tick, fill=shown[1] if index < lit else SEG_OFF)
                card["detail"].configure(text=shown[3])
        self.root.after(300, self.refresh)

    def scroll(self, event):
        if self.rows.winfo_height() > self.list.winfo_height():
            self.list.yview_scroll(-event.delta // 120, "units")

    def clear(self):
        for job_id in [k for k, card in self.cards.items() if card["finished"]]:
            self.cards.pop(job_id)["frame"].destroy()
            self.cleared.add(job_id)
        if not self.cards and not self.staged:
            self.empty.pack(fill="x")
        self.list.yview_moveto(0)

    # -- buttons ------------------------------------------------------------
    def open_folder(self):
        service.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(service.OUTPUT_DIR)

    def open_tiktok(self):
        chrome = chrome_path()
        if chrome:
            subprocess.Popen([chrome, TIKTOK])
        else:
            messagebox.showerror(TITLE, "Google Chrome was not found. The RawFrame extension runs in Chrome.")

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def close(self):
        """The window's X: the engine keeps running in the notification area (Quit is in the icon's
        menu). Without a tray icon the X quits, as it always did."""
        if self.tray and self.tray.ok:
            self.root.withdraw()
        else:
            self.quit()

    def quit(self):
        if service.pending() and not messagebox.askokcancel(
                TITLE, "Videos are still being enhanced. Stop them and quit?", parent=self.root):
            return
        self.closing = True
        service.STOP.set()
        self.root.withdraw()
        if self.tray:
            self.tray.remove()
        self.finish(time.monotonic() + 10)

    def finish(self, deadline):
        """Leave once the render worker has let go of its temp folders (or after 10 s)."""
        if service.pending() and time.monotonic() < deadline:
            self.root.after(100, self.finish, deadline)
            return
        self.server.shutdown()
        self.server.server_close()
        service.drop_all_sources()
        service.log.info("RawFrame local render engine stopped")
        self.root.destroy()


def _colorref(hex_color):
    """'#rrggbb' -> Win32 COLORREF (0x00BBGGRR) for DwmSetWindowAttribute."""
    c = hex_color.lstrip("#")
    return int(c[4:6] + c[2:4] + c[0:2], 16)


def style_titlebar(root):
    """Apply seamless matte-dark title bar, muted text, and subtle lime border on Windows 11."""
    try:
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        dwm = ctypes.windll.dwmapi
        for attr, val in (
            (20, 1),                      # DWMWA_USE_IMMERSIVE_DARK_MODE
            (19, 1),                      # older Win10 dark mode fallback
            (35, _colorref(BG)),          # DWMWA_CAPTION_COLOR (#1b1b18 seamless body match)
            (36, _colorref(SUB)),         # DWMWA_TEXT_COLOR (#8f8c80 understated title)
            (34, _colorref(SLOT)),        # DWMWA_BORDER_COLOR (#5d6b1f subtle lime hairline)
        ):
            v = ctypes.c_int(val)
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), ctypes.c_int(attr), ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass


def main():
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    shell32.SetCurrentProcessExplicitAppUserModelID("RawFrame.App")  # own taskbar icon
    service.setup_logging()
    # Questions before the window exists use plain Windows message boxes: a tkinter dialog on the
    # still-hidden root makes Tk fix the window's size before its contents are built.
    if service.port_owner() == "self":
        if show_running_app():  # the app is already open: show it instead of complaining
            return 0
        if user32.MessageBoxW(None, "The RawFrame engine is already running without this window (started from a "
                                    "terminal or by another tool).\n\nStop it and open the app here?",
                              TITLE, 0x10024) != 6:  # MB_YESNO | MB_ICONQUESTION | MB_SETFOREGROUND; 6 = Yes
            return 0
        stop_windowless_server()
    missing = tools_setup.missing_tools(HERE)
    if missing:
        if not tools_setup.run_setup_dialog(missing, icon_path=ASSET_DIR / "rawframe.ico"):
            return 1
        service.refresh_tools()
    server, problem = service.open_server()
    if not server:
        service.log.error(problem)
        user32.MessageBoxW(None, problem[0].upper() + problem[1:] + ".", TITLE, 0x10010)  # MB_ICONERROR
        return 1
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = tk.Tk()
    root.withdraw()
    root.title(TITLE)
    root.iconbitmap(str(ASSET_DIR / "rawframe.ico"))
    root.report_callback_exception = lambda *exc: service.log.error("window error", exc_info=exc)
    app = App(root, server)
    service.HAS_WINDOW = True
    root.update_idletasks()
    style_titlebar(root)
    root.deiconify()
    root.update()
    style_titlebar(root)
    app.tray = Tray(ASSET_DIR / "rawframe.ico", "RawFrame - local engine running")
    service.log.info("tray icon %s", "added" if app.tray.ok else "NOT added: closing the window will quit")
    app.drop_hook = accept_drops(root, app.dropped)
    # videos dropped on the app's shortcut (or passed on the command line) are queued like dropped ones
    app.dropped.extend(arg for arg in sys.argv[1:] if Path(arg).is_file())
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
