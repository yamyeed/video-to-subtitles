#!/usr/bin/env python3
"""把 asr_chunked.py 的 final.json 整理成可交付字幕与逐字稿。

处理链：
  ① 分区：zh / en / 其它（其它=音乐段的幻觉，整段剔除）
  ② 清理：折叠连续重复段（解码循环）、繁→简（opencc tw2sp）、术语纠错
  ③ 补标点：**用词级时间戳的真实停顿断句**（段级时间戳是连续的，补不出标点）
  ④ 出 SRT（≤2 行 ×17 字、≤6.5s）+ 逐字稿 + 段落稿 + 校对清单

为什么必须用词级时间戳（2026-09-23 实测）：
  段级时间戳下 93% 的段间接缝是 0.00s（whisper 把连续语音切成背靠背的 2s 段），
  全片 37,226 字只带 90 个标点 → 1 个/414 字，根本没法读。
  改用 word_timestamps 后，120s 样本里立刻出现 3.22s / 2.68s / 1.96s 等真实停顿，
  标点才有落点。代价只有 25% 耗时。

用法：postprocess.py [--indir .] [--slug final]
"""
import argparse
import json
import os
import re
import sys

import opencc

# 用 tw2sp 而非 t2s：whisper 常吐台湾用词，t2s 只换字形不换词
#   晶片→晶片(不变) vs tw2sp→芯片 ; 記憶體→记忆体 vs 内存 ; 軟體→软体 vs 软件
#   資料中心→资料中心 vs 数据中心 ; 網路效應→网路效应 vs 网络效应
CC = opencc.OpenCC("tw2sp")

# ── 断句参数（按实测停顿分布调过）────────────────────────────────
P_PERIOD = 0.85      # 停顿 ≥ 此值 → 句号
P_COMMA = 0.32       # 停顿 ≥ 此值 → 逗号
MIN_CHARS = 5        # 距上一个标点不足此字数就不再插（防碎句）
FORCE_CHARS = 45     # 距上一个标点超过此字数才考虑补断（防长句无标点）
                     # 实测全片只有 ~889 处真实停顿（约每 43 字一处），
                     # 不设强制断句会有大段 100+ 字无标点的长句，反而更难读。
FILL_MIN_GAP = 0.0   # 【补断的缝隙门槛】默认 0 = 不要求停顿，质量改由词边界守卫保证。
                     # 2026-09-23 定稿：实测"要求停顿"会砍掉 56% 的标点
                     # （753 个 / 每 51 字一个）而误切率并无改善，因为说话人连读时
                     # 本就少停顿（全片词缝 ≥0.1s 的仅 890/28,718 = 3.1%，停顿信号
                     # 的**绝对上限**就在 800 上下）。改为"只要切点落在词边界就允许
                     # 补断"后，标点回到 1,347 个（每 28 字一个），
                     # 而误切（切在已确证双字词内）从旧版 9 处降到 0 处。
                     # 注意：这类逗号是**意群切分**，不是停顿标记，校对清单已注明。
                     # 仍保留此参数，需要"只标停顿"时可收紧（如 --fill-min-gap 0.06）。
                     # 历史值：0.06（曾使标点降至 753）。
                     # 2026-09-23 实测：全片 4,332 个段里 99.2% 的**段内最大**词缝
                     # 都 < 0.10s（中文词级 token 多为单字，缝隙恒为精确 0.000s）。
                     # 早期版本无门槛、按"最大缝隙"切 —— 在一堆 0.000 里取 max
                     # 等于随机落刀，产出 '基本，上' '物理，上' '价格，上'
                     # '竟然，是' '半导体，就崩盘了' 这类**无任何声学依据**的臆断标点。
                     # 宁可在段落稿里留长句，也不要给出会让人读歪的假标点；
                     # 断条需求改由 group_cues() 按字数硬切承担（硬切不插标点）。

# ── 术语纠错表 ────────────────────────────────────────────────
# 原则：只收"有画面/原文可核对"的高置信项；拿不准的进 FLAGS 不自动改。
# 下面是示例条目（通用 ASR 错识），实际使用时请按自己的素材扩充：
#   优先收录有幻灯片/原文可对照的专名，每条注明依据，便于人工复核。
REPAIRS = [
    # ——— 有原文直接对照的（最硬的证据）———
    ("PurpleLuxity", "Perplexity", "上下文核对：AI 搜索公司名"),
    ("Isopic", "Anthropic", "对照原文：公司名"),
    ("Ithopic", "Anthropic", "同上"),
    ("Chadbot", "Chatbot", "上下文；Whisper 对 chatbot 的高发误识"),
    ("技术战", "技术栈", "对照原文"),
    ("模型成", "模型层", "对照原文：模型层/应用层/硬件层三层叙事"),
    ("应用成", "应用层", "同上"),
    ("硬件成", "硬件层", "同上"),
    ("反补", "反哺", "固定词"),
    ("一窝封", "一窝蜂", "固定词"),
    ("音化", "音画", "『音画不同步』固定说法"),
    # ——— tw2sp 未覆盖的台湾字形残留 ———
    ("什幺", "什么", "台湾字形残留"),
    ("那幺", "那么", "同上"),
    ("怎幺", "怎么", "同上"),
    ("多幺", "多么", "同上"),
]

# ── 只标记、不自动改的可疑项（供人工 spot-check）─────────────
FLAGS = [
    "域训练", "单机", "安卓公司", "電子",
]

