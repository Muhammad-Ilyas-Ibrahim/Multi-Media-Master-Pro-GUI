"""Background FFmpeg worker thread. Never blocks the UI.

Every task reports progress (0-100), a status line, FFmpeg's log, and ends
with either `done(message, output_path)` or `failed(message)`.

Video encodes can run on a GPU (params['hw'] = encoder id from hwaccel). If a
GPU encode fails for any reason the job is retried on the CPU automatically,
so a driver problem never costs the user a failed task.
"""

import os
import csv
import subprocess

from PyQt5.QtCore import QThread, pyqtSignal

from . import config
from . import hwaccel
from . import media


class Worker(QThread):
    progress = pyqtSignal(int)
    status = pyqtSignal(str)
    log = pyqtSignal(str)
    done = pyqtSignal(str, str)      # message, path to reveal
    failed = pyqtSignal(str)

    def __init__(self, task, params):
        super().__init__()
        self.task = task
        self.p = params
        self._cancel = False

    def cancel(self):
        self._cancel = True

    # -- ffmpeg helpers --------------------------------------------------- #
    @staticmethod
    def _duration(path):
        return media.probe(path).duration_ms / 1000.0

    @staticmethod
    def _time_from_line(line):
        try:
            if 'time=' in line:
                t = line.split('time=')[1].split(' ')[0].strip()
                h, m, s = t.split(':')
                return float(h) * 3600 + float(m) * 60 + float(s)
        except Exception:
            pass
        return None

    def _run(self, cmd, duration, base, span):
        """Run ffmpeg, mapping its time= output onto [base, base+span]."""
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, universal_newlines=True, errors='replace',
            creationflags=config.CREATE_NO_WINDOW)
        last = base
        while True:
            if self._cancel:
                proc.terminate()
                return 1
            line = proc.stderr.readline()
            if not line:
                if proc.poll() is not None:
                    break
                continue
            self.log.emit(line.rstrip())
            cur = self._time_from_line(line)
            if cur is not None and duration > 0:
                val = int(base + min(cur / duration, 1.0) * span)
                if val > last:
                    last = val
                    self.progress.emit(min(val, base + span))
        proc.wait()
        return proc.returncode

    def _encode_video(self, build, duration, base, span):
        """Run `build(enc_id)` on the requested GPU, falling back to the CPU.

        Returns (return_code, encoder id actually used or None for CPU).
        """
        enc = self.p.get('hw')
        rc = self._run(build(enc), duration, base, span)
        if rc != 0 and enc and not self._cancel:
            self.log.emit(f"{hwaccel.name_of(enc)} could not encode this file; "
                          "retrying on the CPU.")
            self.status.emit("GPU encode failed, retrying on the CPU...")
            self.progress.emit(base)
            rc = self._run(build(None), duration, base, span)
            enc = None
        return rc, enc

    @staticmethod
    def _encoder_line(enc):
        return f"Encoder: {hwaccel.name_of(enc)} (GPU)" if enc else "Encoder: CPU (x264)"

    def run(self):
        try:
            getattr(self, self.task)()
        except Exception as e:
            self.failed.emit(str(e))

    _AUDIO_BITRATE = {1: "128k", 2: "96k", 3: "64k"}

    @staticmethod
    def _image_quality(level):
        return {1: "3", 2: "6", 3: "12"}[level]

    @staticmethod
    def _reduction(original_kb, new_kb):
        msg = f"Original: {config.human_size(original_kb)}\nNew: {config.human_size(new_kb)}"
        if original_kb:
            msg += f"\nReduction: {((original_kb - new_kb) / original_kb * 100):.1f}%"
        return msg

    @staticmethod
    def _batch_dst(out_dir, fname, ext, used):
        """Output path for one file of a batch. Two sources that would map to
        the same name (clip.rm and clip.vob -> clip.mp4) keep their original
        format in the name instead of overwriting each other."""
        stem, src_ext = os.path.splitext(fname)
        name = f"{stem}.{ext}"
        if name.lower() in used:
            name = f"{stem}_{src_ext.lstrip('.').lower()}.{ext}"
        used.add(name.lower())
        return os.path.join(out_dir, name)

    @staticmethod
    def _folder_files(folder, exts):
        suffixes = tuple('.' + e for e in exts)
        return sorted(f for f in os.listdir(folder)
                      if f.lower().endswith(suffixes) and os.path.isfile(os.path.join(folder, f)))

    # -------------------------------------------------------------- video #
    def _video_cmd(self, src, dst, level, src_kbps):
        def build(enc):
            return ([config.FFMPEG, '-hide_banner', '-nostdin', *hwaccel.input_args(enc),
                     '-i', src, *hwaccel.video_args(level, enc, src_kbps),
                     '-c:a', 'aac', '-b:a', self._AUDIO_BITRATE[level],
                     '-movflags', '+faststart', '-y', dst])
        return build

    def compress_video(self):
        inp = self.p['input']; level = self.p['level']
        ext = self.p.get('ext') or config.output_ext(config.ext_of(inp), 'video')
        self.status.emit("Analyzing video..."); self.progress.emit(2)
        info = media.probe(inp)
        original = config.file_size_kb(inp)
        d, name = os.path.split(inp); stem = os.path.splitext(name)[0]
        out = config.unique_path(os.path.join(d, f"{stem}_compressed.{ext}"))
        enc = self.p.get('hw')
        self.status.emit(f"Compressing video on {'the GPU' if enc else 'the CPU'}...")
        self.progress.emit(4)
        rc, used = self._encode_video(self._video_cmd(inp, out, level, info.bitrate_kbps),
                                      info.duration_ms / 1000.0, 4, 95)
        if self._cancel:
            self._discard(out); self.failed.emit("Cancelled."); return
        if rc != 0:
            self._discard(out); self.failed.emit("FFmpeg failed to compress the video."); return
        self.progress.emit(100)
        msg = (f"Video compressed.\n\n{self._reduction(original, config.file_size_kb(out))}\n"
               f"{self._encoder_line(used)}\n\nSaved to:\n{out}")
        self.done.emit(msg, out)

    def compress_videos(self):
        self._batch_compress(config.VIDEO_EXTS, kind='video')

    # -------------------------------------------------------------- image #
    def compress_image(self):
        inp = self.p['input']; level = self.p['level']
        ext = self.p.get('ext') or config.output_ext(config.ext_of(inp), 'image')
        original = config.file_size_kb(inp)
        d, name = os.path.split(inp); stem = os.path.splitext(name)[0]
        out = config.unique_path(os.path.join(d, f"{stem}_compressed.{ext}"))
        self.status.emit("Compressing image..."); self.progress.emit(30)
        rc = self._run([config.FFMPEG, '-hide_banner', '-nostdin', '-i', inp,
                        '-q:v', self._image_quality(level), '-y', out], 0, 30, 0)
        if rc != 0:
            self._discard(out); self.failed.emit("FFmpeg failed to compress the image."); return
        self.progress.emit(100)
        self.done.emit(f"Image compressed.\n\n{self._reduction(original, config.file_size_kb(out))}"
                       f"\n\nSaved to:\n{out}", out)

    def compress_images(self):
        self._batch_compress(config.IMAGE_EXTS, kind='image')

    # -------------------------------------------------------------- audio #
    # Target bit rates (kb/s, stereo) per output codec and level.
    _AUDIO_TARGETS = {
        'mp3': ('libmp3lame', {1: 192, 2: 128, 3: 96}),
        'm4a': ('aac', {1: 160, 2: 112, 3: 80}),
        'aac': ('aac', {1: 160, 2: 112, 3: 80}),
        'opus': ('libopus', {1: 128, 2: 96, 3: 64}),
        'ogg': ('libvorbis', {1: 160, 2: 112, 3: 80}),
    }

    def _audio_cmd(self, src, dst, out_ext, level, mono, src_kbps):
        codec, table = self._AUDIO_TARGETS[out_ext]
        kbps = table[level]
        if mono:
            kbps = max(32, int(kbps * 0.6))
        if src_kbps:
            # Never "compress" to a higher bit rate than the source already has.
            kbps = min(kbps, max(32, int(src_kbps * 0.8)))
        cmd = [config.FFMPEG, '-hide_banner', '-nostdin', '-i', src, '-map', '0:a:0']
        if out_ext in ('mp3', 'm4a'):
            # Keep embedded cover art where the container supports it.
            cmd += ['-map', '0:v?', '-c:v', 'copy', '-disposition:v', 'attached_pic']
        cmd += ['-c:a', codec, '-b:a', f"{kbps}k"]
        if mono:
            cmd += ['-ac', '1']
        if out_ext == 'opus':
            cmd += ['-vbr', 'on']
        return cmd + ['-map_metadata', '0', '-y', dst], kbps

    def _audio_out_ext(self, src):
        fmt = self.p.get('fmt')
        if fmt:
            return fmt
        src_ext = config.ext_of(src)
        # Lossy sources keep their format; lossless/raw ones become MP3.
        return src_ext if src_ext in self._AUDIO_TARGETS else 'mp3'

    def compress_audio(self):
        inp = self.p['input']; level = self.p['level']; mono = bool(self.p.get('mono'))
        out_ext = self._audio_out_ext(inp)
        info = media.probe(inp)
        original = config.file_size_kb(inp)
        d, name = os.path.split(inp); stem = os.path.splitext(name)[0]
        out = config.unique_path(os.path.join(d, f"{stem}_compressed.{out_ext}"))
        cmd, kbps = self._audio_cmd(inp, out, out_ext, level, mono, info.bitrate_kbps)
        self.status.emit("Compressing audio..."); self.progress.emit(4)
        rc = self._run(cmd, info.duration_ms / 1000.0, 4, 95)
        if self._cancel:
            self._discard(out); self.failed.emit("Cancelled."); return
        if rc != 0:
            self._discard(out); self.failed.emit("FFmpeg failed to compress the audio."); return
        new = config.file_size_kb(out)
        self.progress.emit(100)
        note = ""
        if original and new >= original * 0.95:
            note = "\nThe source was already well compressed, so the saving is small."
        self.done.emit(f"Audio compressed.\n\n{self._reduction(original, new)}\n"
                       f"Format: {out_ext.upper()}, {kbps} kb/s{' mono' if mono else ''}{note}"
                       f"\n\nSaved to:\n{out}", out)

    def compress_audios(self):
        self._batch_compress(config.AUDIO_EXTS, kind='audio')

    # -------------------------------------------------------------- batch #
    def _batch_compress(self, exts, kind):
        folder = self.p['input']; level = self.p['level']; new_ext = self.p.get('ext')
        files = self._folder_files(folder, exts)
        if not files:
            self.failed.emit("No matching media files found in that folder."); return
        out_dir = folder.rstrip('/\\') + "_compressed"; os.makedirs(out_dir, exist_ok=True)
        csv_path = os.path.join(out_dir, 'compression_data.csv'); total = len(files)
        self.status.emit(f"Found {total} file(s). Starting batch...")
        gpu_used = cpu_used = 0
        failures = []
        with open(csv_path, 'w', newline='') as cf:
            w = csv.writer(cf)
            w.writerow(['File', 'Original (KB)', 'Compressed (KB)', 'Reduction (%)'])
            used = set()
            for i, fname in enumerate(files):
                if self._cancel:
                    self.failed.emit("Cancelled."); return
                src = os.path.join(folder, fname)
                base = int(i / total * 100); span = max(1, int(100 / total))
                self.status.emit(f"Processing {i+1}/{total}: {fname}")
                orig = config.file_size_kb(src)
                if kind == 'video':
                    ext = new_ext or config.output_ext(config.ext_of(fname), 'video')
                    dst = self._batch_dst(out_dir, fname, ext, used)
                    info = media.probe(src)
                    rc, enc = self._encode_video(self._video_cmd(src, dst, level, info.bitrate_kbps),
                                                 info.duration_ms / 1000.0, base, span)
                    if rc == 0:
                        gpu_used += 1 if enc else 0
                        cpu_used += 0 if enc else 1
                elif kind == 'audio':
                    out_ext = self._audio_out_ext(src)
                    dst = self._batch_dst(out_dir, fname, out_ext, used)
                    info = media.probe(src)
                    cmd, _kbps = self._audio_cmd(src, dst, out_ext, level,
                                                 bool(self.p.get('mono')), info.bitrate_kbps)
                    rc = self._run(cmd, info.duration_ms / 1000.0, base, span)
                else:
                    ext = new_ext or config.output_ext(config.ext_of(fname), 'image')
                    dst = self._batch_dst(out_dir, fname, ext, used)
                    rc = self._run([config.FFMPEG, '-hide_banner', '-nostdin', '-i', src,
                                    '-q:v', self._image_quality(level), '-y', dst], 0, 0, 0)
                    self.progress.emit(base + span)
                if rc != 0:
                    failures.append(fname)
                    self._discard(dst)
                    self.log.emit(f"Failed: {fname}")
                    continue
                comp = config.file_size_kb(dst)
                red = f"{((orig-comp)/orig*100):.1f}" if orig else "0"
                w.writerow([fname, orig, comp, red]); self.log.emit(f"Done: {fname}  ({red}% smaller)")
        self.progress.emit(100)
        ok = total - len(failures)
        msg = f"Batch complete. {ok} of {total} file(s) compressed."
        if failures:
            msg += f"\n{len(failures)} could not be processed (see the log)."
        if kind == 'video' and ok:
            if gpu_used and cpu_used:
                msg += f"\n{gpu_used} encoded on the GPU, {cpu_used} on the CPU."
            elif gpu_used:
                msg += f"\nEncoder: {hwaccel.name_of(self.p.get('hw'))} (GPU)"
        self.done.emit(f"{msg}\n\nSaved to:\n{out_dir}", out_dir)

    # ---------------------------------------------------------- extract/convert #
    def extract_audio(self):
        mode = self.p['mode']; inp = self.p['input']
        if mode == 'single':
            d, name = os.path.split(inp)
            out = config.unique_path(os.path.join(d, os.path.splitext(name)[0] + '.mp3'))
            dur = self._duration(inp); self.status.emit("Extracting audio..."); self.progress.emit(6)
            rc = self._run([config.FFMPEG, '-hide_banner', '-nostdin', '-i', inp,
                            '-q:a', '0', '-map', 'a', '-y', out], dur, 6, 90)
            if rc != 0:
                self._discard(out); self.failed.emit("FFmpeg failed to extract audio."); return
            self.progress.emit(100); self.done.emit(f"Audio extracted.\n\nSaved to:\n{out}", out)
        else:
            files = self._folder_files(inp, config.VIDEO_EXTS)
            if not files:
                self.failed.emit("No video files found in that folder."); return
            out_dir = inp.rstrip('/\\') + "_audio"; os.makedirs(out_dir, exist_ok=True); total = len(files)
            used = set()
            for i, fname in enumerate(files):
                if self._cancel:
                    self.failed.emit("Cancelled."); return
                src = os.path.join(inp, fname); dst = self._batch_dst(out_dir, fname, 'mp3', used)
                self.status.emit(f"Extracting {i+1}/{total}: {fname}")
                base = int(i / total * 100); span = max(1, int(100 / total))
                self._run([config.FFMPEG, '-hide_banner', '-nostdin', '-i', src,
                           '-q:a', '0', '-map', 'a', '-y', dst], self._duration(src), base, span)
            self.progress.emit(100)
            self.done.emit(f"Extracted audio from {total} file(s).\n\nSaved to:\n{out_dir}", out_dir)

    def convert_media(self):
        mode = self.p['mode']; inp = self.p['input']; ext = self.p['ext']; kind = self.p['kind']
        if mode == 'single':
            d, name = os.path.split(inp)
            out = config.unique_path(os.path.join(d, os.path.splitext(name)[0] + f'.{ext}'))
            dur = self._duration(inp) if kind == 'audio' else 0
            self.status.emit(f"Converting to .{ext}..."); self.progress.emit(20 if kind == 'image' else 6)
            rc = self._run([config.FFMPEG, '-hide_banner', '-nostdin', '-i', inp, '-y', out],
                           dur, 6, 90)
            if rc != 0:
                self._discard(out); self.failed.emit("FFmpeg failed to convert the file."); return
            self.progress.emit(100); self.done.emit(f"Converted.\n\nSaved to:\n{out}", out)
        else:
            src_exts = config.AUDIO_EXTS if kind == 'audio' else config.IMAGE_EXTS
            files = self._folder_files(inp, src_exts)
            if not files:
                self.failed.emit("No matching files found in that folder."); return
            out_dir = inp.rstrip('/\\') + f"_{ext}"; os.makedirs(out_dir, exist_ok=True); total = len(files)
            used = set()
            for i, fname in enumerate(files):
                if self._cancel:
                    self.failed.emit("Cancelled."); return
                src = os.path.join(inp, fname); dst = self._batch_dst(out_dir, fname, ext, used)
                self.status.emit(f"Converting {i+1}/{total}: {fname}")
                base = int(i / total * 100); span = max(1, int(100 / total))
                dur = self._duration(src) if kind == 'audio' else 0
                self._run([config.FFMPEG, '-hide_banner', '-nostdin', '-i', src, '-y', dst],
                          dur, base, span)
                if kind == 'image':
                    self.progress.emit(base + span)
            self.progress.emit(100)
            self.done.emit(f"Converted {total} file(s) to .{ext}.\n\nSaved to:\n{out_dir}", out_dir)

    # --------------------------------------------------------------- trim #
    # Encoder choices per output container, used when a trim is re-encoded.
    _AUDIO_CODECS = {
        'mp3': ['-c:a', 'libmp3lame', '-q:a', '2'],
        'wav': ['-c:a', 'pcm_s16le'],
        'flac': ['-c:a', 'flac'],
        'm4a': ['-c:a', 'aac', '-b:a', '192k'],
        'm4b': ['-c:a', 'aac', '-b:a', '192k'],
        'aac': ['-c:a', 'aac', '-b:a', '192k'],
        'ogg': ['-c:a', 'libvorbis', '-q:a', '5'],
        'oga': ['-c:a', 'libvorbis', '-q:a', '5'],
        'opus': ['-c:a', 'libopus', '-b:a', '160k'],
        'wma': ['-c:a', 'wmav2', '-b:a', '192k'],
        'aiff': ['-c:a', 'pcm_s16be'],
        'aif': ['-c:a', 'pcm_s16be'],
        'mka': ['-c:a', 'flac'],
    }
    # Containers that don't take H.264: CPU encoders only.
    _OTHER_VIDEO_CODECS = {
        'webm': ['-c:v', 'libvpx-vp9', '-crf', '32', '-b:v', '0', '-row-mt', '1',
                 '-deadline', 'good', '-cpu-used', '4', '-c:a', 'libopus', '-b:a', '128k'],
        'wmv': ['-c:v', 'wmv2', '-q:v', '3', '-c:a', 'wmav2', '-b:a', '192k'],
        'asf': ['-c:v', 'wmv2', '-q:v', '3', '-c:a', 'wmav2', '-b:a', '192k'],
        'mpg': ['-c:v', 'mpeg2video', '-q:v', '3', '-c:a', 'mp2', '-b:a', '192k'],
        'mpeg': ['-c:v', 'mpeg2video', '-q:v', '3', '-c:a', 'mp2', '-b:a', '192k'],
        'ogv': ['-c:v', 'libtheora', '-q:v', '8', '-c:a', 'libvorbis', '-q:a', '5'],
    }

    def trim_media(self):
        """Cut [start_ms, end_ms] out of a video or audio file.

        params:
            input       source path
            start_ms    in point
            end_ms      out point
            precise     re-encode for a frame-exact cut (else stream copy)
            out_ext     target extension, or None to keep the source's
            audio_only  drop the picture (e.g. export a clip's sound as MP3)
            hw          GPU encoder id for H.264 re-encodes, or None
        """
        inp = self.p['input']
        start_ms = max(0, int(self.p.get('start_ms', 0)))
        end_ms = int(self.p.get('end_ms', 0))
        audio_only = bool(self.p.get('audio_only', False))
        src_ext = config.ext_of(inp)
        precise = bool(self.p.get('precise', False))
        out_ext = (self.p.get('out_ext') or '').lower()
        if not out_ext:
            kind = config.kind_of_ext(src_ext) or ('video' if self.p.get('has_video', True) else 'audio')
            if kind == 'image':
                kind = 'video'
            writable = config.WRITABLE_VIDEO if kind == 'video' else config.WRITABLE_AUDIO
            if src_ext in writable:
                out_ext = src_ext
            elif precise:
                out_ext = 'mp4' if kind == 'video' else 'mp3'
            else:
                # Matroska can hold almost any codec, so a lossless copy of a
                # file whose own container FFmpeg can't write still works.
                out_ext = 'mkv' if kind == 'video' else 'mka'
        # A container change can't be stream-copied reliably, so encode it.
        same_family = out_ext == src_ext or (out_ext in ('mkv', 'mka') and not self.p.get('out_ext'))
        precise = precise or not same_family or audio_only

        d, name = os.path.split(inp); stem = os.path.splitext(name)[0]
        out = config.unique_path(os.path.join(d, f"{stem}_trimmed.{out_ext}"))
        dur = max(0.0, (end_ms - start_ms) / 1000.0)
        if dur <= 0:
            self.failed.emit("The trim range is empty."); return

        def is_h264(precise, out_ext):
            is_audio_target = audio_only or (out_ext in config.AUDIO_EXTS
                                             and out_ext not in config.VIDEO_EXTS)
            return precise and not is_audio_target and out_ext not in self._OTHER_VIDEO_CODECS

        def build(precise, out_ext, out, enc):
            is_audio_target = audio_only or (out_ext in config.AUDIO_EXTS
                                             and out_ext not in config.VIDEO_EXTS)
            h264 = is_h264(precise, out_ext)
            pre = hwaccel.input_args(enc) if h264 else []
            cmd = [config.FFMPEG, '-hide_banner', '-nostdin', *pre,
                   '-ss', f"{start_ms / 1000.0:.3f}", '-i', inp, '-t', f"{dur:.3f}"]
            if precise and is_audio_target:
                cmd += ['-vn', '-sn', '-dn'] + self._AUDIO_CODECS.get(out_ext, [])
            elif precise and not h264:
                cmd += ['-sn', '-dn'] + self._OTHER_VIDEO_CODECS[out_ext]
            elif h264:
                audio = (['-c:a', 'libmp3lame', '-q:a', '2'] if out_ext == 'avi'
                         else ['-c:a', 'aac', '-b:a', '192k'])
                cmd += ['-sn', '-dn'] + hwaccel.video_args(0, enc) + audio
                if out_ext in ('mp4', 'm4v', 'mov'):
                    cmd += ['-movflags', '+faststart']
            else:
                # Input-side -ss seeks to the keyframe at/before the in point.
                cmd += ['-map', '0:v?', '-map', '0:a?', '-c', 'copy',
                        '-avoid_negative_ts', 'make_zero']
            return cmd + ['-map_metadata', '0', '-y', out]

        def attempt(precise, out_ext, out):
            self.status.emit("Trimming (precise re-encode)..." if precise
                             else "Trimming (fast copy)...")
            self.progress.emit(5)

            def logged(enc):
                cmd = build(precise, out_ext, out, enc)
                self.log.emit(" ".join(f'"{c}"' if ' ' in c else c for c in cmd))
                return cmd
            if is_h264(precise, out_ext):
                rc, enc = self._encode_video(logged, dur, 5, 94)      # GPU, CPU fallback
            else:
                rc, enc = self._run(logged(None), dur, 5, 94), None   # copy / audio: no GPU
            ok = rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0
            if not ok:
                self._discard(out)
            return ok, enc

        ok, enc = attempt(precise, out_ext, out)
        if not ok and not precise and not self._cancel:
            # Some codecs (old RealMedia, game formats, ...) can't be copied into
            # any container FFmpeg writes. Re-encode instead of giving up.
            self.log.emit("Fast copy isn't possible for this file; re-encoding instead.")
            if not self.p.get('out_ext') and out_ext in ('mkv', 'mka'):
                out_ext = 'mp4' if out_ext == 'mkv' else 'mp3'
                out = config.unique_path(os.path.join(d, f"{stem}_trimmed.{out_ext}"))
            precise = True
            ok, enc = attempt(True, out_ext, out)
        if self._cancel:
            self._discard(out)
            self.failed.emit("Cancelled."); return
        if not ok:
            self.failed.emit("FFmpeg could not trim this file. Open the log for details."); return
        self.progress.emit(100)
        video_reencoded = precise and not audio_only and out_ext not in config.AUDIO_EXTS
        extra = f"\n{self._encoder_line(enc)}" if video_reencoded else ""
        self.done.emit(f"Clip saved ({config.fmt_duration(end_ms - start_ms)}).{extra}"
                       f"\n\nSaved to:\n{out}", out)

    @staticmethod
    def _discard(path):
        try:
            if path and os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass
