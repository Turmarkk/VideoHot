"""Centralized resource, writable data directory, and bundled runtime resolver.

Design:
- In source/dev mode (not frozen):
  * Code/assets live inside the repository (`APP_ROOT`, `WEBAPP_DIR`).
  * Writable user data defaults to `VCA_DATA_DIR` if set, otherwise `WEBAPP_DIR`
    so existing development scripts and unit tests behave identically.
- In frozen desktop client mode (`sys.frozen` / PyInstaller):
  * Code/assets live in `sys._MEIPASS` (`APP_ROOT`).
  * Executable directory is `Path(sys.executable).resolve().parent` (`EXE_DIR`).
  * Portable mode: if `VCA_DATA_DIR` is unset and `(EXE_DIR / 'portable.flag')`
    or `(EXE_DIR / 'data')` exists, user data lives in `EXE_DIR / 'data'`.
  * Installed mode: user data lives in `%APPDATA%\\VideoHot` (Windows)
    or `~/.local/share/videohot` (POSIX) so installing into
    `C:\\Program Files` works without admin write permissions and upgrades never
    overwrite user databases, cookies, or config.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

APP_DIR_NAME = "VideoHot"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    if is_frozen() and getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS).resolve()
    return Path(__file__).resolve().parent.parent


def exe_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return app_root()


def webapp_dir() -> Path:
    return app_root() / "webapp"


def is_portable_mode() -> bool:
    if not is_frozen():
        return False
    ed = exe_dir()
    return (ed / "portable.flag").is_file() or (ed / "data").is_dir()


def data_dir() -> Path:
    env_dir = os.environ.get("VCA_DATA_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p
    if is_frozen():
        if is_portable_mode():
            p = exe_dir() / "data"
        elif sys.platform.startswith("win"):
            base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            p = base / APP_DIR_NAME
        elif sys.platform == "darwin":
            p = Path.home() / "Library" / "Application Support" / APP_DIR_NAME
        else:
            base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
            p = base / "videohot"
        p.mkdir(parents=True, exist_ok=True)
        return p
    return webapp_dir()


def runtime_roots() -> list[Path]:
    roots = []
    candidates = [exe_dir() / "runtime", app_root() / "runtime"]
    if is_frozen() and sys.platform == "darwin":
        # In a macOS .app bundle Contents/MacOS is reserved for code; runtime tools
        # (node, ffmpeg, local-asr, models) live under Contents/Resources instead.
        candidates.append(exe_dir().parent / "Resources" / "runtime")
    for candidate in candidates:
        if candidate.is_dir() and candidate not in roots:
            roots.append(candidate)
    return roots


def resolve_ffmpeg() -> str:
    exe_name = "ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg"
    for rt in runtime_roots():
        for cand in (rt / "ffmpeg" / exe_name, rt / "ffmpeg" / "bin" / exe_name, rt / "bin" / exe_name):
            if cand.is_file():
                return str(cand)
    return shutil.which("ffmpeg") or "ffmpeg"


def resolve_node() -> str:
    exe_name = "node.exe" if sys.platform.startswith("win") else "node"
    for rt in runtime_roots():
        for cand in (rt / "node" / exe_name, rt / "bin" / exe_name):
            if cand.is_file():
                return str(cand)
    return shutil.which("node") or "node"


def resolve_local_asr_dir() -> Path:
    for rt in runtime_roots():
        cand = rt / "local-asr"
        if (cand / "node_modules").is_dir():
            return cand
    return app_root() / "tools" / "local-asr"


def resolve_models_dir() -> Path:
    env_dir = os.environ.get("VCA_ASR_MODELS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    data_models = data_dir() / "models"
    if data_models.is_dir() and any(data_models.iterdir()):
        return data_models
    for rt in runtime_roots():
        rt_models = rt / "models"
        if rt_models.is_dir() and any(rt_models.iterdir()):
            return rt_models
    return Path.home() / ".coli" / "models"


def resolve_wx_helper() -> Path:
    if sys.platform == "darwin":
        # macOS engine is wx_channels_download (ltaoo/wx_channels_download);
        # wx_channel.exe itself is Windows-only.
        override = os.environ.get("VCA_WX_MAC_HELPER", "").strip()
        if override:
            return Path(override).expanduser().resolve()
        exe_name = "wx_video_download"
        for rt in runtime_roots():
            for sub in ("wx_mac", "wx_channel"):
                cand = rt / sub / exe_name
                if cand.is_file():
                    return cand
        tools = app_root() / "tools"
        for cand in (tools / "wx_mac" / exe_name, tools / "wx_channel" / exe_name):
            if cand.is_file():
                return cand
        return tools / "wx_mac" / exe_name
    exe_name = "wx_channel.exe" if sys.platform.startswith("win") else "wx_channel"
    for rt in runtime_roots():
        for cand in (rt / "wx_channel" / exe_name, rt / "wx_channel" / "app" / exe_name):
            if cand.is_file():
                return cand
    tools = app_root() / "tools"
    if tools.is_dir():
        for base in sorted(tools.glob("wx_channel-*"), reverse=True):
            for cand in (base / "app" / exe_name, base / exe_name):
                if cand.is_file():
                    return cand
    return app_root() / "tools" / "wx_channel" / "app" / exe_name


def custom_media_dir() -> Path | None:
    env_dir = os.environ.get("VCA_MEDIA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    try:
        cfg_file = data_dir() / "config.json"
        if cfg_file.is_file():
            raw = str((json.loads(cfg_file.read_text(encoding="utf-8")) or {}).get("media_dir") or "").strip()
            if raw:
                return Path(raw).expanduser().resolve()
    except Exception:
        pass
    return None


def media_base_dir() -> Path:
    custom = custom_media_dir()
    if custom is not None:
        return custom
    return data_dir()


def work_media_dir() -> Path:
    return media_base_dir() / "downloaded-media"


def media_temp_dir() -> Path:
    return media_base_dir() / "media-temp"


def wx_downloads_dir() -> Path:
    custom = custom_media_dir()
    if custom is not None:
        return custom / "wx-downloads"
    if is_frozen() or sys.platform == "darwin":
        # macOS helper runs from the app bundle; never write downloads inside it.
        return data_dir() / "wx-downloads"
    helper_dir = resolve_wx_helper().parent
    if helper_dir.is_dir():
        return helper_dir / "downloads"
    return data_dir() / "wx-downloads"


def video_library_dir() -> Path:
    env_lib = os.environ.get("VCA_LIB", "").strip()
    if env_lib:
        return Path(env_lib).expanduser().resolve()
    custom = custom_media_dir()
    if custom is not None:
        return custom / "video-library"
    if is_frozen():
        return data_dir() / "video-library"
    return (app_root().parent / "video-library").resolve()


def inject_bundled_path() -> None:
    """Prepend bundled ffmpeg and node folders to PATH for child subprocesses."""
    extra = []
    for rt in runtime_roots():
        for sub in (rt / "ffmpeg", rt / "ffmpeg" / "bin", rt / "node", rt / "bin"):
            if sub.is_dir():
                s = str(sub)
                if s not in extra:
                    extra.append(s)
    if not extra:
        return
    current = os.environ.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    merged = [p for p in extra if p not in parts] + parts
    os.environ["PATH"] = os.pathsep.join(merged)
    if "VCA_ASR_MODELS_DIR" not in os.environ:
        models = resolve_models_dir()
        if models.is_dir():
            os.environ["VCA_ASR_MODELS_DIR"] = str(models)
