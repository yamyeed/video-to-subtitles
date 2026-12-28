"""Unit tests for the pure-Python post-processing pipeline (no Whisper/ffmpeg required)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bili_process
import postprocess
import process_transcript


# ── postprocess.py ──────────────────────────────────────────────────────────

def test_ts_formatting_and_rollover():
    assert postprocess.ts(-1.0) == "00:00:00,000"
    assert postprocess.ts(3661.234) == "01:01:01,234"
    assert postprocess.ts(59.9996) == "00:01:00,000"
    assert postprocess.ts(12.5, sep=".") == "00:00:12.500"


def test_partition_separates_langs_and_drops_junk():
    segs = [
        {"start": 0.0, "end": 1.0, "text": "你好世界", "lang": "zh"},
        {"start": 1.0, "end": 2.0, "text": "Hello world", "lang": "en"},
        {"start": 2.0, "end": 3.0, "text": "Musik", "lang": "nn"},
        {"start": 3.0, "end": 4.0, "text": "'''", "lang": "zh"},
        {"start": 4.0, "end": 5.0, "text": "   ", "lang": "en"},
    ]
    zh, en, other, junk = postprocess.partition(segs)
    assert len(zh) == 1 and zh[0]["text"] == "你好世界"
    assert len(en) == 1 and en[0]["text"] == "Hello world"
    assert len(other) == 1 and other[0]["lang"] == "nn"
    assert len(junk) == 1 and junk[0]["text"] == "'''"


def test_collapse_dups_only_folds_runs_of_three_or_more():
    stream = [
        {"start": 0.0, "end": 0.5, "text": "好的"},
        {"start": 0.5, "end": 1.0, "text": "好的"},
        {"start": 1.0, "end": 1.5, "text": "这个是"},
        {"start": 1.5, "end": 2.0, "text": "这个是"},
        {"start": 2.0, "end": 2.5, "text": "这个是"},
        {"start": 2.5, "end": 3.0, "text": "这个是"},
    ]
    out, runs = postprocess.collapse_dups(stream, min_run=3)
    assert [x["text"] for x in out] == ["好的", "好的", "这个是"]
    assert runs == [("这个是", 4, 1.0, 3.0)]


def test_repair_and_normalize_punct():
    assert postprocess.repair("Isopic 和 PurpleLuxity 的模型成") == "Anthropic 和 Perplexity 的模型层"
    assert postprocess.repair("什幺时候怎幺做") == "什么时候怎么做"
    assert postprocess.normalize_punct("没关系,震荡1,000次") == "没关系，震荡1,000次"
    assert postprocess.normalize_punct("另外,，OpenAI。，继续...") == "另外，OpenAI。继续..."


def test_guards_prevent_mid_word_and_latin_splits():
    # Single-char tokens forming "基本" repeatedly across boundaries
    flat = [
        [0, 0.0, 0.1, "基"], [0, 0.1, 0.2, "本"], [0, 0.2, 0.3, "上"],
        [0, 0.3, 0.4, "基"], [0, 0.4, 0.5, "本"], [0, 0.5, 0.6, "上"],
        [0, 0.6, 0.7, "基"], [0, 0.7, 0.8, "本"], [0, 0.8, 0.9, "上"],
        [0, 0.9, 1.0, "网络"], [0, 1.0, 1.1, "网络"],
    ]
    bigram = postprocess.build_bigram_guard(flat, min_count=3)
    char_g = postprocess.build_char_guard(flat, min_count=3)
    word2 = postprocess.build_word2_set(flat, min_count=2)
    assert "基本" in bigram
    assert "本上" in char_g
    assert "网络" in word2
    assert postprocess._split_ok(bigram, "基", "本", guard_chr=char_g) is False
    assert postprocess._split_ok(bigram, "基本", "上", guard_chr=char_g) is False
    assert postprocess._split_ok(bigram, "floating", "house", guard_chr=char_g) is False
    assert postprocess._split_ok(bigram, "4", "个月", guard_chr=char_g) is False
    assert postprocess._split_ok(bigram, "开始", "了", guard_chr=char_g) is False


def test_punctuate_zh_uses_real_word_pauses():
    zh = [{
        "start": 0.0,
        "end": 5.0,
        "text": "今天我们讨论语音转写明天继续测试",
        "words": [
            {"word": "今天", "start": 0.0, "end": 0.4},
            {"word": "我们", "start": 0.4, "end": 0.8},
            {"word": "讨论", "start": 0.8, "end": 1.2},
            {"word": "语音", "start": 1.2, "end": 1.6},
            {"word": "转写", "start": 1.6, "end": 2.0},
            {"word": "明天", "start": 3.2, "end": 3.6},  # 1.2s pause -> period
            {"word": "继续", "start": 3.6, "end": 4.0},
            {"word": "测试", "start": 4.0, "end": 4.4},
        ],
    }]
    res = postprocess.punctuate_zh(zh)
    assert len(res) == 1
    assert "。" in res[0][2]


def test_wrap_zh_and_group_cues_and_en_cues():
    wrapped = postprocess.wrap_zh("这是第一句很长的话，这是第二句很长的话。", max_line=12)
    assert "\n" in wrapped
    cues = postprocess.group_cues([(0.0, 2.0, "a" * 20 + "，" + "b" * 25)], max_chars=25)
    assert len(cues) >= 2
    en = postprocess.en_cues([{"start": 0.0, "end": 4.0, "text": "Anthropic and OpenAI discuss evaluation benchmarks today"}])
    assert all("A\nnthropic" not in c[2] for c in en)


# ── bili_process.py ─────────────────────────────────────────────────────────

def test_bili_process_helpers(tmp_path):
    assert bili_process.to_secs("01:02:03,500") == 3723.5
    assert bili_process.fmt(125) == "02:05"
    assert bili_process.join_single_letters("f d e 和 a p i") == "fde 和 api"
    assert bili_process.normalize("f d e 用 cloud code 接 m c p") == "FDE用Claude Code接MCP"
    assert bili_process.drop_fillers("嗯，那个那个，我觉得行呃") == "我觉得行"
    # Standalone boundary check: does not corrupt adjacent CJK tokens unexpectedly
    assert bili_process.drop_fillers("就是说，好。") == "好。"

    srt = tmp_path / "demo.srt"
    srt.write_text(
        "\ufeff1\n00:00:01,000 --> 00:00:03,000\n你好 f d e\n\n"
        "2\n00:00:04,500 --> 00:00:06,000\n用 cloud code\n",
        encoding="utf-8",
    )
    segs = bili_process.parse_srt(str(srt))
    assert len(segs) == 2 and segs[0][0] == 1.0


# ── process_transcript.py ───────────────────────────────────────────────────

def test_process_transcript_helpers(tmp_path):
    assert process_transcript.hms(65) == "01:05"
    assert process_transcript.hms(3665) == "01:01:05"
    assert process_transcript.is_pure_filler("嗯，") is True
    assert process_transcript.is_pure_filler("你好") is False
    assert process_transcript.clean_text("那个 就是说 你好 啊") == "你好啊"

    srt = tmp_path / "sample.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\n嗯\n\n"
        "2\n00:00:01,200 --> 00:00:02,000\n第一句话\n\n"
        "3\n00:00:05,000 --> 00:00:06,000\n第二句话\n",
        encoding="utf-8",
    )
    segs = process_transcript.parse_srt(str(srt))
    paras = process_transcript.group(segs)
    assert len(paras) == 2
    assert paras[0][1] == "第一句话"
    assert paras[1][1] == "第二句话"
