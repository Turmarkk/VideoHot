#!/usr/bin/env python3
"""Native desktop client + system tray launcher for VideoHot (Windows & macOS).

Windows:
- Opens a frameless Edge WebView2 desktop window (via pywebview) with unified
  Orca-style integrated titlebar, native Windows 11 rounded corners, Aero Snap
  dragging, and 8-direction native edge resizing.
- Minimizes cleanly to the Windows system tray (via pystray) so radar/ASR jobs
  keep running in the background.

macOS:
- Opens a standard Cocoa window (native traffic lights + title bar) hosting a
  WKWebView via pywebview; the in-page titlebar becomes a pure toolbar and the
  custom Windows window buttons / resize grips are hidden by CSS (`is-mac-app`).
- Closing the window quits the app cleanly (no system tray on macOS).

- Single-instance guard brings the existing window to front instead of colliding.
- Supports `--douyin-worker` / `--yt-dlp-worker` sub-modes so frozen PyInstaller
  builds can run Douyin sync and Bilibili/YouTube downloads without a separate
  Python environment.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path


def _install_silent_subprocess_defaults() -> None:
    """Prevent console-window flashes from child CLI tools (ffmpeg/node/playwright) in GUI builds."""
    if not sys.platform.startswith("win"):
        return
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    detached_process = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    gui_exes = {"explorer.exe", "msedge.exe", "chrome.exe", "notepad.exe"}
    orig_init = subprocess.Popen.__init__

    def _silent_popen_init(self, args, *pargs, **kwargs):
        flags = int(kwargs.get("creationflags") or 0)
        if not (flags & (create_new_console | detached_process)):
            first = ""
            if isinstance(args, (list, tuple)) and args:
                first = str(args[0]).strip('"').lower()
            elif isinstance(args, str):
                first = args.strip().split(" ")[0].strip('"').lower()
            if Path(first).name not in gui_exes:
                kwargs["creationflags"] = flags | create_no_window
                if kwargs.get("startupinfo") is None:
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = 0  # SW_HIDE
                    kwargs["startupinfo"] = si
        return orig_init(self, args, *pargs, **kwargs)

    subprocess.Popen.__init__ = _silent_popen_init  # type: ignore[assignment]


_install_silent_subprocess_defaults()

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)).resolve()
WEBAPP = ROOT / "webapp"
for p in (str(ROOT), str(WEBAPP)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _run_douyin_worker() -> int:
    """Headless worker entry point used by accounts.py in frozen builds."""
    try:
        import douyin_fetch
        douyin_fetch.main()
        return 0
    except Exception as exc:
        try:
            print(
                json.dumps(
                    {"error": f"抖音采集进程异常: {exc}", "error_type": type(exc).__name__},
                    ensure_ascii=False,
                ),
                flush=True,
            )
        except Exception:
            pass
        return 1


if "--douyin-worker" in sys.argv:
    raise SystemExit(_run_douyin_worker())


def _run_ytdlp_worker() -> int:
    """yt-dlp CLI entry point used by vca_batch in frozen builds (Bilibili / YouTube)."""
    import app_paths as _app_paths

    _app_paths.inject_bundled_path()
    import yt_dlp

    args = sys.argv[sys.argv.index("--yt-dlp-worker") + 1:]
    try:
        yt_dlp.main(args)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (0 if code is None else 1)
    return 0


if "--yt-dlp-worker" in sys.argv:
    raise SystemExit(_run_ytdlp_worker())


def _run_mcp_worker() -> int:
    """Headless MCP stdio server entry point for frozen builds (`VideoHot.exe --mcp`)."""
    import app_paths as _app_paths

    _app_paths.inject_bundled_path()
    import mcp_server

    return int(mcp_server.main() or 0)


if "--mcp" in sys.argv:
    raise SystemExit(_run_mcp_worker())


import app_paths  # noqa: E402
app_paths.inject_bundled_path()

from app_meta import APP_DISPLAY_NAME, APP_NAME, APP_VERSION  # noqa: E402

_WM_NCLBUTTONDOWN = 0x00A1
_HTCAPTION = 2
_HIT_MAP = {
    "w": 10,   # HTLEFT
    "e": 11,   # HTRIGHT
    "n": 12,   # HTTOP
    "nw": 13,  # HTTOPLEFT
    "ne": 14,  # HTTOPRIGHT
    "s": 15,   # HTBOTTOM
    "sw": 16,  # HTBOTTOMLEFT
    "se": 17,  # HTBOTTOMRIGHT
}


def _set_win11_corners(hwnd: int, rounded: bool = True) -> None:
    if not sys.platform.startswith("win") or not hwnd:
        return
    try:
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33; DWMWCP_ROUND = 2, DWMWCP_DONOTROUND = 1
        pref = ctypes.c_int(2 if rounded else 1)
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dwm.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwm(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass


_SINGLE_INSTANCE_FH = None  # keep the POSIX lock file handle alive for the process lifetime


def _acquire_single_instance_mutex(name: str = "Local\\VideoHotSingleInstance"):
    if sys.platform.startswith("win"):
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, name)
        already_exists = kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
        return handle, already_exists
    # POSIX (macOS / Linux): advisory lock on a temp file held until process exit
    global _SINGLE_INSTANCE_FH
    try:
        import fcntl
        import tempfile

        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name.replace("\\", "_"))
        lock_path = Path(tempfile.gettempdir()) / f"{safe}.lock"
        fh = open(lock_path, "a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return None, True
        _SINGLE_INSTANCE_FH = fh
        return fh, False
    except Exception:
        return None, False


def _ping_existing_instance(port: int) -> bool:
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/app/focus",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _pick_port(preferred: int = 7800) -> int:
    for port in (preferred, *range(preferred + 1, preferred + 25)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(url: str, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def _load_tray_image():
    from PIL import Image, ImageDraw

    ico_path = ROOT / "packaging" / "icon.ico"
    if ico_path.is_file():
        try:
            return Image.open(ico_path)
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(13, 18, 30, 255), outline=(59, 130, 246, 255), width=3)
    draw.ellipse((14, 14, 50, 50), outline=(96, 181, 255, 190), width=2)
    draw.line((32, 32, 46, 18), fill=(147, 197, 253, 255), width=3)
    draw.ellipse((28, 28, 36, 36), fill=(59, 130, 246, 255))
    return img


def _open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def _enable_per_monitor_dpi() -> None:
    """Ensure Windows returns consistent physical pixels and real DPI scaling."""
    if not sys.platform.startswith("win"):
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _primary_work_area_and_scale() -> tuple[int, int, int, int, float]:
    """Return (left, top, width, height, dpi_scale) of the primary monitor work area."""
    if sys.platform.startswith("win"):
        _enable_per_monitor_dpi()
        scale = 1.0
        try:
            dpi = int(ctypes.windll.user32.GetDpiForSystem())
            if dpi >= 72:
                scale = dpi / 96.0
        except Exception:
            pass
        try:
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                w = max(800, int(rect.right - rect.left))
                h = max(600, int(rect.bottom - rect.top))
                return int(rect.left), int(rect.top), w, h, scale
        except Exception:
            pass
        return 0, 0, 1920, 1040, scale
    if sys.platform == "darwin":
        # macOS uses logical points; convert Cocoa's bottom-left visibleFrame to top-left coords.
        try:
            from AppKit import NSScreen

            screen = NSScreen.mainScreen()
            full = screen.frame()
            vf = screen.visibleFrame()
            top = int(round(full.size.height - (vf.origin.y + vf.size.height)))
            return (
                int(round(vf.origin.x)),
                top,
                max(800, int(round(vf.size.width))),
                max(600, int(round(vf.size.height))),
                1.0,
            )
        except Exception:
            pass
        return 0, 0, 1440, 900, 1.0
    return 0, 0, 1600, 960, 1.0


def _all_monitor_work_areas() -> list[tuple[int, int, int, int]]:
    """Return list of (left, top, right, bottom) work areas for all connected monitors."""
    if not sys.platform.startswith("win"):
        return []
    areas: list[tuple[int, int, int, int]] = []
    try:
        MonitorEnumProc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            wintypes.LPARAM,
        )

        def _cb(hmon, hdc, lprect, lparam):
            info = _MONITORINFO()
            info.cbSize = ctypes.sizeof(_MONITORINFO)
            if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcWork
                areas.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
            return True

        ctypes.windll.user32.EnumDisplayMonitors(0, 0, MonitorEnumProc(_cb), 0)
    except Exception:
        pass
    return areas


def _resolve_window_geometry(
    saved: dict | None,
    primary: tuple[int, int, int, int, float],
    monitors: list[tuple[int, int, int, int]] | None = None,
) -> dict:
    """Compute DPI-aware startup bounds (80% centered on large screens, auto-maximized on laptops)."""
    p_left, p_top, p_w, p_h, scale = primary
    scale = max(1.0, float(scale or 1.0))
    min_w = min(p_w, max(860, int(round(900 * scale))))
    min_h = min(p_h, max(580, int(round(600 * scale))))
    mon_list = monitors if monitors else [(p_left, p_top, p_left + p_w, p_top + p_h)]

    if isinstance(saved, dict):
        try:
            sw = int(saved.get("width") or 0)
            sh = int(saved.get("height") or 0)
            sx = int(saved.get("x")) if saved.get("x") is not None else None
            sy = int(saved.get("y")) if saved.get("y") is not None else None
            smax = bool(saved.get("maximized", False))
            if sw >= 400 and sh >= 300 and sx is not None and sy is not None:
                # Verify saved bounds intersect at least one connected monitor cleanly
                matched = None
                for ml, mt, mr, mb in mon_list:
                    ow = min(sx + sw, mr) - max(sx, ml)
                    oh = min(sy + sh, mb) - max(sy, mt)
                    if ow >= 200 and oh >= 120:
                        matched = (ml, mt, mr, mb)
                        break
                if matched is not None:
                    ml, mt, mr, mb = matched
                    mw, mh = mr - ml, mb - mt
                    w = max(min(min_w, mw), min(sw, mw))
                    h = max(min(min_h, mh), min(sh, mh))
                    x = max(ml, min(sx, mr - w))
                    y = max(mt, min(sy, mb - h))
                    return {
                        "x": x, "y": y, "width": w, "height": h,
                        "min_width": min_w, "min_height": min_h,
                        "maximized": smax,
                    }
        except Exception:
            pass

    logical_w = p_w / scale
    logical_h = p_h / scale
    if logical_w <= 1380 or logical_h <= 800:
        w = max(min_w, min(p_w - 24, int(round(p_w * 0.90))))
        h = max(min_h, min(p_h - 24, int(round(p_h * 0.88))))
        maximized = True
    else:
        target_lw = max(1280, min(1440, int(round(logical_w * 0.80))))
        target_lh = max(800, min(900, int(round(logical_h * 0.82))))
        w = max(min_w, min(p_w - 40, int(round(target_lw * scale))))
        h = max(min_h, min(p_h - 40, int(round(target_lh * scale))))
        maximized = False

    x = p_left + max(0, (p_w - w) // 2)
    y = p_top + max(0, (p_h - h) // 2)
    return {
        "x": x, "y": y, "width": w, "height": h,
        "min_width": min_w, "min_height": min_h,
        "maximized": maximized,
    }


def _load_window_state(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _save_window_state(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _launch_edge_app_fallback(url: str) -> bool:
    """Launch frameless Chromium/Edge app window if pywebview is unavailable."""
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"):
            app_path = Path("/Applications") / f"{app}.app"
            if app_path.is_dir():
                subprocess.Popen(["open", "-na", str(app_path), "--args", f"--app={url}"])
                return True
        webbrowser.open(url)
        return False
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if exe and Path(exe).is_file():
            subprocess.Popen([str(exe), f"--app={url}"])
            return True
    webbrowser.open(url)
    return False


class _DesktopWindowApi:
    """JS-callable native window controls for the unified frameless desktop titlebar."""

    def __init__(self, state: dict, shutdown_cb):
        self._state = state
        self._shutdown = shutdown_cb

    def _native(self):
        win = self._state.get("window")
        return getattr(win, "native", None) if win is not None else None

    def _sync_maximized_bounds(self, native) -> None:
        if not sys.platform.startswith("win") or native is None:
            return
        try:
            import System.Drawing as Drawing
            import System.Windows.Forms as WinForms

            scr = WinForms.Screen.FromControl(native)
            wa = scr.WorkingArea
            sb = scr.Bounds
            native.MaximizedBounds = Drawing.Rectangle(
                wa.X - sb.X, wa.Y - sb.Y, wa.Width, wa.Height
            )
        except Exception:
            pass

    def _begin_invoke(self, fn) -> bool:
        native = self._native()
        if native is None:
            return False
        try:
            from System import Action

            if native.InvokeRequired:
                native.BeginInvoke(Action(fn))
            else:
                fn()
            return True
        except Exception:
            return False

    def _invoke_sync(self, fn):
        native = self._native()
        if native is None:
            return None
        box = {"val": None}

        def _wrapped():
            box["val"] = fn()

        try:
            from System import Action

            if native.InvokeRequired:
                native.Invoke(Action(_wrapped))
            else:
                _wrapped()
            return box["val"]
        except Exception:
            return None

    def is_desktop(self) -> bool:
        return True

    def get_platform(self) -> str:
        """Lets the frontend distinguish Windows (custom frameless chrome) from macOS (native titlebar)."""
        if sys.platform == "darwin":
            return "darwin"
        if sys.platform.startswith("win"):
            return "win32"
        return sys.platform or "linux"

    def is_maximized(self) -> bool:
        if sys.platform == "darwin":
            win = self._state.get("window")
            native = getattr(win, "native", None) if win is not None else None
            try:
                return bool(native.isZoomed()) if native is not None else False
            except Exception:
                return False
        if not sys.platform.startswith("win"):
            return False

        def _check():
            native = self._native()
            if native is None:
                return False
            import System.Windows.Forms as WinForms

            return native.WindowState == WinForms.FormWindowState.Maximized

        return bool(self._invoke_sync(_check))

    def minimize(self) -> bool:
        win = self._state.get("window")
        if win is not None:
            try:
                win.minimize()
                return True
            except Exception:
                pass
        return False

    def toggle_maximize(self) -> bool:
        if sys.platform == "darwin":
            # macOS uses the native green zoom button; JS window controls are hidden.
            return False
        if not sys.platform.startswith("win"):
            win = self._state.get("window")
            if win is not None:
                win.maximize()
            return True

        def _toggle():
            native = self._native()
            if native is None:
                return False
            import System.Windows.Forms as WinForms

            hwnd = native.Handle.ToInt32()
            if native.WindowState == WinForms.FormWindowState.Maximized:
                native.WindowState = WinForms.FormWindowState.Normal
                _set_win11_corners(hwnd, True)
                return False
            self._sync_maximized_bounds(native)
            native.WindowState = WinForms.FormWindowState.Maximized
            _set_win11_corners(hwnd, False)
            return True

        return bool(self._invoke_sync(_toggle))

    def close(self) -> bool:
        win = self._state.get("window")
        if self._state.get("tray_ready") and win is not None:
            try:
                win.hide()
                return True
            except Exception:
                pass
        threading.Thread(target=self._shutdown, daemon=True).start()
        return True

    def quit_app(self) -> bool:
        threading.Thread(target=self._shutdown, daemon=True).start()
        return True

    def start_drag(self) -> bool:
        if not sys.platform.startswith("win"):
            return False

        def _do():
            native = self._native()
            if native is None:
                return
            self._sync_maximized_bounds(native)
            hwnd = native.Handle.ToInt32()
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.SendMessageW(hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, 0)

        return self._begin_invoke(_do)

    def start_resize(self, direction: str) -> bool:
        if not sys.platform.startswith("win"):
            return False
        ht = _HIT_MAP.get(str(direction or "").lower())
        if not ht:
            return False

        def _do():
            native = self._native()
            if native is None:
                return
            import System.Windows.Forms as WinForms

            if native.WindowState == WinForms.FormWindowState.Maximized:
                return
            hwnd = native.Handle.ToInt32()
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.SendMessageW(hwnd, _WM_NCLBUTTONDOWN, ht, 0)

        return self._begin_invoke(_do)

    def set_theme(self, theme: str) -> bool:
        if sys.platform == "darwin":
            is_light = str(theme).lower() == "light"
            color_hex = "#f5f7fb" if is_light else "#090b10"
            try:
                r = int(color_hex[1:3], 16) / 255.0
                g = int(color_hex[3:5], 16) / 255.0
                b = int(color_hex[5:7], 16) / 255.0
                win = self._state.get("window")
                native = getattr(win, "native", None) if win is not None else None
                if native is None:
                    return False
                from AppKit import NSAppearance, NSAppearanceNameAqua, NSAppearanceNameDarkAqua, NSColor
                from PyObjCTools import AppHelper

                color = NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 1.0)
                # Match the native titlebar / traffic-light appearance to the in-page theme.
                appearance = NSAppearance.appearanceNamed_(
                    NSAppearanceNameAqua if is_light else NSAppearanceNameDarkAqua
                )

                def _apply():
                    native.setBackgroundColor_(color)
                    if appearance is not None:
                        native.setAppearance_(appearance)

                AppHelper.callAfter(_apply)
                return True
            except Exception:
                return False
        if not sys.platform.startswith("win"):
            return False
        color_hex = "#f5f7fb" if str(theme).lower() == "light" else "#090b10"

        def _apply():
            native = self._native()
            if native is None:
                return
            from System.Drawing import ColorTranslator

            native.BackColor = ColorTranslator.FromHtml(color_hex)

        return self._begin_invoke(_apply)


def main() -> int:
    is_mac = sys.platform == "darwin"
    preferred_port = int(os.environ.get("VCA_PORT", "7800"))
    mutex_name = os.environ.get("VCA_MUTEX_NAME", "Local\\VideoHotSingleInstance")
    _mutex, already_running = _acquire_single_instance_mutex(mutex_name)
    if already_running:
        if _ping_existing_instance(preferred_port):
            return 0
        _launch_edge_app_fallback(f"http://127.0.0.1:{preferred_port}/")
        return 0

    port = _pick_port(preferred_port)
    os.environ["VCA_PORT"] = str(port)

    import server  # noqa: E402
    from werkzeug.serving import make_server  # noqa: E402

    server.PORT = port
    httpd = make_server("127.0.0.1", port, server.app, threaded=True)
    srv_thread = threading.Thread(target=httpd.serve_forever, name="vca-http", daemon=True)
    srv_thread.start()

    base_url = f"http://127.0.0.1:{port}/"
    _wait_ready(f"http://127.0.0.1:{port}/api/app/info", timeout=15.0)

    state = {"window": None, "tray": None, "quitting": False, "tray_ready": False}

    def show_window():
        win = state["window"]
        if win is not None:
            try:
                win.show()
                win.restore()
            except Exception:
                pass
        else:
            _launch_edge_app_fallback(base_url)

    def shutdown_all():
        if state["quitting"]:
            return
        state["quitting"] = True
        try:
            import asr_worker
            asr_worker.WORKER.stop()
        except Exception:
            pass
        try:
            import radar_scheduler
            radar_scheduler._STOP_EVENT.set()
        except Exception:
            pass
        win = state["window"]
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        tray = state["tray"]
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        try:
            httpd.shutdown()
        except Exception:
            pass

    server.set_desktop_focus_callback(show_window)
    server.set_desktop_quit_callback(shutdown_all)

    if "--server-only" in sys.argv:
        try:
            while not state["quitting"]:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            shutdown_all()
        return 0

    # Start built-in scheduled radar monitor loop so Auto Radar rules actually run while minimized to tray.
    try:
        if hasattr(server.app, "_vca_start_radar"):
            server.app._vca_start_radar()
    except Exception:
        pass

    # Warm up WeChat Channels helper in background only if desktop WeChat is already open
    # so users don't get hit with an unnecessary UAC prompt on launch when WeChat isn't running.
    # On macOS starting the helper needs an admin password dialog, so only start it on demand
    # (settings -> 检查视频号连接, or when a Channels sync/search needs it).
    try:
        if not is_mac:
            import accounts as _accounts
            _accounts.trigger_wx_helper_async(force=False, only_if_wechat_running=True)
    except Exception:
        pass

    # Start Windows System Tray icon if pystray + Pillow are available.
    # On macOS pystray would compete with pywebview for the main run loop, so the app
    # uses the standard macOS behaviour instead: closing the window quits cleanly.
    tray_ready = False
    if not is_mac:
        try:
            import pystray

            menu = pystray.Menu(
                pystray.MenuItem("打开主窗口", lambda icon, item: show_window(), default=True),
                pystray.MenuItem("在浏览器中打开", lambda icon, item: webbrowser.open(base_url)),
                pystray.MenuItem("打开数据目录", lambda icon, item: _open_folder(app_paths.data_dir())),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(f"退出 {APP_NAME}", lambda icon, item: shutdown_all()),
            )
            tray_icon = pystray.Icon(
                "videohot",
                _load_tray_image(),
                f"{APP_DISPLAY_NAME} v{APP_VERSION}",
                menu,
            )
            state["tray"] = tray_icon
            threading.Thread(target=tray_icon.run, name="vca-tray", daemon=True).start()
            tray_ready = True
            state["tray_ready"] = True
        except Exception:
            tray_ready = False
            state["tray_ready"] = False

    # Prefer native frameless Edge WebView2 desktop window via pywebview
    use_browser_only = "--browser" in sys.argv or os.environ.get("VCA_BROWSER_MODE") == "1"
    if not use_browser_only:
        try:
            import webview

            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
            webview.settings["ALLOW_DOWNLOADS"] = True

            window_api = _DesktopWindowApi(state, shutdown_all)
            win_state_path = app_paths.data_dir() / "window-state.json"
            geom = _resolve_window_geometry(
                _load_window_state(win_state_path),
                _primary_work_area_and_scale(),
                _all_monitor_work_areas(),
            )
            save_lock = threading.Lock()
            save_timer = {"t": None}

            def _capture_and_save_bounds():
                win_obj = state.get("window")
                if win_obj is None:
                    return
                try:
                    native = getattr(win_obj, "native", None)
                    if native is not None and sys.platform.startswith("win"):
                        def _read():
                            import System.Windows.Forms as WinForms
                            is_max = native.WindowState == WinForms.FormWindowState.Maximized
                            is_min = native.WindowState == WinForms.FormWindowState.Minimized
                            if is_min:
                                return None
                            rect = native.RestoreBounds if is_max else native.Bounds
                            return {
                                "x": int(rect.X),
                                "y": int(rect.Y),
                                "width": int(rect.Width),
                                "height": int(rect.Height),
                                "maximized": bool(is_max),
                            }
                        snap = window_api._invoke_sync(_read)
                        if isinstance(snap, dict) and snap.get("width", 0) >= 400 and snap.get("height", 0) >= 300:
                            _save_window_state(win_state_path, snap)
                except Exception:
                    pass

            def _schedule_save_bounds(*_args):
                with save_lock:
                    old = save_timer["t"]
                    if old is not None:
                        old.cancel()
                    t = threading.Timer(0.45, _capture_and_save_bounds)
                    t.daemon = True
                    save_timer["t"] = t
                    t.start()

            win_kwargs = dict(
                width=geom["width"],
                height=geom["height"],
                min_size=(geom["min_width"], geom["min_height"]),
                easy_drag=False,
                shadow=True,
                text_select=True,
                background_color="#090b10",
                js_api=window_api,
            )
            if is_mac:
                # macOS keeps the native titlebar (traffic lights + drag + resize); the
                # in-page titlebar turns into a plain toolbar via the `is-mac-app` class.
                win_kwargs["frameless"] = False
            else:
                win_kwargs.update(x=geom["x"], y=geom["y"], frameless=True)
            win = webview.create_window(APP_DISPLAY_NAME, base_url, **win_kwargs)
            state["window"] = win

            def on_shown():
                native = getattr(win, "native", None)
                if native is not None and sys.platform.startswith("win"):
                    try:
                        window_api._sync_maximized_bounds(native)
                        _set_win11_corners(native.Handle.ToInt32(), True)
                        if geom["maximized"]:
                            window_api.toggle_maximize()
                    except Exception:
                        pass

            def on_maximized():
                native = getattr(win, "native", None)
                if native is not None and sys.platform.startswith("win"):
                    try:
                        _set_win11_corners(native.Handle.ToInt32(), False)
                    except Exception:
                        pass
                try:
                    win.evaluate_js("window.__vcaDesktopState && window.__vcaDesktopState({maximized:true})")
                except Exception:
                    pass
                _schedule_save_bounds()

            def on_restored():
                native = getattr(win, "native", None)
                if native is not None and sys.platform.startswith("win"):
                    try:
                        _set_win11_corners(native.Handle.ToInt32(), True)
                    except Exception:
                        pass
                try:
                    win.evaluate_js("window.__vcaDesktopState && window.__vcaDesktopState({maximized:false})")
                except Exception:
                    pass
                _schedule_save_bounds()

            def on_closing():
                _capture_and_save_bounds()
                if not state["quitting"] and tray_ready:
                    try:
                        win.hide()
                    except Exception:
                        pass
                    return False  # Minimize to tray instead of killing background jobs
                return True

            win.events.shown += on_shown
            win.events.closing += on_closing
            if not is_mac:
                win.events.resized += _schedule_save_bounds
                win.events.moved += _schedule_save_bounds
                win.events.maximized += on_maximized
                win.events.restored += on_restored
            gui_backend = "edgechromium" if sys.platform.startswith("win") else None
            storage_path = app_paths.data_dir() / "webview-cache"
            storage_path.mkdir(parents=True, exist_ok=True)
            webview.start(
                gui=gui_backend,
                private_mode=False,
                storage_path=str(storage_path),
            )
            shutdown_all()
            return 0
        except Exception as exc:
            try:
                import traceback
                log_path = app_paths.data_dir() / "desktop.log"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"[webview fallback] {exc}\n{traceback.format_exc()}\n")
            except Exception:
                pass

    # Fallback: frameless Edge/Chrome app window + tray loop
    _launch_edge_app_fallback(base_url)
    try:
        while not state["quitting"]:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        shutdown_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
