from __future__ import annotations

from app.database import session_scope
from app.models import Project
from app.providers.image import ProgrammaticImageProvider
from app.services.quality_checker import FAIL, check_video_file, run_quality_check
from app.services.renderer import mux_audio, render_clip, run_ffmpeg
from tests.conftest import make_project, requires_ffmpeg


@requires_ffmpeg
def test_check_video_file_detects_problems(tmp_path):
    img = ProgrammaticImageProvider().card(tmp_path / "i.png", "x", "", 320, 180)
    clip = render_clip(img, tmp_path / "c.mp4", 2.0, 320, 180, 15, "static", 0, "ultrafast")
    silent_audio = tmp_path / "s.wav"
    run_ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "2", str(silent_audio)])
    video = mux_audio(clip, silent_audio, tmp_path / "v.mp4")
    ok = check_video_file(
        video, width=320, height=180, fps=15, min_d=1, max_d=10, require_audio=False
    )
    assert ok == []
    problems = check_video_file(video, width=1920, height=1080, fps=30, min_d=480, max_d=720)
    messages = " ".join(m for _, m in problems)
    assert "解像度" in messages and "長さ" in messages and "無音" in messages
    assert all(status == FAIL for status, _ in problems if "解像度" in _)
    assert (
        check_video_file(tmp_path / "missing.mp4", width=1, height=1, fps=1, min_d=0, max_d=1)[0][0]
        == FAIL
    )


def test_quality_report_fails_for_mock_and_missing_outputs():
    with session_scope() as s:
        p = make_project(s, mock=True)
        pid = p.id
    with session_scope() as s:
        p = s.get(Project, pid)
        report = run_quality_check(s, p)
        by_id = {c["id"]: c for c in report["checks"]}
        assert not report["passed"]
        assert by_id["mock"]["status"] == FAIL
        assert by_id["sources"]["status"] == FAIL
        assert by_id["fact_check"]["status"] == FAIL
        assert by_id["uniqueness"]["status"] == FAIL
        assert by_id["video_ja"]["status"] == FAIL
