"""WeChat Channels intelligence: keyword dark-horse video discovery, sph/ short-link batch ingest, and hard commerce/lead proof."""
import hashlib
import json
import re
import time
from datetime import datetime

import analytics
from library_db import media_metadata, packed

SPH_URL_RE = re.compile(
    r'https://(?:weixin\.qq\.com/sph/[A-Za-z0-9_-]+|channels\.weixin\.qq\.com/finder-preview/pages/sph\?[^\s"\'<>]+)',
    re.IGNORECASE,
)

CAPTION_LEAD_PATTERNS = (
    ('小黄车/商品链接', re.compile(r'左下角|小黄车|橱窗|点击下方|下方链接|同款链接|商品卡')),
    ('公众号/私域引流', re.compile(r'公众号|主页|私信|后台回复|加我|领资料|进群')),
    ('评论区引导', re.compile(r'评论区置顶|置顶评论|评论区领|评论区看')),
)

ATTACHMENT_TYPE_HINTS = {
    1: '挂载链接/商品',
    2: '商品橱窗/小店',
    3: '小程序/课程',
    4: '公众号文章',
    6: '直播预约/引流',
    7: '活动/商品卡',
}


def _int(val) -> int:
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


def extract_sph_urls(raw_text: str) -> list[str]:
    """Extract unique valid WeChat Channels sph/ short URLs from arbitrary pasted chat text."""
    seen = set()
    urls = []
    for match in SPH_URL_RE.finditer(str(raw_text or '')):
        u = match.group(0).rstrip('.,;!?。，；！？）】》」\'"')
        if u and u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


