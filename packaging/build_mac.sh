#!/usr/bin/env bash
# Build the VideoHot macOS desktop client (.app bundle + zip [+ optional dmg]).
#
# Usage:
#   ./packaging/build_mac.sh [--include-models] [--skip-tests] [--dmg] [--ffmpeg-dir DIR]
#
# Environment:
#   PYTHON   Python interpreter that has requirements-desktop.txt installed (default: python3)
#
# Output:
#   dist/VideoHot.app
#   release/VideoHot-v<ver>-macOS-<arch>.zip
#   release/VideoHot-v<ver>-macOS-<arch>.dmg   (only with --dmg)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-python3}"
INCLUDE_MODELS=0
SKIP_TESTS=0
MAKE_DMG=0
FFMPEG_DIR=""

while [ $# -gt 0 ]; do
  case "$1" in
    --include-models) INCLUDE_MODELS=1 ;;
    --skip-tests) SKIP_TESTS=1 ;;
    --dmg) MAKE_DMG=1 ;;
    --ffmpeg-dir) FFMPEG_DIR="${2:-}"; shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ "$(uname -s)" != "Darwin" ]; then
  echo "build_mac.sh must run on macOS." >&2
  exit 1
fi

if ! "$PYTHON" -c "import PyInstaller, webview, flask" >/dev/null 2>&1; then
  echo "Missing build dependencies. Run: $PYTHON -m pip install -r requirements-desktop.txt" >&2
  exit 1
fi

VERSION="$("$PYTHON" -c "import sys; sys.path.insert(0, 'webapp'); from app_meta import APP_VERSION; print(APP_VERSION)")"
ARCH="$(uname -m)"
echo "==> Building VideoHot v${VERSION} (macOS ${ARCH})"

if [ "$SKIP_TESTS" -eq 0 ]; then
  echo "==> 1. Privacy audit & tests"
  "$PYTHON" packaging/audit_clean.py
  "$PYTHON" webapp/test_accounts.py
  "$PYTHON" webapp/test_wx_mac.py
  "$PYTHON" webapp/test_phase2_crud_smart.py
  "$PYTHON" webapp/test_intel_and_mcp.py
  "$PYTHON" webapp/test_collector_asr.py
  if command -v node >/dev/null 2>&1; then
    node --test webapp/test_submission.cjs
  fi
fi

echo "==> 2. Generating macOS app icon (packaging/icon.icns)"
"$PYTHON" packaging/make_icns.py

echo "==> 3. Running PyInstaller"
"$PYTHON" -m PyInstaller --noconfirm packaging/videohot-mac.spec

APP="dist/VideoHot.app"
if [ ! -x "$APP/Contents/MacOS/VideoHot" ]; then
  echo "PyInstaller build did not produce $APP/Contents/MacOS/VideoHot" >&2
  exit 1
fi

echo "==> 4. Bundling runtimes into Contents/Resources/runtime (node, ffmpeg, local-asr, models)"
RUNTIME="$APP/Contents/Resources/runtime"
mkdir -p "$RUNTIME/node" "$RUNTIME/ffmpeg" "$RUNTIME/local-asr"

# 4a. Portable node binary for the local ASR daemon
NODE_BIN="$(command -v node || true)"
if [ -n "$NODE_BIN" ] && [ -f "$NODE_BIN" ]; then
  cp -f "$NODE_BIN" "$RUNTIME/node/node"
  chmod +x "$RUNTIME/node/node"
  echo "  Bundled node from $NODE_BIN"
else
  echo "  WARNING: node not found on PATH; offline ASR will require Node.js." >&2
fi

# 4b. ffmpeg + ffprobe (prefer static builds so they run without Homebrew)
is_static_ffmpeg() {
  local bin="$1"
  [ -f "$bin" ] || return 1
  if otool -L "$bin" 2>/dev/null | grep -Eq "/opt/homebrew|/usr/local|@rpath|Cellar"; then
    return 1
  fi
  return 0
}
FF_SRC_DIR=""
if [ -n "$FFMPEG_DIR" ] && [ -x "$FFMPEG_DIR/ffmpeg" ]; then
  FF_SRC_DIR="$FFMPEG_DIR"
