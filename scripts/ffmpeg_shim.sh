#!/usr/bin/env bash
# ============================================================
# ffmpeg 断链自愈（Homebrew 升级底层库后 ffmpeg 起不来）
# ------------------------------------------------------------
# 背景（2026-09-14 实测）：
#   Homebrew 把 x265 从 4.2 升到 4.3，soname 从 libx265.216.dylib
#   变成 libx265.217.dylib，但 ffmpeg 二进制仍写死要 216
#   -> dyld: Library not loaded: .../libx265.216.dylib
#   -> ffmpeg / ffprobe 全废（任何命令都挂，与视频内容无关）
#
# 本脚本做的事：
#   1. 检测 ffmpeg 是否跑得起来
#   2. 跑不起来时，用 otool 找出所有缺失的依赖
#   3. 从缺失路径直接推导公式目录（/opt/homebrew/opt/x265/lib/x
#      -> /opt/homebrew/Cellar/x265/*/lib/x），在旧版本里找同名文件
#   4. 在 .ffmpeg-libshim/ 建软链，靠 DYLD_FALLBACK_LIBRARY_PATH 生效
#   5. 复测；成功后导出 FFMPEG_OK=1
#
# 【不改动你的系统】：只在本目录建软链 + 设置进程内环境变量，
#   不碰 /opt/homebrew 下任何文件。关掉终端即失效，需要时重跑。
#
# 用法：
#   source ffmpeg_shim.sh          # 设置环境（供其它脚本用）
#   bash   ffmpeg_shim.sh          # 诊断 + 修复 + 打印结果
#   bash   ffmpeg_shim.sh --fix    # 额外打印【永久修复】命令
# ============================================================
set -uo pipefail   # 注意：不用 -e，避免 ffmpeg abort 直接中断脚本

WORK="${WORK:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)}"
SHIM="$WORK/.ffmpeg-libshim"
CELLAR="${CELLAR:-/opt/homebrew/Cellar}"
OPT="${OPT:-/opt/homebrew/opt}"

FFMPEG="$(command -v ffmpeg 2>/dev/null || { [ -x /opt/homebrew/bin/ffmpeg ] && echo /opt/homebrew/bin/ffmpeg; })"
FFPROBE="$(command -v ffprobe 2>/dev/null || { [ -x /opt/homebrew/bin/ffprobe ] && echo /opt/homebrew/bin/ffprobe; })"

_die() { return 1 2>/dev/null || exit 1; }

if [ -z "$FFMPEG" ]; then
  echo "ffmpeg-shim: ❌ 找不到 ffmpeg（不在 PATH，也不在 /opt/homebrew/bin）"
  echo "             先装：brew install ffmpeg"
  _die
fi

# ffmpeg 断链时会 abort（Abort trap:6），bash 会把信号死亡打印到 stderr。
# 实测：套一层 sh -c + 重定向可以干净吞掉（直接跑 / 套 bash 都不行）。
# ⚠️ 坑：macOS 的 sh 会【剥离 DYLD_* 环境变量】，所以在 sh 内部必须用 env 显式传回，
#    否则 shim 失效（表现为"挂了软链却说 ABI 不兼容"）。
_ok() {
  if [ -n "${DYLD_FALLBACK_LIBRARY_PATH:-}" ]; then
    sh -c 'env DYLD_FALLBACK_LIBRARY_PATH="$1" "$2" -version >/dev/null 2>&1' \
       _ "$DYLD_FALLBACK_LIBRARY_PATH" "$FFMPEG" 2>/dev/null
  else
    sh -c '"$1" -version >/dev/null 2>&1' _ "$FFMPEG" 2>/dev/null
  fi
}

# 用 otool 静默地先查依赖完整性（不触发 ffmpeg，也就没有 Abort 噪音）
_missing_deps() {
  otool -L "$FFMPEG" 2>/dev/null | tail -n +2 | awk '{print $1}' \
    | grep '^/opt/homebrew' | while read -r l; do [ -e "$l" ] || echo "$l"; done
}

MISSING="$(_missing_deps)"

if [ -z "$MISSING" ]; then
  # 依赖齐全 —— 这时才真跑一次做终检
  if _ok; then
    VER="$("$FFMPEG" -version 2>/dev/null | head -1 | awk '{print $3}')"
    echo "ffmpeg-shim: ✅ ffmpeg 正常（$VER），依赖完整，无需修复"
    export FFMPEG FFPROBE FFMPEG_OK=1
    return 0 2>/dev/null || exit 0
  fi
  echo "ffmpeg-shim: ⚠️ 依赖都在，但 ffmpeg 仍跑不起来 —— 可能是 ABI 或别的原因。"
  echo "             建议直接：brew reinstall ffmpeg"
  _ok || true
  _die