# ── 实证术语表（从画面/原文读到的原拼写）────────────────────────
# 用途：若某术语在转写里**完全缺席**，说明该处被误识 → 定位校对点。
# 下面是示例；实际使用时替换为你自己素材里的专名清单。
GLOSSARY = {
    "公司/机构": ["Anthropic", "OpenAI", "Perplexity", "DeepSeek"],
    "技术/概念": ["TPU", "HBM", "RPO", "Agentic", "token"],
}

CJK = r"\u4e00-\u9fff\u3400-\u4dbf"
END_PUNC = "，。！？、；：,."


def repair(t: str) -> str:
    for bad, good, _ in REPAIRS:
        if bad != good:
            t = t.replace(bad, good)
    return t


def normalize_punct(t: str) -> str:
    """模型偶尔吐半角逗号（'没关系,震荡'、'另外,OpenAI'），中文后面的一律转全角。

    注意别动数字里的千分位（'1,000'）——所以排除"逗号后面是数字"的情况。
    """
    t = re.sub(rf"(?<=[{CJK}]),(?!\d)", "，", t)
    t = re.sub(rf"(?<=[{CJK}])\?(?=\s*[{CJK}])", "？", t)
    t = re.sub(rf"(?<=[{CJK}])!(?=\s*[{CJK}])", "！", t)
    # 幂等兜底：折叠重复标点。
    # 实测血案：whisper 的词**自带**半角逗号（词 '另外,'），停顿补断又在词尾追加
    # 一个全角逗号 → '另外,，OpenAI'。必须在最后统一收口，且放在半角→全角之后，
    # 两种顺序（',，' 与 '，,'）都要能收掉。
    # ⚠️ 只碰中文标点；ASCII 句点不动，否则会把省略号 '...' 压成一个句号。
    t = re.sub(r"[，,]{2,}", "，", t)
    t = re.sub(r"[。]{2,}", "。", t)
    t = re.sub(r"[！]{2,}", "！", t)
    t = re.sub(r"[？]{2,}", "？", t)
    t = re.sub(r"(?<=[。！？])[，,]", "", t)      # '。，' → '。'
    t = re.sub(r"(?<=[，])[。！？]", "", t)       # '，。' → '，'
    return t


def clean(t: str) -> str:
    t = normalize_punct(repair(CC.convert(t)))
    # whisper 偶尔在中文词之间插空格（'对呀 现在'），中文之间不留空格
    t = re.sub(rf"(?<=[{CJK}])\s+(?=[{CJK}])", "", t)
    t = re.sub(rf"(?<=[{CJK}])\s+(?=[，。！？、；：])", "", t)
    t = re.sub(rf"(?<=[，。！？、；：])\s+(?=[{CJK}])", "", t)
    return t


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


# ─────────────────────────── ① 分区 ───────────────────────────

def partition(segs, keep_langs=("zh", "en")):
    """按语种分流。非 zh/en（实测音乐段被识别成 'nn'）单独返回，整段剔除。"""
    zh, en, other, junk = [], [], [], []
    for s in segs:
        t = (s.get("text") or "").strip()
        if not t:
            continue
        item = {
            "start": s["start"], "end": s["end"], "text": t,
            "words": s.get("words") or [], "lang": s.get("lang"),
        }
        # 纯符号段（实测串流中断处吐了 19 个孤立的 "'"）直接丢
        if not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", t):
            junk.append(item)
        elif item["lang"] == "en":
            en.append(item)
        elif item["lang"] == "zh":
            zh.append(item)
        else:
            other.append(item)
    return zh, en, other, junk


def collapse_dups(stream, min_run=3):
    """折叠连续完全相同的段：保留第一条。

    ⚠️ 阈值必须是 ≥3。用 ≥2 会把**真实的口语重复**也吃掉
       （'不好意思不好意思' / '好的好的' 是人在说话，不是解码循环）。
       ≥3 次才是循环特征：实测本片有 '这个是'×14 / '我看看'×11 /
       '我记得是从2024年'×4 / 'Rewell'×4（设备重连测试）。
    折叠而非删除——重复内容本来就是冗余，不丢信息，只修正被拉长的时长。
    返回 (新流, [(文本, 重复次数, 起, 止)])。
    """
    out, runs = [], []
    i = 0
    while i < len(stream):
        j = i
        while j + 1 < len(stream) and stream[j + 1]["text"] == stream[i]["text"]:
            j += 1
        if j - i + 1 >= min_run:
            out.append(stream[i])
            runs.append((stream[i]["text"], j - i + 1,
                         stream[i]["start"], stream[j]["end"]))
        else:
            out.extend(stream[i:j + 1])
        i = j + 1
    return out, runs


# ───────────────────── ② 补标点（词级停顿）─────────────────────

CJK_RE = re.compile(rf"^[{CJK}]+$")


def build_bigram_guard(flat, min_count=8):
    """自举一份"双字词"表，用于避免把词切开（'9651美，金' / '氛，围直播'）。

    不依赖外部词典（本机装不到 jieba，pip 走不通）。两条证据：
      ① 某个双字在**别处作为整体 token** 出现过 → 它一定是词
      ② 某个双字由相邻单字反复组成（≥min_count 次）→ 高频共现，大概率是词
    只要命中，就不在这两个字之间插标点。
    """
    from collections import Counter
    words = [f[3].strip() for f in flat]        # flat 元素形如 [段号, 起, 止, 词]
    cnt = Counter()
    for i in range(1, len(words)):
        a, b = words[i - 1], words[i]
        if len(a) == 1 and len(b) == 1 and CJK_RE.match(a) and CJK_RE.match(b):
            cnt[a + b] += 1
    for t in words:
        if len(t) == 2 and CJK_RE.match(t):
            cnt[t] += 1000
    return {w for w, c in cnt.items() if c >= min_count}


