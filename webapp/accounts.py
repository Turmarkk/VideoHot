"""Persistent account library, manual synchronization and analysis jobs."""
import json
import hashlib
import tempfile
import re
import sqlite3
import threading
import time
import uuid
import subprocess
import sys
from contextlib import contextmanager
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, parse_qs
import requests
from flask import Blueprint, request, jsonify, send_file
import socket
from commerce_ai import analyze_commerce, proofread_transcript, saved_review, source_hash

import inspect
import os
import random
from concurrent.futures import ThreadPoolExecutor
import analytics
import channels_intel
import job_runner
import media_store
import app_paths
import providers
import radar_scheduler
import wx_mac
from library_assets import Assets
from library_db import initialize, media_metadata, packed
from sync_policy import PagePolicy

HERE = app_paths.webapp_dir()
DB = Path(os.environ.get('VCA_DB') or (app_paths.data_dir() / 'accounts.sqlite3'))
LOCK = threading.Lock()
HELPER_LOCK = threading.Lock()
SYNCING = set()
JOBS = {}
ANALYSIS_MODES = ('smart', 'text', 'video', 'transcript')
WX_HELPER = app_paths.resolve_wx_helper()


class LibraryConnection(sqlite3.Connection):
    """Own a cold-store handle for the lifetime of the hot snapshot."""


@contextmanager
def connect():
    db = sqlite3.connect(DB, timeout=30, factory=LibraryConnection)
    db.assets = Assets(DB)
    try:
        db.create_function('vca_asset',2,db.assets.field,deterministic=True)
        db.row_factory = sqlite3.Row
        db.create_function('vca_fold', 1, lambda s: (s or '').casefold(), deterministic=True)
        db.create_function('vca_review', 2, lambda r,t: saved_review(r,t or '').get('status'), deterministic=True)
        db.execute('PRAGMA busy_timeout=30000')
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=NORMAL')
        db.execute('PRAGMA temp_store=MEMORY')
        initialize(db, DB, normalize)
        with db:
            yield db
    finally:
        db.assets.close()
        db.close()


def _read_custom_categories(db) -> list[str]:
    row = db.execute("SELECT value FROM settings WHERE key='custom_categories'").fetchone()
    if not row or not row['value']:
        return []
    try:
        parsed = json.loads(row['value'])
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    seen, out = set(), []
    for item in parsed:
        name = str(item or '').strip()[:60]
        if name and name != '未分类' and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _write_custom_categories(db, names: list[str]):
    seen, cleaned = set(), []
    for item in names:
        name = str(item or '').strip()[:60]
        if name and name != '未分类' and name not in seen:
            seen.add(name)
            cleaned.append(name)
    db.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES('custom_categories', ?)",
        (json.dumps(cleaned, ensure_ascii=False),),
    )


def list_categories(db) -> list[dict]:
    rows = db.execute(
        """SELECT COALESCE(NULLIF(TRIM(category), ''), '未分类') AS cat, COUNT(*) AS cnt
           FROM accounts GROUP BY cat"""
    ).fetchall()
    counts = {r['cat']: int(r['cnt']) for r in rows}
    custom = _read_custom_categories(db)
    for name in custom:
        counts.setdefault(name, 0)
    if not counts:
        counts['未分类'] = 0
    items = [
        {'name': name, 'count': cnt, 'builtin': name == '未分类'}
        for name, cnt in counts.items()
    ]
    items.sort(key=lambda x: (1 if x['builtin'] else 0, -x['count'], x['name']))
    return items


def settings():
    with connect() as db:
        result = {r['key']: r['value'] for r in db.execute('SELECT * FROM settings')}
    merged = {'wx_api': 'http://127.0.0.1:2026', 'wx_download': 'http://127.0.0.1:2025', **result}
    if wx_mac.is_mac():
        # wx_channels_download's injected page hardcodes ws://127.0.0.1:2022/ws/channels
        # (its API default), so the macOS helper always listens on 2022.
        merged['wx_api'] = wx_mac.DEFAULT_WX_API
    return merged


def local_url(value):
    parsed = urlparse(value)
    if parsed.scheme != 'http' or parsed.hostname not in ('localhost', '127.0.0.1') or parsed.username:
        raise ValueError('助手地址必须为本机 http://127.0.0.1:端口')
    return value.rstrip('/')


def wx_helper_port():
    parsed = urlparse(settings()['wx_api'])
    return parsed.port or 2026


def wx_helper_listening(port=None):
    port = port or wx_helper_port()
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.4):
            return True
    except OSError:
        return False


def _ensure_wx_runtime_config(exe: Path) -> Path:
    """Use user-local download_dir & log_file in frozen builds so Program Files is never written to."""
    local_cfg = exe.parent / 'config.yaml'
    if not app_paths.is_frozen() and app_paths.custom_media_dir() is None and local_cfg.is_file():
        return local_cfg
    dl_dir = app_paths.wx_downloads_dir()
    log_dir = app_paths.data_dir() / 'logs'
    dl_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = app_paths.data_dir() / 'wx_channel.runtime.yaml'
    dl_yaml = str(dl_dir.resolve()).replace('\\', '/').replace('"', '\\"')
    log_yaml = str((log_dir / 'wx_channel.log').resolve()).replace('\\', '/').replace('"', '\\"')
    cfg_path.write_text(
        f'download_dir: "{dl_yaml}"\n'
        f'log_file: "{log_yaml}"\n'
        'radar_enabled: false\n'
        'cloud_enabled: false\n'
        'allowed_origins:\n'
        '  - "http://127.0.0.1:2025"\n'
        '  - "http://localhost:2025"\n'
        '  - "https://channels.weixin.qq.com"\n'
        '  - "https://mp.weixin.qq.com"\n',
        encoding='utf-8',
    )
    return cfg_path


def _popen_wx_helper():
    if wx_mac.is_mac():
        # macOS: launch wx_channels_download with admin rights (local CA + system proxy).
        try:
            return wx_mac.popen_helper(settings())
        except Exception:
            return False
    exe = WX_HELPER if WX_HELPER.exists() else app_paths.resolve_wx_helper()
    if not exe.exists():
        return False
    cfg = _ensure_wx_runtime_config(exe)
    if sys.platform == 'win32':
        subprocess.Popen(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                          '-File', str(HERE / 'start_wx_channel.ps1'),
                          '-HelperExe', str(exe), '-ConfigFile', str(cfg)],
                         creationflags=subprocess.CREATE_NO_WINDOW)
        return True
    flags = 0
    if sys.platform == 'win32':
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([str(exe), '--config', str(cfg)], cwd=str(exe.parent),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     stdin=subprocess.DEVNULL, creationflags=flags)
    return True


_WX_AUTO_START_LOCK = threading.Lock()
_WX_AUTO_START_AT = 0.0
_WX_STARTING = False


def is_wx_helper_starting() -> bool:
    return bool(_WX_STARTING)


def trigger_wx_helper_async(*, force: bool = False, only_if_wechat_running: bool = False, cooldown: float = 60.0) -> bool:
    """Start wx_channel in a non-blocking daemon thread with cooldown protection."""
    global _WX_AUTO_START_AT, _WX_STARTING
    exe = WX_HELPER if WX_HELPER.exists() else app_paths.resolve_wx_helper()
    if not exe.exists():
        return False
    if only_if_wechat_running:
        from providers.channels import is_wechat_running
        if is_wechat_running() is not True:
            return False
    if wx_helper_listening():
        return False
    now = time.monotonic()
    with _WX_AUTO_START_LOCK:
        if _WX_STARTING:
            return True
        if not force and _WX_AUTO_START_AT and (now - _WX_AUTO_START_AT) < cooldown:
            return False
        _WX_AUTO_START_AT = now
        _WX_STARTING = True

    def _boot():
        global _WX_STARTING
        try:
            ensure_wx_helper(wait=120 if wx_mac.is_mac() else 15)
        except Exception:
            pass
        finally:
            with _WX_AUTO_START_LOCK:
                _WX_STARTING = False

    threading.Thread(target=_boot, name='vca-wx-helper', daemon=True).start()
    return True


def ensure_wx_helper(wait=30):
    with HELPER_LOCK:
        if wx_helper_listening():
            try:
                cfg = settings()
                status = requests.get(local_url(cfg['wx_api']) + '/api/channels/status',
                    headers={'X-Local-Auth':cfg.get('wx_token','')},timeout=3).json()
                if wx_mac.is_mac():
                    # Engine status: {code:0, data:{available:bool}}; no client means
                    # the WeChat Channels page is not open yet, not that the helper is down.
                    return wx_mac.status_ready_payload(status)
                if status.get('data',{}).get('runtime',{}).get('injection',{}).get('started'):
                    return True
            except (requests.RequestException, ValueError, AttributeError):
                return False
            if not wx_mac.is_mac():
                # Windows helper may be listening while its injection is not ready yet.
                if not _popen_wx_helper():
                    return False
        elif not _popen_wx_helper():
            return False
        effective_wait = max(wait, 90) if wx_mac.is_mac() else wait
        deadline = time.time() + effective_wait
        while time.time() < deadline:
            if wx_helper_listening():
                return True
            if wx_mac.is_mac() and wx_mac.launch_exited():
                # Either the authorization dialog was cancelled/denied or the
                # engine printed a startup error and quit; stop waiting early.
                return wx_helper_listening()
            time.sleep(0.4)
        return wx_helper_listening()


class FeedRateLimit(ValueError):
    pass


def _wx_ready_clients(cfg=None):
    try:
        from providers.channels import inspect_wx_live_clients
        cfg = cfg or settings()
        r = requests.get(local_url(cfg['wx_api']) + '/api/channels/status',
                         headers={'X-Local-Auth': cfg.get('wx_token', '')}, timeout=2)
        if not r.ok:
            return 0
        payload = r.json()
        data = payload.get('data', payload) if isinstance(payload, dict) else {}
        if isinstance(data, dict) and isinstance(data.get('data'), dict):
            data = data['data']
        return int(inspect_wx_live_clients(data)['live'])
    except Exception:
        return 0


def _wx_mac_request(cfg, path, params=None):
    """Translate one wx_channel-style GET onto the macOS helper, with one reconnect retry."""
    first = True
    while True:
        try:
            return wx_mac.wx_get(cfg, path, params)
        except wx_mac.RateLimited as exc:
            raise FeedRateLimit(str(exc)) from exc
        except wx_mac.NotConnected as exc:
            raise ValueError(str(exc)) from exc
        except wx_mac.HelperOffline as exc:
            if not first:
                if wx_helper_listening():
                    raise ValueError(wx_mac.NOT_CONNECTED_MESSAGE) from exc
                raise ValueError(wx_mac.OFFLINE_MESSAGE) from exc
            first = False
            if not wx_helper_listening():
                ensure_wx_helper()