def extract_hard_evidence(raw: dict | None, caption: str = '') -> dict:
    """Extract concrete structural commerce/lead-gen proof from raw WeChat Channels payloads."""
    raw = raw if isinstance(raw, dict) else {}
    desc = raw.get('objectDesc') if isinstance(raw.get('objectDesc'), dict) else {}
    text = str(caption or desc.get('description') or '').strip()

    attachments = []
    labels = []
    products = []
    links = []

    def add_label(lbl: str):
        if lbl and lbl not in labels:
            labels.append(lbl)

    def add_product(name: str):
        cleaned = str(name or '').strip()
        if cleaned and len(cleaned) <= 60 and cleaned not in products:
            products.append(cleaned)

    def add_link(kind: str, title: str, url: str = ''):
        item = {'kind': kind, 'title': str(title or '').strip(), 'url': str(url or '').strip()}
        if item['title'] or item['url']:
            links.append(item)

    # 1. attachmentList (product cards, miniapps, shop jumps, official articles)
    att_container = raw.get('attachmentList')
    att_list = []
    if isinstance(att_container, dict):
        att_list = att_container.get('attachments') or att_container.get('attachment') or []
    elif isinstance(att_container, list):
        att_list = att_container
    for att in att_list:
        if not isinstance(att, dict):
            continue
        atype = att.get('type')
        jump = att.get('jumpInfo') or att.get('video') or att.get('product') or att.get('shop') or {}
        if not isinstance(jump, dict):
            jump = {}
        word = (
            att.get('wording') or att.get('title') or att.get('name') or
            jump.get('wording') or jump.get('title') or jump.get('productName') or
            (att.get('miniApp') or {}).get('title') if isinstance(att.get('miniApp'), dict) else ''
        ) or ''
        url = (
            att.get('url') or att.get('link') or jump.get('url') or
            (jump.get('html5Info') or {}).get('url') if isinstance(jump.get('html5Info'), dict) else ''
        ) or ''
        mini = att.get('miniApp') or jump.get('miniAppInfo') or {}
        if isinstance(mini, dict) and (mini.get('appId') or mini.get('appid') or mini.get('path')):
            add_label('挂载小程序/商品')
            add_product(word or mini.get('appUsername') or mini.get('appId') or '')
            add_link('小程序', word or mini.get('appId') or '小程序挂载', url)
        elif any(k in json.dumps(att, ensure_ascii=False).lower() for k in ('product', 'shop', 'goods', 'ec', 'sku', 'buy', 'mall', '小店', '商品', '橱窗')):
            add_label('实锤挂车')
            add_product(word)
            add_link('商品挂载', word or '视频号商品/橱窗', url)
        else:
            lbl = ATTACHMENT_TYPE_HINTS.get(atype, '结构化挂载组件')
            add_label(lbl)
            if word:
                add_product(word)
            add_link(lbl, word or f'附件类型 {atype}', url)
        attachments.append({'type': atype, 'title': word, 'url': url})

    # 2. extReading (mounted WeChat Official Account article link)
    ext_reading = desc.get('extReading') or raw.get('extReading') or {}
    if isinstance(ext_reading, dict) and (ext_reading.get('link') or ext_reading.get('title')):
        add_label('挂载公众号')
        add_link('公众号扩展阅读', ext_reading.get('title') or '公众号链接', ext_reading.get('link') or '')

    # 3. Real ad jump cards / productInfo / ecInfo
    # Note: WeChat Channels sets `adFlag: 4` on regular organic videos by default
    # (comment/creator ad-share eligibility), so never treat raw `adFlag == 4` as a paid ad.
    obj_ext = raw.get('objectExtend') if isinstance(raw.get('objectExtend'), dict) else {}
    ad_info = obj_ext.get('advertisementInfo') if isinstance(obj_ext.get('advertisementInfo'), dict) else {}
    ad_jumps = ad_info.get('jumpInfoList') if isinstance(ad_info.get('jumpInfoList'), list) else []
    if ad_jumps:
        for jump in ad_jumps:
            if not isinstance(jump, dict):
                continue
            word = str(jump.get('wording') or jump.get('title') or '').strip()
            j_url = str((jump.get('html5Info') or {}).get('url') or jump.get('url') or '').strip() if isinstance(jump.get('html5Info'), dict) else str(jump.get('url') or '').strip()
            j_mini = jump.get('miniAppInfo') if isinstance(jump.get('miniAppInfo'), dict) else {}
            if any(k in json.dumps(jump, ensure_ascii=False).lower() for k in ('product', 'shop', 'goods', 'ec', 'sku', 'mall', '小店', '商品', '橱窗')):
                add_label('实锤挂车')
                add_product(word)
                add_link('挂车组件', word or '商品挂载', j_url)
            elif j_mini.get('appId') or j_mini.get('path'):
                add_label('挂载小程序/商品')
                add_product(word)
                add_link('小程序挂载', word or j_mini.get('appId') or '小程序', j_url)
            else:
                add_label('广告组件')
                add_link('推广组件', word or '广告跳转', j_url)
    elif raw.get('isAd') is True or raw.get('adFlag') == 1:
        add_label('广告/推广投放')
    prod_info = raw.get('productInfo') or desc.get('productInfo') or raw.get('ecInfo') or {}
    if isinstance(prod_info, dict) and prod_info:
        add_label('实锤挂车')
        pname = prod_info.get('title') or prod_info.get('name') or prod_info.get('productName') or ''
        if pname:
            add_product(pname)
            add_link('商品信息', pname, prod_info.get('url') or '')

    # 4. liveInfo (linked live stream conversion)
    live_info = raw.get('liveInfo') or {}
    if isinstance(live_info, dict) and (live_info.get('liveId') or live_info.get('liveStatus')):
        add_label('关联直播间')

    # 5. Caption lead cues (soft textual evidence, NOT hard API proof on its own)
    caption_cues = []
    for cue_label, pat in CAPTION_LEAD_PATTERNS:
        if text and pat.search(text):
            caption_cues.append(cue_label)

    hard_proof = bool(labels)
    return {
        'hard_proof': hard_proof,
        'labels': labels,
        'products': products,
        'links': links,
        'attachments': attachments,
        'caption_cues': caption_cues,
        'checked_at': datetime.now().isoformat(sep=' ', timespec='seconds'),
        'source': 'channels_raw' if raw else 'caption_only',
    }


