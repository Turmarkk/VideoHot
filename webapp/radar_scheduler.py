"""Built-in scheduled Radar monitor for benchmark accounts (with optional wx_channel radar sync & webhook alerts)."""
import json
import os
import threading
import time
from datetime import datetime

import requests

import analytics

_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STARTED = False
_STOP_EVENT = threading.Event()
_RUNNING_LOCK = threading.Lock()


def get_radar_settings(accounts_mod) -> dict:
    with accounts_mod.connect() as db:
        rows = dict(db.execute("SELECT key, value FROM settings WHERE key LIKE 'radar_%'").fetchall())
    return {
        'enabled': rows.get('radar_enabled', '0') == '1',
        'default_interval': max(5, int(rows.get('radar_default_interval', '60') or 60)),
        'webhook_url': rows.get('radar_webhook_url', ''),
    }


def save_radar_settings(accounts_mod, *, enabled=None, default_interval=None, webhook_url=None) -> dict:
    with accounts_mod.connect() as db:
        if enabled is not None:
            db.execute("INSERT OR REPLACE INTO settings VALUES('radar_enabled', ?)", ('1' if enabled else '0',))
        if default_interval is not None:
            val = max(5, min(int(default_interval), 1440))
            db.execute("INSERT OR REPLACE INTO settings VALUES('radar_default_interval', ?)", (str(val),))
        if webhook_url is not None:
            url = str(webhook_url).strip()
            if url and not (url.startswith('http://') or url.startswith('https://')):
                raise ValueError('Webhook 地址必须以 http:// 或 https:// 开头')
            db.execute("INSERT OR REPLACE INTO settings VALUES('radar_webhook_url', ?)", (url,))
    return get_radar_settings(accounts_mod)


def _sync_wx_native_radar(accounts_mod, account: dict, enabled: bool, interval_minutes: int) -> bool:
    """Best-effort mirror of Channels radar rule into wx_channel /api/v1/radar/targets."""
    # Native radar sync is a wx_channel (Windows) feature; the macOS engine has no equivalent.
    import wx_mac
    if wx_mac.is_mac():
        return False
    if not account or account.get('platform') != 'channels':
        return False
    if not accounts_mod.wx_helper_listening():
        return False
    cfg = accounts_mod.settings()
    base = cfg['wx_api'].rstrip('/')
    headers = {'X-Local-Auth': cfg.get('wx_token', ''), 'Content-Type': 'application/json'}
    try:
        r = requests.get(base + '/api/v1/radar/targets', headers=headers, timeout=2.0)
        if r.status_code != 200:
            return False
        payload = r.json()
        existing = payload.get('data') if isinstance(payload, dict) else []
        match = None
        if isinstance(existing, list):
            for t in existing:
                if isinstance(t, dict) and str(t.get('username') or '') == str(account.get('remote_id') or ''):
                    match = t
                    break
        if enabled:
            if match and match.get('id'):
                requests.put(
                    f"{base}/api/v1/radar/targets/{match['id']}",
                    json={
                        'username': account['remote_id'],
                        'author_name': account['name'],
                        'interval_minutes': max(5, int(interval_minutes)),
                        'status': 'active',
                    },
                    headers=headers,
                    timeout=2.0,
                )
            else:
                requests.post(
                    base + '/api/v1/radar/targets',
                    json={
                        'username': account['remote_id'],
                        'author_name': account['name'],
                        'interval_minutes': max(5, int(interval_minutes)),
                        'status': 'active',
                    },
                    headers=headers,
                    timeout=2.0,
                )
        elif match and match.get('id'):
            requests.put(
                f"{base}/api/v1/radar/targets/{match['id']}/status",
                json={'status': 'paused'},
                headers=headers,
                timeout=2.0,
            )
        return True
    except Exception:
        return False


def list_radar_state(accounts_mod, limit_runs: int = 25) -> dict:
    cfg = get_radar_settings(accounts_mod)
    with accounts_mod.connect() as db:
        accs = db.execute(
            """SELECT a.id, a.name, a.platform, a.category, a.avatar, a.starred, a.refreshed,
                      r.enabled, r.interval_minutes, r.auto_analyze, r.min_likes,
                      r.last_run_at, r.last_status, r.last_summary, r.next_run_at
               FROM accounts a
               LEFT JOIN radar_rules r ON r.account_id = a.id
               ORDER BY COALESCE(r.enabled, 0) DESC, COALESCE(a.starred, 0) DESC, a.rowid ASC"""
        ).fetchall()
        runs = db.execute(
            """SELECT id, account_id, account_name, started_at, finished_at,
                      status, new_works, breakouts, queued_jobs, summary
               FROM radar_runs
               ORDER BY started_at DESC
               LIMIT ?""",
            (max(1, min(int(limit_runs or 25), 100)),),
        ).fetchall()

    targets = []
    for row in accs:
        d = dict(row)
        d['starred'] = bool(d.get('starred'))
        d['enabled'] = bool(d.get('enabled'))
        d['interval_minutes'] = int(d.get('interval_minutes') or cfg['default_interval'])
        d['auto_analyze'] = bool(d.get('auto_analyze'))
        d['min_likes'] = int(d.get('min_likes') or 0)
        targets.append(d)

    return {
        'settings': cfg,
        'active_count': sum(1 for t in targets if t['enabled']),
        'targets': targets,
        'runs': [dict(r) for r in runs],
    }


