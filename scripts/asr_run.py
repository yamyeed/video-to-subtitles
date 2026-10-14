#!/usr/bin/env python3
"""mlx-whisper 转写器（自愈 ffmpeg 断链）。

要点（踩过的坑）：
 1. mlx_whisper 内部用 subprocess 调 ffmpeg 解音频 —— 所以 ffmpeg 断链时
    报的是 "Failed to load audio: dyld: Library not loaded: libx265.216.dylib"。
    shim 必须写进 os.environ，子进程才继承得到。
 2. mlx_whisper 0.4.3 的 transcribe() 不认 srt/txt/vtt/output_dir 参数
    （会被塞进 DecodingOptions 报 TypeError）→ 只取 segments 自己写文件。
 3. 用 clip_timestamps 可以只转一段，用于先跑样本验证。

用法：
  asr_run.py <audio> <slug> [--lang zh] [--clip 0,240] [--prompt "…"]
"""
import argparse
import json
import os
import sys
import time

SHIM = os.environ.get(
    "FFMPEG_LIBSHIM",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".ffmpeg-libshim"),
)
if os.path.isdir(SHIM):
    os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = SHIM + (
        ":" + os.environ["DYLD_FALLBACK_LIBRARY_PATH"]
        if os.environ.get("DYLD_FALLBACK_LIBRARY_PATH") else ""
    )
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

import mlx_whisper  # noqa: E402


def ts(sec: float, sep: str = ",") -> str:
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms == 1000:
        s, ms = s + 1, 0
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("slug")
    ap.add_argument("--lang", default=None, help="不传则自动检测")
    ap.add_argument("--clip", default=None, help="如 0,240 只转前 4 分钟")
    ap.add_argument("--prompt", default=None, help="initial_prompt，用于引导标点/词形")
    ap.add_argument("--model", default="mlx-community/whisper-medium")
    ap.add_argument("--outdir", default=".")
    ap.add_argument("--no-condition", action="store_true",
                    help="关闭 condition_on_previous_text（抑制跨段幻觉重复循环）")
    ap.add_argument("--hallu-sil", type=float, default=None,
                    help="hallucination_silence_threshold，跳过长静音段")
    a = ap.parse_args()

    kw = {"path_or_hf_repo": a.model, "verbose": False}
    if a.lang:
        kw["language"] = a.lang
    if a.clip:
        kw["clip_timestamps"] = a.clip
    if a.prompt:
        kw["initial_prompt"] = a.prompt
    if a.no_condition:
        kw["condition_on_previous_text"] = False
    if a.hallu_sil is not None:
        kw["hallucination_silence_threshold"] = a.hallu_sil

    print(f"[asr] 开始转写 {a.audio}  lang={a.lang or 'auto'}  clip={a.clip or 'full'}", flush=True)
    t0 = time.time()
    r = mlx_whisper.transcribe(a.audio, **kw)
    dt = time.time() - t0
    segs = r["segments"]
    print(f"[asr] 完成：{len(segs)} 段，用时 {dt/60:.1f} 分钟，"
          f"检测语种={r.get('language')}", flush=True)

    os.makedirs(a.outdir, exist_ok=True)
    p = os.path.join(a.outdir, a.slug)

    with open(p + ".srt", "w", encoding="utf-8") as f:
        for i, s in enumerate(segs, 1):
            f.write(f"{i}\n{ts(s['start'])} --> {ts(s['end'])}\n{s['text'].strip()}\n\n")

    with open(p + ".vtt", "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        for i, s in enumerate(segs, 1):
            f.write(f"{i}\n{ts(s['start'], '.')} --> {ts(s['end'], '.')}\n{s['text'].strip()}\n\n")

    with open(p + ".txt", "w", encoding="utf-8") as f:
        for s in segs:
            f.write(f"[{ts(s['start'])[:8]}] {s['text'].strip()}\n")

    with open(p + ".json", "w", encoding="utf-8") as f:
        json.dump({"language": r.get("language"), "segments": segs},
                  f, ensure_ascii=False, indent=1)

    print("[asr] 已写出 " + p + ".{srt,vtt,txt,json}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
