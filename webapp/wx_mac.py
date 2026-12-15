"""macOS WeChat Channels helper adapter (engine: wx_channels_download).

Windows VideoHot drives the bundled wx_channel.exe helper (``/api/channels/*``
plus ``/__wx_channels_api/*``). That project has no macOS build, so the macOS
app bundles `wx_channels_download <https://github.com/ltaoo/wx_channels_download>`_
as its Channels engine: a local MITM proxy + injected WebSocket bridge that
exposes an equivalent HTTP API on the same ``wx_api`` port (2022 by default).

NOTE: the engine's injected Channels page script defaults its WebSocket URL to
``ws://127.0.0.1:2022/ws/channels`` and the engine does not inject that URL as a
frontend variable, so the engine API port MUST be 2022 (unlike wx_channel's
2026) or ``/api/channels/status`` will stay ``available: false`` forever.

This module owns the macOS-specific pieces:
- helper config / admin launch (root is required to trust the local CA and to
  point the macOS system proxy at the helper);
- translation between VideoHot's wx_channel-style calls and the engine API;
- the download flow mapped onto ``/api/v1/download_task/*``.
"""
from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

import app_paths

DEFAULT_WX_API = 'http://127.0.0.1:2022'
DEFAULT_PROXY_PORT = 2023
NOT_CONNECTED_MESSAGE = (
    '电脑微信还没有可用的视频号页面。请在微信里点开「视频号」并保持窗口开启；'
    '如果已经开着，请关闭视频号窗口后重新打开。'
)
OFFLINE_MESSAGE = '无法启动视频号助手。请在弹出的系统窗口中输入管理员密码授权，或确认已安装视频号助手。'
BUSY_MESSAGE = '视频号页面正忙或响应超时，正在自动重试'

# ltaoo/wx_channels_download download_task status enum.
TASK_FINISHED = 5
TASK_FAILED = 6


class HelperOffline(RuntimeError):
    """The helper HTTP API could not be reached."""


class NotConnected(ValueError):
    """The helper is running but no active WeChat Channels page is connected."""


class RateLimited(ValueError):
    """The Channels page is busy / rate limited; callers may retry."""


def is_mac() -> bool:
    return sys.platform == 'darwin'


# ---------------------------------------------------------------------------
# Local detection helpers
# ---------------------------------------------------------------------------

def is_wechat_running():
    """Fast process-name probe for desktop WeChat on macOS (None when unknown)."""
    for name in ('WeChat', 'WeChatAppEx'):
        try:
            proc = subprocess.run(
                ['/usr/bin/pgrep', '-x', name],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5,
            )
        except Exception:
            return None
        if proc.returncode == 0:
            return True
    return False


def _base_url(cfg) -> str:
    return str((cfg or {}).get('wx_api') or DEFAULT_WX_API).rstrip('/')


def _headers(cfg) -> dict:
    # Harmless on the engine; kept so a user-configured token never leaks away.
    return {'X-Local-Auth': str((cfg or {}).get('wx_token') or '')}


def port_open(base: str, timeout: float = 0.25) -> bool:
    try:
        parsed = urlparse(base)
        host = parsed.hostname or '127.0.0.1'
        port = parsed.port or 2022
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _api_port(cfg) -> int:
    try:
        return int(urlparse(_base_url(cfg)).port or 2022)
    except ValueError:
        return 2022


# ---------------------------------------------------------------------------
# Helper config & launch
# ---------------------------------------------------------------------------

def helper_dir() -> Path:
    return app_paths.data_dir() / 'wx_mac'


def helper_workdir() -> Path:
    return helper_dir() / 'work'


def helper_config_path() -> Path:
    return helper_dir() / 'runtime.yaml'


def helper_log_path() -> Path:
    return app_paths.data_dir() / 'logs' / 'wx_mac.log'


