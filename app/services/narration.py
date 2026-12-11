"""Narration audio per language.

Piper (local, free) when configured. In mock mode, timed silence of the
estimated speaking length is generated instead and the project stays marked
as mock (never publishable). Audio is cached by text + voice model hash.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Project
from app.providers.piper import PiperTTS
from app.services.cache import sha256_text
from app.services.renderer import _record_output, probe, run_ffmpeg
from app.services.script_generator import estimate_duration

PAUSE_SECONDS = 0.4


class NarrationUnavailableError(RuntimeError):
    pass


def _sections(project: Project, language: str) -> list[dict[str, Any]]:
    script = project.script if language == "ja" else project.script_en
    return list((script or {}).get("sections", []))


def synthesize_section(text: str, language: str, tts: PiperTTS) -> tuple[Path, bool]:
    settings = get_settings()
    cache_dir = settings.path("cache", "audio")
    if tts.available(language):
        key = sha256_text(f"piper|{tts.model_for(language)}|{language}|{text}")
        path = cache_dir / f"{key}.wav"
        if not path.exists():
            tts.synthesize(text, language, path)
        return path, False
    if not settings.mock_mode:
        raise NarrationUnavailableError(
            f"No TTS for '{language}'. Set PIPER_ENABLED and model paths (docs/SETUP.md)."
        )
    seconds = max(1.5, estimate_duration(text, language))
    key = sha256_text(f"silence|{seconds}")
    path = cache_dir / f"{key}.wav"
    if not path.exists():
        run_ffmpeg(
            ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", f"{seconds:.2f}", str(path)]
        )
    return path, True


def generate_narration(session: Session, project: Project, language: str) -> dict[str, Any]:
    settings = get_settings()
    tts = PiperTTS(settings)
    sections = _sections(project, language)
    if not sections:
        raise NarrationUnavailableError(f"script for {language} missing")
    out_dir = settings.path("projects", str(project.id), "audio")
    pause = out_dir / "pause.wav"
    if not pause.exists():
        run_ffmpeg(
            ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", str(PAUSE_SECONDS), str(pause)]
        )
    timings = []
    inputs: list[Path] = []
    cursor = 0.0
    mock = False
    for sec in sections:
        path, is_mock = synthesize_section(sec["narration"], language, tts)
        mock = mock or is_mock
        dur = probe(path).duration + PAUSE_SECONDS
        timings.append({"id": sec["id"], "start": round(cursor, 3), "duration": round(dur, 3)})
        cursor += dur
        inputs.extend([path, pause])
    final = out_dir / f"narration_{language}.wav"
    args: list[str] = []
    for p in inputs:
        args += ["-i", str(p)]
    filt = "".join(
        f"[{i}:a]aresample=48000,aformat=channel_layouts=mono[a{i}];" for i in range(len(inputs))
    )
    filt += "".join(f"[a{i}]" for i in range(len(inputs))) + f"concat=n={len(inputs)}:v=0:a=1[out]"
    run_ffmpeg([*args, "-filter_complex", filt, "-map", "[out]", "-c:a", "pcm_s16le", str(final)])
    total = probe(final).duration
    plan = dict(project.scene_plan or {})
    narr = dict(plan.get("narration") or {})
    narr[language] = {
        "path": str(final),
        "sections": timings,
        "total": round(total, 3),
        "mock": mock,
        "engine": "silence" if mock else "piper",
    }
    plan["narration"] = narr
    project.scene_plan = plan
    if mock:
        project.contains_mock = True
    _record_output(session, project, "audio", language, final, {"engine": narr[language]["engine"]})
    return narr[language]


def cleanup_unused_audio(project_dir: Path) -> None:
    shutil.rmtree(project_dir / "audio" / "tmp", ignore_errors=True)
