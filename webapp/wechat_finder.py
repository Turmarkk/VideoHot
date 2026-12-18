"""Detect and switch off WeChat 4.2+ native Channels (LiteApp) takeover that hides the page from wx_channel.

WeChat 4.2 renders 视频号 natively when engineConfig.json has featureSwitch.handleFinder=true, so the
channels.weixin.qq.com page never loads and wx_channel cannot inject. Setting it to false restores the web page.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

BACKUP_SUFFIX = '.wx-channel.bak'
_CONFIG_GLOB = '*/xworker/liteapp/local/packages/*/engineConfig/*/dist/engineConfig.json'
_MAC_CONFIG_ROOT = Path('Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium/users')
_SWITCH_ON = re.compile(r'("handleFinder"\s*:\s*)true\b')
_CACHE_TTL = 5.0
_cache = {'at': 0.0, 'root': None, 'value': None}

WECHAT_RUNNING_MESSAGE = ('电脑微信仍在运行。请完全退出微信（macOS 按 ⌘Q；Windows 在屏幕右下角托盘右键微信图标选择「退出微信」，'
                          '只关闭窗口不算退出），然后再点「一键修复视频号」。')


class WeChatRunning(RuntimeError):
    pass


def config_root():
    if sys.platform == 'darwin':
        return Path.home() / _MAC_CONFIG_ROOT
    appdata = os.environ.get('APPDATA')
    return Path(appdata) / 'Tencent' / 'xwechat' / 'radium' / 'users' if appdata else None


def find_configs(root=None) -> list:
    root = root or config_root()
    if not root or not Path(root).is_dir():
        return []
    return sorted(Path(root).glob(_CONFIG_GLOB))


def _load(path: Path):
    raw = path.read_bytes()
    text = raw.decode('utf-8-sig')
    return text, json.loads(text), raw.startswith(b'\xef\xbb\xbf')


def handle_finder(path: Path):
    """Return featureSwitch.handleFinder as bool, or None when absent or unreadable."""
    try:
        _, data, _ = _load(Path(path))
    except (OSError, ValueError):
        return None
    switches = data.get('featureSwitch') if isinstance(data, dict) else None
    value = switches.get('handleFinder') if isinstance(switches, dict) else None
    return value if isinstance(value, bool) else None


def finder_status(root=None, *, use_cache: bool = True) -> dict:
    """mode: native (some account renders Channels natively), web (all switched off) or unknown (no config)."""
    now = time.monotonic()
    cached = _cache['value']
    if use_cache and cached is not None and _cache['root'] == root and now - _cache['at'] < _CACHE_TTL:
        return {**cached, 'native_configs': list(cached['native_configs'])}
    configs = find_configs(root)
    native = [str(p) for p in configs if handle_finder(p) is True]
    value = {
        'mode': 'native' if native else ('web' if configs else 'unknown'),
        'configs': len(configs),
        'native_configs': native,
    }
    _cache.update(at=now, root=root, value=value)
    return {**value, 'native_configs': list(native)}


def personal_wechat_running():
    """True while personal WeChat or its WeChatAppEx children run; WeCom (企业微信) WeChatAppEx is ignored."""
    if sys.platform == 'darwin':
        for name in ('WeChat', 'WeChatAppEx'):
            try:
                res = subprocess.run(['/usr/bin/pgrep', '-x', name], capture_output=True, timeout=1.0)
            except Exception:
                return None
            if res.returncode == 0:
                return True
        return False
    if not sys.platform.startswith('win'):
        return None
    try:
        import win_process
        for pid, name in win_process.processes():
            if name in ('weixin.exe', 'wechat.exe'):
                return True
            if name == 'wechatappex.exe':
                path = win_process.image_path(pid).lower()
                if not path or '\\wxwork\\' not in path:
                    return True
        return False
    except Exception:
        return None


def _switch_file(path: Path):
    text, data, bom = _load(path)
    patched_text, count = _SWITCH_ON.subn(r'\1false', text)
    if count != 1:
        raise ValueError('未找到唯一的 handleFinder 开关，已跳过')
    data['featureSwitch']['handleFinder'] = False
    if json.loads(patched_text) != data:
        raise ValueError('配置结构与预期不符，已跳过')
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.exists():
        shutil.copy2(path, backup)
    tmp = path.with_name(path.name + '.videohot-tmp')
    tmp.write_bytes((b'\xef\xbb\xbf' if bom else b'') + patched_text.encode('utf-8'))
    os.replace(tmp, path)


def switch_to_web(root=None, *, wechat_running=None) -> dict:
    """Back up and set handleFinder=false in every account config; refuses while personal WeChat runs."""
    running = personal_wechat_running() if wechat_running is None else wechat_running
    if running is not False:
        raise WeChatRunning(WECHAT_RUNNING_MESSAGE)
    changed, failed = [], []
    for path in find_configs(root):
        if handle_finder(path) is not True:
            continue
        try:
            _switch_file(path)
            changed.append(str(path))
        except (OSError, ValueError) as e:
            failed.append({'path': str(path), 'error': str(e)})
    _cache['value'] = None
    return {**finder_status(root, use_cache=False), 'changed': changed, 'failed': failed}