def _extract_search_objects(payload) -> tuple[list[dict], str]:
    """Defensively extract list of video objects + next_marker from wx_channel feed/search payload."""
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)], ''
    if not isinstance(payload, dict):
        return [], ''
    marker = str(
        payload.get('lastBuffer') or payload.get('last_buffer') or
        payload.get('next_marker') or payload.get('nextMarker') or ''
    )
    for key in ('objectList', 'object', 'objects', 'feeds', 'list', 'items'):
        val = payload.get(key)
        if isinstance(val, list) and val:
            out = []
            for entry in val:
                if not isinstance(entry, dict):
                    continue
                if isinstance(entry.get('object'), dict):
                    out.append(entry['object'])
                else:
                    out.append(entry)
            return out, marker
    # Sometimes finderSearch wraps inside infoList
    if isinstance(payload.get('infoList'), list):
        out = []
        for entry in payload['infoList']:
            if isinstance(entry, dict) and isinstance(entry.get('object'), dict):
                out.append(entry['object'])
        return out, marker
    return [], marker


def search_channels_videos(accounts_mod, keyword: str, next_marker: str = '') -> dict:
    """Search WeChat Channels videos by keyword and score dark-horse breakout potential."""
    kw = str(keyword or '').strip()
    if not kw:
        raise ValueError('请输入搜索关键词')
    if len(kw) > 80:
        raise ValueError('关键词不能超过 80 个字')

    payload = accounts_mod.wx('/api/channels/feed/search', {
        'keyword': kw,
        'next_marker': str(next_marker or ''),
    })
    raw_objs, new_marker = _extract_search_objects(payload)

    with accounts_mod.connect() as db:
        tracked_remotes = {
            r['remote_id']: r['id']
            for r in db.execute("SELECT id, remote_id FROM accounts WHERE platform='channels'").fetchall()
        }

    now_ts = int(time.time())
    items = []
    for raw in raw_objs:
        norm = accounts_mod.normalize(raw, 'channels')
        wid = norm.get('id')
        if not wid:
            continue
        contact = raw.get('contact') or {}
        username = str(raw.get('username') or contact.get('username') or '').strip()
        author_name = str(
            raw.get('nickname') or contact.get('nickname') or
            (raw.get('objectDesc') or {}).get('authorName') or '视频号作者'
        ).strip()
        avatar = norm.get('avatar') or contact.get('headUrl') or ''
        followers = _int(contact.get('friendFollowCount') or contact.get('fansCount') or contact.get('followerCount'))
        feed_count = _int(contact.get('feedCount') or contact.get('feedsCount'))

        likes = _int(norm.get('likes'))
        collects = _int(norm.get('collects'))
        comments = _int(norm.get('comments'))
        shares = _int(norm.get('shares'))
        published = _int(norm.get('published'))
        ratios = analytics.compute_interaction_ratios(likes, collects, comments, shares)

        # Dark-horse scoring: high engagement + high share/collect efficiency + fresh + small/untracked account bonus
        engagement = likes + collects * 1.5 + shares * 2.0 + comments * 1.2
        age_days = max((now_ts - published) / 86400.0, 0.25) if published and now_ts >= published else 30.0
        freshness_bonus = 1.4 if age_days <= 3 else (1.2 if age_days <= 7 else (1.0 if age_days <= 30 else 0.75))
        ratio_bonus = 1.0 + min(ratios['share_ratio'] * 2.5 + ratios['collect_ratio'] * 1.5, 2.0)
        small_account_bonus = 1.0
        is_small_account = False
        if 0 < followers <= 20000 or (0 < feed_count <= 40):
            small_account_bonus = 1.5
            is_small_account = True
        elif followers == 0 and username not in tracked_remotes and likes >= 200 and (ratios['share_ratio'] >= 0.15 or ratios['collect_ratio'] >= 0.2):
            small_account_bonus = 1.25
            is_small_account = True

        score = round(min(99.9, (engagement ** 0.45) * freshness_bonus * ratio_bonus * small_account_bonus), 1)
        is_dark_horse = (is_small_account and likes >= 100) or (likes >= 300 and (ratios['share_ratio'] >= 0.25 or ratios['collect_ratio'] >= 0.35))

        evidence = extract_hard_evidence(raw, norm.get('title', ''))
        items.append({
            'id': wid,
            'title': norm.get('title') or '未命名作品',
            'url': norm.get('url') or '',
            'cover': norm.get('cover') or '',
            'published': published,
            'duration': norm.get('duration') or 0,
            'likes': likes,
            'collects': collects,
            'comments': comments,
            'shares': shares,
            'is_video': bool(norm.get('is_video', True)),
            'author_username': username,
            'author_name': author_name,
            'author_avatar': avatar,
            'author_followers': followers,
            'author_feed_count': feed_count,
            'already_tracked': username in tracked_remotes if username else False,
            'tracked_account_id': tracked_remotes.get(username, ''),
            'dark_horse_score': score,
            'is_dark_horse': is_dark_horse,
            'is_small_account': is_small_account,
            'hard_proof': evidence['hard_proof'],
            'hard_proof_labels': evidence['labels'],
            'evidence': evidence,
            'raw_meta': media_metadata(raw),
            **ratios,
        })

    items.sort(key=lambda x: (x['is_dark_horse'], x['dark_horse_score'], x['likes']), reverse=True)
    return {
        'keyword': kw,
        'count': len(items),
        'next_marker': new_marker,
        'items': items,
    }


