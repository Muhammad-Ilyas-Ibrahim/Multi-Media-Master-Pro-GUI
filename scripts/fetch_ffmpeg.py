#!/usr/bin/env python3
"""Download a static FFmpeg build for a platform into vendor/ffmpeg/.

The Windows build ships in the repository (ffmpeg.exe, via Git LFS). macOS
and Linux can't use it, so this script fetches a matching static build:

    linux-x64      FFmpeg-Builds (BtbN) static GPL, newest stable release branch
    linux-arm64    same, arm64
    macos-arm64    ffmpeg.martin-riedl.de static release (Apple Silicon, signed)
    macos-x64      ffmpeg.martin-riedl.de static release (Intel, signed)
    windows-x64    FFmpeg-Builds static GPL (optional: replaces the repo's ffmpeg.exe)

Every download is checked against the SHA-256 checksum its publisher posts.
After unpacking, the binary is asked for its encoders (when it can run on this
machine) to make sure the codecs the app relies on are present.

Usage:
    python scripts/fetch_ffmpeg.py                 # for the current machine
    python scripts/fetch_ffmpeg.py --platform macos-arm64 --out some/dir
Set GITHUB_TOKEN to avoid GitHub API rate limits in CI.
"""

import argparse
import hashlib
import io
import json
import os
import platform
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BTBN_API = "https://api.github.com/repos/FFmpeg-Builds/FFmpeg-Builds/releases/tags/latest"
RIEDL = "https://ffmpeg.martin-riedl.de/redirect/latest/macos/{arch}/release/ffmpeg.zip"

# Encoders the app uses; a build without them is rejected.
REQUIRED_ENCODERS = ('libx264', 'aac', 'libmp3lame', 'libopus', 'libvorbis', 'libvpx-vp9', 'flac')

USER_AGENT = "MultiMediaMasterPro-build/1.0"


def log(msg):
    print(f"[fetch_ffmpeg] {msg}", flush=True)


def current_platform():
    machine = platform.machine().lower()
    arm = machine in ('arm64', 'aarch64')
    if sys.platform == 'darwin':
        return 'macos-arm64' if arm else 'macos-x64'
    if os.name == 'nt':
        return 'windows-x64'
    return 'linux-arm64' if arm else 'linux-x64'


def http_get(url, accept=None):
    headers = {'User-Agent': USER_AGENT}
    if accept:
        headers['Accept'] = accept
    token = os.environ.get('GITHUB_TOKEN')
    if token and 'api.github.com' in url:
        headers['Authorization'] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.read()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ sources #
def btbn_asset(target):
    """Pick the newest stable-branch static GPL asset for a BtbN target
    ('linux64', 'linuxarm64', 'win64'); fall back to master."""
    release = json.loads(http_get(BTBN_API, 'application/vnd.github+json'))
    assets = {a['name']: a['browser_download_url'] for a in release.get('assets', [])}
    ext = 'zip' if target.startswith('win') else 'tar.xz'
    stable = re.compile(rf"^ffmpeg-n(\d+)\.(\d+)-latest-{target}-gpl-\d+\.\d+\.{re.escape(ext)}$")
    best = None
    for name in assets:
        m = stable.match(name)
        if m and (best is None or (int(m.group(1)), int(m.group(2))) > best[0]):
            best = ((int(m.group(1)), int(m.group(2))), name)
    name = best[1] if best else f"ffmpeg-master-latest-{target}-gpl.{ext}"
    if name not in assets:
        raise SystemExit(f"No FFmpeg build named {name} in the latest FFmpeg-Builds release.")
    checksums = {}
    if 'checksums.sha256' in assets:
        for line in http_get(assets['checksums.sha256']).decode().splitlines():
            parts = line.split()
            if len(parts) == 2:
                checksums[parts[1].lstrip('*')] = parts[0].lower()
    return name, assets[name], checksums.get(name)


