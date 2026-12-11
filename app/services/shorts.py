"""Vertical Shorts (1080x1920, 20-60 s) cut from the long video.

Candidate segments: the hook section and the section with the most claims.
The frame is the long video scaled to width over a blurred fill, plus a title
banner drawn with Pillow. No AI is used.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import OutputFile, Project
from app.providers.image import _wrap, load_font
from app.services.renderer import RenderError, _record_output, run_ffmpeg


def pick_segments(project: Project, language: str) -> list[dict[str, Any]]:
    cfg = get_settings().shorts
    min_d, max_d = (
        float(cfg.get("min_duration_seconds", 20)),
        float(cfg.get("max_duration_seconds", 60)),
    )
    limit = int(cfg.get("max_per_project_per_language", 2))
    narration = ((project.scene_plan or {}).get("narration") or {}).get(language)
    if not narration:
        return []
    timings = narration["sections"]
    script = project.script or {}
    claims_per_section = {s["id"]: len(s.get("claim_ids", [])) for s in script.get("sections", [])}
    ordered = [timings[0]] + sorted(
        timings[1:], key=lambda t: claims_per_section.get(t["id"], 0), reverse=True
    )
    segments = []
    for t in ordered:
        start = float(t["start"])
        # extend over following sections until min duration is reached
        end = start + float(t["duration"])
        idx = timings.index(t)
        while end - start < min_d and idx + 1 < len(timings):
            idx += 1
            end = float(timings[idx]["start"]) + float(timings[idx]["duration"])
        dur = min(max_d, end - start)
        if dur < min_d:
            continue
        if any(abs(s["start"] - start) < 1 for s in segments):
            continue
        segments.append(
            {"section_id": t["id"], "start": round(start, 3), "duration": round(dur, 3)}
        )
        if len(segments) >= limit:
            break
    return segments


def _banner(text: str, width: int, path: Path) -> Path:
    img = Image.new("RGBA", (width, int(width * 0.35)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = load_font(int(width * 0.065))
    y = int(width * 0.05)
    for line in _wrap(text, 12)[:3]:
        draw.text(
            (int(width * 0.06), y),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=4,
            stroke_fill=(0, 0, 0, 255),
        )
        y += int(width * 0.085)
    img.save(path)
    return path


def make_shorts(session: Session, project: Project, language: str) -> list[OutputFile]:
    settings = get_settings()
    if not settings.shorts.get("enabled", True):
        return []
    long_video = next(
        (o for o in project.outputs if o.kind == "video" and o.language == language), None
    )
    if long_video is None:
        raise RenderError("long video must be rendered before shorts")
    w, h = int(settings.shorts["width"]), int(settings.shorts["height"])
    out_dir = settings.path("projects", str(project.id), "shorts", language)
    title = ((project.video_metadata or {}).get(language) or {}).get("title", project.title)
    banner = _banner(title, w, out_dir / "banner.png")
    preset = "ultrafast" if settings.mock_mode else "veryfast"
    results = []
    for i, seg in enumerate(pick_segments(project, language), start=1):
        out = out_dir / f"short{i}.mp4"
        filt = (
            f"[0:v]split[a][b];"
            f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=20:2[bg];"
            f"[b]scale={w}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[base];"
            f"[base][1:v]overlay=0:{int(h * 0.08)},format=yuv420p[v]"
        )
        run_ffmpeg(
            [
                "-ss",
                str(seg["start"]),
                "-t",
                str(seg["duration"]),
                "-i",
                long_video.path,
                "-i",
                str(banner),
                "-filter_complex",
                filt,
                "-map",
                "[v]",
                "-map",
                "0:a?",
                "-c:v",
                "libx264",
                "-preset",
                preset,
                "-crf",
                "22",
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-r",
                str(settings.video_fps),
                "-movflags",
                "+faststart",
                str(out),
            ]
        )
        results.append(
            _record_output(session, project, "shorts", language, out, {"index": i, **seg})
        )
    return results