def _upsert_channel_account_and_work(accounts_mod, *, username: str, author_name: str, avatar: str,
                                     category: str, item: dict, meta: dict, evidence: dict | None = None) -> tuple[str, str, bool]:
    """Ensure a Channels account exists and upsert a single discovered/ingested work + snapshot + evidence."""
    now = datetime.now().isoformat(sep=' ', timespec='microseconds')
    remote_id = str(username or '').strip()
    if not remote_id:
        # Synthetic stable inbox bucket for sph links without author username
        fallback_key = f'inbox:{author_name or "手机随手收"}'
        remote_id = 'sph_' + hashlib.sha256(fallback_key.encode('utf-8')).hexdigest()[:16]
    name = str(author_name or '手机随手收').strip()[:80] or '手机随手收'
    cat = str(category or '黑马发现').strip()[:40] or '黑马发现'

    wid = str(item.get('id') or '').strip()
    if not wid:
        raise ValueError('作品缺少有效 ID')

    created_account = False
    with accounts_mod.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT id FROM accounts WHERE platform='channels' AND remote_id=?", (remote_id,)).fetchone()
        if row:
            aid = row['id']
            if avatar:
                db.execute("UPDATE accounts SET avatar=CASE WHEN COALESCE(avatar,'')='' THEN ? ELSE avatar END WHERE id=?", (avatar, aid))
        else:
            aid = hashlib.sha256(f'channels:{remote_id}'.encode('utf-8')).hexdigest()[:32]
            db.execute(
                """INSERT INTO accounts(id,platform,remote_id,name,category,source,avatar,refreshed,error,starred)
                   VALUES(?,?,?,?,?,?,?,?,?,0)""",
                (aid, 'channels', remote_id, name, cat, remote_id, avatar or '', now, ''),
            )
            created_account = True

        existing_work = db.execute('SELECT position FROM works WHERE account_id=? AND id=?', (aid, wid)).fetchone()
        if existing_work:
            pos = existing_work['position']
        else:
            min_pos = db.execute('SELECT MIN(position) FROM works WHERE account_id=? AND position < 1000000', (aid,)).fetchone()[0]
            pos = (min_pos - 1) if min_pos is not None else 0

        work_payload = dict(item)
        work_payload.pop('raw', None)
        ref = db.assets.store(work_payload, meta or {})
        db.assets.publish()
        db.execute(
            """INSERT INTO works(account_id,id,position,data,first_seen,asset_id,unseen)
               VALUES(?,?,?,?,?,?,1)
               ON CONFLICT(account_id,id) DO UPDATE SET
               data=excluded.data, asset_id=excluded.asset_id""",
            (aid, wid, pos, packed(work_payload), now, ref),
        )
        analytics.record_snapshots(db, aid, [work_payload])
        if evidence and (evidence.get('hard_proof') or evidence.get('caption_cues')):
            db.execute('INSERT OR IGNORE INTO work_content(account_id,work_id) VALUES(?,?)', (aid, wid))
            db.execute(
                'UPDATE work_content SET evidence_json=? WHERE account_id=? AND work_id=?',
                (json.dumps(evidence, ensure_ascii=False), aid, wid),
            )
    return aid, wid, created_account