_CONFIG_TEMPLATE = """debug:
  error: false
  echolog: false

log:
  enabled: false

workdir: "@@WORKDIR@@"

download:
  filenameTemplate: "{{filename}}_{{spec}}"
  dir: "@@DOWNLOAD_DIR@@"
  playDoneAudio: false
  defaultActionWhenExisting: "skip"
  maxRunning: 3
  resourceConcurrency: 100
  segmentConcurrency: 10
  connectionConcurrency: 0

api:
  protocol: "http"
  hostname: "127.0.0.1"
  port: @@API_PORT@@

mcp:
  enabled: false

scraper:
  retainedJobs: 20

db:
  type: "sqlite"
  host: ""
  port: ""
  username: ""
  password: ""
  filename: ""
  filepath: "@@DB_PATH@@"

proxy:
  enabled: true
  system: true
  hostname: "127.0.0.1"
  port: @@PROXY_PORT@@
  tcpRelay:
    enabled: false
    hostname: "127.0.0.1"
    port: 9900
  tun: false
  defaultInterface: ""
  skipInstallRootCert: false
  upstreamProxy: ""

cookie:
  uuid: ""
  password: ""
  key: ""

channels:
  disableLocationToHome: false
  download:
    defaultHighest: false
    frontend: false
    cover: false
    pauseWhenDownload: false
    forceCheckAllFeeds: false
"""


def write_config(cfg) -> Path:
    """Write the engine runtime config under the user data dir and return its path."""
    workdir = helper_workdir()
    (workdir / 'run').mkdir(parents=True, exist_ok=True)
    download_dir = app_paths.wx_downloads_dir()
    download_dir.mkdir(parents=True, exist_ok=True)
    proxy_port = int(os.environ.get('VCA_WX_MAC_PROXY_PORT') or DEFAULT_PROXY_PORT)
    text = (_CONFIG_TEMPLATE
            .replace('@@WORKDIR@@', str(workdir).replace('\\', '/').replace('"', '\\"'))
            .replace('@@DOWNLOAD_DIR@@', str(download_dir).replace('\\', '/').replace('"', '\\"'))
            .replace('@@DB_PATH@@', str(workdir / 'data.db').replace('\\', '/').replace('"', '\\"'))
            .replace('@@API_PORT@@', str(_api_port(cfg)))
            .replace('@@PROXY_PORT@@', str(proxy_port)))
    target = helper_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f'.{os.getpid()}.tmp')
    tmp.write_text(text, encoding='utf-8')
    os.replace(tmp, target)
    return target


def launch_command(exe: Path, cfg) -> str:
    """Shell snippet executed as root via osascript (returns immediately)."""
    config_path = write_config(cfg)
    log_path = helper_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    q = shlex.quote
    # Keep the engine in the foreground of the root shell started by osascript.
    # The previous `nohup ... &` form failed under `do shell script ... with
    # administrator privileges` ("nohup: can't detach from console") and the
    # engine never started. popen_helper() already runs osascript
    # asynchronously, so osascript simply stays alive as long as the engine.
    return (
        f'/usr/bin/pkill -x wx_video_download >/dev/null 2>&1 || true; '
        f'cd {q(str(exe.parent))} && umask 022 && exec env SUDO_UID={os.getuid()} SUDO_GID={os.getgid()} '
        f'{q(str(exe))} -c {q(str(config_path))} --workdir {q(str(helper_workdir()))} '
        f'</dev/null >>{q(str(log_path))} 2>&1'
    )


_LAUNCH_PROC = None


def launch_failed() -> bool:
    """True when the last authorization dialog exited non-zero (user cancelled/denied)."""
    proc = _LAUNCH_PROC
    return proc is not None and proc.poll() not in (None, 0)


def launch_exited() -> bool:
    """True once the osascript/engine process has exited (for any reason).

    The engine prints startup errors and, with stdin at EOF, exits with status 0,
    so callers waiting for the API port must stop polling as soon as it exits.
    """
    proc = _LAUNCH_PROC
    return proc is not None and proc.poll() is not None


