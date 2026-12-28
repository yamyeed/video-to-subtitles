# video-to-subtitles

[![CI](https://github.com/yamyeed/video-to-subtitles/actions/workflows/ci.yml/badge.svg)](https://github.com/yamyeed/video-to-subtitles/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

把视频/音频转成**可交付级**的字幕（SRT/VTT）与可读稿（逐字稿 / 段落稿 / 复习稿）——面向中文播客、课程录像、会议录屏等长内容，全流程本机完成（Apple Silicon），不上传任何数据。

核心不是"调一次 Whisper"，而是解决真实素材里 ASR 的三类硬问题：

1. **中英混合语种押错** → 分窗语种检测 + 同语种 run 合并重转
2. **中文没有标点**（段级时间戳下 93% 接缝是 0.00s，标点无从落笔）→ 词级时间戳 + 双守卫补标点
3. **专名系统性错认** → 可维护的纠错表 + "术语缺席检测"定位校对点

## 流水线

```mermaid
flowchart LR
    A[视频/音频] --> B{有平台字幕轨?}
    B -- 有 --> C[yt-dlp 抽字幕<br/>B站 ai-zh / YouTube]
    B -- 无 --> D[ffmpeg 抽 16k 音频]
    D --> E[asr_chunked.py<br/>分窗语种检测]
    E --> F[同语种 run 合并重转<br/>mlx-whisper + 词级时间戳]
    F --> G[postprocess.py<br/>补标点 / 去幻觉 / 繁转简]
    C --> H[bili_process.py<br/>单字符合并 / 专名纠错]
    G --> I[SRT + 逐字稿<br/>+ 段落稿 + 校对清单]
    H --> I
    I --> J[人工 spot-check<br/>只核对校对清单标注处]
```

## 脚本一览

| 脚本 | 作用 |
|---|---|
| `scripts/asr_chunked.py` | 分段语种自适应转写：逐 30s 窗检测语种 → 合并同语种 run → 每 run 整块重转（恢复跨窗上下文）。解决混合语种录音被单一语种硬套的问题 |
| `scripts/asr_run.py` | 单次 mlx-whisper 转写（自愈 ffmpeg 断链），支持 `--clip` 局部试跑、`initial_prompt`、幻觉抑制参数 |
| `scripts/postprocess.py` | 后处理主链：语种分区 → 折叠解码循环 → **词级停顿补标点** → 出 SRT（≤2 行 ×17 字）+ 逐字稿 + 段落稿 + 校对清单 |
| `scripts/bili_process.py` | B 站 AI 字幕（ai-zh）整理：单字母拆分合并、专名纠错表、合段、按停顿补标点、去口水词 |
| `scripts/process_transcript.py` | 轻量复习稿：繁转简（opencc）+ 按停顿合并段落 |
| `scripts/ffmpeg_shim.sh` | ffmpeg 断链自愈：Homebrew 升级底层库后 soname 失配，自动在 Cellar 里找旧版挂软链（不改系统文件） |
| `scripts/transcribe.sh` | 一条龙：直链下载（aria2 多线程）→ 抽音频 → 转写 → 复习稿 |

## 三个关键工程决策

### 1. 混合语种必须自己分窗，whisper 的整段检测必然押错

whisper 的语种检测是"整段音频取一次"。中英交替的录像里，强制 `zh` 会把英文按同音硬套成汉字（`Anthropic and OpenAI` → `安卓公司`），强制 `en` 会把中文段落译坏。解法：逐 30s 窗转写读回 `language`，把连续同语种的窗合并成 run，每个 run 用其语种整块重转一次——语种正确，且恢复了跨窗上下文。

### 2. 中文标点必须用词级时间戳，且"没有声学证据就不下笔"

段级时间戳下 93% 的段间接缝是 0.00s（whisper 把连续语音切成背靠背的 2s 段），4 万字的转写只有 90 个标点。开 `word_timestamps` 后真实停顿（3.22s / 2.68s…）立刻可见，代价仅 25% 耗时。

但停顿信号很稀疏（词缝 ≥0.1s 的仅 ~3%），长句仍无标点。补断策略：

- **两道守卫**防切错位置：token 级双字词表 + 字符级共现表（全部由本片语料自举，不依赖外部词典），`基本|上` `网络效|应` 这类被切成单字的词不会被劈开
- **无停顿时的补断是意群切分，不是停顿标记**——校对清单里明确标注两者的比例与可信度，宁可留长句也不给会让人读歪的假标点

同一份 ASR 输出、三种后处理的实测对比（6 万字级素材）：

| 方案 | 标点密度 | 切在已确证词内 |
|---|---|---|
| 无守卫、按最大缝隙切 | 每 21.8 字一个 | 9 处 |
| 只标真实停顿 | 每 51 字一个 | 0（但长句不可读） |
| 守卫 + 补断（本方案） | 每 28 字一个 | 1 处（0.09%） |

### 3. 专名纠错靠"证据分级"，而非盲目替换

- `REPAIRS`：只收有画面/原文可对照的高置信项，每条注明依据
- `FLAGS`：拿不准的只标记不自动改，进校对清单供人工确认
- 术语缺席检测：若某专名在转写里出现 0 次，说明该处被误识 → 直接定位校对点

每个转写任务自动产出**校对清单**（自动纠正项 / 折叠的解码循环 / 剔除的音乐段幻觉 / 待人工确认项），人工只需核对清单标注处，不用通读全文。

## 快速开始

```bash
# 依赖（macOS + Apple Silicon）
brew install ffmpeg aria2
python3 -m venv .whisper-venv && .whisper-venv/bin/pip install -r requirements.txt

# 一条龙：视频直链 → 复习稿
bash scripts/transcribe.sh "https://example.com/video.mp4" myvideo

# 或分步：混合语种转写（词级时间戳）
python3 scripts/asr_chunked.py audio.flac final --word-timestamps

# 后处理：SRT + 逐字稿 + 段落稿 + 校对清单
python3 scripts/postprocess.py --indir . --slug final
```

模型默认 `mlx-community/whisper-medium`（可通过 `--model` 更换；国内环境可设 `HF_ENDPOINT=https://hf-mirror.com`）。

## 适用边界

- 面向**长内容中文（含英文插段）**语音；纯英文素材用标准 whisper 管线即可
- 平台自带字幕轨（B 站 ai-zh、YouTube）质量高于 ASR 时优先抽字幕轨，`bili_process.py` 负责其专名错认后处理
- 无外部词典时，低频词与一次性专名的误切无法被守卫覆盖（校对清单会如实标注），需人工核对

## 测试 / Tests

后处理与字幕整理逻辑（分区、折叠重复、专名纠错、标点守卫、单字符合并、口水词过滤、SRT 折行与分条）提供无 Whisper / ffmpeg 依赖的纯 Python 单元测试，并由 GitHub Actions 自动验证：

```bash
pip install pytest opencc-python-reimplemented
pytest tests/ -v
```

## License

[MIT](LICENSE)
