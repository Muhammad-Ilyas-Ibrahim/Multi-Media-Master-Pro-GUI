"""Screen and microphone capture, per operating system.

    Windows   screen: gdigrab           audio: DirectShow (dshow)
    macOS     screen + audio: AVFoundation (one input carries both)
    Linux     screen: x11grab (X11)     audio: PulseAudio / PipeWire-pulse

Everything is discovered at runtime from the FFmpeg build in use, so a build
without a capture device simply reports "not available" instead of failing
halfway through a recording.
"""

import os
import re
import shutil
import subprocess
import sys

from PyQt5.QtCore import QThread, pyqtSignal

from . import config

PLATFORM = 'darwin' if sys.platform == 'darwin' else ('win32' if os.name == 'nt' else 'linux')
SCREEN_DEVICE = {'win32': 'gdigrab', 'darwin': 'avfoundation', 'linux': 'x11grab'}[PLATFORM]
AUDIO_DEVICE = {'win32': 'dshow', 'darwin': 'avfoundation', 'linux': 'pulse'}[PLATFORM]


def _run(args, timeout=15):
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout,
                           creationflags=config.CREATE_NO_WINDOW)
        return r.stdout.decode('utf-8', 'replace') + r.stderr.decode('utf-8', 'replace')
    except Exception:
        return ""


def ffmpeg_devices():
    """Names of the input devices compiled into this FFmpeg build."""
    text = _run([config.FFMPEG, '-hide_banner', '-devices'])
    found = set()
    for line in text.splitlines():
        m = re.match(r'\s*D[E ]?\s+(\S+)', line)
        if m:
            found.add(m.group(1))
    return found


def wayland_session():
    return PLATFORM == 'linux' and os.environ.get('XDG_SESSION_TYPE', '').lower() == 'wayland'


def screen_problem():
    """Why screen capture can't work here, or None."""
    if SCREEN_DEVICE not in ffmpeg_devices():
        return (f"This FFmpeg build has no {SCREEN_DEVICE} support, so the screen can't be "
                "recorded.")
    if PLATFORM == 'linux' and not os.environ.get('DISPLAY'):
        return "No X11 display was found ($DISPLAY is not set)."
    return None


# ------------------------------------------------------------------- audio #
_DSHOW_DEVICE = re.compile(r'\]\s+"(.+)"\s+\((audio|video|none)\)\s*$')
_DSHOW_ALT = re.compile(r'\]\s+Alternative name\s+"(.+)"\s*$')
_AVF_ITEM = re.compile(r'\]\s+\[(\d+)\]\s+(.+?)\s*$')


def _windows_audio():
    text = _run([config.FFMPEG, '-hide_banner', '-list_devices', 'true', '-f', 'dshow',
                 '-i', 'dummy'])
    devices, current = [], None
    for line in text.splitlines():
        m = _DSHOW_DEVICE.search(line)
        if m:
            current = [m.group(1), m.group(1)] if m.group(2) == 'audio' else None
            if current:
                devices.append(current)
            continue
        m = _DSHOW_ALT.search(line)
        if m and current is not None:
            current[1] = m.group(1)       # unique id: survives identical names
    return [tuple(d) for d in devices]


def _avfoundation_list():
    """(video devices, audio devices) as [(index, name)]."""
    text = _run([config.FFMPEG, '-hide_banner', '-f', 'avfoundation',
                 '-list_devices', 'true', '-i', ''])
    video, audio, section = [], [], None
    for line in text.splitlines():
        if 'video devices' in line:
            section = video
            continue
        if 'audio devices' in line:
            section = audio
            continue
        m = _AVF_ITEM.search(line)
        if m and section is not None:
            section.append((m.group(1), m.group(2)))
    return video, audio


def _pulse_sources():
    if not shutil.which('pactl'):
        return [("Default input", 'default')]
    text = _run(['pactl', 'list', 'sources'])
    sources, name = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('Name:'):
            name = line.split(':', 1)[1].strip()
        elif line.startswith('Description:') and name:
            sources.append((line.split(':', 1)[1].strip(), name))
            name = None
    return [("Default input", 'default')] + sources


def list_audio_inputs():
    """Recording inputs as [(display name, device id for FFmpeg)].

    On Linux, PulseAudio "Monitor of ..." sources record what the computer
    plays, so system sound needs no extra setup there.
    """
    if PLATFORM == 'win32':
        return _windows_audio()
    if PLATFORM == 'darwin':
        return [(name, idx) for idx, name in _avfoundation_list()[1]]
    return _pulse_sources()


def system_sound_hint():
    """How to record what the computer plays, for this OS."""
    if PLATFORM == 'win32':
        return ("To record what your PC plays, enable “Stereo Mix” in Windows Sound settings "
                "(Recording tab) and pick it here.")
    if PLATFORM == 'darwin':
        return ("macOS can't record system sound directly. Install a free loopback device such "
                "as BlackHole, then pick it here.")
    return "Pick a “Monitor of …” source to record what your computer plays."


# ------------------------------------------------------------------ commands #
def recording_inputs(mic_id=None, size=None):
    """FFmpeg input arguments for the screen (+ optional audio input).

    Returns (args, audio_mapped) where `audio_mapped` tells whether the
    command has an audio stream to encode.
    """
    common = ['-thread_queue_size', '1024']
    if PLATFORM == 'win32':
        args = common + ['-f', 'gdigrab', '-framerate', '30', '-i', 'desktop']
        if mic_id:
            args += common + ['-rtbufsize', '64M', '-f', 'dshow', '-i', f'audio={mic_id}',
                              '-map', '0:v', '-map', '1:a']
        return args, bool(mic_id)
    if PLATFORM == 'darwin':
        video, _audio = _avfoundation_list()
        screen = next((idx for idx, name in video if name.lower().startswith('capture screen')),
                      '1')
        target = f"{screen}:{mic_id if mic_id is not None and mic_id != '' else 'none'}"
        return common + ['-f', 'avfoundation', '-capture_cursor', '1', '-framerate', '30',
                         '-i', target], bool(mic_id)
    display = os.environ.get('DISPLAY', ':0.0')
    args = common + ['-f', 'x11grab', '-framerate', '30']
    if size:
        args += ['-video_size', f"{size[0]}x{size[1]}"]
    args += ['-i', display]
    if mic_id:
        args += common + ['-f', 'pulse', '-i', mic_id, '-map', '0:v', '-map', '1:a']
    return args, bool(mic_id)


class AudioInputsThread(QThread):
    """List recording devices without blocking the UI."""

    ready = pyqtSignal(list)

    def run(self):
        try:
            self.ready.emit(list_audio_inputs())
        except Exception:
            self.ready.emit([])
