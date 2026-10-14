#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 站 AI 字幕整理：英文规范化 + 合段 + 补标点 + 轻量去口水词。

B 站 AI 字幕（ai-zh）的三类通病：
  1. 英文被逐字母拆开：`f d e` → `fde`、`a p i` → `api`
  2. 无标点：只能按时间轴停顿启发式补 `，`/`。`
  3. 专名系统性错认：Palantir→`pantier/...`、Claude Code→`cloud code` 等
     （建纠错表 REPAIRS，按自己素材扩充）

用法：
  python3 bili_process.py <input.srt> [more.srt ...] [--outdir DIR] [--title "标题"]

输入：yt-dlp 抽出的 B 站 ai-zh SRT；
输出：<同名>_字幕稿.md（合段 + 补标点 + 专名纠错后的可读稿）。
"""
import argparse
import os
import re
import sys

ACRONYMS = {
    "ai": "AI", "fde": "FDE", "pm": "PM", "fdpm": "FDPM", "api": "API", "mcp": "MCP",
    "rag": "RAG", "llm": "LLM", "saas": "SaaS", "paas": "PaaS", "sdk": "SDK",
    "ui": "UI", "ux": "UX", "ceo": "CEO", "cto": "CTO", "kpi": "KPI", "roi": "ROI",
    "sql": "SQL", "etl": "ETL", "nlp": "NLP", "agent": "Agent",
    "github": "GitHub", "palantir": "Palantir", "eval": "Eval", "sop": "SOP",
    "prompt": "Prompt", "token": "Token", "workflow": "Workflow", "b端": "B 端", "c端": "C 端",
    "runtime": "runtime", "excel": "Excel", "cli": "CLI",
}

def to_secs(ts):
    ts = ts.replace(",", ".")
    h, m, s = ts.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)

def fmt(sec):
    s = int(sec)
    return f"{s//60:02d}:{s%60:02d}"

def parse_srt(path):
    with open(path, encoding="utf-8") as f:
        raw = f.read().replace("\ufeff", "")
    blocks = re.split(r"\n\s*\n", raw.strip())
    segs = []
    for b in blocks:
        lines = [l.strip() for l in b.split("\n") if l.strip()]
        if not lines:
            continue
        ti = None
        for i, l in enumerate(lines):
            if "-->" in l:
                ti = i
                break
        if ti is None:
            continue
        start = lines[ti].split("-->")[0].strip()
        text = " ".join(lines[ti + 1:])
        if text:
            segs.append((to_secs(start), start, text))
    segs.sort(key=lambda x: x[0])
    return segs

def join_single_letters(t):
    # 反复合并被空格拆开的单字符 token："f d e"->"fde"、"a p i"->"api"
    prev = None
    while prev != t:
        prev = t
        t = re.sub(r"(?<![A-Za-z0-9])([A-Za-z0-9]) (?=[A-Za-z0-9](?![A-Za-z0-9]))", r"\1", t)
    return t

def normalize(t):
    t = join_single_letters(t)
    # 去掉中文字符之间、中英之间的多余空格
    t = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", t)
    t = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[A-Za-z0-9])", "", t)
    t = re.sub(r"(?<=[A-Za-z0-9])\s+(?=[\u4e00-\u9fff])", "", t)
    # 英文词内部多余空格收敛（保留单词间单空格）
    t = re.sub(r"\s{2,}", " ", t).strip()
    # 专名/术语纠错
    for pat, rep in REPAIRS:
        t = re.sub(pat, rep, t)
    # 术语大小写规范化（按词边界，忽略大小写）
    for k, v in ACRONYMS.items():
        t = re.sub(rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9])", v, t, flags=re.I)
    # 单独出现的 fd / fd1 补全为 FDE
    t = re.sub(r"(?i)(?<![A-Za-z0-9])fd\d?(?![A-Za-z0-9])", "FDE", t)
    # 去除重复的 FDE
    t = re.sub(r"FDE[、,]?FDE", "FDE", t)
    return t

# 边界：(?<!...) / (?!...) 用 ASCII 判断，避免中文被当作 \w 导致 \b 失配
_L = r"(?<![A-Za-z0-9])"
_R = r"(?![A-Za-z0-9])"

REPAIRS = [
    # ===== 公司/产品名误识别（按自己素材扩充，越具体的规则放越前面）=====
    (rf"(?i){_L}(?:palantir|palantier|pantier|panttier|pontier|ponttier|panteer|painteer|"
     rf"paintier|pentager|penaltier|pentier|penttier|pintel|penter|plantier|planteer|"
     rf"palenter|penteer|planeer|planer|patent|pen\s*tier|pan\s*tier|plan\s*tier|"
     rf"pon\s*tier|talenteer|plantear|penalt|pantear|penn\s*tier|pontfd|pentater){_R}", "Palantir"),
    (rf"(?i){_L}pay\s*pal{_R}", "PayPal"),
    (rf"(?i){_L}papal{_R}", "PayPal"),
    (rf"(?i){_L}peter\s*(?:tel|tell|till|thiel|tiell){_R}", "Peter Thiel"),
    (rf"(?i){_L}(?:in[\s-]*q[\s-]*tel|intutale|incutie|inq\s*tail|in[\s-]*q[\s-]*tail){_R}", "In-Q-Tel"),
    (rf"(?i){_L}(?:anthpic|an\s*thropic|anthropic|an\s*th\s*ropic|anthro\s*pic){_R}", "Anthropic"),
    (rf"(?i){_L}(?:golden|gordon|goden|gotham|goteham|gotha){_R}", "Gotham"),
    (rf"(?i){_L}apoo{_R}", "Apollo"),
    (rf"(?i){_L}cloud\s*code{_R}", "Claude Code"),
    (rf"(?i){_L}col\s*code{_R}", "Claude Code"),
    (rf"(?i)CLCODE", "Claude Code"),
    (rf"(?i){_L}sars{_R}", "SaaS"),
    (rf"(?i)萨斯", "SaaS"),
    (rf"(?i){_L}coding\s*agent{_R}", "Coding Agent"),
    (rf"(?i){_L}llm{_R}", "LLM"),
    (rf"(?i){_L}(?:f1|ft|fd\d?){_R}", "FDE"),
    # ===== 概念/术语误识别 =====
    (rf"(?i){_L}(?:autolog[a-zA-Z]*|aology|athology|atology|tyology|thology|otology|tology|ontolog[a-zA-Z]*|apology){_R}", "Ontology"),
    (rf"(?i)JAOLOGY", "Ontology"),
    (rf"(?i)TOYG", "Ontology"),
    (rf"(?i)operational[的\s]*ontology", "operational Ontology"),
    (rf"(?i)operation\s+of\s+thology", "operational Ontology"),
    (rf"(?i)operation\s+Ontology", "operational Ontology"),
    (rf"(?i)web\s*coding", "vibe coding"),
    (rf"(?i){_L}A证{_R}", "Agent"),
    (rf"(?i){_L}a\s*en{_R}", "Agent"),
    (rf"(?i)拆\s*GBT", "ChatGPT"),
    (rf"(?i)拆\s*GP", "ChatGPT"),
    (rf"(?i)chat\s*b(?![A-Za-z])", "ChatGPT"),
    (rf"(?i){_L}rap{_R}", "RAG"),
    (rf"(?i){_L}reg{_R}", "RAG"),
    (rf"(?i){_L}PLC{_R}", "POC"),
    (rf"(?i){_L}dpcc?{_R}", "DeepSeek"),
    (rf"(?i)DPCC?的二一", "DeepSeek R1"),
    (rf"(?i)deep\s*sec", "DeepSeek"),
    (rf"(?i)deep\s*sk", "DeepSeek"),
    (rf"(?i)check\s*bot", "chatbot"),
    (rf"(?i){_L}chat\s*bot{_R}", "chatbot"),
    (rf"(?i){_L}I/Oi{_R}", "ROI"),
    (rf"(?i)humanity\s*loop", "human in the loop"),
    (rf"(?i){_L}human\s*in\s*的?\s*loop{_R}", "human in the loop"),
    (rf"(?i)roll\s*over{_R}", "rollback"),
    (rf"(?i){_L}wrong\s*time{_R}", "runtime"),
    (rf"(?i)run\s*time", "runtime"),
    (rf"(?i)contest\s*window", "context window"),
    (rf"(?<=[\u4e00-\u9fff])contact", "context"),
    (rf"(?i){_L}(?:dear\s*flow|dr\s*flow|deer\s*flow){_R}", "DeerFlow"),
    (rf"(?i){_L}rabbit\s*and\s*q{_R}", "RabbitMQ"),
    (rf"(?i){_L}ua\s*at{_R}", "UAT"),
    (rf"(?i){_L}u\s*at{_R}", "UAT"),
    (rf"(?i){_L}outlayer{_R}", "outlier"),
    (rf"(?i)multi\s*agent", "Multi-Agent"),
    (rf"(?i)unknown\s*unknowns?", "Unknown Unknowns"),
    (rf"(?i)AI\s*coding", "AI Coding"),
    (rf"(?i){_L}EAI{_R}", "AI"),
    (rf"(?i)01万物", "零一万物"),
    # ===== 缩写/协议 =====
    (rf"(?i){_L}EERP{_R}", "ERP"),
    (rf"(?i){_L}ERPSARS{_R}", "ERP、SaaS"),
    (rf"(?i){_L}erp{_R}", "ERP"),
    (rf"(?i)cl\s*im\s*cp", "CLI、MCP"),
    (rf"(?i){_L}technical\s+val(?![a-z])", "technical validation"),
    (rf"(?i){_L}(?:i\s+)?it(?=\s*部门)", "IT "),
    (rf"(?i)CV系类", "CV 类"),
    (rf"(?i){_L}aiu{_R}", "AI 应用"),
    # ===== 中文同音/字形错认（通用高发项，按素材扩充）=====
    (rf"{_L}ECO{_R}", "Echo"),
    (rf"(?i){_L}delta{_R}", "Delta"),
    (rf"羽翼", "语义"),
    (rf"白[核合]", "白盒"),
    (rf"上船", "上传"),
    (rf"改书", "改数"),
    (rf"财物", "财务"),
    (rf"论门", "入门"),
    (rf"(?<=\d)和(?![0-9])", "盒"),
    (rf"(?<=\d)[。，]?核(?![0-9])", "盒"),
]

FILL = re.compile(r"(?<![\u4e00-\u9fff])(嗯+|呃+|啊|哎+|哦+|唉+|那个那个|就是说)(?![\u4e00-\u9fff])")
TAIL_FILL = re.compile(r"[嗯呃哎哦唉]+(?=[，。！？、；：]|$)")

def drop_fillers(t):
    t = FILL.sub("", t)
    t = TAIL_FILL.sub("", t)
    t = re.sub(r"^[，。、；：\s]+", "", t)
    return t.strip()

def build(srt_path, outdir, title=None):
    stem = os.path.splitext(os.path.basename(srt_path))[0]
    segs = parse_srt(srt_path)
    paras = []
    cur_start = None
    cur_parts = []
    cur_len = 0
    prev_sec = None

    def flush():
        nonlocal cur_start, cur_parts, cur_len
        if cur_parts:
            # 合并后再跑一遍纠错：B站断句会把一个词切到两个 segment，
            # 只按 segment 纠错会漏（如「面试」+「题里面」）。
            text = normalize("".join(cur_parts))
            paras.append((cur_start, text))
        cur_start, cur_parts, cur_len = None, [], 0

    for sec, ts, txt in segs:
        txt = drop_fillers(normalize(txt))
        if not txt:
            continue
        gap = (sec - prev_sec) if prev_sec is not None else 0
        # 段落切分：停顿 > 6s 或累计过长
        if cur_parts and (gap > 6.0 or cur_len > 380):
            flush()
        if cur_start is None:
            cur_start = ts
        # 依据停顿补标点
        if cur_parts:
            mark = "。" if gap >= 1.2 else ("，" if gap >= 0.55 else "")
            if mark:
                cur_parts.append(mark)
        cur_parts.append(txt)
        cur_len += len(txt)
        prev_sec = sec
    flush()

    os.makedirs(outdir, exist_ok=True)
    out_md = os.path.join(outdir, f"{stem}_字幕稿.md")
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(f"# {title or stem}\n\n")
        f.write("- 来源：Bilibili AI 字幕（ai-zh），已做英文规范化 / 合段 / 补标点 / 去口水词\n")
        f.write(f"- 原始片段 {len(segs)} 段 → 整理为 {len(paras)} 段\n\n---\n\n")
        for ts, text in paras:
            f.write(f"[{ts}] {text}\n\n")
    chars = sum(len(t) for _, t in paras)
    print(f"{stem}: {len(segs)} segs -> {len(paras)} paras, {chars} chars -> {os.path.basename(out_md)}")

def main():
    ap = argparse.ArgumentParser(description="B 站 AI 字幕整理")
    ap.add_argument("srt", nargs="+", help="输入 SRT 文件（yt-dlp 抽出的 ai-zh 字幕）")
    ap.add_argument("--outdir", default=".", help="输出目录")
    ap.add_argument("--title", default=None, help="稿子标题（多文件时忽略）")
    a = ap.parse_args()
    for p in a.srt:
        if not os.path.exists(p):
            print(f"跳过（不存在）: {p}", file=sys.stderr)
            continue
        build(p, a.outdir, a.title)

if __name__ == "__main__":
    main()
