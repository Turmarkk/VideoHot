#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
视频拆解 · 本地控制台（多渠道全自动版）
=======================================
一个 localhost 网页：粘贴视频链接 → 实时显示下载/转写进度 →（可选）自动调用大模型
生成合并笔记直接写进 Obsidian。复用 vca_batch 采集 + llm 分析 + notes 写库。

两种模式（hybrid）：
  · 自动：在「⚙️ 模型设置」里配好渠道+key，勾选「完成后自动生成笔记」→ 全自动，脱离 Cursor。
  · 手动：不勾选 → 只做采集（下载+字幕），跑完点「复制分析指令」回 Cursor 让 AI 分析。

启动： python webapp/server.py   （浏览器自动打开 http://127.0.0.1:7800/）
环境： VCA_PORT 端口(默认7800)；VCA_VAULT 覆盖 Obsidian 知识库根
"""

import sys
import os
import re
import json
import time
import uuid
import random
import threading
import queue
import shutil
import subprocess
import webbrowser
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = Path(__file__).parent.resolve()      # webapp/
SKILL = HERE.parent                          # video-copy-analyzer/
sys.path.insert(0, str(SKILL))
sys.path.insert(0, str(HERE))

from flask import Flask, request, Response, jsonify, send_file  # noqa: E402
import app_paths   # 路径与打包运行时解析  # noqa: E402
app_paths.inject_bundled_path()
HERE = app_paths.webapp_dir()
SKILL = app_paths.app_root()
DATA_DIR = app_paths.data_dir()

import vca_batch   # 采集层  # noqa: E402
import llm         # 多渠道大模型  # noqa: E402
import notes       # 渲染+写库  # noqa: E402

if os.environ.get("VCA_VAULT"):
    notes.VAULT = Path(os.environ["VCA_VAULT"])

PORT = int(os.environ.get("VCA_PORT", "7800"))
CONFIG_PATH = DATA_DIR / "config.json"
app = Flask(__name__)

# ---------------- 配置读写 ----------------
DEFAULT_CONFIG = {
    "provider": "deepseek",
    "model": "deepseek-v4-flash",
    "base_url": "https://api.deepseek.com",
    "api_key": "",
    "auto_analyze": False,
    "asr_proofread": True,
    "media_dir": "",
    "account_lib_recent": [],   # 最近使用的账号库，最前=最近
    "vault_path": "",
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    if not isinstance(cfg.get("account_lib_recent"), list):
        cfg["account_lib_recent"] = []
    return cfg


def sync_vault_from_config():
    if os.environ.get("VCA_VAULT"):
        notes.VAULT = Path(os.environ["VCA_VAULT"])
        return
    vp = (load_config().get("vault_path") or "").strip()
    if vp:
        notes.VAULT = Path(vp)


sync_vault_from_config()


def save_config(cfg: dict):
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def list_account_libs() -> list:
    """扫 Obsidian 视频拆解库下一级子目录；最近使用的排最前。"""
    root = notes.VAULT / notes.LIBRARY_SUBDIR
    if not root.exists():
        return []
    libs = sorted(
        p.name for p in root.iterdir()
        if p.is_dir() and not p.name.startswith(".") and not p.name.startswith("_")
    )
    recent = [x for x in (load_config().get("account_lib_recent") or []) if isinstance(x, str)]
    ordered, seen = [], set()
    for name in recent:
        if name in libs and name not in seen:
            ordered.append(name)
            seen.add(name)
    for name in libs:
        if name not in seen:
            ordered.append(name)
    return ordered


def touch_account_lib_recent(name: str):
    """把本次选用的账号库推到 recent 最前并落盘。"""
    name = (name or "").strip()
    if not name:
        return
    cfg = load_config()
    recent = [x for x in (cfg.get("account_lib_recent") or []) if x != name]
    recent.insert(0, name)
    cfg["account_lib_recent"] = recent[:30]
    save_config(cfg)


def apply_account_lib(meta: dict, account_lib: str) -> dict:
    """把账号库写进 meta（内存+磁盘），供后续分析/指令使用。"""
    account_lib = (account_lib or "").strip()
    if not account_lib or not meta:
        return meta
    meta["account_lib"] = account_lib
    folder_name = meta.get("asset_dir", "")
    if folder_name:
        folder = vca_batch.LIB / folder_name
        meta_path = folder / "meta.json"
        if folder.exists():
            try:
                meta_path.write_text(
                    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
    return meta


# ---------------- 全局状态 ----------------
SUBS = []
STATE = {"items": [], "running": False}
NOISE = re.compile(r"rtf|forward|extract_feat|load_data|jieba|prefix dict|Building prefix", re.I)
_COLLECTOR_LOADED = False
_COLLECTOR_LOCK = threading.Lock()
_MEDIA_EXT = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".mp3", ".m4a", ".wav", ".aac"}
_ACTIVE_STAGES = {"queued", "downloading", "waiting", "transcribing", "analyzing"}


def _collector_state_path():
    raw = os.environ.get("VCA_COLLECTOR_STATE", "").strip()
    if raw.lower() in ("0", "off", "none"):
        return None
    if raw:
        return Path(raw)
    return app_paths.data_dir() / "collector-state.json"


def _safe_asset_dir(name: str):
    name = str(name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name or ".." in name:
        return None
    root = vca_batch.LIB.resolve()
    folder = (root / name).resolve()
    try:
        folder.relative_to(root)
    except ValueError:
        return None
    return folder


def _find_media(folder: Path):
    if not folder or not folder.is_dir():
        return None
    preferred = folder / "video.mp4"
    if preferred.is_file():
        return preferred
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _MEDIA_EXT]
    files.sort(key=lambda p: p.stat().st_size if p.exists() else 0, reverse=True)
    return files[0] if files else None


def _asset_view(meta: dict) -> dict:
    folder_name = str((meta or {}).get("asset_dir") or "")
    folder = _safe_asset_dir(folder_name)
    media = _find_media(folder) if folder else None
    srt = (folder / "subtitle.srt") if folder else None
    return {
        "folder": folder_name,
        "title": (meta or {}).get("title") or "",
        "duration": (meta or {}).get("duration_sec") or 0,
        "has_media": bool(media),
        "has_transcript": bool(srt and srt.is_file()),
        "lines": (meta or {}).get("subtitle_lines", 0) or 0,
    }


def _refresh_item_files(it: dict) -> dict:
    view = _asset_view({"asset_dir": it.get("folder") or "", "title": it.get("title") or "",
                        "duration_sec": it.get("duration") or 0,
                        "subtitle_lines": it.get("lines") or 0})
    it["has_media"] = view["has_media"]
    it["has_transcript"] = view["has_transcript"]
    if not it.get("title"):
        it["title"] = view["title"]
    return it


def _new_collector_item(url: str) -> dict:
    return {
        "id": uuid.uuid4().hex[:12],
        "url": url,
        "stage": "queued",
        "pct": 0,
        "lines": 0,
        "folder": "",
        "platform": vca_batch.detect_platform(url),
        "error": "",
        "note": "",
        "category": "",
        "title": "",
        "duration": 0,
        "has_media": False,
        "has_transcript": False,
        "created": time.time(),
    }


def _save_collector_state():
    if not _COLLECTOR_LOADED:
        return
    path = _collector_state_path()
    if not path:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(STATE["items"], ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _normalize_loaded_item(it: dict) -> dict:
    if not it.get("id"):
        it["id"] = uuid.uuid4().hex[:12]
    if it.get("stage") in _ACTIVE_STAGES:
        it["stage"] = "failed"
        it["error"] = it.get("error") or "上次采集中断，可点重试"
    _refresh_item_files(it)
    return it


def _hydrate_from_library():
    rows = []
    lib = vca_batch.LIB
    if not lib.is_dir():
        STATE["items"] = []
        return
    for meta_path in lib.glob("*/meta.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        url = str(meta.get("source_url") or "").strip()
        if not url:
            continue
        st = str(meta.get("status") or "")
        it = _new_collector_item(url)
        it.update(_asset_view(meta))
        it["created"] = meta.get("collected_time") or it["created"]
        if st == "analyzed":
            it["stage"] = "noted"
            it["note"] = meta.get("note_path") or ""
            it["category"] = meta.get("category") or ""
        elif st in ("extracted", "skipped"):
            it["stage"] = "done"
        else:
            it["stage"] = "failed"
            it["error"] = meta.get("error") or st or "失败"
        rows.append(it)
    rows.sort(key=lambda r: str(r.get("created") or ""), reverse=True)
    seen, uniq = set(), []
    for it in rows:
        if it["url"] in seen:
            continue
        seen.add(it["url"])
        uniq.append(it)
    STATE["items"] = uniq[:60]


def ensure_collector_loaded():
    global _COLLECTOR_LOADED
    if _COLLECTOR_LOADED:
        return
    with _COLLECTOR_LOCK:
        if _COLLECTOR_LOADED:
            return
        path = _collector_state_path()
        loaded = False
        if path and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    STATE["items"] = [
                        _normalize_loaded_item(it) for it in data
                        if isinstance(it, dict) and it.get("url")
                    ]
                    loaded = True
            except Exception:
                loaded = False
        if path and not loaded:
            _hydrate_from_library()
            _COLLECTOR_LOADED = True
            _save_collector_state()
            return
        _COLLECTOR_LOADED = True


def _find_collector_item(cid: str):
    ensure_collector_loaded()
    for it in STATE["items"]:
        if it.get("id") == cid:
            return it
    return None


def _delete_asset(name: str):
    folder = _safe_asset_dir(name)
    if folder and folder.is_dir():
        shutil.rmtree(folder)


def broadcast(event: dict):
    data = json.dumps(event, ensure_ascii=False)
    for q in list(SUBS):
        try:
            q.put_nowait(data)
        except Exception:
            pass


def set_item(idx: int, **kw):
    if 0 <= idx < len(STATE["items"]):
        STATE["items"][idx].update(kw)
        _save_collector_state()
        broadcast({"type": "item", "idx": idx, "item": STATE["items"][idx]})


# ------------- 捕获采集层 stdout 转实时进度（线程感知版） -------------
class ProgressTee:
    """每个线程独立的缓冲区与任务 idx（threading.local），
    多路并行下载时各线程的输出归属到各自的进度卡片，互不串扰。"""

    def __init__(self):
        self.orig = sys.__stdout__
        self._tls = threading.local()

    def set_idx(self, i):
        self._tls.idx = i
        self._tls.last_pct = -10
        self._tls.last_emit = 0.0

    def write(self, s):
        try:
            if self.orig:
                self.orig.write(s)
        except Exception:
            pass
        buf = getattr(self._tls, "buf", "") + s
        while True:
            m = re.search(r"[\r\n]", buf)
            if not m:
                break
            line = buf[:m.start()]
            buf = buf[m.end():]
            if line.strip():
                self._handle(line.strip())
        self._tls.buf = buf

    def _handle(self, line):
        i = getattr(self._tls, "idx", None)
        mp = re.search(r"进度:\s*([\d.]+)%", line)
        if mp and i is not None:
            pct = float(mp.group(1))
            now = time.time()
            last_pct = getattr(self._tls, "last_pct", -10)
            last_emit = getattr(self._tls, "last_emit", 0.0)
            if pct - last_pct >= 2 or pct >= 100 or now - last_emit > 0.3:
                self._tls.last_pct = pct
                self._tls.last_emit = now
                set_item(i, stage="downloading", pct=round(pct, 1))
            return
        if i is not None and ("下载完成" in line):
            set_item(i, pct=100)
        if i is not None and ("[2/2]" in line or "转写字幕" in line or "🎤" in line
                              or "提交火山字幕" in line or "FunASR" in line
                              or "SenseVoice" in line or "coli" in line):
            set_item(i, stage="transcribing")
        if NOISE.search(line):
            return
        broadcast({"type": "log", "text": line})

    def flush(self):
        try:
            if self.orig:
                self.orig.flush()
        except Exception:
            pass


def resolve_collector_asr() -> str:
    """单条采集默认走本地 coli；仅当显式设置 VCA_ASR_ENGINE 时才改用火山或 FunASR。"""
    env = (os.environ.get("VCA_ASR_ENGINE") or "").strip().lower()
    if env in vca_batch.ASR_ENGINES:
        return vca_batch.set_asr_engine(env)
    return vca_batch.set_asr_engine("coli")


def collector_asr_blocker(eng: str):
    if eng == "volcengine":
        try:
            from transcribe_volcengine import check_config
            if not check_config():
                return ("❌ 未检测到火山字幕凭据（VOLCENGINE_SUBTITLE_*）。"
                        "单条采集默认使用本地 coli，请重启控制台；若坚持走火山请先配置环境变量。")
        except Exception as e:
            return f"❌ 火山字幕配置检查失败：{e}"
    if eng == "coli":
        from local_asr import COLI
        if not COLI.is_file():
            return "❌ 未安装 coli，请进入项目 tools/local-asr 目录执行 npm ci"
    return None


def _do_analyze(idx, meta, cfg):
    """对单条已提取字幕的视频做大模型分析并写入 Obsidian。"""
    account_lib = (meta.get("account_lib") or "").strip()
    if not account_lib:
        raise RuntimeError("未指定账号库，已跳过自动写笔记")
    folder = vca_batch.LIB / meta.get("asset_dir", "")
    srt = folder / "subtitle.srt"
    if not srt.exists():
        raise RuntimeError("找不到字幕文件")
    broadcast({"type": "log", "text": f"🤖 调用 {cfg.get('provider')}/{cfg.get('model')} 分析中… → {account_lib}"})
    transcript = notes.read_srt_text(srt)
    data = llm.analyze_video(cfg, transcript, meta)
    res = notes.write_note(meta, data, folder, account_lib=account_lib)  # 会回填 meta（内存）
    (folder / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    broadcast({"type": "log", "text": f"📝 已写入笔记：{res['note_rel']}"})
    return res


def _finish_item(i, meta, can_auto, cfg, account_lib=""):
    """根据采集结果 meta 收尾：标记完成/失败 →（可选）自动分析。批处理与重试共用。"""
    if account_lib:
        meta = apply_account_lib(meta, account_lib)
    st = meta.get("status")
    view = _asset_view(meta)
    if st in ("extracted", "skipped", "analyzed"):
        set_item(i, stage="done", pct=100, error="", **view)
        # 已分析过：直接标记 noted
        if st == "analyzed" and meta.get("note_path"):
            set_item(i, stage="noted", note=meta.get("note_path", ""),
                     category=meta.get("category", ""), **view)
        elif can_auto:
            if not (meta.get("account_lib") or "").strip():
                set_item(i, stage="done",
                         error="未选账号库，已跳过自动写笔记（复制分析指令后自行填写）")
                broadcast({"type": "log",
                           "text": f"⚠️ 第 {i + 1} 条未选账号库，跳过自动写笔记"})
            else:
                set_item(i, stage="analyzing")
                try:
                    res = _do_analyze(i, meta, cfg)
                    set_item(i, stage="noted", note=res["note_rel"],
                             category=res["category"])
                except Exception as ae:
                    import traceback
                    traceback.print_exc()
                    # 采集已成功，分析失败不影响字幕产物
                    set_item(i, stage="done", error="分析失败：" + str(ae)[:160], **view)
    else:
        set_item(i, stage="failed", error=meta.get("error", st or "失败"), **view)


def _process_item(i, u, force, can_auto, cfg, account_lib=""):
    """串行处理单条链接：下载+转写 → 收尾。单条重试用。"""
    try:
        meta = vca_batch.process_one(u, force=force)
        _finish_item(i, meta, can_auto, cfg, account_lib=account_lib)
    except Exception as e:
        import traceback
        traceback.print_exc()
        set_item(i, stage="failed", error=str(e)[:160])


# 下载并发路数：网络 IO 型可并行；>3 容易触发抖音限流，不建议调高
DL_CONCURRENCY = 3


def worker(urls, force, auto, account_lib=""):
    """流水线调度：N 路并行下载（IO 型）→ 单路排队转写（CPU 型）。
    下载完一条立即入转写队列，下载与转写同时进行，总耗时≈转写总和。"""
    account_lib = (account_lib or "").strip()
    cfg = load_config()
    can_auto = bool(auto and cfg.get("api_key"))
    if auto and not cfg.get("api_key"):
        broadcast({"type": "log", "text": "⚠️ 勾选了自动分析，但未配置 API key，将只做采集。"})
    if auto and cfg.get("api_key") and not account_lib:
        broadcast({"type": "log",
                   "text": "⚠️ 勾选了自动分析但未选账号库：将只做采集；分析指令里账号库留空待填。"})
    if account_lib:
        touch_account_lib_recent(account_lib)
        broadcast({"type": "log", "text": f"📂 本批账号库：{account_lib}"})
    else:
        broadcast({"type": "log", "text": "📂 本批未指定账号库（meta.account_lib 留空）"})

    ensure_collector_loaded()
    fresh = [_new_collector_item(u) for u in urls]
    STATE["items"] = fresh + list(STATE["items"])
    STATE["running"] = True
    _save_collector_state()
    broadcast({"type": "reset", "items": STATE["items"]})

    if not vca_batch.ensure_ffmpeg():
        broadcast({"type": "log", "text": "❌ 未找到 ffmpeg"})

    eng = resolve_collector_asr()
    eng_label = vca_batch.ENGINE_LABEL.get(eng, eng)
    blocked = collector_asr_blocker(eng)
    if blocked:
        broadcast({"type": "log", "text": blocked})
        for i in range(len(urls)):
            set_item(i, stage="failed", error=blocked[:160])
        STATE["running"] = False
        broadcast({"type": "done", "ok": 0, "noted": 0, "total": len(urls)})
        return

    tee = ProgressTee()
    old = sys.stdout
    sys.stdout = tee

    url_q = queue.Queue()      # 待下载
    for i, u in enumerate(urls):
        url_q.put((i, u))
    trans_q = queue.Queue()    # 已下载、待转写
    n_dl = min(DL_CONCURRENCY, len(urls))
    broadcast({
        "type": "log",
        "text": f"🚀 流水线启动：{n_dl} 路并行下载 + 1 路转写队列（共 {len(urls)} 条）｜ASR={eng_label}",
    })

    def dl_worker(slot):
        time.sleep(slot * random.uniform(0.8, 1.6))   # 错峰启动，降低限流概率
        while True:
            try:
                i, u = url_q.get_nowait()
            except queue.Empty:
                return
            tee.set_idx(i)
            set_item(i, stage="downloading")
            try:
                st = vca_batch.download_stage(u, force=force)
            except Exception as e:
                import traceback
                traceback.print_exc()
                set_item(i, stage="failed", error=str(e)[:160])
                continue
            if st["action"] == "transcribe":
                view = _asset_view(st["meta"])
                set_item(i, stage="waiting", pct=100, title=view["title"], folder=view["folder"],
                         duration=view["duration"], has_media=view["has_media"])
                trans_q.put((i, st))
            else:
                # 已跳过 / 下载失败 / 已分析过 → 直接收尾（自动分析是网络调用，可并行）
                _finish_item(i, st["meta"], can_auto, cfg, account_lib=account_lib)
            time.sleep(random.uniform(1.0, 2.5))      # 同线程两次下载间随机间隔，防限流

    dl_threads = [threading.Thread(target=dl_worker, args=(s,), daemon=True)
                  for s in range(n_dl)]
    for t in dl_threads:
        t.start()

    def closer():
        for t in dl_threads:
            t.join()
        trans_q.put(None)   # 全部下载结束 → 通知转写队列收尾

    threading.Thread(target=closer, daemon=True).start()

    # 转写消费者：单路排队（本地 coli / FunASR 单实例；火山亦限流友好）
    try:
        while True:
            got = trans_q.get()
            if got is None:
                break
            i, st = got
            tee.set_idx(i)
            set_item(i, stage="transcribing")
            try:
                meta = vca_batch.transcribe_stage(st)
                _finish_item(i, meta, can_auto, cfg, account_lib=account_lib)
            except Exception as e:
                import traceback
                traceback.print_exc()
                set_item(i, stage="failed", error=str(e)[:160])
    finally:
        sys.stdout = old
        tee.set_idx(None)
        STATE["running"] = False
        batch = STATE["items"][:len(urls)]
        noted = sum(1 for it in batch if it["stage"] == "noted")
        ok = sum(1 for it in batch if it["stage"] in ("done", "noted"))
        # 批次结束后刷新账号库采集清单上的 ✓/○/△ 状态
        if account_lib:
            try:
                notes.refresh_collect_log_status(account_lib)
                broadcast({"type": "log", "text": f"📋 已刷新采集清单状态：{account_lib}"})
            except Exception as e:
                broadcast({"type": "log", "text": f"⚠️ 刷新采集清单失败：{e}"})
        broadcast({"type": "done", "ok": ok, "noted": noted, "total": len(urls)})


def retry_worker(idx, force, auto, account_lib=""):
    """对单条失败任务原地重试，卡片复用同一位置实时刷新。"""
    account_lib = (account_lib or "").strip()
    cfg = load_config()
    can_auto = bool(auto and cfg.get("api_key"))
    if account_lib:
        touch_account_lib_recent(account_lib)
    STATE["running"] = True
    u = STATE["items"][idx]["url"]
    broadcast({"type": "log", "text": f"🔄 重试第 {idx + 1} 条：{u}"})

    tee = ProgressTee()
    old = sys.stdout
    sys.stdout = tee
    try:
        blocked = collector_asr_blocker(resolve_collector_asr())
        if blocked:
            broadcast({"type": "log", "text": blocked})
            set_item(idx, stage="failed", error=blocked[:160])
            return
        tee.set_idx(idx)
        set_item(idx, stage="downloading", pct=0, error="")
        _process_item(idx, u, force, can_auto, cfg, account_lib=account_lib)
    finally:
        sys.stdout = old
        tee.set_idx(None)
        STATE["running"] = False
        ok = STATE["items"][idx]["stage"] in ("done", "noted")
        if account_lib:
            try:
                notes.refresh_collect_log_status(account_lib)
            except Exception:
                pass
        broadcast({"type": "retry_done", "idx": idx, "ok": ok})


def _is_retryable(it: dict) -> bool:
    return it.get("stage") == "failed" or (it.get("stage") == "done" and it.get("error"))


def retry_all_worker(indices, force, auto, account_lib=""):
    """按卡片原顺序（index 升序）逐条重试失败项，不并行。"""
    account_lib = (account_lib or "").strip()
    cfg = load_config()
    can_auto = bool(auto and cfg.get("api_key"))
    if account_lib:
        touch_account_lib_recent(account_lib)
    indices = sorted(int(i) for i in indices)
    STATE["running"] = True
    broadcast({"type": "log",
               "text": f"🔄 全部重试启动：共 {len(indices)} 条，按顺序逐条处理"})

    tee = ProgressTee()
    old = sys.stdout
    sys.stdout = tee
    ok_n = fail_n = 0
    try:
        blocked = collector_asr_blocker(resolve_collector_asr())
        if blocked:
            broadcast({"type": "log", "text": blocked})
            return
        for n, idx in enumerate(indices, 1):
            if not (0 <= idx < len(STATE["items"])):
                continue
            it = STATE["items"][idx]
            if not _is_retryable(it) and it.get("stage") not in ("queued",):
                # 允许刚从素材库加载的 failed；跳过已成功的
                if it.get("stage") in ("done", "noted") and not it.get("error"):
                    continue
            u = it["url"]
            broadcast({"type": "log",
                       "text": f"🔄 [{n}/{len(indices)}] 重试第 {idx + 1} 条：{u}"})
            tee.set_idx(idx)
            set_item(idx, stage="downloading", pct=0, error="")
            try:
                _process_item(idx, u, force, can_auto, cfg, account_lib=account_lib)
            except Exception as e:
                import traceback
                traceback.print_exc()
                set_item(idx, stage="failed", error=str(e)[:160])
            if STATE["items"][idx]["stage"] in ("done", "noted"):
                ok_n += 1
            else:
                fail_n += 1
    finally:
        sys.stdout = old
        tee.set_idx(None)
        STATE["running"] = False
        if account_lib:
            try:
                notes.refresh_collect_log_status(account_lib)
            except Exception:
                pass
        broadcast({"type": "retry_all_done", "ok": ok_n, "fail": fail_n, "total": len(indices)})
        broadcast({"type": "log",
                   "text": f"=== 全部重试结束：成功 {ok_n} / 仍失败 {fail_n} / 共 {len(indices)} ==="})


def _scan_library_failed() -> list:
    """扫 video-library 里 download_failed / failed 条目，按采集时间升序（先失败的先重试）。"""
    rows = []
    if not vca_batch.LIB.exists():
        return rows
    for meta_path in vca_batch.LIB.glob("*/meta.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        st = meta.get("status", "")
        if st not in ("download_failed", "failed"):
            continue
        url = meta.get("source_url") or ""
        if not url:
            continue
        rows.append({
            "url": url,
            "stage": "failed",
            "pct": 0,
            "lines": meta.get("subtitle_lines", 0) or 0,
            "folder": meta.get("asset_dir", "") or meta_path.parent.name,
            "platform": meta.get("source_platform") or vca_batch.detect_platform(url),
            "error": (meta.get("error") or st),
            "note": "",
            "category": meta.get("category", ""),
            "collected_time": meta.get("collected_time", ""),
            "video_id": meta.get("video_id", ""),
        })
    rows.sort(key=lambda r: r.get("collected_time") or "")
    return rows


# ---------------- 路由 ----------------
@app.get("/")
def index():
    return Response((HERE / "workspace.html").read_text(encoding="utf-8"), mimetype="text/html",
                    headers={"Cache-Control": "no-store"})


@app.get("/legacy")
def legacy():
    return Response((HERE / "workspace.html").read_text(encoding="utf-8"), mimetype="text/html",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def api_health():
    return jsonify(check_environment_health())


_DESKTOP_FOCUS_CB = None
_DESKTOP_QUIT_CB = None


def set_desktop_focus_callback(cb):
    global _DESKTOP_FOCUS_CB
    _DESKTOP_FOCUS_CB = cb


def set_desktop_quit_callback(cb):
    global _DESKTOP_QUIT_CB
    _DESKTOP_QUIT_CB = cb
    try:
        import updater
        updater.set_quit_callback(cb)
    except Exception:
        pass


@app.get("/api/app/info")
def api_app_info():
    try:
        from app_meta import APP_NAME, APP_VERSION, GITHUB_REPO
    except Exception:
        APP_NAME, APP_VERSION, GITHUB_REPO = "VideoHot", "1.0.0", ""
    return jsonify(
        ok=True,
        app_name=APP_NAME,
        version=APP_VERSION,
        github_repo=GITHUB_REPO,
        frozen=app_paths.is_frozen(),
        portable=app_paths.is_portable_mode(),
        data_dir=str(app_paths.data_dir()),
        port=PORT,
        platform=sys.platform,
    )


@app.get("/api/app/update/check")
def api_app_update_check():
    import updater
    force = request.args.get("force", "").strip().lower() in ("1", "true", "yes")
    return jsonify(updater.check_for_updates(force=force))


@app.get("/api/app/update/status")
def api_app_update_status():
    import updater
    return jsonify(updater.get_status())


@app.post("/api/app/update/download")
def api_app_update_download():
    import updater
    if callable(_DESKTOP_QUIT_CB):
        updater.set_quit_callback(_DESKTOP_QUIT_CB)
    body = request.get_json(force=True, silent=True) or {}
    auto_install = bool(body.get("auto_install", True))
    res = updater.start_download(auto_install=auto_install)
    return jsonify(res), (200 if res.get("ok") else 400)


@app.post("/api/app/update/install")
def api_app_update_install():
    import updater
    if callable(_DESKTOP_QUIT_CB):
        updater.set_quit_callback(_DESKTOP_QUIT_CB)
    res = updater.trigger_install()
    return jsonify(res), (200 if res.get("ok") else 400)


@app.post("/api/app/update/skip")
def api_app_update_skip():
    import updater
    body = request.get_json(force=True, silent=True) or {}
    return jsonify(updater.set_skipped_version(str(body.get("version") or "")))


@app.post("/api/app/focus")
def api_app_focus():
    if callable(_DESKTOP_FOCUS_CB):
        try:
            _DESKTOP_FOCUS_CB()
        except Exception:
            pass
    return jsonify(ok=True)


@app.get("/api/setup/status")
def api_setup_status():
    import env_setup
    return jsonify(ok=True, **env_setup.status())


@app.post("/api/setup/run")
def api_setup_run():
    import env_setup
    body = request.get_json(force=True, silent=True) or {}
    targets = body.get("targets") or ["all"]
    if isinstance(targets, str):
        targets = [targets]
    try:
        return jsonify(env_setup.start_setup(targets, notes.VAULT))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400


_FFMPEG_VERSION_CACHE: dict[str, str] = {}


def check_environment_health() -> dict:
    import accounts as _accounts
    import asr_worker as _asr_worker
    import local_asr as _local_asr
    import providers as _providers

    cfg = load_config()
    try:
        lib_cfg = _accounts.settings()
    except Exception:
        lib_cfg = {}

    items = []

    # 1. FFmpeg (cached per resolved binary path so repeated /api/health calls take ~0ms)
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        try:
            if vca_batch.ensure_ffmpeg():
                ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
        except Exception:
            ffmpeg_bin = None
    if ffmpeg_bin:
        ver = _FFMPEG_VERSION_CACHE.get(ffmpeg_bin)
        if not ver:
            ver = "可用"
            try:
                proc = subprocess.run(
                    [ffmpeg_bin, "-version"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                first = (proc.stdout or "").splitlines()[:1]
                if first:
                    ver = first[0].split("Copyright")[0].strip()[:64]
            except Exception:
                pass
            _FFMPEG_VERSION_CACHE[ffmpeg_bin] = ver
        items.append({
            "key": "ffmpeg", "label": "FFmpeg 音视频引擎", "status": "ok",
            "summary": ver, "hint": "",
        })
    else:
        items.append({
            "key": "ffmpeg", "label": "FFmpeg 音视频引擎", "status": "error",
            "summary": "未检测到 ffmpeg",
            "hint": "请安装 FFmpeg 并加入 PATH（Windows 可运行 winget install Gyan.FFmpeg）",
        })

    # 2. Local ASR
    if _asr_worker.is_available():
        items.append({
            "key": "asr", "label": "本地离线转写（ASR）", "status": "ok",
            "summary": "常驻 SenseVoice int8 + Silero VAD 就绪（免重加载）", "hint": "",
        })
    elif _local_asr.COLI.is_file():
        items.append({
            "key": "asr", "label": "本地离线转写（ASR）", "status": "ok",
            "summary": "本地 coli CLI 转写就绪",
            "hint": "首次转写会自动下载模型，下载后即可启用常驻 SenseVoice 加速",
        })
    else:
        items.append({
            "key": "asr", "label": "本地离线转写（ASR）", "status": "error",
            "summary": "尚未安装本地转写依赖",
            "hint": "请进入 tools/local-asr 目录运行 npm ci",
        })

    # 3 & 4. Pluggable Platform Providers (Douyin & WeChat Channels)
    for provider in _providers.list_providers():
        try:
            items.append(provider.check_health(lib_cfg))
        except Exception as exc:
            items.append({
                "key": provider.platform, "label": provider.label or provider.platform,
                "status": "warn", "summary": f"检测异常：{str(exc)[:80]}", "hint": "",
            })

    # 5. LLM API Key
    if cfg.get("api_key"):
        items.append({
            "key": "llm", "label": "带货识别大模型", "status": "ok",
            "summary": f"已配置 {cfg.get('provider') or 'custom'} / {cfg.get('model') or '默认模型'}",
            "hint": "",
        })
    else:
        items.append({
            "key": "llm", "label": "带货识别大模型", "status": "warn",
            "summary": "未配置 API Key（仅保存口播逐字稿，不自动识别带货）",
            "hint": "在下方「分析模型」填写 API Key 即可一键提取逐字稿并识别带货",
        })

    # 6. Obsidian Vault
    vault = Path(notes.VAULT)
    if vault.exists() and vault.is_dir() and os.access(vault, os.W_OK):
        items.append({
            "key": "vault", "label": "Obsidian 知识库目录", "status": "ok",
            "summary": f"目录可写：{vault}", "hint": "",
        })
    elif vault.parent.exists() and os.access(vault.parent, os.W_OK):
        items.append({
            "key": "vault", "label": "Obsidian 知识库目录", "status": "warn",
            "summary": f"目录尚未创建（首次导出时自动新建）：{vault}",
            "hint": "可在下方修改为你现有的 Obsidian Vault 目录",
        })
    else:
        items.append({
            "key": "vault", "label": "Obsidian 知识库目录", "status": "error",
            "summary": f"目录不存在或不可写：{vault}",
            "hint": "请在下方「Obsidian 知识库」设置为有效路径，或配置环境变量 VCA_VAULT",
        })

    ready_count = sum(1 for it in items if it.get("status") == "ok")
    return {
        "ok": True,
        "ready_count": ready_count,
        "total_count": len(items),
        "items": items,
        "providers": [{"platform": p.platform, "label": p.label} for p in _providers.list_providers()],
    }


@app.get("/api/providers")
def providers():
    return jsonify({k: {"label": v["label"], "base": v["base"],
                        "models": v["models"], "kind": v["kind"],
                        "key_url": v.get("key_url", "")}
                    for k, v in llm.PROVIDERS.items()})


@app.get("/api/account-libs")
def account_libs():
    """返回视频拆解库下账号库列表（最近使用置顶）。"""
    cfg = load_config()
    return jsonify({
        "libs": list_account_libs(),
        "recent": cfg.get("account_lib_recent") or [],
        "root": str(notes.VAULT / notes.LIBRARY_SUBDIR),
    })


@app.get("/api/config")
def get_config():
    cfg = load_config()
    key = cfg.get("api_key", "")
    return jsonify({
        "provider": cfg.get("provider"),
        "model": cfg.get("model"),
        "base_url": cfg.get("base_url"),
        "auto_analyze": cfg.get("auto_analyze", False),
        "asr_proofread": bool(cfg.get("asr_proofread", True)),
        "has_key": bool(key),
        "key_hint": ("****" + key[-4:]) if len(key) >= 4 else ("已保存" if key else ""),
        "account_lib_recent": cfg.get("account_lib_recent") or [],
        "vault_path": str(notes.VAULT),
        "media_dir": cfg.get("media_dir") or "",
        "effective_media_dir": str(app_paths.media_base_dir()),
        "wx_downloads_dir": str(app_paths.wx_downloads_dir()),
        "work_media_dir": str(app_paths.work_media_dir()),
        "video_library_dir": str(app_paths.video_library_dir()),
    })


@app.post("/api/config")
def set_config():
    body = request.get_json(force=True, silent=True) or {}
    cfg = load_config()
    for f in ("provider", "model", "base_url", "auto_analyze", "asr_proofread"):
        if f in body:
            cfg[f] = body[f]
    if "vault_path" in body and isinstance(body["vault_path"], str):
        vp = body["vault_path"].strip()
        cfg["vault_path"] = vp
        if vp and not os.environ.get("VCA_VAULT"):
            notes.VAULT = Path(vp)
    if "media_dir" in body and isinstance(body["media_dir"], str):
        md = body["media_dir"].strip()
        cfg["media_dir"] = str(Path(md).expanduser().resolve()) if md else ""
    # api_key 留空表示不修改
    if body.get("api_key"):
        cfg["api_key"] = body["api_key"].strip()
    save_config(cfg)
    try:
        import media_store
        media_store.refresh_roots()
        vca_batch.LIB = app_paths.video_library_dir()
    except Exception:
        pass
    return jsonify(
        ok=True,
        vault_path=str(notes.VAULT),
        media_dir=cfg.get("media_dir") or "",
        effective_media_dir=str(app_paths.media_base_dir()),
        wx_downloads_dir=str(app_paths.wx_downloads_dir()),
    )


@app.post("/api/test_llm")
def test_llm():
    body = request.get_json(force=True, silent=True) or {}
    cfg = load_config()
    for f in ("provider", "model", "base_url"):
        if body.get(f):
            cfg[f] = body[f]
    if body.get("api_key"):
        cfg["api_key"] = body["api_key"].strip()
    if not cfg.get("api_key"):
        return jsonify(ok=False, msg="未配置 API key")
    return jsonify(**llm.test_connection(cfg))


@app.post("/api/submit")
def submit():
    if STATE["running"]:
        return jsonify(ok=False, msg="正在处理中，请等当前批次完成"), 409
    body = request.get_json(force=True, silent=True) or {}
    raw = body.get("links", "")
    force = bool(body.get("force"))
    auto = bool(body.get("auto"))
    account_lib = str(body.get("account_lib") or "").strip()
    # 只允许写入真实存在的账号库目录，防止脏值
    if account_lib and account_lib not in list_account_libs():
        return jsonify(ok=False, msg=f"账号库不存在：{account_lib}"), 400
    seen, urls = set(), []
    for line in str(raw).splitlines():
        u = vca_batch.clean_link(line)   # 自动从整段分享文案里提取真正的链接
        if u and u not in seen:
            seen.add(u)
            urls.append(u)
    if not urls:
        return jsonify(ok=False, msg="没有识别到有效链接（请确认粘贴的内容里含 http 链接）"), 400
    ensure_collector_loaded()
    existing = {it.get("url") for it in STATE["items"]}
    skipped = [u for u in urls if u in existing]
    urls = [u for u in urls if u not in existing]
    if not urls:
        return jsonify(ok=False, msg="这些链接已经在采集记录里", skipped=len(skipped)), 400
    # 选了账号库：把本批粘贴链接写进该库「_采集链接清单.md」（最新置顶）
    log_path = None
    if account_lib:
        try:
            log_path = notes.prepend_collect_log(account_lib, raw, urls)
            if log_path:
                broadcast({"type": "log",
                           "text": f"📋 已写入采集清单（最新置顶）：{account_lib}/{notes.COLLECT_LOG_NAME}"})
        except Exception as e:
            broadcast({"type": "log", "text": f"⚠️ 写入采集清单失败：{e}"})
    threading.Thread(target=worker, args=(urls, force, auto, account_lib), daemon=True).start()
    return jsonify(ok=True, count=len(urls), skipped=len(skipped), account_lib=account_lib, collect_log=log_path)


@app.post("/api/retry")
def retry():
    """重试单条失败（或分析失败）的任务。"""
    if STATE["running"]:
        return jsonify(ok=False, msg="正在处理中，请等当前任务完成"), 409
    body = request.get_json(force=True, silent=True) or {}
    idx = body.get("idx", -1)
    if not isinstance(idx, int) or not (0 <= idx < len(STATE["items"])):
        return jsonify(ok=False, msg="无效的任务序号"), 400
    it = STATE["items"][idx]
    if not _is_retryable(it):
        return jsonify(ok=False, msg="该条目当前无需重试"), 400
    force = bool(body.get("force", True))  # 失败重试默认 force
    auto = bool(body.get("auto"))
    account_lib = str(body.get("account_lib") or "").strip()
    if account_lib and account_lib not in list_account_libs():
        return jsonify(ok=False, msg=f"账号库不存在：{account_lib}"), 400
    threading.Thread(target=retry_worker, args=(idx, force, auto, account_lib), daemon=True).start()
    return jsonify(ok=True)


@app.get("/api/failed")
def list_failed():
    """列出素材库中 download_failed / failed 条目（按采集时间升序）。"""
    rows = _scan_library_failed()
    return jsonify({"count": len(rows), "items": rows})


@app.post("/api/load_failed")
def load_failed():
    """把素材库失败项加载进进度卡片，便于一键/全部重试。"""
    if STATE["running"]:
        return jsonify(ok=False, msg="正在处理中，请等当前任务完成"), 409
    rows = _scan_library_failed()
    if not rows:
        return jsonify(ok=False, msg="素材库里没有失败项", count=0)
    # 去掉内部排序字段，保留卡片字段
    items = []
    for r in rows:
        items.append({
            "url": r["url"], "stage": "failed", "pct": 0,
            "lines": r.get("lines", 0), "folder": r.get("folder", ""),
            "platform": r.get("platform", ""), "error": r.get("error", "下载失败"),
            "note": "", "category": r.get("category", ""),
        })
    STATE["items"] = items
    broadcast({"type": "reset", "items": STATE["items"]})
    broadcast({"type": "log",
               "text": f"📥 已从素材库加载 {len(items)} 条失败项（按采集顺序），可点「全部重试」或单条「重试」"})
    return jsonify(ok=True, count=len(items))


@app.post("/api/retry_all")
def retry_all():
    """按顺序全部重试当前进度里的失败项（不并行）。"""
    if STATE["running"]:
        return jsonify(ok=False, msg="正在处理中，请等当前任务完成"), 409
    body = request.get_json(force=True, silent=True) or {}
    # 可选：先从素材库加载失败项
    if body.get("load_from_library"):
        rows = _scan_library_failed()
        if not rows:
            return jsonify(ok=False, msg="素材库里没有失败项"), 400
        STATE["items"] = [{
            "url": r["url"], "stage": "failed", "pct": 0,
            "lines": r.get("lines", 0), "folder": r.get("folder", ""),
            "platform": r.get("platform", ""), "error": r.get("error", "下载失败"),
            "note": "", "category": r.get("category", ""),
        } for r in rows]
        broadcast({"type": "reset", "items": STATE["items"]})

    indices = [i for i, it in enumerate(STATE["items"]) if _is_retryable(it)]
    if not indices:
        return jsonify(ok=False, msg="当前没有可重试的失败项"), 400
    force = bool(body.get("force", True))
    auto = bool(body.get("auto"))
    account_lib = str(body.get("account_lib") or "").strip()
    if account_lib and account_lib not in list_account_libs():
        return jsonify(ok=False, msg=f"账号库不存在：{account_lib}"), 400
    threading.Thread(
        target=retry_all_worker, args=(indices, force, auto, account_lib), daemon=True
    ).start()
    return jsonify(ok=True, count=len(indices))


def _collector_media(it: dict):
    folder = _safe_asset_dir(it.get("folder") or "")
    return _find_media(folder) if folder else None


@app.get("/api/collector/items/<cid>/transcript")
def collector_transcript(cid):
    it = _find_collector_item(cid)
    if not it:
        return jsonify(ok=False, msg="记录不存在"), 404
    folder = _safe_asset_dir(it.get("folder") or "")
    srt = (folder / "subtitle.srt") if folder else None
    if not srt or not srt.is_file():
        return jsonify(ok=False, msg="还没有文案"), 404
    return jsonify(
        ok=True,
        id=cid,
        title=it.get("title") or it.get("url") or "文案",
        text=notes.read_srt_text(srt),
        lines=it.get("lines") or 0,
        platform=it.get("platform") or "",
        url=it.get("url") or "",
        duration=it.get("duration") or 0,
        created=it.get("created") or "",
        has_media=bool(_collector_media(it)),
        has_folder=bool(folder and folder.is_dir()),
        source="本地 SenseVoice（coli）",
    )


@app.get("/api/collector/items/<cid>/media")
def collector_media(cid):
    it = _find_collector_item(cid)
    if not it:
        return jsonify(ok=False, msg="记录不存在"), 404
    media = _collector_media(it)
    if not media:
        return jsonify(ok=False, msg="没有可播放的本地文件"), 404
    return send_file(media, conditional=True)


@app.post("/api/collector/items/<cid>/reveal")
def collector_reveal(cid):
    it = _find_collector_item(cid)
    if not it:
        return jsonify(ok=False, msg="记录不存在"), 404
    media = _collector_media(it)
    folder = _safe_asset_dir(it.get("folder") or "")
    target = media or (folder if folder and folder.is_dir() else None)
    if not target:
        return jsonify(ok=False, msg="没有可定位的本地文件"), 404
    try:
        import media_store
        media_store.reveal_in_explorer(target)
    except Exception as exc:
        return jsonify(ok=False, msg=str(exc)[:160]), 400
    return jsonify(ok=True, path=str(target))


@app.post("/api/collector/clear")
def collector_clear():
    if STATE["running"]:
        return jsonify(ok=False, msg="正在采集，完成后再清除"), 409
    ensure_collector_loaded()
    body = request.get_json(force=True, silent=True) or {}
    if body.get("completed"):
        targets = [it for it in STATE["items"] if it.get("stage") in ("done", "noted")]
    else:
        cid = str(body.get("id") or "")
        targets = [it for it in STATE["items"] if it.get("id") == cid]
    if not targets:
        return jsonify(ok=False, msg="没有可清除的记录"), 400
    ids = {it.get("id") for it in targets}
    try:
        for it in targets:
            _delete_asset(it.get("folder") or "")
    except PermissionError:
        return jsonify(ok=False, msg="文件正在播放或被占用，请先关闭后再清除"), 409
    STATE["items"] = [it for it in STATE["items"] if it.get("id") not in ids]
    _save_collector_state()
    broadcast({"type": "reset", "items": STATE["items"]})
    return jsonify(ok=True, count=len(targets))


@app.get("/api/stream")
def stream():
    ensure_collector_loaded()
    def gen():
        q = queue.Queue()
        SUBS.append(q)
        yield "retry: 3000\n\n"
        yield f"data: {json.dumps({'type': 'reset', 'items': STATE['items']}, ensure_ascii=False)}\n\n"
        try:
            while True:
                try:
                    data = q.get(timeout=20)
                    yield f"data: {data}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
        except GeneratorExit:
            pass
        finally:
            if q in SUBS:
                SUBS.remove(q)
    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                             "Connection": "keep-alive"})


# ---------------- 前端页面 ----------------
HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>视频拆解 · 本地控制台</title>
<style>
  :root{--bg:#0f1117;--card:#1a1d27;--line:#2a2f3d;--fg:#e6e8ee;--mut:#8b92a7;--ac:#5b8cff;--ok:#3ecf8e;--err:#ff6b6b;--warn:#ffb454;--pp:#b18cff;}
  *{box-sizing:border-box}
  body{margin:0;font-family:-apple-system,"Microsoft YaHei",Segoe UI,sans-serif;background:var(--bg);color:var(--fg);}
  .wrap{max-width:1100px;margin:0 auto;padding:24px 20px 60px;}
  h1{font-size:22px;margin:0 0 4px;}
  .sub{color:var(--mut);font-size:13px;margin-bottom:18px;}
  .panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin-bottom:16px;}
  textarea{width:100%;min-height:160px;background:#0c0e14;color:var(--fg);border:1px solid var(--line);border-radius:10px;padding:12px;font-size:14px;resize:vertical;font-family:inherit;}
  input[type=text],input[type=password],select{background:#0c0e14;color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:13px;font-family:inherit;}
  .row{display:flex;align-items:center;gap:12px;margin-top:12px;flex-wrap:wrap;}
  button{background:var(--ac);color:#fff;border:0;border-radius:10px;padding:11px 20px;font-size:15px;font-weight:600;cursor:pointer;}
  button.sm{padding:7px 14px;font-size:13px;}
  button:disabled{opacity:.5;cursor:not-allowed;}
  .ghost{background:#272b38;color:var(--fg);}
  label.chk{color:var(--fg);font-size:13px;display:flex;align-items:center;gap:6px;cursor:pointer;}
  summary{cursor:pointer;font-size:14px;color:var(--fg);font-weight:600;user-select:none;}
  details[open] summary{margin-bottom:14px;}
  .grid{display:grid;grid-template-columns:120px 1fr;gap:10px 14px;align-items:center;}
  .grid label{color:var(--mut);font-size:13px;}
  .grid input,.grid select{width:100%;}
  /* 链接区：左输入 + 右账号库 */
  .input-grid{display:grid;grid-template-columns:1fr 240px;gap:14px;align-items:stretch;}
  @media (max-width:820px){.input-grid{grid-template-columns:1fr;}}
  .lib-pane{background:#11141d;border:1px solid var(--line);border-radius:10px;padding:12px;display:flex;flex-direction:column;min-height:160px;}
  .lib-title{font-size:13px;font-weight:600;margin-bottom:4px;}
  .lib-hint{font-size:11px;color:var(--mut);line-height:1.5;margin-bottom:10px;}
  .lib-list{display:flex;flex-direction:column;gap:6px;overflow:auto;max-height:220px;flex:1;}
  .lib-item{display:flex;align-items:center;gap:8px;padding:7px 9px;border-radius:8px;border:1px solid transparent;cursor:pointer;font-size:13px;color:var(--fg);background:#0c0e14;}
  .lib-item:hover{border-color:#3a4156;}
  .lib-item.active{border-color:var(--ac);background:#1a2744;}
  .lib-item input{accent-color:var(--ac);margin:0;}
  .lib-item .lib-name{flex:1;word-break:break-all;}
  .lib-item .lib-tag{font-size:10px;color:var(--mut);white-space:nowrap;}
  .lib-empty{font-size:12px;color:var(--mut);padding:8px 2px;}
  .lib-refresh{margin-top:8px;align-self:flex-start;}
  .cards{display:flex;flex-direction:column;gap:10px;}
  .card{background:#11141d;border:1px solid var(--line);border-radius:10px;padding:12px 14px;}
  .card .top{display:flex;justify-content:space-between;align-items:center;gap:10px;}
  .url{font-size:13px;color:var(--fg);word-break:break-all;flex:1;}
  .badge{font-size:12px;padding:3px 10px;border-radius:20px;white-space:nowrap;}
  .b-queued{background:#2a2f3d;color:var(--mut);}
  .b-downloading{background:#243b6b;color:#9cc0ff;}
  .b-waiting{background:#1f3a4d;color:#7fc8e8;}
  .b-transcribing{background:#5a3d12;color:var(--warn);}
  .b-analyzing{background:#3b2a5e;color:var(--pp);}
  .b-done{background:#13402e;color:var(--ok);}
  .b-noted{background:#0f3d4a;color:#5fd0e6;}
  .b-failed{background:#4a1f24;color:var(--err);}
  .bar{height:6px;background:#0c0e14;border-radius:4px;margin-top:9px;overflow:hidden;}
  .bar > i{display:block;height:100%;width:0;background:linear-gradient(90deg,#5b8cff,#3ecf8e);transition:width .25s;}
  .meta{font-size:12px;color:var(--mut);margin-top:7px;}
  .plat{font-size:11px;padding:1px 7px;border-radius:5px;background:#272b38;color:var(--mut);margin-right:6px;}
  #log{background:#0a0c11;border:1px solid var(--line);border-radius:10px;padding:10px 12px;height:170px;overflow:auto;font-family:Consolas,monospace;font-size:12px;color:#9fb0c9;white-space:pre-wrap;}
  .done-box{background:#13261e;border:1px solid #234a37;border-radius:10px;padding:14px;display:none;margin-bottom:16px;}
  .done-box.show{display:block;}
  .hint{color:var(--mut);font-size:12.5px;line-height:1.7;}
  a{color:#9cc0ff;}
  code{background:#0c0e14;padding:1px 6px;border-radius:5px;color:#9cc0ff;}
  .spin{display:inline-block;width:11px;height:11px;border:2px solid #ffffff44;border-top-color:#fff;border-radius:50%;animation:sp .7s linear infinite;vertical-align:-1px;margin-right:5px;}
  @keyframes sp{to{transform:rotate(360deg)}}
  .st{font-size:12px;}
  .retryBtn{background:#3a2328;color:#ffb0b0;border:1px solid #6b3a42;border-radius:8px;padding:4px 13px;font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap;}
  .retryBtn:hover{background:#552f37;color:#ffd0d0;}
  .retryBtn:disabled{opacity:.5;cursor:not-allowed;}
</style>
</head>
<body>
<div class="wrap collector-shell">
  <header class="collector-header">
    <div class="collector-heading">
      <div class="collector-title-row">
        <span class="collector-emblem" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>
        </span>
        <h1>单条链接采集</h1>
      </div>
      <p class="sub">粘贴整段分享文案或视频链接，自动提取本地口播逐字稿并保存在当前工作区。</p>
    </div>
    <div class="collector-conn-pill" id="conn" role="status" aria-live="polite">
      <span class="conn-dot"></span>
      <span class="conn-text">连接中…</span>
    </div>
  </header>

  <section class="composer-card" aria-label="链接采集输入区">
    <div class="composer-well">
      <textarea id="links" aria-label="视频链接或分享文案" placeholder="粘贴抖音、B站或 YouTube 的分享文案，或一行一条视频链接（支持 Ctrl+Enter 立即采集）"></textarea>
    </div>
    <div class="composer-footer">
      <div class="composer-platforms" aria-label="支持平台">
        <span class="plat-hint">支持</span>
        <span class="plat-chip is-douyin"><svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M11.5 3v9.2a3.3 3.3 0 1 1-2.5-3.2"/><path d="M11.5 3c.9 2.2 2.6 3.5 4.8 3.7"/></svg>抖音</span>
        <span class="plat-chip is-bilibili"><svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5.5" width="14" height="10.5" rx="2.5"/><path d="m7 3 2 2.5M13 3l-2 2.5M7.5 10.2v1.6M12.5 10.2v1.6"/></svg>B站</span>
        <span class="plat-chip is-youtube"><svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="4.8" width="15" height="10.4" rx="3"/><path d="m8.6 7.8 4.2 2.2-4.2 2.2V7.8Z" fill="currentColor" stroke="none"/></svg>YouTube</span>
      </div>
      <div class="composer-actions">
        <span id="linkCount" class="link-count-pill"></span>
        <button id="clearInputBtn" type="button" class="ghost sm hidden" aria-label="清空输入框"><svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><path d="M5.5 5.5 14.5 14.5M14.5 5.5 5.5 14.5"/></svg>清空</button>
        <button id="go" type="button" class="primary"><svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m7 4.5 8.5 5.5L7 15.5V4.5Z" fill="currentColor" stroke="none"/></svg><span>开始采集</span></button>
      </div>
    </div>
  </section>

  <section class="records-section" aria-label="采集记录">
    <div class="records-toolbar">
      <div class="records-title-group">
        <h2 class="records-heading">采集记录</h2>
        <span class="records-total" id="recordsTotal">0</span>
      </div>
      <div class="records-controls">
        <div class="seg-rail" id="filters" role="tablist" aria-label="按状态筛选采集记录">
          <button type="button" role="tab" data-filter="all" aria-selected="true">全部 <span class="seg-count">0</span></button>
          <button type="button" role="tab" data-filter="active" aria-selected="false">进行中 <span class="seg-count">0</span></button>
          <button type="button" role="tab" data-filter="done" aria-selected="false">已完成 <span class="seg-count">0</span></button>
          <button type="button" role="tab" data-filter="failed" aria-selected="false">失败 <span class="seg-count">0</span></button>
        </div>
        <div class="records-search-wrap">
          <svg class="icon svg-ico records-search-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="8.8" cy="8.8" r="5.2"/><path d="m12.8 12.8 4 4"/></svg>
          <input type="search" id="recordSearch" placeholder="搜索标题或链接…" aria-label="搜索采集记录">
        </div>
        <button type="button" class="ghost sm danger-ghost" id="clearDoneBtn"><svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 5.5h13M7.5 5.5V3.8h5v1.7M5.5 5.5l.9 10.7h7.2l.9-10.7M8.4 8.8v4.8M11.6 8.8v4.8"/></svg>清除已完成</button>
      </div>
    </div>
    <div id="cards" class="cards"></div>
  </section>

  <dialog id="copyDialog">
    <div class="dialog-top"><h2 id="copyTitle">文案</h2><button type="button" id="copyClose" aria-label="关闭">×</button></div>
    <article id="copyBody"></article>
  </dialog>
  <dialog id="playDialog">
    <div class="dialog-top"><h2 id="playTitle">播放</h2><button type="button" id="playClose" aria-label="关闭">×</button></div>
    <video id="playVideo" controls playsinline></video>
  </dialog>
</div>

<script>
const $ = id => document.getElementById(id);
const cardsEl = $('cards'), goBtn = $('go'), connEl = $('conn');
let items = [], filter = 'all', searchQuery = '';

const SVG = {
  douyin: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M11.5 3v9.2a3.3 3.3 0 1 1-2.5-3.2"/><path d="M11.5 3c.9 2.2 2.6 3.5 4.8 3.7"/></svg>',
  bilibili: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5.5" width="14" height="10.5" rx="2.5"/><path d="m7 3 2 2.5M13 3l-2 2.5M7.5 10.2v1.6M12.5 10.2v1.6"/></svg>',
  youtube: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="4.8" width="15" height="10.4" rx="3"/><path d="m8.6 7.8 4.2 2.2-4.2 2.2V7.8Z" fill="currentColor" stroke="none"/></svg>',
  link: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="m8 12 4-4m-5 3-1 1a3 3 0 0 0 4 4l2-2m-4-8 2-2a3 3 0 0 1 4 4l-1 1"/></svg>',
  book: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M10 5c-2-1.8-5-1.8-7-.9v11.4c2-.9 5-.9 7 .9 2-1.8 5-1.8 7-.9V4.1c-2-.9-5-.9-7 .9Zm0 0v11.4"/></svg>',
  external: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M11 3.5h5.5V9m0-5.5L8.5 11.5M8.5 4.5H4.5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-4"/></svg>',
  play: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="m7 4.8 8.5 5.2L7 15.2V4.8Z"/></svg>',
  folder: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M3 5.8A1.5 1.5 0 0 1 4.5 4.3h3.6l1.5 1.7h5.9A1.5 1.5 0 0 1 17 7.5v7A1.5 1.5 0 0 1 15.5 16h-11A1.5 1.5 0 0 1 3 14.5V5.8Z"/></svg>',
  trash: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 5.5h13M7.5 5.5V3.8h5v1.7M5.5 5.5l.9 10.7h7.2l.9-10.7M8.4 8.8v4.8M11.6 8.8v4.8"/></svg>',
  refresh: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M16 8a6 6 0 0 0-10-3L3.5 7.5m0-3.8v3.8h3.8M4 12a6 6 0 0 0 10 3l2.5-2.5m0 3.8v-3.8h-3.8"/></svg>',
  clock: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"><circle cx="10" cy="10" r="6.8"/><path d="M10 6.2V10l2.6 1.6"/></svg>',
  timer: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"><circle cx="10" cy="11" r="6"/><path d="M8 2.8h4M10 11l2.2-2.2"/></svg>',
  mic: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"><rect x="7.5" y="3" width="5" height="9" rx="2.5"/><path d="M4.8 9.8a5.2 5.2 0 0 0 10.4 0M10 15v2.5M7.5 17.5h5"/></svg>',
  check: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m4.8 10.2 3.4 3.4 7-7.2"/></svg>',
  alert: '<svg class="icon svg-ico" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><circle cx="10" cy="10" r="7"/><path d="M10 6.4v4.4M10 13.6v.2"/></svg>',
  inbox: '<svg class="icon svg-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M4 13h4l2 3h4l2-3h4"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>',
};

function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function safeUrl(u){return /^https?:\/\//i.test(u||'')?esc(u):'';}
function platName(p){return {douyin:'抖音',bilibili:'B站',youtube:'YouTube'}[p]||p||'链接';}
function platIcon(p){return SVG[p]||SVG.link;}
function splitTitleTags(raw){
  const text=String(raw||'').trim();
  const parts=text.split(/(?=#[^\s#]+)/);
  const head=(parts.shift()||'').trim();
  const tags=parts.map(x=>x.trim()).filter(Boolean).slice(0,8);
  return { head: head || text || '未命名视频', tags };
}
function when(v){
  if(!v) return '';
  const d = typeof v==='number' ? new Date(v*1000) : new Date(v);
  if(Number.isNaN(d.getTime())) return '';
  return d.toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
}
function dur(sec){
  sec=Math.round(Number(sec)||0);
  if(!sec) return '';
  const m=Math.floor(sec/60), s=sec%60;
  return m ? (m+'分'+(s?s+'秒':'')) : (s+'秒');
}
function extractLinks(text){
  const re=/https?:\/\/[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+/;
  const seen=new Set(), out=[];
  for(const line of String(text||'').split(/\n/)){
    const t=line.trim();
    if(!t || t.startsWith('#')) continue;
    const m=t.match(re);
    if(!m) continue;
    const u=m[0].replace(/[，。！？、）)\]】.,]+$/,'');
    if(u && !seen.has(u)){ seen.add(u); out.push(u); }
  }
  return out;
}
function isActive(it){return ['queued','downloading','waiting','transcribing','analyzing'].includes(it.stage);}
function isDone(it){return it.stage==='done'||it.stage==='noted';}
function isFailed(it){return it.stage==='failed'||(it.stage==='done'&&it.error);}
function STATE_running(){return items.some(isActive);}
function updateLinkCount(){
  const raw=$('links').value;
  const n=extractLinks(raw).length;
  const pill=$('linkCount');
  pill.textContent = n ? ('已识别 '+n+' 条链接') : '';
  pill.classList.toggle('is-visible', n>0);
  const clr=$('clearInputBtn');
  if(clr) clr.classList.toggle('hidden', !raw.trim());
}
function badge(stage){
  const map={
    queued:['排队中','b-queued',SVG.clock],
    downloading:['下载中','b-downloading','<span class="spin"></span>'],
    waiting:['待转写','b-waiting',SVG.clock],
    transcribing:['转写中','b-transcribing','<span class="spin"></span>'],
    analyzing:['处理中','b-analyzing','<span class="spin"></span>'],
    done:['已完成','b-done',SVG.check],
    noted:['已完成','b-noted',SVG.check],
    failed:['采集失败','b-failed',SVG.alert],
  };
  const triple=map[stage]||['—','b-queued',''];
  return '<span class="badge '+triple[1]+'">'+triple[2]+'<span>'+triple[0]+'</span></span>';
}
function stageText(it){
  const pct=Math.round(it.pct||0);
  if(it.stage==='failed') return it.error||'采集失败';
  if(it.stage==='downloading') return '下载中 '+pct+'%';
  if(it.stage==='waiting') return '下载完成，排队转写';
  if(it.stage==='transcribing') return '正在转写口播（本地 SenseVoice / coli）';
  if(it.stage==='queued') return '排队等待处理';
  if(it.stage==='analyzing') return '正在整理口播';
  if(it.error) return it.error;
  return '';
}
function renderFilters(){
  const counts={all:items.length,active:items.filter(isActive).length,done:items.filter(isDone).length,failed:items.filter(isFailed).length};
  const labels={all:'全部',active:'进行中',done:'已完成',failed:'失败'};
  const totalEl=$('recordsTotal');
  if(totalEl) totalEl.textContent=String(items.length);
  $('filters').querySelectorAll('[data-filter]').forEach(btn=>{
    const key=btn.dataset.filter;
    const on=key===filter;
    btn.classList.toggle('is-on', on);
    btn.setAttribute('aria-selected', String(on));
    btn.innerHTML=labels[key]+' <span class="seg-count">'+counts[key]+'</span>';
  });
  $('clearDoneBtn').disabled = STATE_running() || counts.done===0;
}
function render(){
  renderFilters();
  const q=searchQuery.trim().toLowerCase();
  const shown=items.filter(it=>{
    const statusOk=filter==='all'||(filter==='active'&&isActive(it))||(filter==='done'&&isDone(it))||(filter==='failed'&&isFailed(it));
    if(!statusOk) return false;
    if(!q) return true;
    return (String(it.title||'')+' '+String(it.url||'')+' '+platName(it.platform)).toLowerCase().includes(q);
  });
  if(!items.length){
    cardsEl.innerHTML='<div class="empty-state"><div class="empty-ico">'+SVG.inbox+'</div><h3>还没有采集记录</h3><p>在上方粘贴抖音、B站或 YouTube 分享文案，点击「开始采集」即可提取口播。</p></div>';
    return;
  }
  if(!shown.length){
    cardsEl.innerHTML='<div class="empty-state is-compact"><h3>没有符合条件的记录</h3><p>试试切换状态筛选，或清空搜索关键词查看全部记录。</p></div>';
    return;
  }
  const busy=STATE_running();
  cardsEl.innerHTML=shown.map(it=>{
    const parsed=splitTitleTags(it.title||it.url||'未命名视频');
    const active=isActive(it);
    const failed=!active && isFailed(it);
    const done=!active && isDone(it);
    const pct=(it.stage==='done'||it.stage==='noted'||it.stage==='waiting')?100:Math.round(it.pct||0);
    const bar=active?'<div class="bar"><i style="width:'+pct+'%"></i></div>':'';
    const dis=busy?' disabled':'';
    const url=safeUrl(it.url);
    const platKey=esc(it.platform||'link');
    const metaChips=[
      when(it.created)?'<span class="meta-fact">'+SVG.clock+'<span>'+esc(when(it.created))+'</span></span>':'',
      dur(it.duration)?'<span class="meta-fact">'+SVG.timer+'<span>'+esc(dur(it.duration))+'</span></span>':'',
      it.lines?'<span class="meta-fact is-accent">'+SVG.mic+'<span>口播 '+it.lines+' 条</span></span>':'',
    ].filter(Boolean).join('');
    const stLine=stageText(it);
    const stHtml=stLine?'<div class="stage-note'+(failed?' is-err':'')+'">'+esc(stLine)+'</div>':'';
    const tagsHtml=parsed.tags.length?'<div class="card-tags">'+parsed.tags.map(t=>'<span class="hash-tag">'+esc(t)+'</span>').join('')+'</div>':'';
    const open=url?'<a class="act-btn" href="'+url+'" target="_blank" rel="noopener noreferrer">'+SVG.external+'<span>原视频</span></a>':'';
    let leftActs='', rightActs='';
    if(failed){
      leftActs='<button type="button" class="act-btn is-retry retryBtn" data-id="'+esc(it.id)+'"'+dis+'>'+SVG.refresh+'<span>重试</span></button>'+open;
      rightActs='<button type="button" class="act-btn is-danger" data-act="clear" data-id="'+esc(it.id)+'"'+dis+'>'+SVG.trash+'<span>清除</span></button>';
    }else if(done){
      const copy=it.has_transcript?'<button type="button" class="act-btn is-primary" data-act="copy" data-id="'+esc(it.id)+'">'+SVG.book+'<span>查看文案</span></button>':'';
      const play=it.has_media?'<button type="button" class="act-btn" data-act="play" data-id="'+esc(it.id)+'" data-title="'+esc(parsed.head)+'">'+SVG.play+'<span>播放</span></button>':'';
      const reveal=(it.folder||it.has_media)?'<button type="button" class="act-btn" data-act="reveal" data-id="'+esc(it.id)+'">'+SVG.folder+'<span>定位文件</span></button>':'';
      leftActs=copy+play+open+reveal;
      rightActs='<button type="button" class="act-btn is-danger" data-act="clear" data-id="'+esc(it.id)+'"'+dis+'>'+SVG.trash+'<span>清除</span></button>';
    }
    const actionRow=(leftActs||rightActs)?'<div class="card-actions"><div class="card-actions-main">'+leftActs+'</div>'+(rightActs?'<div class="card-actions-tail">'+rightActs+'</div>':'')+'</div>':'';
    return '<article class="card'+(active?' is-active':failed?' is-failed':'')+'"><div class="top"><div class="card-main"><div class="card-title-line"><span class="plat plat-'+platKey+'">'+platIcon(it.platform)+'<span>'+esc(platName(it.platform))+'</span></span><h3 class="card-title" title="'+esc(it.title||it.url||'')+'">'+esc(parsed.head)+'</h3></div>'+tagsHtml+(metaChips?'<div class="meta-row">'+metaChips+'</div>':'')+stHtml+bar+'</div>'+badge(it.stage)+'</div>'+actionRow+'</article>';
  }).join('');
}
function setBusy(on){
  goBtn.disabled=on;
  const sp=goBtn.querySelector('span');
  if(sp) sp.textContent=on?'采集中…':'开始采集';
  else goBtn.textContent=on?'采集中…':'开始采集';
}
async function retryItem(id){
  if(STATE_running()){alert('正在采集，请等当前任务完成');return;}
  const idx=items.findIndex(it=>it.id===id);
  if(idx<0) return;
  const r=await fetch('/api/retry',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({idx,force:true,auto:false})});
  const j=await r.json();
  if(!j.ok){alert(j.msg||'重试失败');return;}
  setBusy(true);
}
async function openCopy(id){
  if(typeof window.openCollectorContent==='function'){
    const it=items.find(x=>x.id===id)||{id};
    return window.openCollectorContent(it);
  }
  const dialog=$('copyDialog');
  $('copyTitle').textContent='正在读取文案…';
  $('copyBody').textContent='';
  if(!dialog.open) dialog.showModal();
  const r=await fetch('/api/collector/items/'+encodeURIComponent(id)+'/transcript');
  const j=await r.json().catch(()=>({}));
  if(!r.ok){$('copyTitle').textContent='暂时没有文案';$('copyBody').textContent=j.msg||'读取失败';return;}
  $('copyTitle').textContent=j.title||'文案';
  $('copyBody').textContent=j.text||'';
}
function openPlay(id, title){
  if(typeof window.openCollectorVideo==='function'){
    const it=items.find(x=>x.id===id)||{id, title};
    return window.openCollectorVideo(it);
  }
  const dialog=$('playDialog'), video=$('playVideo');
  $('playTitle').textContent=title||'本地播放';
  video.src='/api/collector/items/'+encodeURIComponent(id)+'/media';
  if(!dialog.open) dialog.showModal();
  video.play().catch(()=>{});
}
function closePlay(){
  const video=$('playVideo');
  video.pause();
  video.removeAttribute('src');
  video.load();
  $('playDialog').close();
}
async function revealItem(id){
  const r=await fetch('/api/collector/items/'+encodeURIComponent(id)+'/reveal',{method:'POST'});
  const j=await r.json().catch(()=>({}));
  if(!r.ok) alert(j.msg||'没有定位到本地文件');
}
async function clearItem(id){
  if(STATE_running()){alert('正在采集，完成后再清除');return;}
  const it=items.find(x=>x.id===id);
  const name=(it&&(it.title||it.url))||'这条采集';
  if(!confirm('清除「'+name+'」？\n\n会从列表移除，并删除这条的本地文案和音视频。')) return;
  const r=await fetch('/api/collector/clear',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
  const j=await r.json().catch(()=>({}));
  if(!j.ok) alert(j.msg||'清除失败');
}
async function clearDone(){
  if(STATE_running()){alert('正在采集，完成后再清除');return;}
  const n=items.filter(isDone).length;
  if(!n) return;
  if(!confirm('清除 '+n+' 条已完成记录？\n\n会从列表移除，并删除对应的本地文案和音视频。')) return;
  const r=await fetch('/api/collector/clear',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({completed:true})});
  const j=await r.json().catch(()=>({}));
  if(!j.ok) alert(j.msg||'清除失败');
}
cardsEl.onclick=async (e)=>{
  const btn=e.target.closest('button');
  if(!btn || btn.disabled) return;
  const id=btn.dataset.id;
  if(btn.classList.contains('retryBtn')) return retryItem(id);
  if(btn.dataset.act==='copy') return openCopy(id);
  if(btn.dataset.act==='play') return openPlay(id, btn.dataset.title||'');
  if(btn.dataset.act==='reveal') return revealItem(id);
  if(btn.dataset.act==='clear') return clearItem(id);
};
$('filters').onclick=(e)=>{
  const btn=e.target.closest('[data-filter]');
  if(!btn) return;
  filter=btn.dataset.filter;
  render();
};
$('recordSearch').addEventListener('input', (e)=>{
  searchQuery=e.target.value||'';
  render();
});
$('clearDoneBtn').onclick=()=>clearDone();
$('clearInputBtn').onclick=()=>{ $('links').value=''; updateLinkCount(); $('links').focus(); };
$('links').addEventListener('input', updateLinkCount);
$('links').addEventListener('keydown', (e)=>{
  if((e.ctrlKey||e.metaKey)&&e.key==='Enter'){ e.preventDefault(); goBtn.click(); }
});
$('copyClose').onclick=()=>$('copyDialog').close();
$('playClose').onclick=()=>closePlay();
$('playDialog').addEventListener('close', ()=>{
  const video=$('playVideo');
  video.pause();
  video.removeAttribute('src');
  video.load();
});
goBtn.onclick=async ()=>{
  const links=$('links').value;
  if(!extractLinks(links).length){alert('请先粘贴带链接的分享文案');return;}
  setBusy(true);
  const r=await fetch('/api/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({links,force:false,auto:false})});
  const j=await r.json().catch(()=>({}));
  if(!j.ok){alert(j.msg||'提交失败');setBusy(false);return;}
  $('links').value='';
  updateLinkCount();
  if(j.skipped) alert('有 '+j.skipped+' 条已在采集记录里，这次只采集新的 '+j.count+' 条');
};
function setConnState(cls, text){
  connEl.className='collector-conn-pill '+cls;
  const t=connEl.querySelector('.conn-text');
  if(t) t.textContent=text; else connEl.textContent=text;
}
const es=new EventSource('/api/stream');
es.onopen=()=>setConnState('is-online','实时连接正常');
es.onerror=()=>setConnState('is-offline','连接断开，重连中…');
es.onmessage=(e)=>{
  let m; try{m=JSON.parse(e.data);}catch{return;}
  if(m.type==='reset'){items=m.items||[];render();setBusy(STATE_running());}
  else if(m.type==='item'){items[m.idx]=m.item;render();}
  else if(m.type==='done'||m.type==='retry_done'||m.type==='retry_all_done'){setBusy(false);render();}
};
async function initConfig(){}
updateLinkCount();
render();
</script>
</body>
</html>"""