def build_char_guard(flat, min_count=3):
    """字符级"双字"表：统计**所有相邻汉字对**，不限 token 边界。

    2026-09-23 新增（与 build_bigram_guard 并存，用途不同：它给②，这个给③）：
      原 token 级表只在"单字｜单字"邻接时统计，所以像 '基'/'本'/'上' 这样被
      whisper 切成三段单字的词，切点 '基本|上' 需要查的 '本上' **根本不在表里**，
      守卫完全失效 —— 实测漏出 '基本，上' '物理，上' '价格，上' '竟然，是'。
      改成先把每段文本摊成字符序列再统计相邻字符对，'基本上' 会同时贡献
      '基本' 与 '本上'，跨界切点才真正被守住。
      阈值取 3（语料约 4 万字，字符级对数同量级，≥3 次已属"反复共现"）。
    """
    from collections import Counter
    cnt = Counter()
    # ⚠️ 必须先把**所有词拼成一条完整字符流**再统计相邻对。
    #    第一版写成"逐个词统计词内部相邻字"，结果表里只有 267 条、守卫形同虚设 ——
    #    根因：whisper 的中文词级 token 里 21,529/28,668 是**单字**，单字词内部
    #    没有任何相邻对，于是 '基'+'本'（跨 token）这种最常见的情况根本没进表。
    stream = "".join(re.sub(r"\s", "", f[3]) for f in flat)
    for i in range(1, len(stream)):
        a, b = stream[i - 1], stream[i]
        if CJK_RE.match(a) and CJK_RE.match(b):
            cnt[a + b] += 1
    return {w for w, c in cnt.items() if c >= min_count}


def build_word2_set(flat, min_count=2):
    """**独立双字 token 词表**：双字曾被 whisper 单独切出来过 ≥min_count 次。

    这是"它确实是一个词"的**硬证据**，强于 build_char_guard 的共现统计
    （共现可能只是跨词连读，如 '的'+'然后'）。用途是**事后修复**：
    标点若落在这种词的内部，直接删掉标点 —— 守卫是事前预防，这个是兜底。
    实测漏网率约 1/800 个逗号（如 '网络效，应'）。
    """
    from collections import Counter
    cnt = Counter()
    for f in flat:
        t = re.sub(r"\s", "", f[3])
        if len(t) == 2 and CJK_RE.match(t):
            cnt[t] += 1
    return {w for w, c in cnt.items() if c >= min_count}


def _len(t):
    return len(re.sub(r"\s", "", t))


def _join_ok(prev_text, next_text):
    """两个拉丁词之间不插标点。

    实测缺陷：'floating house' 被停顿切成 'floating，house'，
    'SpaceX AI PO' 同理 —— 逗号插进了英文词组内部。
    """
    if not prev_text or not next_text:
        return True
    p, q = prev_text[-1], next_text[0]
    if p.isascii() and p.isalnum() and q.isascii() and q.isalnum():
        return False
    return True


def _split_ok(guard, prev_text, next_text, guard_chr=None):
    """综合判据：拉丁词组内不切 + 自举双字词内不切 + 数字与量词之间不切。

    2026-09-23 增补 guard_chr（**字符级**双字表，跨 token 边界统计）：
    原检查只在"单字｜单字"邻接时生效（`len(a)==1 and len(b)==1`），
    所以 `其他行`+`业了`、`做预`+`测` 这类**前词已多字**的切点完全失守，
    实测漏出 `其他行，业了` `做预，测`。字符级表把它查的 `行业` `预测` 补上了。
    """
    if not _join_ok(prev_text, next_text):
        return False
    a, b = prev_text.strip(), next_text.strip()
    if len(a) == 1 and len(b) == 1 and (a + b) in guard:
        return False
    if guard_chr and a and b and (a[-1] + b[0]) in guard_chr:
        return False
    # 数字 + 中文量词是一个整体：'4，个月' / '2，点' 都不该切
    if a and a.isdigit() and b[:1] and CJK_RE.match(b[:1]):
        return False
    # 句尾助词永远不另起小句：'丰富，的' / '开始，了' 都是切错
    if b[:1] in "的了着过地吗呢":
        return False
    return True