def popen_helper(cfg) -> bool:
    """Ask macOS for admin rights once and start the helper in the background.

    The engine needs root to trust its local CA and to point the system proxy
    at the helper, so we start it through the standard authorization dialog
    (``osascript ... with administrator privileges``). The dialog is shown by
    osascript asynchronously; callers poll the API port for readiness.
    """
    global _LAUNCH_PROC
    exe = app_paths.resolve_wx_helper()
    if not exe.is_file():
        return False
    if not os.access(exe, os.X_OK):
        try:
            exe.chmod(exe.stat().st_mode | 0o111)
        except OSError:
            return False
    try:
        command = launch_command(exe, cfg)
    except OSError:
        return False
    script = (
        'on run argv\n'
        '  do shell script (item 1 of argv) with administrator privileges\n'
        'end run'
    )
    try:
        _LAUNCH_PROC = subprocess.Popen(
            ['/usr/bin/osascript', '-e', script, command],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Engine HTTP calls
# ---------------------------------------------------------------------------

def _status_data(cfg, timeout: float = 1.0):
    try:
        resp = requests.get(_base_url(cfg) + '/api/channels/status',
                            headers=_headers(cfg), timeout=timeout)
        body = resp.json()
    except Exception:
        return None
    if not isinstance(body, dict) or body.get('code', 0) != 0:
        return None
    data = body.get('data')
    if isinstance(data, dict) and isinstance(data.get('data'), dict):
        data = data['data']
    return data if isinstance(data, dict) else {}


def status_available(cfg, timeout: float = 1.0) -> bool:
    data = _status_data(cfg, timeout=timeout)
    return bool(isinstance(data, dict) and data.get('available') is True)


def status_ready_payload(payload) -> bool:
    """Shared readiness parser for both engine payload styles (used by ensure_wx_helper)."""
    if not isinstance(payload, dict):
        return False
    data = payload.get('data', payload)
    if isinstance(data, dict) and isinstance(data.get('data'), dict):
        data = data['data']
    if not isinstance(data, dict):
        return False
    if data.get('available') is True:
        return True
    runtime = data.get('runtime')
    if isinstance(runtime, dict):
        injection = runtime.get('injection')
        if isinstance(injection, dict) and injection.get('started'):
            return True
    return False


def _translate_get(path: str, params: dict) -> tuple[str, dict]:
    """Map VideoHot's wx_channel GET contract onto the engine's routes."""
    params = dict(params or {})
    if path == '/api/channels/feed/profile':
        url = str(params.get('url') or '').strip()
        oid = str(params.get('object_id') or params.get('oid') or '').strip()
        nid = str(params.get('nonce_id') or params.get('nid') or '').strip()
        if url and not oid and '/sph' in url:
            # Short sph links need the injected page to resolve the export id first.
            return '/api/channels/parse_sph', {'url': url}
        out = {}
        if oid:
            out['oid'] = oid
        if nid:
            out['nid'] = nid
        if url:
            out['url'] = url
        if params.get('eid'):
            out['eid'] = str(params['eid'])
        return '/api/channels/feed/profile', out
    if path == '/api/channels/shared_feed/profile':
        return '/api/channels/parse_sph', {'url': str(params.get('url') or '')}
    if path == '/api/channels/feed/search':
        # The engine's finderSearch returns accounts (infoList) and feeds (objectList).
        out = {'keyword': str(params.get('keyword') or '')}
        if params.get('next_marker'):
            out['next_marker'] = str(params['next_marker'])
        return '/api/channels/contact/search', out
    if path == '/api/channels/contact/search':
        out = {'keyword': str(params.get('keyword') or '')}
        if params.get('next_marker'):
            out['next_marker'] = str(params['next_marker'])
        return path, out
    if path == '/api/channels/contact/feed/list':
        out = {'username': str(params.get('username') or '')}
        if params.get('next_marker'):
            out['next_marker'] = str(params['next_marker'])
        return path, out
    return path, params


def _not_connected_switch(path: str, params: dict) -> tuple[bool, str, dict]:
    """Fall back to the sph profile endpoint when a feed URL route is unsupported."""
    return False, path, params


def _unwrap(resp) -> dict:
    """Convert the engine's ``{code,msg,data}`` envelope to VideoHot's payload shape."""
    try:
        body = resp.json()
    except ValueError as exc:
        raise ValueError('视频号助手返回了无法解析的内容') from exc
    if resp.status_code == 429:
        raise RateLimited('视频号助手提示请求过于频繁')
    if resp.status_code >= 400:
        msg = ''
        if isinstance(body, dict):
            msg = str(body.get('msg') or body.get('message') or body.get('error') or '')
        low = msg.lower()
        if resp.status_code == 429 or any(term in msg for term in ('过于频繁', '请求频繁', 'too many')):
            raise RateLimited(msg or '视频号助手提示请求过于频繁')
        if ('client socket' in low or 'socket connection' in low or 'no client' in low
                or 'client is not' in low or '未初始化' in msg or resp.status_code in (409, 425, 503)):
            raise NotConnected(NOT_CONNECTED_MESSAGE)
        if resp.status_code >= 500:
            raise ValueError('视频号助手暂时不可用：' + (msg or f'HTTP {resp.status_code}'))
        raise ValueError('视频号助手返回错误：' + (msg or f'HTTP {resp.status_code}'))
    if not isinstance(body, dict):
        raise ValueError('视频号助手返回了无法解析的内容')
    if body.get('code', 0) != 0:
        msg = str(body.get('msg') or body.get('message') or '视频号请求失败')
        low = msg.lower()
        if 'client socket' in low or 'socket connection' in low or 'client is not' in low or '未初始化' in msg or 'no client' in low:
            raise NotConnected(NOT_CONNECTED_MESSAGE)
        if 'timed out' in low or 'timeout' in low:
            raise RateLimited(BUSY_MESSAGE)
        if body.get('code') == 429 or any(term in msg for term in ('过于频繁', '请求频繁', '风控', 'too many', 'frequent')):
            raise RateLimited(msg)
        raise ValueError(msg)
    payload = body.get('data', body)
    # Engine wraps browser results as {errCode, errMsg, data: {...}}.
    if isinstance(payload, dict) and isinstance(payload.get('data'), dict):
        payload = payload['data']
    if not isinstance(payload, dict):
        raise ValueError('视频号助手返回了无法解析的内容')
    return payload


def wx_get(cfg, path: str, params: dict | None = None, timeout: float = 45) -> dict:
    """GET wrapper returning the same unwrapped payload shape as accounts.wx()."""
    base = _base_url(cfg)
    if path == '/api/channels/status':
        data = _status_data(cfg, timeout=min(timeout, 3))
        if data is None:
            raise HelperOffline('status probe failed')
        return data
    endpoint, translated = _translate_get(path, dict(params or {}))
    try:
        resp = requests.get(base + endpoint, params=translated, headers=_headers(cfg), timeout=timeout)
    except requests.RequestException as exc:
        raise HelperOffline(str(exc)) from exc
    payload = _unwrap(resp)
    if path == '/api/channels/feed/search' and 'lastBuffer' not in payload:
        # finderSearch paginates with ``lastBuff``; VideoHot reads ``lastBuffer``.
        marker = payload.get('lastBuff') or payload.get('last_buffer') or ''
        if marker:
            payload['lastBuffer'] = marker
    return payload


def _resolved_entry(input_url: str, obj: dict) -> dict:
    desc = obj.get('objectDesc') or {}
    media_list = desc.get('media') or [{}]
    media = media_list[0] if media_list and isinstance(media_list[0], dict) else {}
    contact = obj.get('contact') or {}
    duration = media.get('videoPlayLen') or 0
    try:
        duration_ms = int(float(duration) * 1000)
    except (TypeError, ValueError):
        duration_ms = 0
    return {
        'inputUrl': input_url,
        'id': str(obj.get('id') or ''),
        'title': str(desc.get('description') or ''),
        'authorName': str(contact.get('nickname') or ''),
        'coverUrl': str(media.get('coverUrl') or media.get('thumbUrl') or ''),
        'durationMs': duration_ms,
        'url': str(media.get('url') or '') + str(media.get('urlToken') or ''),
        'key': str(media.get('decodeKey') or ''),
        'size': media.get('fileSize') or 0,
    }


def _resolve_share_urls(cfg, urls, timeout: float = 90) -> dict:
    resolved, failed = [], []
    deadline = time.monotonic() + max(5.0, float(timeout))
    for raw in urls or []:
        url = str(raw or '').strip()
        if not url:
            continue
        if time.monotonic() >= deadline:
            failed.append({'inputUrl': url, 'error': '解析超时'})
            continue
        try:
            prof = wx_get(cfg, '/api/channels/parse_sph', {'url': url}, timeout=min(25, timeout))
        except (NotConnected, HelperOffline, RateLimited):
            raise
        except ValueError as exc:
            failed.append({'inputUrl': url, 'error': str(exc)})
            continue
        obj = prof.get('object') if isinstance(prof, dict) else None
        if not isinstance(obj, dict) or not obj.get('id'):
            failed.append({'inputUrl': url, 'error': '未解析到视频信息'})
            continue
        resolved.append(_resolved_entry(url, obj))
    return {'resolved': resolved, 'failed': failed}


def wx_post(cfg, path: str, body: dict, timeout: float = 90) -> dict:
    """POST wrapper mirroring VideoHot's windows helper contract."""
    body = body if isinstance(body, dict) else {}
    if path == '/api/channels/share/resolve':
        return _resolve_share_urls(cfg, body.get('urls') or [], timeout=timeout)
    try:
        resp = requests.post(_base_url(cfg) + path, json=body, headers=_headers(cfg), timeout=timeout)
    except requests.RequestException as exc:
        raise HelperOffline(str(exc)) from exc
    return _unwrap(resp)


# ---------------------------------------------------------------------------
# Download flow (maps /__wx_channels_api/download_video onto download_task API)
# ---------------------------------------------------------------------------

def _task_detail(cfg, task_id: int):
    try:
        resp = requests.get(_base_url(cfg) + '/api/v1/download_task/detail',
                            params={'id': int(task_id)}, headers=_headers(cfg), timeout=10)
        return _unwrap(resp)
    except (requests.RequestException, HelperOffline, NotConnected, RateLimited, ValueError):
        return None


def _create_download_task(cfg, raw: dict, download_dir: Path, *, spec: str = '',
                          existing_action: str = 'skip'):
    config = {'existing_action': existing_action}
    if spec:
        config['spec'] = spec
    body = {'objects': [{
        'platform': 'wxchannels',
        'content': raw,
        'download_dir': str(download_dir),
        'config': config,
        'auto_start': True,
    }]}
    try:
        resp = requests.post(_base_url(cfg) + '/api/v1/download_task/create',
                             json=body, headers=_headers(cfg), timeout=30)
    except requests.RequestException as exc:
        raise HelperOffline(str(exc)) from exc
    payload = _unwrap(resp)
    ids = payload.get('ids') or []
    error = ''
    for task in payload.get('tasks') or []:
        if not isinstance(task, dict):
            continue
        data = task.get('data') if isinstance(task.get('data'), dict) else {}
        if not ids and data.get('id'):
            # Existing-task shortcut (skipped / duplicate conflict): reuse its id.
            return int(data['id']), bool(data.get('skipped'))
        if not error and task.get('code') not in (0, None):
            error = str(task.get('msg') or '')
    if ids:
        return int(ids[0]), False
    raise ValueError(error or '视频号助手创建下载任务失败')


def _task_file_path(data: dict):
    for entry in data.get('files') or []:
        if not isinstance(entry, dict):
            continue
        raw_path = str(entry.get('local_path') or entry.get('file_path') or '').strip()
        if raw_path and Path(raw_path).is_file():
            return Path(raw_path)
    return None


def download_video(cfg, raw: dict, item: dict | None = None, *, spec: str = '',
                   progress=None, timeout: float = 600, existing_action: str = 'skip') -> Path:
    """Download & decrypt one Channels video through the engine; returns the file path."""
    progress = progress or (lambda *a, **k: None)
    raw = raw if isinstance(raw, dict) else {}
    if not raw or not raw.get('objectDesc'):
        raise ValueError('视频号作品数据缺失，请刷新作品后重试')
    download_dir = app_paths.wx_downloads_dir()
    download_dir.mkdir(parents=True, exist_ok=True)
    label = '正在下载视频并解密' + (f'（省流 {spec}）' if spec else '')
    task_id, skipped = _create_download_task(cfg, raw, download_dir, spec=spec,
                                               existing_action=existing_action)
    deadline = time.monotonic() + max(30.0, float(timeout))
    backoff = (0.3, 0.5, 0.8, 1.2, 2.0)
    step = 0
    recreated = False
    while time.monotonic() < deadline:
        data = _task_detail(cfg, task_id)
        if isinstance(data, dict):
            status = data.get('status')
            if status == TASK_FINISHED:
                path = _task_file_path(data)
                if path is not None:
                    progress('视频下载完成', 100)
                    return path
                raise ValueError('视频下载失败：视频号助手未返回下载文件')
            if status == TASK_FAILED:
                reason = str(data.get('error') or data.get('error_message') or '请刷新作品后重试')
                if skipped and not recreated:
                    # Reuse-as-is points at an older failed task; force a fresh one once.
                    recreated = True
                    task_id, skipped = _create_download_task(
                        cfg, raw, download_dir, spec=spec, existing_action='overwrite')
                    step = 0
                    continue
                raise ValueError('视频下载失败：' + reason)
            size = data.get('size') or 0
            done = data.get('downloaded') or 0
            pct = data.get('progress')
            percent = pct if isinstance(pct, (int, float)) and 0 <= pct <= 100 else None
            detail = f'已下载 {done / 1048576:.1f} / {size / 1048576:.1f} MB' if size else ''
            progress(label, percent, detail)
        time.sleep(backoff[min(step, len(backoff) - 1)])
        step += 1
    raise ValueError('视频号下载等待超时，可稍后重试并复用助手下载记录')


# ---------------------------------------------------------------------------
# Health probe (same return contract as providers.channels.probe_channels_status)
# ---------------------------------------------------------------------------

def probe_channels_status(cfg: dict, *, timeout: float = 0.8) -> dict:
    """macOS probe built around the engine's ``available`` boolean."""
    base = _base_url(cfg)
    wechat_running = is_wechat_running()
    listening = port_open(base, timeout=0.2)
    if not listening:
        if wechat_running is False:
            summary = '未检测到电脑微信运行'
            hint = '请先打开并登录电脑微信，再点开「视频号」窗口'
            message = '未检测到电脑微信运行；请先打开电脑微信并点开「视频号」窗口'
        else:
            summary = '视频号助手未启动或正在初始化'
            hint = '点击「检查视频号连接」，在系统弹窗中输入管理员密码授权后，打开电脑微信「视频号」窗口即可自动连接'
            message = '视频号助手尚未启动；点击「检查视频号连接」并输入管理员密码授权'
        item = {
            'key': 'channels', 'label': '微信视频号助手', 'status': 'warn',
            'summary': summary, 'hint': hint, 'connection_message': message,
        }
        return {
            'listening': False, 'live_clients': 0, 'stale_clients': 0,
            'wechat_running': wechat_running, 'search_ready_clients': 0,
            'message': message, 'health_item': item, 'raw': {},
        }

    data = _status_data(cfg, timeout=max(timeout, 1.0))
    if data is None:
        message = '视频号助手响应超时，正在重试连接…'
        item = {
            'key': 'channels', 'label': '微信视频号助手', 'status': 'warn',
            'summary': '视频号助手响应缓慢，正在等待就绪',
            'hint': '请确认电脑微信已打开「视频号」窗口，稍后将自动重连',
            'connection_message': message,
        }
        return {
            'listening': True, 'live_clients': 0, 'stale_clients': 0,
            'wechat_running': wechat_running, 'search_ready_clients': 0,
            'message': message, 'health_item': item, 'raw': {},
        }

    available = data.get('available') is True
    if available:
        message = '视频号已连接（1 个活跃页面），可以搜索账号'
        item = {
            'key': 'channels', 'label': '微信视频号助手', 'status': 'ok',
            'summary': '视频号已连接（1 个活跃页面）', 'hint': '',
            'connection_message': message,
        }
        return {
            'listening': True, 'live_clients': 1, 'stale_clients': 0,
            'wechat_running': wechat_running, 'search_ready_clients': 1,
            'message': message, 'health_item': item, 'raw': {'available': True},
        }

    if wechat_running is False:
        message = '未检测到电脑微信运行；请先打开电脑微信并点开「视频号」窗口'
        item = {
            'key': 'channels', 'label': '微信视频号助手', 'status': 'warn',
            'summary': '助手已就绪，未检测到电脑微信运行',
            'hint': '请先打开并登录电脑微信，点开「视频号」并保持窗口开启后自动连接',
            'connection_message': message,
        }
    else:
        message = ('等待视频号连接；请在电脑微信中打开「视频号」并保持窗口开启'
                   '（首次连接会自动刷新页面；若仍未连接，请关闭视频号窗口后重新打开）')
        item = {
            'key': 'channels', 'label': '微信视频号助手', 'status': 'warn',
            'summary': '助手已启动，等待电脑微信打开视频号窗口',
            'hint': '请在电脑微信里点开「视频号」并保持开启；若已打开仍未连接，请关闭视频号窗口后重新打开',
            'connection_message': message,
        }
    return {
        'listening': True, 'live_clients': 0, 'stale_clients': 0,
        'wechat_running': wechat_running, 'search_ready_clients': 0,
        'message': message, 'health_item': item, 'raw': {'available': False},
    }