import accounts
accounts.register(app, load_config, notes, llm, vca_batch)


@app.get('/ui/collector')
def collector_fragment():
    body = HTML.split('<body>', 1)[1].split('<script>', 1)[0]
    labels = {
        '🎬 视频拆解 · 本地控制台': '单条链接采集',
        '⚙️ 模型设置（配好后可全自动生成笔记，脱离 Cursor）': '分析模型设置',
        '💾 保存设置': '保存设置', '🔌 测试连接': '测试连接',
        '📂 账号库': '归档账号库', '▶ 开始处理': '开始处理',
        '重新跑(force)': '重新下载与转写', '📥 加载失败项': '加载失败项',
        '🔄 全部重试': '全部重试', '📋 复制分析指令': '复制分析指令',
        '📋 复制「分析指令」': '复制分析指令',
        '✋ <b>没配模型 / 想用 Cursor 分析？</b>': '<b>交给其他 AI 分析</b>',
    }
    for old, new in labels.items():
        body = body.replace(old, new)
    return Response(body, mimetype='text/html; charset=utf-8',
                    headers={'Cache-Control': 'no-store'})


@app.get('/ui/collector.js')
def collector_script():
    source = HTML.split('<script>', 1)[1].split('</script>', 1)[0]
    source = source.replace('document.getElementById(id)', 'root.getElementById(id)')
    source = source.replace('alert(', 'window.toast(').replace('!confirm(', '!await window.UI.confirm(')
    source = source.replace("'#3ecf8e'", "'var(--fg)'").replace("'#ff6b6b'", "'var(--fg)'")
    source = source.replace('▶ 开始处理', '开始处理').replace('🔄 重试', '重试')
    return Response('window.mountCollector = function(root) {\n' + source +
                    '\nreturn {refreshConfig: initConfig};\n};',
                    mimetype='text/javascript; charset=utf-8',
                    headers={'Cache-Control': 'no-store'})