fi

echo "ffmpeg-shim: ⚠️ 检测到依赖断链，开始修复…"
echo "ffmpeg-shim: 缺失依赖："
printf '%s\n' "$MISSING" | sed 's/^/    /'

mkdir -p "$SHIM"
CNT=0
for lib in $MISSING; do
  base="$(basename "$lib")"                    # libx265.216.dylib
  # 从路径推导公式名：/opt/homebrew/opt/<formula>/lib/<file>
  # 注意：BSD sed 不支持 \Q\E，用参数展开更稳
  formula="${lib#"$OPT"/}"                     # x265/lib/libx265.216.dylib
  formula="${formula%%/*}"                     # x265
  stem="$(printf '%s' "$base" | sed -E 's/\.[0-9]+\.dylib$//')"   # libx265
  cand=""

  # ① 该公式的旧版本里，是否有完全同名的 soname（最安全）
  for d in "$CELLAR/$formula"/*/lib; do
    [ -f "$d/$base" ] && cand="$d/$base" && break
  done

  # ② 退一步：同公式现版本的同类库（版本号不同，ABI 需实测）
  if [ -z "$cand" ]; then
    for d in "$CELLAR/$formula"/*/lib; do
      [ -f "$d/$stem.dylib" ] && cand="$d/$stem.dylib" && break
    done
  fi
  if [ -z "$cand" ]; then
    for f in "$CELLAR/$formula"/*/lib/"$stem".*.dylib; do
      [ -f "$f" ] && cand="$f"
    done
  fi

  # ③ 兜底：全 Cellar 按文件名 glob（比 find 轻，沙箱里 find 会被杀）
  if [ -z "$cand" ]; then
    for f in "$CELLAR"/*/*/lib/"$base"; do
      [ -f "$f" ] && cand="$f" && break
    done
  fi

  if [ -n "$cand" ]; then
    ln -sf "$cand" "$SHIM/$base"
    if [ "$(basename "$cand")" = "$base" ]; then
      echo "ffmpeg-shim:   $base  <-  $cand   （同名，安全）"
    else
      echo "ffmpeg-shim:   $base  ~>  $cand   （版本不同，将实测验证）"
    fi
    CNT=$((CNT+1))
  else
    echo "ffmpeg-shim:   ❌ $base —— 在 $CELLAR/$formula 下找不到可替代文件"
  fi
done

export DYLD_FALLBACK_LIBRARY_PATH="$SHIM${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}"

if _ok; then
  echo "ffmpeg-shim: ✅ 修复成功（已挂 $CNT 个软链）"
  echo "             ffmpeg $("$FFMPEG" -version 2>/dev/null | head -1 | awk '{print $3}')"
  echo "             shim 目录：$SHIM  —— 进程内生效，未改动系统任何文件"
  export FFMPEG FFPROBE FFMPEG_OK=1
else
  echo "ffmpeg-shim: ❌ 挂 shim 后仍失败 —— 大概率 ABI 不兼容。"
  echo "             永久修复：brew reinstall ffmpeg"
  _die
fi

# --- 可选：打印永久修复命令 ---
if [ "${1:-}" = "--fix" ]; then
  echo
  echo "想把修复固化（对所有终端 / 所有脚本生效），三种办法："
  echo
  echo "  A) 推荐 —— 让 Homebrew 用新 x265 重建 ffmpeg（最彻底）："
  echo "       brew reinstall ffmpeg"
  echo
  echo "  B) 只补软链（秒级、可回退；但 brew 再升级可能又失效）："
  for lib in $MISSING; do
    base="$(basename "$lib")"
    formula="${lib#"$OPT"/}"; formula="${formula%%/*}"
    for d in "$CELLAR/$formula"/*/lib; do
      if [ -f "$d/$base" ]; then
        echo "       ln -sf \"$d/$base\" \"$OPT/$formula/lib/$base\""
        break
      fi
    done
  done
  echo
  echo "  C) 不动系统 —— 用之前先 source 本脚本（当前方案）："
  echo "       source \"$WORK/ffmpeg_shim.sh\""
fi
