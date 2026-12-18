# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir spec for Windows and macOS."""
import os
import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
WEBAPP = ROOT / "webapp"
ICON = ROOT / "packaging" / "icon.ico"
MAC = sys.platform == "darwin"
binaries = []

sys.path.insert(0, str(WEBAPP))
from app_meta import APP_DISPLAY_NAME, APP_NAME, APP_VERSION, GITHUB_REPO

VERSION = os.environ.get("VIDEOHOT_VERSION") or APP_VERSION
if not MAC:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )
    _nums = [int(n) for n in re.findall(r"\d+", VERSION)[:4]]
    VERSION_TUPLE = tuple(_nums + [0] * (4 - len(_nums)))
    VERSION_INFO = VSVersionInfo(
        ffi=FixedFileInfo(filevers=VERSION_TUPLE, prodvers=VERSION_TUPLE),
        kids=[
            StringFileInfo([StringTable("080404b0", [
                StringStruct("CompanyName", "VideoHot Open Source"),
                StringStruct("FileDescription", f"{APP_DISPLAY_NAME} 视频号/抖音内容分析桌面客户端"),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", APP_NAME),
                StringStruct("LegalCopyright", "Copyright (c) 2026 konlu. MIT License."),
                StringStruct("OriginalFilename", f"{APP_NAME}.exe"),
                StringStruct("ProductName", APP_DISPLAY_NAME),
                StringStruct("ProductVersion", VERSION),
                StringStruct("Comments", f"https://github.com/{GITHUB_REPO}"),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0804, 1200])]),
        ],
    )

data_packages = ["f2", "playwright", "yt_dlp_ejs"]
module_packages = ["yt_dlp", "yt_dlp_ejs", "f2", "playwright"]
datas = [
    (str(WEBAPP / "workspace.html"), "webapp"),
    (str(WEBAPP / "workspace.css"), "webapp"),
    (str(WEBAPP / "design.css"), "webapp"),
    (str(WEBAPP / "design.js"), "webapp"),
    (str(WEBAPP / "collector.css"), "webapp"),
    (str(WEBAPP / "integration.js"), "webapp"),
    (str(WEBAPP / "motion.js"), "webapp"),
    (str(WEBAPP / "brand.svg"), "webapp"),
    (str(WEBAPP / "asr_daemon.mjs"), "webapp"),
    (str(WEBAPP / "config.example.json"), "webapp"),
    (str(WEBAPP / "js"), "webapp/js"),
    (str(ROOT / "scripts"), "scripts"),
    (str(ROOT / "references"), "references"),
]
if MAC:
    import platform
    import playwright
    stage = ROOT / "build" / "macos" / platform.machine()
    runtime = stage / "runtime"
    ICON = stage / "VideoHot.icns"
    datas += [
        (str(WEBAPP / "wx_helper_assets"), "webapp/wx_helper_assets"),
        (str(runtime / "models"), "runtime/models"),
        (str(runtime / "ffmpeg/LICENSE"), "runtime/ffmpeg"),
        (str(ROOT / "LICENSE"), "."),
        (str(ROOT / "THIRD_PARTY_LICENSES.md"), "."),
    ]
    module_packages += ["cryptography"]
    binaries += [(str(runtime / "ffmpeg" / tool), "runtime/ffmpeg") for tool in ("ffmpeg", "ffprobe")]
    binaries.append((str(Path(playwright.__file__).parent / "driver/node"), "playwright/driver"))
    for path in (runtime / "local-asr").rglob("*"):
        if path.is_file() and path.name != ".package-lock.json":
            files = binaries if path.suffix in (".node", ".dylib") else datas
            files.append((str(path), str(path.parent.relative_to(stage))))
else:
    datas.append((str(WEBAPP / "start_wx_channel.ps1"), "webapp"))
    if ICON.is_file():
        datas.append((str(ICON), "packaging"))
    data_packages += ["webview", "pythonnet", "clr_loader"]
    module_packages += ["clr_loader", "pythonnet"]

for pkg in data_packages:
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

hiddenimports = [
    "app_meta", "app_paths", "server", "accounts", "analytics", "asr_worker",
    "channels_intel", "commerce_ai", "douyin_browser", "douyin_fetch", "env_setup",
    "job_runner", "library_assets", "library_db", "llm", "local_asr", "media_store",
    "notes", "radar_scheduler", "sync_policy", "transcripts", "updater", "vca_batch",
    "mcp_server", "providers", "providers.base", "providers.channels", "providers.douyin",
    "bottle", "proxy_tools", "pysrt",
]
if MAC:
    hiddenimports += [
        "macos_app", "wechat_finder", "wx_helper_macos",
        "webview.platforms.cocoa", "AppKit", "WebKit", "PyObjCTools.AppHelper",
    ]
else:
    hiddenimports += [
        "wechat_finder", "win_process", "wx_launch", "pystray._win32",
        "webview.platforms.edgechromium", "webview.platforms.winforms",
        "clr", "pythonnet", "clr_loader",
    ]

for pkg in module_packages:
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

a = Analysis(
    [str(ROOT / "desktop_app.py")],
    pathex=[str(ROOT), str(WEBAPP)] + ([str(ROOT / "scripts")] if MAC else []),
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "scipy", "pandas", "pytest",
        "torch", "torchvision", "torchaudio", "funasr", "modelscope",
        "whisper", "tensorflow", "onnxruntime", "IPython", "jupyter", "notebook",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="VideoHot", debug=False,
    bootloader_ignore_signals=False, strip=False, upx=False, console=False,
    disable_windowed_traceback=not MAC, icon=str(ICON) if ICON.is_file() else None,
    version=None if MAC else VERSION_INFO,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, upx_exclude=[], name="VideoHot")

if MAC:
    app = BUNDLE(
        coll, name="VideoHot.app", icon=str(ICON),
        bundle_identifier="io.github.konlu.videohot.macos", version=VERSION,
        info_plist={
            "CFBundleDisplayName": APP_DISPLAY_NAME,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": os.environ.get("MACOSX_DEPLOYMENT_TARGET", "14.0"),
            "CFBundleDevelopmentRegion": "zh_CN",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
            # Packaged Python may not find a usable CA bundle; point stdlib ssl/http.client
            # (used by the Channels helper to reach upstream) at the macOS system roots.
            "LSEnvironment": {"SSL_CERT_FILE": "/etc/ssl/cert.pem"},
        },
    )