ALLOWED_JS_MODULES = frozenset({
    'app.js', 'api.js', 'health.js', 'jobs.js', 'accounts_crud.js', 'reader.js', 'intel.js', 'updater.js',
})


@app.get('/ui/js/<name>')
def ui_js_module(name):
    if name not in ALLOWED_JS_MODULES:
        return '', 404
    return Response((HERE / 'js' / name).read_text(encoding='utf-8'),
                    mimetype='text/javascript; charset=utf-8',
                    headers={'Cache-Control': 'no-store'})


@app.get('/ui/<name>')
def ui_asset(name):
    if name not in ('integration.js', 'collector.css', 'design.css', 'workspace.css', 'design.js', 'motion.js', 'brand.svg'):
        return '', 404
    return Response((HERE / name).read_text(encoding='utf-8'),
                    mimetype='text/javascript' if name.endswith('.js') else 'image/svg+xml' if name.endswith('.svg') else 'text/css',
                    headers={'Cache-Control': 'no-store'})


def open_browser():
    time.sleep(1.0)
    try:
        webbrowser.open(f"http://127.0.0.1:{PORT}/")
    except Exception:
        pass


if __name__ == "__main__":
    print("=" * 56)
    print("  🎬 视频拆解 · 本地控制台（多渠道全自动版）")
    print(f"  打开： http://127.0.0.1:{PORT}/")
    print("  关闭： 在此窗口按 Ctrl+C")
    print("=" * 56)
    vca_batch.ensure_ffmpeg()
    if sys.platform == "darwin":
        print("  视频号助手：macOS 上按需启动（连接与设置 → 检查视频号连接）")
    else:
        print("  视频号助手：正在后台启动（电脑微信需已登录）")
        threading.Thread(target=accounts.ensure_wx_helper, daemon=True).start()
    if hasattr(app, "_vca_start_radar"):
        app._vca_start_radar()
    threading.Thread(target=open_browser, daemon=True).start()
    app.run(host="127.0.0.1", port=PORT, threaded=True, debug=False)
