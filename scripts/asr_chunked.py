#!/usr/bin/env python3
"""分段语种自适应转写器 —— 解决「同一录像里中英文交替」导致的整片乱码。

背景（2026-09-23 实测）：
  录屏内含英文播客片段。若全程强制 `language="zh"`，英文音轨会被按同音
  硬套成汉字（"that compute" → "電子電子"、"Anthropic and OpenAI" → "安卓公司"），
  整段语义报废。反之强制 `en` 会把中文段落译坏。
  whisper 的语种检测是"整段音频取一次"，混合语种必然押错 → 必须自己分窗检测。

策略：
  ① 逐 30s 窗转写并读回 `language`（whisper 内部本就是 30s 窗，切在这里无损）
  ② 把连续同语种的窗合并成一个 run
  ③ 每个 run 用其语种整块重转一次 —— 这样既语种正确，
     又恢复了跨窗上下文（condition_on_previous_text）

用法：
  asr_chunked.py <audio> <slug> [--window 30] [--mode merge|direct] [--model ...]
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

import numpy as np  # noqa: E402
import mlx_whisper  # noqa: E402
from mlx_whisper.audio import SAMPLE_RATE, load_audio  # noqa: E402

# 疑似幻觉片段（静音/音乐段 whisper 常吐这些）
HALLUCINATION_HINTS = (
    "请不吝点赞", "订阅", "打赏", "字幕由", "amara.org", "MING PAO",
    "谢谢观看", "感谢观看", "下次再见",
)


def ts(sec: float, sep: str = ",") -> str:
    if sec < 0:
        sec = 0.0
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    si = int(s)
    ms = int(round((s - si) * 1000))
    if ms == 1000:
        si, ms = si + 1, 0
        if si == 60:
            si, m = 0, m + 1
    return f"{int(h):02d}:{int(m):02d}:{si:02d}{sep}{ms:03d}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("slug")
    ap.add_argument("--window", type=float, default=30.0)
    ap.add_argument("--mode", choices=("merge", "direct"), default="merge")
    ap.add_argument("--model", default="mlx-community/whisper-medium")
    ap.add_argument("--only", default=None, help="只处理 [起,止] 秒，如 0,240")
    ap.add_argument("--outdir", default=".")
    ap.add_argument("--reuse-detect", action="store_true",
                    help="复用已落盘的 <slug>_windows.json，跳过检测遍（长任务断点续跑）")
    ap.add_argument("--word-timestamps", action="store_true",
                    help="输出词级时间戳。实测只慢 25%%，但能把真实停顿还原出来"
                         "（段级时间戳是连续的，会抹平一切 1s 以内的停顿 → 补标点无从下手）")
    a = ap.parse_args()

    t_start = time.time()
    audio = load_audio(a.audio)
    dur = len(audio) / SAMPLE_RATE
    print(f"[chunk] 音频 {dur:.1f}s ({dur/60:.1f} min)  采样率 {SAMPLE_RATE}", flush=True)

    lo, hi = 0.0, dur
    if a.only:
        lo, hi = (float(x) for x in a.only.split(","))
        lo = max(0.0, lo)
        hi = min(dur, hi)
    s0 = int(lo * SAMPLE_RATE)
    s1 = int(hi * SAMPLE_RATE)
    seg_audio = audio[s0:s1]

    W = int(a.window * SAMPLE_RATE)
    n_win = (len(seg_audio) + W - 1) // W
    print(f"[chunk] 处理区间 {lo:.0f}s–{hi:.0f}s，共 {n_win} 个 {a.window:.0f}s 窗", flush=True)

    # ---- ① 逐窗检测语种 ----
    win_ckpt = os.path.join(a.outdir, a.slug + "_windows.json")
    windows = []
    if a.reuse_detect and os.path.exists(win_ckpt):
        with open(win_ckpt, encoding="utf-8") as f:
            windows = json.load(f)
        print(f"[chunk] 复用已落盘检测结果 {win_ckpt}（{len(windows)} 窗），跳过检测遍", flush=True)
    else:
        for i in range(n_win):
            chunk = seg_audio[i * W:(i + 1) * W]
            if len(chunk) < W * 0.4:
                continue
            r = mlx_whisper.transcribe(chunk, path_or_hf_repo=a.model, verbose=False)
            txt = " ".join(s["text"].strip() for s in r["segments"]).strip()
            lang = r.get("language") or "?"
            windows.append({
                "i": i,
                "t0": lo + i * a.window,
                "t1": lo + i * a.window + len(chunk) / SAMPLE_RATE,
                "lang": lang,
                "chars": len(txt.replace(" ", "")),
                "text": txt,
            })
            if (i + 1) % 20 == 0 or i == n_win - 1:
                el = time.time() - t_start
                print(f"[chunk]   检测 {i+1}/{n_win}  已用 {el/60:.1f} min", flush=True)
                with open(win_ckpt, "w", encoding="utf-8") as f:
                    json.dump(windows, f, ensure_ascii=False, indent=1)
        with open(win_ckpt, "w", encoding="utf-8") as f:
            json.dump(windows, f, ensure_ascii=False, indent=1)
        print(f"[chunk] 检测遍完成，已落盘 {win_ckpt}", flush=True)

    # ---- ② 合并同语种 run ----
    runs = []
    for w in windows:
        if runs and runs[-1]["lang"] == w["lang"]:
            runs[-1]["t1"] = w["t1"]
            runs[-1]["wins"].append(w["i"])
        else:
            runs.append({"lang": w["lang"], "t0": w["t0"], "t1": w["t1"], "wins": [w["i"]]})
    print(f"[chunk] 语种窗 {len(windows)} 个 → 合并为 {len(runs)} 个 run", flush=True)
    from collections import Counter
    print("[chunk] run 语种分布:", dict(Counter(r["lang"] for r in runs)), flush=True)

    # ---- ③ 逐 run 定稿 ----
    final = []
    if a.mode == "direct":
        for w in windows:
            final.append({"start": w["t0"], "end": w["t1"], "text": w["text"],
                          "lang": w["lang"], "run": None})
        if runs:
            pass
    else:
        for k, run in enumerate(runs):
            lo_s = int(run["t0"] * SAMPLE_RATE)
            hi_s = int(run["t1"] * SAMPLE_RATE)
            piece = seg_audio[lo_s - s0:hi_s - s0]
            if len(piece) < SAMPLE_RATE:          # 短于 1s 不值当
                continue
            # ⚠️ 只有 zh/en 是 whisper 的合法语言标识。检测遍在音乐段会吐出
            #    其它值（实测 'nn'=挪威语尼诺斯克），照传进去等于强迫模型用错语种，
            #    产出更离谱的幻觉。非 zh/en 一律交给模型自检。
            kw = {"path_or_hf_repo": a.model, "verbose": False}
            if run["lang"] in ("zh", "en"):
                kw["language"] = run["lang"]
            if a.word_timestamps:
                kw["word_timestamps"] = True
            r = mlx_whisper.transcribe(piece, **kw)
            for sg in r["segments"]:
                seg = {
                    "start": run["t0"] + sg["start"],
                    "end": run["t0"] + sg["end"],
                    "text": sg["text"].strip(),
                    "lang": run["lang"],
                    "run": k,
                }
                if a.word_timestamps:
                    seg["words"] = [
                        {"start": run["t0"] + w["start"], "end": run["t0"] + w["end"],
                         "word": w["word"]}
                        for w in (sg.get("words") or [])
                    ]
                final.append(seg)
            print(f"[chunk]   run {k+1}/{len(runs)}  {run['lang']}  "
                  f"{run['t0']:.0f}-{run['t1']:.0f}s  {len(r['segments'])} 段", flush=True)

    final.sort(key=lambda x: x["start"])
    dt = time.time() - t_start
    print(f"[chunk] 完成：{len(final)} 段，总用时 {dt/60:.1f} min", flush=True)

    os.makedirs(a.outdir, exist_ok=True)
    p = os.path.join(a.outdir, a.slug)

    with open(p + ".srt", "w", encoding="utf-8") as f:
        for i, s in enumerate(final, 1):
            f.write(f"{i}\n{ts(s['start'])} --> {ts(s['end'])}\n{s['text']}\n\n")
    with open(p + ".vtt", "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        for i, s in enumerate(final, 1):
            f.write(f"{i}\n{ts(s['start'], '.')} --> {ts(s['end'], '.')}\n{s['text']}\n\n")
    with open(p + ".txt", "w", encoding="utf-8") as f:
        for s in final:
            f.write(f"[{ts(s['start'])[:8]}] ({s['lang']}) {s['text']}\n")
    with open(p + ".json", "w", encoding="utf-8") as f:
        json.dump({"duration": dur, "window": a.window, "mode": a.mode,
                   "model": a.model, "runs": runs, "windows": windows,
                   "segments": final}, f, ensure_ascii=False, indent=1)

    # 语种时间轴（人读）
    with open(p + "_语种分布.md", "w", encoding="utf-8") as f:
        f.write("# 语种分布（按转写 run）\n\n")
        f.write(f"> 音频总长 {dur/60:.1f} 分钟；窗宽 {a.window:.0f}s；模型 `{a.model}`\n\n")
        f.write("| # | 语种 | 起 | 止 | 时长 | 占比 |\n|---|---|---|---|---|---|\n")
        for k, r in enumerate(runs):
            d = r["t1"] - r["t0"]
            f.write(f"| {k+1} | {r['lang']} | {ts(r['t0'])[:8]} | {ts(r['t1'])[:8]} | "
                    f"{d:.0f}s | {d/dur*100:.1f}% |\n")
    print("[chunk] 已写出 " + p + ".{srt,vtt,txt,json} + _语种分布.md", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