def upsert_radar_rule(accounts_mod, account_id: str, *, enabled: bool = True,
                      interval_minutes: int = 60, auto_analyze: bool = False,
                      min_likes: int = 0) -> dict:
    interval = max(5, min(int(interval_minutes or 60), 1440))
    min_l = max(0, int(min_likes or 0))
    now = time.time()
    next_run = now + interval * 60 if enabled else 0.0
    with accounts_mod.connect() as db:
        acc = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not acc:
            raise ValueError('账号不存在')
        db.execute(
            """INSERT INTO radar_rules(account_id, enabled, interval_minutes, auto_analyze, min_likes, next_run_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(account_id) DO UPDATE SET
               enabled=excluded.enabled,
               interval_minutes=excluded.interval_minutes,
               auto_analyze=excluded.auto_analyze,
               min_likes=excluded.min_likes,
               next_run_at=CASE WHEN excluded.enabled=1 THEN excluded.next_run_at ELSE 0 END""",
            (account_id, 1 if enabled else 0, interval, 1 if auto_analyze else 0, min_l, next_run),
        )
    wx_synced = _sync_wx_native_radar(accounts_mod, dict(acc), enabled, interval)
    return {
        'account_id': account_id,
        'enabled': bool(enabled),
        'interval_minutes': interval,
        'auto_analyze': bool(auto_analyze),
        'min_likes': min_l,
        'wx_synced': wx_synced,
    }


def enable_starred_radar(accounts_mod, *, interval_minutes: int = 60, auto_analyze: bool = False,
                         min_likes: int = 0) -> dict:
    """One-click enable scheduled monitoring for all starred benchmark accounts."""
    with accounts_mod.connect() as db:
        rows = db.execute('SELECT id FROM accounts WHERE COALESCE(starred, 0) = 1').fetchall()
    ids = [r['id'] for r in rows]
    for aid in ids:
        upsert_radar_rule(
            accounts_mod, aid,
            enabled=True, interval_minutes=interval_minutes,
            auto_analyze=auto_analyze, min_likes=min_likes,
        )
    if ids:
        save_radar_settings(accounts_mod, enabled=True, default_interval=interval_minutes)
    return {'enabled_count': len(ids), 'account_ids': ids}


def _send_webhook(webhook_url: str, title: str, lines: list[str]) -> bool:
    if not webhook_url:
        return False
    text = title + '\n' + '\n'.join(lines)
    # Compatible with Feishu / DingTalk / generic JSON webhooks
    payload = {
        'msg_type': 'text',
        'content': {'text': text},
        'text': text,
        'title': title,
    }
    try:
        r = requests.post(webhook_url, json=payload, timeout=6)
        return 200 <= r.status_code < 300
    except Exception:
        return False