def fetch_btbn(target, exe_name):
    name, url, expected = btbn_asset(target)
    log(f"downloading {name}")
    data = http_get(url)
    verify(data, expected, name)
    if name.endswith('.zip'):
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            member = next(n for n in zf.namelist() if n.endswith(f"/bin/{exe_name}"))
            return zf.read(member), name
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:xz') as tf:
        member = next(m for m in tf.getmembers() if m.name.endswith(f"/bin/{exe_name}"))
        return tf.extractfile(member).read(), name


def fetch_riedl(arch):
    url = RIEDL.format(arch=arch)
    log(f"downloading {url}")
    data = http_get(url)
    expected = None
    try:
        text = http_get(url + '.sha256').decode('utf-8', 'replace')
        m = re.search(r'\b([0-9a-fA-F]{64})\b', text)
        expected = m.group(1).lower() if m else None
    except Exception as e:                       # the checksum file is optional
        log(f"no checksum file published ({e}); continuing without one")
    verify(data, expected, f"macos-{arch} ffmpeg.zip")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        member = next(n for n in zf.namelist()
                      if os.path.basename(n) == 'ffmpeg' and not n.endswith('/'))
        return zf.read(member), f"martin-riedl macos/{arch} release"


def verify(data, expected, label):
    actual = sha256(data)
    if expected:
        if actual != expected:
            raise SystemExit(f"Checksum mismatch for {label}:\n  expected {expected}\n  got      {actual}")
        log(f"checksum OK ({actual[:16]}…)")
    else:
        log(f"sha256 {actual}  (no published checksum to compare)")


# --------------------------------------------------------------------- main #
def check_binary(path):
    """Print the version and make sure the required encoders exist."""
    try:
        version = subprocess.run([path, '-hide_banner', '-version'], capture_output=True,
                                 text=True, timeout=60).stdout.splitlines()[0]
        encoders = subprocess.run([path, '-hide_banner', '-encoders'], capture_output=True,
                                  text=True, timeout=60).stdout
    except OSError as e:
        log(f"can't run the binary on this machine ({e}); skipping the encoder check")
        return
    log(version)
    missing = [e for e in REQUIRED_ENCODERS if not re.search(rf"\s{re.escape(e)}\s", encoders)]
    if missing:
        raise SystemExit(f"This FFmpeg build lacks required encoders: {', '.join(missing)}")
    hw = [e for e in ('h264_nvenc', 'h264_amf', 'h264_qsv', 'h264_videotoolbox', 'h264_vaapi')
          if re.search(rf"\s{e}\s", encoders)]
    log(f"required encoders present; GPU encoders compiled in: {', '.join(hw) or 'none'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--platform', default=current_platform(),
                    choices=['linux-x64', 'linux-arm64', 'macos-arm64', 'macos-x64', 'windows-x64'])
    ap.add_argument('--out', default=os.path.join(ROOT, 'vendor', 'ffmpeg'))
    ap.add_argument('--force', action='store_true', help="download even if already present")
    args = ap.parse_args()

    exe_name = 'ffmpeg.exe' if args.platform.startswith('windows') else 'ffmpeg'
    dest = os.path.join(args.out, exe_name)
    if os.path.exists(dest) and not args.force:
        log(f"{dest} already exists (use --force to replace)")
        if args.platform == current_platform():
            check_binary(dest)
        return

    if args.platform == 'linux-x64':
        blob, source = fetch_btbn('linux64', exe_name)
    elif args.platform == 'linux-arm64':
        blob, source = fetch_btbn('linuxarm64', exe_name)
    elif args.platform == 'windows-x64':
        blob, source = fetch_btbn('win64', exe_name)
    else:
        blob, source = fetch_riedl('arm64' if args.platform == 'macos-arm64' else 'amd64')

    os.makedirs(args.out, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=args.out)
    with os.fdopen(fd, 'wb') as f:
        f.write(blob)
    os.replace(tmp, dest)
    os.chmod(dest, os.stat(dest).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    with open(os.path.join(args.out, 'SOURCE.txt'), 'w') as f:
        f.write(f"{source}\nsha256 {sha256(blob)}\n")
    log(f"saved {dest} ({len(blob) / 1e6:.1f} MB) from {source}")
    if args.platform == current_platform():
        check_binary(dest)


if __name__ == '__main__':
    main()
