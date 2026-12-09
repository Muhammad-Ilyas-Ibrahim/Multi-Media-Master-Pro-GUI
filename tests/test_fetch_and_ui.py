"""The FFmpeg fetcher's selection logic (no network) and a UI smoke test."""

import hashlib
import importlib.util
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_fetcher():
    spec = importlib.util.spec_from_file_location(
        'fetch_ffmpeg', os.path.join(ROOT, 'scripts', 'fetch_ffmpeg.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_btbn_picks_newest_stable_branch(monkeypatch):
    fetch = load_fetcher()
    names = ['ffmpeg-master-latest-linux64-gpl.tar.xz',
             'ffmpeg-n8.1-latest-linux64-gpl-8.1.tar.xz',
             'ffmpeg-n9.1-latest-linux64-gpl-9.1.tar.xz',
             'ffmpeg-n9.1-latest-linux64-gpl-shared-9.1.tar.xz',
             'ffmpeg-n9.1-latest-linuxarm64-gpl-9.1.tar.xz',
             'checksums.sha256']
    release = {'assets': [{'name': n, 'browser_download_url': 'https://x/' + n} for n in names]}
    sums = "abc123  ffmpeg-n9.1-latest-linux64-gpl-9.1.tar.xz\n"

    def fake_get(url, accept=None):
        return json.dumps(release).encode() if 'api.github.com' in url else sums.encode()
    monkeypatch.setattr(fetch, 'http_get', fake_get)
    name, url, checksum = fetch.btbn_asset('linux64')
    assert name == 'ffmpeg-n9.1-latest-linux64-gpl-9.1.tar.xz'
    assert url.endswith(name) and checksum == 'abc123'
    assert fetch.btbn_asset('linuxarm64')[0] == 'ffmpeg-n9.1-latest-linuxarm64-gpl-9.1.tar.xz'


def test_btbn_falls_back_to_master(monkeypatch):
    fetch = load_fetcher()
    release = {'assets': [{'name': 'ffmpeg-master-latest-linux64-gpl.tar.xz',
                           'browser_download_url': 'https://x/m'}]}
    monkeypatch.setattr(fetch, 'http_get', lambda url, accept=None: json.dumps(release).encode())
    assert fetch.btbn_asset('linux64') == ('ffmpeg-master-latest-linux64-gpl.tar.xz',
                                           'https://x/m', None)


def test_checksum_verification():
    fetch = load_fetcher()
    data = b'ffmpeg bytes'
    fetch.verify(data, hashlib.sha256(data).hexdigest(), 'ok')
    with pytest.raises(SystemExit):
        fetch.verify(data, '0' * 64, 'tampered')


def test_main_window_smoke(qapp, ffmpeg):
    """Every page builds, can be shown, and the theme toggles both ways."""
    from mediamaster.core import config
    from mediamaster.ui.main_window import MainWindow
    config.save_setting('gpu_prompted', True)      # never block on the first-run GPU question
    w = MainWindow()
    w.show()
    for i, page in enumerate(w.pages):
        w._select(i)
        qapp.processEvents()
        assert w.page_title.text() == page.title
    keys = [p.key for p in w.pages]
    assert {'cv', 'cau', 'trim', 'settings', 'rec'} <= set(keys)
    w._toggle_theme()
    w._toggle_theme()
    w.progress.start()
    w.progress.setValue(42)
    w.progress.attention()
    w.trim.shutdown()
    w.close()


def test_shutdown_waits_for_background_threads(qapp, ffmpeg, monkeypatch):
    """Regression: on slow machines (CI, first launch) device listing was still
    running when the window closed, and Qt aborted the process with
    'QThread: Destroyed while thread is still running'."""
    import time
    from PyQt5.QtCore import QThread
    from mediamaster.core import capture, config
    from mediamaster.ui.main_window import MainWindow

    real = capture.list_audio_inputs

    def slow_listing():
        time.sleep(1.5)
        return real()
    monkeypatch.setattr(capture, 'list_audio_inputs', slow_listing)
    config.save_setting('gpu_prompted', True)
    w = MainWindow()
    w.show()
    qapp.processEvents()                       # starts the (slow) device listing
    assert any(t.isRunning() for t in w.findChildren(QThread))
    w.shutdown()
    assert not any(t.isRunning() for t in w.findChildren(QThread))
    w.close()
