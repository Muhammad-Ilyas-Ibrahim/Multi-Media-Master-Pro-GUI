"""The main window: navigation sidebar, pages, status bar and drag-and-drop.

Layout
    sidebar    grouped navigation; collapses to an icon rail on narrow windows
    header     page title and a one-line description
    pages      one QScrollArea per page, so short windows scroll instead of
               squashing controls; form pages keep a comfortable max width
    log        optional FFmpeg output, toggled from the status bar
    status     current task, progress, and a shortcut to the output folder

Files can be dropped anywhere. A drop on a page's source field goes there;
a drop elsewhere goes to the current page if it can use it, otherwise to the
page that best fits the file (a video opens Compress Video, and so on).
"""

import html
import os
import subprocess
import tempfile
import time
from datetime import datetime

from PyQt5.QtWidgets import (
    QMainWindow, QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout,
    QFrame, QStackedWidget, QComboBox, QButtonGroup, QCheckBox,
    QPlainTextEdit, QMessageBox, QScrollArea, QApplication, QSizePolicy
)
from PyQt5.QtCore import Qt, QSize, QTimer, QThread
from PyQt5.QtGui import QIcon

from ..core import capture
from ..core import config
from ..core import hwaccel
from ..core import media
from ..core.worker import Worker
from . import dnd
from . import icons
from .theme import THEMES, build_qss
from .widgets import (
    SourceField, LevelSelector, panel, form, form_label,
    button, tool_button, hint, label, hbox, repolish, ElidedLabel, TaskProgress,
    SegmentedControl
)
from .trim_studio import TrimStudio

try:                                    # taskbar progress (Windows only)
    from PyQt5.QtWinExtras import QWinTaskbarButton
except Exception:                       # pragma: no cover - other platforms
    QWinTaskbarButton = None


VIDEO_FILTER = config.file_filter("Video files", config.VIDEO_EXTS)
IMAGE_FILTER = config.file_filter("Image files", config.IMAGE_EXTS)
AUDIO_FILTER = config.file_filter("Audio files", config.AUDIO_EXTS)
AUDIO_OR_VIDEO_FILTER = config.file_filter(
    "Audio and video files", config.AUDIO_EXTS + config.VIDEO_EXTS)

SIDEBAR_WIDE = 212
SIDEBAR_RAIL = 52
COLLAPSE_BELOW = 940          # window width (logical px) that collapses the sidebar
CONTENT_MAX_W = 760           # form pages don't stretch past this


class Page:
    """Book-keeping for one page: how it shows up and what drops it takes."""

    def __init__(self, key, section, title, icon_name, desc, widget,
                 source=None, batch=None, start=None, take=None, accepts=None):
        self.key = key
        self.section = section
        self.title = title
        self.icon = icon_name
        self.desc = desc
        self.widget = widget
        self.source = source            # SourceField, if the page has one
        self.batch = batch              # "whole folder" QCheckBox, if the page has one
        self.start = start              # slot that launches the page's task
        self._take = take
        self._accepts = accepts

    def accepts(self, paths):
        if self._accepts:
            return self._accepts(paths)
        if self.source is None:
            return False
        if self.source.usable_drop(paths):
            return True
        # Pages with a batch checkbox take a file or a folder and flip the box.
        if self.batch is not None:
            return any(dnd.kind_of(p) == 'dir' or dnd.kind_of(p) in self.source.kinds
                       or dnd.is_unknown_file(p) for p in paths)
        return False

    def take(self, paths):
        if self._take:
            return self._take(paths)
        if self.source is None:
            return False
        target = self.source.usable_drop(paths)
        if target is None and self.batch is not None:
            self.batch.setChecked(any(dnd.kind_of(p) == 'dir' for p in paths))
            target = self.source.usable_drop(paths)
        if target:
            self.source.setText(target)
            return True
        return False


