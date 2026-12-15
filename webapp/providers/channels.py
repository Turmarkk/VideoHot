"""WeChat Channels PlatformProvider backed by local wx_channel helper."""
import ctypes
from ctypes import wintypes
import random
import socket
import sys
import time
from urllib.parse import urlparse
import requests

from .base import PlatformProvider

_WECHAT_EXE_NAMES = frozenset({'wechat.exe', 'weixin.exe', 'wechatappex.exe'})


def is_wechat_running():
    """Fast, zero-subprocess check for whether desktop WeChat is running on Windows."""
    import wx_mac
    if wx_mac.is_mac():
        return wx_mac.is_wechat_running()
    if not sys.platform.startswith('win'):
        return None
    try:
        TH32CS_SNAPPROCESS = 0x00000002

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ('dwSize', wintypes.DWORD),
                ('cntUsage', wintypes.DWORD),
                ('th32ProcessID', wintypes.DWORD),
                ('th32DefaultHeapID', ctypes.c_void_p),
                ('th32ModuleID', wintypes.DWORD),
                ('cntThreads', wintypes.DWORD),
                ('th32ParentProcessID', wintypes.DWORD),
                ('pcPriClassBase', ctypes.c_long),
                ('dwFlags', wintypes.DWORD),
                ('szExeFile', wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == wintypes.HANDLE(-1).value:
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if str(entry.szExeFile or '').lower() in _WECHAT_EXE_NAMES:
                    return True
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
            return False
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return None


def inspect_wx_live_clients(data: dict) -> dict:
    """Distinguish truly live & fresh WeChat Channels pages from stale/closed sockets."""
    if not isinstance(data, dict):
        return {'live': 0, 'stale': 0, 'wechat_running': is_wechat_running()}

    client_list = data.get('client_list')
    if isinstance(client_list, list):
        fresh_list = [c for c in client_list if isinstance(c, dict) and c.get('fresh') is True]
        live = len(fresh_list)
        if data.get('search_ready_clients') is not None:
            live = min(live, int(data.get('search_ready_clients') or 0))
        stale = max(0, len(client_list) - live)
    elif 'fresh_clients' in data:
        live = int(data.get('fresh_clients') or 0)
        if data.get('search_ready_clients') is not None:
            live = min(live, int(data.get('search_ready_clients') or 0))
        total_seen = int(data.get('ready_clients') or data.get('clients') or 0)
        stale = max(0, total_seen - live)
    else:
        live = int(data.get('search_ready_clients') or 0)
        stale = max(0, int(data.get('ready_clients') or 0) - live)

    wechat_running = is_wechat_running()
    if wechat_running is False:
        # WeChat desktop is not running at all; any reported client is a stale ghost socket.
        stale += live
        live = 0

    return {'live': live, 'stale': stale, 'wechat_running': wechat_running}


def _is_local_port_open(url: str, timeout: float = 0.2) -> bool:
    """Fast TCP probe to avoid 1-2s Windows connection-refused retries when helper is down."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname or '127.0.0.1'
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_channels_status(cfg: dict, *, timeout: float = 0.8) -> dict:
    """Single authoritative fast probe shared by /api/health and /api/library/connection."""
    import wx_mac
    if wx_mac.is_mac():
        return wx_mac.probe_channels_status(cfg, timeout=timeout)
    wx_api = str((cfg or {}).get('wx_api') or 'http://127.0.0.1:2026').rstrip('/')
    headers = {'X-Local-Auth': (cfg or {}).get('wx_token', '')}
    wechat_running = is_wechat_running()

    if not _is_local_port_open(wx_api, timeout=0.2):
        if wechat_running is False:
            summary = '未检测到电脑微信运行'
            hint = '请先打开电脑微信并点开「视频号」，开启后将自动连接'
            message = '未检测到电脑微信运行；请先打开电脑微信并点开「视频号」窗口'
        else:
            summary = '视频号助手未启动或正在初始化'
            hint = '请确认 Windows 授权提示已点击「是」，并打开电脑微信「视频号」窗口'
            message = '视频号助手尚未就绪；请点击「检查视频号连接」或确认系统授权提示已通过'
        health_item = {
            'key': 'channels',
            'label': '微信视频号助手',
            'status': 'warn',
            'summary': summary,
            'hint': hint,
            'connection_message': message,
        }
        return {
            'listening': False,
            'live_clients': 0,
            'stale_clients': 0,
            'wechat_running': wechat_running,
            'search_ready_clients': 0,
            'message': message,
            'health_item': health_item,
            'raw': {},
        }

    try:
        resp = requests.get(wx_api + '/api/channels/status', headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get('data', payload) if isinstance(payload, dict) else {}
        if isinstance(data, dict) and isinstance(data.get('data'), dict):
            data = data['data']
        if not isinstance(data, dict):
            data = {}
    except Exception:
        message = '视频号助手响应超时，正在重试连接…'
        health_item = {
            'key': 'channels',
            'label': '微信视频号助手',
            'status': 'warn',
            'summary': '视频号助手响应缓慢，正在等待就绪',
            'hint': '请确认电脑微信已打开「视频号」窗口，稍后将自动重连',
            'connection_message': message,
        }
        return {
            'listening': True,
            'live_clients': 0,
            'stale_clients': 0,
            'wechat_running': wechat_running,
            'search_ready_clients': 0,
            'message': message,
            'health_item': health_item,
            'raw': {},
        }

    state = inspect_wx_live_clients(data)
    injection = data.get('runtime', {}).get('injection', {}) if isinstance(data.get('runtime'), dict) else {}
    live = int(state['live'])
    stale = int(state['stale'])
    wx_running = state['wechat_running']

    if live > 0:
        message = f'视频号已连接（{live} 个活跃页面），可以搜索账号'
        health_item = {
            'key': 'channels',
            'label': '微信视频号助手',
            'status': 'ok',
            'summary': f'视频号已连接（{live} 个活跃页面）',
            'hint': '',
            'connection_message': message,
        }
    elif injection.get('started') is False:
        message = '助手缺少运行权限，请重新启动项目并确认 Windows 授权提示'
        health_item = {
            'key': 'channels',
            'label': '微信视频号助手',
            'status': 'warn',
            'summary': '助手缺少运行权限',
            'hint': '请重启应用并在 Windows 系统授权提示中点击「是」',
            'connection_message': message,
        }
    elif wx_running is False:
        message = '未检测到电脑微信运行；请先打开电脑微信并点开「视频号」窗口'
        health_item = {
            'key': 'channels',
            'label': '微信视频号助手',
            'status': 'warn',
            'summary': '助手已就绪，未检测到电脑微信运行',
            'hint': '请先打开电脑微信并点开「视频号」，保持窗口开启后自动连接',
            'connection_message': message,
        }
    elif stale > 0:
        message = '视频号窗口已关闭或休眠；请在电脑微信中关闭后重新点开「视频号」窗口'
        health_item = {
            'key': 'channels',
            'label': '微信视频号助手',
            'status': 'warn',
            'summary': '助手已启动，视频号窗口已关闭或休眠',
            'hint': '请在电脑微信中关闭视频号窗口后重新点开「视频号」，并保持窗口开启后自动恢复连接',
            'connection_message': message,
        }
    else:
        message = '等待视频号连接；请在电脑微信中打开「视频号」并保持窗口开启'
        health_item = {
            'key': 'channels',
            'label': '微信视频号助手',
            'status': 'warn',
            'summary': '助手已启动，等待电脑微信打开视频号窗口',
            'hint': '请在电脑微信里点开「视频号」并保持开启；如已打开，请关闭视频号窗口后重新打开',
            'connection_message': message,
        }

    return {
        'listening': True,
        'live_clients': live,
        'stale_clients': stale,
        'wechat_running': wx_running,
        'search_ready_clients': live,
        'message': message,
        'health_item': health_item,
        'raw': data,
    }


class ChannelsProvider(PlatformProvider):
    platform = 'channels'
    label = '微信视频号'

    def check_health(self, cfg: dict) -> dict:
        res = probe_channels_status(cfg, timeout=0.8)
        item = dict(res['health_item'])
        if not res['listening']:
            try:
                import accounts
                if accounts.is_wx_helper_starting():
                    msg = '正在后台启动视频号助手，请确认系统授权提示并保持微信「视频号」窗口开启…'
                    item['summary'] = '正在启动视频号助手…'
                    item['connection_message'] = msg
            except Exception:
                pass
        return item

    def fetch_works(self, account: dict, cfg: dict, mode: str, known_ids: set,
                    max_pages, on_page) -> dict:
        import accounts
        from sync_policy import PagePolicy
        started = time.monotonic()
        marker, visited = '', set()
        policy = PagePolicy(mode, known_ids, max_pages)
        limit = policy.limit
        pages = 0
        for page in range(1, limit + 1):
            if time.monotonic() - started > 600:
                raise ValueError('同步超过 10 分钟，已保留已获取作品。')
            for attempt in range(3):
                try:
                    payload = accounts.wx('/api/channels/contact/feed/list', {
                        'username': account['remote_id'], 'next_marker': marker})
                    break
                except accounts.FeedRateLimit:
                    if attempt == 2:
                        raise
                    time.sleep(2 ** attempt + random.uniform(.35, .6))
            if not isinstance(payload, dict) or not isinstance(payload.get('object'), list):
                raise ValueError('视频号未返回有效作品列表，请重新打开电脑微信视频号。')
            if not payload['object']:
                return {'exhausted': not payload.get('lastBuffer'), 'pages': pages}
            pages += 1
            stop = on_page(payload['object'])
            marker = payload.get('lastBuffer')
            if not marker:
                return {'exhausted': True, 'pages': pages}
            if stop or (page == limit and (max_pages is not None or policy.mode == 'recent')):
                return {'exhausted': False, 'pages': pages}
            if marker in visited:
                raise ValueError('平台分页标记重复，已保留已获取作品。')
            visited.add(marker)
            if page < limit:
                time.sleep(random.uniform(.35, .6))
        raise ValueError('达到本次分页上限，已保留已获取作品。')

    def extract_media_candidates(self, item: dict, cfg: dict) -> dict:
        import transcripts
        raw = item.get('raw') or {}
        captions, audio = transcripts.candidates(raw)
        low_spec = transcripts.lowest_channels_spec(raw)
        return {'captions': captions, 'audio': audio, 'video': [], 'low_spec': low_spec}