else
  SYS_FF="$(command -v ffmpeg || true)"
  if [ -n "$SYS_FF" ] && is_static_ffmpeg "$SYS_FF"; then
    FF_SRC_DIR="$(dirname "$SYS_FF")"
  fi
fi
if [ -z "$FF_SRC_DIR" ]; then
  NPM_REGISTRY="${NPM_REGISTRY:-https://registry.npmmirror.com}"
  PLAT="darwin-${ARCH}"
  if [ "$ARCH" = "x86_64" ]; then PLAT="darwin-x64"; fi
  TMP_FF="$(mktemp -d)"
  if command -v npm >/dev/null 2>&1; then
    echo "  Fetching static ffmpeg/ffprobe via npm (@ffmpeg-installer/${PLAT} + @ffprobe-installer/${PLAT})…"
    if (cd "$TMP_FF" && npm init -y >/dev/null 2>&1 \
        && npm install --no-audit --no-fund --no-save --registry="$NPM_REGISTRY" \
             "@ffmpeg-installer/${PLAT}" "@ffprobe-installer/${PLAT}" >/dev/null 2>&1); then
      FF_BIN="$TMP_FF/node_modules/@ffmpeg-installer/${PLAT}/ffmpeg"
      FP_BIN="$TMP_FF/node_modules/@ffprobe-installer/${PLAT}/ffprobe"
      if [ -x "$FF_BIN" ]; then
        cp -f "$FF_BIN" "$TMP_FF/ffmpeg"
        if [ -x "$FP_BIN" ]; then cp -f "$FP_BIN" "$TMP_FF/ffprobe"; else echo "  WARNING: ffprobe package did not contain a binary." >&2; fi
        FF_SRC_DIR="$TMP_FF"
      fi
    fi
  fi
  if [ -z "$FF_SRC_DIR" ]; then
    echo "  WARNING: could not fetch static ffmpeg; set --ffmpeg-dir DIR or install via 'brew install ffmpeg'." >&2
  fi
fi
if [ -n "$FF_SRC_DIR" ] && [ -x "$FF_SRC_DIR/ffmpeg" ]; then
  cp -f "$FF_SRC_DIR/ffmpeg" "$RUNTIME/ffmpeg/ffmpeg"
  chmod +x "$RUNTIME/ffmpeg/ffmpeg"
  if [ -x "$FF_SRC_DIR/ffprobe" ]; then
    cp -f "$FF_SRC_DIR/ffprobe" "$RUNTIME/ffmpeg/ffprobe"
    chmod +x "$RUNTIME/ffmpeg/ffprobe"
  else
    echo "  WARNING: ffprobe missing next to ffmpeg ($FF_SRC_DIR)." >&2
  fi
  echo "  Bundled ffmpeg from $FF_SRC_DIR"
fi

# 4c. Clean local ASR Node dependencies (sherpa-onnx + SenseVoice runtime)
cp -f tools/local-asr/package.json "$RUNTIME/local-asr/package.json"
if [ -f tools/local-asr/package-lock.json ]; then
  cp -f tools/local-asr/package-lock.json "$RUNTIME/local-asr/package-lock.json"
fi
if command -v npm >/dev/null 2>&1; then
  if (cd "$RUNTIME/local-asr" && npm ci --omit=dev --no-audit --no-fund >/dev/null 2>&1); then
    echo "  Installed clean local-asr dependencies (npm ci)"
  elif [ -d tools/local-asr/node_modules ]; then
    cp -R tools/local-asr/node_modules "$RUNTIME/local-asr/node_modules"
    echo "  Copied local-asr node_modules from workspace"
  else
    echo "  WARNING: local-asr dependencies were not bundled." >&2
  fi
else
  echo "  WARNING: npm not found; skipped bundling local-asr dependencies." >&2
fi
# npm creates .bin symlinks that codesign mistakes for bundle subcomponents
rm -rf "$RUNTIME/local-asr/node_modules/.bin"

