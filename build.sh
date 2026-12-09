#!/usr/bin/env bash
# ============================================================
#  Multi-Media-Master-Pro - macOS / Linux build
#  macOS: dist/MultiMediaMasterPro.app     Linux: dist/MultiMediaMasterPro/
#  FFmpeg for this platform is downloaded to vendor/ffmpeg/ automatically.
# ============================================================
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
echo "[1/2] Installing / checking dependencies..."
"$PY" -m pip install --upgrade pip >/dev/null
"$PY" -m pip install -r requirements.txt pyinstaller pillow

echo "[2/2] Building..."
"$PY" scripts/build.py "$@"
