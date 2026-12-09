#!/usr/bin/env python3
"""Build the desktop app for the current OS with PyInstaller.

    python scripts/build.py [--version 2.1.0]

Output (in dist/):
    Windows   MultiMediaMasterPro/            (folder app; CI wraps it in an installer)
    macOS     MultiMediaMasterPro.app         (ad-hoc signed; CI wraps it in a .dmg)
    Linux     MultiMediaMasterPro/            (folder app; CI makes a .tar.gz and AppImage)

FFmpeg: Windows uses the repository's ffmpeg.exe. macOS/Linux use
vendor/ffmpeg/ffmpeg, downloaded by scripts/fetch_ffmpeg.py if missing.
"""

import argparse
import os
import plistlib
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "MultiMediaMasterPro"
BUNDLE_ID = "com.bluepeak.multimediamasterpro"
IS_WIN = os.name == 'nt'
IS_MAC = sys.platform == 'darwin'


def run(cmd, **kw):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT, **kw)


def ffmpeg_binary():
    if IS_WIN:
        path = os.path.join(ROOT, 'ffmpeg.exe')
        with open(path, 'rb') as f:
            if f.read(64).startswith(b'version https://git-lfs'):
                raise SystemExit("ffmpeg.exe is a Git LFS pointer. Run `git lfs pull` first, or "
                                 "`python scripts/fetch_ffmpeg.py --platform windows-x64`.")
        return path
    path = os.path.join(ROOT, 'vendor', 'ffmpeg', 'ffmpeg')
    if not os.path.exists(path):
        run([sys.executable, os.path.join('scripts', 'fetch_ffmpeg.py')])
    return path


def write_version(version):
    """Stamp the release version into the package (read by config.py)."""
    with open(os.path.join(ROOT, 'mediamaster', '_version.py'), 'w') as f:
        f.write(f'"""Written by scripts/build.py."""\n__version__ = "{version}"\n')


def patch_info_plist(app, version):
    """macOS needs usage strings, or it silently denies microphone access."""
    plist_path = os.path.join(app, 'Contents', 'Info.plist')
    with open(plist_path, 'rb') as f:
        info = plistlib.load(f)
    info.update({
        'CFBundleDisplayName': "MultiMedia Master Pro",
        'CFBundleShortVersionString': version,
        'CFBundleVersion': version,
        'NSHighResolutionCapable': True,
        'LSMinimumSystemVersion': '11.0',
        'NSMicrophoneUsageDescription':
            "Records sound from your microphone when you choose to include audio in a "
            "screen recording.",
        'NSAppleEventsUsageDescription': "Opens files and folders you choose to show.",
    })
    with open(plist_path, 'wb') as f:
        plistlib.dump(info, f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--version', default=None, help="version to stamp (default: config.APP_VERSION)")
    args = ap.parse_args()

    sys.path.insert(0, ROOT)
    from mediamaster.core import config            # noqa: E402  (after path setup)
    version = (args.version or config.APP_VERSION).lstrip('v')
    write_version(version)

    ffmpeg = ffmpeg_binary()
    sep = ';' if IS_WIN else ':'
    for d in ('build', 'dist'):
        shutil.rmtree(os.path.join(ROOT, d), ignore_errors=True)

    cmd = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed',
           '--onedir', '--name', NAME,
           '--icon', 'icon.ico',                        # converted to .icns on macOS (Pillow)
           '--add-binary', f"{ffmpeg}{sep}.",
           '--add-data', f"icon.ico{sep}.",
           '--collect-all', 'qtawesome',
           '--hidden-import', 'PyQt5.QtMultimedia',
           '--hidden-import', 'mediamaster._version']
    if IS_WIN:
        cmd += ['--collect-all', 'PyQt5', '--hidden-import', 'PyQt5.QtWinExtras']
    if IS_MAC:
        cmd += ['--osx-bundle-identifier', BUNDLE_ID]
    try:
        run(cmd + ['main.py'])
    finally:
        # The stamp only belongs inside the built app; source runs keep APP_VERSION.
        try:
            os.remove(os.path.join(ROOT, 'mediamaster', '_version.py'))
        except OSError:
            pass

    if IS_MAC:
        app = os.path.join(ROOT, 'dist', f"{NAME}.app")
        patch_info_plist(app, version)
        # Apple Silicon refuses to run unsigned code; an ad-hoc signature is
        # enough for local use (no Apple Developer ID needed).
        run(['codesign', '--force', '--deep', '--sign', '-', app])
    print(f"Built {NAME} {version} in dist/", flush=True)


if __name__ == '__main__':
    main()