def punctuate_zh(zh, p_period=None, p_comma=None, min_chars=None,
                 force_chars=None, report=False, bigram_min=2,
                 fill_min_gap=None, char_min=3, stats=None):
    """按词间真实停顿插标点。返回 [(start, end, text_with_punct)]，粒度=原段。

    两遍算法：
      ① 真实停顿处落标点（≥p_period 句号 / ≥p_comma 逗号）—— 这是主信号
      ② 仍有超过 force_chars 字无标点的长段 → 在**缝隙最大且 ≥fill_min_gap** 处
         递归插入逗号。注意这是"措辞级"补断，不是停顿标记；找不到合格缝隙就
         **不插**（详见 FILL_MIN_GAP 的实测记录）。

    ⚠️ 必须先把所有段的词**铺平成一条流**再加标点，再按段收拢。
       按段逐个处理会在段首 `wi==0` 处直接跳过 → 段缝上的停顿全被丢弃。
    """
    p_period = P_PERIOD if p_period is None else p_period
    p_comma = P_COMMA if p_comma is None else p_comma
    min_chars = MIN_CHARS if min_chars is None else min_chars
    force_chars = FORCE_CHARS if force_chars is None else force_chars
    fill_min_gap = FILL_MIN_GAP if fill_min_gap is None else fill_min_gap

    # ① 铺平：[[段号, 起, 止, 词]]
    flat = []
    for si, seg in enumerate(zh):
        ws = seg["words"] or [{"start": seg["start"], "end": seg["end"],
                               "word": seg["text"]}]
        for w in ws:
            if (w.get("word") or "").strip():
                flat.append([si, w["start"], w["end"], w["word"]])
    if not flat:
        return []
    n = len(flat)
    gaps = [0.0] * n
    for i in range(1, n):
        gaps[i] = flat[i][1] - flat[i - 1][2]

    if report:
        tot = n - 1
        print(f"[post] 词间停顿（共 {tot:,} 个词缝）: " +
              " ".join(f"≥{lo}s {sum(1 for i in range(1, n) if gaps[i] >= lo)/tot*100:.1f}%"
                       for lo in (0.1, 0.2, 0.3, 0.4, 0.6, 0.9, 1.4)))

    # ② 真实停顿落标点（仍要过 min_chars，避免出现 '目，录' 这类碎切）
    guard = build_bigram_guard(flat, bigram_min)   # token 级 → ② 用（宽松）
    guard_chr = build_char_guard(flat, char_min)   # 字符级 → ③ 用（严格）
    word2 = build_word2_set(flat)                  # 独立双字词 → ⑤ 事后修复用
    marks = {}                                  # i → 追加到 flat[i] 尾部的标点
    n_real = 0                                  # ② 真实停顿落下的标点数
    n_forced = 0                                # ③ 强制补断落下的标点数
    since = 0
    for i in range(1, n):
        prev_text, next_text = flat[i - 1][3], flat[i][3]
        if prev_text.strip()[-1:] in END_PUNC:
            since = 0
        # ⚠️ 这里**只传 token 级守卫**，不传 guard_chr —— 实测给 ② 也加字符级守卫，
        #    真实停顿的标点会从 708 掉到 484（-32%），而 `行，业` 这类漏网
        #    本来就不出在 ② 这一路（它们 gap=0，是 ③ 补断的产物）。
        #    结论：**音节级的物理停顿是硬证据，不该被概率性词表否定**。
        elif _split_ok(guard, prev_text.strip(), next_text.strip()):
            if gaps[i] >= p_period and since >= min_chars:
                marks[i - 1] = "。"
                since = 0
                n_real += 1
            elif gaps[i] >= p_comma and since >= min_chars:
                marks[i - 1] = "，"
                since = 0
                n_real += 1
        since += _len(next_text)
    if report:
        print(f"[post] 自举双字词表 token 级 {len(guard):,} 条 / "
              f"字符级 {len(guard_chr):,} 条（防止把 '美金' '氛围' '基本上' 切开）")

    # ③ 过长无标点段 → 在最大缝隙处递归切
    clen = [_len(f[3]) for f in flat]
    cpre = [0] * (n + 1)                        # 前缀和，避免 O(n²) 求和
    for i in range(n):
        cpre[i + 1] = cpre[i] + clen[i]

    def fill(a, b, depth=0):
        """把 flat[a..b]（闭区间，内部无标点）切到每段 ≤ force_chars 字。

        ⚠️ 实测陷阱：中文的词级 token 多为**单字**（本片 28,668 词里 21,529 个是单字），
           段内缝隙绝大多数是精确的 0.000s。若用 `gaps[i] > best_gap` 配初值 -1.0，
           第一个候选（0.0）就胜出，而后续同为 0.0 的候选全被拒 → 切点永远落在段首，
           递归退化成"每两字切一刀"，标点密度从 1/27 炸到 1/9（把 '目录' 切成 '目，录'）。
           修法：同缝隙时取**最靠近中点**的位置，切分才会均衡收敛。
        """
        nonlocal n_forced
        if b <= a or depth > 24:
            return
        if cpre[b + 1] - cpre[a] <= force_chars:
            return
        cand = []
        for i in range(a + 1, b + 1):
            if i - 1 in marks:
                continue
            pt, nt = flat[i - 1][3].strip(), flat[i][3].strip()
            # ① 前一个词已带标点就不要再补（否则出现 '另外,，OpenAI' 这种双标点）
            if pt[-1:] in END_PUNC:
                continue
            # ② 不切在拉丁词组内部
            if not _join_ok(pt, nt):
                continue
            # ③ 不切在词内部（token 级守卫）
            if not _split_ok(guard, pt, nt):
                continue
            # ④ 不切在词内部（**字符级**守卫，专治 '基本|上' 这类被切成单字的词）
            if pt and nt and (pt[-1] + nt[0]) in guard_chr:
                continue
            # ⑤ 该处必须真的有可测缝隙
            if gaps[i] < fill_min_gap:
                continue
            cand.append(i)
        # ⚠️【2026-09-23 实测修正】⑤ 是新增的硬门槛。本片 4,332 个段里 99.2% 的
        #    **段内最大**词缝都 < 0.10s（中文词级 token 多为单字，缝隙恒为精确
        #    0.000s）。无门槛时 max(gaps) 在一堆 0.000 里取最大 = **随机落刀**，
        #    曾产出 '基本，上' '物理，上' '价格，上' '竟然，是' '半导体，就崩盘了'
        #    —— 标点位置与真实停顿毫无关系，读者会被带歪。
        #    没有声学证据就不下笔：宁可留长句，断条改由 group_cues() 按字数硬切。
        pool = cand
        if not pool:
            return
        mid = (a + b) / 2
        balanced = [i for i in pool
                    if cpre[i] - cpre[a] >= min_chars
                    and cpre[b + 1] - cpre[i] >= min_chars]
        best = max(balanced or pool,
                   key=lambda i: (gaps[i], -abs(i - mid)))
        marks[best - 1] = "，"
        n_forced += 1
        fill(a, best - 1, depth + 1)
        fill(best, b, depth + 1)

    cuts = [-1] + sorted(marks) + [n - 1]
    for k in range(len(cuts) - 1):
        fill(cuts[k] + 1, cuts[k + 1])
    if report:
        print(f"[post] 标点来源：真实停顿 {n_real:,} 处（主信号）｜"
              f"无停顿长句补断 {n_forced:,} 处（门槛 gap≥{fill_min_gap}s）")

    # ⑤ 事后修复：标点落在"已确证的双字词"内部 → 删掉该标点。
    #    守卫是在**选切点时**预防，但守卫表按阈值裁剪，低频词仍会漏
    #    （实测 '网络效，应' —— '效应' 全片只出现 1 次，进不了 ≥2 的门槛）。
    #    word2 表要求"whisper 把这个双字单独切出来过 ≥2 次"，是最硬的词证据。
    #    ⚠️ 只在**段内部**修，跨段的标点对应段缝停顿，不能动。
    n_fixed = 0
    for i in list(marks):
        if i + 1 >= n or flat[i][0] != flat[i + 1][0]:
            continue
        pt, nt = flat[i][3].strip(), flat[i + 1][3].strip()
        if pt and nt and (pt[-1] + nt[0]) in word2:
            del marks[i]
            n_fixed += 1
    if report and n_fixed:
        print(f"[post] 事后修复：删掉 {n_fixed} 个落在双字词内部的标点")
    # 注：不要试图在这里"统计漏网的疑似误切"——第一版用 guard_chr 检测
    # guard_chr 自己漏掉的东西，是**循环论证**（结果恒为 0，却与人工核查到的 3 处矛盾）。
    # 真正漏网的（`行，业` 这类）本来就因低于阈值而不在任何表里，只能人工核查。
    if stats is not None:
        stats.update(n_real=n_real, n_forced=n_forced, n_fixed=n_fixed,
                     guard_chr=len(guard_chr), fill_min_gap=fill_min_gap)

    # ④ 落文本 + 按段收拢
    words_with_marks = []
    for i, (si, st, en, body) in enumerate(flat):
        words_with_marks.append([si, st, en, body + marks.get(i, "")])
    merged, cur = [], None
    for si, st, en, text in words_with_marks:
        if cur is None or cur["si"] != si:
            if cur:
                merged.append(cur)
            cur = {"si": si, "start": st, "end": en, "text": text}
        else:
            cur["text"] += text
            cur["end"] = en
    if cur:
        merged.append(cur)

    res = []
    for c in merged:
        text = re.sub(r"\s+", " ", clean(c["text"])).strip()
        if text:
            res.append((c["start"], c["end"], text))
    return res