def run_radar_sweep(accounts_mod, *, account_ids: list[str] | None = None,
                    force: bool = False, enqueue_smart=None) -> dict:
    """Execute one radar sweep across due (or explicitly specified) accounts."""
    if not _RUNNING_LOCK.acquire(blocking=False):
        return {'busy': True, 'checked': 0, 'results': []}
    try:
        now = time.time()
        cfg = get_radar_settings(accounts_mod)
        with accounts_mod.connect() as db:
            if account_ids:
                placeholders = ','.join('?' for _ in account_ids)
                rules = db.execute(
                    f"""SELECT a.id, a.platform, a.remote_id, a.name, a.category, a.source, a.avatar,
                               COALESCE(r.interval_minutes, ?) AS interval_minutes,
                               COALESCE(r.auto_analyze, 0) AS auto_analyze,
                               COALESCE(r.min_likes, 0) AS min_likes
                        FROM accounts a
                        LEFT JOIN radar_rules r ON r.account_id = a.id
                        WHERE a.id IN ({placeholders})""",
                    (cfg['default_interval'], *account_ids),
                ).fetchall()
            else:
                due_clause = '' if force else 'AND COALESCE(r.next_run_at, 0) <= ?'
                params = () if force else (now,)
                rules = db.execute(
                    f"""SELECT a.id, a.platform, a.remote_id, a.name, a.category, a.source, a.avatar,
                               r.interval_minutes, r.auto_analyze, r.min_likes
                        FROM radar_rules r
                        JOIN accounts a ON a.id = r.account_id
                        WHERE r.enabled = 1 {due_clause}
                        ORDER BY COALESCE(r.last_run_at, 0) ASC""",
                    params,
                ).fetchall()

        results = []
        alert_lines = []
        for row in rules:
            acc = dict(row)
            aid = acc['id']
            started = time.time()
            with accounts_mod.connect() as db:
                before_ids = {
                    r['id'] for r in db.execute('SELECT id FROM works WHERE account_id=?', (aid,)).fetchall()
                }
            status = 'ok'
            summary = ''
            new_ids = []
            breakout_ids = []
            queued = 0
            try:
                with accounts_mod.LOCK:
                    if aid in accounts_mod.SYNCING:
                        status = 'skipped'
                        summary = '正在手动同步中，本轮跳过'
                        raise RuntimeError('__skip__')
                    accounts_mod.SYNCING.add(aid)
                accounts_mod.refresh(acc, 'incremental', None)
                with accounts_mod.connect() as db:
                    after_rows = db.execute(
                        """SELECT w.id, w.title, w.likes, w.collects, w.comments, w.shares, w.published,
                                  c.transcript
                           FROM works w
                           LEFT JOIN work_content c ON c.account_id=w.account_id AND c.work_id=w.id
                           WHERE w.account_id=? AND w.position < 1000000
                           ORDER BY w.position ASC
                           LIMIT 60""",
                        (aid,),
                    ).fetchall()
                    after_dicts = [{**dict(r), 'account_id': aid} for r in after_rows]
                    sigs = analytics.work_signals_map(db, after_dicts)

                for r in after_dicts:
                    wid = r['id']
                    sig = sigs.get((aid, wid)) or {}
                    if wid not in before_ids:
                        new_ids.append(wid)
                    if sig.get('is_breakout') or (sig.get('delta_likes_24h', 0) >= 50):
                        breakout_ids.append(wid)

                candidates = []
                if acc.get('auto_analyze') and callable(enqueue_smart):
                    min_l = int(acc.get('min_likes') or 0)
                    for r in after_dicts:
                        if r.get('transcript'):
                            continue
                        if r['id'] in new_ids or r['id'] in breakout_ids:
                            if int(r.get('likes') or 0) >= min_l:
                                candidates.append(r['id'])
                    if candidates:
                        enqueue_smart(aid, candidates[:10])
                        queued = len(candidates[:10])

                summary = f'新增 {len(new_ids)} 条 · 异动/爆发 {len(breakout_ids)} 条'
                if queued:
                    summary += f' · 自动排队 {queued} 条'
                if new_ids or breakout_ids:
                    alert_lines.append(f"• {acc['name']}：{summary}")
            except RuntimeError as exc:
                if str(exc) != '__skip__':
                    status = 'error'
                    summary = str(exc)[:220]
            except Exception as exc:
                status = 'error'
                summary = str(exc)[:220]
            finally:
                with accounts_mod.LOCK:
                    accounts_mod.SYNCING.discard(aid)

            finished = time.time()
            interval = max(5, int(acc.get('interval_minutes') or cfg['default_interval']))
            with accounts_mod.connect() as db:
                db.execute(
                    """UPDATE radar_rules SET last_run_at=?, last_status=?, last_summary=?, next_run_at=?
                       WHERE account_id=?""",
                    (finished, status, summary, finished + interval * 60, aid),
                )
                db.execute(
                    """INSERT INTO radar_runs(account_id, account_name, started_at, finished_at,
                                              status, new_works, breakouts, queued_jobs, summary)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (aid, acc['name'], started, finished, status, len(new_ids), len(breakout_ids), queued, summary),
                )
            results.append({
                'account_id': aid,
                'account_name': acc['name'],
                'status': status,
                'new_works': len(new_ids),
                'breakouts': len(breakout_ids),
                'queued_jobs': queued,
                'summary': summary,
            })

        webhook_sent = False
        if alert_lines and cfg.get('webhook_url'):
            ts_str = datetime.now().strftime('%m-%d %H:%M')
            webhook_sent = _send_webhook(cfg['webhook_url'], f'📡 对标雷达巡检简报 ({ts_str})', alert_lines)

        return {
            'busy': False,
            'checked': len(results),
            'webhook_sent': webhook_sent,
            'results': results,
        }
    finally:
        _RUNNING_LOCK.release()


def start_background_loop(accounts_mod, enqueue_smart=None) -> None:
    """Start a single lightweight daemon thread that wakes every 60s to run due radar targets."""
    global _SCHEDULER_STARTED
    if os.environ.get('VCA_DISABLE_RADAR_THREAD') == '1':
        return
    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return
        _SCHEDULER_STARTED = True

    def _loop():
        while not _STOP_EVENT.wait(60.0):
            try:
                cfg = get_radar_settings(accounts_mod)
                if not cfg.get('enabled'):
                    continue
                run_radar_sweep(accounts_mod, force=False, enqueue_smart=enqueue_smart)
            except Exception:
                pass

    threading.Thread(target=_loop, name='vca-radar-scheduler', daemon=True).start()
