# Multi-Media-Master-Pro GUI - User Guide

A desktop app for compressing, converting, trimming and recording video, audio and
images, built on FFmpeg. Runs on Windows, macOS and Linux, with optional GPU encoding.

![Trim & preview: play a clip, mark the part you want on the filmstrip, export it](docs/screenshots/trim-preview.png)

## 📋 Table of Contents
- [Overview](#overview)
- [Screenshots](#screenshots)
- [Features](#features)
- [System Requirements](#system-requirements)
- [Installation](#installation)
- [Building from Source](#building-from-source)
- [Usage Guide](#usage-guide)

## Overview

Multi-Media-Master-Pro is a professional, feature-rich GUI application for multimedia processing. Built with PyQt5, it provides an intuitive interface for video and audio compression, image compression, trimming, format conversion and screen recording. Drop in any file FFmpeg can read, pick a few options, and press one button.

## Screenshots

| | |
|---|---|
| ![Compress video with the GPU option](docs/screenshots/compress-video.png) | ![Progress bar with percentage and time left](docs/screenshots/progress.png) |
| **Compress video**: three quality levels, any output format, optional GPU encoding | **Progress**: percentage and time left in the status bar |
| ![Compress audio in the light theme](docs/screenshots/compress-audio-light.png) | ![Screen recorder with microphone input](docs/screenshots/screen-recorder.png) |
| **Compress audio** (light theme): MP3, AAC, Opus or Vorbis, optional mono | **Screen recorder**: full-screen capture with an audio input of your choice |
| ![Settings page](docs/screenshots/settings.png) | ![Trim & preview](docs/screenshots/trim-preview.png) |
| **Settings**: GPU encoder detection, FFmpeg version, theme | **Trim & preview**: frame-accurate in/out points on a zoomable timeline |

## Features

### Core Functionality
- **Video Compression**: Compress single videos or whole folders at three quality levels,
  on the CPU (x264) or on your GPU (NVIDIA NVENC, AMD AMF, Intel Quick Sync, Apple
  VideoToolbox, Linux VA-API)
- **Audio Compression**: Shrink music, voice notes and podcasts (MP3, AAC, Opus, Vorbis),
  optionally down-mixed to mono; never "compresses" to a higher bit rate than the source
- **Image Compression**: Compress single images or batch process with quality control
- **Audio Extraction**: Extract audio from video files in multiple formats (MP3, WAV, AAC, FLAC, OGG)
- **Audio Conversion**: Convert audio files between different formats
- **Image Conversion**: Convert images between different formats (JPG, PNG, BMP, GIF, WEBP, TIFF)
- **Screen Recording**: Record your screen with FFmpeg on Windows, macOS and Linux (X11),
  optionally with audio from an input you pick (a microphone; "Stereo Mix" on Windows or
  a "Monitor" source on Linux for system sound), GPU-encoded when enabled
- **Trim & Preview**: Play any video or audio file FFmpeg can decode, scrub a zoomable
  filmstrip/waveform timeline, mark in/out points and export the clip, either as a
  lossless fast copy or a frame-exact re-encode, optionally converting the format
  (e.g. save a video clip's sound as MP3)

### Advanced Features
- **Three Compression Levels**: 
  - Low: Best quality, larger file size (CRF 20 for video, Quality 95 for images)
  - Medium: Balanced quality and size (CRF 25 for video, Quality 85 for images)
  - High: Maximum compression, smaller file size (CRF 30 for video, Quality 70 for images)
- **GPU Acceleration**: The app tests which GPU encoders really work on your machine and
  asks once whether to use them; toggle it on any video page or in **Settings**. GPU
  encoding is typically 3-5x faster; files are somewhat larger at the same quality. A GPU
  encode that fails is redone on the CPU automatically
- **Progress You Can Read**: The progress bar shows the percentage and the time left,
  glows when a task starts so it's easy to find, and mirrors progress on the Windows
  taskbar and in the window title
- **Operation Cancellation**: Stop long-running tasks at any time
- **Batch Processing**: Tick "Batch" on Compress, Extract or Convert to process every file in a folder
- **Format Conversion**: Change file extensions during compression
- **Size Reporting**: Detailed file size reduction statistics
- **CSV Reports**: Batch operations generate CSV files with compression statistics
- **Every Format FFmpeg Reads**: Inputs accept ~360 video, audio and image extensions
  (RMVB, VOB, MXF, TTA, WavPack, EXR, JPEG XL, AVIF, tracker modules, game audio, ...).
  A file with an unfamiliar extension is identified by FFmpeg itself, and the app says
  what it is, or that FFmpeg can't read it. Sources whose container FFmpeg can't write
  are saved as MP4 / MP3 / JPEG instead
- **Drag and Drop**: Drop files or folders on a page's source area, or anywhere in the
  window; files the current page can't use open on the page that fits them
- **Responsive Layout**: The sidebar collapses to an icon rail on narrow windows, control
  rows wrap, and the UI scales cleanly at 100-200% display scaling
- **Light and Dark Themes**

**Trim & Preview shortcuts**: Space play/pause · I / O set in/out · Left/Right step a
frame (Shift: one second) · Home/End go to in/out · M mute · +/- zoom · Ctrl+O open

## System Requirements

### Minimum Requirements
- **Windows** 10 or 11 (x64)
- **macOS** 11 Big Sur or later (Apple Silicon or Intel)
- **Linux** x86_64 with glibc 2.35 or newer (Ubuntu 22.04+, Debian 12+, Fedora 36+, ...);
  screen recording needs an X11 session
- **RAM**: 4 GB recommended
- **FFmpeg**: bundled in every download

### Python Requirements (for running or building from source)
- **Python** 3.9 or newer (CI uses 3.11)
- Dependencies from `requirements.txt` (PyQt5, qtawesome); `requirements-dev.txt` adds
  pytest, PyInstaller and Pillow

## Installation

### Option 1: Download a Release (Recommended)

Download the package for your system from the
[Releases page](https://github.com/Muhammad-Ilyas-Ibrahim/Multi-Media-Master-Pro-GUI/releases):

| Platform | File |
|---|---|
| Windows | `MultiMediaMasterPro-X.Y.Z-windows-x64-setup.exe`, or the `-portable.zip` |
| macOS (Apple Silicon) | `MultiMediaMasterPro-X.Y.Z-macos-arm64.dmg` |
| macOS (Intel) | `MultiMediaMasterPro-X.Y.Z-macos-x64.dmg` |
| Linux | `MultiMediaMasterPro-X.Y.Z-linux-x86_64.AppImage`, or the `.tar.gz` |

FFmpeg is bundled in every package.

- **macOS**: drag the app to Applications. It isn't notarized by Apple, so the first
  time right-click it and choose **Open** (or run
  `xattr -dr com.apple.quarantine /Applications/MultiMediaMasterPro.app`). Allow Screen
  Recording / Microphone access when asked if you use the recorder.
- **Linux**: `chmod +x MultiMediaMasterPro-*.AppImage` and run it.

### Option 2: Running from Source

```bash
git clone https://github.com/Muhammad-Ilyas-Ibrahim/Multi-Media-Master-Pro-GUI.git
cd Multi-Media-Master-Pro-GUI
pip install -r requirements.txt
python scripts/fetch_ffmpeg.py   # macOS / Linux only: downloads FFmpeg to vendor/ffmpeg/
python main.py
```

On Windows, `ffmpeg.exe` comes with the repository (Git LFS: run `git lfs pull` if it is
missing). The repository's `ffmpeg.exe` only runs on Windows; on macOS and Linux
`scripts/fetch_ffmpeg.py` downloads a static build made for that system (FFmpeg-Builds
for Linux, ffmpeg.martin-riedl.de for macOS) and checks its published SHA-256. An FFmpeg
already on your PATH (e.g. Homebrew) works too, and `MMMP_FFMPEG=/path/to/ffmpeg`
overrides everything.

## Building from Source

```bash
build.bat            # Windows  -> dist\MultiMediaMasterPro\MultiMediaMasterPro.exe
./build.sh           # macOS    -> dist/MultiMediaMasterPro.app
./build.sh           # Linux    -> dist/MultiMediaMasterPro/MultiMediaMasterPro
```

Both call `scripts/build.py` (`--version X.Y.Z` stamps a version). Check a build with
`<app> --self-test`: it starts the UI headless, runs the bundled FFmpeg and lists the GPU
encoders it found.

### Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

### Releases (CI)

`.github/workflows/build-release.yml` runs the tests on Windows, macOS and Linux for every
push and pull request, builds all four packages, and self-tests each packaged app. Pushing
a tag publishes them in one GitHub Release with a `SHA256SUMS.txt`:

```bash
git tag v2.1.0 && git push origin v2.1.0
```

## Usage Guide

Every page works the same way: drop a file (or click the drop area to browse), adjust the
settings, and press the blue button. Tick **Batch** at the top of a page to process every
matching file in a folder instead. Progress, percentage and time left appear in the status
bar; when the task ends a dialog offers **Open** and **Show in folder**.

### Compress Video

1. Open **Compress video** and drop a video (tick **Batch** for a whole folder)
2. Choose a level: **Light** (CRF 20), **Balanced** (CRF 25, recommended) or **Strong** (CRF 30)
3. Optionally pick an output format, and tick **Use GPU acceleration** for a faster encode
4. Press **Compress**. Single files are saved next to the original as `name_compressed.ext`;
   batches go to `<folder>_compressed` with a `compression_data.csv` report

### Compress Audio

1. Open **Compress audio** and drop an audio file (or a video, to keep only its sound)
2. Choose a level (about 192, 128 or 96 kb/s), an output format (Automatic keeps MP3, AAC,
   Opus and OGG files in their format and turns lossless files into MP3), and **Mono** for
   speech
3. Press **Compress**

### Trim & Preview

Drop a video or audio file, play or scrub it, set the in/out points (or press I and O),
then **Export clip**. *Fast copy* is lossless and instant; *Precise* re-encodes for a
frame-exact cut (GPU-accelerated when enabled).

### Compress Image, Convert Image, Convert Audio, Extract Audio

Drop a file (or tick **Batch** for a folder), choose the options and press the button.
Results are saved next to the source; batches go to a new folder beside it.

### Screen Recording

1. Open **Screen recorder** and choose where recordings are saved (remembered)
2. Optionally tick **Record audio** and pick an input
3. Press **Start recording**, then **Stop recording**; files are named by date and time

### Settings

Turn GPU encoding on or off, choose which GPU encoder to use when several are available,
see which FFmpeg is in use, and switch between the dark and light themes.

## File Structure

```
Multi-Media-Master-Pro-GUI/
├── main.py                     # Entry point (run this)
├── mediamaster/                # Application package
│   ├── core/                   # Backend layer
│   │   ├── config.py           # Constants, paths, FFmpeg discovery, helpers
│   │   ├── hwaccel.py          # GPU encoder detection and FFmpeg arguments
│   │   ├── capture.py          # Screen / audio capture per OS
│   │   ├── media.py            # Media probing, filmstrip and waveform generation
│   │   ├── playback.py         # FFmpeg-driven audio/video preview engine
│   │   └── worker.py           # Background FFmpeg thread (all tasks)
│   └── ui/                     # Presentation layer
│       ├── icons.py            # Theme-aware Phosphor icons (qtawesome)
│       ├── theme.py            # Light/dark palettes + stylesheet
│       ├── dnd.py              # Drag-and-drop helpers
│       ├── widgets.py          # Layouts, source picker, form controls
│       ├── timeline.py         # Zoomable trim timeline
│       ├── video_view.py       # Preview surface
│       ├── trim_studio.py      # Trim & preview page
│       └── main_window.py      # Main window
├── scripts/
│   ├── build.py                # Cross-platform PyInstaller build
│   └── fetch_ffmpeg.py         # Downloads FFmpeg for macOS / Linux (verified)
├── tests/                      # pytest suite (runs in CI on all three OSes)
├── docs/screenshots/           # Images used in this README
├── build.bat / build.sh        # Local build wrappers
├── icon.ico                    # Application icon
├── ffmpeg.exe                  # FFmpeg for Windows (Git LFS)
├── requirements.txt            # Python dependencies
├── README.md                   # This file
└── .github/workflows/          # CI: builds the exe + installer and publishes a release
```

## License

This project is licensed under the **MIT License**.

See the [LICENSE](LICENSE) file for more information.

## Keywords

#MultiMediaMasterPro #MultiMedia-Master-Pro #Multi-Media-Master-Pro #MultimediaSoftware #MultimediaTools #VideoCompressor #VideoConverter #AudioConverter #ScreenRecorder #MediaConverter #VideoCompression #AudioConversion #FFmpeg #PythonApplication #PyQt5 #WindowsSoftware #OpenSourceSoftware #AllInOneMediaTool

## Contributing

Contributions are welcome! 

Feel free to open an issue or submit a pull request.
