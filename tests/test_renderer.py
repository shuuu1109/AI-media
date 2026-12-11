from __future__ import annotations

from pathlib import Path

from PIL import Image

from app.providers.image import ProgrammaticImageProvider
from app.services.renderer import concat_clips, mux_audio, probe, render_clip, run_ffmpeg
from app.services.subtitles import build_srt, chunk_text, format_ts
from tests.conftest import requires_ffmpeg


def test_format_ts():
    assert format_ts(0) == "00:00:00,000"
    assert format_ts(3725.5) == "01:02:05,500"


def test_chunk_text_limits():
    ja = chunk_text(
        "これはとても長い日本語の文章です。字幕は読みやすい長さに分割される必要があります。", "ja"
    )
    assert all(len(c) <= 22 for c in ja)
    en = chunk_text(
        "This is a fairly long English sentence that must be split into readable subtitle lines.",
        "en",
    )
    assert all(len(c) <= 42 for c in en) and len(en) >= 2


def test_build_srt_uses_timings():
    srt = build_srt(
        [{"id": "a", "narration": "Hello world. Second line here."}],
        [{"id": "a", "start": 10.0, "duration": 4.4}],
        "en",
    )
    assert srt.startswith("1\n00:00:10,000 --> ")
    assert "Second line here." in srt


def test_programmatic_card(tmp_path):
    out = ProgrammaticImageProvider().card(
        tmp_path / "c.png", "マヤ文明の謎", "副題", 640, 360, badge="有力な学説"
    )
    with Image.open(out) as img:
        assert img.size == (640, 360)


@requires_ffmpeg
def test_render_pipeline_produces_expected_format(tmp_path: Path):
    painter = ProgrammaticImageProvider()
    imgs = [painter.card(tmp_path / f"{i}.png", f"Scene {i}", "", 400, 300) for i in range(2)]
    clips = [
        render_clip(imgs[0], tmp_path / "c0.mp4", 1.5, 320, 180, 15, "zoom_in", 0.3, "ultrafast"),
        render_clip(imgs[1], tmp_path / "c1.mp4", 1.0, 320, 180, 15, "pan_left", 0.3, "ultrafast"),
    ]
    silent = concat_clips(clips, tmp_path / "v.mp4")
    audio = tmp_path / "a.wav"
    run_ffmpeg(
        ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "2.5", str(audio)]
    )
    final = mux_audio(silent, audio, tmp_path / "final.mp4")
    info = probe(final)
    assert (info.width, info.height) == (320, 180)
    assert abs(info.fps - 15) < 0.1
    assert info.video_codec == "h264" and info.pixel_format == "yuv420p"
    assert info.has_audio and info.audio_codec == "aac"
    assert 2.0 <= info.duration <= 2.8