def adopt_discovered_video(accounts_mod, payload: dict, category: str = '黑马发现') -> dict:
    """Save a video discovered via keyword search into accounts + works."""
    wid = str(payload.get('id') or '').strip()
    if not wid:
        raise ValueError('缺少视频 ID')
    item = {
        'id': wid,
        'title': str(payload.get('title') or '未命名作品'),
        'url': str(payload.get('url') or ''),
        'cover': str(payload.get('cover') or ''),
        'published': _int(payload.get('published')),
        'duration': payload.get('duration') or 0,
        'likes': _int(payload.get('likes')),
        'collects': _int(payload.get('collects')),
        'comments': _int(payload.get('comments')),
        'shares': _int(payload.get('shares')),
        'is_video': bool(payload.get('is_video', True)),
        'avatar': str(payload.get('author_avatar') or ''),
    }
    meta = payload.get('raw_meta') if isinstance(payload.get('raw_meta'), dict) else {}
    evidence = payload.get('evidence') if isinstance(payload.get('evidence'), dict) else None
    aid, saved_wid, created = _upsert_channel_account_and_work(
        accounts_mod,
        username=str(payload.get('author_username') or ''),
        author_name=str(payload.get('author_name') or '视频号黑马'),
        avatar=str(payload.get('author_avatar') or ''),
        category=category,
        item=item,
        meta=meta,
        evidence=evidence,
    )
    return {'account_id': aid, 'work_id': saved_wid, 'created_account': created}


def _wx_post(accounts_mod, path: str, body: dict, timeout: int = 90) -> dict:
    """POST JSON to the local Channels helper (platform-neutral; see accounts.wx_post)."""
    return accounts_mod.wx_post(path, body, timeout=timeout)


