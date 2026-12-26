"""progress_widget.py - DSH-style task bar for live-task-progress.

One slim light card per running task, docked right above the Claude app's
input box (or a floating 560px card when no app window is found):

  下载 model.bin  ▬▬▬▬▬░░░░░░░░  30% · 120 MB/400 MB · 8 MB/s · ETA 0:35   查看 暂停 停止

Buttons (clickable):
  查看          expand/collapse a live log panel (last lines of the task log)
  暂停 / 继续   downloads only: pause (kill + mark paused) / resume from .part
  停止          terminate the task
Paused rows look like:  已暂停 · 62% · 248 MB/400 MB                查看 继续 停止

Appears only while a task runs, flashes the result ~8s after finish, hides
when idle. Follows the Claude window when moved/resized. Right-click closes.

`python progress_widget.py --ensure` starts it detached (no-op if running).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tp_common as C

# ---- themes ---------------------------------------------------------
PALETTES = {
    # dark theme (matches the dark Claude desktop UI)
    "dark": {
        "BG": "#292b30", "BORDER": "#3d4048", "TXT": "#e8eaed",
        "SUB": "#9aa0a6", "BTN": "#c4c9d2", "BTN_HOVER": "#ffffff",
        "PILL_TRACK": "#3d414a", "PILL_FILL": "#4c8dff",
        "PILL_PAUSED": "#606a7d", "DONE": "#3fbf7f", "FAIL": "#ef6b6b",
        "WARN": "#e0a83c", "LOGTXT": "#9aa0a6",
    },
    # light theme (matches a light Claude desktop UI; DSH-like)
    "light": {
        "BG": "#f6f7f9", "BORDER": "#d5d9df", "TXT": "#1f2430",
        "SUB": "#6b7280", "BTN": "#374151", "BTN_HOVER": "#000000",
        "PILL_TRACK": "#dfe3ea", "PILL_FILL": "#2f6bff",
        "PILL_PAUSED": "#a9b6cf", "DONE": "#16a34a", "FAIL": "#dc2626",
        "WARN": "#d97706", "LOGTXT": "#4b5563",
    },
}
globals().update(PALETTES["dark"])


def _apply_theme(name: str) -> None:
    pal = PALETTES.get(name)
    if pal:
        globals().update(pal)


def _sample_theme(app):
    """Guess 'light'/'dark' from the Claude window's background brightness.

    Samples a grid inside the client area, **skipping points covered by other
    windows** (WindowFromPoint root != Claude hwnd) or off-screen, then takes
    the median luminance with hysteresis. Returns None when ambiguous so the
    current theme is kept (no flapping).
    """
    if sys.platform != "win32" or not app:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        gdi = ctypes.windll.gdi32
        hwnd, L, T, R, B, iconic = app
        if iconic:
            return None
        pt = wintypes.POINT(L, T)
        u.ClientToScreen(hwnd, ctypes.byref(pt))
        rc = wintypes.RECT()
        if not u.GetClientRect(hwnd, ctypes.byref(rc)):
            return None
        cw, ch = rc.right, rc.bottom
        if cw < 200 or ch < 200:
            return None
        sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        u.WindowFromPoint.argtypes = [wintypes.POINT]
        u.WindowFromPoint.restype = wintypes.HWND
        u.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
        u.GetAncestor.restype = wintypes.HWND
        GA_ROOT = 2
        dc = u.GetDC(0)
        if not dc:
            return None
        lums = []
        try:
            for i in range(7):
                for j in range(7):
                    x = pt.x + int(cw * (0.06 + 0.88 * i / 6.0))
                    y = pt.y + int(ch * (0.06 + 0.88 * j / 6.0))
                    if x < 0 or y < 0 or x >= sw or y >= sh:
                        continue
                    p = wintypes.POINT(x, y)
                    h = u.WindowFromPoint(p)
                    if not h:
                        continue
                    if u.GetAncestor(h, GA_ROOT) != hwnd:
                        continue  # covered by another window (or our own bar)
                    c = gdi.GetPixel(dc, x, y)
                    if c == 0xFFFFFFFF:
                        continue
                    r, g, b = c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF
                    lums.append(0.299 * r + 0.587 * g + 0.114 * b)
        finally:
            u.ReleaseDC(0, dc)
        if len(lums) < 8:
            return None
        lums.sort()
        med = lums[len(lums) // 2]
        if med >= 150:
            return "light"
        if med <= 90:
            return "dark"
        return None  # ambiguous -> keep current theme
    except Exception:
        return None

FLASH_WINDOW = 8.0
FREE_W = 560
ROW_H = 46
FIN_H = 40
PANEL_LINE_H = 17
PANEL_LINES = 10
MIN_W = 320

# dock offsets inside the Claude window in *logical* px (96-DPI baseline);
# scaled at runtime by the window's DPI. The sidebar/input column has a fixed
# width, so the bar uses fixed offsets rather than window-size fractions.
# A user drag in docked mode stores calibrated offsets in widget.dock.json.
DOCK_LEFT_LOGICAL = 342    # x = window.left + this
DOCK_RIGHT_LOGICAL = 354   # fallback bar right offset = window.right - this
DOCK_BOTTOM_LOGICAL = 97   # bar bottom = window.bottom - this (above input box)


def _pidfile() -> Path:
    return C.STATE_DIR / "widget.pid"


def _posfile() -> Path:
    return C.STATE_DIR / "widget.pos"


def _dockfile() -> Path:
    return C.STATE_DIR / "widget.dock.json"


def _log(msg: str) -> None:
    try:
        with open(C.STATE_DIR / "widget.log", "a", encoding="utf-8") as f:
            _n = time.time()
            f.write(time.strftime("%H:%M:%S", time.localtime(_n))
                    + ".%03d " % (int(_n * 1000) % 1000) + msg + "\n")
    except Exception:
        pass


def _alive_widget_pid():
    try:
        pid = int(_pidfile().read_text(encoding="utf-8").strip())
        return pid if C.pid_alive(pid) else None
    except Exception:
        return None


def ensure(quiet: bool = False) -> int:
    if _alive_widget_pid():
        if not quiet:
            print("widget already running")
        return 0
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, close_fds=True)
    if sys.platform == "win32":
        kw["creationflags"] = 0x00000008 | 0x00000200
    else:
        kw["start_new_session"] = True
    exe = sys.executable
    if sys.platform == "win32":
        cand = Path(exe).with_name("pythonw.exe")
        if cand.exists():
            exe = str(cand)
    subprocess.Popen([exe, str(Path(__file__).resolve())], **kw)
    if not quiet:
        print("widget started")
    return 0


NOTIFY_MIN_SECONDS = 10.0


def _notify(title: str, body: str) -> None:
    """Windows toast notification (best effort, non-blocking)."""
    if sys.platform != "win32":
        return
    try:
        t = title.replace("'", "''")
        b = body.replace("'", "''")
        ps = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
            "$tpl = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$n = $tpl.GetElementsByTagName('text'); "
            "$n.Item(0).AppendChild($tpl.CreateTextNode('%s')) | Out-Null; "
            "$n.Item(1).AppendChild($tpl.CreateTextNode('%s')) | Out-Null; "
            "$o = [Windows.UI.Notifications.ToastNotification]::new($tpl); "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($o);"
        ) % (t, b)
        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        subprocess.Popen(["powershell", "-NoProfile", "-Command", ps], **kw)
    except Exception:
        pass


def _find_claude_window():
    """Locate the Claude window; returns (hwnd, L, T, R, B, iconic) or None.

    Minimized windows are still returned (iconic=1, rect = restored position)
    so the widget can stay attached and simply hide while minimized.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        class _WP(ctypes.Structure):
            # ctypes.wintypes has no WINDOWPLACEMENT; define it ourselves
            _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT),
                        ("showCmd", wintypes.UINT),
                        ("ptMinPosition", wintypes.POINT),
                        ("ptMaxPosition", wintypes.POINT),
                        ("rcNormalPosition", wintypes.RECT)]

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lp):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                n = user32.GetWindowTextLengthW(hwnd)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if not buf.value.startswith("Claude"):
                    return True
                if user32.IsIconic(hwnd):
                    wp = _WP()
                    wp.length = ctypes.sizeof(_WP)
                    if user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
                        rc = wp.rcNormalPosition
                        if rc.right - rc.left > 300 and rc.bottom - rc.top > 200:
                            found.append((int(hwnd), rc.left, rc.top,
                                          rc.right, rc.bottom, 1))
                    return True
                r = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                w, h = r.right - r.left, r.bottom - r.top
                if w > 300 and h > 200:
                    found.append((int(hwnd), r.left, r.top, r.right, r.bottom, 0))
            except Exception:
                pass
            return True

        user32.EnumWindows(_cb, 0)
        if not found:
            return None
        # prefer visible (non-minimized) windows, then largest area
        found.sort(key=lambda x: (0 if x[5] else 1, (x[3] - x[1]) * (x[4] - x[2])),
                   reverse=True)
        return found[0]
    except Exception:
        return None