class MainWindow(dnd.DropTarget, QMainWindow):
    def __init__(self):
        QMainWindow.__init__(self)
        self.theme = config.load_saved_theme()
        self.worker = None
        self.rec_process = None
        self._run_buttons = []
        self._last_output = ""
        self._collapsed = None
        self._gpu_checks = []           # every "Use GPU" checkbox, kept in sync
        self._gpu_info = hwaccel.cached()
        self._detect_thread = None
        self._taskbar = None
        self.setWindowTitle(f"{config.APP_NAME}")
        icon_path = os.path.join(config.resource_base(), 'icon.ico')
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        icons.set_palette(THEMES[self.theme])
        self._build_ui()
        self._apply_theme()
        self._size_to_screen()
        self.init_drops()
        self._select(0)
        self._refresh_gpu_ui()
        # Look for a usable GPU once the window is up (cached after the first run).
        QTimer.singleShot(300, self._detect_gpu)

    # ------------------------------------------------------- host interface #
    def register_run_button(self, btn):
        self._run_buttons.append(btn)

    def launch(self, task, params):
        self._launch(task, params)

    def is_busy(self):
        return self.worker is not None and self.worker.isRunning()

    # --------------------------------------------------------- construction #
    def _size_to_screen(self):
        """Open at a size that suits the screen and its scale factor."""
        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        self.setMinimumSize(640, 480)
        if avail is None:
            self.resize(1200, 800)
            return
        w = min(1320, int(avail.width() * 0.86))
        h = min(880, int(avail.height() * 0.88))
        self.resize(max(640, w), max(480, h))
        self.move(avail.x() + (avail.width() - self.width()) // 2,
                  avail.y() + (avail.height() - self.height()) // 2)

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.trim = TrimStudio(self)
        self.pages = self._build_pages()
        outer.addWidget(self._build_sidebar())

        column = QWidget()
        column.setObjectName("mainColumn")
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self._build_header())
        self.stack = QStackedWidget()
        for page in self.pages:
            self.stack.addWidget(page.widget)
        col.addWidget(self.stack, 1)
        self.console = QPlainTextEdit()
        self.console.setObjectName("console")
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(4000)
        self.console.setFixedHeight(170)
        self.console.hide()
        col.addWidget(self.console)
        col.addWidget(self._build_status())
        outer.addWidget(column, 1)

    def _build_sidebar(self):
        bar = QFrame()
        bar.setObjectName("sidebar")
        self.sidebar = bar
        lay = QVBoxLayout(bar)
        lay.setContentsMargins(8, 14, 8, 10)
        lay.setSpacing(2)

        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 4, 0)
        brand.setSpacing(9)
        self.brand_icon = QLabel()
        icon_path = os.path.join(config.resource_base(), 'icon.ico')
        if os.path.exists(icon_path):
            self.brand_icon.setPixmap(QIcon(icon_path).pixmap(QSize(20, 20)))
        self.brand_icon.setFixedSize(20, 20)
        self.brand_text = QWidget()
        bt = QVBoxLayout(self.brand_text)
        bt.setContentsMargins(0, 0, 0, 0)
        bt.setSpacing(0)
        bt.addWidget(label("MultiMedia Master", "brand"))
        bt.addWidget(label(f"Pro {config.APP_VERSION}", "brandVersion"))
        brand.addWidget(self.brand_icon)
        brand.addWidget(self.brand_text, 1)
        lay.addLayout(brand)
        lay.addSpacing(14)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = []
        self.section_labels = []
        current = None
        bottom = []
        for i, page in enumerate(self.pages):
            if page.section is None:        # app pages (Settings) sit at the bottom
                bottom.append(i)
                continue
            if page.section != current:
                current = page.section
                if i:
                    lay.addSpacing(10)
                sec = label(current.upper(), "navSection")
                sec.setProperty('full', current.upper())
                sec.setFixedHeight(20)
                self.section_labels.append(sec)
                lay.addWidget(sec)
            b = QPushButton(page.title.replace('&', '&&'))
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setIconSize(QSize(17, 17))
            b.clicked.connect(lambda _c, idx=i: self._select(idx))
            self.nav_group.addButton(b, i)
            self.nav_buttons.append(b)
            lay.addWidget(b)
        lay.addStretch(1)
        for i in bottom:
            b = QPushButton(self.pages[i].title)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setIconSize(QSize(17, 17))
            b.clicked.connect(lambda _c, idx=i: self._select(idx))
            self.nav_group.addButton(b, i)
            self.nav_buttons.append(b)
            lay.addWidget(b)

        self.theme_btn = QPushButton()
        self.theme_btn.setObjectName("sideTool")
        self.theme_btn.setCursor(Qt.PointingHandCursor)
        self.theme_btn.setIconSize(QSize(16, 16))
        self.theme_btn.clicked.connect(self._toggle_theme)
        lay.addWidget(self.theme_btn)
        self.engine_state = label("", "engineState")
        self.engine_state.setToolTip(config.FFMPEG)
        lay.addSpacing(4)
        lay.addWidget(self.engine_state)
        return bar

    def _build_header(self):
        head = QFrame()
        head.setObjectName("pageHeader")
        lay = QVBoxLayout(head)
        lay.setContentsMargins(24, 14, 24, 13)
        lay.setSpacing(2)
        self.page_title = label("", "pageTitle")
        self.page_desc = ElidedLabel("", Qt.ElideRight)
        self.page_desc.setObjectName("pageDesc")
        lay.addWidget(self.page_title)
        lay.addWidget(self.page_desc)
        return head

    def _build_status(self):
        bar = QFrame()
        bar.setObjectName("statusBar")
        bar.setFixedHeight(38)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(14, 0, 8, 0)
        lay.setSpacing(10)
        self.status_label = ElidedLabel("Ready", Qt.ElideRight)
        self.status_label.setObjectName("status")
        self.progress = TaskProgress()
        self.progress.setFixedWidth(240)
        self.progress.hide()
        self.eta_label = label("", "statusMeta")
        self.eta_label.hide()
        self.reveal_btn = QPushButton("Show in folder")
        self.reveal_btn.setObjectName("statusBtn")
        self.reveal_btn.setCursor(Qt.PointingHandCursor)
        self.reveal_btn.clicked.connect(lambda: config.open_in_explorer(self._last_output))
        self.reveal_btn.hide()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("statusBtn")
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.clicked.connect(self._cancel_task)
        self.cancel_btn.hide()
        self.log_btn = QPushButton("Log")
        self.log_btn.setObjectName("statusBtn")
        self.log_btn.setCheckable(True)
        self.log_btn.setCursor(Qt.PointingHandCursor)
        self.log_btn.setToolTip("Show FFmpeg output")
        self.log_btn.toggled.connect(self.console.setVisible)
        lay.addWidget(self.status_label, 1)
        lay.addWidget(self.progress)
        lay.addWidget(self.eta_label)
        lay.addWidget(self.reveal_btn)
        lay.addWidget(self.cancel_btn)
        lay.addWidget(self.log_btn)
        return bar

    # ---------------------------------------------------------------- pages #
    def _form_page(self, body_widgets):
        """Wrap page content in a scroll area, centred at a readable width."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        holder = QWidget()
        holder.setObjectName("pageBody")
        outer = QHBoxLayout(holder)
        outer.setContentsMargins(24, 20, 24, 24)
        outer.addStretch(0)
        column = QWidget()
        column.setMaximumWidth(CONTENT_MAX_W)
        column.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(14)
        for w in body_widgets:
            if w is None:
                col.addStretch(1)
            elif isinstance(w, QWidget):
                col.addWidget(w)
            else:
                col.addLayout(w)
        col.addStretch(1)
        outer.addWidget(column, 100)
        outer.addStretch(0)
        scroll.setWidget(holder)
        return scroll

    def _format_combo(self, options):
        combo = QComboBox()
        combo.addItem("Same as source", None)
        for ext in options:
            combo.addItem(ext.upper(), ext)
        combo.setMinimumWidth(170)
        combo.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        return combo

    def _level_rows(self, frm, kind):
        level = LevelSelector(kind)
        desc = ElidedLabel(level.description(), Qt.ElideRight)
        desc.setObjectName("hint")
        desc.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        level.changed.connect(lambda _v: desc.setText(level.description()))
        frm.addRow(form_label("Compression"), level)
        frm.addRow(QLabel(""), desc)
        return level

    def _gpu_row(self, frm):
        """'Use GPU' checkbox for a video-encoding page. All of them share one
        setting, so ticking it anywhere applies everywhere."""
        check = QCheckBox("Use GPU acceleration")
        check.setCursor(Qt.PointingHandCursor)
        check.toggled.connect(self._on_gpu_toggled)
        note = ElidedLabel("", Qt.ElideRight)
        note.setObjectName("hint")
        note.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._gpu_checks.append((check, note))
        frm.addRow(form_label("Encoder"), check)
        frm.addRow(QLabel(""), note)
        return check

    def _io_page(self, key, section, title, icon_name, desc, kinds, file_filter,
                 batch_text, settings, single, batch, folder_kinds=None):
        """A page that works on one file, or on a whole folder when its batch
        checkbox is ticked. `single` / `batch` are (button text, note)."""
        folder_kinds = folder_kinds or kinds
        src = SourceField('file', kinds, file_filter)
        check = QCheckBox(batch_text)
        check.setCursor(Qt.PointingHandCursor)
        btn = button(single[0], "primary", 'ph.play-fill')
        self._run_buttons.append(btn)
        note = hint(single[1])
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(note, 1)
        row.addWidget(btn, 0, Qt.AlignRight | Qt.AlignTop)

        def on_batch(on):
            src.set_mode('dir' if on else 'file', folder_kinds if on else kinds)
            btn.setText((batch if on else single)[0])
            note.setText((batch if on else single)[1])
        check.toggled.connect(on_batch)

        page = Page(key, section, title, icon_name, desc,
                    self._form_page([check, src, settings, row]),
                    source=src, batch=check)
        btn.clicked.connect(lambda: self._start(page))
        return page

    def _build_pages(self):
        pages = []

        # --- Video: compress (one file, or every video in a folder)
        pn, body = panel("Settings")
        f = form()
        self.cv_level = self._level_rows(f, 'video')
        self.cv_fmt = self._format_combo(['mp4', 'mkv', 'mov'])
        f.addRow(form_label("Output format"), self.cv_fmt)
        self._gpu_row(f)
        body.addLayout(f)
        pages.append(self._io_page(
            'cv', "Video", "Compress video", 'ph.film-strip',
            "Re-encode videos with H.264 to make them smaller.",
            ('video',), VIDEO_FILTER, "Batch: compress every video in a folder", pn,
            ("Compress", "Saved next to the original with a “_compressed” suffix."),
            ("Compress folder", "Results go to a new “<folder>_compressed” folder "
                                "with a CSV report.")))

        # --- Video: trim
        trim_scroll = QScrollArea()
        trim_scroll.setWidgetResizable(True)
        trim_scroll.setFrameShape(QFrame.NoFrame)
        self.trim.setObjectName("pageBody")
        trim_scroll.setWidget(self.trim)
        trim_gpu = QCheckBox("Use GPU for precise cuts")
        trim_gpu.setCursor(Qt.PointingHandCursor)
        trim_gpu.toggled.connect(self._on_gpu_toggled)
        self._gpu_checks.append((trim_gpu, None))
        self.trim.add_export_option(trim_gpu)
        pages.append(Page('trim', "Video", "Trim & preview", 'ph.scissors',
                          "Play a video or audio file, mark the part you want and export it.",
                          trim_scroll, accepts=self.trim.accepts, take=self.trim.take))

        # --- Audio: compress (one file, or every audio file in a folder)
        pn, body = panel("Settings")
        f = form()
        self.cau_level = self._level_rows(f, 'audio')
        self.cau_fmt = QComboBox()
        self.cau_fmt.addItem("Automatic (keep MP3/AAC/Opus/OGG, else MP3)", None)
        for text, ext in (("MP3", 'mp3'), ("M4A (AAC)", 'm4a'), ("Opus (smallest)", 'opus'),
                          ("OGG Vorbis", 'ogg')):
            self.cau_fmt.addItem(text, ext)
        self.cau_fmt.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        f.addRow(form_label("Output format"), self.cau_fmt)
        self.cau_mono = QCheckBox("Mono: about 40% smaller, ideal for speech and podcasts")
        self.cau_mono.setCursor(Qt.PointingHandCursor)
        f.addRow(form_label("Channels"), self.cau_mono)
        body.addLayout(f)
        pages.append(self._io_page(
            'cau', "Audio", "Compress audio", 'ph.speaker-low',
            "Shrink music, voice notes and podcasts by lowering the bit rate.",
            ('audio', 'video'), AUDIO_OR_VIDEO_FILTER,
            "Batch: compress every audio file in a folder", pn,
            ("Compress", "Saved next to the original with a “_compressed” suffix."),
            ("Compress folder", "Results go to a new “<folder>_compressed” folder "
                                "with a CSV report."),
            folder_kinds=('audio',)))

        # --- Audio: extract
        pn, body = panel("Settings")
        f = form()
        # Single line: wrapped labels inside a QFormLayout get clipped.
        out_note = ElidedLabel("MP3 · variable bit rate, highest quality (V0)", Qt.ElideRight)
        out_note.setObjectName("hint")
        out_note.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        f.addRow(form_label("Output"), out_note)
        body.addLayout(f)
        pages.append(self._io_page(
            'ea', "Audio", "Extract audio", 'ph.music-notes',
            "Save the soundtrack of a video as an MP3.",
            ('video',), VIDEO_FILTER, "Batch: extract from every video in a folder", pn,
            ("Extract", "Saved next to the source video."),
            ("Extract folder", "Results go to a new “<folder>_audio” folder.")))

        # --- Audio: convert (audio files, or the sound of a video)
        self.ca_ext = QComboBox()
        self.ca_ext.addItems(['mp3', 'wav', 'flac', 'aac', 'ogg', 'm4a', 'opus', 'wma'])
        self.ca_ext.setMinimumWidth(170)
        self.ca_ext.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        pn, body = panel("Settings")
        f = form()
        f.addRow(form_label("Convert to"), self.ca_ext)
        body.addLayout(f)
        pages.append(self._io_page(
            'ca', "Audio", "Convert audio", 'ph.arrows-left-right',
            "Change the format of an audio file, or save a video's sound in another format.",
            ('audio', 'video'), AUDIO_OR_VIDEO_FILTER,
            "Batch: convert every audio file in a folder", pn,
            ("Convert", "Saved next to the source."),
            ("Convert folder", "Results go to a new “<folder>_<format>” folder."),
            folder_kinds=('audio',)))

        # --- Image: compress (one image, or every image in a folder)
        pn, body = panel("Settings")
        f = form()
        self.ci_level = self._level_rows(f, 'image')
        self.ci_fmt = self._format_combo(['jpg', 'png', 'webp'])
        f.addRow(form_label("Output format"), self.ci_fmt)
        body.addLayout(f)
        pages.append(self._io_page(
            'ci', "Image", "Compress image", 'ph.image',
            "Reduce the file size of photos and pictures.",
            ('image',), IMAGE_FILTER, "Batch: compress every image in a folder", pn,
            ("Compress", "Saved next to the original with a “_compressed” suffix."),
            ("Compress folder", "Results go to a new “<folder>_compressed” folder "
                                "with a CSV report.")))

        # --- Image: convert
        self.cim_ext = QComboBox()
        self.cim_ext.addItems(['png', 'jpg', 'webp', 'avif', 'jxl', 'bmp', 'tiff', 'gif', 'tga',
                               'ico'])
        self.cim_ext.setMinimumWidth(170)
        self.cim_ext.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        pn, body = panel("Settings")
        f = form()
        f.addRow(form_label("Convert to"), self.cim_ext)
        body.addLayout(f)
        pages.append(self._io_page(
            'cim', "Image", "Convert image", 'ph.arrows-clockwise',
            "Change the format of an image or a whole folder of images.",
            ('image',), IMAGE_FILTER, "Batch: convert every image in a folder", pn,
            ("Convert", "Saved next to the source."),
            ("Convert folder", "Results go to a new “<folder>_<format>” folder.")))

        # --- Capture: screen recorder
        pages.append(self._record_page())
        # --- App: settings (shown at the bottom of the sidebar)
        pages.append(self._settings_page())
        return pages

    def _record_page(self):
        self.rec_src = SourceField('dir', ('video',),
                                   empty_hint="or click to browse  ·  remembered for next time",
                                   count_files=False)
        saved = config.load_saved_output_dir()
        default = os.path.join(os.path.expanduser('~'),
                               'Movies' if capture.PLATFORM == 'darwin' else 'Videos')
        if saved and os.path.isdir(saved):
            self.rec_src.setText(saved)
        elif os.path.isdir(default):
            self.rec_src.setText(default)
        self.rec_src.pathChanged.connect(self._remember_rec_dir)

        # Audio: off by default; when on, pick which microphone to record.
        apn, abody = panel("Audio")
        self.rec_audio = QCheckBox("Record audio")
        self.rec_audio.setCursor(Qt.PointingHandCursor)
        self.rec_mic = QComboBox()
        self.rec_mic.setMinimumWidth(260)
        self.rec_mic.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.rec_mic.addItem("Looking for microphones…", None)
        self.rec_mic.setEnabled(False)
        self.rec_mic_refresh = tool_button('ph.arrows-clockwise', "Look for microphones again")
        self.rec_mic_refresh.clicked.connect(self._load_microphones)
        mic_row = QHBoxLayout()
        mic_row.setSpacing(6)
        mic_row.addWidget(self.rec_mic, 1)
        mic_row.addWidget(self.rec_mic_refresh)
        f = form()
        f.addRow(form_label("Input"), mic_row)
        abody.addWidget(self.rec_audio)
        abody.addLayout(f)
        self.rec_audio_note = hint("")
        abody.addWidget(self.rec_audio_note)
        self.rec_audio.setChecked(bool(config.load_setting('record_audio', False)))
        self.rec_audio.toggled.connect(self._on_rec_audio_toggled)
        self.rec_mic.currentIndexChanged.connect(self._on_mic_chosen)
        self._mic_thread = None
        self._on_rec_audio_toggled(self.rec_audio.isChecked())
        QTimer.singleShot(0, self._load_microphones)

        pn, body = panel()
        body.setSpacing(10)
        self.rec_state = label("Ready to record", "hint")
        self.rec_state.setAlignment(Qt.AlignCenter)
        self.rec_timer_label = label("00:00:00", "recTimer")
        self.rec_timer_label.setAlignment(Qt.AlignCenter)
        self.rec_btn = button("Start recording", "record", 'ph.record-fill', '#ffffff')
        self.rec_btn.setMinimumWidth(200)
        self.rec_btn.clicked.connect(self._toggle_recording)
        body.addSpacing(6)
        body.addWidget(self.rec_timer_label)
        body.addWidget(self.rec_state)
        body.addSpacing(4)
        body.addLayout(hbox(None, self.rec_btn, None))
        body.addSpacing(6)
        rec_gpu = QCheckBox("Encode with the GPU (lighter on the CPU while recording)")
        rec_gpu.setCursor(Qt.PointingHandCursor)
        rec_gpu.toggled.connect(self._on_gpu_toggled)
        self._gpu_checks.append((rec_gpu, None))
        body.addLayout(hbox(None, rec_gpu, None))
        notes = ["Captures the whole screen at full resolution as H.264 MP4. "
                 "Files are named by date and time."]
        if capture.PLATFORM == 'darwin':
            notes.append("macOS asks for Screen Recording (and Microphone) permission the "
                         "first time: allow it in System Settings › Privacy & Security.")
        elif capture.wayland_session():
            notes.append("You're on a Wayland session: screen capture needs an X11 session "
                         "(choose “Xorg” at the login screen), otherwise recordings are black.")
        note = hint("  ".join(notes))
        note.setAlignment(Qt.AlignCenter)
        body.addWidget(note)
        self.rec_qtimer = QTimer(self)
        self.rec_qtimer.setInterval(500)
        self.rec_qtimer.timeout.connect(self._update_rec_timer)
        return Page('rec', "Capture", "Screen recorder", 'ph.monitor',
                    "Record your screen, with or without microphone audio, to an MP4 file.",
                    self._form_page([label("Save recordings to", "sectionLabel"), self.rec_src,
                                     apn, pn]),
                    source=self.rec_src)

    # -- microphone selection --------------------------------------------- #
    def _load_microphones(self):
        if self._mic_thread is not None and self._mic_thread.isRunning():
            return
        self.rec_mic.blockSignals(True)
        self.rec_mic.clear()
        self.rec_mic.addItem("Looking for microphones…", None)
        self.rec_mic.blockSignals(False)
        self.rec_mic.setEnabled(False)
        self._mic_thread = capture.AudioInputsThread(self)
        self._mic_thread.ready.connect(self._on_microphones)
        self._mic_thread.start()

    def _on_microphones(self, devices):
        self.rec_mic.blockSignals(True)
        self.rec_mic.clear()
        remembered = config.load_setting('record_mic')
        for name, device_id in devices:
            self.rec_mic.addItem(name, device_id)
        if not devices:
            self.rec_mic.addItem("No audio input found", None)
        else:
            idx = self.rec_mic.findText(remembered) if remembered else -1
            self.rec_mic.setCurrentIndex(max(0, idx))
        self.rec_mic.blockSignals(False)
        self._on_rec_audio_toggled(self.rec_audio.isChecked())

    def _on_rec_audio_toggled(self, on):
        config.save_setting('record_audio', bool(on))
        has_mic = self.rec_mic.currentData() is not None
        busy = self.rec_process is not None
        self.rec_mic.setEnabled(on and has_mic and not busy)
        self.rec_mic_refresh.setEnabled(on and not busy)
        if not on:
            self.rec_audio_note.setText("The recording will be silent.")
        elif has_mic:
            self.rec_audio_note.setText("Sound from the chosen input is recorded with the screen. "
                                        + capture.system_sound_hint())
        elif self.rec_mic.count() and self.rec_mic.itemText(0).startswith("Looking"):
            self.rec_audio_note.setText("")
        else:
            self.rec_audio_note.setText("No microphone was found. Plug one in, then press refresh.")

    def _on_mic_chosen(self, _index):
        if self.rec_mic.currentData() is not None:
            config.save_setting('record_mic', self.rec_mic.currentText())

    # -------------------------------------------------------------- settings #
    def _settings_page(self):
        # Hardware acceleration
        gpn, gbody = panel("Hardware acceleration")
        self.set_gpu = QCheckBox("Use the GPU to encode video")
        self.set_gpu.setCursor(Qt.PointingHandCursor)
        self.set_gpu.toggled.connect(self._on_gpu_toggled)
        self._gpu_checks.append((self.set_gpu, None))
        self.set_encoder = QComboBox()
        self.set_encoder.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.set_encoder.setMinimumWidth(240)
        self.set_encoder.currentIndexChanged.connect(self._on_encoder_chosen)
        self.set_redetect = button("Check again", "secondary", 'ph.arrows-clockwise')
        self.set_redetect.clicked.connect(lambda: self._detect_gpu(force=True))
        enc_row = QHBoxLayout()
        enc_row.setSpacing(8)
        enc_row.addWidget(self.set_encoder)
        enc_row.addWidget(self.set_redetect)
        enc_row.addStretch(1)
        f = form()
        f.addRow(form_label("GPU encoder"), enc_row)
        self.set_found = ElidedLabel("", Qt.ElideRight)
        self.set_found.setObjectName("hint")
        self.set_found.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        f.addRow(form_label("Detected"), self.set_found)
        gbody.addWidget(self.set_gpu)
        gbody.addLayout(f)
        gbody.addWidget(hint(
            "Used for Compress video, precise cuts in Trim & preview, and screen recording. "
            "A GPU encodes several times faster and keeps the computer responsive, but its "
            "files are usually 20–50% larger than the CPU's at the same quality. If a GPU "
            "encode ever fails, that job is redone on the CPU automatically."))

        # FFmpeg
        fpn, fbody = panel("FFmpeg")
        f2 = form()
        path_lbl = ElidedLabel(config.FFMPEG, Qt.ElideMiddle)
        path_lbl.setObjectName("hint")
        path_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.set_ffver = ElidedLabel("…", Qt.ElideRight)
        self.set_ffver.setObjectName("hint")
        self.set_ffver.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        f2.addRow(form_label("Location"), path_lbl)
        f2.addRow(form_label("Version"), self.set_ffver)
        fbody.addLayout(f2)
        QTimer.singleShot(500, self._load_ffmpeg_version)

        # Appearance
        apn, abody = panel("Appearance")
        self.set_theme_seg = SegmentedControl([("Dark", 'dark'), ("Light", 'light')],
                                              default=self.theme)
        self.set_theme_seg.changed.connect(
            lambda v: None if v == self.theme else self._toggle_theme())
        f3 = form()
        f3.addRow(form_label("Theme"), self.set_theme_seg)
        abody.addLayout(f3)

        return Page('settings', None, "Settings", 'ph.gear-six',
                    "Hardware acceleration, FFmpeg and appearance.",
                    self._form_page([gpn, fpn, apn]))

    def _load_ffmpeg_version(self):
        try:
            r = subprocess.run([config.FFMPEG, '-hide_banner', '-version'], capture_output=True,
                               timeout=10, creationflags=config.CREATE_NO_WINDOW)
            first = r.stdout.decode('utf-8', 'replace').splitlines()[0]
            self.set_ffver.setText(first.replace("ffmpeg version ", "").split(" Copyright")[0])
        except Exception:
            self.set_ffver.setText("FFmpeg not found")

    # --- GPU detection and the shared "Use GPU" setting
    def _detect_gpu(self, force=False):
        if self._detect_thread is not None and self._detect_thread.isRunning():
            return
        if self._gpu_info is None or force:
            self._gpu_info = None
            self._refresh_gpu_ui()
        self._detect_thread = hwaccel.DetectThread(force, self)
        self._detect_thread.ready.connect(self._on_gpu_detected)
        self._detect_thread.start()

    def _on_gpu_detected(self, info):
        first_time = self._gpu_info is None and not config.load_setting('gpu_prompted', False)
        self._gpu_info = info
        self._refresh_gpu_ui()
        if info['available'] and not config.load_setting('gpu_prompted', False):
            QTimer.singleShot(200, self._ask_about_gpu)
        elif first_time and not info['available']:
            config.save_setting('gpu_prompted', True)

    def _ask_about_gpu(self):
        """One-time question when a usable GPU is first found."""
        if config.load_setting('gpu_prompted', False) or not self._gpu_info:
            return
        config.save_setting('gpu_prompted', True)
        names = ", ".join(hwaccel.name_of(e) for e in self._gpu_info['available'])
        box = QMessageBox(self)
        box.setWindowTitle("Use your graphics card?")
        box.setIconPixmap(icons.pixmap('ph.lightning-fill', icons.palette()['accent'], 40))
        box.setText("<b>A GPU that can encode video was found</b>")
        box.setInformativeText(
            f"{html.escape(names)}<br><br>Using it makes video compression, precise trims "
            "and screen recording several times faster and keeps your computer responsive. "
            "Files come out somewhat larger than with the CPU at the same quality.<br><br>"
            "You can change this any time in Settings.")
        box.setStyleSheet("QLabel#qt_msgbox_label, QLabel#qt_msgbox_informativelabel "
                          "{ min-width: 380px; }")
        use = box.addButton("Use the GPU", QMessageBox.AcceptRole)
        box.addButton("Keep using the CPU", QMessageBox.RejectRole)
        box.setDefaultButton(use)
        box.exec_()
        hwaccel.set_enabled(box.clickedButton() is use)
        self._refresh_gpu_ui()
        self._set_status(f"GPU encoding {'on' if hwaccel.is_enabled() else 'off'}. "
                         "Change it any time in Settings.", 'ok')

    def _on_gpu_toggled(self, on):
        if bool(on) != hwaccel.is_enabled():
            hwaccel.set_enabled(on)
            config.save_setting('gpu_prompted', True)
        self._refresh_gpu_ui()

    def _on_encoder_chosen(self, _index):
        mode = self.set_encoder.currentData()
        if mode and mode != hwaccel.preference():
            hwaccel.set_preference(mode)
            self._refresh_gpu_ui()

    def _refresh_gpu_ui(self):
        """Bring every GPU control in the app in line with the setting."""
        info = self._gpu_info
        checking = info is None
        available = info['available'] if info else []
        enabled = hwaccel.is_enabled() and bool(available)
        active = hwaccel.active_encoder() if info else None
        if checking:
            note = "Checking for a GPU encoder…"
        elif not available:
            note = "No supported GPU encoder found on this computer; the CPU is used."
        elif enabled:
            note = f"Encoding on {hwaccel.name_of(active)} (GPU): faster, slightly larger files."
        else:
            note = f"{hwaccel.name_of(available[0])} is available but off; the CPU (x264) is used."
        for check, label_ in self._gpu_checks:
            check.blockSignals(True)
            check.setChecked(enabled)
            check.setEnabled(bool(available))
            check.blockSignals(False)
            check.setToolTip(note)
            if label_ is not None:
                label_.setText(note)
        if hasattr(self, 'set_encoder'):
            self.set_encoder.blockSignals(True)
            self.set_encoder.clear()
            self.set_encoder.addItem("Automatic (best available)", 'auto')
            for enc in available:
                self.set_encoder.addItem(hwaccel.name_of(enc), enc)
            idx = self.set_encoder.findData(hwaccel.preference())
            self.set_encoder.setCurrentIndex(max(0, idx))
            self.set_encoder.setEnabled(enabled and len(available) > 1)
            self.set_encoder.blockSignals(False)
            self.set_redetect.setEnabled(not checking)
            if checking:
                self.set_found.setText("Checking…")
            else:
                lines = []
                for enc in hwaccel.PREFERENCE:
                    if capture.PLATFORM in hwaccel.ENCODERS[enc][2]:
                        mark = "available" if enc in available else "not found"
                        lines.append(f"{hwaccel.name_of(enc)}: {mark}")
                self.set_found.setText("  ·  ".join(lines))
        state = "checking GPU…" if checking else (
            f"GPU: {hwaccel.name_of(active)}" if enabled else "CPU encoding")
        ffmpeg = "FFmpeg ready" if config.ffmpeg_available() else "FFmpeg not found"
        self.engine_state.setText(f"{ffmpeg} · {state}")

    # ----------------------------------------------------- navigation/theme #
    def _select(self, idx):
        trim_page = self._page('trim')[1].widget
        if self.stack.currentWidget() is trim_page and self.pages[idx].widget is not trim_page:
            self.trim.pause()
        self.stack.setCurrentIndex(idx)
        self.nav_group.button(idx).setChecked(True)
        page = self.pages[idx]
        self.page_title.setText(page.title)
        self.page_desc.setText(page.desc)
        self._refresh_nav_icons()

    def _page(self, key):
        for i, p in enumerate(self.pages):
            if p.key == key:
                return i, p
        raise KeyError(key)

    def _refresh_nav_icons(self):
        current = self.stack.currentIndex()
        for b in self.nav_buttons:
            i = self.nav_group.id(b)
            icons.bind(b, self.pages[i].icon, 'accent' if i == current else 'subtext', 17)

    def _toggle_theme(self):
        self.theme = 'light' if self.theme == 'dark' else 'dark'
        config.save_theme(self.theme)
        self._apply_theme()

    def _apply_theme(self):
        pal = THEMES[self.theme]
        icons.set_palette(pal)
        # App-wide, so dialogs, menus and popups follow the theme too.
        QApplication.instance().setStyleSheet(build_qss(pal))
        self._refresh_nav_icons()
        dark = self.theme == 'dark'
        icons.bind(self.theme_btn, 'ph.sun' if dark else 'ph.moon', 'subtext', 16)
        self._theme_label = "Light theme" if dark else "Dark theme"
        self.theme_btn.setToolTip("Switch to " + self._theme_label.lower())
        self._apply_collapse(self._collapsed or False, force=True)
        self.trim.apply_theme(pal)
        if hasattr(self, 'set_theme_seg'):
            self.set_theme_seg.blockSignals(True)
            self.set_theme_seg.set_value(self.theme)
            self.set_theme_seg.blockSignals(False)

    # -------------------------------------------------------- responsiveness #
    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._apply_collapse(self.width() < COLLAPSE_BELOW)

    def _apply_collapse(self, collapsed, force=False):
        if collapsed == self._collapsed and not force:
            return
        self._collapsed = collapsed
        self.sidebar.setFixedWidth(SIDEBAR_RAIL if collapsed else SIDEBAR_WIDE)
        flag = "true" if collapsed else "false"
        self.brand_text.setVisible(not collapsed)
        # Section captions keep their height in the rail, acting as group gaps.
        for sec in self.section_labels:
            sec.setText("" if collapsed else sec.property('full'))
        for b in self.nav_buttons:
            i = self.nav_group.id(b)
            b.setText("" if collapsed else "  " + self.pages[i].title.replace('&', '&&'))
            b.setToolTip(self.pages[i].title if collapsed else "")
            b.setProperty('collapsed', flag)
            repolish(b)
        self.theme_btn.setText("" if collapsed else "  " + self._theme_label)
        self.theme_btn.setProperty('collapsed', flag)
        repolish(self.theme_btn)
        self.engine_state.setVisible(not collapsed)

    # ----------------------------------------------------------- drag & drop #
    def _set_drop_active(self, active):
        # Re-styling the whole window on hover would be slow; use the status bar.
        self._drop_ok = active
        if active:
            self._status_before_drop = (self.status_label.text(), self.status_label.property('state'))
            self._set_status("Release to open the file", 'busy')
        elif getattr(self, '_status_before_drop', None):
            self._set_status(*self._status_before_drop)
            self._status_before_drop = None

    def drop_accepts(self, paths):
        return any(dnd.kind_of(p) is not None or dnd.is_unknown_file(p) for p in paths)

    def drop_handle(self, paths):
        current = self.pages[self.stack.currentIndex()]
        if current.accepts(paths) and current.take(paths):
            return
        kinds = [dnd.kind_of(p) for p in paths]
        for i, k in enumerate(kinds):
            if k is None and dnd.is_unknown_file(paths[i]):
                # Unfamiliar extension: ask FFmpeg what the file really is.
                info = media.probe(paths[i])
                kinds[i] = info.kind if info.ok else None
        key, batch = None, False
        if 'video' in kinds:
            key = 'cv'
        elif 'audio' in kinds:
            key = 'ca'
        elif 'image' in kinds:
            key = 'ci'
        elif 'dir' in kinds:
            counts = dnd.folder_counts(paths[kinds.index('dir')])
            key = ('cv' if counts['video'] >= max(1, counts['image'])
                   else 'ci' if counts['image'] else 'ca')
            batch = True
        if key is None:
            self._set_status("FFmpeg can't read that file.", 'error')
            return
        idx, page = self._page(key)
        if page.batch is not None:
            page.batch.setChecked(batch)
        target = page.source.usable_drop(paths)
        if target:
            page.source.setText(target)
            self._select(idx)
            self._set_status(f"Opened in {page.title}.")

    # ------------------------------------------------------------- recording #
    def _remember_rec_dir(self, path):
        if path and os.path.isdir(path):
            try:
                config.save_output_dir(path)
            except Exception:
                pass

    def _toggle_recording(self):
        if self.rec_process is None:
            self._start_recording()
        else:
            self._stop_recording()

    def _start_recording(self):
        out_dir = self.rec_src.text()
        if not out_dir or not os.path.isdir(out_dir):
            QMessageBox.information(self, "Choose a folder", "Choose where recordings should be saved first.")
            return
        problem = capture.screen_problem()
        if problem:
            QMessageBox.information(self, "Can't record the screen", problem)
            return
        mic = self.rec_mic.currentData() if self.rec_audio.isChecked() else None
        if self.rec_audio.isChecked() and mic is None:
            QMessageBox.information(self, "No audio input",
                                    "No microphone or other audio input is available. Connect "
                                    "one and press refresh, or untick “Record audio”.")
            return
        ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self._rec_out = os.path.join(out_dir, f"recording_{ts}.mp4")
        self._rec_mic = mic
        if not self._spawn_recording(hwaccel.active_encoder()):
            return
        self.rec_audio.setEnabled(False)
        self._on_rec_audio_toggled(self.rec_audio.isChecked())
        self._rec_start = time.time()
        self.rec_btn.setText("Stop recording")
        self.rec_btn.setObjectName("recording")
        icons.bind(self.rec_btn, 'ph.stop-fill', 'danger', 15)
        repolish(self.rec_btn)
        self.rec_timer_label.setText("00:00:00")
        what = f"screen and {self.rec_mic_name()}" if mic else "screen (no audio)"
        self.rec_state.setText(f"Recording the {what}…")
        self._set_status(f"Recording the {what}…", 'busy')
        self.rec_qtimer.start()

    def rec_mic_name(self):
        return self.rec_mic.currentText()

    def _screen_pixels(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            return None
        geo = screen.virtualGeometry()
        dpr = screen.devicePixelRatio()
        return int(geo.width() * dpr) // 2 * 2, int(geo.height() * dpr) // 2 * 2

    def _spawn_recording(self, enc):
        """Start FFmpeg capturing the screen; `enc` is a GPU encoder or None."""
        inputs, has_audio = capture.recording_inputs(self._rec_mic, self._screen_pixels())
        if enc:
            video = hwaccel.video_args(1, enc)
        else:
            video = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p']
        cmd = [config.FFMPEG, '-hide_banner', '-loglevel', 'error', *hwaccel.input_args(enc),
               *inputs, *video]
        if has_audio:
            cmd += ['-c:a', 'aac', '-b:a', '160k']
        cmd += ['-y', self._rec_out]
        self._rec_log = os.path.join(tempfile.gettempdir(), "mmmp_recording.log")
        try:
            log = open(self._rec_log, 'wb')
            self.rec_process = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                                stdout=subprocess.DEVNULL, stderr=log,
                                                creationflags=config.CREATE_NO_WINDOW)
            log.close()
        except Exception as e:
            QMessageBox.critical(self, "Recording failed", str(e))
            self.rec_process = None
            return False
        self._rec_enc = enc
        self._rec_with_audio = has_audio
        # If FFmpeg can't open the screen, the input or the encoder it exits at once.
        QTimer.singleShot(1500, self._check_recording_alive)
        return True

    def _check_recording_alive(self):
        proc = self.rec_process
        if proc is None or proc.poll() is None:
            return
        if self._rec_enc:
            # The GPU encoder refused (busy, unsupported size, ...): use the CPU.
            self._set_status("GPU encoder unavailable, recording on the CPU…", 'busy')
            self._discard_partial(self._rec_out)
            if self._spawn_recording(None):
                return
        # FFmpeg quit on its own: tell the user why instead of pretending.
        self.rec_process = None
        self.rec_qtimer.stop()
        self._reset_record_ui()
        try:
            with open(self._rec_log, 'r', encoding='utf-8', errors='replace') as f:
                reason = f.read().strip().splitlines()[-3:]
        except Exception:
            reason = []
        self.rec_state.setText("Recording failed")
        self._set_status("Recording failed.", 'error')
        hint_text = ("\n\nThe audio input may be in use by another app, or unplugged."
                     if self._rec_with_audio else "")
        if capture.PLATFORM == 'darwin':
            hint_text += ("\n\nCheck that this app is allowed under System Settings › "
                          "Privacy & Security › Screen Recording (and Microphone).")
        QMessageBox.warning(self, "Recording failed",
                            "FFmpeg stopped right after starting." + hint_text +
                            ("\n\nDetails:\n" + "\n".join(reason) if reason else ""))

    @staticmethod
    def _discard_partial(path):
        try:
            if path and os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass

    def _reset_record_ui(self):
        self.rec_btn.setText("Start recording")
        self.rec_btn.setObjectName("record")
        icons.bind(self.rec_btn, 'ph.record-fill', '#ffffff', 15)
        repolish(self.rec_btn)
        self.rec_audio.setEnabled(True)
        self._on_rec_audio_toggled(self.rec_audio.isChecked())

    def _update_rec_timer(self):
        elapsed = int(time.time() - self._rec_start)
        h, rem = divmod(elapsed, 3600)
        m, s = divmod(rem, 60)
        self.rec_timer_label.setText(f"{h:02d}:{m:02d}:{s:02d}")

    def _stop_recording(self, notify=True):
        self.rec_qtimer.stop()
        proc, self.rec_process = self.rec_process, None
        try:
            proc.stdin.write(b'q')
            proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.terminate()
        self._reset_record_ui()
        length = self.rec_timer_label.text()
        self.rec_state.setText(f"Saved a {length} recording")
        if os.path.exists(getattr(self, '_rec_out', "")):
            self._last_output = self._rec_out
            self._set_status(f"Recording saved: {os.path.basename(self._rec_out)}", 'ok')
            self.reveal_btn.show()
            if notify:
                audio = "with audio" if self._rec_with_audio else "without audio"
                enc = (f"\nEncoder: {hwaccel.name_of(self._rec_enc)} (GPU)" if self._rec_enc
                       else "\nEncoder: CPU (x264)")
                self._show_success(f"Recording saved ({length}, {audio}).{enc}\n\nSaved to:\n"
                                   f"{self._rec_out}", self._rec_out, "Recording saved")

    # ------------------------------------------------------ validation/launch #
    def _launch(self, task, params):
        if self.is_busy():
            QMessageBox.information(self, "Please wait", "Another task is still running.")
            return
        self.console.clear()
        self.progress.start()
        self.progress.show()
        self.progress.attention()           # make the just-started task easy to spot
        self.eta_label.setText("")
        self.eta_label.show()
        self.reveal_btn.hide()
        self.cancel_btn.show()
        self._taskbar_progress(0)
        for b in self._run_buttons:
            b.setEnabled(False)
        self._set_status("Starting…", 'busy')
        self.worker = Worker(task, params)
        self.worker.progress.connect(self._on_progress)
        self.worker.status.connect(lambda s: self._set_status(s.replace('...', '…'), 'busy'))
        self.worker.log.connect(self.console.appendPlainText)
        self.worker.done.connect(self._on_done)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _start(self, page):
        """Validate the page's source and launch its task."""
        problem = page.source.problem()
        if problem:
            QMessageBox.information(self, page.title, problem)
            return
        path = page.source.text()
        batch = page.batch is not None and page.batch.isChecked()
        mode = 'folder' if batch else 'single'
        if page.key == 'cv':
            self._launch('compress_videos' if batch else 'compress_video',
                         {'input': path, 'level': self.cv_level.level(),
                          'ext': self.cv_fmt.currentData(), 'hw': hwaccel.active_encoder()})
        elif page.key == 'cau':
            self._launch('compress_audios' if batch else 'compress_audio',
                         {'input': path, 'level': self.cau_level.level(),
                          'fmt': self.cau_fmt.currentData(), 'mono': self.cau_mono.isChecked()})
        elif page.key == 'ci':
            self._launch('compress_images' if batch else 'compress_image',
                         {'input': path, 'level': self.ci_level.level(),
                          'ext': self.ci_fmt.currentData()})
        elif page.key == 'ea':
            self._launch('extract_audio', {'input': path, 'mode': mode})
        elif page.key == 'ca':
            self._launch('convert_media', {'input': path, 'ext': self.ca_ext.currentText(),
                                           'mode': mode, 'kind': 'audio'})
        elif page.key == 'cim':
            self._launch('convert_media', {'input': path, 'ext': self.cim_ext.currentText(),
                                           'mode': mode, 'kind': 'image'})

    # ---------------------------------------------------------- task results #
    def _set_status(self, text, state=""):
        self.status_label.setText(text)
        if self.status_label.property('state') != state:
            self.status_label.setProperty('state', state)
            repolish(self.status_label)

    def _reset_buttons(self):
        for b in self._run_buttons:
            needs = b.property('needsMedia')
            b.setEnabled(needs is None or bool(needs))
        self.cancel_btn.hide()

    @staticmethod
    def _summary(message):
        lines = [l.strip() for l in message.splitlines() if l.strip()]
        keep = []
        for l in lines:
            if l.lower().startswith("saved to"):
                break
            keep.append(l.rstrip('.'))
        return "  ·  ".join(keep) if keep else "Done"

    def _on_progress(self, value):
        self.progress.setValue(value)
        self.eta_label.setText(self.progress.eta_text())
        self.setWindowTitle(f"{int(value)}% · {config.APP_NAME}")
        self._taskbar_progress(value)

    def _finish_progress(self):
        self.setWindowTitle(config.APP_NAME)
        self.eta_label.hide()
        self._taskbar_progress(None)

    def _taskbar_progress(self, value):
        """Mirror progress on the Windows taskbar button (no-op elsewhere)."""
        if QWinTaskbarButton is None or self.windowHandle() is None:
            return
        if self._taskbar is None:
            self._taskbar = QWinTaskbarButton(self)
            self._taskbar.setWindow(self.windowHandle())
        bar = self._taskbar.progress()
        if value is None:
            bar.reset()
            bar.hide()
        else:
            bar.setRange(0, 100)
            bar.setValue(int(value))
            bar.show()

    def _on_done(self, message, out_path):
        self.progress.setValue(100)
        self._finish_progress()
        self._reset_buttons()
        self._last_output = out_path
        self._set_status(self._summary(message), 'ok')
        self.reveal_btn.setVisible(bool(out_path))
        QTimer.singleShot(1500, lambda: None if self.is_busy() else self.progress.hide())
        QApplication.alert(self)
        self._show_success(message, out_path)

    def _show_success(self, message, out_path, title="Done"):
        """A success dialog with shortcuts to the result."""
        lines = [l.strip() for l in message.splitlines()]
        try:
            cut = next(i for i, l in enumerate(lines) if l.lower().startswith("saved to"))
        except StopIteration:
            cut = len(lines)
        summary = [l for l in lines[:cut] if l]
        out_path = os.path.normpath(out_path) if out_path else ""
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIconPixmap(icons.pixmap('ph.check-circle-fill', icons.palette()['success'], 40))
        box.setText(f"<b>{html.escape(summary[0] if summary else 'Finished')}</b>")
        details = [html.escape(l) for l in summary[1:]]
        if out_path:
            name = os.path.basename(out_path.rstrip('\\/')) or out_path
            folder = os.path.dirname(out_path.rstrip('\\/'))
            # Long paths have no spaces to wrap at: shorten the middle instead.
            folder = box.fontMetrics().elidedText(folder, Qt.ElideMiddle, 420)
            details.append(f"<span style='font-weight:600'>{html.escape(name)}</span><br>"
                           f"<span style='color:{icons.palette()['subtext']}'>"
                           f"in {html.escape(folder)}</span>")
        box.setInformativeText("<br>".join(details))
        # Room for long paths, and buttons sized to their text.
        box.setStyleSheet("QLabel#qt_msgbox_label, QLabel#qt_msgbox_informativelabel "
                          "{ min-width: 380px; }")
        open_btn = None
        if out_path and os.path.isfile(out_path):
            open_btn = box.addButton("Open", QMessageBox.ActionRole)
        folder_btn = box.addButton("Show in folder", QMessageBox.ActionRole) if out_path else None
        close_btn = box.addButton("Close", QMessageBox.RejectRole)
        for b in box.buttons():
            b.setMinimumWidth(b.fontMetrics().horizontalAdvance(b.text()) + 40)
            b.setCursor(Qt.PointingHandCursor)
        box.setDefaultButton(close_btn)
        box.setEscapeButton(close_btn)
        box.exec_()
        clicked = box.clickedButton()
        if clicked is open_btn and open_btn is not None:
            config.open_file(out_path)
        elif clicked is folder_btn and folder_btn is not None:
            config.open_in_explorer(out_path)

    def _on_failed(self, message):
        self._reset_buttons()
        self.progress.hide()
        self._finish_progress()
        self._set_status(message, 'error')
        if message.strip().lower() != "cancelled.":
            QMessageBox.warning(self, "Task failed", message)

    def _cancel_task(self):
        if self.is_busy():
            self.worker.cancel()
            self._set_status("Cancelling…", 'busy')

    def shutdown(self):
        """Stop everything running in the background. Qt aborts the whole
        process if a QThread object is destroyed while its thread still runs,
        so every helper thread (device listing, GPU detection, file probes,
        filmstrips) must be finished before the window goes away."""
        if self.rec_process is not None:
            self._stop_recording(notify=False)
        if self.is_busy():
            self.worker.cancel()
            self.worker.wait(10000)
        self.trim.shutdown()
        for thread in self.findChildren(QThread):
            if thread.isRunning():
                thread.quit()
                if not thread.wait(20000):          # FFmpeg calls time out well before this
                    thread.terminate()
                    thread.wait(2000)

    def closeEvent(self, event):
        self.shutdown()
        event.accept()
