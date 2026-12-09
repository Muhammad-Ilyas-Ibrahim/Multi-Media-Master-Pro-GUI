"""GPU (hardware) video encoding: detection, choice and FFmpeg arguments.

FFmpeg builds usually *contain* every vendor's encoder, but an encoder only
works when the matching GPU and driver are present. So detection runs a tiny
real test encode for each candidate instead of trusting `ffmpeg -encoders`.
Results are cached per FFmpeg binary (path + size + mtime), so the check runs
once, not on every start.

Quality levels mirror the CPU (x264) presets. Mapping, measured with SSIM on
1080p content against libx264 -preset medium:
    Light     CRF 20  ~ QP 24
    Balanced  CRF 25  ~ QP 30
    Strong    CRF 30  ~ QP 35
GPU encoders are several times faster but produce somewhat larger files at
equal quality; the UI says so where the choice is made.
"""

import os
import subprocess
import sys
import threading

from PyQt5.QtCore import QThread, pyqtSignal

from . import config

# id -> (display name, FFmpeg H.264 encoder, platforms it can exist on)
ENCODERS = {
    'nvenc': ("NVIDIA NVENC", 'h264_nvenc', ('win32', 'linux')),
    'amf': ("AMD AMF", 'h264_amf', ('win32',)),
    'qsv': ("Intel Quick Sync", 'h264_qsv', ('win32', 'linux')),
    'videotoolbox': ("Apple VideoToolbox", 'h264_videotoolbox', ('darwin',)),
    'vaapi': ("VA-API", 'h264_vaapi', ('linux',)),
}
# Preference when several work: dedicated GPUs first, then integrated.
PREFERENCE = ('nvenc', 'amf', 'videotoolbox', 'qsv', 'vaapi')

# Level 0 is "near-lossless" (used by precise trims); 1-3 are the compression levels.
_QP = {0: 20, 1: 24, 2: 30, 3: 35}          # H.264 QP for each level
_CRF = {0: 18, 1: 20, 2: 25, 3: 30}         # libx264 equivalents
_VT_QUALITY = {0: 80, 1: 70, 2: 55, 3: 42}  # VideoToolbox -q:v (1-100, higher = better)
_VT_BITRATE_FACTOR = {0: 1.0, 1: 0.8, 2: 0.5, 3: 0.3}
VAAPI_DEVICE = '/dev/dri/renderD128'

_lock = threading.Lock()
_cache = None                                 # {'key': ..., 'available': [...], 'vt_cq': bool}


def _platform():
    return 'darwin' if sys.platform == 'darwin' else ('win32' if os.name == 'nt' else 'linux')


def name_of(enc_id):
    return ENCODERS[enc_id][0] if enc_id in ENCODERS else "CPU"


def _binary_key():
    try:
        st = os.stat(config.FFMPEG)
        return f"{config.FFMPEG}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        return config.FFMPEG


def _try_encode(args, pre=()):
    cmd = [config.FFMPEG, '-hide_banner', '-loglevel', 'error', '-nostdin', *pre,
           '-f', 'lavfi', '-i', 'testsrc2=s=320x240:r=30:d=0.4'] + args + ['-f', 'null', '-']
    try:
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=20, creationflags=config.CREATE_NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


def _compiled_encoders():
    try:
        r = subprocess.run([config.FFMPEG, '-hide_banner', '-encoders'], capture_output=True,
                           timeout=20, creationflags=config.CREATE_NO_WINDOW)
        return r.stdout.decode('utf-8', 'replace')
    except Exception:
        return ""


def detect(force=False):
    """Return {'available': [ids that really work], 'vt_cq': bool}. Slow
    (a few test encodes) unless cached; call from a background thread."""
    global _cache
    with _lock:
        key = _binary_key()
        if not force:
            if _cache and _cache.get('key') == key:
                return _cache
            saved = config.load_setting('gpu_detect')
            if isinstance(saved, dict) and saved.get('key') == key:
                _cache = saved
                return _cache
        listed = _compiled_encoders()
        plat = _platform()
        available, vt_cq = [], False
        for enc_id in PREFERENCE:
            label, encoder, platforms = ENCODERS[enc_id]
            if plat not in platforms or encoder not in listed:
                continue
            if enc_id == 'vaapi':
                if not os.path.exists(VAAPI_DEVICE):
                    continue
                ok = _try_encode(['-vf', 'format=nv12,hwupload', '-c:v', encoder, '-qp', '30'],
                                 pre=('-vaapi_device', VAAPI_DEVICE))
            elif enc_id == 'videotoolbox':
                # Constant-quality mode exists only on Apple Silicon.
                vt_cq = _try_encode(['-c:v', encoder, '-q:v', '55'])
                ok = vt_cq or _try_encode(['-c:v', encoder, '-b:v', '2M'])
            else:
                ok = _try_encode(video_args(2, enc_id))
            if ok:
                available.append(enc_id)
        _cache = {'key': key, 'available': available, 'vt_cq': vt_cq}
        config.save_setting('gpu_detect', _cache)
        return _cache


