"""FFmpeg based video rendering (no AI).

Each scene image becomes a clip with a Ken Burns style zoom/pan and fades.
Clips are concatenated, then narration (+ optional licensed BGM, ducked) is
muxed and loudness-normalised. All work runs in the worker process, never in
a web request.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import OutputFile, Project
from app.services.asset_manager import asset_path
from app.services.cache import sha256_file
from app.services.scene_planner import scene_durations

log = logging.getLogger(__name__)


class RenderError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# ffmpeg / ffprobe helpers
# ---------------------------------------------------------------------------


def ffmpeg_available(settings: Settings | None = None) -> bool:
    s = settings or get_settings()
    return bool(shutil.which(s.ffmpeg_path) and shutil.which(s.ffprobe_path))


def run_ffmpeg(args: list[str], timeout: int = 3600) -> str:
    s = get_settings()
    cmd = [s.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RenderError("ffmpeg timed out") from exc
    if proc.returncode != 0:
        raise RenderError(f"ffmpeg failed: {proc.stderr.strip()[-1500:]}")
    return proc.stderr


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    width: int | None
    height: int | None
    fps: float | None
    has_video: bool
    has_audio: bool
    video_codec: str | None
    audio_codec: str | None
    pixel_format: str | None


def probe(path: Path) -> MediaInfo:
    s = get_settings()
    proc = subprocess.run(
        [
            s.ffprobe_path,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise RenderError(f"ffprobe failed for {path.name}: {proc.stderr.strip()[-500:]}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    v = next((st for st in streams if st.get("codec_type") == "video"), None)
    a = next((st for st in streams if st.get("codec_type") == "audio"), None)
    fps = None
    if v and v.get("avg_frame_rate") and v["avg_frame_rate"] != "0/0":
        num, den = v["avg_frame_rate"].split("/")
        fps = round(float(num) / float(den), 3) if float(den) else None
    return MediaInfo(
        duration=float(data.get("format", {}).get("duration", 0) or 0),
        width=int(v["width"]) if v else None,
        height=int(v["height"]) if v else None,
        fps=fps,
        has_video=v is not None,
        has_audio=a is not None,
        video_codec=v.get("codec_name") if v else None,
        audio_codec=a.get("codec_name") if a else None,
        pixel_format=v.get("pix_fmt") if v else None,
    )


def volume_stats(path: Path) -> dict[str, float]:
    s = get_settings()
    proc = subprocess.run(
        [
            s.ffmpeg_path,
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-vn",
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    out = {}
    for key in ("mean_volume", "max_volume"):
        m = re.search(rf"{key}:\s*(-?[\d.]+|-inf) dB", proc.stderr)
        if m:
            out[key] = -999.0 if m.group(1) == "-inf" else float(m.group(1))
    return out


# ---------------------------------------------------------------------------
# scene clips
# ---------------------------------------------------------------------------


def _zoompan_expr(effect: str, frames: int) -> tuple[str, str, str]:
    n = max(1, frames)
    center_x, center_y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if effect == "zoom_in":
        return f"1+0.12*on/{n}", center_x, center_y
    if effect == "zoom_out":
        return f"1.12-0.12*on/{n}", center_x, center_y
    if effect == "pan_right":
        return "1.12", f"(iw-iw/zoom)*on/{n}", center_y
    if effect == "pan_left":
        return "1.12", f"(iw-iw/zoom)*(1-on/{n})", center_y
    return "1", "0", "0"


def render_clip(
    image: Path,
    output: Path,
    duration: float,
    width: int,
    height: int,
    fps: int,
    effect: str = "zoom_in",
    fade: float = 0.5,
    preset: str = "veryfast",
    crf: int = 21,
) -> Path:
    duration = max(0.5, duration)
    frames = int(round(duration * fps))
    z, x, y = _zoompan_expr(effect, frames)
    fade = min(fade, duration / 3)
    vf = [
        f"scale={width}:{height}:force_original_aspect_ratio=increase",
        f"crop={width}:{height}",
        "setsar=1",
        f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={width}x{height}:fps={fps}",
    ]
    if fade > 0:
        vf.append(f"fade=t=in:st=0:d={fade:.2f}")
        vf.append(f"fade=t=out:st={max(0.0, duration - fade):.2f}:d={fade:.2f}")
    vf.append("format=yuv420p")
    run_ffmpeg(
        [
            "-i",
            str(image),
            "-vf",
            ",".join(vf),
            "-frames:v",
            str(frames),
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(output),
        ]
    )
    return output


def concat_clips(clips: list[Path], output: Path) -> Path:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, dir=output.parent) as fh:
        for clip in clips:
            fh.write(f"file '{clip.resolve().as_posix()}'\n")
        list_path = Path(fh.name)
    try:
        run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(list_path), "-c", "copy", str(output)])
    finally:
        list_path.unlink(missing_ok=True)
    return output


def mux_audio(
    video: Path,
    narration: Path,
    output: Path,
    bgm: Path | None = None,
    bgm_volume: float = 0.10,
    audio_codec: str = "aac",
) -> Path:
    # loudnorm produces NaN on digital silence (mock narration), so skip it there.
    silent = volume_stats(narration).get("max_volume", -999.0) < -90
    loud = "anull" if silent else "loudnorm=I=-14:TP=-1.5:LRA=11"
    if bgm is not None:
        args = [
            "-i",
            str(video),
            "-i",
            str(narration),
            "-stream_loop",
            "-1",
            "-i",
            str(bgm),
            "-filter_complex",
            f"[2:a]volume={bgm_volume}[b];[b][1:a]sidechaincompress=threshold=0.05:ratio=8[duck];"
            f"[1:a][duck]amix=inputs=2:duration=first:dropout_transition=0,{loud}[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
        ]
    else:
        args = [
            "-i",
            str(video),
            "-i",
            str(narration),
            "-filter_complex",
            f"[1:a]{loud}[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
        ]
    run_ffmpeg(
        [
            *args,
            "-c:v",
            "copy",
            "-c:a",
            audio_codec,
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )
    return output


# ---------------------------------------------------------------------------
# project render
# ---------------------------------------------------------------------------


def _record_output(
    session: Session,
    project: Project,
    kind: str,
    language: str,
    path: Path,
    meta: dict[str, Any] | None = None,
) -> OutputFile:
    info = probe(path) if path.suffix in {".mp4", ".wav", ".m4a"} else None
    for old in [
        o
        for o in project.outputs
        if o.kind == kind
        and o.language == language
        and (meta or {}).get("index") == (o.meta or {}).get("index")
    ]:
        project.outputs.remove(old)
    row = OutputFile(
        project_id=project.id,
        kind=kind,
        language=language,
        path=str(path),
        sha256=sha256_file(path),
        duration_seconds=info.duration if info else None,
        width=info.width if info else None,
        height=info.height if info else None,
        meta=meta or {},
    )
    project.outputs.append(row)
    session.flush()
    return row


def find_bgm() -> Path | None:
    """Optional BGM: data/assets/bgm/*.mp3|wav with a matching *.license.txt file."""
    bgm_dir = get_settings().data_dir / "assets" / "bgm"
    if not bgm_dir.exists():
        return None
    for f in sorted(bgm_dir.iterdir()):
        if f.suffix.lower() in {".mp3", ".wav", ".m4a"} and f.with_suffix(".license.txt").exists():
            return f
    return None


def render_long_video(session: Session, project: Project, language: str) -> OutputFile:
    settings = get_settings()
    if not ffmpeg_available(settings):
        raise RenderError("ffmpeg/ffprobe not found")
    video = settings.video
    width, height, fps = int(video["width"]), int(video["height"]), int(video["fps"])
    preset = "ultrafast" if settings.mock_mode else str(video.get("preset", "veryfast"))
    crf = int(video.get("crf", 21))
    plan = project.scene_plan or {}
    narration = (plan.get("narration") or {}).get(language)
    if not narration:
        raise RenderError(f"narration for {language} missing")
    section_durations = {s["id"]: float(s["duration"]) for s in narration["sections"]}
    durations = scene_durations(plan, section_durations)
    assets = plan.get("assets") or {}
    fade = float(plan.get("transition_seconds", 0.5)) / 2

    out_dir = settings.path("projects", str(project.id), "render", language)
    work = out_dir / "clips"
    work.mkdir(parents=True, exist_ok=True)
    clips: list[Path] = []
    for i, scene in enumerate(plan.get("scenes", [])):
        sid = scene["scene_id"]
        entry = assets.get(sid) or {}
        asset_id = entry.get("shared") or entry.get(language)
        if not asset_id:
            raise RenderError(f"no asset for scene {sid}")
        dur = durations.get(sid, 0)
        if dur <= 0.05:
            continue
        clip = work / f"{i:03d}-{sid}.mp4"
        render_clip(
            asset_path(session, asset_id),
            clip,
            dur,
            width,
            height,
            fps,
            scene.get("effect", "static"),
            fade,
            preset,
            crf,
        )
        clips.append(clip)
    if not clips:
        raise RenderError("no clips rendered")
    silent = concat_clips(clips, out_dir / "video_silent.mp4")
    final = out_dir / f"project{project.id}_{language}.mp4"
    mux_audio(
        silent,
        Path(narration["path"]),
        final,
        find_bgm(),
        audio_codec=str(video.get("audio_codec", "aac")),
    )
    silent.unlink(missing_ok=True)
    shutil.rmtree(work, ignore_errors=True)
    return _record_output(
        session,
        project,
        "video",
        language,
        final,
        {"scenes": len(clips), "mock": project.contains_mock},
    )
