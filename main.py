#!/usr/bin/env python3
"""
Multi-Media-Master-Pro - desktop GUI
====================================
Entry point. Run with:  python main.py

Package layout (mediamaster/):
    core/                    backend layer
        config.py            constants, paths, ffmpeg discovery, helpers
        hwaccel.py           GPU encoder detection and arguments
        capture.py           screen / microphone capture per OS
        media.py             probing, filmstrip and waveform generation
        playback.py          FFmpeg-driven video/audio preview engine
        worker.py            background FFmpeg thread (all tasks)
    ui/                      presentation layer
        icons.py             theme-aware Phosphor icons (qtawesome)
        theme.py             light/dark palettes + stylesheet
        dnd.py               drag-and-drop helpers
        widgets.py           layouts, source picker, form controls
        timeline.py          zoomable trim timeline (in/out handles)
        video_view.py        preview surface
        trim_studio.py       trim & preview page
        main_window.py       the main window that ties it together

Requires: PyQt5, qtawesome  (pip install -r requirements.txt)
"""

import os
import sys

from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QGuiApplication, QFont


def _configure_high_dpi():
    """Scale cleanly at 100/125/150/175% and on mixed-DPI multi-monitor setups."""
    # Per-monitor DPI awareness so moving between screens rescales properly.
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    # Without this Qt rounds 125% down to 100% and 150% up to 200%, which makes
    # the UI tiny or huge. PassThrough uses the exact Windows scale factor.
    if hasattr(QGuiApplication, "setHighDpiScaleFactorRoundingPolicy"):
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)


def self_test(report_path=None):
    """Headless check used by CI on the *packaged* app: the UI builds and the
    bundled FFmpeg is found and runs. Exit code 0 = healthy."""
    import subprocess
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication(sys.argv[:1])
    from mediamaster.core import config, hwaccel
    from mediamaster.ui.main_window import MainWindow
    lines, ok = [f"{config.APP_NAME} {config.APP_VERSION}", f"ffmpeg: {config.FFMPEG}"], True
    try:
        out = subprocess.run([config.FFMPEG, '-hide_banner', '-version'], capture_output=True,
                             text=True, timeout=60, creationflags=config.CREATE_NO_WINDOW)
        lines.append(out.stdout.splitlines()[0] if out.returncode == 0 else "ffmpeg failed")
        ok = out.returncode == 0
    except Exception as e:
        lines.append(f"ffmpeg not runnable: {e}")
        ok = False
    try:
        config.save_setting('gpu_prompted', True)
        win = MainWindow()
        for i in range(len(win.pages)):
            win._select(i)
        app.processEvents()
        win.shutdown()                    # finish background threads before exit
        lines.append(f"ui: {len(win.pages)} pages OK")
        lines.append(f"gpu encoders: {hwaccel.detect()['available'] or 'none'}")
    except Exception as e:
        lines.append(f"ui failed: {e!r}")
        ok = False
    text = "\n".join(lines + ["RESULT: " + ("OK" if ok else "FAILED")])
    print(text)
    if report_path:
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(text + "\n")
    return 0 if ok else 1


def main():
    _configure_high_dpi()
    for arg in sys.argv[1:]:
        if arg.startswith("--self-test"):
            # Windowed builds have no console on Windows: optionally write a report.
            sys.exit(self_test(arg.split("=", 1)[1] if "=" in arg else None))
    app = QApplication(sys.argv)

    from mediamaster.core import config
    from mediamaster.ui.main_window import MainWindow

    app.setApplicationName(config.APP_NAME)
    app.setStyle("Fusion")                   # consistent rendering under the stylesheet
    from mediamaster.ui.theme import ui_family
    font = QFont(ui_family())                # Segoe UI / San Francisco / Noto Sans ...
    font.setPixelSize(13)
    app.setFont(font)
    win = MainWindow()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