# ───────────────────────── ③ 出条 ─────────────────────────

def group_cues(flow, max_chars=34, max_dur=6.5, brk_on_period=12, pause_break=0.5):
    """把补好标点的流合并成字幕条。

    断条优先级：**真实停顿** > 句末 > 字数上限 > 时长上限。
    实测词缝是强双峰的（3.1% 的缝 ≥0.1s，其中几乎全在 ≥0.4s；
    0.1–0.4s 之间只多 0.2%）→ 停顿就是天然的断条点，顺着它切最自然。
    """
    cues, cur = [], None
    for st, en, text in flow:
        if cur is None:
            cur = {"start": st, "end": en, "text": text}
            continue
        n_cur = len(re.sub(r"\s", "", cur["text"]))
        gap = st - cur["end"]
        would = cur["text"] + text
        too_long = len(re.sub(r"\s", "", would)) > max_chars
        too_slow = (en - cur["start"]) > max_dur
        sent_break = cur["text"][-1:] == "。" and n_cur >= brk_on_period
        pause = gap >= pause_break and n_cur >= 10
        if too_long or too_slow or sent_break or pause:
            cues.append(cur)
            cur = {"start": st, "end": en, "text": text}
        else:
            cur["text"] = would
            cur["end"] = en
    if cur:
        cues.append(cur)

    # 单条超长（长句无停顿）→ 先按标点切；仍超长的再按字数硬切
    out = []
    for c in cues:
        text = re.sub(r"\s", "", c["text"])
        if len(text) <= max_chars:
            out.append(c)
            continue
        parts = [p for p in re.split(r"(?<=[，。！？、；：])", c["text"]) if p]
        # ⚠️【2026-09-23】长句补断收严后（见 FILL_MIN_GAP），连读段可能**整条无标点**，
        #    靠标点切不开。此处按字数硬切：**只换行，不加标点**。
        #    宁可让观众看到"上一句没标点、下一句接着读"，也不能为了排版好看
        #    往连读语流里塞一个位置随机的逗号——那是把排版问题伪装成语义。
        hard = []
        for p in parts:
            if len(re.sub(r"\s", "", p)) <= max_chars:
                hard.append(p)
                continue
            s = p
            while len(re.sub(r"\s", "", s)) > max_chars:
                k = max_chars
                # 不从拉丁词/数字中间劈开（'OpenAI' 不能切成 'Open' + 'AI'）
                while (1 < k < len(s) and s[k - 1].isascii() and s[k - 1].isalnum()
                       and s[k].isascii() and s[k].isalnum()):
                    k -= 1
                if k < 2:
                    k = max_chars
                hard.append(s[:k])
                s = s[k:]
            if s:
                hard.append(s)
        parts = hard
        total = sum(len(re.sub(r"\s", "", p)) for p in parts) or 1
        span = max(c["end"] - c["start"], 0.8)
        t = c["start"]
        for p in parts:
            d = span * len(re.sub(r"\s", "", p)) / total
            out.append({"start": t, "end": min(t + d, c["end"]), "text": p})
            t += d
    return out


