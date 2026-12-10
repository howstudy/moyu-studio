#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
墨语 · 本地静态服务 + Ollama 反向代理
SPDX-License-Identifier: GPL-3.0

为什么需要它：
  浏览器直接请求 127.0.0.1:11434 会被 CORS 拦截，而且 file:// 打开时更严格。
  本脚本用纯标准库起一个本地服务，把 /api/* 透传给 Ollama，静态页面同源加载。

用法：
  python server.py            # 默认 http://127.0.0.1:8765
  set PORT=9000 && python server.py
  set OLLAMA_HOST=http://192.168.1.10:11434 && python server.py
"""

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import quote, unquote_plus

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8765"))

OLLAMA = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").strip()
if not OLLAMA.startswith(("http://", "https://")):
    OLLAMA = "http://" + OLLAMA
OLLAMA = OLLAMA.rstrip("/")


# ============================================================
# 有声书合成（edge-tts）
#   浏览器不能录制 speechSynthesis 的输出，所以导出音频走本地合成：
#   /api/tts/start  开一个后台任务，逐段合成 mp3 追加写盘
#   /api/tts/progress 前端轮询进度
#   /api/tts/file   合成完下载
#   /api/tts/video  拿这张封面图 + 音频，用 ffmpeg 压成 mp4（画面进度条随音频走）
# ============================================================

TTS_DIR = os.path.join(tempfile.gettempdir(), "moyu-tts")
TTS_JOBS = {}
TTS_LOCK = threading.Lock()

# 视频画幅：竖屏给手机，横屏给电脑
VIDEO_SIZES = {
    "portrait": (1080, 1920),
    "landscape": (1920, 1080),
}
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

TTS_VOICES = [
    {"id": "zh-CN-XiaoxiaoNeural",     "name": "晓晓", "tag": "女 · 温和"},
    {"id": "zh-CN-XiaoyiNeural",       "name": "晓伊", "tag": "女 · 清亮"},
    {"id": "zh-CN-YunxiNeural",        "name": "云希", "tag": "男 · 年轻"},
    {"id": "zh-CN-YunjianNeural",      "name": "云健", "tag": "男 · 浑厚"},
    {"id": "zh-CN-YunyangNeural",      "name": "云扬", "tag": "男 · 播音"},
    {"id": "zh-CN-YunxiaNeural",       "name": "云夏", "tag": "男 · 少年"},
    {"id": "zh-CN-liaoning-XiaobeiNeural", "name": "晓北", "tag": "女 · 东北"},
    {"id": "zh-CN-shaanxi-XiaoniNeural",   "name": "晓妮", "tag": "女 · 陕西"},
    {"id": "zh-HK-HiuMaanNeural",      "name": "曉曼", "tag": "粤语 · 女"},
    {"id": "zh-TW-HsiaoChenNeural",    "name": "曉臻", "tag": "台湾 · 女"},
]


def tts_available():
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


def ffmpeg_exe():
    return shutil.which("ffmpeg")


def video_available():
    """有没有 ffmpeg。没有就只导出 mp3，前端会提示。"""
    return bool(ffmpeg_exe())


def media_duration(path):
    """用 ffprobe 读音频真实时长；读不到返回 0。"""
    exe = shutil.which("ffprobe")
    if not exe:
        return 0.0
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=60, creationflags=NO_WINDOW,
        ).stdout.decode("utf-8", "ignore").strip()
        return float(out)
    except Exception:
        return 0.0


# 朗读前要洗掉的东西：零宽/格式控制符会把整段变成「没有可发音内容」，
# edge-tts 遇到这种段会直接抛 NoAudioReceived，整条任务就废了。
_INVISIBLE = dict.fromkeys(
    [0x00AD, 0x180E, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F,
     0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF], None)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TTS_RETRY = 3


def tts_clean(text):
    """统一换行、去掉不可见字符和控制符，全角/不换行空格压成普通空格。"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.translate(_INVISIBLE)
    text = _CTRL_RE.sub("", text)
    return text.replace("\u00a0", " ").replace("\u3000", " ")


def tts_speakable(seg):
    """这段里有没有能发音的字符（字母/数字/汉字）。

    纯标点、纯符号、纯空白的段在 edge-tts 那边必然 NoAudioReceived，
    「……」「——」这种独立成行的场景分隔符就是典型，直接丢掉不送。
    """
    for ch in seg:
        if unicodedata.category(ch)[0] in ("L", "N"):
            return True
    return False


def tts_split(text, limit=380):
    """按句切分，聚成不超过 limit 字的段；超长单句硬切。纯标点段丢弃。"""
    text = tts_clean(text).strip()
    if not text:
        return []
    raw = re.findall(r"[^。！？!?…\n]*[。！？!?…\n]+|[^。！？!?…\n]+", text)
    parts, cur = [], ""
    for s in raw:
        s = s.strip()
        if not s:
            continue
        while len(s) > limit:
            parts.append(s[:limit])
            s = s[limit:]
        if not s:
            continue
        if cur and len(cur) + len(s) > limit:
            parts.append(cur)
            cur = s
        else:
            cur += s
    if cur:
        parts.append(cur)
    # 纯标点/符号/空白的段送过去必报 NoAudioReceived，直接不要
    return [p for p in parts if tts_speakable(p)]


def tts_safe_name(name, fallback="有声书"):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(name or "")).strip()
    name = re.sub(r"\s+", " ", name)
    return name[:60] or fallback


def tts_sweep(max_age=3600):
    """清掉一小时前的旧文件，避免临时目录越堆越大。"""
    try:
        now = time.time()
        for fn in os.listdir(TTS_DIR):
            p = os.path.join(TTS_DIR, fn)
            if os.path.isfile(p) and now - os.path.getmtime(p) > max_age:
                try:
                    os.remove(p)
                except Exception:
                    pass
    except Exception:
        pass
    with TTS_LOCK:
        for k in [k for k, j in TTS_JOBS.items() if now - j.get("ts", 0) > max_age]:
            TTS_JOBS.pop(k, None)


PAUSE = "，、。：；！？…,.:;!?"


def expand_sentences(sentences):
    """把整句时间轴铺成逐字：普通字权重 1，标点算 0.35，句读之间才不会闪得太快。"""
    out = []
    for (t, d, txt) in sentences:
        chars = list(txt)
        if not chars:
            continue
        weights = [0.35 if c in PAUSE else 1.0 for c in chars]
        total = sum(weights) or 1.0
        cur = t
        for ch, wt in zip(chars, weights):
            seg = d * wt / total
            if ch.strip():
                out.append((cur, max(0.05, seg), ch))
            cur += seg
    return out


async def _tts_one(seg, voice, rate):
    """合成一段，返回 (音频字节, 逐词, 逐句)。整段没音频就抛错，交给上层重试。"""
    import edge_tts

    buf = bytearray()
    words, sentences = [], []
    comm = edge_tts.Communicate(seg, voice, rate=rate)
    async for chunk in comm.stream():
        t = chunk.get("type")
        if t == "audio":
            buf += chunk["data"]
        elif t == "WordBoundary":
            txt = chunk.get("text") or ""
            if txt.strip():
                words.append((chunk.get("offset", 0) / 1e7,
                              max(0.05, chunk.get("duration", 0) / 1e7), txt))
        elif t == "SentenceBoundary":
            txt = chunk.get("text") or ""
            if txt.strip():
                sentences.append((chunk.get("offset", 0) / 1e7,
                                  max(0.05, chunk.get("duration", 0) / 1e7), txt))
    if not buf:
        raise RuntimeError("这一段没有返回音频")
    return bytes(buf), words, sentences


async def _tts_render(job, parts, voice, rate):
    import asyncio

    words = []          # (绝对开始秒, 持续秒, 文本)，拼视频字幕用
    sentences = []      # 这个版本的 edge-tts 只给整句，留作逐字铺开的底
    skipped = []
    with open(job["path"], "wb") as f:
        done = 0
        total = job["total"]
        base = 0.0      # 这一段在整条音轨里的起点：按已写字节折算，48kbps ≈ 6000 B/s
        for seg in parts:
            if job.get("cancel"):
                raise RuntimeError("已取消")
            audio = None
            last = ""
            # 微软那边偶尔会抽风返回空音频，重试几次；实在不行跳过这一段，
            # 不让一句「……」把整本有声书拖死
            for attempt in range(TTS_RETRY):
                try:
                    audio, w, s = await _tts_one(seg, voice, rate)
                    break
                except Exception as e:
                    if job.get("cancel"):
                        raise RuntimeError("已取消")
                    last = str(e) or type(e).__name__
                    audio = None
                    if attempt < TTS_RETRY - 1:
                        await asyncio.sleep(0.6 * (attempt + 1))
            done += len(seg)
            job["done"] = done
            job["pct"] = min(99, int(done * 100 / total)) if total else 0
            if audio is None:
                skipped.append(seg)
                continue
            f.write(audio)
            job["bytes"] = job.get("bytes", 0) + len(audio)
            words.extend((base + t, d, txt) for (t, d, txt) in w)
            sentences.extend((base + t, d, txt) for (t, d, txt) in s)
            base = job.get("bytes", 0) / 6000.0
        # 有逐字就用逐字，没有就把整句拆成逐字
        job["words"] = words or expand_sentences(sentences)
        job["skipped"] = len(skipped)
        job["skipped_text"] = "".join(skipped)[:60]


def tts_worker(job_id):
    import asyncio

    job = TTS_JOBS.get(job_id)
    if not job:
        return
    try:
        asyncio.run(_tts_render(job, job["parts"], job["voice"], job["rate"]))
        if job.get("cancel"):
            job.update(state="error", msg="已取消")
        elif job.get("bytes", 0) <= 0:
            job.update(state="error", msg="没有生成音频，检查网络后重试")
        else:
            job.update(state="done", pct=100,
                       duration=round(job["bytes"] / 6000.0, 1))
    except Exception as e:
        msg = str(e) or "合成失败"
        if ("Cannot connect" in msg or "ClientConnector" in msg
                or "getaddrinfo" in msg or "Timeout" in msg):
            msg = "连不上微软语音服务，检查网络后重试"
        elif "403" in msg or "401" in msg:
            msg = "微软语音服务拒绝了请求，稍后再试；也可以换个音色"
        elif "No audio was received" in msg or "NoAudioReceived" in msg:
            msg = "微软语音服务没返回音频，稍后重试；或把这段里的纯符号删掉"
        job.update(state="error", msg=msg[:200])
    finally:
        job.pop("parts", None)


ASS_FONT = "Source Han Serif SC"
ASS_END = "。！？…；!?;"
ASS_NO_HEAD = "，、。：；！？,.:;!?）】》」』”’"


def ass_time(t):
    t = max(0.0, float(t))
    hh = int(t // 3600)
    mm = int((t % 3600) // 60)
    ss = t % 60
    return "%d:%02d:%05.2f" % (hh, mm, ss)


def build_ass(words, w, h, path):
    """把逐字时间轴切成字幕行，用 \\kf 做逐字填充。

    words: [(start, dur, text)]，text 可能是词也可能是单字。
    返回写了多少行，0 表示没字幕。
    """
    flat = []
    for (t, d, txt) in words:
        chars = list(txt)
        if not chars:
            continue
        step = d / len(chars)
        for i, ch in enumerate(chars):
            if ch.strip():
                flat.append((t + i * step, step, ch))
    if not flat:
        return 0

    per = 17 if w <= h else 26          # 每行最多几个字
    font = 50 if w <= h else 56
    margin_v = 470 if w <= h else 190
    margin_x = 90 if w <= h else 160

    # 先按标点切成子句，再往行里装：一句话能放下就整句一行，标点不会甩到下一行
    units, buf = [], []
    for item in flat:
        buf.append(item)
        if item[2] in ASS_END or item[2] in "，、：,:":
            units.append(buf); buf = []
    if buf:
        units.append(buf)

    rows, cur = [], []
    for u in units:
        if cur and len(cur) + len(u) > per:
            rows.append(cur); cur = []
        if len(u) > per + 2:
            if cur:
                rows.append(cur); cur = []
            chunk = []
            for item in u:
                chunk.append(item)
                if len(chunk) >= per:
                    rows.append(chunk); chunk = []
            if chunk:
                cur = chunk
            continue
        cur.extend(u)
        if cur[-1][2] in ASS_END:
            rows.append(cur); cur = []
    if cur:
        rows.append(cur)

    ev = []
    for i, row in enumerate(rows):
        st = row[0][0]
        en = row[-1][0] + row[-1][1]
        nxt = rows[i + 1][0][0] if i + 1 < len(rows) else None
        if nxt is not None and nxt - en < 0.8:
            en = nxt                       # 间隙很短就让字幕连着，别闪
        else:
            en = min(en + 0.6, nxt if nxt is not None else en + 0.6)
        body = []
        for (t, d, ch) in row:
            ch = ch.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
            body.append("{\\kf%d}%s" % (max(1, int(round(d * 100))), ch))
        ev.append("Dialogue: 0,%s,%s,Main,,0,0,0,,%s" % (ass_time(st), ass_time(en), "".join(body)))

    head = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "PlayResX: %d\n"
        "PlayResY: %d\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour,"
        " BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle,"
        " BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Main,%s,%d,&H0020262B,&H00C0B7A6,&H00F6F1E7,&H00000000,0,0,0,0,100,100,2,0,"
        "1,0,0,2,%d,%d,%d,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ) % (w, h, ASS_FONT, font, margin_x, margin_x, margin_v)

    with open(path, "w", encoding="utf-8") as f:
        f.write(head + "\n".join(ev) + "\n")
    return len(ev)


def ff_filter_path(p):
    """ffmpeg 滤镜里的 Windows 路径：正斜杠，冒号转义。"""
    p = os.path.abspath(p).replace("\\", "/")
    return p.replace(":", "\\:")


def tts_video_worker(job_id):
    """把封面图 + 合成好的 mp3 压成 mp4。

    画面：封面图铺满，底部一条赤陶色进度条，随音频时间从左往右长；开头 1.2 秒从纸色淡入。
    """
    job = TTS_JOBS.get(job_id)
    if not job:
        return
    try:
        exe = ffmpeg_exe()
        if not exe:
            raise RuntimeError("没找到 ffmpeg，装好后重启写作台再试")
        src = job.get("path")
        if not src or not os.path.isfile(src):
            raise RuntimeError("音频临时文件没了，重新合成一次")
        cover = job.get("vcover")
        if not cover or not os.path.isfile(cover):
            raise RuntimeError("封面图没收到，重试一次")

        dur = media_duration(src) or float(job.get("duration") or 0)
        if dur <= 0:
            raise RuntimeError("读不出音频时长，检查 ffprobe 是否可用")

        w, h = VIDEO_SIZES.get(job.get("vsize") or "portrait", VIDEO_SIZES["portrait"])
        bar_w = w - 192          # 进度条左右各留 96
        bar_y = h - 102
        job["vdur"] = round(dur, 2)

        # 逐字字幕：拿合成时记下的 WordBoundary 时间轴烧进画面
        ass_path = os.path.join(TTS_DIR, job["id"] + ".ass")
        sub_lines = 0
        try:
            sub_lines = build_ass(job.get("words") or [], w, h, ass_path)
        except Exception:
            sub_lines = 0
        job["subs"] = sub_lines

        graph = (
            "[0:v]scale={w}:{h},format=yuv420p[bg];"
            "[bg]crop={bw}:{h}:96:0[cc];"
            "[cc][2:v]overlay=x='-{bw}+{bw}*t/{dur:.3f}':y={by}:shortest=1[ov];"
            "[ov]pad={w}:{h}:96:0:color=0xF6F1E7[pad];"
        ).format(w=w, h=h, bw=bar_w, by=bar_y, dur=dur)
        if sub_lines:
            graph += "[pad]ass=filename='%s'[txt];" % ff_filter_path(ass_path)
            graph += "[txt]fade=t=in:st=0:d=1.2:color=0xF6F1E7[p]"
        else:
            graph += "[pad]fade=t=in:st=0:d=1.2:color=0xF6F1E7[p]"

        cmd = [
            exe, "-y", "-hide_banner", "-loglevel", "error",
            "-loop", "1", "-framerate", "15", "-i", cover,
            "-i", src,
            "-f", "lavfi", "-i", "color=c=0xC0714F:s=%dx6:r=15" % bar_w,
            "-filter_complex", graph,
            "-map", "[p]", "-map", "1:a",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-r", "15", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
            "-t", "%.3f" % dur,
            "-movflags", "+faststart",
            job["vpath"],
        ]
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=3600, creationflags=NO_WINDOW,
        )
        if proc.returncode != 0 or not os.path.isfile(job["vpath"]):
            tail = proc.stderr.decode("utf-8", "ignore").strip().splitlines()
            raise RuntimeError("视频合成失败：" + (tail[-1][:180] if tail else
                                                   "ffmpeg 退出码 %d" % proc.returncode))
        job["vstate"] = "done"
        job["vbytes"] = os.path.getsize(job["vpath"])
    except Exception as e:
        job["vstate"] = "error"
        job["vmsg"] = (str(e) or "视频合成失败")[:200]
    finally:
        job.pop("vcover_pending", None)


# ============================================================
# 书稿快照（防丢稿）
#   浏览器 localStorage 只有约 5MB，写满后 setItem 直接抛异常，
#   而它又是唯一的存储。这里把整库 JSON 另存到 .snapshots/：
#   /api/snap/save   POST {state, kind, note}  写一份
#   /api/snap/list   GET                       列出（含大小与时间）
#   /api/snap/get    GET?id=                   读内容，前端写回 localStorage
#   /api/snap/file   GET?id=                   下载成文件
#   /api/snap/reveal POST                      在资源管理器里打开目录
# ============================================================

SNAP_DIR = os.environ.get("MOYU_SNAP_DIR") or os.path.join(ROOT, ".snapshots")
SNAP_LOCK = threading.Lock()
SNAP_MAX_BYTES = 32 * 1024 * 1024      # 单个快照上限，防误传超大内容
SNAP_KINDS = ("auto", "manual", "emergency")
SNAP_KEEP = {"auto": 40, "manual": 60, "emergency": 12}
SNAP_RE = re.compile(
    r"^snap-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})(\d{3})-(auto|manual|emergency)\.json$")


def snap_name(kind, ts_ms):
    t = time.localtime(ts_ms / 1000.0)
    return "snap-%04d%02d%02d-%02d%02d%02d%03d-%s.json" % (
        t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec,
        int(ts_ms % 1000), kind)


def snap_parse(name):
    """文件名 → {id, ts(毫秒), kind}；不认识的名字返回 None"""
    m = SNAP_RE.match(name or "")
    if not m:
        return None
    y, mo, d, h, mi, s, ms, kind = m.groups()
    try:
        sec = int(time.mktime((int(y), int(mo), int(d), int(h), int(mi), int(s), 0, 0, -1)))
    except (ValueError, OverflowError):
        return None
    return {"id": name, "ts": sec * 1000 + int(ms), "kind": kind}


def snap_peek(path):
    """只读开头一小段，取出 books / chars / note 给列表显示（避免整个文件读进内存）"""
    try:
        with open(path, "rb") as f:
            head = f.read(1024).decode("utf-8", "ignore")
    except OSError:
        return {}
    out = {}
    m = re.search(r'"books"\s*:\s*(\d+)', head)
    if m:
        out["books"] = int(m.group(1))
    m = re.search(r'"chars"\s*:\s*(\d+)', head)
    if m:
        out["chars"] = int(m.group(1))
    m = re.search(r'"note"\s*:\s*"([^"\\]{0,80})', head)
    if m and m.group(1):
        out["note"] = m.group(1)
    return out


def snap_list():
    try:
        names = os.listdir(SNAP_DIR)
    except OSError:
        return []
    out = []
    for name in names:
        info = snap_parse(name)
        if not info:
            continue
        path = os.path.join(SNAP_DIR, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        info["bytes"] = st.st_size
        info.update(snap_peek(path))
        out.append(info)
    out.sort(key=lambda x: x["ts"], reverse=True)
    return out


def snap_prune():
    """每类只留最近 N 份，目录不会无限长大"""
    groups = {}
    for it in snap_list():
        groups.setdefault(it["kind"], []).append(it)
    for kind, items in groups.items():
        for it in items[SNAP_KEEP.get(kind, 20):]:
            try:
                os.remove(os.path.join(SNAP_DIR, it["id"]))
            except OSError:
                pass


def snap_write(state, kind, note=""):
    """state 是前端那份整库对象：{books, bookId, model, ...}"""
    if kind not in SNAP_KINDS:
        kind = "manual"
    if not isinstance(state, dict) or not isinstance(state.get("books"), list):
        raise ValueError("这不是一份书稿数据")
    text = json.dumps(state, ensure_ascii=False)
    if not text.strip() or len(text.encode("utf-8")) > SNAP_MAX_BYTES:
        raise ValueError("快照为空或超过 %d MB" % (SNAP_MAX_BYTES // 1048576))
    book_n = len(state["books"])
    chars = 0
    for b in state["books"]:
        for d in (b.get("docs") or []):
            chars += len(str(d.get("body") or ""))
    ts_ms = int(time.time() * 1000)
    name = snap_name(kind, ts_ms)
    os.makedirs(SNAP_DIR, exist_ok=True)
    path = os.path.join(SNAP_DIR, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"v": 1, "ts": ts_ms, "kind": kind,
                   "note": str(note or "")[:80],
                   "books": book_n, "chars": chars, "state": state}, f,
                  ensure_ascii=False)
    os.replace(tmp, path)
    snap_prune()
    return {"id": name, "ts": ts_ms, "kind": kind,
            "bytes": os.path.getsize(path), "books": book_n, "chars": chars}


def snap_reveal():
    os.makedirs(SNAP_DIR, exist_ok=True)
    try:
        if os.name == "nt":
            os.startfile(SNAP_DIR)                      # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", SNAP_DIR])
        else:
            subprocess.Popen(["xdg-open", SNAP_DIR])
        return True
    except Exception:
        return False


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.0"          # 关闭 keep-alive，流式响应靠连接关闭定界
    server_version = "MoyuChat/1.0"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    # ---------- 日志：只保留一行简洁信息 ----------
    def log_message(self, fmt, *args):
        if self.path.startswith("/api/"):
            return
        try:
            sys.stdout.write("  - %s\n" % (fmt % args))
            sys.stdout.flush()
        except Exception:
            pass

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    # ---------- GET ----------
    def do_GET(self):
        if self.path.startswith("/api/snap/"):
            self._snap_get()
            return
        if self.path.startswith("/api/tts/"):
            self._tts_get()
            return
        if self.path.startswith("/api/"):
            self._proxy_get()
            return
        # 快照目录不给浏览器直接访问，只能走 /api/snap/* 或本地文件夹
        if ".snapshots" in unquote_plus(self.path).lower():
            self.send_error(404, "Not Found")
            return
        if self.path in ("/", ""):
            self.path = "/index.html"
        super().do_GET()

    # ---------- POST ----------
    def do_POST(self):
        if self.path.startswith("/api/snap/"):
            self._snap_post()
            return
        if self.path.startswith("/api/tts/"):
            self._tts_post()
            return
        if not self.path.startswith("/api/"):
            self.send_error(404, "Not Found")
            return
        self._proxy_post()

    # ---------- 快照 ----------
    def _snap_get(self):
        route, q = self._q(self.path)

        if route == "/api/snap/list":
            self._json_ok({"ok": True, "dir": SNAP_DIR, "keep": SNAP_KEEP,
                           "items": snap_list()})
            return

        if route in ("/api/snap/get", "/api/snap/file"):
            info = snap_parse(q.get("id", ""))
            if not info:
                self._json_error(400, "快照名不对")
                return
            path = os.path.join(SNAP_DIR, info["id"])
            if not os.path.isfile(path):
                self._json_error(404, "快照不存在，可能已被自动清理")
                return
            try:
                with open(path, "rb") as f:
                    blob = f.read()
            except OSError as e:
                self._json_error(500, "读快照失败：%s" % e)
                return

            if route == "/api/snap/file":
                label = time.strftime("%Y%m%d-%H%M%S", time.localtime(info["ts"] / 1000.0))
                name = "墨语快照-%s.json" % label
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(blob)))
                self.send_header("Content-Disposition",
                                 "attachment; filename=\"snapshot.json\"; filename*=UTF-8''%s"
                                 % quote(name, safe=""))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(blob)
                return

            # get：只回 state，前端直接写回 localStorage
            try:
                obj = json.loads(blob.decode("utf-8"))
                state = obj.get("state") if isinstance(obj, dict) else None
            except Exception:
                state = None
            if not isinstance(state, dict) or not isinstance(state.get("books"), list):
                self._json_error(500, "快照内容已损坏，换一份试试")
                return
            self._json_ok({"ok": True, "ts": info["ts"], "kind": info["kind"],
                           "bytes": len(blob), "state": state})
            return

        self._json_error(404, "未知的快照接口")

    def _snap_post(self):
        route, _q = self._q(self.path)

        if route == "/api/snap/reveal":
            ok = snap_reveal()
            self._json_ok({"ok": ok, "dir": SNAP_DIR,
                           "msg": "" if ok else "打不开文件夹，路径：%s" % SNAP_DIR})
            return

        if route != "/api/snap/save":
            self._json_error(404, "未知的快照接口")
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json_error(400, "Content-Length 不合法")
            return
        if length <= 0:
            self._json_error(400, "请求体是空的")
            return
        if length > SNAP_MAX_BYTES * 3:
            self._json_error(413, "快照太大（> %d MB）" % (SNAP_MAX_BYTES * 3 // 1048576))
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as e:
            self._json_error(400, "请求体不是合法 JSON：%s" % e)
            return

        try:
            with SNAP_LOCK:
                item = snap_write(payload.get("state"),
                                  payload.get("kind") or "manual",
                                  payload.get("note") or "")
        except ValueError as e:
            self._json_error(400, str(e))
            return
        except Exception as e:
            self._json_error(500, "写入快照失败：%s" % e)
            return
        self._json_ok({"ok": True, "item": item})

    # ---------- 有声书 ----------
    def _q(self, path):
        i = path.find("?")
        if i < 0:
            return path, {}
        out = {}
        for kv in path[i + 1:].split("&"):
            if not kv:
                continue
            k, _, v = kv.partition("=")
            out[k] = unquote_plus(v)
        return path[:i], out

    def _tts_get(self):
        route, q = self._q(self.path)
        if route == "/api/tts/status":
            self._json_ok({
                "ok": tts_available(),
                "engine": "edge-tts",
                "voices": TTS_VOICES,
                "video": video_available(),
                "videoHint": "" if video_available() else "没找到 ffmpeg，装好并加进 PATH 才能导出视频",
                "sizes": [{"id": k, "w": v[0], "h": v[1]} for k, v in VIDEO_SIZES.items()],
                "hint": "" if tts_available() else "需要安装 edge-tts：pip install edge-tts",
            })
            return

        if route == "/api/tts/progress":
            job = TTS_JOBS.get(q.get("id", ""))
            if not job:
                self._json_error(404, "任务不存在或已过期")
                return
            self._json_ok({
                "state": job.get("state", "running"),
                "pct": job.get("pct", 0),
                "done": job.get("done", 0),
                "total": job.get("total", 0),
                "bytes": job.get("bytes", 0),
                "duration": job.get("duration", 0),
                "msg": job.get("msg", ""),
                "skipped": job.get("skipped", 0),
                "skipped_text": job.get("skipped_text", ""),
                "vstate": job.get("vstate", ""),
                "vmsg": job.get("vmsg", ""),
                "vbytes": job.get("vbytes", 0),
                "vdur": job.get("vdur", 0),
            })
            return

        if route == "/api/tts/file":
            job = TTS_JOBS.get(q.get("id", ""))
            if not job:
                self._json_error(404, "任务不存在或已过期")
                return
            want = "mp4" if q.get("fmt") == "mp4" else "mp3"
            if want == "mp4":
                if job.get("vstate") != "done":
                    self._json_error(404, "视频还没合成好")
                    return
                path, mime, ext, ascii_name = job["vpath"], "video/mp4", ".mp4", "audiobook.mp4"
            else:
                if job.get("state") != "done":
                    self._json_error(404, "音频还没生成好")
                    return
                path, mime, ext, ascii_name = job["path"], "audio/mpeg", ".mp3", "audiobook.mp3"
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except Exception as e:
                self._json_error(410, "临时文件已被清理：%s" % e)
                return
            name = tts_safe_name(q.get("title") or job.get("title")) + ext
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition",
                             "attachment; filename=\"%s\"; filename*=UTF-8''%s"
                             % (ascii_name, quote(name, safe="")))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        self._json_error(404, "未知接口")

    def _tts_post(self):
        route, _ = self._q(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception as e:
            self._json_error(400, "请求体不是合法 JSON：%s" % e)
            return

        if route == "/api/tts/cancel":
            job = TTS_JOBS.get(payload.get("id", ""))
            if job:
                job["cancel"] = True
            self._json_ok({"ok": True})
            return

        if route == "/api/tts/video":
            job = TTS_JOBS.get(payload.get("id", ""))
            if not job:
                self._json_error(404, "任务不存在或已过期，重新合成一次")
                return
            if job.get("state") != "done":
                self._json_error(409, "音频还在合成，等它好了再做视频")
                return
            if not video_available():
                self._json_error(503, "没找到 ffmpeg，装好并加进 PATH 后重启写作台")
                return
            if job.get("vstate") == "running":
                self._json_ok({"ok": True, "running": True})
                return

            raw = str(payload.get("image") or "")
            if not raw.startswith("data:image/png;base64,"):
                self._json_error(400, "封面图格式不对")
                return
            b64 = raw.split(",", 1)[1]
            if len(b64) > 16000000:
                self._json_error(413, "封面图太大（超过 12MB）")
                return
            try:
                png = base64.b64decode(b64)
            except Exception as e:
                self._json_error(400, "封面图解不开：%s" % e)
                return
            try:
                os.makedirs(TTS_DIR, exist_ok=True)
                cover = os.path.join(TTS_DIR, job["id"] + "-cover.png")
                with open(cover, "wb") as f:
                    f.write(png)
            except Exception as e:
                self._json_error(500, "封面图存不下：%s" % e)
                return

            size = str(payload.get("size") or "portrait")
            if size not in VIDEO_SIZES:
                size = "portrait"
            job.update(
                vstate="running", vmsg="", vbytes=0,
                vcover=cover, vsize=size,
                vpath=os.path.join(TTS_DIR, job["id"] + ".mp4"),
            )
            threading.Thread(target=tts_video_worker, args=(job["id"],), daemon=True).start()
            self._json_ok({"ok": True, "size": size,
                           "w": VIDEO_SIZES[size][0], "h": VIDEO_SIZES[size][1]})
            return

        if route != "/api/tts/start":
            self._json_error(404, "未知接口")
            return

        if not tts_available():
            self._json_error(503, "没有安装 edge-tts。在命令行执行：pip install edge-tts")
            return

        text = str(payload.get("text") or "")
        if not text.strip():
            self._json_error(400, "没有可合成的文字")
            return
        if len(text) > 300000:
            self._json_error(400, "文字太长（超过 30 万字），请分篇导出")
            return

        voice = str(payload.get("voice") or "zh-CN-XiaoxiaoNeural")
        if not any(v["id"] == voice for v in TTS_VOICES):
            voice = "zh-CN-XiaoxiaoNeural"

        # -30% ~ +50% → edge-tts 要 "+10%" 这样的写法
        try:
            pct = int(round(float(payload.get("rate", 0))))
        except Exception:
            pct = 0
        pct = max(-40, min(60, pct))
        rate = "%+d%%" % pct

        parts = tts_split(text)
        if not parts:
            self._json_error(400, "没有可朗读的文字（正文里只有标点或符号）")
            return

        tts_sweep()
        try:
            os.makedirs(TTS_DIR, exist_ok=True)
        except Exception as e:
            self._json_error(500, "建不了临时目录：%s" % e)
            return

        jid = uuid.uuid4().hex[:16]
        title = tts_safe_name(payload.get("title"))
        job = {
            "id": jid,
            "state": "running",
            "pct": 0,
            "done": 0,
            "total": sum(len(p) for p in parts) or 1,
            "bytes": 0,
            "duration": 0,
            "msg": "",
            "title": title,
            "voice": voice,
            "rate": rate,
            "parts": parts,
            "path": os.path.join(TTS_DIR, jid + ".mp3"),
            "ts": time.time(),
        }
        TTS_JOBS[jid] = job
        threading.Thread(target=tts_worker, args=(jid,), daemon=True).start()
        self._json_ok({"id": jid, "total": job["total"], "chunks": len(parts)})

    def _json_ok(self, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except Exception:
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.end_headers()

    # ---------- 代理实现 ----------
    def _proxy_get(self):
        url = OLLAMA + self.path
        try:
            with urlrequest.urlopen(url, timeout=60) as resp:
                data = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
        except urlerror.HTTPError as e:
            self._json_error(e.code, e.read().decode("utf-8", "ignore"))
        except Exception as e:
            self._json_error(502, "无法连接 Ollama（%s）：%s" % (OLLAMA, e))

    def _proxy_post(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            payload = json.loads(body.decode("utf-8"))
        except Exception as e:
            self._json_error(400, "请求体不是合法 JSON：%s" % e)
            return

        # 按原路径转发（/api/chat、/api/show、/api/pull…），别一律塞给 chat
        target = OLLAMA + self.path

        # 只有对话接口才补默认 think：模型带 thinking 能力时前端会显式传，
        # 没传就默认关闭，避免模型输出冗长推理。
        if self.path.rstrip("/").endswith("/api/chat"):
            payload.setdefault("think", False)

        req = urlrequest.Request(
            target,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            resp = urlrequest.urlopen(req, timeout=None)
        except urlerror.HTTPError as e:
            detail = e.read().decode("utf-8", "ignore")
            self._json_error(e.code, detail)
            return
        except Exception as e:
            self._json_error(502, "无法连接 Ollama（%s）：%s\n请先执行 ollama serve" % (OLLAMA, e))
            return

        # 非对话接口（/api/show 等）：整体返回普通 JSON
        if not self.path.rstrip("/").endswith("/api/chat"):
            try:
                data = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            return

        # 逐块透传 NDJSON，保证打字机效果
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            while True:
                chunk = resp.read(1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass          # 用户点了「停止生成」
        except Exception:
            pass
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def _json_error(self, code, message):
        data = json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception:
            pass


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def main():
    port = PORT
    while not port_free(port) and port < PORT + 20:
        port += 1

    url = "http://127.0.0.1:%d" % port
    line = "  " + "-" * 52
    print("\n".join([
        "",
        "  Novel Studio  -  local writing desk",
        line,
        "  Page   : %s" % url,
        "  Ollama : %s" % OLLAMA,
        "  Mode   : think=false by default (toggle it in the side panel)",
        "  Stop   : close this window or press Ctrl+C",
        line,
        "",
    ]), flush=True)

    if not os.environ.get("MOYU_NO_OPEN"):
        threading.Timer(0.9, lambda: webbrowser.open(url)).start()

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  Server stopped.", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
