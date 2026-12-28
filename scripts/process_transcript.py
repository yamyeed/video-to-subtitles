#!/usr/bin/env python3
# 整理 mlx-whisper 产出的 SRT → 复习稿.md（繁转简 + 按停顿合并段落 + 轻量去口水词）
# 用法: <venv>/bin/python process_transcript.py [input.srt]   # 缺省 audio.srt
import os, re, sys

WORK = os.getcwd()
SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(WORK, "audio.srt")
_STEM = os.path.splitext(os.path.basename(SRC))[0].replace("_audio", "")
OUT_MD = os.path.join(WORK, f"{_STEM}_复习稿.md" if _STEM else "复习稿.md")
OUT_SRT = os.path.join(WORK, f"{_STEM}_简体.srt" if _STEM else "audio_简体.srt")

try:
    from opencc import OpenCC
    cc = OpenCC("t2s"); to_simp = cc.convert; SIMP = True
except Exception:
    to_simp = lambda x: x; SIMP = False

def hms(sec):
    sec = int(sec); h = sec//3600; m = (sec%3600)//60; s = sec%60
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

def parse_srt(path):
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    blocks = re.split(r"\n\s*\n", raw.strip())
    segs = []
    for b in blocks:
        lines = b.split("\n")
        if len(lines) < 3: continue
        m = re.match(r"(\d+):(\d+):(\d+),(\d+)\s*-->\s*(\d+):(\d+):(\d+),(\d+)", lines[1])
        if not m: continue
        def t2s(g): return int(g[0])*3600+int(g[1])*60+int(g[2])+int(g[3])/1000
        segs.append({"start": t2s(m.groups()[:4]), "end": t2s(m.groups()[4:]),
                     "text": " ".join(lines[2:]).strip()})
    return segs

FILLER_PURE = {"嗯","呃","啊","噢","哦","唔","唉","哎","恩","额","诶"}
LEAD = ["那个","这个","就是说","然后","其实","就是","呃","嗯","啊"]

def clean_text(t):
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"[，,。、]{2,}", "，", t)
    for _ in range(2):
        for w in LEAD:
            if t.startswith(w): t = t[len(w):]
    return t.strip("，。 ")

def is_pure_filler(t):
    core = re.sub(r"[，。、！？\s]", "", t)
    return core in FILLER_PURE or core == ""

def group(segs):
    paras = []; cur = []; cur_chars = 0; cur_start = None
    for s in segs:
        ct = clean_text(s["text"])
        if is_pure_filler(ct): continue
        ct = to_simp(ct)
        if cur_start is None: cur_start = s["start"]
        gap = s["start"] - (cur[-1]["end"] if cur else s["start"])
        if cur and (gap > 1.8 or cur_chars + len(ct) > 160):
            paras.append((cur_start, " ".join(c["t"] for c in cur)))
            cur = []; cur_chars = 0; cur_start = s["start"]
        cur.append({"end": s["end"], "t": ct}); cur_chars += len(ct)
    if cur: paras.append((cur_start, " ".join(c["t"] for c in cur)))
    return paras

def main():
    segs = parse_srt(SRC)
    paras = group(segs)

    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write("# 字幕复习稿\n\n")
        f.write(f"- 时长约 {hms(segs[-1]['end']) if segs else '?'} ｜ 原始片段：{len(segs)} ｜ 合并段落：{len(paras)}\n")
        f.write(f"- 语言：{'繁体已转简体' if SIMP else '保留原文（未装 opencc）'}，已轻量去口水词/识别噪声\n")
        f.write("- 同音字识别噪声需人工校对（建议对照原片核对专名与易混词）\n\n---\n\n")
        for start, text in paras:
            f.write(f"**[{hms(start)}]** {text}\n\n")

    if SIMP:
        with open(OUT_SRT, "w", encoding="utf-8") as f:
            i = 1
            for s in segs:
                ct = clean_text(s["text"])
                if is_pure_filler(ct): continue
                ct = to_simp(ct)
                ts = f"{hms(s['start'])},{int((s['start']%1)*1000):03d} --> {hms(s['end'])},{int((s['end']%1)*1000):03d}"
                f.write(f"{i}\n{ts}\n{ct}\n\n"); i += 1

    print(f"段落数: {len(paras)} | 原始片段: {len(segs)} | 简体: {SIMP}")
    print(f"复习稿: {OUT_MD}")


if __name__ == "__main__":
    main()