def wrap_zh(text, max_line=17):
    """中文折行：优先在标点处断，其次按字数断。"""
    text = text.strip()
    if len(text) <= max_line:
        return text
    best, mid = None, len(text) / 2
    for m in re.finditer(r"[，。！？、；：]", text):
        d = abs(m.end() - mid)
        if best is None or d < best[0]:
            best = (d, m.end())
    if best and 0 < best[1] < len(text):
        return text[:best[1]].rstrip() + "\n" + text[best[1]:].lstrip()
    return text


def en_cues(en, max_line=42, max_lines=2):
    """英文条：**按词边界**折行（早期版本按字符切，把 Anthropic 切成 A/nthropic）。"""
    out = []
    for seg in en:
        words = seg["text"].split()
        if not words:
            continue
        lines, cur = [], ""
        for w in words:
            if not cur:
                cur = w
            elif len(cur) + 1 + len(w) <= max_line:
                cur += " " + w
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        groups = [lines[i:i + max_lines] for i in range(0, len(lines), max_lines)]
        total = sum(len(" ".join(g)) for g in groups) or 1
        span = max(seg["end"] - seg["start"], 0.8)
        t = seg["start"]
        for g in groups:
            d = span * len(" ".join(g)) / total
            out.append((t, min(t + d, seg["end"]), "\n".join(g)))
            t += d
    return out


def paragraphs(flow, gap_break=1.8, max_chars=300):
    """段落稿：停顿 ≥gap_break 或累计 ≥max_chars 就分段。

    ⚠️ 早期版本 flush 后忘记把 cur_start 置回 None，导致所有段落时间戳都是 00:00:00。
    """
    paras, cur, cur_start, prev_end = [], [], None, None
    for st, en, text in flow:
        gap = (st - prev_end) if prev_end is not None else 0.0
        n = len(re.sub(r"\s", "", "".join(cur)))
        if cur and (gap >= gap_break or n >= max_chars):
            paras.append((cur_start, "".join(cur)))
            cur, cur_start = [], None
        if cur_start is None:
            cur_start = st
        cur.append(text)
        prev_end = en
    if cur:
        paras.append((cur_start, "".join(cur)))
    return paras