# 4d. Optional: bundle SenseVoice + Silero VAD models (~230 MB)
if [ "$INCLUDE_MODELS" -eq 1 ]; then
  SRC_DIR="$HOME/.coli/models"
  if [ ! -d "$SRC_DIR" ]; then
    echo "  --include-models requested but $SRC_DIR does not exist (run 'node tools/local-asr/node_modules/@marswave/coli/distribution/source/cli.js' once to fetch models)." >&2
    exit 1
  fi
  mkdir -p "$RUNTIME/models"
  for d in "$SRC_DIR"/sherpa-onnx-sense-voice*; do
    [ -d "$d" ] && cp -R "$d" "$RUNTIME/models/"
  done
  [ -f "$SRC_DIR/silero_vad.onnx" ] && cp -f "$SRC_DIR/silero_vad.onnx" "$RUNTIME/models/"
  if ! ls "$RUNTIME/models"/sherpa-onnx-sense-voice*/model.int8.onnx >/dev/null 2>&1 \
     && ! ls "$RUNTIME/models"/sherpa-onnx-sense-voice*/model.onnx >/dev/null 2>&1; then
    echo "  --include-models: SenseVoice model files not found in $SRC_DIR" >&2
    exit 1
  fi
  echo "  Bundled offline SenseVoice models from $SRC_DIR"
fi

# 4f. WeChat Channels (视频号) engine: wx_channels_download (ltaoo/wx_channels_download, MIT)
mkdir -p "$RUNTIME/wx_mac"
ENGINE_SRC="${VCA_WX_MAC_ENGINE:-$ROOT/tools/wx_mac/wx_video_download}"
if [ -f "$ENGINE_SRC" ]; then
  cp -f "$ENGINE_SRC" "$RUNTIME/wx_mac/wx_video_download"
  chmod +x "$RUNTIME/wx_mac/wx_video_download"
  [ -f "$ROOT/tools/wx_mac/LICENSE" ] && cp -f "$ROOT/tools/wx_mac/LICENSE" "$RUNTIME/wx_mac/LICENSE"
  echo "  Bundled 视频号 engine from $ENGINE_SRC"
else
  echo "  WARNING: wx_video_download not found ($ENGINE_SRC); 视频号 sync will be unavailable." >&2
fi

# 4e. Ad-hoc sign bundled Mach-O tools, then re-sign the whole .app
# (modified after PyInstaller signed it; Contents/Resources is sealed as bundle resources)
echo "==> 5. Ad-hoc signing the .app"
find "$RUNTIME" -type f -print0 | while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q "Mach-O"; then
    codesign --force --sign - "$f" >/dev/null 2>&1 || true
  fi
done
if ! codesign --force --sign - "$APP" >/dev/null 2>&1; then
  echo "  WARNING: codesign failed; Gatekeeper may complain." >&2
fi

echo "==> 6. Packaging release artifact"
mkdir -p release
ZIP="release/VideoHot-v${VERSION}-macOS-${ARCH}.zip"
rm -f "$ZIP"
ditto -c -k --keepParent "$APP" "$ZIP"
echo "  Created: $ZIP"

if [ "$MAKE_DMG" -eq 1 ]; then
  DMG="release/VideoHot-v${VERSION}-macOS-${ARCH}.dmg"
  STAGE="$(mktemp -d)"
  cp -R "$APP" "$STAGE/VideoHot.app"
  ln -s /Applications "$STAGE/Applications"
  rm -f "$DMG"
  hdiutil create -volname "VideoHot" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
  rm -rf "$STAGE"
  echo "  Created: $DMG"
fi

cat <<EOF

Done!
  App:  $ROOT/$APP
  Run:  open "$ROOT/$APP"

First launch from the zip: right-click the app → 打开 (or run
  xattr -dr com.apple.quarantine /Applications/VideoHot.app
after moving it to /Applications).

Notes for macOS:
  - 微信视频号 sync is supported on macOS through the bundled wx_channels_download
    engine (tools/wx_mac/wx_video_download). The first time it starts, macOS asks for
    an administrator password (to trust the local proxy CA and set the system proxy);
    the proxy is restored when the helper stops. Keep desktop WeChat logged in with
    the 「视频号」 window open while syncing.
  - 抖音 / B站 / YouTube collection, radar, local SenseVoice ASR and AI analysis work natively.
EOF