def _set_owner(child_hwnd: int, owner_hwnd: int) -> bool:
    """Make child an owned window of owner (0 to clear). Keeps it non-topmost."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        fn = user32.SetWindowLongPtrW
        fn.restype = ctypes.c_void_p
        fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        GWLP_HWNDPARENT = -8
        SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = (
            0x0001, 0x0002, 0x0004, 0x0010, 0x0020)
        fn(ctypes.c_void_p(child_hwnd), GWLP_HWNDPARENT,
           ctypes.c_void_p(owner_hwnd))
        user32.SetWindowPos(ctypes.c_void_p(child_hwnd), ctypes.c_void_p(0), 0, 0, 0, 0,
                            SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        return True
    except Exception:
        return False


def _install_move_hook(on_move):
    """Call on_move(hwnd) whenever a top-level window moves or resizes.

    Uses SetWinEventHook(EVENT_OBJECT_LOCATIONCHANGE) so docked-follow is
    event-driven (immediate) instead of waiting for the 400 ms tick.
    Returns (hook, callback) to keep alive, or None on failure.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        u = ctypes.windll.user32
        EVENT_OBJECT_LOCATIONCHANGE = 0x800B
        WINEVENT_OUTOFCONTEXT = 0x0000
        WINEVENT_SKIPOWNPROCESS = 0x0002
        PROC = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint,
                                  ctypes.c_void_p, ctypes.c_long, ctypes.c_long,
                                  ctypes.c_uint, ctypes.c_uint)

        @PROC
        def _cb(hook, event, hwnd, id_obj, id_child, thread, t):
            try:
                if hwnd and id_obj == 0 and id_child == 0:
                    on_move(int(hwnd))
            except Exception:
                pass

        u.SetWinEventHook.restype = ctypes.c_void_p
        u.SetWinEventHook.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                                      PROC, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
        hook = u.SetWinEventHook(EVENT_OBJECT_LOCATIONCHANGE,
                                  EVENT_OBJECT_LOCATIONCHANGE,
                                  0, _cb, 0, 0,
                                  WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS)
        if not hook:
            return None
        return (hook, _cb)
    except Exception:
        return None