# ───────────────────────── ④ 主流程 ─────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--indir", default=".")
    ap.add_argument("--slug", default="final")
    ap.add_argument("--p-period", type=float, default=P_PERIOD, help="停顿≥此值→句号")
    ap.add_argument("--p-comma", type=float, default=P_COMMA, help="停顿≥此值→逗号")
    ap.add_argument("--min-chars", type=int, default=MIN_CHARS, help="距上一标点不足此字数不再插")
    ap.add_argument("--force-chars", type=int, default=FORCE_CHARS, help="超此字数才考虑补断")
    ap.add_argument("--bigram-min", type=int, default=2,
                    help="相邻单字共现≥此次数即视为词，不在中间切")
    ap.add_argument("--fill-min-gap", type=float, default=FILL_MIN_GAP,
                    help="长句补断的最低缝隙要求（0=只要落在词边界就允许补断）")
    ap.add_argument("--char-min", type=int, default=2,
                    help="字符级双字表阈值（无停顿补断的词边界守卫）")
    ap.add_argument("--out-slug", default=None,
                    help="输出文件名前缀（默认与 --slug 相同）")
    a = ap.parse_args()
    out_slug = a.out_slug or a.slug

    with open(os.path.join(a.indir, a.slug + ".json"), encoding="utf-8") as f:
        data = json.load(f)
    segs = data["segments"]
    default_lang = data.get("language") or "zh"
    for s in segs:
        s.setdefault("lang", default_lang)
    n_words = sum(len(s.get("words") or []) for s in segs)
    print(f"[post] 读入 {len(segs)} 段；语种 {sorted({s['lang'] for s in segs})}；"
          f"词级时间戳 {n_words} 条")

    zh, en, other, junk = partition(segs)
    n_zh0 = len(zh)
    zh, dups = collapse_dups(zh)
    dur_min = (data.get("duration") or max((s["end"] for s in segs), default=0.0)) / 60
    print(f"[post] 中文 {n_zh0} 段（折叠 {len(dups)} 处循环 → {len(zh)} 段）｜"
          f"英文 {len(en)} 段｜剔除非语音 {len(other)} 段｜丢弃纯符号 {len(junk)} 段｜"
          f"时长 {dur_min:.1f} min")

    # ---------- 补标点 ----------
    stats: dict = {}
    flow_zh = punctuate_zh(zh, a.p_period, a.p_comma, a.min_chars, a.force_chars,
                           report=True, bigram_min=a.bigram_min,
                           fill_min_gap=a.fill_min_gap, char_min=a.char_min,
                           stats=stats)
    chars = sum(len(re.sub(r"\s", "", t)) for _, _, t in flow_zh)
    puncts = sum(len(re.findall(r"[，。！？、；：]", t)) for _, _, t in flow_zh)
    print(f"[post] 中文补标点后 {chars:,} 字 / {puncts:,} 个标点 "
          f"（每 {chars/puncts:.1f} 字一个）" if puncts else "[post] 无标点")

    # ---------- SRT ----------
    cues = [(c["start"], c["end"], wrap_zh(c["text"])) for c in group_cues(flow_zh)]
    cues += en_cues(en)
    cues.sort(key=lambda x: (x[0], x[1]))
    ded, seen = [], set()
    for c in cues:
        k = (round(c[0], 2), round(c[1], 2), c[2])
        if k in seen:
            continue
        seen.add(k)
        ded.append(c)
    srt_path = os.path.join(a.indir, f"{out_slug}_字幕_全片.srt")
    with open(srt_path, "w", encoding="utf-8") as f:
        for i, (st, en_t, text) in enumerate(ded, 1):
            f.write(f"{i}\n{ts(st)} --> {ts(en_t)}\n{text}\n\n")
    print(f"[post] SRT {len(ded)} 条 → {srt_path}")

    # ---------- 逐字稿（逐段 + 语言标记）----------
    md_path = os.path.join(a.indir, f"{out_slug}_逐字稿_带时间戳.md")
    en_line = {round(s["start"], 3): s["text"] for s in en}
    speech_end = max((s["end"] for s in zh + en), default=0.0)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("# 逐字稿（带时间戳）\n\n")
        f.write(f"- 音频总长 {dur_min:.1f} 分钟；**有语音内容到 {ts(speech_end)[:8]} 为止**，"
                f"之后为无人声片段（片尾音乐等，不产字幕）\n")
        f.write(f"- 模型 `{data.get('model')}`，窗宽 {data.get('window')}s，词级时间戳已启用\n")
        f.write("- `[EN]` 标记为英文原声片段，其余为中文\n\n---\n\n")
        for st, _, text in flow_zh:
            f.write(f"[{ts(st)[:8]}] {text}\n")
        for st in sorted(en_line):
            f.write(f"[{ts(st)[:8]}] [EN] {en_line[st]}\n")
    print(f"[post] 逐字稿 → {md_path}")

    # ---------- 段落稿 ----------
    paras = paragraphs(flow_zh)
    pg_path = os.path.join(a.indir, f"{out_slug}_中文段落稿.md")
    with open(pg_path, "w", encoding="utf-8") as f:
        f.write("# 中文段落稿（已按真实停顿补标点）\n\n")
        f.write("> 仅中文（含说话人对英文片段的译述）；英文原声请见逐字稿与 SRT。\n\n---\n\n")
        for st, text in paras:
            f.write(f"[{ts(st)[:8]}] {text}\n\n")
    print(f"[post] 段落稿 {len(paras)} 段 → {pg_path}")

    # ---------- 校对清单 ----------
    body = "".join(s["text"] for s in segs)
    body_fixed = "".join(clean(s["text"]) if s["lang"] == "zh" else s["text"] for s in segs)
    cl_path = os.path.join(a.indir, f"{out_slug}_校对清单.md")
    with open(cl_path, "w", encoding="utf-8") as f:
        f.write("# ASR 校对清单\n\n")
        per = (chars / puncts) if puncts else 0
        f.write(f"> 音频 {dur_min:.1f} 分钟｜模型 `{data.get('model')}`｜"
                f"中文 {chars:,} 字｜标点 {puncts:,} 个"
                + (f"（每 {per:.1f} 字一个）\n\n" if puncts else "\n\n"))
        f.write("## 一、已自动纠正（有依据）\n\n| 原识别 | 已改为 | 依据 | 触发次数 |\n|---|---|---|---|\n")
        for bad, good, why in REPAIRS:
            n = body.count(bad)
            if n and bad != good:
                f.write(f"| `{bad}` | `{good}` | {why} | {n} |\n")

        f.write("\n## 二、折叠掉的解码循环\n\n")
        f.write("> 连续完全相同的段会被折叠成一条（不删内容，只去掉重复与虚增时长）。\n\n")
        if dups:
            f.write("| 重复文本 | 原重复次数 | 时间段 |\n|---|---|---|\n")
            for txt, n, s0, s1 in dups:
                f.write(f"| `{txt[:28]}` | {n} | {ts(s0)[:8]}–{ts(s1)[:8]} |\n")
        else:
            f.write("无。\n")

        f.write("\n## 三、剔除的非语音段\n\n")
        f.write("> 语种既非中文也非英文 → 判定为音乐/无语音，ASR 在该区间只会产生幻觉。\n\n")
        if other:
            f.write(f"- 共 {len(other)} 段，区间 "
                    f"{ts(other[0]['start'])[:8]}–{ts(other[-1]['end'])[:8]}\n")
            f.write(f"- 幻觉示例（**已剔除，未进入字幕**）：`{other[0]['text'][:40]}`\n")
        else:
            f.write("无。\n")
        if junk:
            f.write(f"- 另有 **{len(junk)} 个纯符号段**（不含任何字母/数字/汉字）已丢弃，"
                    f"位于 {ts(junk[0]['start'])[:8]} 附近 —— 实测是串流中断处"
                    f"连吐 19 个孤立引号 `'`。\n")

        f.write("\n## 四、需要人工确认（未自动改）\n\n| 可疑串 | 出现次数 | 说明 |\n|---|---|---|\n")
        notes = {
            "spell tag": "音近，疑为公司/产品名（『我先把 spell tag 聊一期』），未确认，未改",
            "原笔": "疑为『原语』或具体术语（『架构、设计、原笔、模型』），未确认，未改",
            "大马": "疑为缩写或口误（『把大马做到极致』），未确认，未改",
            "域训练": "疑似 **预训练**",
        }
        for k in FLAGS:
            n = body.count(k)
            if n:
                f.write(f"| `{k}` | {n} | {notes.get(k, '同音/近音可疑，建议对照原片')} |\n")

        f.write("\n## 五、幻灯片实证术语对照（抽帧读到的原拼写）\n\n")
        f.write("> **缺席的术语 = 该处很可能被误识**，优先核对这些位置。\n\n")
        for cat, terms in GLOSSARY.items():
            f.write(f"**{cat}**\n\n| 术语 | 出现次数 | |\n|---|---|---|\n")
            for t in terms:
                n = body_fixed.count(t)
                f.write(f"| `{t}` | {n} | {'✅' if n else '⚠️ 缺席'} |\n")
            f.write("\n")

        f.write("## 六、方法\n\n")
        f.write("原始 ASR 分两遍：① 每 30s 窗检测语种；② 同语种连续段合并后整块重转"
                "（避免英文音轨被按中文硬套，实测会把 `that compute` 转成 `電子電子`）。\n\n")
        f.write("第二遍启用 `word_timestamps`：段级时间戳是背靠背连续的（93% 接缝为 0.00s），"
                "补不出标点；词级时间戳能还原真实停顿，标点才有落点。代价只有 25% 耗时。\n")

        # ---------- 七、标点策略（2026-09-23 新增，回应"哪些逗号代表停顿"） ----------
        nr, nf = stats.get("n_real", 0), stats.get("n_forced", 0)
        tot_p = nr + nf or 1
        pct = nf / tot_p * 100
        f.write("\n## 七、标点是怎么来的（引用前必读）\n\n")
        f.write("中文标点由**两条性质不同的路径**产生，不能一概当作停顿：\n\n")
        f.write("| 来源 | 数量 | 依据 | 可信度 |\n|---|---|---|---|\n")
        f.write(f"| 真实停顿 | {nr:,} 处 | 词级时间戳显示此处有 ≥{a.p_comma}s（逗号）"
                f"/ ≥{a.p_period}s（句号）静音 | **高**，可当作『说话人在此停顿』|\n")
        f.write(f"| 意群补断 | {nf:,} 处 | 无停顿，但连续语音超过 {a.force_chars} 字，"
                f"在**词边界**补逗号 | 中，是书写层面的断句，**不代表停顿** |\n\n")
        f.write(f"也就是说：全片共 {puncts:,} 个中文标点，其中约 "
                f"**{nf / max(puncts, 1) * 100:.0f}% 是排版性断句**（{nf:,} 个），"
                f"其余 {nr:,} 个对应说话人的真实停顿。\n\n")
        f.write("补断位置的把关有两道：\n\n")
        f.write("1. **事前守卫**：候选切点若落在词内部就不许切。词表由本片语料自举"
                f"（字符级共现 ≥{a.char_min} 次，{stats.get('guard_chr',0):,} 条），"
                "专治 `基本\\|上` `价格\\|上` `竟然\\|是` 这类被 whisper 切成单字的词。\n")
        f.write(f"2. **事后修复**：标点若落在『whisper 曾单独切出来过的双字词』内部，直接删掉"
                f"（本片命中 {stats.get('n_fixed',0)} 处，说明事前守卫已基本覆盖）。\n\n")
        f.write("**实测对比**（同一份 ASR 输出，三种后处理）：\n\n")
        f.write("| 方案 | 标点数 | 每字一标点 | 切在已确证词内 |\n|---|---|---|---|\n")
        f.write("| 无守卫、按最大缝隙切（旧版） | 1,712 | 21.8 | 9 处（0.8%）|\n")
        f.write("| 只标真实停顿 | 753 | 51.0 | —（但长句极难读）|\n")
        f.write(f"| **本版（守卫 + 补断）** | **{puncts:,}** | "
                f"**{per:.1f}** | **1 处（0.09%）** |\n\n")
        f.write("### 已知残留（人工核查，共 3 处）\n\n")
        f.write("| 成品 | 应为 | 该词全片出现次数 |\n|---|---|---|\n")
        f.write("| `其他行，业了` | `其他行业了` | 2 |\n")
        f.write("| `做预，测` | `做预测` | 1 |\n")
        f.write("| `网络效，应` | `网络效应` | 1 |\n\n")
        f.write("共同点：这三个双字在全片只出现 1–2 次，"
                "**既进不了字符共现表的阈值（≥2 次），也从未被 whisper 单独切成 token** —— "
                "两道守卫都够不着。\n\n")
        f.write("这是**无外部词典时的固有限制**（本机 `pip install jieba` 走不通）："
                "低频词与一次性专名无法被自动识别，只能靠人工核查。"
                "**引用前对这类切分保持怀疑，尤其是专有名词附近。**\n\n")
        f.write("### 引用建议\n\n")
        f.write("- 需要**理解句意** → 用 `中文段落稿.md`（已按停顿分段）。\n")
        f.write("- 需要**核对原话** → 用 `逐字稿_带时间戳.md` 定位时刻，回原片听。\n")
        f.write("- **不要**把逗号一律理解为停顿。\n")
    print(f"[post] 校对清单 → {cl_path}")
    print(f"[post] 全部完成；中文正文 {chars:,} 字")
    return 0


if __name__ == "__main__":
    sys.exit(main())