def resolve_and_ingest_sph(accounts_mod, raw_text: str, *, category: str = '手机随手收',
                           enrich_profile: bool = True) -> dict:
    """Batch-resolve pasted WeChat sph/ short links and ingest them directly into the benchmark DB."""
    urls = extract_sph_urls(raw_text)
    if not urls:
        raise ValueError('未识别到有效的微信视频号短链（例如 https://weixin.qq.com/sph/xxxx）')
    if len(urls) > 50:
        raise ValueError('单次最多批量导入 50 条短链')

    res = _wx_post(accounts_mod, '/api/channels/share/resolve', {'urls': urls}, timeout=95)
    resolved_list = res.get('resolved') or []
    failed_list = res.get('failed') or []

    ingested = []
    for entry in resolved_list:
        if not isinstance(entry, dict):
            continue
        input_url = str(entry.get('inputUrl') or entry.get('sourceUrl') or '')
        wid = str(entry.get('id') or '').strip()
        if not wid:
            wid = 'sph_' + hashlib.sha256(input_url.encode('utf-8')).hexdigest()[:16]

        profile_raw = None
        if enrich_profile and input_url:
            try:
                prof = accounts_mod.wx('/api/channels/shared_feed/profile', {'url': input_url})
                if isinstance(prof, dict):
                    profile_raw = prof.get('object') if isinstance(prof.get('object'), dict) else prof
            except Exception:
                profile_raw = None

        if profile_raw and profile_raw.get('id'):
            norm = accounts_mod.normalize(profile_raw, 'channels')
            wid = str(norm.get('id') or wid)
            contact = profile_raw.get('contact') or {}
            username = str(profile_raw.get('username') or contact.get('username') or '').strip()
            author_name = str(profile_raw.get('nickname') or contact.get('nickname') or entry.get('authorName') or '手机随手收').strip()
            avatar = norm.get('avatar') or contact.get('headUrl') or ''
            item = {**norm, 'url': norm.get('url') or input_url}
            meta = media_metadata(profile_raw)
            evidence = extract_hard_evidence(profile_raw, item.get('title', ''))
        else:
            username = ''
            author_name = str(entry.get('authorName') or '手机随手收').strip()
            avatar = ''
            item = {
                'id': wid,
                'title': str(entry.get('title') or '微信随手收视频'),
                'url': input_url,
                'cover': str(entry.get('coverUrl') or ''),
                'published': int(time.time()),
                'duration': round(_int(entry.get('durationMs')) / 1000.0, 1),
                'likes': 0,
                'collects': 0,
                'comments': 0,
                'shares': 0,
                'is_video': True,
                'avatar': '',
            }
            meta = {
                'objectDesc': {
                    'media': [{
                        'url': str(entry.get('url') or ''),
                        'decodeKey': str(entry.get('key') or ''),
                        'fileSize': _int(entry.get('size')),
                    }]
                }
            }
            evidence = extract_hard_evidence({}, item['title'])

        aid, saved_wid, created_acc = _upsert_channel_account_and_work(
            accounts_mod,
            username=username,
            author_name=author_name,
            avatar=avatar,
            category=category,
            item=item,
            meta=meta,
            evidence=evidence,
        )
        ingested.append({
            'input_url': input_url,
            'account_id': aid,
            'account_name': author_name,
            'created_account': created_acc,
            'work_id': saved_wid,
            'title': item['title'],
            'hard_proof': evidence['hard_proof'],
            'hard_proof_labels': evidence['labels'],
        })

    return {
        'submitted': len(urls),
        'ingested_count': len(ingested),
        'failed_count': len(failed_list),
        'ingested': ingested,
        'failed': failed_list,
    }


def enrich_work_evidence(accounts_mod, aid: str, wid: str) -> dict:
    """Fetch full WeChat Channels feed/profile detail for a work and persist hard commerce/lead proof."""
    with accounts_mod.connect() as db:
        acc = db.execute('SELECT id, platform, name FROM accounts WHERE id=?', (aid,)).fetchone()
        if not acc:
            raise ValueError('账号不存在')
        row = db.execute(
            'SELECT data, title, url, media_meta FROM works WHERE account_id=? AND id=?',
            (aid, wid),
        ).fetchone()
    if not row:
        raise ValueError('作品不存在')

    item = json.loads(row['data'])
    meta = json.loads(row['media_meta'] or '{}') if row['media_meta'] else {}
    caption = row['title'] or item.get('title') or ''

    if acc['platform'] != 'channels':
        evidence = extract_hard_evidence(meta, caption)
        accounts_mod.save_content(aid, wid, evidence_json=json.dumps(evidence, ensure_ascii=False))
        return evidence

    nonce_id = str(meta.get('objectNonceId') or '').strip()
    url = str(row['url'] or item.get('url') or '').strip()
    params = {}
    if url and ('weixin.qq.com/sph/' in url or 'finder-preview/pages/sph' in url):
        params['url'] = url
    else:
        params['object_id'] = str(wid)
        if nonce_id:
            params['nonce_id'] = nonce_id

    profile = accounts_mod.wx('/api/channels/feed/profile', params)
    raw = profile.get('object') if isinstance(profile, dict) and isinstance(profile.get('object'), dict) else (profile if isinstance(profile, dict) else {})
    evidence = extract_hard_evidence(raw, caption)
    evidence['source'] = 'channels_feed_profile'
    accounts_mod.save_content(aid, wid, evidence_json=json.dumps(evidence, ensure_ascii=False))
    return evidence