def cached():
    """Detection result if already known (memory or disk), else None."""
    if _cache and _cache.get('key') == _binary_key():
        return _cache
    saved = config.load_setting('gpu_detect')
    if isinstance(saved, dict) and saved.get('key') == _binary_key():
        return saved
    return None


# --------------------------------------------------------------- user choice #
def preference():
    """'auto' (best available GPU), 'cpu', or a specific encoder id."""
    pref = config.load_setting('gpu_mode', 'auto')
    return pref if pref in ('auto', 'cpu') or pref in ENCODERS else 'auto'


def set_preference(mode):
    config.save_setting('gpu_mode', mode)


def is_enabled():
    return bool(config.load_setting('gpu_enabled', False))


def set_enabled(on):
    config.save_setting('gpu_enabled', bool(on))


def active_encoder():
    """The GPU encoder id to use for the next job, or None for the CPU."""
    if not is_enabled():
        return None
    info = cached()
    if not info or not info['available']:
        return None
    pref = preference()
    if pref == 'cpu':
        return None
    if pref in info['available']:
        return pref
    return info['available'][0]


# ----------------------------------------------------------- ffmpeg arguments #
def video_args(level, enc_id=None, src_kbps=0):
    """Output arguments for an H.264 encode at a quality level (0-3).
    `enc_id` None means the CPU (libx264)."""
    level = level if level in _QP else 2
    qp = _QP[level]
    if enc_id == 'nvenc':
        return ['-c:v', 'h264_nvenc', '-preset', 'p5', '-tune', 'hq', '-rc', 'vbr',
                '-cq', str(qp), '-b:v', '0', '-pix_fmt', 'yuv420p']
    if enc_id == 'amf':
        return ['-c:v', 'h264_amf', '-usage', 'transcoding', '-quality', 'balanced',
                '-rc', 'cqp', '-qp_i', str(qp), '-qp_p', str(qp), '-qp_b', str(qp + 2),
                '-pix_fmt', 'yuv420p']
    if enc_id == 'qsv':
        return ['-c:v', 'h264_qsv', '-preset', 'medium', '-global_quality', str(qp),
                '-pix_fmt', 'nv12']
    if enc_id == 'videotoolbox':
        info = cached() or {}
        if info.get('vt_cq', True):
            return ['-c:v', 'h264_videotoolbox', '-q:v', str(_VT_QUALITY[level]),
                    '-pix_fmt', 'yuv420p']
        default = {0: 12000, 1: 8000, 2: 4500, 3: 2500}[level]
        kbps = int(src_kbps * _VT_BITRATE_FACTOR[level]) if src_kbps else default
        return ['-c:v', 'h264_videotoolbox', '-b:v', f"{max(500, kbps)}k", '-pix_fmt', 'yuv420p']
    if enc_id == 'vaapi':
        return ['-vf', 'format=nv12,hwupload', '-c:v', 'h264_vaapi', '-qp', str(qp)]
    # Near-lossless trims favour speed; compression favours size.
    preset = 'veryfast' if level == 0 else 'medium'
    return ['-c:v', 'libx264', '-preset', preset, '-crf', str(_CRF[level]), '-pix_fmt', 'yuv420p']


def input_args(enc_id):
    """Arguments that must come before `-i` for some encoders."""
    if enc_id == 'vaapi':
        return ['-vaapi_device', VAAPI_DEVICE]
    return []


class DetectThread(QThread):
    """Run detection without blocking the UI."""

    ready = pyqtSignal(object)

    def __init__(self, force=False, parent=None):
        super().__init__(parent)
        self.force = force

    def run(self):
        try:
            self.ready.emit(detect(self.force))
        except Exception:
            self.ready.emit({'available': [], 'vt_cq': False})
