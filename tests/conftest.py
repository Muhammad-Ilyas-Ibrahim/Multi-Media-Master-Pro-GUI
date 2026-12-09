"""Shared test setup.

* Settings are redirected to a temporary folder, so tests never touch the
  real user's preferences.
* Qt runs headless (offscreen) so tests work on CI machines without a display.
* Small media files are generated with FFmpeg itself (lavfi test sources).
"""

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@pytest.fixture(scope='session', autouse=True)
def isolated_settings(tmp_path_factory):
    home = tmp_path_factory.mktemp('config')
    os.environ['APPDATA'] = str(home)
    os.environ['XDG_CONFIG_HOME'] = str(home)
    yield home


@pytest.fixture(scope='session')
def qapp():
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(scope='session')
def ffmpeg():
    from mediamaster.core import config
    if not config.ffmpeg_available():
        pytest.skip("FFmpeg not available (run scripts/fetch_ffmpeg.py)")
    return config.FFMPEG


def _make(ffmpeg, path, args):
    subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', *args, '-y', str(path)],
                   check=True)
    return str(path)


@pytest.fixture(scope='session')
def media_dir(ffmpeg, tmp_path_factory):
    d = tmp_path_factory.mktemp('media')
    _make(ffmpeg, d / 'clip.mp4', ['-f', 'lavfi', '-i', 'testsrc2=s=320x240:r=25',
                                   '-f', 'lavfi', '-i', 'sine=f=440', '-t', '4',
                                   '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                                   '-shortest'])
    _make(ffmpeg, d / 'tone.wav', ['-f', 'lavfi', '-i', 'sine=f=330:d=3'])
    _make(ffmpeg, d / 'tone.mp3', ['-f', 'lavfi', '-i', 'sine=f=330:d=3', '-c:a', 'libmp3lame',
                                   '-b:a', '256k'])
    _make(ffmpeg, d / 'pic.png', ['-f', 'lavfi', '-i', 'testsrc2=s=320x240', '-frames:v', '1'])
    return d
