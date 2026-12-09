"""End-to-end FFmpeg tasks, run synchronously through the Worker."""

import os
import shutil

import pytest

from mediamaster.core import media
from mediamaster.core.worker import Worker


def run_task(task, **params):
    w = Worker(task, params)
    result = {}
    w.done.connect(lambda msg, path: result.update(msg=msg, path=path))
    w.failed.connect(lambda msg: result.update(error=msg))
    w.run()                                   # same thread: signals are direct
    assert 'error' not in result, result.get('error')
    return result['msg'], result['path']


def test_probe(media_dir):
    info = media.probe(str(media_dir / 'clip.mp4'))
    assert info.ok and info.kind == 'video'
    assert (info.width, info.height) == (320, 240)
    assert 3900 <= info.duration_ms <= 4200
    assert media.probe(str(media_dir / 'tone.wav')).kind == 'audio'
    assert media.probe(str(media_dir / 'pic.png')).kind == 'image'


def test_compress_video_cpu(media_dir):
    msg, out = run_task('compress_video', input=str(media_dir / 'clip.mp4'), level=3,
                        ext=None, hw=None)
    assert out.endswith('_compressed.mp4') and os.path.getsize(out) > 0
    assert 'Encoder: CPU' in msg


def test_unavailable_gpu_falls_back_to_cpu(media_dir):
    # No CI machine has NVENC; the job must still succeed on the CPU.
    msg, out = run_task('compress_video', input=str(media_dir / 'clip.mp4'), level=3,
                        ext='mkv', hw='nvenc')
    assert out.endswith('.mkv') and 'Encoder: CPU' in msg


@pytest.mark.parametrize('fmt,mono,ext', [(None, False, 'mp3'), ('opus', True, 'opus'),
                                          ('m4a', False, 'm4a')])
def test_compress_audio(media_dir, fmt, mono, ext):
    msg, out = run_task('compress_audio', input=str(media_dir / 'tone.wav'), level=2,
                        fmt=fmt, mono=mono)
    assert out.endswith('.' + ext)
    assert os.path.getsize(out) < os.path.getsize(media_dir / 'tone.wav')
    assert media.probe(out).kind == 'audio'


def test_compress_audio_never_raises_bitrate(media_dir):
    _msg, out = run_task('compress_audio', input=str(media_dir / 'tone.mp3'), level=1,
                         fmt=None, mono=False)
    assert media.probe(out).bitrate_kbps <= 256


@pytest.mark.parametrize('precise', [False, True])
def test_trim(media_dir, precise):
    msg, out = run_task('trim_media', input=str(media_dir / 'clip.mp4'), start_ms=1000,
                        end_ms=2500, precise=precise, out_ext=None, audio_only=False,
                        has_video=True, hw=None)
    info = media.probe(out)
    assert info.has_video and info.duration_ms > 0
    if precise:
        assert abs(info.duration_ms - 1500) < 150


def test_trim_audio_only(media_dir):
    _msg, out = run_task('trim_media', input=str(media_dir / 'clip.mp4'), start_ms=0,
                         end_ms=1000, precise=True, out_ext='mp3', audio_only=True,
                         has_video=True, hw=None)
    assert out.endswith('.mp3') and media.probe(out).kind == 'audio'


def test_batch_compress_images(media_dir, tmp_path):
    folder = tmp_path / 'imgs'
    folder.mkdir()
    for i in range(3):
        shutil.copy(media_dir / 'pic.png', folder / f'p{i}.png')
    msg, out = run_task('compress_images', input=str(folder), level=2, ext='jpg')
    assert sorted(os.listdir(out)) == ['compression_data.csv', 'p0.jpg', 'p1.jpg', 'p2.jpg']
    assert '3 of 3' in msg


def test_extract_and_convert(media_dir):
    _m, mp3 = run_task('extract_audio', input=str(media_dir / 'clip.mp4'), mode='single')
    assert media.probe(mp3).kind == 'audio'
    _m, flac = run_task('convert_media', input=str(media_dir / 'tone.wav'), ext='flac',
                        mode='single', kind='audio')
    assert flac.endswith('.flac')
