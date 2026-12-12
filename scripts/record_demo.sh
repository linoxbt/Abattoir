#!/usr/bin/env bash
# Record the demo video end to end against a live deployment, as one real-time take.
#
#   scripts/record_demo.sh <base-url> <out-dir>
#
# Starts a virtual display (Xvfb), runs scripts/record_demo.js on it (headed Chromium, LibreOffice Calc
# and an MCP client, filmed with ffmpeg x11grab), then scripts/assemble_demo.py burns in the captions.
# Needs: node + playwright, Xvfb, xdotool, LibreOffice, ffmpeg (libx264, libass).
set -euo pipefail
BASE=${1:?usage: record_demo.sh <base-url> <out-dir>}
OUT=${2:?usage: record_demo.sh <base-url> <out-dir>}
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)

export DISPLAY=${DEMO_DISPLAY:-:97}
Xvfb "$DISPLAY" -screen 0 1920x1080x24 -nolisten tcp >/dev/null 2>&1 &
XVFB=$!
trap 'kill "$XVFB" 2>/dev/null || true' EXIT
sleep 1

# A throwaway LibreOffice profile, so no user settings leak into the recording.
export HOME="$OUT/.profile"
mkdir -p "$HOME"
node "$HERE/record_demo.js" "$BASE" "$OUT"
python3 "$HERE/assemble_demo.py" "$OUT"