def wx_post(path, body, timeout=90):
    """POST JSON to the video Channels helper using the wx_channel-style contract."""
    cfg = settings()
    if wx_mac.is_mac():
        first = True
        while True:
            try:
                return wx_mac.wx_post(cfg, path, body, timeout=timeout)
            except wx_mac.RateLimited as exc:
                raise FeedRateLimit(str(exc)) from exc
            except wx_mac.NotConnected as exc:
                raise ValueError(str(exc)) from exc
            except wx_mac.HelperOffline as exc:
                if not first:
                    raise ValueError('无法连接微信视频号助手，请确认电脑微信已打开「视频号」窗口。') from exc
                first = False
                if not wx_helper_listening():
                    ensure_wx_helper()
    base = local_url(cfg['wx_api'])
    headers = {'X-Local-Auth': cfg.get('wx_token', ''), 'Content-Type': 'application/json'}
    try:
        r = requests.post(base + path, json=body, headers=headers, timeout=timeout)
    except requests.RequestException:
        if not wx_helper_listening():
            ensure_wx_helper()
        try:
            r = requests.post(base + path, json=body, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            raise ValueError('无法连接微信视频号助手，请确认电脑微信已打开「视频号」窗口。') from exc
    data = r.json() if r.content else {}
    if r.status_code >= 400 or (isinstance(data, dict) and data.get('code', 0) != 0):
        msg = data.get('message') or data.get('msg') or data.get('error') or f'助手返回 {r.status_code}'
        raise ValueError(str(msg))
    payload = data.get('data', data) if isinstance(data, dict) else {}
    if isinstance(payload, dict) and isinstance(payload.get('data'), dict):
        payload = payload['data']
    return payload


def wx(path, params=None):
    cfg = settings()
    if wx_mac.is_mac():
        return _wx_mac_request(cfg, path, params)

    def call():
        r = requests.get(local_url(cfg['wx_api']) + path, params=params,
                         headers={'X-Local-Auth': cfg.get('wx_token', '')}, timeout=45)
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code == 429:
            raise FeedRateLimit('视频号助手提示请求过于频繁')
        if r.status_code >= 400:
            if r.status_code in (503, 409, 425):
                if path != '/api/channels/status' and _wx_ready_clients(cfg) > 0:
                    raise FeedRateLimit('视频号页面正忙，正在自动重试')
                raise ValueError('电脑微信还没有可用的视频号页面。请在微信里点开「视频号」并保持窗口开启；如果已经开着，请关闭视频号窗口后重新打开。')
            if isinstance(data, dict):
                raise ValueError(str(data.get('message') or data.get('msg') or data.get('error') or f'助手返回 {r.status_code}'))
            r.raise_for_status()
        return data
    try:
        data = call()
    except (requests.HTTPError, FeedRateLimit):
        raise
    except requests.RequestException:
        if not wx_helper_listening():
            ensure_wx_helper()
        try:
            data = call()
        except requests.RequestException as e:
            if wx_helper_listening():
                if path != '/api/channels/status' and _wx_ready_clients(cfg) > 0:
                    raise FeedRateLimit('视频号助手响应超时，页面正忙，正在重试') from e
                raise ValueError('电脑微信还没有可用的视频号页面。请在微信里点开「视频号」并保持窗口开启；如果已经开着，请关闭视频号窗口后重新打开。') from e
            raise ValueError('无法启动视频号助手。请在弹出的系统管理员权限提示中点击「是」，或确认已安装 wx_channel。') from e
    if not isinstance(data, dict):
        raise ValueError('视频号助手返回了无法解析的内容')
    if data.get('code', 0) != 0:
        message = str(data.get('message') or data.get('msg') or '视频号请求失败')
        if str(data['code'])=='429' or any(term in message for term in ('过于频繁','请求频繁','风控')):
            raise FeedRateLimit(message)
        raise ValueError(message)
    payload = data.get('data', data)
    # wx_channel 5.7.x wraps browser results as {data: {data: ...}}.
    if isinstance(payload, dict) and isinstance(payload.get('data'), dict):
        payload = payload['data']
    return payload


def normalize(raw, platform):
    if platform == 'douyin':
        media = raw.get('video') or {}
        stats = raw.get('statistics') or {}
        author = raw.get('author') or raw.get('user_info') or {}
        avatar = ((author.get('avatar_thumb') or {}).get('url_list') or (author.get('avatar_medium') or {}).get('url_list') or [''])[0]
        return {'id': str(raw.get('aweme_id', '')), 'title': raw.get('desc') or '未命名作品',
                'url': 'https://www.douyin.com/video/' + str(raw.get('aweme_id', '')),
                'cover': ((media.get('cover') or {}).get('url_list') or [''])[0],
                'published': raw.get('create_time'), 'duration': (media.get('duration') or 0) / 1000,
                'likes': stats.get('digg_count'), 'collects': stats.get('collect_count'),
                'comments': stats.get('comment_count'), 'shares': stats.get('share_count'),
                'is_video': bool(media) and not raw.get('images'), 'avatar': avatar, 'raw': raw}
    desc = raw.get('objectDesc') or {}
    media = (desc.get('media') or [{}])[0]
    contact = raw.get('contact') or {}
    share_url = (raw.get('shareUrl') or raw.get('share_url') or raw.get('shareLink') or
                 raw.get('objectShareUrl') or raw.get('url') or desc.get('url') or '')
    return {'id': str(raw.get('id', '')), 'title': desc.get('description') or '未命名作品',
            'url': share_url, 'cover': media.get('coverUrl') or media.get('thumbUrl') or '',
            'published': raw.get('createTime') or raw.get('createtime'), 'duration': media.get('videoPlayLen'),
            'likes': raw.get('likeCount'), 'collects': raw.get('favCount'),
            'comments': raw.get('commentCount'), 'shares': raw.get('forwardCount'),
            'is_video': desc.get('mediaType') == 4,
            'avatar': contact.get('headUrl') or contact.get('avatarUrl') or '', 'raw': raw}


class FeedRefresh:
    """Commit each page once. Negative ranks reserve room before the previous feed."""
    def __init__(self, account, mode, max_pages):
        self.account = account
        self.aid = account['id']
        with connect() as db:
            old = dict(db.execute('SELECT id,position FROM works WHERE account_id=?', (self.aid,)))
            if old and min(old.values()) < 0:
                # Recovery after a process exit between page commit and rank compaction.
                active = sorted((pos,wid) for wid,pos in old.items() if pos < 1000000)
                db.executemany('UPDATE works SET position=? WHERE account_id=? AND id=?',
                               ((i,self.aid,wid) for i,(_,wid) in enumerate(active)))
                old.update({wid:i for i,(_,wid) in enumerate(active)})
        self.old = old
        self.policy = PagePolicy(mode, old, max_pages)
        self.explicit_limit = max_pages
        self.seen = set()
        self.front = 0
        self.base = -1000000000 if old else 0

    def page(self, batch):
        now = datetime.now().isoformat(sep=' ', timespec='microseconds')
        rows, ids, avatar = [], [], ''
        page_ids = set()
        front = self.front
        for raw in batch:
            item = normalize(raw, self.account['platform'])
            wid = item['id']
            if not wid or wid in self.seen or wid in page_ids:
                continue
            page_ids.add(wid)
            ids.append(wid)
            if self.policy.mode == 'incremental' and wid in self.old and self.old[wid] < 1000000:
                position = self.old[wid]
            else:
                position = self.base + front
                front += 1
            avatar = avatar or item.get('avatar')
            raw_obj = item.pop('raw')
            meta = media_metadata(raw_obj)
            ev = channels_intel.extract_hard_evidence(raw_obj, item.get('title', '')) if self.account['platform'] == 'channels' else None
            rows.append((wid,position,item,meta,ev))
        if not rows:
            raise ValueError('平台重复返回相同作品或无有效 ID，已停止同步并保留原有列表。')
        with connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM accounts WHERE id=?',(self.aid,)).fetchone():
                raise ValueError('账号已删除')
            params = []
            ev_params = []
            snap_items = []
            for wid,position,item,meta,ev in rows:
                ref = db.assets.store(item,meta)
                params.append((self.aid,wid,position,packed(item),now,ref))
                snap_items.append(item)
                if ev and (ev.get('hard_proof') or ev.get('caption_cues')):
                    ev_params.append((self.aid, wid, json.dumps(ev, ensure_ascii=False)))
            db.assets.publish()
            db.executemany("""INSERT INTO works(account_id,id,position,data,first_seen,asset_id,unseen)
                VALUES(?,?,?,?,?,?,1) ON CONFLICT(account_id,id) DO UPDATE SET
                position=excluded.position,data=excluded.data,asset_id=excluded.asset_id""", params)
            analytics.record_snapshots(db, self.aid, snap_items)
            if ev_params:
                db.executemany('INSERT OR IGNORE INTO work_content(account_id,work_id) VALUES(?,?)',
                               [(a_id, w_id) for a_id, w_id, _ in ev_params])
                db.executemany(
                    """UPDATE work_content SET evidence_json=?
                       WHERE account_id=? AND work_id=?
                         AND (COALESCE(evidence_json,'')='' OR instr(evidence_json,'channels_feed_profile')=0)""",
                    [(ev_json, a_id, w_id) for a_id, w_id, ev_json in ev_params],
                )
            db.execute("""UPDATE accounts SET refreshed=?,error='',avatar=CASE WHEN coalesce(avatar,'')=''
                THEN ? ELSE avatar END WHERE id=?""", (now,avatar or '',self.aid))
        self.seen.update(page_ids)
        self.front = front
        return self.policy.stop(ids)

    def finish(self, exhausted=False, error=''):
        if not self.seen and not error:
            error = '平台未返回作品，已保留历史缓存。'
        with connect() as db:
            if self.old and self.front:
                # Only an explicitly full, exhausted traversal proves that a work disappeared.
                delta = 1000000 if self.policy.mode == 'full' and exhausted else self.front
                db.execute("""UPDATE works SET position=CASE WHEN position<0 THEN position-?
                    ELSE position+? END WHERE account_id=? AND position<1000000""",
                           (self.base,delta,self.aid))
            db.execute("""UPDATE accounts SET error=?, history_complete=CASE WHEN ? THEN 1
                ELSE history_complete END WHERE id=?""",
                       (str(error)[:350], exhausted and not error, self.aid))


def channels_feed(state):
    provider = providers.get_provider('channels')
    res = provider.fetch_works(
        state.account, settings(), state.policy.mode, set(state.old),
        state.explicit_limit, state.page,
    )
    return bool(res.get('exhausted', False))


def douyin_runtime():
    if app_paths.is_frozen():
        return Path(sys.executable)
    runtime = providers.get_provider('douyin').runtime_path()
    if not runtime.exists():
        raise ValueError('抖音采集环境尚未安装，请运行 webapp/setup_accounts.ps1')
    return runtime


def douyin_command():
    runtime = douyin_runtime()
    if app_paths.is_frozen():
        return [str(runtime), '--douyin-worker']
    return [str(runtime), str(HERE / 'douyin_fetch.py')]


def douyin_call(config, timeout=25):
    cmd = douyin_command()
    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(config, ensure_ascii=False),
            text=True, encoding='utf-8', capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError('读取抖音账号信息超时，请检查网络连接后重试') from exc
    line = (proc.stdout or '').strip().splitlines()[-1] if (proc.stdout or '').strip() else ''
    try:
        result = json.loads(line)
    except Exception as exc:
        raise ValueError('抖音采集程序未返回有效结果') from exc
    if result.get('error'):
        raise ValueError(result['error'])
    return result


def parse_douyin_source(raw_source):
    text = str(raw_source or '').strip()
    match = re.search(r'https?://(?:www\.|m\.|v\.)?douyin\.com/[^\s"\'<>]+', text, re.I)
    url = match.group(0) if match else text
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    if host not in ('www.douyin.com', 'douyin.com', 'm.douyin.com', 'v.douyin.com'):
        raise ValueError('请粘贴浏览器中的抖音主页完整链接：https://www.douyin.com/user/…')
    found = re.search(r'/user/(MS4[\w.-]+)', parsed.path or '')
    if found:
        remote = found[1]
        return remote, 'https://www.douyin.com/user/' + remote
    if host == 'v.douyin.com':
        resolved = douyin_call({'action': 'resolve_url', 'url': url}, timeout=15)
        remote = resolved['remote_id']
        return remote, 'https://www.douyin.com/user/' + remote
    raise ValueError('需要账号主页链接，不能使用单条视频链接')


def resolve_douyin_profile(raw_source, cookie=None):
    cookie_val = (settings().get('douyin_cookie', '') if cookie is None else cookie) or ''
    cookie_val = str(cookie_val).strip()
    if not cookie_val:
        raise ValueError('尚未配置抖音 Cookie，请先在「连接与设置」中粘贴保存')
    return douyin_call({'action': 'profile', 'url': str(raw_source or '').strip(), 'cookie': cookie_val}, timeout=40)


def douyin_events(config):
    cmd = douyin_command()
    with subprocess.Popen(cmd, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding='utf-8',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
        timer = threading.Timer(600 * len(config['accounts']), process.kill)
        timer.start()
        try:
            process.stdin.write(json.dumps(config))
            process.stdin.close()
            for line in process.stdout:
                yield json.loads(line)
            if process.wait(timeout=5):
                raise ValueError('抖音采集进程中断')
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def refresh_douyin(accounts, mode, max_pages):
    pending = {}
    def finish(aid, exhausted=False, error=''):
        state = pending.pop(aid)
        try:
            state.finish(exhausted, error)
        finally:
            with LOCK:
                SYNCING.discard(aid)
    error = '抖音同步中断，已保留已获取作品。'
    try:
        for account in accounts:
            aid = account['id']
            try:
                pending[aid] = FeedRefresh(account,mode,max_pages)
            except Exception as exc:
                try:
                    with connect() as db:
                        db.execute('UPDATE accounts SET error=? WHERE id=?',(str(exc)[:350],aid))
                finally:
                    with LOCK:
                        SYNCING.discard(aid)
        if not pending:
            return
        options = [{'id': aid, 'url': s.account['source'], 'known_ids': list(s.old) if mode == 'incremental' else [],
                    'mode':s.policy.mode,'max_pages':max_pages} for aid,s in pending.items()]
        for event in douyin_events({'accounts':options,'cookie':settings().get('douyin_cookie',''),'stream':True}):
            aid = event.get('id')
            if aid is None and event.get('error'):
                raise ValueError(event['error'])
            if aid not in pending:
                continue
            if event.get('error') or event.get('done'):
                finish(aid,event.get('exhausted',False),event.get('error',''))
            elif event.get('page_items'):
                try:
                    pending[aid].page(event['page_items'])
                except Exception as exc:
                    finish(aid,error=exc)
    except Exception as exc:
        error = str(exc)[:350]
    finally:
        for aid in list(pending):
            finish(aid,error=error)


def refresh(account, mode='incremental', max_pages=None):
    if account['platform'] == 'douyin':
        refresh_douyin([account], mode, max_pages)
        return
    aid = account['id']
    try:
        state = FeedRefresh(account, mode, max_pages)
        try:
            if account['platform'] == 'channels':
                exhausted = channels_feed(state)
            else:
                provider = providers.get_provider(account['platform'])
                res = provider.fetch_works(account, settings(), state.policy.mode, set(state.old), state.explicit_limit, state.page)
                exhausted = bool(res.get('exhausted', False))
        except Exception as exc:
            state.finish(error=exc)
        else:
            state.finish(exhausted)
    finally:
        with LOCK:
            SYNCING.discard(aid)


def refresh_accounts(accounts, mode, max_pages):
    channels = [a for a in accounts if a['platform']=='channels']
    douyin = [a for a in accounts if a['platform']=='douyin']
    wx_workers = 2 if (channels and _wx_ready_clients() >= 2) else 1
    with ThreadPoolExecutor(max_workers=wx_workers) as wx_pool, ThreadPoolExecutor(max_workers=1) as dy_pool:
        tasks = []
        if douyin:
            tasks.append(dy_pool.submit(refresh_douyin,douyin,mode,max_pages))
        for account in channels:
            tasks.append(wx_pool.submit(refresh_channel_with_jitter,account,mode,max_pages))
        for task in tasks:
            task.result()


def refresh_channel_with_jitter(account,mode,max_pages):
    time.sleep(random.uniform(.035,.12))
    refresh(account,mode,max_pages)


def refresh_options():
    body = request.get_json(silent=True)
    if body is None and not request.data:
        body = {}
    if not isinstance(body,dict) or body.get('mode','incremental') not in ('incremental','recent','full'):
        raise ValueError('刷新模式无效')
    limit = body.get('max_pages')
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 500):
        raise ValueError('max_pages 必须是 1 到 500 的整数')
    return body.get('mode','incremental'), limit


def read_content(aid,wid):
    with connect() as db:
        row=db.execute('SELECT * FROM work_content WHERE account_id=? AND work_id=?',(aid,wid)).fetchone()
    return dict(row) if row else {}


def save_content(aid,wid,**fields):
    allowed={'transcript','transcript_source','analysis','analysis_mode','error','exported_path','exported_updated','commerce_json','media_path','evidence_json'}
    if not fields or not set(fields).issubset(allowed):
        raise ValueError('内容字段无效')
    with connect() as db:
        if not db.execute('SELECT 1 FROM works WHERE account_id=? AND id=?',(aid,wid)).fetchone():
            raise ValueError('作品已删除')
        db.execute('INSERT OR IGNORE INTO work_content(account_id,work_id) VALUES(?,?)',(aid,wid))
        if any(k in fields for k in ('transcript','analysis','commerce_json')):
            fields['updated']=datetime.now().isoformat(sep=' ',timespec='microseconds')
            fields.setdefault('error','')
        db.execute('UPDATE work_content SET '+','.join(k+'=?' for k in fields)+' WHERE account_id=? AND work_id=?',(*fields.values(),aid,wid))


def split_caption_tags(title):
    raw=str(title or '').strip()
    tags=[]
    for match in re.finditer(r'#([^\s#]+)', raw):
        tag=match.group(1).strip()
        if tag and tag not in tags:
            tags.append(tag)
    caption=re.split(r'\s*#', raw, 1)[0].replace('\n',' ').strip() or raw.replace('\n',' ').strip()
    return caption, tags


def yaml_value(value):
    text=str(value or '')
    if text=='' or any(ch in text for ch in ':#{}[]&*?|>!%@`\'"\n') or text[:1] in '-?':
        return json.dumps(text, ensure_ascii=False)
    return text


_SENT_END = set('。！？!?…')
_WRAP_BEAT = re.compile(r'^(后来|从那|再后|下集|先说|再说|最后说|可谁|可她|可他|可是|但是|你看|你说|您说|如今|不久|也是在|新中国|\d{3,4}年)')
_SENTENCE_START = re.compile(r'^[他她你您我这那一从后可但下在]')


def _glue_text(left, right):
    if left[-1:].isascii() and left[-1:].isalnum() and right[:1].isascii() and right[:1].isalnum():
        return left+' '+right
    return left+right


def _merge_wrap_line(joined, prev_line, nxt):
    if prev_line[-1] not in _SENT_END:
        if nxt[:1] and nxt[:1]==prev_line[-1]:
            return joined+nxt[1:]
        return _glue_text(joined, nxt)
    if re.match(r'^\D\d{4}年', nxt):
        return joined[:-1]+nxt[0]+'。'+nxt[1:]
    if joined[-2:-1] and nxt[:1]==joined[-2:-1]:
        return joined[:-1]+nxt[1:]
    if prev_line[-2:-1] in set('在着的了把从和不与得到来给被比对让种手整'):
        return joined[:-1]+nxt
    if _SENTENCE_START.match(nxt) or re.match(r'^.{2,8}\d{4}年', nxt):
        return joined+nxt
    if len(prev_line)>=90:
        return joined[:-1]+nxt
    fragment=re.split(r'[，、；;。！？!?]', prev_line[:-1])[-1]
    if 0<len(fragment)<=3:
        return joined[:-1]+nxt
    return joined+nxt


def unwrap_transcript(text):
    lines=[line.strip() for line in str(text or '').replace('\r\n','\n').split('\n') if line.strip()]
    if not lines:
        return ''
    joined=lines[0]
    for index, line in enumerate(lines[1:]):
        joined=_merge_wrap_line(joined, lines[index], line)
    return joined


def format_transcript(text, width=160):
    text=unwrap_transcript(text)
    sentences=[part.strip() for part in re.findall(r'[^。！？!?]+[。！？!?]?', text) if part.strip()]
    if len(sentences)<=2:
        return text
    chunks, chunk=[], ''
    for sentence in sentences:
        beat=bool(_WRAP_BEAT.match(sentence))
        if chunk and (len(chunk)+len(sentence)>width or (beat and len(chunk)>=50)):
            chunks.append(chunk)
            chunk=''
        if chunk and chunk[-1:].isascii() and chunk[-1:].isalnum() and sentence[:1].isascii() and sentence[:1].isalnum():
            chunk+=' '+sentence
        else:
            chunk+=sentence
    if chunk:
        chunks.append(chunk)
    return '\n\n'.join(chunks) if chunks else text


def content_markdown(item,content):
    text='# '+item.get('title','未命名作品')+'\n\n## 原始发布文案\n\n'+item.get('title','')+'\n'
    if content.get('transcript'):
        text+='\n## 口播逐字稿\n\n来源：'+content.get('transcript_source','')+'\n\n'+content['transcript']+'\n'
    return text


def export_markdown(account, item, content, wid):
    caption, tags=split_caption_tags(item.get('title',''))
    platform={'douyin':'抖音','channels':'视频号'}.get(account.get('platform'), account.get('platform') or '')
    lines=['---',
           'title: '+yaml_value(caption or item.get('title') or '未命名作品'),
           'account: '+yaml_value(account.get('name','')),
           'platform: '+yaml_value(platform),
           'video_id: '+yaml_value(wid),
           'source_url: '+yaml_value(item.get('url','')),
           'updated: '+yaml_value((content.get('updated') or '')[:19])]
    if tags:
        lines.append('tags:')
        lines.extend('  - '+yaml_value(tag) for tag in tags)
    lines.append('---')
    body=['', '# '+(caption or '未命名作品'), '']
    if tags:
        body += ['标签：'+' · '.join(tags), '']
    if caption:
        body += ['## 原始发布文案', '', '> '+caption, '']
    if content.get('transcript'):
        source=str(content.get('transcript_source') or '').strip()
        body += ['## 口播逐字稿', '']
        if source:
            body += ['来源：'+source, '']
        body += [format_transcript(content['transcript']), '']
    return '\n'.join(lines+body).rstrip()+'\n'


def write_markdown_file(dest, text):
    dest=Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',suffix='.tmp',dir=dest.parent,delete=False) as handle:
        handle.write(text)
        temp=Path(handle.name)
    try:
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def refresh_exported_note(account, item, content, note_path):
    if not note_path or not str(content.get('transcript') or '').strip():
        return
    write_markdown_file(note_path, export_markdown(account, item, content, item['id']))


def archive_file(note_value, vault):
    note_value = str(note_value or '').strip()
    if not note_value:
        return None
    note_path = Path(note_value)
    if not note_path.is_absolute():
        note_path = Path(vault) / note_path
    try:
        note_path = note_path.resolve()
        note_path.relative_to(Path(vault).resolve())
    except (OSError, ValueError):
        return None
    return note_path if note_path.is_file() else None


def transcript_from_archive(note_value, vault):
    path = archive_file(note_value, vault)
    if not path:
        return '', ''
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            return '', ''
        text = path.read_text(encoding='utf-8')
    except OSError:
        return '', ''
    marker = '## 口播逐字稿'
    if marker not in text:
        return '', ''
    body = text.split(marker, 1)[1]
    if '\n##' in body:
        body = body.split('\n##', 1)[0]
    body = body.strip()
    source = ''
    if body.startswith('来源：'):
        first, _, rest = body.partition('\n')
        source = first[3:].strip()
        body = rest.strip()
    return body, source


def import_archive_transcript(aid, wid, note_value, vault):
    content = read_content(aid, wid)
    if str(content.get('transcript') or '').strip():
        return content
    text, source = transcript_from_archive(note_value, vault)
    if not text:
        return content
    save_content(aid, wid, transcript=text, transcript_source=source or '归档笔记')
    return read_content(aid, wid)


def register(app, load_config, notes, llm, vca):
    api = Blueprint('accounts', __name__)
    pending = deque()
    cancel_events = {}
    worker_running = False
    if DB.is_file():
        with LOCK:
            for jid, persisted in job_runner.load_jobs(connect, mark_interrupted=True).items():
                JOBS.setdefault(jid, persisted)

    def drain_jobs():
        nonlocal worker_running
        while True:
            with LOCK:
                if not pending:
                    worker_running = False
                    return
                job, run = pending.popleft()
                if job.get('status') == 'cancelled':
                    continue
                job.update(status='running', started_at=time.time())
            job_runner.save_job(connect, job)
            try:
                run()
            except Exception as exc:
                job['errors'].append({'title':job.get('current', job['account']), 'error':str(exc)[:300]})
                job['status'] = 'failed'
            finally:
                with LOCK:
                    if job.get('status') not in ('cancelled', 'interrupted'):
                        job.update(stage='处理结束', stage_percent=None)
                    finished = time.time()
                    snapshot = {**job, 'finished_at': finished}
                job_runner.save_job(connect, snapshot)
                with LOCK:
                    job['finished_at'] = finished

    @api.errorhandler(ValueError)
    def invalid(exc):
        return jsonify(ok=False, error=str(exc)), 400

    def account(aid):
        with connect() as db:
            row = db.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        if not row:
            raise ValueError('账号不存在')
        return dict(row)

    @api.get('/api/library/settings')
    def get_settings():
        cfg = settings()
        return jsonify(wx_api=cfg['wx_api'], wx_download=cfg['wx_download'],
                       has_cookie=bool(cfg.get('douyin_cookie')), has_token=bool(cfg.get('wx_token')),
                       vault=str(notes.VAULT), jobs=list(JOBS.values()))

    @api.post('/api/library/settings')
    def save_settings():
        body = request.get_json() or {}
        with connect() as db:
            for key in ('wx_api', 'wx_download', 'wx_token', 'douyin_cookie'):
                val = str(body.get(key) or '').strip()
                if val:
                    if key in ('wx_api', 'wx_download'):
                        val = local_url(val)
                    db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, val))
        return jsonify(ok=True)

    @api.get('/api/library/connection')
    def connection():
        from providers.channels import probe_channels_status
        cfg = settings()
        start_mode = request.args.get('start', '').strip().lower()
        probe = probe_channels_status(cfg, timeout=0.8)
        starting = False
        if not probe['listening']:
            if start_mode in ('1', 'true', 'yes'):
                starting = trigger_wx_helper_async(force=True)
            elif start_mode == 'auto':
                # macOS needs an admin password dialog to start the helper, so never
                # pop it implicitly from background polling; wait for "检查视频号连接".
                starting = False if wx_mac.is_mac() else trigger_wx_helper_async(force=False, only_if_wechat_running=True)
            else:
                starting = is_wx_helper_starting()
            if starting:
                msg = '正在后台启动视频号助手，请确认系统授权提示并保持微信「视频号」窗口开启…'
                probe['message'] = msg
                probe['health_item'] = {
                    **probe['health_item'],
                    'summary': '正在启动视频号助手…',
                    'connection_message': msg,
                }
        data = dict(probe['raw'])
        data['listening'] = probe['listening']
        data['starting'] = starting
        data['live_clients'] = probe['live_clients']
        data['search_ready_clients'] = probe['search_ready_clients']
        data['wechat_running'] = probe['wechat_running']
        data['message'] = probe['message']
        data['health_item'] = probe['health_item']
        return jsonify(ok=True, data=data)

    @api.get('/api/library/search')
    def search():
        data = wx('/api/channels/contact/search', {'keyword': request.args.get('q', '')})
        return jsonify(items=[{'remote_id': x['contact']['username'], 'name': x['contact'].get('nickname', ''),
                               'avatar': x['contact'].get('headUrl') or x['contact'].get('avatarUrl') or ''}
                              for x in data.get('infoList', []) if x.get('contact', {}).get('username')])

    @api.get('/api/library/accounts')
    def accounts():
        with connect() as db:
            rows = db.execute('''SELECT a.*, COUNT(w.id) AS count,
                  COALESCE(SUM(w.unseen),0) AS new_count,
                  COALESCE(SUM(CASE WHEN TRIM(COALESCE(w.note,'')) <> '' THEN 1 ELSE 0 END),0) AS archive_count
                  FROM accounts a LEFT JOIN works w
                  ON a.id=w.account_id GROUP BY a.id
                  ORDER BY COALESCE(a.starred,0) DESC, a.rowid DESC''').fetchall()
            cats = list_categories(db)
        return jsonify(
            items=[{**dict(r), 'syncing': r['id'] in SYNCING,
                    'starred': bool(r['starred']) if 'starred' in r.keys() else False,
                    'new_count': int(r['new_count'] or 0)} for r in rows],
            categories=cats,
        )

    @api.get('/api/library/categories')
    def get_categories():
        with connect() as db:
            return jsonify(ok=True, items=list_categories(db))

    @api.post('/api/library/categories')
    def create_category():
        body = request.get_json() or {}
        name = str(body.get('name') or '').strip()[:60]
        if not name:
            raise ValueError('请输入分类名称')
        if name == '未分类':
            raise ValueError('「未分类」为系统默认分类，无需新建')
        with connect() as db:
            existing = {c['name'] for c in list_categories(db)}
            if name in existing:
                raise ValueError(f'分类「{name}」已存在')
            custom = _read_custom_categories(db)
            custom.append(name)
            _write_custom_categories(db, custom)
            cats = list_categories(db)
        return jsonify(ok=True, name=name, items=cats)

    @api.patch('/api/library/categories')
    def rename_category():
        body = request.get_json() or {}
        old_name = str(body.get('old_name') or '').strip()[:60]
        new_name = str(body.get('new_name') or '').strip()[:60]
        if not old_name or not new_name:
            raise ValueError('请填写原分类名和新分类名')
        if old_name == '未分类':
            raise ValueError('「未分类」为系统默认分类，不可重命名')
        if old_name == new_name:
            with connect() as db:
                return jsonify(ok=True, updated_accounts=0, merged=False, items=list_categories(db))
        with connect() as db:
            existing = {c['name'] for c in list_categories(db)}
            merged = new_name in existing
            cur = db.execute(
                "UPDATE accounts SET category=? WHERE COALESCE(NULLIF(TRIM(category), ''), '未分类')=?",
                (new_name, old_name),
            )
            updated_accounts = int(cur.rowcount or 0)
            custom = [c for c in _read_custom_categories(db) if c != old_name]
            if new_name != '未分类' and new_name not in custom:
                custom.append(new_name)
            _write_custom_categories(db, custom)
            cats = list_categories(db)
        return jsonify(ok=True, old_name=old_name, new_name=new_name,
                       updated_accounts=updated_accounts, merged=merged, items=cats)

    @api.delete('/api/library/categories')
    def delete_category():
        body = request.get_json(silent=True) or {}
        name = str(body.get('name') or request.args.get('name') or '').strip()[:60]
        fallback = str(body.get('fallback') or '未分类').strip()[:60] or '未分类'
        if not name:
            raise ValueError('请指定要删除的分类')
        if name == '未分类':
            raise ValueError('「未分类」为系统默认分类，不可删除')
        if fallback == name:
            fallback = '未分类'
        with connect() as db:
            cur = db.execute(
                "UPDATE accounts SET category=? WHERE COALESCE(NULLIF(TRIM(category), ''), '未分类')=?",
                (fallback, name),
            )
            moved_accounts = int(cur.rowcount or 0)
            custom = [c for c in _read_custom_categories(db) if c != name]
            _write_custom_categories(db, custom)
            cats = list_categories(db)
        return jsonify(ok=True, name=name, fallback=fallback, moved_accounts=moved_accounts, items=cats)

    @api.post('/api/library/douyin/resolve')
    def resolve_douyin():
        body = request.get_json() or {}
        url = str(body.get('url') or '').strip()
        if not url:
            raise ValueError('请先粘贴抖音账号主页链接')
        return jsonify(**resolve_douyin_profile(url))

    @api.post('/api/library/douyin/test-cookie')
    def test_douyin_cookie():
        body = request.get_json(silent=True) or {}
        raw_cookie = str(body.get('cookie') or '').strip()
        cookie = raw_cookie or str(settings().get('douyin_cookie') or '').strip()
        if not cookie:
            raise ValueError('尚未填写或保存抖音 Cookie，请先按指引复制并粘贴 Cookie')
        with connect() as db:
            row = db.execute("SELECT source FROM accounts WHERE platform='douyin' AND COALESCE(source,'')<>'' ORDER BY rowid DESC LIMIT 1").fetchone()
        probe_url = row['source'] if row else 'https://www.douyin.com/user/MS4wLjABAAAAwj7AJgZuzV9gDSFnQIPwLbCGyIZmUxzMugm3g-JNGI8'
        douyin_call({'action': 'test_cookie', 'url': probe_url, 'cookie': cookie}, timeout=45)
        msg = '抖音 Cookie 验证通过，可正常识别账号与同步作品'
        if raw_cookie:
            msg += '（当前为输入框待保存内容，请点击「保存抖音 Cookie」生效）'
        return jsonify(ok=True, valid=True, msg=msg)

    @api.post('/api/library/accounts')
    def add():
        body = request.get_json() or {}
        platform = body.get('platform')
        source = str(body.get('source') or '').strip()
        remote = str(body.get('remote_id') or '').strip()
        avatar = str(body.get('avatar') or '').strip()
        raw_name = str(body.get('name') or '').strip()[:100]
        if platform == 'douyin':
            if not raw_name:
                try:
                    prof = resolve_douyin_profile(source)
                except ValueError as exc:
                    err = str(exc)
                    if any(k in err for k in ('主页链接', '完整链接', '单条视频')):
                        raise
                    raise ValueError(f'未能自动匹配账号名称（{err}），请先保存有效 Cookie 或手动填写「账号名称 / 备注」') from exc
                remote = prof['remote_id']
                source = prof['source']
                name = str(prof.get('name') or '').strip()[:100]
                if not name:
                    raise ValueError('未能自动获取抖音账号名称，请手动填写「账号名称 / 备注」')
                avatar = avatar or str(prof.get('avatar') or '').strip()
            else:
                remote, source = parse_douyin_source(source)
                name = raw_name
        elif platform == 'channels':
            if not remote:
                raise ValueError('请先搜索视频号名称，再从结果中选择账号')
            name = (raw_name or remote)[:100]
        else:
            raise ValueError('请选择抖音或视频号')
        category = str(body.get('category') or '未分类').strip()[:60]
        with connect() as db:
            existing = db.execute('SELECT id FROM accounts WHERE platform=? AND remote_id=?', (platform, remote)).fetchone()
            aid = existing['id'] if existing else uuid.uuid4().hex
            db.execute('''INSERT INTO accounts(id,platform,remote_id,name,category,source,avatar) VALUES(?,?,?,?,?,?,?)
              ON CONFLICT(platform,remote_id) DO UPDATE SET name=excluded.name,category=excluded.category,
                avatar=CASE WHEN excluded.avatar<>'' THEN excluded.avatar ELSE accounts.avatar END''',
              (aid, platform, remote, name, category, source, avatar))
        return jsonify(ok=True, id=aid)

    @api.patch('/api/library/accounts/<aid>')
    def edit(aid):
        current = account(aid)
        body = request.get_json() or {}
        name = str(body.get('name') or current['name']).strip()[:100] or current['name']
        category = str(body.get('category') if body.get('category') is not None else current['category']).strip()[:60] or '未分类'
        source = current['source']
        remote = current['remote_id']
        if current['platform'] == 'douyin' and body.get('source') and str(body.get('source')).strip() != current['source']:
            remote, source = parse_douyin_source(str(body.get('source')).strip())
        starred = int(bool(body['starred'])) if 'starred' in body else int(bool(current.get('starred')))
        with connect() as db:
            db.execute('UPDATE accounts SET name=?,category=?,source=?,remote_id=?,starred=? WHERE id=?',
                       (name, category, source, remote, starred, aid))
        return jsonify(ok=True, starred=bool(starred))

    @api.post('/api/library/accounts/<aid>/star')
    def toggle_star(aid):
        current = account(aid)
        body = request.get_json(silent=True) or {}
        if 'starred' in body:
            nxt = 1 if body['starred'] else 0
        else:
            nxt = 0 if current.get('starred') else 1
        with connect() as db:
            db.execute('UPDATE accounts SET starred=? WHERE id=?', (nxt, aid))
        return jsonify(ok=True, starred=bool(nxt))

    @api.post('/api/library/accounts/<aid>/clear-error')
    def clear_account_error(aid):
        account(aid)
        with connect() as db:
            db.execute("UPDATE accounts SET error='' WHERE id=?", (aid,))
        return jsonify(ok=True)

    @api.post('/api/library/accounts/batch')
    def batch_accounts():
        body = request.get_json() or {}
        action = body.get('action')
        ids = body.get('ids')
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) or not i.strip() for i in ids):
            raise ValueError('请先选择至少 1 个账号')
        ids = list(dict.fromkeys(ids))
        if action == 'delete':
            with LOCK:
                for aid in ids:
                    SYNCING.discard(aid)
            with connect() as db:
                for aid in ids:
                    db.execute('DELETE FROM work_content WHERE account_id=?', (aid,))
                    db.execute('DELETE FROM works WHERE account_id=?', (aid,))
                    db.execute('DELETE FROM accounts WHERE id=?', (aid,))
            return jsonify(ok=True, count=len(ids))
        if action == 'categorize':
            category = str(body.get('category') or '未分类').strip()[:60] or '未分类'
            with connect() as db:
                db.executemany('UPDATE accounts SET category=? WHERE id=?', [(category, aid) for aid in ids])
            return jsonify(ok=True, count=len(ids), category=category)
        raise ValueError('批量操作类型无效')

    @api.delete('/api/library/accounts/<aid>')
    def remove(aid):
        account(aid)
        with LOCK:
            SYNCING.discard(aid)
        with connect() as db:
            db.execute('DELETE FROM work_content WHERE account_id=?', (aid,))
            db.execute('DELETE FROM works WHERE account_id=?', (aid,))
            db.execute('DELETE FROM accounts WHERE id=?', (aid,))
        return jsonify(ok=True)

    @api.post('/api/library/accounts/<aid>/refresh')
    def sync(aid):
        a = account(aid)
        options = refresh_options()
        with LOCK:
            if aid in SYNCING:
                return jsonify(ok=True, syncing=True)
            SYNCING.add(aid)
        threading.Thread(target=refresh, args=(a,*options), daemon=True).start()
        return jsonify(ok=True)

    @api.post('/api/library/refresh-all')
    def sync_all():
        options = refresh_options()
        with connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM accounts ORDER BY rowid DESC')]
        queued = []
        with LOCK:
            for a in rows:
                if a['id'] in SYNCING:
                    continue
                SYNCING.add(a['id'])
                queued.append(a)
        if queued:
            threading.Thread(target=refresh_accounts, args=(queued,*options), daemon=True).start()
        return jsonify(ok=True, count=len(queued))

    @api.post('/api/library/accounts/<aid>/seen')
    def mark_seen(aid):
        account(aid)
        with connect() as db:
            db.execute('UPDATE works SET unseen=0 WHERE account_id=? AND unseen=1', (aid,))
        return jsonify(ok=True)

    @api.get('/api/library/works')
    @api.get('/api/library/accounts/<aid>/works')
    def works(aid=None):
        a = account(aid) if aid else None
        query = request.args.get('q', '').strip().casefold()
        page = max(1, int(request.args.get('page', 1)))
        sort = request.args.get('sort') or 'platform'
        archived = request.args.get('archived', '').lower() in ('1', 'true', 'yes') or sort == 'archived'
        saved_only = sort == 'saved'
        commerce_only = sort == 'commerce' or request.args.get('commerce', '').lower() in ('1', 'true', 'yes')
        if sort in ('archived', 'saved', 'commerce'):
            sort = 'platform'
        if sort not in ('platform', 'likes', 'collects', 'comments', 'shares', 'published'):
            sort = 'platform'
        with connect() as db:
            clauses, values = [], []
            if aid:
                clauses.append('w.account_id=?')
                values.append(aid)
            if request.args.get('platform') in ('douyin', 'channels'):
                clauses.append('a.platform=?')
                values.append(request.args['platform'])
            if request.args.get('category'):
                clauses.append('a.category=?')
                values.append(request.args['category'])
            if saved_only:
                clauses.append("(COALESCE(c.transcript,'') <> '' OR COALESCE(c.analysis,'') <> '' OR COALESCE(c.commerce_json,'') <> '')")
            if commerce_only:
                clauses.append("COALESCE(c.commerce_json,'') <> ''")
            if archived:
                clauses.append("TRIM(COALESCE(w.note,'')) <> ''")
            if commerce_only:
                clauses.append("vca_review(c.commerce_json,coalesce(nullif(c.transcript,''),w.title))='suspected'")
            if query:
                tri = db.execute("SELECT instr(sql, 'trigram') FROM sqlite_master WHERE name='works_fts'").fetchone()[0]
                if tri and '\n' not in query and '\x00' not in query:
                    if len(query) >= 3:
                        grams = list(dict.fromkeys(query[i:i+3] for i in range(len(query)-2)))[:12]
                        joiner = ' AND '
                    else:
                        # Look up complete tokens rather than scanning every caption/ASR text.
                        # Broad prefixes use the literal fallback to bound the MATCH expression.
                        bound = ord(query[-1])+1
                        grams = None
                        if bound <= 0x10ffff and not 0xd800 <= bound <= 0xdfff:
                            grams = [r[0] for r in db.execute("""SELECT term FROM works_vocabulary
                                WHERE term>=? AND term<? LIMIT 129""",(query,query[:-1]+chr(bound)))]
                            if len(grams)>128:
                                grams = None
                        joiner = ' OR '
                    if grams:
                        terms = ['"'+g.replace('"','""')+'"' for g in grams]
                        clauses.append('w.rowid IN (SELECT rowid FROM works_fts WHERE works_fts MATCH ?)')
                        values.append(joiner.join(terms))
                    elif grams == []:
                        clauses.append('0')
                if all('\u3400' <= ch <= '\u9fff' for ch in query):
                    # Case folding cannot change a Han character.
                    clauses.append("(instr(w.title,?) OR instr(c.transcript,?) OR instr(c.analysis,?))")
                    values.extend([query]*3)
                else:
                    clauses.append("""instr(vca_fold(coalesce(w.title,'') || char(10) ||
                        coalesce(c.transcript,'') || char(10) || coalesce(c.analysis,'')), ?) > 0""")
                    values.append(query)
            where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
            source = """ FROM works w JOIN accounts a ON a.id=w.account_id
                LEFT JOIN work_content c ON c.account_id=w.account_id AND c.work_id=w.id""" + where
            order = ('w.position,w.rowid' if sort=='platform' else
                     f'w.{sort} DESC,w.position,w.rowid')
            # All projections in the response see the same committed page and count.
            db.execute('BEGIN')
            if not aid and request.args.get('group') == 'account':
                groups = db.execute(f"""SELECT id,name,platform,count(*) AS total FROM (
                    SELECT a.id,a.name,a.platform,row_number() OVER (ORDER BY {order}) AS rank
                    {source}) GROUP BY id ORDER BY min(rank)""",values).fetchall()
                return jsonify(total=sum(g['total'] for g in groups), groups=[dict(g) for g in groups])
            total = db.execute('SELECT count(*)'+source,values).fetchone()[0]
            start = (page-1)*40
            rows = []
            if start < total:
                # Materialize only the forty selected IDs before reading any cold media.
                rows = db.execute("""WITH page AS MATERIALIZED (SELECT w.rowid AS rid""" + source +
                    ' ORDER BY '+order+' LIMIT 40 OFFSET ?) SELECT w.data,w.cover,'+
                    "coalesce(json_extract(w.data,'$.avatar'),vca_asset(w.asset_id,'avatar')) AS avatar,"+
                    """w.published,w.account_id,w.position,w.note,w.unseen,a.name AS account_name,
                    a.platform AS account_platform,c.transcript,c.analysis,c.updated,c.error,c.exported_updated,c.commerce_json,c.media_path,c.evidence_json
                    FROM page JOIN works w ON w.rowid=page.rid JOIN accounts a ON a.id=w.account_id
                    LEFT JOIN work_content c ON c.account_id=w.account_id AND c.work_id=w.id ORDER BY """+order,
                    [*values,start]).fetchall()
            page_dicts = []
            for r in rows:
                d_row = json.loads(r['data'])
                d_row['account_id'] = r['account_id']
                d_row['published'] = r['published']
                page_dicts.append(d_row)
            signals_map = analytics.work_signals_map(db, page_dicts)
        items = []
        for offset,r in enumerate(rows):
            item = json.loads(r['data'])
            item.pop('raw',None)
            media_file = media_store.resolve_work_media(item['id'], r['media_path'], r['account_platform'])
            ev = {}
            if r['evidence_json']:
                try:
                    ev = json.loads(r['evidence_json'])
                except (TypeError, ValueError):
                    ev = {}
            sig = signals_map.get((r['account_id'], item['id'])) or {}
            item.update(cover=r['cover'],avatar=r['avatar'],published=r['published'],account_id=r['account_id'],account_name=r['account_name'],
                        account_platform=r['account_platform'],note=r['note'],has_transcript=bool(r['transcript']),
                        content_error=r['error'] or '',new=bool(r['unseen']),cached=r['position']>=1000000,
                        export_stale=bool(r['note'] and r['updated'] and r['exported_updated']!=r['updated']),
                        has_media=bool(media_file),
                        media_size=media_file.stat().st_size if media_file else 0,
                        hard_proof=bool(ev.get('hard_proof')),
                        hard_proof_labels=ev.get('labels') or [],
                        evidence=ev,
                        signals=sig,
                        index=start+offset+1)
            item['commerce'] = saved_review(r['commerce_json'],r['transcript'] or item.get('title',''))
            item['has_analysis'] = bool(r['analysis']) or item['commerce'].get('status') in ('suspected','no_signal','uncertain','error')
            if not item['has_transcript'] and item.get('note'):
                imported = import_archive_transcript(item['account_id'], item['id'], item['note'], notes.VAULT)
                if imported.get('transcript'):
                    item['has_transcript'] = True
            items.append(item)
        return jsonify(account={**a, 'syncing': aid in SYNCING} if a else None, total=total, page=page, sort=sort, archived=archived, commerce=commerce_only, items=items)

    @api.get('/api/library/accounts/<aid>/works/<wid>/note')
    def work_note(aid, wid):
        a = account(aid)
        with connect() as db:
            row = db.execute(
                'SELECT data,note FROM works WHERE account_id=? AND id=?',
                (aid, wid)).fetchone()
        if not row:
            raise ValueError('作品不存在，请刷新列表后重试')
        note_value = str(row['note'] or '').strip()
        if not note_value:
            raise ValueError('这条作品还没有归档内容')
        note_path = Path(note_value)
        if not note_path.is_absolute():
            note_path = notes.VAULT / note_path
        note_path = note_path.resolve()
        vault = Path(notes.VAULT).resolve()
        try:
            note_path.relative_to(vault)
        except ValueError:
            raise ValueError('归档文件位置无效')
        if not note_path.is_file():
            raise ValueError('归档文件已移动或不存在，请重新处理这条作品')
        if note_path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError('归档文件超过 2 MB，请在 Obsidian 中查看')
        item = json.loads(row['data'])
        return jsonify(
            title=item.get('title') or note_path.stem,
            account=a['name'], platform=a['platform'],
            content=note_path.read_text(encoding='utf-8'),
            path=str(note_path),
            updated=datetime.fromtimestamp(note_path.stat().st_mtime).strftime('%Y-%m-%d %H:%M'))

    @api.get('/api/library/accounts/<aid>/works/<wid>/content')
    def work_content(aid,wid):
        a=account(aid)
        with connect() as db:
            row=db.execute('SELECT data,note FROM works WHERE account_id=? AND id=?',(aid,wid)).fetchone()
        if not row:
            raise ValueError('作品不存在')
        item=json.loads(row['data']); content=read_content(aid,wid)
        if not str(content.get('transcript') or '').strip():
            content = import_archive_transcript(aid, wid, row['note'], notes.VAULT)
        with LOCK:
            job=next((j for j in JOBS.values() if j.get('account_id')==aid and wid in j.get('ids',[]) and j['status'] in ('queued','running')),None)
            processing={'status':job['status'],'stage':job.get('stage',''),'id':job['id']} if job else None
        media_file = media_store.resolve_work_media(wid, content.get('media_path', ''), a['platform'])
        media_size = media_file.stat().st_size if media_file else 0
        evidence = {}
        if content.get('evidence_json'):
            try:
                evidence = json.loads(content['evidence_json'])
            except (TypeError, ValueError):
                evidence = {}
        with connect() as db:
            snaps = [
                dict(s) for s in db.execute(
                    """SELECT captured_at, likes, collects, comments, shares
                       FROM work_snapshots WHERE account_id=? AND work_id=?
                       ORDER BY captured_at DESC LIMIT 20""",
                    (aid, wid),
                ).fetchall()
            ]
            sig = analytics.work_signals_map(db, [{**item, 'account_id': aid}]).get((aid, wid)) or {}
        return jsonify(title=item.get('title',''), account=a['name'], platform=a['platform'],
            content=content_markdown(item,content), transcript=content.get('transcript',''),
            analysis=content.get('analysis',''), updated=content.get('updated',''),
            commerce=saved_review(content.get('commerce_json'), content.get('transcript') or item.get('title','')),
            evidence=evidence, signals=sig, snapshots=list(reversed(snaps)),
            error=content.get('error',''), is_video=bool(item.get('is_video')),
            processing=processing, path=row['note'] or '',
            has_media=bool(media_file), media_path=str(media_file) if media_file else '',
            media_name=media_file.name if media_file else '', media_size=media_size,
            export_stale=bool(row['note'] and content.get('updated')!=content.get('exported_updated')))

    @api.get('/api/library/accounts/<aid>/works/<wid>/media')
    def stream_work_media(aid, wid):
        a = account(aid)
        with connect() as db:
            row = db.execute('SELECT 1 FROM works WHERE account_id=? AND id=?', (aid, wid)).fetchone()
        if not row:
            raise ValueError('作品不存在')
        content = read_content(aid, wid)
        media_file = media_store.resolve_work_media(wid, content.get('media_path', ''), a['platform'])
        if not media_file or not media_file.is_file():
            return jsonify(ok=False, error='本地音视频文件不存在'), 404
        return send_file(media_file, conditional=True)

    @api.post('/api/library/accounts/<aid>/works/<wid>/reveal-media')
    def reveal_work_media(aid, wid):
        a = account(aid)
        with connect() as db:
            row = db.execute('SELECT 1 FROM works WHERE account_id=? AND id=?', (aid, wid)).fetchone()
        if not row:
            raise ValueError('作品不存在')
        content = read_content(aid, wid)
        media_file = media_store.resolve_work_media(wid, content.get('media_path', ''), a['platform'])
        if not media_file:
            raise ValueError('当前作品没有已下载的本地音视频（可能已被清理或直接使用平台字幕）')
        media_store.reveal_in_explorer(media_file)
        return jsonify(
            ok=True,
            path=str(media_file),
            folder=str(media_file.parent),
            desktop_isolated=media_store.current_desktop_isolated(),
        )

    @api.post('/api/library/accounts/<aid>/works/<wid>/delete-media')
    def delete_single_work_media(aid, wid):
        a = account(aid)
        with connect() as db:
            row = db.execute('SELECT 1 FROM works WHERE account_id=? AND id=?', (aid, wid)).fetchone()
        if not row:
            raise ValueError('作品不存在')
        content = read_content(aid, wid)
        media_file = media_store.resolve_work_media(wid, content.get('media_path', ''), a['platform'])
        freed = 0
        deleted = 0
        if media_file:
            stored = str(content.get('media_path') or '').strip()
            trusted = bool(stored and Path(stored) == media_file)
            freed = media_store.delete_single_media_file(media_file, trusted=trusted)
            deleted = 1 if freed or not media_file.exists() else 0
        save_content(aid, wid, media_path='')
        return jsonify(ok=True, deleted_files=deleted, freed_bytes=freed)

    @api.post('/api/library/accounts/<aid>/delete-media')
    def delete_batch_work_media(aid):
        a = account(aid)
        body = request.get_json() or {}
        ids = body.get('ids')
        if not isinstance(ids, list) or not ids or len(ids) > 200 or any(not isinstance(i, str) or not i.strip() for i in ids):
            raise ValueError('请先选择 1 到 200 条作品')
        ids = list(dict.fromkeys(ids))
        deleted = 0
        freed = 0
        for wid in ids:
            content = read_content(aid, wid)
            media_file = media_store.resolve_work_media(wid, content.get('media_path', ''), a['platform'])
            if media_file:
                stored = str(content.get('media_path') or '').strip()
                trusted = bool(stored and Path(stored) == media_file)
                size = media_store.delete_single_media_file(media_file, trusted=trusted)
                if size or not media_file.exists():
                    deleted += 1
                    freed += size
            if content:
                save_content(aid, wid, media_path='')
        return jsonify(ok=True, deleted_files=deleted, freed_bytes=freed)

    @api.get('/api/library/media-stats')
    def get_media_stats():
        return jsonify(ok=True, **media_store.media_stats(connect=connect))

    @api.post('/api/library/open-folder')
    def open_library_folder():
        body = request.get_json(silent=True) or {}
        kind = str(body.get('kind') or 'media').strip().lower()
        target = {
            'vault': notes.VAULT,
            'wx': app_paths.wx_downloads_dir(),
            'wx_channels': app_paths.wx_downloads_dir(),
            'workspace': app_paths.work_media_dir(),
            'library': app_paths.video_library_dir(),
            'video_library': app_paths.video_library_dir(),
            'media': app_paths.media_base_dir(),
        }.get(kind, app_paths.media_base_dir())
        if kind in ('wx', 'wx_channels'):
            try:
                stats = media_store.media_stats(connect=connect)
                wx_scope = next((s for s in stats.get('scopes', []) if s.get('key') == 'wx_channels'), None)
                raw_path = str((wx_scope or {}).get('path') or '').split('（')[0].strip()
                if raw_path and Path(raw_path).is_dir():
                    target = Path(raw_path)
            except Exception:
                pass
        target.mkdir(parents=True, exist_ok=True)
        media_store.reveal_in_explorer(target)
        return jsonify(ok=True, path=str(target), desktop_isolated=media_store.current_desktop_isolated())

    @api.post('/api/library/media-cleanup')
    def post_media_cleanup():
        body = request.get_json() or {}
        scopes = body.get('scopes') or ['workspace', 'wx_channels']
        return jsonify(media_store.cleanup_scopes(scopes, connect=connect))

    @api.post('/api/library/accounts/<aid>/build-transcripts')
    def build_transcripts(aid):
        return analyze(aid,missing=True)

    @api.post('/api/library/accounts/<aid>/build-reviews')
    def build_reviews(aid):
        return analyze(aid,saved=True)

    @api.post('/api/library/accounts/<aid>/process-pending')
    def process_pending(aid):
        return analyze(aid, pending_smart=True)

    @api.post('/api/library/accounts/<aid>/export')
    def export_content(aid):
        a=account(aid);body=request.get_json()
        ids=body.get('ids') if isinstance(body,dict) else None
        if not isinstance(ids,list) or not ids or len(ids)>200 or any(not isinstance(i,str) or not i.strip() for i in ids):
            raise ValueError('请选择 1 到 200 条作品导出')
        ids=list(dict.fromkeys(ids))
        with connect() as db:
            rows=[db.execute('SELECT data,note FROM works WHERE account_id=? AND id=?',(aid,wid)).fetchone() for wid in ids]
        if any(row is None for row in rows):
            raise ValueError('作品不存在，请重新选择')
        safe=lambda value: re.sub(r'[\\/:*?"<>|\x00-\x1f]','_',str(value)).strip('. ')[:60] or '未分类'
        target=(notes.VAULT/notes.LIBRARY_SUBDIR/'对标账号'/safe(a['category'])/(safe(a['name'])+'_'+aid[:6])).resolve()
        target.relative_to(Path(notes.VAULT).resolve())
        exported=[]
        skipped=0
        for wid,row in zip(ids,rows):
            item=json.loads(row['data']);content=read_content(aid,wid)
            if not str(content.get('transcript') or '').strip():
                content=import_archive_transcript(aid,wid,row['note'],notes.VAULT)
            if item.get('is_video') and not str(content.get('transcript') or '').strip():
                skipped+=1
                continue
            dest=target/(safe(item.get('title'))+'_'+hashlib.sha256(wid.encode()).hexdigest()[:12]+'_project.md')
            write_markdown_file(dest, export_markdown(a,item,content,wid))
            save_content(aid,wid,exported_path=str(dest),exported_updated=content.get('updated',''))
            with connect() as db:
                db.execute('UPDATE works SET note=? WHERE account_id=? AND id=?',(str(dest),aid,wid))
            exported.append(str(dest))
        if not exported:
            raise ValueError('所选作品还没有口播逐字稿，请先获取口播再导出')
        return jsonify(ok=True,count=len(exported),skipped=skipped,paths=exported)

    @api.get('/api/library/jobs')
    def jobs():
        with LOCK:
            items = json.loads(json.dumps(list(JOBS.values())))
        waiting = 0
        for item in items:
            if item['status'] == 'queued':
                waiting += 1
                item['queue_position'] = waiting
        # Always keep active tasks visible even with a long completed history.
        active = [j for j in items if j['status'] in ('queued', 'running')]
        finished = [j for j in items if j['status'] not in ('queued', 'running')][-100:]
        visible = finished + active
        try:
            with connect() as db:
                acc_plat = {r['id']: r['platform'] for r in db.execute('SELECT id,platform FROM accounts').fetchall()}
                for j in visible[-30:]:
                    aid = j.get('account_id', '')
                    ids = [str(x) for x in (j.get('ids') or [])]
                    if not aid or not ids:
                        continue
                    ji_rows = {
                        r['work_id']: dict(r)
                        for r in db.execute(
                            'SELECT work_id,title,status,stage,error FROM job_items WHERE job_id=?',
                            (j['id'],),
                        ).fetchall()
                    }
                    placeholders = ','.join('?' for _ in ids)
                    w_rows = {
                        r['id']: dict(r)
                        for r in db.execute(
                            f"""SELECT w.id, w.title, w.note, c.transcript, c.commerce_json, c.media_path
                                FROM works w
                                LEFT JOIN work_content c ON c.account_id=w.account_id AND c.work_id=w.id
                                WHERE w.account_id=? AND w.id IN ({placeholders})""",
                            (aid, *ids),
                        ).fetchall()
                    }
                    saved_set = set(str(x) for x in (j.get('saved') or []))
                    plat = acc_plat.get(aid, '')
                    details = []
                    for wid in ids:
                        ji = ji_rows.get(wid) or {}
                        wr = w_rows.get(wid) or {}
                        title = wr.get('title') or ji.get('title') or wid
                        transcript = wr.get('transcript') or ''
                        review = saved_review(wr.get('commerce_json'), transcript or title)
                        status = ji.get('status') or ('done' if wid in saved_set else 'queued')
                        if status == 'queued' and wid in saved_set:
                            status = 'done'
                        media_file = media_store.resolve_work_media(wid, wr.get('media_path', ''), plat)
                        details.append({
                            'id': wid,
                            'title': title,
                            'status': status,
                            'stage': ji.get('stage') or '',
                            'error': ji.get('error') or '',
                            'has_transcript': bool(transcript),
                            'commerce': review,
                            'has_media': bool(media_file),
                            'note': wr.get('note') or '',
                        })
                    j['items_detail'] = details
        except Exception:
            pass
        return jsonify(items=visible)

    @api.post('/api/library/jobs/<jid>/cancel')
    def cancel_job(jid):
        with LOCK:
            job = JOBS.get(jid)
            if not job:
                raise ValueError('任务不存在')
            if job['status'] not in ('queued', 'running'):
                return jsonify(ok=True, status=job['status'])
            ev = cancel_events.get(jid)
            if ev:
                ev.set()
            if job['status'] == 'queued':
                job.update(status='cancelled', stage='已取消', stage_percent=None, finished_at=time.time())
            else:
                job.update(stage='正在取消未开始项…')
        job_runner.save_job(connect, job)
        return jsonify(ok=True, status=job['status'])

    @api.post('/api/library/jobs/<jid>/retry-failed')
    @api.post('/api/library/jobs/<jid>/resume')
    def resume_or_retry_job(jid):
        with LOCK:
            job = JOBS.get(jid)
        if not job:
            raise ValueError('任务不存在')
        if job['status'] in ('queued', 'running'):
            raise ValueError('任务仍在运行中')
        remaining = job_runner.unfinished_work_ids(connect, job)
        if not remaining:
            raise ValueError('没有需要重试或继续的未完成作品')
        return enqueue_job(job['account_id'], remaining, job.get('mode') or 'smart',
                           job.get('destination') or 'project', force_review=True)

    @api.post('/api/library/jobs/clear-completed')
    def clear_completed_jobs():
        with LOCK:
            done_ids = [jid for jid, job in JOBS.items() if job.get('status') == 'done']
            for jid in done_ids:
                JOBS.pop(jid, None)
                cancel_events.pop(jid, None)
        db_deleted = job_runner.delete_completed_jobs(connect, done_ids)
        return jsonify(ok=True, count=max(len(done_ids), db_deleted))

    @api.delete('/api/library/jobs/<jid>')
    def delete_job(jid):
        with LOCK:
            job = JOBS.get(jid)
            if not job:
                raise ValueError('任务不存在')
            if job.get('status') in ('queued', 'running'):
                raise ValueError('进行中或排队中的任务无法移除，请先取消任务')
            JOBS.pop(jid, None)
            cancel_events.pop(jid, None)
        job_runner.delete_jobs(connect, [jid])
        return jsonify(ok=True, id=jid)

    @api.get('/api/library/capabilities')
    def capabilities():
        response = jsonify(analysis_modes=ANALYSIS_MODES, max_selection=200, task_queue=True,
                           project_storage=True, content_search=True, batch_transcripts=True,
                           batch_reviews=True, smart_mode=True, process_pending=True,
                           persistent_jobs=True, job_cancel=True)
        response.headers['Cache-Control'] = 'no-store'
        return response

    def enqueue_job(aid, ids, mode, destination, kind='', force_review=False):
        nonlocal worker_running
        a = account(aid)
        if not ids:
            raise ValueError('请先勾选至少 1 条作品')
        if mode not in ANALYSIS_MODES:
            raise ValueError('当前服务不支持所选处理方式，请重启控制台并刷新页面后重试')
        cfg = load_config()
        with connect() as db:
            rows = [db.execute('SELECT data,media_meta FROM works WHERE account_id=? AND id=?', (aid, vid)).fetchone() for vid in ids]
        if any(r is None for r in rows):
            raise ValueError('所选作品已变化，请刷新列表后重新选择')
        if mode in ('video', 'text') and not cfg.get('api_key'):
            raise ValueError('请先在设置中配置分析模型和 API Key')
        if mode == 'smart' and not cfg.get('api_key'):
            has_video = any(json.loads(r['data']).get('is_video') for r in rows)
            if not has_video:
                raise ValueError('请先在设置中配置分析模型和 API Key')
        jid = uuid.uuid4().hex
        cancel_ev = threading.Event()
        job = {'id':jid, 'account':a['name'], 'account_id':aid, 'ids':ids, 'mode':mode,
               'destination':destination, 'saved':[], 'status':'queued', 'done':0, 'total':len(ids), 'errors':[], 'notes':[],
               'created_at':time.time(), 'stage':'等待处理', 'stage_percent':None,
               **({'kind':kind} if kind else {})}

        def progress(stage, percent=None, detail=''):
            with LOCK:
                if job.get('stage') != stage:
                    job['stage_started_at'] = time.time()
                job.update(stage=stage, stage_percent=percent, stage_detail=detail, updated_at=time.time())

        def run():
            safe = lambda s: re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', s).strip('. ')[:60] or '未分类'
            target = (notes.VAULT / notes.LIBRARY_SUBDIR / '对标账号' / safe(a['category']) / (safe(a['name'])+'_'+aid[:6])).resolve()
            work_contexts = []
            for row in rows:
                item = json.loads(row['data'])
                if not item.get('raw'):
                    item['raw'] = json.loads(row['media_meta'] or '{}')
                work_contexts.append(item)

            def stage1_prepare(item):
                with LOCK:
                    job['current'] = item['title']
                progress('准备处理')
                job_runner.save_job_item(connect, jid, item['id'], item['title'], 'running', '准备处理')
                cached = read_content(aid, item['id'])
                transcript = cached.get('transcript') or ''
                transcript_source = cached.get('transcript_source') or ''
                if mode in ('smart', 'video', 'transcript'):
                    if item.get('is_video'):
                        if not transcript:
                            from transcripts import acquire
                            kwargs = {}
                            sig = inspect.signature(acquire)
                            if 'retain_dir' in sig.parameters:
                                kwargs['retain_dir'] = media_store.work_dir(aid, item['id'])
                            acquired = acquire(item, a, vca, notes, wx, settings(), progress, **kwargs)
                            transcript = acquired['text']
                            transcript_source = acquired['source']
                            if not transcript.strip():
                                raise ValueError('没有识别到口播文字')
                            # Commit speech before calling the analysis model, so failure is retryable without downloading again.
                            fields = {'transcript': transcript, 'transcript_source': transcript_source}
                            if acquired.get('media_path'):
                                fields['media_path'] = acquired['media_path']
                            save_content(aid, item['id'], **fields)
                        else:
                            progress('已复用项目逐字稿', 100)
                    elif mode in ('video', 'transcript'):
                        raise ValueError('该作品不是视频，请选择识别发布文案带货')
                return {'cached': cached, 'transcript': transcript, 'transcript_source': transcript_source,
                        'transcript_ready': True, 'needs_asr': False}

            def stage2_asr(item, res):
                return res

            def stage3_finalize(item, res):
                cached = res['cached']
                transcript = res['transcript']
                transcript_source = res['transcript_source']
                if transcript.strip() and mode in ('smart', 'video', 'text') and cfg.get('api_key') and cfg.get('asr_proofread', True):
                    if force_review or ' · AI校对' not in str(transcript_source):
                        progress('正在校对口播错别字', detail='结合上下文修正语音识别同音错字，保留原口吻')
                        corrected, accepted = proofread_transcript(llm.chat, cfg, transcript)
                        if accepted:
                            base_src = str(transcript_source or '').replace(' · AI校对', '').strip()
                            transcript_source = f'{base_src} · AI校对' if base_src else 'AI校对'
                            transcript = corrected
                            save_content(aid, item['id'], transcript=transcript, transcript_source=transcript_source)
                if mode == 'smart':
                    target_text = transcript or item.get('title', '')
                    existing_review = saved_review(cached.get('commerce_json'), target_text)
                    if cfg.get('api_key'):
                        if force_review or existing_review.get('status') not in ('suspected', 'no_signal', 'uncertain'):
                            progress('正在识别带货', detail='只核对原文中的产品推荐与购买引导，不改写、不扩写')
                            review = analyze_commerce(llm.chat, cfg, target_text,
                                                      'transcript' if transcript else 'title')
                            save_content(aid, item['id'], analysis='', analysis_mode='smart',
                                         commerce_json=json.dumps(review, ensure_ascii=False))
                        else:
                            progress('已复用带货识别结果', 100)
                    elif transcript:
                        save_content(aid, item['id'], error='已保存逐字稿，配置分析模型后可自动识别带货')
                elif mode != 'transcript':
                    progress('正在识别带货', detail='只核对原文中的产品推荐与购买引导，不改写、不扩写')
                    review = analyze_commerce(llm.chat, cfg, transcript or item.get('title', ''),
                                              'transcript' if transcript else 'title')
                    save_content(aid, item['id'], analysis='', analysis_mode=mode,
                                 commerce_json=json.dumps(review, ensure_ascii=False))
                elif transcript:
                    save_content(aid, item['id'], error='')
                progress('已保存到项目数据库', 100)
                with LOCK:
                    job['saved'].append(item['id'])
                latest = read_content(aid, item['id'])
                with connect() as db:
                    existing = db.execute('SELECT note FROM works WHERE account_id=? AND id=?', (aid, item['id'])).fetchone()
                if existing and existing['note'] and latest.get('transcript'):
                    refresh_exported_note(a, item, latest, existing['note'])
                    save_content(aid, item['id'], exported_path=str(existing['note']), exported_updated=latest.get('updated', ''))
                if destination != 'project':
                    progress('正在写入知识库')
                    target.mkdir(parents=True, exist_ok=True)
                    dest = target / (safe(item['title']) + '_' + safe(item['id']) + '_' + mode + '.md')
                    metrics = '\n'.join(f'- {label}：{item.get(key) if item.get(key) is not None else "平台未提供"}' for key, label in [('likes', '点赞'), ('collects', '收藏'), ('comments', '评论'), ('shares', '分享')])
                    front = '\n'.join(f'{k}: {json.dumps(v, ensure_ascii=False)}' for k, v in {'account': a['name'], 'platform': a['platform'], 'video_id': item['id'], 'source_url': item.get('url', ''), 'analysis_mode': mode, 'updated': time.strftime('%Y-%m-%d %H:%M:%S')}.items())
                    text = f'---\n{front}\n---\n\n# {item["title"]}\n\n## 原始发布文案\n\n{item["title"]}\n\n## 采集时互动数据\n\n{metrics}\n'
                    if transcript:
                        text += '\n## 口播逐字稿\n\n来源：' + transcript_source + '\n\n' + transcript
                    temp = dest.with_suffix('.md.tmp')
                    temp.write_text(text, encoding='utf-8')
                    temp.replace(dest)
                    with connect() as db:
                        db.execute('UPDATE works SET note=? WHERE account_id=? AND id=?', (str(dest), aid, item['id']))
                    with LOCK:
                        job['notes'].append(str(dest))
                with LOCK:
                    job['done'] += 1
                job_runner.save_job_item(connect, jid, item['id'], item['title'], 'done', '已完成')
                job_runner.save_job(connect, job)

            def on_error(item, exc):
                try:
                    if mode != 'transcript':
                        latest = read_content(aid, item['id'])
                        review_error = {'status': 'error', 'suspected': False, 'reasons': [], 'excerpts': [],
                                        'source_hash': source_hash(latest.get('transcript') or item.get('title', '')),
                                        'reason': str(exc)[:300]}
                        save_content(aid, item['id'], commerce_json=json.dumps(review_error, ensure_ascii=False))
                    save_content(aid, item['id'], error=str(exc)[:300])
                except ValueError:
                    pass  # Account/work may have been deleted while this job was running.
                with LOCK:
                    job['errors'].append({'title': item['title'], 'error': str(exc)[:300]})
                    job['done'] += 1
                job_runner.save_job_item(connect, jid, item['id'], item['title'], 'failed', '失败', str(exc)[:300])
                job_runner.save_job(connect, job)

            def on_cancelled(item):
                job_runner.save_job_item(connect, jid, item['id'], item['title'], 'cancelled', '已取消')

            dl_workers = 1 if len(work_contexts) <= 1 else 2
            llm_workers = 1 if len(work_contexts) <= 1 else 3
            job_runner.run_pipeline(
                work_contexts, cancel_ev, stage1_prepare, stage2_asr, stage3_finalize,
                on_error, on_cancelled, download_workers=dl_workers, llm_workers=llm_workers,
            )
            with LOCK:
                if cancel_ev.is_set():
                    job['status'] = 'cancelled'
                    job['stage'] = '已取消'
                elif len(job['errors']) == job['total']:
                    job['status'] = 'failed'
                elif job['errors']:
                    job['status'] = 'partial'
                else:
                    job['status'] = 'done'

        with LOCK:
            for existing in JOBS.values():
                if (existing['status'] in ('queued','running') and existing.get('account_id') == aid
                        and existing.get('mode') == mode and existing.get('destination','obsidian') == destination and set(existing.get('ids', [])) == set(ids)):
                    return jsonify(ok=True, id=existing['id'], duplicate=True)
            JOBS[jid] = job
            cancel_events[jid] = cancel_ev
        job_runner.save_job(connect, job)
        for row in rows:
            item = json.loads(row['data'])
            job_runner.save_job_item(connect, jid, item['id'], item.get('title', ''), 'queued', '排队中')
        with LOCK:
            pending.append((job, run))
            if not worker_running:
                worker_running = True
                threading.Thread(target=drain_jobs, daemon=True).start()
        return jsonify(ok=True, id=jid, queued=True, count=len(ids))

    @api.post('/api/library/accounts/<aid>/analyze')
    def analyze(aid, missing=False, saved=False, pending_smart=False):
        a = account(aid)
        body = request.get_json()
        if not isinstance(body, dict):
            raise ValueError('提交数据格式不正确，请刷新页面后重试')
        raw_ids = body.get('ids', [])
        if not isinstance(raw_ids, list) or any(
                not isinstance(i, (str, int)) or isinstance(i, bool) or not str(i).strip()
                for i in raw_ids):
            raise ValueError('作品列表格式不正确，请重新选择作品')
        ids = list(dict.fromkeys(str(i) for i in raw_ids))
        force_review = bool(body.get('force'))
        mode = ('smart' if pending_smart else
                'transcript' if missing else
                'video' if saved else
                body.get('mode', 'smart'))
        destination = 'project' if (missing or saved or pending_smart) else body.get('destination', 'obsidian')
        if destination not in ('project', 'obsidian'):
            raise ValueError('保存位置无效')
        if pending_smart:
            cfg = load_config()
            has_key = bool(cfg.get('api_key'))
            with connect() as db:
                candidates = db.execute('''SELECT w.id,w.data,w.note,c.transcript,c.commerce_json FROM works w
                    LEFT JOIN work_content c ON w.account_id=c.account_id AND w.id=c.work_id
                    WHERE w.account_id=? ORDER BY w.position''', (aid,)).fetchall()
            with LOCK:
                busy_ids = {wid for j in JOBS.values() if j.get('account_id')==aid and j['status'] in ('queued','running') for wid in j['ids']}
            ids = []
            for row in candidates:
                if row['id'] in busy_ids:
                    continue
                item = json.loads(row['data'])
                transcript = str(row['transcript'] or '').strip()
                if not transcript and row['note']:
                    imported = import_archive_transcript(aid, row['id'], row['note'], notes.VAULT)
                    transcript = str(imported.get('transcript') or '').strip()
                if item.get('is_video') and not transcript:
                    ids.append(row['id'])
                    continue
                if has_key:
                    target_text = transcript or item.get('title', '')
                    status = saved_review(row['commerce_json'], target_text).get('status')
                    if status not in ('suspected', 'no_signal', 'uncertain'):
                        ids.append(row['id'])
            if not ids:
                return jsonify(ok=True, count=0, message='没有待处理的作品，已完成和排队中的作品会自动跳过')
        if missing:
            with connect() as db:
                candidates = db.execute('''SELECT w.id,w.data,w.note FROM works w LEFT JOIN work_content c
                    ON w.account_id=c.account_id AND w.id=c.work_id
                    WHERE w.account_id=? AND COALESCE(c.transcript,'')='' ORDER BY w.position''', (aid,)).fetchall()
            with LOCK:
                busy_ids = {wid for j in JOBS.values() if j.get('account_id')==aid and j['status'] in ('queued','running') and j.get('mode') in ('smart','video','transcript') for wid in j['ids']}
            ids = []
            for row in candidates:
                item = json.loads(row['data'])
                if not item.get('is_video') or row['id'] in busy_ids:
                    continue
                imported = import_archive_transcript(aid, row['id'], row['note'], notes.VAULT)
                if str(imported.get('transcript') or '').strip():
                    continue
                ids.append(row['id'])
            if not ids:
                return jsonify(ok=True, count=0, message='没有尚未处理的视频，已有内容和排队作品已跳过')
        if saved:
            with connect() as db:
                candidates = db.execute('''SELECT w.id,w.data,c.transcript,c.commerce_json FROM works w
                    LEFT JOIN work_content c ON w.account_id=c.account_id AND w.id=c.work_id
                    WHERE w.account_id=? AND COALESCE(c.transcript,'')<>'' ORDER BY w.position''', (aid,)).fetchall()
            with LOCK:
                busy_ids = {wid for j in JOBS.values() if j.get('account_id')==aid and j['status'] in ('queued','running') and j.get('mode') in ('smart','video','text') for wid in j['ids']}
            ids=[]
            for row in candidates:
                if row['id'] in busy_ids:
                    continue
                item=json.loads(row['data'])
                if saved_review(row['commerce_json'], row['transcript'] or item.get('title','')).get('status') in ('suspected','no_signal','uncertain'):
                    continue
                ids.append(row['id'])
            if not ids:
                return jsonify(ok=True, count=0, message='没有已保存且未识别带货的文案，未提取口播和已识别作品会自动跳过')
        if not ids:
            raise ValueError('请先勾选至少 1 条作品')
        if not missing and not saved and not pending_smart and len(ids) > 200:
            raise ValueError('每次最多处理 200 条作品，请减少选择')
        kind = 'saved-reviews' if saved else 'pending-smart' if pending_smart else ''
        return enqueue_job(aid, ids, mode, destination, kind=kind, force_review=force_review)

    # ---------- Intelligence: Velocity Radar, Account Profile, Keyword Search, SPH Ingest, Hard Evidence, Radar Scheduler, MCP ----------
    def _enqueue_smart_for_radar(aid, work_ids):
        if not work_ids:
            return
        with app.test_request_context():
            enqueue_job(aid, list(work_ids), 'smart', 'project', kind='radar-auto')

    _SAMPLE_LOCK = threading.Lock()
    _SAMPLE_STATE = {
        'running': False,
        'total': 0,
        'completed': 0,
        'queued': 0,
        'skipped': 0,
        'skipped_reasons': [],
        'new_snapshots': 0,
        'started_at': 0,
        'finished_at': 0,
        'message': '',
        'error': '',
    }

    @api.get('/api/analytics/radar')
    def get_velocity_radar():
        raw_win = request.args.get('window_hours')
        window_hours = 168 if raw_win in (None, '') else int(raw_win)
        platform = request.args.get('platform', 'all')
        aid = request.args.get('account_id', '').strip()
        category = request.args.get('category', '').strip()
        min_likes = int(request.args.get('min_likes') or 0)
        limit = int(request.args.get('limit') or 40)
        group_by_category = request.args.get('group_by_category', '').strip().lower() in ('1', 'true', 'yes')
        with connect() as db:
            data = analytics.velocity_radar(
                db, window_hours=window_hours, platform=platform,
                account_id=aid, category=category, min_likes=min_likes,
                limit=limit, group_by_category=group_by_category,
            )
        return jsonify(ok=True, **data)

    @api.get('/api/analytics/sample/status')
    def get_sample_status():
        with _SAMPLE_LOCK:
            return jsonify(ok=True, **_SAMPLE_STATE)

    @api.post('/api/analytics/sample')
    def post_analytics_sample():
        from providers.channels import probe_channels_status
        from providers.douyin import DouyinProvider

        with _SAMPLE_LOCK:
            if _SAMPLE_STATE['running']:
                return jsonify(ok=True, **_SAMPLE_STATE)

        body = request.get_json(silent=True) or {}
        platform = str(body.get('platform') or 'all').strip().lower()
        cat_filter = str(body.get('category') or '').strip()
        sync_mode = bool(body.get('sync'))

        clauses = []
        params = []
        if platform in ('douyin', 'channels'):
            clauses.append('platform=?')
            params.append(platform)
        if cat_filter and cat_filter != 'all':
            clauses.append("COALESCE(NULLIF(TRIM(category), ''), '未分类')=?")
            params.append(cat_filter)
        where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
        with connect() as db:
            matched = [dict(r) for r in db.execute(f'SELECT * FROM accounts {where} ORDER BY COALESCE(starred,0) DESC, rowid DESC', params).fetchall()]

        if not matched:
            return jsonify(
                ok=True, running=False, total=0, completed=0, queued=0, skipped=0,
                skipped_reasons=[], new_snapshots=0,
                message='当前筛选下暂无可采样的对标账号',
            )

        cfg = settings()
        channels_all = [a for a in matched if a['platform'] == 'channels']
        douyin_all = [a for a in matched if a['platform'] == 'douyin']
        others_all = [a for a in matched if a['platform'] not in ('channels', 'douyin')]

        ready = list(others_all)
        skipped_count = 0
        skipped_reasons = []

        if channels_all:
            ch_probe = probe_channels_status(cfg, timeout=0.8)
            if int(ch_probe.get('search_ready_clients') or 0) > 0:
                ready.extend(channels_all)
            else:
                skipped_count += len(channels_all)
                skipped_reasons.append(f'视频号未连接活跃窗口，已跳过 {len(channels_all)} 个视频号账号')

        if douyin_all:
            has_cookie = bool(str(cfg.get('douyin_cookie') or '').strip())
            has_rt = DouyinProvider.runtime_path().is_file()
            if has_cookie and has_rt:
                ready.extend(douyin_all)
            elif not has_rt:
                skipped_count += len(douyin_all)
                skipped_reasons.append(f'未安装抖音同步组件，已跳过 {len(douyin_all)} 个抖音账号')
            else:
                skipped_count += len(douyin_all)
                skipped_reasons.append(f'未配置抖音 Cookie，已跳过 {len(douyin_all)} 个抖音账号')

        queued = []
        already_syncing = 0
        with LOCK:
            for acc in ready:
                if acc['id'] in SYNCING:
                    already_syncing += 1
                    continue
                SYNCING.add(acc['id'])
                queued.append(acc)
        if already_syncing:
            skipped_count += already_syncing
            skipped_reasons.append(f'{already_syncing} 个账号正在刷新中，已跳过')

        if not queued:
            msg = '；'.join(skipped_reasons) if skipped_reasons else '暂无可立即采样的就绪账号'
            return jsonify(
                ok=True, running=False, total=len(matched), completed=0, queued=0,
                skipped=skipped_count, skipped_reasons=skipped_reasons, new_snapshots=0,
                message=msg,
            )

        started_at = int(time.time())
        with _SAMPLE_LOCK:
            _SAMPLE_STATE.update({
                'running': True,
                'total': len(matched),
                'completed': 0,
                'queued': len(queued),
                'skipped': skipped_count,
                'skipped_reasons': list(skipped_reasons),
                'new_snapshots': 0,
                'started_at': started_at,
                'finished_at': 0,
                'message': f'正在快速采样 {len(queued)} 个账号的最新作品…',
                'error': '',
            })

        def _run_sample():
            err_msg = ''
            new_snaps = 0
            try:
                with connect() as db:
                    before_snaps = int(db.execute('SELECT COUNT(*) FROM work_snapshots').fetchone()[0])
                refresh_accounts(queued, 'recent', 1)
                with connect() as db:
                    after_snaps = int(db.execute('SELECT COUNT(*) FROM work_snapshots').fetchone()[0])
                new_snaps = max(0, after_snaps - before_snaps)
            except Exception as exc:
                err_msg = str(exc)[:240]
            finally:
                with LOCK:
                    for acc in queued:
                        SYNCING.discard(acc['id'])
                finished_at = int(time.time())
                parts = [f'已采样 {len(queued)} 个账号']
                if new_snaps > 0:
                    parts.append(f'新增 {new_snaps} 条快照')
                else:
                    parts.append('数据已同步至最新')
                if skipped_reasons:
                    parts.append('；'.join(skipped_reasons))
                with _SAMPLE_LOCK:
                    _SAMPLE_STATE.update({
                        'running': False,
                        'completed': len(queued),
                        'new_snapshots': new_snaps,
                        'finished_at': finished_at,
                        'message': '，'.join(parts[:2]) + (f'（{parts[2]}）' if len(parts) > 2 else ''),
                        'error': err_msg,
                    })

        if sync_mode:
            _run_sample()
        else:
            threading.Thread(target=_run_sample, name='vca-radar-sample', daemon=True).start()

        with _SAMPLE_LOCK:
            return jsonify(ok=True, **_SAMPLE_STATE)

    @api.post('/api/analytics/seed-snapshots')
    def post_seed_snapshots():
        body = request.get_json(silent=True) or {}
        aid = str(body.get('account_id') or '').strip()
        with connect() as db:
            seeded = analytics.seed_initial_snapshots(db, account_id=aid)
        return jsonify(ok=True, seeded=seeded)

    @api.get('/api/library/accounts/<aid>/profile')
    def get_account_profile(aid):
        days = int(request.args.get('days') or 30)
        with connect() as db:
            prof = analytics.account_profile(db, aid, days=days)
        return jsonify(ok=True, **prof)

    @api.get('/api/analytics/hooks')
    def get_top_hooks():
        platform = request.args.get('platform', 'all')
        aid = request.args.get('account_id', '').strip()
        sort_by = request.args.get('sort', 'likes')
        limit = int(request.args.get('limit') or 20)
        with connect() as db:
            items = analytics.top_hooks(db, platform=platform, account_id=aid, sort_by=sort_by, limit=limit)
        return jsonify(ok=True, items=items)

    @api.post('/api/channels/search-videos')
    def post_search_channels_videos():
        body = request.get_json() or {}
        kw = str(body.get('keyword') or '').strip()
        marker = str(body.get('next_marker') or '')
        data = channels_intel.search_channels_videos(sys.modules[__name__], kw, next_marker=marker)
        return jsonify(ok=True, **data)

    @api.post('/api/channels/adopt-video')
    def post_adopt_channels_video():
        body = request.get_json() or {}
        category = str(body.get('category') or '黑马发现').strip() or '黑马发现'
        auto_analyze = bool(body.get('auto_analyze'))
        res = channels_intel.adopt_discovered_video(sys.modules[__name__], body, category=category)
        job_id = ''
        if auto_analyze:
            jr = enqueue_job(res['account_id'], [res['work_id']], 'smart', 'project', kind='discover-adopt')
            try:
                job_id = (jr.get_json() or {}).get('job_id', '')
            except Exception:
                pass
        return jsonify(ok=True, **res, job_id=job_id)

    @api.post('/api/channels/ingest-sph')
    def post_ingest_sph():
        body = request.get_json() or {}
        raw_text = str(body.get('text') or '')
        if not raw_text and isinstance(body.get('urls'), list):
            raw_text = '\n'.join(str(u) for u in body['urls'])
        category = str(body.get('category') or '手机随手收').strip() or '手机随手收'
        auto_analyze = bool(body.get('auto_analyze'))
        enrich_profile = body.get('enrich_profile', True)
        res = channels_intel.resolve_and_ingest_sph(
            sys.modules[__name__], raw_text, category=category, enrich_profile=bool(enrich_profile),
        )
        queued_jobs = []
        if auto_analyze and res.get('ingested'):
            by_acc = {}
            for item in res['ingested']:
                by_acc.setdefault(item['account_id'], []).append(item['work_id'])
            for aid, wids in by_acc.items():
                jr = enqueue_job(aid, wids, 'smart', 'project', kind='sph-ingest')
                try:
                    jid = (jr.get_json() or {}).get('job_id', '')
                    if jid:
                        queued_jobs.append(jid)
                except Exception:
                    pass
        return jsonify(ok=True, **res, queued_jobs=queued_jobs)

    @api.post('/api/library/accounts/<aid>/works/<wid>/enrich-evidence')
    def post_enrich_work_evidence(aid, wid):
        ev = channels_intel.enrich_work_evidence(sys.modules[__name__], aid, wid)
        return jsonify(ok=True, evidence=ev)

    @api.get('/api/radar/state')
    def get_radar_state():
        limit = int(request.args.get('limit') or 25)
        return jsonify(ok=True, **radar_scheduler.list_radar_state(sys.modules[__name__], limit_runs=limit))

    @api.post('/api/radar/settings')
    def post_radar_settings():
        body = request.get_json() or {}
        cfg = radar_scheduler.save_radar_settings(
            sys.modules[__name__],
            enabled=body.get('enabled') if 'enabled' in body else None,
            default_interval=body.get('default_interval') if 'default_interval' in body else None,
            webhook_url=body.get('webhook_url') if 'webhook_url' in body else None,
        )
        return jsonify(ok=True, settings=cfg)

    @api.post('/api/radar/targets/<aid>')
    def post_radar_target(aid):
        body = request.get_json() or {}
        res = radar_scheduler.upsert_radar_rule(
            sys.modules[__name__], aid,
            enabled=bool(body.get('enabled', True)),
            interval_minutes=int(body.get('interval_minutes') or 60),
            auto_analyze=bool(body.get('auto_analyze', False)),
            min_likes=int(body.get('min_likes') or 0),
        )
        return jsonify(ok=True, **res)

    @api.post('/api/radar/enable-starred')
    def post_radar_enable_starred():
        body = request.get_json(silent=True) or {}
        res = radar_scheduler.enable_starred_radar(
            sys.modules[__name__],
            interval_minutes=int(body.get('interval_minutes') or 60),
            auto_analyze=bool(body.get('auto_analyze', False)),
            min_likes=int(body.get('min_likes') or 0),
        )
        return jsonify(ok=True, **res)

    @api.post('/api/radar/run-now')
    def post_radar_run_now():
        body = request.get_json(silent=True) or {}
        aids = body.get('account_ids') if isinstance(body.get('account_ids'), list) else None
        sync_mode = bool(body.get('sync', False))
        if sync_mode:
            res = radar_scheduler.run_radar_sweep(
                sys.modules[__name__], account_ids=aids, force=True, enqueue_smart=_enqueue_smart_for_radar,
            )
            return jsonify(ok=True, **res)
        threading.Thread(
            target=radar_scheduler.run_radar_sweep,
            args=(sys.modules[__name__],),
            kwargs={'account_ids': aids, 'force': True, 'enqueue_smart': _enqueue_smart_for_radar},
            daemon=True,
        ).start()
        return jsonify(ok=True, started=True)

    @api.get('/api/mcp/config')
    def get_mcp_config():
        db_path = str(DB.resolve())
        if app_paths.is_frozen():
            exe_path = str(Path(sys.executable).resolve())
            mcp_entry = {
                'command': exe_path,
                'args': ['--mcp'],
                'env': {
                    'VCA_DATA_DIR': str(app_paths.data_dir().resolve()),
                    'VCA_DB': db_path,
                },
            }
            script_path = exe_path
            py_exec = exe_path
        else:
            mcp_script = str((HERE.parent / 'mcp_server.py').resolve())
            py_exec = sys.executable
            mcp_entry = {
                'command': py_exec,
                'args': [mcp_script],
                'env': {'VCA_DB': db_path},
            }
            script_path = mcp_script
        return jsonify(
            ok=True,
            frozen=app_paths.is_frozen(),
            command=mcp_entry['command'],
            args=mcp_entry['args'],
            script_path=script_path,
            python_path=py_exec,
            db_path=db_path,
            claude_cursor_json=json.dumps({'mcpServers': {'video-copy-analyzer': mcp_entry}}, ensure_ascii=False, indent=2),
            tools=[
                {'name': 'list_accounts', 'desc': '查看本地对标账号库（支持平台/分类/星标筛选）'},
                {'name': 'search_works', 'desc': 'FTS5 全文检索标题、逐字稿与分析结论'},
                {'name': 'get_work_detail', 'desc': '获取单条作品完整逐字稿、AI 带货判断、挂车实锤与历史快照'},
                {'name': 'get_velocity_radar', 'desc': '获取 24h/7d 正在起量作品榜与高爆发黑马榜'},
                {'name': 'get_account_profile', 'desc': '获取账号级 30 天变现画像与黄金排期规律'},
                {'name': 'get_top_hooks', 'desc': '提取高赞/高收藏率/高转发率爆款的黄金前 5 秒开头钩子'},
                {'name': 'search_channels_videos', 'desc': '调用微信视频号全网关键词搜索，发现小号黑马'},
                {'name': 'ingest_sph_links', 'desc': '批量解析手机复制的 weixin.qq.com/sph/ 短链并入库'},
                {'name': 'get_radar_status', 'desc': '查看定时监控雷达目标与最近巡检记录'},
            ],
        )

    app._vca_start_radar = lambda: radar_scheduler.start_background_loop(
        sys.modules[__name__], enqueue_smart=_enqueue_smart_for_radar,
    )

    app.register_blueprint(api)
