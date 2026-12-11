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
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import Approval, OutputFile, Project, ProjectStatus
from app.services.asset_manager import asset_path
from app.services.cache import sha256_file
from app.services.scene_planner import scene_durations

log = logging.getLogger(__name__)


class RenderError(RuntimeError):
    pass


class RenderCancelledError(RenderError):
    """Raised between steps when an emergency stop or job cancel was requested."""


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
    fade_in: bool = True,
    fade_out: bool = True,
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
    if fade > 0 and fade_in:
        vf.append(f"fade=t=in:st=0:d={fade:.2f}")
    if fade > 0 and fade_out:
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


def crossfade_clips(
    clips: list[Path],
    durations: list[float],
    output: Path,
    transition: float,
    fps: int,
    preset: str = "veryfast",
    crf: int = 21,
) -> Path:
    """Join clips with xfade cross-dissolves. Each clip except the last must already be
    ``transition`` seconds longer than its slot so the total length (and A/V sync) is kept."""
    if len(clips) == 1:
        shutil.copyfile(clips[0], output)
        return output
    args: list[str] = []
    for c in clips:
        args += ["-i", str(c)]
    parts = []
    length = durations[0]
    prev = "0:v"
    for k in range(1, len(clips)):
        offset = max(0.0, length - transition)
        label = f"x{k}"
        parts.append(
            f"[{prev}][{k}:v]xfade=transition=fade:duration={transition:.3f}:"
            f"offset={offset:.3f}[{label}]"
        )
        prev = label
        length = length + durations[k] - transition
    run_ffmpeg(
        [*args, "-filter_complex", ";".join(parts), "-map", f"[{prev}]", "-r", str(fps),
         "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
         str(output)]
    )  # fmt: skip
    return output


