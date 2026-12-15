"""Prefer supplied captions, then speech audio, then decoded video; cache only success."""
import hashlib
import json
import re
import time
import tempfile
from pathlib import Path
from urllib.parse import urlparse, quote
import requests


def remote_bytes(url, limit=200_000_000, progress=None):
    host = (urlparse(url).hostname or '').lower()
    if urlparse(url).scheme != 'https' or not any(host == d or host.endswith('.'+d) for d in
        ('douyin.com','douyinvod.com','bytecdn.cn','bytecdn.com','ibytedtos.com','byteoversea.com','qq.com','qpic.cn')):
        raise ValueError('素材地址不属于受支持的平台媒体域名')
    with requests.get(url, timeout=(10,60), stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        if response.is_redirect:
            raise ValueError('素材地址已跳转，请刷新作品后重试')
        content = bytearray()
        total = int(response.headers.get('Content-Length') or 0)
        last_update = 0
        for chunk in response.iter_content(65536):
            content.extend(chunk)
            if len(content) > limit:
                raise ValueError('素材超过本次大小限制')
            if progress and time.monotonic() - last_update >= .5:
                progress(min(100, len(content) / total * 100) if total else None,
                         f'已接收 {len(content)/1048576:.1f} MB')
                last_update = time.monotonic()
        return bytes(content)


def lowest_channels_spec(raw):
    media = ((raw.get('objectDesc') or {}).get('media') or [{}])[0] or {}
    specs = [s for s in (media.get('spec') or []) if isinstance(s, dict) and s.get('fileFormat')]
    if not specs:
        return None
    def rank(spec):
        br = spec.get('bitRate') or 0
        fs = spec.get('fileSize') or 0
        return (br <= 0, br or 10**12, fs <= 0, fs or 10**12)
    specs.sort(key=rank)
    return specs[0]


def lowest_douyin_videos(raw):
    video = raw.get('video') or {}
    tracks = [t for t in (video.get('bit_rate') or []) if isinstance(t, dict)]
    if not tracks:
        return []
    def rank(track):
        addr = track.get('play_addr') or {}
        ds = track.get('data_size') or addr.get('data_size') or 0
        br = track.get('bit_rate') or 0
        return (ds <= 0, ds or 10**12, br <= 0, br or 10**12)
    tracks.sort(key=rank)
    urls = []
    for track in tracks:
        for url in ((track.get('play_addr') or {}).get('url_list') or []):
            if isinstance(url, str) and url.startswith('https://') and url not in urls:
                urls.append(url)
    return urls


def download_channels(item, account, raw, cfg, progress):
    # macOS has no wx_channel helper; the bundled wx_channels_download engine
    # downloads/decrypts the same ChannelsObject through its task API.
    import wx_mac
    if wx_mac.is_mac():
        low_spec = lowest_channels_spec(raw)
        fmt = str((low_spec or {}).get('fileFormat') or '')
        specs = [fmt, ''] if fmt else ['']
        last_error = None
        for idx, spec in enumerate(specs):
            try:
                return wx_mac.download_video(
                    cfg, raw, item, spec=spec, progress=progress)
            except wx_mac.RateLimited as exc:
                raise ValueError(str(exc)) from exc
            except wx_mac.NotConnected as exc:
                raise ValueError(str(exc)) from exc
            except wx_mac.HelperOffline as exc:
                raise ValueError('无法连接视频号助手，请确认电脑微信已打开「视频号」窗口。') from exc
            except ValueError as exc:
                last_error = exc
                if idx + 1 < len(specs):
                    progress('省流规格下载失败，回退默认清晰度重试')
                    continue
                raise
        raise last_error or ValueError('视频号下载失败')
    root = cfg['wx_download'].rstrip('/')
    headers = {'X-Local-Auth':cfg.get('wx_token','')}
    record_url = root + '/api/downloads/' + quote(str(item['id']), safe='')

    def read_record():
        response = requests.get(record_url, headers=headers, timeout=10)
        if response.status_code == 404:
            return {}
        response.raise_for_status()
        record = response.json().get('data') or {}
        return record if str(record.get('videoId')) == str(item['id']) else {}

    def completed_path(record):
        path = Path(record.get('filePath') or '')
        return path if record.get('status') == 'completed' and path.is_file() else None

    # The list's query filter searches titles, not video IDs. Read the exact record.
    cached = completed_path(read_record())
    if cached:
        progress('已复用下载的视频', 100)
        return cached
    media = ((raw.get('objectDesc') or {}).get('media') or [{}])[0]
    base_url = media.get('url','') + media.get('urlToken','')
    if not base_url:
        raise ValueError('视频号未提供可下载视频，请打开微信视频号后重试')
    low_spec = lowest_channels_spec(raw)
    attempts = []
    if low_spec and low_spec.get('fileFormat'):
        fmt = str(low_spec['fileFormat'])
        sep = '&' if '?' in base_url else '?'
        spec_url = base_url if 'X-snsvideoflag=' in base_url else f'{base_url}{sep}X-snsvideoflag={quote(fmt, safe="")}'
        attempts.append((spec_url, fmt))
    attempts.append((base_url, ''))

    last_error = None
    for idx, (url, fmt) in enumerate(attempts):
        body = {'videoUrl':url, 'videoId':item['id'], 'title':item['title'],
                'author':account['name'], 'key':str(media.get('decodeKey') or '')}
        if fmt:
            body['fileFormat'] = fmt
        response = requests.post(root+'/__wx_channels_api/download_video', json=body, headers=headers, timeout=30)
        response.raise_for_status()
        payload = response.json()
        if payload.get('code',0) != 0 or payload.get('success') is False:
            last_error = ValueError('视频号助手拒绝下载任务')
            if idx + 1 < len(attempts):
                continue
            raise last_error
        deadline = time.monotonic() + 600
        backoff = (0.3, 0.5, 0.8, 1.2, 2.0)
        poll_step = 0
        failed_reason = None
        while time.monotonic() < deadline:
            record = read_record()
            path = completed_path(record)
            if path:
                progress('视频下载完成', 100)
                return path
            if record.get('status') == 'failed':
                failed_reason = record.get('errorMessage') or '请刷新作品后重试'
                break
            percent, detail = None, '正在等待视频号助手返回下载结果'
            try:
                response = requests.get(root+'/__wx_channels_api/batch_progress', headers=headers, timeout=5)
                response.raise_for_status()
                data = response.json().get('data') or {}
                tasks = (data.get('tasks') or []) + ([data['currentTask']] if data.get('currentTask') else [])
                task = next((t for t in tasks if str(t.get('videoId') or t.get('id')) == str(item['id'])), None)
                if task:
                    value = task.get('progress')
                    if isinstance(value, (int, float)) and 0 <= value <= 100:
                        percent = value
                    if task.get('totalMB'):
                        detail = f"已下载 {task.get('downloadedMB',0):.1f} / {task['totalMB']:.1f} MB"
            except (requests.RequestException, ValueError, TypeError, AttributeError):
                pass  # Progress telemetry is optional; the exact record decides completion.
            progress('正在下载视频并解密' + (f'（省流 {fmt}）' if fmt else ''), percent, detail)
            time.sleep(backoff[min(poll_step, len(backoff) - 1)])
            poll_step += 1
        if failed_reason is not None:
            last_error = ValueError('视频下载失败：' + failed_reason)
            if idx + 1 < len(attempts):
                progress('省流规格下载失败，回退默认清晰度重试')
                continue
            raise last_error
        raise ValueError('视频号下载等待超时，可稍后重试并复用助手下载记录')
    raise last_error or ValueError('视频号下载失败')


def caption_text(data):
    text = data.decode('utf-8-sig')
    try:
        value = json.loads(text)
        rows = value if isinstance(value,list) else value.get('utterances',value.get('subtitles',[]))
        return '\n'.join(str(r.get('text') or r.get('content') or '').strip() for r in rows if isinstance(r,dict)).strip()
    except (ValueError, AttributeError):
        if '-->' not in text:
            return ''
        return '\n'.join(line.strip() for line in text.splitlines() if line.strip()
            and '-->' not in line and not line.strip().isdigit() and not line.startswith(('WEBVTT','NOTE'))).strip()


def candidates(raw):
    video = raw.get('video') or {}
    media = ((raw.get('objectDesc') or {}).get('media') or [{}])[0]
    subtitles = video.get('subtitle_infos') or raw.get('subtitle_infos') or media.get('subtitle_infos') or []
    captions = [r.get('url') for r in subtitles if isinstance(r,dict) and r.get('url')]
    # Never use raw.music/play_url: that can be background music rather than speech.
    audio = video.get('audio') or media.get('audio') or {}
    if not isinstance(audio,dict): audio={}
    urls = audio.get('url_list') or ([audio['url']] if audio.get('url') else [])
    if not isinstance(urls,list): urls=[]
    for track in video.get('bit_rate_audio') or []:
        links=(track.get('audio_meta') or {}).get('url_list') or {}
        if isinstance(links,dict):
            urls.extend(links[k] for k in ('main_url','backup_url','fallback_url') if links.get(k))
    return captions, urls


import app_paths

CACHE_ROOT = app_paths.data_dir() / 'transcript-cache'
MEDIA_ROOT = app_paths.data_dir() / 'media-temp'


def acquire(item, account, vca, notes, wx, cfg, progress, retain_dir=None):
    key = hashlib.sha256((account['platform']+':'+item['id']).encode()).hexdigest()
    cache = CACHE_ROOT / key / 'transcript.json'
    if cache.exists():
        try:
            saved=json.loads(cache.read_text(encoding='utf-8'))
            if isinstance(saved.get('text'),str) and saved['text'].strip():
                progress('已读取缓存逐字稿',100)
                return saved
        except (ValueError, OSError, AttributeError):
            pass
    # Old successful SRT files can be reused without acquiring the media again.
    result=None
    for filename in ('subtitle.srt','audio.srt'):
        legacy=cache.parent/filename
        if legacy.is_file():
            text=notes.read_srt_text(legacy)
            if text.strip():
                result={'text':text,'source':'历史转写缓存'}
                break
    if result is None:
        MEDIA_ROOT.mkdir(parents=True,exist_ok=True)
        # Only files created inside this owned directory are cleaned up, on both success and failure.
        with tempfile.TemporaryDirectory(prefix=key[:12]+'-',dir=MEDIA_ROOT) as temp:
            folder=Path(temp)
            result=acquire_uncached(item,account,vca,notes,wx,cfg,progress,folder,retain_dir=retain_dir)
    cache.parent.mkdir(parents=True,exist_ok=True)
    temp=cache.with_suffix('.tmp')
    temp.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
    temp.replace(cache)
    return result


def _retain_file(src, retain_dir, default_name):
    if not retain_dir or not src or not Path(src).is_file():
        return ''
    import shutil
    dest_dir = Path(retain_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / (default_name or Path(src).name)
    shutil.copy2(src, dest)
    return str(dest)


def acquire_uncached(item,account,vca,notes,wx,cfg,progress,folder,retain_dir=None):
    raw=item.get('raw') or {}
    if account['platform']=='channels':
        progress('正在获取字幕和音轨信息')
        try:
            detail=wx('/api/channels/feed/profile',{'object_id':item['id'],'nonce_id':raw.get('objectNonceId','')})
            raw=detail.get('object') or raw
        except (ValueError,requests.RequestException):
            if not raw:
                raise
    captions,audio=candidates(raw)
    for url in captions:
        progress('正在获取现成字幕')
        try:
            text=caption_text(remote_bytes(url,5_000_000))
            if text:
                return {'text':text,'source':'平台字幕'}
        except (requests.RequestException,ValueError,UnicodeError):
            pass
    media_path=None
    owned_temp=False
    keep_name=''
    route='独立音频转写'
    for url in audio:
        progress('正在获取独立音频')
        try:
            data=remote_bytes(url,progress=lambda p,d:progress('正在获取独立音频',p,d))
            media_path=folder/'audio.media'
            media_path.write_bytes(data)
            owned_temp=True
            keep_name='audio.m4a'
            break
        except (requests.RequestException,ValueError):
            media_path=None
    if media_path is None:
        route='视频音轨转写'
        progress('正在下载视频'+('并解密' if account['platform']=='channels' else ''))
        if account['platform']=='douyin':
            for low_url in lowest_douyin_videos(raw)[:3]:
                try:
                    progress('正在获取省流低清视频流')
                    data=remote_bytes(low_url,progress=lambda p,d:progress('正在获取省流低清视频流',p,d))
                    media_path=folder/'low_video.mp4'
                    media_path.write_bytes(data)
                    owned_temp=True
                    keep_name='video.mp4'
                    route='低码率视频转写'
                    break
                except (requests.RequestException,ValueError):
                    media_path=None
            if media_path is None:
                # Unlike download_stage, this does not archive the video in video-library.
                path,_=vca.download(item['url'],'douyin',folder)
                if not path or not Path(path).is_file():
                    raise ValueError('视频下载失败，请刷新作品链接后重试')
                media_path=Path(path)
                owned_temp=True
                keep_name=media_path.name if media_path.suffix else 'video.mp4'
        else:
            # The helper owns this original file. Borrow it without deleting or copying it.
            media_path=download_channels(item,account,raw,cfg,progress)
    progress('正在本地转写口播',detail='首次加载本地模型可能较慢，处理后自动清理临时音视频')
    from local_asr import transcribe
    text,engine=transcribe(media_path,folder,cfg,progress)
    if not text.strip():
        raise ValueError('没有识别到口播文字，未保存逐字稿')
    kept = _retain_file(media_path, retain_dir, keep_name) if owned_temp else (str(media_path) if media_path and Path(media_path).is_file() else '')
    out = {'text':text,'source':route+'（'+engine+'）'}
    if kept:
        out['media_path'] = kept
    return out
