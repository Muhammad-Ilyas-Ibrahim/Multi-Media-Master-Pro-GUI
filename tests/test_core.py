"""Core logic: helpers, format lists, GPU arguments, capture commands."""

from collections import Counter

from mediamaster.core import capture, config, hwaccel


def test_parse_timecode():
    assert config.parse_timecode("90") == 90000
    assert config.parse_timecode("1:30.5") == 90500
    assert config.parse_timecode("00:01:30.500") == 90500
    assert config.parse_timecode("1,5") == 1500
    assert config.parse_timecode("abc") is None
    assert config.parse_timecode("1:2:3:4") is None


def test_format_lists_are_disjoint():
    counts = Counter(config.VIDEO_EXTS + config.AUDIO_EXTS + config.IMAGE_EXTS)
    assert [ext for ext, n in counts.items() if n > 1] == []
    assert not set(config.NON_MEDIA_EXTS) & set(counts)


def test_kind_and_output_ext():
    assert config.kind_of_ext('MKV') == 'video'
    assert config.kind_of_ext('flac') == 'audio'
    assert config.kind_of_ext('avif') == 'image'
    assert config.kind_of_ext('xyz') is None
    assert config.output_ext('rmvb', 'video') == 'mp4'       # unwritable -> fallback
    assert config.output_ext('mkv', 'video') == 'mkv'
    assert config.output_ext('psd', 'image') == 'jpg'
    assert config.output_ext('tta', 'audio') == 'mp3'


def test_cpu_video_args_follow_levels():
    assert hwaccel.video_args(1, None)[:6] == ['-c:v', 'libx264', '-preset', 'medium', '-crf', '20']
    assert '25' in hwaccel.video_args(2, None)
    assert hwaccel.video_args(0, None)[3] == 'veryfast'


def test_gpu_video_args():
    nv = hwaccel.video_args(2, 'nvenc')
    assert nv[:2] == ['-c:v', 'h264_nvenc'] and '-cq' in nv and '30' in nv
    amf = hwaccel.video_args(3, 'amf')
    assert amf[:2] == ['-c:v', 'h264_amf'] and amf[amf.index('-qp_i') + 1] == '35'
    assert hwaccel.video_args(1, 'qsv')[:2] == ['-c:v', 'h264_qsv']
    assert hwaccel.input_args('vaapi') == ['-vaapi_device', hwaccel.VAAPI_DEVICE]
    assert hwaccel.input_args('nvenc') == []


def test_gpu_preference_defaults_off():
    assert hwaccel.is_enabled() is False
    assert hwaccel.active_encoder() is None
    hwaccel.set_enabled(True)
    try:
        info = hwaccel.cached()
        expected = info['available'][0] if info and info['available'] else None
        assert hwaccel.active_encoder() == expected
    finally:
        hwaccel.set_enabled(False)


def test_recording_inputs_shape(monkeypatch):
    args, has_audio = capture.recording_inputs(None, (1920, 1080))
    assert has_audio is False and '-f' in args and capture.SCREEN_DEVICE in args
    if capture.PLATFORM == 'linux':
        args, has_audio = capture.recording_inputs('default', (1920, 1080))
        assert has_audio and 'pulse' in args and '1920x1080' in args
    if capture.PLATFORM == 'win32':
        args, has_audio = capture.recording_inputs('@device_x', None)
        assert has_audio and 'audio=@device_x' in args