def burn_subtitles(
    video: Path, srt: Path, output: Path, font_name: str = "Noto Sans CJK JP"
) -> Path:
    """Hard-burn an SRT (libass). Optional: YouTube captions are uploaded separately."""
    from app.providers.image import active_font_path

    font = active_font_path()
    style = f"FontName={font_name},FontSize=20,Outline=2,Shadow=0,MarginV=40"
    path = str(srt).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    vf = f"subtitles='{path}':force_style='{style}'"
    if font:
        vf += f":fontsdir='{Path(font).parent}'"
    run_ffmpeg(["-i", str(video), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
                "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "copy", str(output)])  # fmt: skip
    return output


def stream_durations(path: Path) -> dict[str, float]:
    s = get_settings()
    proc = subprocess.run(
        [s.ffprobe_path, "-v", "error", "-show_entries", "stream=codec_type,duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    out: dict[str, float] = {}
    for st in json.loads(proc.stdout or "{}").get("streams", []):
        if st.get("duration") not in (None, "N/A"):
            out.setdefault(st["codec_type"], float(st["duration"]))
    return out


def detect_intervals(path: Path, kind: str, min_seconds: float) -> list[tuple[float, float]]:
    """Silence ("silence") or black-frame ("black") intervals longer than min_seconds."""
    s = get_settings()
    if kind == "silence":
        filt = ["-vn", "-af", f"silencedetect=noise=-50dB:d={min_seconds}"]
        start_re, end_re = r"silence_start: (-?[\d.]+)", r"silence_end: (-?[\d.]+)"
    else:
        filt = ["-an", "-vf", f"blackdetect=d={min_seconds}:pix_th=0.04"]
        start_re, end_re = r"black_start:(-?[\d.]+)", r"black_end:(-?[\d.]+)"
    proc = subprocess.run(
        [s.ffmpeg_path, "-hide_banner", "-nostats", "-i", str(path), *filt, "-f", "null", "-"],
        capture_output=True, text=True, timeout=1800, check=False,
    )  # fmt: skip
    starts = [float(x) for x in re.findall(start_re, proc.stderr)]
    ends = [float(x) for x in re.findall(end_re, proc.stderr)]
    if len(ends) < len(starts):
        ends.append(probe(path).duration)
    return list(zip(starts, ends, strict=False))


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
    if project.status == ProjectStatus.APPROVED:
        # Any change to a deliverable after approval invalidates the approval.
        project.status = ProjectStatus.ON_HOLD
        project.approved_by = None
        project.approved_at = None
        project.error = "承認後に成果物が変更されたため承認を取り消しました。再確認してください。"
        session.add(
            Approval(
                project_id=project.id,
                action="revoked",
                actor="system",
                comment=f"output changed after approval: {kind}/{language}",
            )
        )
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


def render_long_video(
    session: Session,
    project: Project,
    language: str,
    should_stop: Callable[[], bool] | None = None,
) -> OutputFile:
    """Render one language. Visual assets / scene structure are shared between languages;
    only the scene durations follow this language's measured narration."""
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
    transition = float(plan.get("transition_seconds", 0.5))
    crossfade = plan.get("transition", "crossfade") == "crossfade" and transition > 0

    out_dir = settings.path("projects", str(project.id), "render", language)
    work = out_dir / "clips"
    work.mkdir(parents=True, exist_ok=True)
    scenes = [sc for sc in plan.get("scenes", []) if durations.get(sc["scene_id"], 0) > 0.05]
    if not scenes:
        raise RenderError("no clips rendered")
    clips: list[Path] = []
    clip_durations: list[float] = []
    try:
        for i, scene in enumerate(scenes):
            if should_stop is not None and should_stop():
                raise RenderCancelledError("render cancelled (emergency stop / job cancelled)")
            sid = scene["scene_id"]
            entry = assets.get(sid) or {}
            asset_id = entry.get("shared") or entry.get(language)
            if not asset_id:
                raise RenderError(f"no asset for scene {sid}")
            dur = durations[sid]
            last = i == len(scenes) - 1
            if crossfade:
                # lengthen every clip but the last so xfade overlaps keep total length
                dur = dur + (0 if last else transition)
                fade, fade_in, fade_out = transition / 2, i == 0, last
            else:
                fade, fade_in, fade_out = transition / 2, True, True
            clip = work / f"{i:03d}-{sid}.mp4"
            render_clip(
                asset_path(session, asset_id), clip, dur, width, height, fps,
                scene.get("effect", "static"), fade, preset, crf, fade_in, fade_out,
            )  # fmt: skip
            clips.append(clip)
            clip_durations.append(max(0.5, dur))
        silent = out_dir / "video_silent.mp4"
        if crossfade and len(clips) > 1:
            crossfade_clips(clips, clip_durations, silent, transition, fps, preset, crf)
        else:
            concat_clips(clips, silent)
        if should_stop is not None and should_stop():
            raise RenderCancelledError("render cancelled (emergency stop / job cancelled)")
        final = out_dir / f"project{project.id}_{language}.mp4"
        muxed = final
        burn = bool(video.get("burn_subtitles", False))
        srt = next(
            (
                Path(o.path)
                for o in project.outputs
                if o.kind == "subtitle" and o.language == language
            ),
            None,
        )
        if burn and srt is not None and srt.exists():
            muxed = out_dir / "video_nosubs.mp4"
        mux_audio(
            silent,
            Path(narration["path"]),
            muxed,
            find_bgm(),
            audio_codec=str(video.get("audio_codec", "aac")),
        )
        if muxed != final and srt is not None:
            burn_subtitles(muxed, srt, final)
            muxed.unlink(missing_ok=True)
        silent.unlink(missing_ok=True)
    finally:
        # temp clips are always removed, also on failure/cancel
        shutil.rmtree(work, ignore_errors=True)
    return _record_output(
        session,
        project,
        "video",
        language,
        final,
        {
            "scenes": len(clips),
            "mock": project.contains_mock,
            "transition": "crossfade" if crossfade else "fade",
            "burned_subtitles": burn,
        },
    )
