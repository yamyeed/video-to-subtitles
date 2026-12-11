#!/bin/bash
# 通用：下载视频直链 + 本机 mlx-whisper 转写 + 生成复习稿
# 用法:  bash transcribe.sh "<视频直链>" <名称slug>
# 直链获取：浏览器打开视频 → F12 → Network → 找 .mp4 → 右键 Copy link address
#
# 说明：
#  - 用 aria2 多线程下载，突破单连接限速（需要 Referer 时自行加 --header）
#  - 本地 ffmpeg 抽 16k 单声道 flac
#  - mlx-whisper 在 Apple Silicon 上本地推理（免费/隐私/无需上传）
#  - 用独立 venv 绕开系统 Python 的 PEP 668 保护；HF 镜像加速模型下载
#  - 转写结果手动写 srt/txt/vtt（兼容 mlx_whisper 多版本 API，避开 srt 参数报错）
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORK="${WORK:-$(pwd)}"
URL="$1"
NAME="${2:-video}"

if [ -z "$URL" ]; then
  echo "用法: bash transcribe.sh '<视频直链>' <名称slug>"
  echo "直链获取：浏览器打开视频 → F12 → Network → 找 .mp4 → 右键 Copy link address"
  exit 1
fi
cd "$WORK"

VENV="$WORK/.whisper-venv"
export HF_ENDPOINT="https://hf-mirror.com"

echo "==> [1/5] 确保 aria2 已装（多线程下载）"
brew install aria2 2>/dev/null || true

echo "==> [2/5] 多线程下载 MP4 → $NAME.mp4"
aria2c -x 16 -s 16 -d "$WORK" -o "$NAME.mp4" "$URL"

echo "==> [3/5] 本地抽取音频 16k 单声道 flac → ${NAME}_audio.flac"
ffmpeg -y -i "$NAME.mp4" -vn -ac 1 -ar 16000 -c:a flac "${NAME}_audio.flac"

echo "==> [4/5] 建 venv + 装 mlx-whisper / opencc (HF 镜像，绕开 PEP668)"
[ -d "$VENV" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install --upgrade pip >/dev/null 2>&1
"$VENV/bin/pip" install mlx-whisper opencc-python-reimplemented

echo "==> [5/5] 转写（手动写 srt/txt/vtt）→ 生成复习稿"
"$VENV/bin/python" - "$WORK" "$NAME" <<'PY'
import os, sys, mlx_whisper
work = sys.argv[1]; name = sys.argv[2]
audio = os.path.join(work, name + "_audio.flac")

def fmt_srt_ts(t):
    h=int(t//3600); m=int((t%3600)//60); s=int(t%60); ms=int(round((t-int(t))*1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
def fmt_vtt_ts(t):
    h=int(t//3600); m=int((t%3600)//60); s=int(t%60); ms=int(round((t-int(t))*1000))
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"

result = mlx_whisper.transcribe(
    audio,
    path_or_hf_repo="mlx-community/whisper-medium",
    verbose=True,
)
segs = result.get("segments", [])
text_all = result.get("text", "")
with open(os.path.join(work, name+"_audio.srt"),"w",encoding="utf-8") as f:
    for i,s in enumerate(segs,1):
        f.write(f"{i}\n{fmt_srt_ts(s['start'])} --> {fmt_srt_ts(s['end'])}\n{s['text'].strip()}\n\n")
with open(os.path.join(work, name+"_audio.vtt"),"w",encoding="utf-8") as f:
    f.write("WEBVTT\n\n")
    for i,s in enumerate(segs,1):
        f.write(f"{i}\n{fmt_vtt_ts(s['start'])} --> {fmt_vtt_ts(s['end'])}\n{s['text'].strip()}\n\n")
with open(os.path.join(work, name+"_audio.txt"),"w",encoding="utf-8") as f:
    f.write(text_all.strip()+"\n")
print("✅ 转写完成")
PY

"$VENV/bin/python" "$SCRIPT_DIR/process_transcript.py" "${NAME}_audio.srt"

echo "==> 全部完成。产物：$NAME.mp4 / ${NAME}_audio.flac / ${NAME}_audio.srt/.txt/.vtt / ${NAME}_复习稿.md"