def _grab_row_luma(x0: int, y: int, w: int):
    """Fast screen-strip capture (GDI BitBlt into a DIB): luminance bytes."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        gdi = ctypes.windll.gdi32

        class BMIH(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]

        class BMI(ctypes.Structure):
            _fields_ = [("bmiHeader", BMIH), ("bmiColors", wintypes.DWORD * 3)]

        u.GetDC.restype = ctypes.c_void_p
        u.GetDC.argtypes = [ctypes.c_void_p]
        u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi.CreateDIBSection.restype = ctypes.c_void_p
        gdi.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.POINTER(BMI),
                                         ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                                         ctypes.c_void_p, ctypes.c_uint]
        gdi.SelectObject.restype = ctypes.c_void_p
        gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                               ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        gdi.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi.DeleteDC.argtypes = [ctypes.c_void_p]

        screen = u.GetDC(0)
        if not screen:
            return None
        mem = gdi.CreateCompatibleDC(screen)
        if not mem:
            u.ReleaseDC(0, screen)
            return None
        bmi = BMI()
        bmi.bmiHeader.biSize = ctypes.sizeof(BMIH)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -1
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bits = ctypes.c_void_p()
        hbmp = gdi.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp:
            gdi.DeleteDC(mem)
            u.ReleaseDC(0, screen)
            return None
        old = None
        try:
            old = gdi.SelectObject(mem, hbmp)
            gdi.BitBlt(mem, 0, 0, w, 1, screen, x0, y, 0x00CC0020 | 0x40000000)
            raw = ctypes.string_at(bits, w * 4)
        finally:
            gdi.SelectObject(mem, old)
            gdi.DeleteObject(hbmp)
            gdi.DeleteDC(mem)
            u.ReleaseDC(0, screen)
        out = bytearray(w)
        n = len(raw)
        for i in range(w):
            o = i * 4
            if o + 2 >= n:
                break
            out[i] = (raw[o + 2] * 77 + raw[o + 1] * 150 + raw[o] * 29) >> 8
        return out
    except Exception:
        return None


def _detect_input_box(app):
    """Locate the Claude input box's left/right screen x by scanning rows.

    The input box has a rounded border: on rows near the bottom of the window
    the border shows up as short runs (3..40 px) of pixels slightly darker /
    lighter than the row background. Returns (left_x, right_x) physical px,
    or None when it cannot be found (occluded / unexpected UI).
    """
    if sys.platform != "win32" or not app:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        hwnd, L, T, R, B, iconic = app
        if iconic:
            return None
        u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.WindowFromPoint.argtypes = [wintypes.POINT]
        u.WindowFromPoint.restype = wintypes.HWND
        u.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
        u.GetAncestor.restype = wintypes.HWND
        pt = wintypes.POINT(0, 0)
        u.ClientToScreen(hwnd, ctypes.byref(pt))
        rc = wintypes.RECT()
        if not u.GetClientRect(hwnd, ctypes.byref(rc)):
            return None
        cw, ch = rc.right, rc.bottom
        if cw < 400 or ch < 300:
            return None
        test_y = pt.y + int(ch * 0.93)
        h_at = u.WindowFromPoint(wintypes.POINT(pt.x + cw // 2, test_y))
        if not h_at or u.GetAncestor(h_at, 2) != hwnd:
            return None  # probe point occluded by another window
        results = []
        for fy in (0.94, 0.93, 0.95, 0.92):
            y = pt.y + int(ch * fy)
            s = _grab_row_luma(pt.x, y, cw)
            if s is None:
                continue
            region = s[int(cw * 0.19):]
            med = sorted(region)[len(region) // 2]
            # scan the whole row: the input box may start near the window edge
            # (left sidebar collapsed). Sidebar text on the left only adds
            # earlier runs, so the LAST TWO runs are the box's borders.
            runs = []
            i = int(cw * 0.012)
            while i < cw:
                if 3 <= abs(s[i] - med) <= 60:
                    j = i
                    while j < cw and 3 <= abs(s[j] - med) <= 60:
                        j += 1
                    if 3 <= j - i <= 40:
                        runs.append((i, j - 1))
                    i = j
                else:
                    i += 1
            if len(runs) >= 2:
                left = (runs[-2][0] + runs[-2][1]) // 2
                right = (runs[-1][0] + runs[-1][1]) // 2
                if 300 <= right - left <= int(cw * 0.92):
                    cur = (pt.x + left, pt.x + right)
                    # early accept: agreement with an earlier row -> return now
                    for a in results:
                        if abs(a[0] - cur[0]) <= 6 and abs(a[1] - cur[1]) <= 6:
                            return ((a[0] + cur[0]) // 2, (a[1] + cur[1]) // 2)
                    results.append(cur)
        return None
    except Exception:
        return None


def _compact(s: str) -> str:
    s = s.replace(" / ", "/")
    s = re.sub(r"(?<=\d)\.0(?=\s*(?:[KMGT]i?B))", "", s)
    return s


def _read_tail_log(tid: str):
    p = C.log_path(tid)
    if not p.exists():
        return ["(暂无日志)"]
    try:
        with open(p, "rb") as f:
            try:
                f.seek(-4096, os.SEEK_END)
            except Exception:
                pass
            data = f.read()
        for enc in ("utf-8", "gbk"):
            try:
                text = data.decode(enc)
                break
            except Exception:
                text = None
        if text is None:
            text = data.decode("utf-8", "replace")
        lines = [ln.rstrip("\r") for ln in text.splitlines() if ln.strip()]
        return lines[-PANEL_LINES:] or ["(暂无日志)"]
    except Exception:
        return ["(暂无日志)"]


def main() -> int:
    C.setup_io()
    if "--ensure" in sys.argv:
        return ensure()
    if _alive_widget_pid() and _alive_widget_pid() != os.getpid():
        return 0

    try:
        import tkinter as tk
        import tkinter.font as tkfont
    except Exception as e:  # pragma: no cover
        print("tkinter unavailable: %r" % (e,))
        return 1

    C.ensure_dirs()
    if sys.platform == "win32":
        try:
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        _pidfile().write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    try:
        root.attributes("-alpha", 0.98)
    except Exception:
        pass
    KEY = "#010203"  # transparent key color -> rounded card corners
    root.configure(bg=KEY)
    try:
        root.attributes("-transparentcolor", KEY)
    except Exception:
        pass
    canvas = tk.Canvas(root, bg=KEY, highlightthickness=0, bd=0)
    canvas.pack(fill="both", expand=True)

    f10 = tkfont.Font(family="Microsoft YaHei UI", size=10)
    f10b = tkfont.Font(family="Microsoft YaHei UI", size=10, weight="bold")
    f9 = tkfont.Font(family="Microsoft YaHei UI", size=9)
    fmono = tkfont.Font(family="Consolas", size=9)

    st = {"app": None, "docked": False, "shown": False, "geom": None,
          "panel": None, "btn_down": False, "dragging": False,
          "owner_hwnd": None, "theme": None,
          "box_rel": None, "box_cand": None, "offset_checked": 0.0}
    forced = (os.environ.get("TP_WIDGET_THEME") or "auto").strip().lower()
    if forced in ("dark", "light"):
        _apply_theme(forced)
        st["theme"] = forced
    drag = {"dx": 0, "dy": 0, "px": 0, "py": 0, "moved": False}

    def save_pos():
        try:
            C.write_json_atomic(_posfile(), {"x": root.winfo_x(), "y": root.winfo_y()})
        except Exception:
            pass

    def on_press(e):
        if st["btn_down"] or st.get("docked"):
            return  # docked mode is fully automatic; no manual dragging
        drag["dx"] = e.x_root - root.winfo_x()
        drag["dy"] = e.y_root - root.winfo_y()
        drag["px"] = e.x_root
        drag["py"] = e.y_root
        drag["moved"] = False
        st["dragging"] = True

    def on_drag(e):
        if st["btn_down"]:
            return
        if not drag["moved"]:
            # ignore tiny jitters: a wobbly click must not recalibrate the dock
            if abs(e.x_root - drag["px"]) + abs(e.y_root - drag["py"]) < 8:
                return
            drag["moved"] = True
        root.geometry("+%d+%d" % (e.x_root - drag["dx"], e.y_root - drag["dy"]))
        try:
            root.update_idletasks()
        except Exception:
            pass

    def on_release(e):
        picked_btn = st["btn_down"]
        st["btn_down"] = False
        st["dragging"] = False
        if picked_btn or not drag["moved"]:
            return
        save_pos()  # free/floating mode only (docked mode ignores drags)
        st["geom"] = None  # force re-layout on the next tick

    def quit_widget(e=None):
        try:
            _pidfile().unlink()
        except Exception:
            pass
        try:
            hk = st.get("hook")
            if hk:
                import ctypes
                ctypes.windll.user32.UnhookWinEvent(ctypes.c_void_p(hk[0]))
        except Exception:
            pass
        root.destroy()

    # ---- task actions -------------------------------------------------
    def _load(tid):
        return C.read_json(C.task_path(tid))

    def act_stop(tid):
        t0 = _load(tid)
        if t0 and t0.get("kind") == "command":
            try:
                C.ensure_dirs()
                C.ctl_path(tid).write_text("stop", encoding="utf-8")
            except Exception:
                pass

        def mut(t):
            if not t or t.get("status") not in ("running", "starting", "paused"):
                return None
            if t.get("pid"):
                C.kill_tree(t["pid"])
            t["status"] = "stopped"
            t["updated_at"] = time.time()
            return t
        C.read_modify(C.task_path(tid), mut)

    def act_pause(tid):
        t = _load(tid)
        if not t or t.get("status") not in ("running", "starting"):
            return
        if t.get("kind") == "command":
            # freeze the process; the tw.py monitor polls the ctl file
            try:
                C.ensure_dirs()
                C.ctl_path(tid).write_text("pause", encoding="utf-8")
            except Exception:
                pass
            return

        def mut(t2):
            if not t2 or t2.get("status") not in ("running", "starting"):
                return None
            if t2.get("pid"):
                C.kill_tree(t2["pid"])
            t2["status"] = "paused"
            t2["updated_at"] = time.time()
            return t2
        C.read_modify(C.task_path(tid), mut)

    def act_resume(tid):
        t = _load(tid)
        if not t or t.get("status") != "paused":
            return
        if t.get("kind") == "command":
            try:
                C.ensure_dirs()
                C.ctl_path(tid).write_text("run", encoding="utf-8")
            except Exception:
                pass
            return
        url, out = t.get("url"), t.get("out")
        if not (url and out):
            return
        args = [sys.executable, str(Path(__file__).resolve().parent / "dl.py"),
                url, "-o", out, "--connections", str(t.get("connections") or 8)]
        if t.get("sha256"):
            args += ["--sha256", t["sha256"]]
        if t.get("label"):
            args += ["--label", t["label"]]
        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
        if sys.platform == "win32":
            kw["creationflags"] = 0x00000008 | 0x00000200
        else:
            kw["start_new_session"] = True
        subprocess.Popen(args, **kw)

        def mut(t2):
            if t2 and t2.get("status") == "paused":
                t2["status"] = "stopped"  # superseded by the resumed download
                t2["updated_at"] = time.time()
                return t2
            return None
        C.read_modify(C.task_path(tid), mut)

    def on_button(key, tid):
        st["btn_down"] = True
        try:
            if key == "stop":
                act_stop(tid)
            elif key == "pause":
                act_pause(tid)
            elif key == "resume":
                act_resume(tid)
            elif key == "view":
                st["panel"] = None if st.get("panel") == tid else tid
                st["geom"] = None
        except Exception:
            _log("button error: %r" % (sys.exc_info()[1],))

    canvas.bind("<Button-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    canvas.bind("<Button-3>", quit_widget)

    # ---- geometry -----------------------------------------------------
    def free_geometry(h, w=FREE_W):
        pos = C.read_json(_posfile()) or {}
        x = pos.get("x")
        y = pos.get("y")
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        if not isinstance(x, int) or not isinstance(y, int):
            x = sw - w - 28
            y = sh - h - 90
        x = max(0, min(x, sw - w))
        y = max(0, min(y, sh - h))
        return w, h, x, y

    def _dpi_scale(app):
        try:
            import ctypes
            dpi = int(ctypes.windll.user32.GetDpiForWindow(app[0])) or 96
            return dpi / 96.0
        except Exception:
            return 1.0

    def dock_geometry(h):
        """Dock right above the app's input column; None -> fall back to free mode."""
        app = st["app"]
        if not app:
            return None
        hwnd, L, T, R, B, _ic = app
        sc = _dpi_scale(app)
        box = st.get("box_rel")
        if box:
            dl, dr = box
        else:
            dl, dr = DOCK_LEFT_LOGICAL, DOCK_RIGHT_LOGICAL
        left, right, bottom = dl, dr, DOCK_BOTTOM_LOGICAL
        # offsets are logical px (96-DPI baseline) -> scale to physical
        left = int(left * sc + 0.5)
        right = int(right * sc + 0.5)
        bottom = int(bottom * sc + 0.5)
        x = L + left
        w = (R - right) - x
        if w < MIN_W:
            return None
        y = B - bottom - h
        return w, h, x, y

    # ---- drawing ------------------------------------------------------
    def _round_rect(x0, y0, x1, y1, r, fill, outline):
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r,
               x1, y1, x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r,
               x0, y0 + r, x0, y0]
        canvas.create_polygon(pts, smooth=True, fill=fill, outline=outline)

    def _fit(font, text, maxw):
        if font.measure(text) <= maxw:
            return text
        t = text
        while t and font.measure(t + "…") > maxw:
            t = t[:-1]
        return t + "…"

    def _pill(x0, cy, w, h, frac, fill):
        y0 = cy - h // 2
        y1 = y0 + h
        canvas.create_oval(x0, y0, x0 + h, y1, fill=PILL_TRACK, outline="")
        canvas.create_oval(x0 + w - h, y0, x0 + w, y1, fill=PILL_TRACK, outline="")
        canvas.create_rectangle(x0 + h // 2, y0, x0 + w - h // 2, y1,
                                fill=PILL_TRACK, outline="")
        if frac:
            fw = min(w, max(h, int(w * max(0.0, min(1.0, frac)))))
            canvas.create_oval(x0, y0, x0 + h, y1, fill=fill, outline="")
            canvas.create_rectangle(x0 + h // 2, y0, x0 + fw - h // 2, y1,
                                    fill=fill, outline="")
            if fw >= h:
                canvas.create_oval(x0 + fw - h, y0, x0 + fw, y1, fill=fill, outline="")

    def _button(x_right, cy, text, tid, key):
        tw = f10.measure(text)
        tag = "btn:%s:%s" % (key, tid)
        canvas.create_rectangle(x_right - tw - 8, cy - 13, x_right + 8, cy + 13,
                                fill=BG, outline="", tags=(tag,))
        txt = canvas.create_text(x_right, cy, text=text, anchor="e", fill=BTN,
                                 font=f10, tags=(tag,))
        canvas.tag_bind(tag, "<Button-1>",
                        lambda e, k=key, t=tid: on_button(k, t))
        canvas.tag_bind(tag, "<Enter>", lambda e, i=txt: (
            canvas.config(cursor="hand2"), canvas.itemconfig(i, fill=BTN_HOVER)))
        canvas.tag_bind(tag, "<Leave>", lambda e, i=txt: (
            canvas.config(cursor=""), canvas.itemconfig(i, fill=BTN)))
        return x_right - tw - 18

    def draw_row(wd, y0, t, now):
        tid = t.get("id", "")
        status = t.get("status")
        frac = t.get("frac")
        elapsed = now - (t.get("started_at") or now)
        cy = y0 + ROW_H // 2

        # label
        max_label_w = int(wd * 0.30) if st["docked"] else 120
        label = _fit(f10b, str(t.get("label") or tid), max_label_w)
        canvas.create_text(14, cy, text=label, anchor="w", fill=TXT, font=f10b)
        x = 14 + f10b.measure(label) + 12

        # pill progress bar
        bar_w = 180 if st["docked"] else 100
        fill_frac = frac
        if frac is None and t.get("expect_seconds") and status in ("running", "starting"):
            fill_frac = max(0.0, min(1.0, elapsed / float(t["expect_seconds"])))
        _pill(x, cy, bar_w, 8, fill_frac,
              PILL_PAUSED if status == "paused" else PILL_FILL)
        x += bar_w + 12

        # stats text
        parts = []
        if status == "paused":
            parts.append("已暂停")
            if frac is not None:
                parts.append("%d%%" % round(frac * 100))
            elif fill_frac is not None:
                parts.append("%d%%" % round(fill_frac * 100))
        else:
            if frac is not None:
                parts.append("%d%%" % round(frac * 100))
            elif fill_frac is not None:
                parts.append("%d%% 估算" % round(fill_frac * 100))
            elif status == "starting":
                parts.append("启动中…")
        d = C.brief_detail(t.get("detail"))
        if d:
            parts.append(_compact(d))
        if t.get("speed") and status != "paused":
            parts.append(str(t["speed"]))
        eta = t.get("eta_seconds")
        eta_part = None
        if eta is not None:
            eta_part = (("ETA " + C.fmt_duration(eta)) if frac is not None
                        else ("剩余约 " + C.fmt_duration(eta)))
        if eta_part and status != "paused":
            parts.append(eta_part)

        # buttons (right aligned)
        btns = []
        if status in ("running", "starting", "paused"):
            btns.append(("收起" if st.get("panel") == tid else "查看", "view"))
            if status == "paused":
                btns.append(("继续", "resume"))
            else:
                btns.append(("暂停", "pause"))
            btns.append(("停止", "stop"))
        bx = wd - 14
        for text, key in reversed(btns):
            bx = _button(bx, cy, text, tid, key)

        budget = (bx - 6 if btns else wd - 14) - x
        if parts and budget > 30:
            cands = [parts]
            if len(parts) > 2:
                keep = [parts[0]] + ([eta_part] if eta_part else [])
                cands.append(keep)
            s = ""
            for cand in cands:
                cs = " · ".join(cand)
                if f10.measure(cs) <= budget:
                    s = cs
                    break
            if not s:
                s = _fit(f10, " · ".join(parts), budget)
            canvas.create_text(x, cy, text=s, anchor="w", fill=SUB, font=f10)

    def draw_done(wd, y0, t, now):
        stt = t.get("status")
        mark, color = {"done": ("✓", DONE), "failed": ("✗", FAIL),
                       "stopped": ("■", WARN)}.get(stt, ("·", SUB))
        dur = (t.get("finished_at") or now) - (t.get("started_at") or now)
        label = str(t.get("label") or t.get("id") or "task")[:60]
        canvas.create_text(wd // 2, y0 + FIN_H // 2, anchor="center",
                           fill=color, font=f10,
                           text="%s %s  用时 %s" % (mark, label, C.fmt_duration(dur)))

    def draw_panel(wd, y0, lines):
        for i, line in enumerate(lines):
            canvas.create_text(14, y0 + 8 + i * PANEL_LINE_H,
                               text=_fit(fmono, line[:200], wd - 28),
                               anchor="nw", fill=LOGTXT, font=fmono)
        end = y0 + 8 + len(lines) * PANEL_LINE_H + 4
        canvas.create_line(16, end, wd - 16, end, fill=BORDER)
        return end

    # ---- show / hide / loop ---------------------------------------------
    def _apply_rect(w, h, x, y):
        try:
            root.geometry("%dx%d+%d+%d" % (w, h, x, y))
            root.update_idletasks()
        except Exception:
            pass

    def _start_dock_anim(dg):
        """Glide the bar to the new dock rect (~0.22 s ease-out)."""
        w, h, x, y = dg
        try:
            cx, cy = root.winfo_x(), root.winfo_y()
            cw_, ch_ = root.winfo_width(), root.winfo_height()
        except Exception:
            cx = cy = cw_ = ch_ = 0
        if not st.get("shown") or cw_ < 50 or ch_ < 20:
            _apply_rect(w, h, x, y)
            return
        st["anim"] = {"t0": time.time(), "dur": 0.22,
                      "from": (cx, cy, cw_, ch_), "to": (x, y, w, h)}

    def _anim_step():
        an = st.get("anim")
        if an:
            t = (time.time() - an["t0"]) / an["dur"]
            if t >= 1.0 or not st.get("shown") or st.get("dragging"):
                st["anim"] = None
                if st.get("shown") and not st.get("dragging"):
                    x, y, w, h = an["to"]
                    _apply_rect(w, h, x, y)
            else:
                e = 1.0 - (1.0 - t) * (1.0 - t)  # ease-out quad
                fx, fy, fw, fh = an["from"]
                tx, ty, tw_, th = an["to"]
                _apply_rect(int(fw + (tw_ - fw) * e), int(fh + (th - fh) * e),
                            int(fx + (tx - fx) * e), int(fy + (ty - fy) * e))
        root.after(15, _anim_step)

    def show(rows, now, panel_lines):
        app = st["app"]
        if app and app[5]:
            # Claude is minimized: the owned window hides together with it
            hide()
            return
        rows_h = sum(ROW_H if kind == "task" else FIN_H for kind, _ in rows)
        panel_h = (8 + len(panel_lines) * PANEL_LINE_H + 5) if panel_lines else 0
        extra_n = int(st.get("extra_n") or 0) if any(k == "task" for k, _ in rows) else 0
        extra_h = 24 if extra_n > 0 else 0
        h = rows_h + panel_h + extra_h
        dragging = bool(st.get("dragging"))
        dg = None if dragging else dock_geometry(h)
        if dragging and st["shown"]:
            # freeze placement while the user is dragging; keep current box
            w = max(root.winfo_width(), MIN_W)
            x, y = root.winfo_x(), root.winfo_y()
            docked = st["docked"]
        else:
            docked = dg is not None
            st["docked"] = docked
            if docked:
                w, h, x, y = dg
            else:
                w, h, x, y = free_geometry(h)
        geom = (w, h, x, y)
        if not dragging and geom != st["geom"]:
            _log("geom %s -> %s" % (st["geom"], geom))
            was_shown = st["shown"]
            st["geom"] = geom
            canvas.config(width=w, height=h)
            if was_shown and docked:
                _start_dock_anim(geom)  # glide instead of a jump
            else:
                root.geometry("%dx%d+%d+%d" % (w, h, x, y))
                if not st["shown"]:
                    st["shown"] = True
                    root.deiconify()
                try:
                    # apply the wm-geometry right away: a later lift()/-topmost call
                    # would otherwise cancel a still-pending move
                    root.update_idletasks()
                except Exception:
                    pass
        elif not st["shown"]:
            st["shown"] = True
            root.deiconify()
        canvas.delete("all")
        _round_rect(0, 0, w - 1, h - 1, 12, BG, BORDER)
        yy = 0
        if panel_lines:
            yy = draw_panel(w, yy, panel_lines)
        for kind, t in rows:
            if kind == "task":
                draw_row(w, yy, t, now)
                yy += ROW_H
            else:
                draw_done(w, yy, t, now)
                yy += FIN_H
        if extra_n > 0:
            canvas.create_text(w // 2, yy + 12,
                               text="+%d 个任务在运行 · tw.py status 查看" % extra_n,
                               anchor="center", fill=SUB, font=f9)
        if not dragging and not st["docked"]:
            # free/floating mode stays always-on-top; docked mode is an owned
            # window of Claude and must NOT be topmost (it rides with its owner)
            root.lift()
            root.attributes("-topmost", True)

    def hide():
        st["anim"] = None
        if st["shown"]:
            root.withdraw()
            st["shown"] = False
            st["geom"] = None

    def _on_window_moved(hwnd):
        """WinEvent callback: follow the Claude window immediately while moved."""
        app = st.get("app")
        if not app or hwnd != app[0] or st.get("dragging"):
            return
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            r = wintypes.RECT()
            if not u.GetWindowRect(hwnd, ctypes.byref(r)):
                return
            iconic = 1 if u.IsIconic(hwnd) else 0
            st["app"] = (app[0], r.left, r.top, r.right, r.bottom, iconic)
            geom = st.get("geom")
            if iconic or not geom or not st.get("shown") or not st.get("docked"):
                return
            dg = dock_geometry(geom[1])
            if dg is None:
                return
            if tuple(dg) != tuple(geom):
                st["geom"] = dg
                st["anim"] = None
                root.geometry("%dx%d+%d+%d" % dg)
                root.update_idletasks()
        except Exception:
            pass

    def _self_hwnd():
        try:
            return int(root.wm_frame(), 16)
        except Exception:
            return 0

    def _try_box_cand(app, box):
        """Commit box_rel once the same candidate is seen 3 probes in a row
        (~80-120 ms stable) -> filters mid-animation frames."""
        if box is None or not app:
            st["box_cand"] = None
            return False
        try:
            import ctypes
            dpi = int(ctypes.windll.user32.GetDpiForWindow(app[0])) or 96
        except Exception:
            dpi = 96
        sc = dpi / 96.0
        cand = (int((box[0] - app[1]) / sc + 0.5),
                int((app[3] - box[1]) / sc + 0.5))
        if not (10 <= cand[0] <= 900 and 10 <= cand[1] <= 900):
            st["box_cand"] = None
            return False
        cur = st.get("box_rel")
        if cur is not None and max(abs(cand[0] - cur[0]),
                                   abs(cand[1] - cur[1])) <= 4:
            st["box_cand"] = None
            return False
        pc = st.get("box_cand")
        if pc and abs(pc[0][0] - cand[0]) <= 4 and abs(pc[0][1] - cand[1]) <= 4:
            n = pc[1] + 1
        else:
            n = 1
        if n >= 3:
            st["box_rel"] = cand
            st["box_cand"] = None
            _log("dock box -> %s logical" % (cand,))
            return True
        st["box_cand"] = (cand, n)
        return False

    def tick():
        try:
            # self-heal: if a press was never released inside the window
            # (e.g. released over another app), clear the frozen states
            if st.get("dragging") or st.get("btn_down"):
                try:
                    import ctypes
                    if not (ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000):
                        if st.get("dragging"):
                            _log("dragging reset (button up)")
                        st["dragging"] = False
                        st["btn_down"] = False
                        st["geom"] = None
                except Exception:
                    pass
            app = _find_claude_window()
            if app != st["app"]:
                _log("app %s -> %s" % (st["app"], app))
                st["app"] = app
            app_hwnd = st["app"][0] if st["app"] else None
            if app_hwnd and st.get("owner_hwnd") != app_hwnd:
                selfh = _self_hwnd()
                if selfh and _set_owner(selfh, app_hwnd):
                    st["owner_hwnd"] = app_hwnd
                    try:
                        root.attributes("-topmost", False)
                    except Exception:
                        pass
                    _log("owner %s -> %s" % (hex(selfh), hex(app_hwnd)))
            elif not app_hwnd and st.get("owner_hwnd"):
                selfh = _self_hwnd()
                if selfh:
                    _set_owner(selfh, 0)
                st["owner_hwnd"] = None
                _log("owner cleared")
            if time.time() - st.get("last_clean", 0) >= 3600:
                st["last_clean"] = time.time()
                try:
                    C.clean_old(7 * 86400)
                except Exception:
                    pass
            tasks = C.load_tasks()
            C.refresh_stale_states(tasks)
            now = time.time()
            # follow the Claude window's light/dark theme automatically
            if forced in ("dark", "light"):
                want_theme = forced
            elif now - st.get("theme_checked", 0) >= 1.5:
                st["theme_checked"] = now
                want_theme = _sample_theme(st["app"])
            else:
                want_theme = None
            if want_theme and want_theme != st.get("theme"):
                st["theme"] = want_theme
                _apply_theme(want_theme)
                _log("theme -> %s" % want_theme)
            # align dock width to the actual input box (follows layout /
            # right-panel toggles); the fast probe does the main work while
            # the bar is visible, this is the slow safety poll
            if now - st.get("offset_checked", 0) >= 0.2:
                st["offset_checked"] = now
                _try_box_cand(st["app"],
                              _detect_input_box(st["app"]) if st["app"] else None)
            # desktop toast when a task (>= NOTIFY_MIN_SECONDS) finishes
            notified = st.setdefault("notified", set())
            for t0 in tasks:
                if t0.get("status") in ("done", "failed"):
                    tid0 = t0.get("id")
                    if tid0 not in notified:
                        notified.add(tid0)
                        fin = t0.get("finished_at") or 0
                        dur = fin - (t0.get("started_at") or fin)
                        if now - fin <= 5 and dur >= NOTIFY_MIN_SECONDS:
                            lab = str(t0.get("label") or tid0)[:40]
                            if t0.get("status") == "done":
                                _notify("✓ " + lab,
                                        "任务完成 · 用时 " + C.fmt_duration(dur))
                            else:
                                _notify("✗ " + lab,
                                        "任务失败 · 用时 " + C.fmt_duration(dur))
            if len(notified) > 500:
                notified.clear()
            active = [t for t in tasks
                      if t.get("status") in ("running", "starting", "paused")]
            recent = [t for t in tasks
                      if t.get("status") in ("done", "failed", "stopped")
                      and now - (t.get("finished_at") or 0) <= FLASH_WINDOW]
            rows = [("task", t) for t in active[:3]]
            if not rows and recent:
                rows = [("finished", recent[0])]
            st["extra_n"] = max(0, len(active) - len(rows)) if active else 0
            if os.environ.get("TP_WIDGET_PANEL") == "1" and rows and not st.get("_panel_init"):
                st["panel"] = rows[0][1].get("id")
                st["_panel_init"] = True
            panel_lines = None
            panel_tid = st.get("panel")
            if panel_tid:
                if any(t.get("id") == panel_tid for _, t in rows):
                    panel_lines = _read_tail_log(panel_tid)
                else:
                    st["panel"] = None
            if rows:
                show(rows, now, panel_lines)
            else:
                hide()
        except Exception:
            import traceback
            _log("tick error: " + traceback.format_exc().replace("\n", " | ")[:500])
        root.after(250, tick)

    def _fast_box_probe():
        """40 ms loop: adapt the dock width once the detected input box is
        stable for 3 probes in a row (filters mid-animation frames)."""
        try:
            app = st.get("app")
            if app and st.get("shown") and not st.get("dragging"):
                box = _detect_input_box(app)
                if _try_box_cand(app, box):
                    geom = st.get("geom")
                    if geom and st.get("docked"):
                        dg = dock_geometry(geom[1])
                        if dg is not None and tuple(dg) != tuple(geom):
                            st["geom"] = dg
                            canvas.config(width=dg[0], height=dg[1])
                            _start_dock_anim(dg)
        except Exception:
            pass
        root.after(40, _fast_box_probe)

    root.protocol("WM_DELETE_WINDOW", quit_widget)
    if sys.platform == "win32":
        st["hook"] = _install_move_hook(_on_window_moved)
        _log("move hook: %s" % ("on" if st.get("hook") else "off"))
    root.withdraw()
    root.after(300, tick)
    root.after(60, _fast_box_probe)
    root.after(15, _anim_step)
    root.mainloop()
    try:
        _pidfile().unlink()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
