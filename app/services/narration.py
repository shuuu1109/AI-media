"""Narration audio per language.

The engine/voice/speed/volume/pitch/pause for each language come from
``voice_settings`` (dashboard) with defaults in config/voices.yaml. Local
engines are free. In mock mode, or when the configured engine is not
installed while MOCK_MODE=true, timed silence is generated instead and the
project stays marked as mock (never publishable). Audio is cached by text +
voice settings. Character and second counts are recorded per engine.
"""

from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Project
from app.providers.pricing import unit_price_jpy
from app.providers.tts import (
    MockEngine,
    TTSEngine,
    TTSUnavailableError,
    VoiceSettings,
    engine_entry,
    get_engine,
)
from app.services import usage
from app.services.budget_manager import BudgetService
from app.services.cache import sha256_text
from app.services.renderer import _record_output, probe, run_ffmpeg
from app.services.voice_settings import get_voice

PAUSE_SECONDS = 0.4


class NarrationUnavailableError(RuntimeError):
    pass


def _sections(project: Project, language: str) -> list[dict[str, Any]]:
    script = project.script if language == "ja" else project.script_en
    return list((script or {}).get("sections", []))


def choose_engine(vs: VoiceSettings) -> tuple[TTSEngine, VoiceSettings, bool]:
    """Return (engine, settings, is_mock)."""
    settings = get_settings()
    if not settings.mock_mode:
        engine = get_engine(vs.engine)
        ok, why = engine.available(vs)
        if not ok:
            raise NarrationUnavailableError(
                f"TTSエンジン「{vs.engine}」が使用できません: {why}（設定 > ナレーション）"
            )
        return engine, vs, False
    engine = get_engine(vs.engine) if vs.engine in {"openjtalk", "espeak"} else None
    if engine is not None and engine.available(vs)[0]:
        return engine, vs, True  # real voice, but the project is mock anyway
    return MockEngine(), vs, True


def synthesize_section(text: str, language: str, engine: TTSEngine, vs: VoiceSettings) -> Path:
    cache_dir = get_settings().path("cache", "audio")
    key = sha256_text(f"{vs.cache_tag()}|{engine.name}|{language}|{text}")
    path = cache_dir / f"{key}.wav"
    if not path.exists():
        try:
            engine.synthesize(text, vs, path)
        except TTSUnavailableError as exc:
            raise NarrationUnavailableError(str(exc)) from exc
    return path


def _paid_guard(session: Session, project: Project, vs: VoiceSettings, chars: int):  # type: ignore[no-untyped-def]
    """External paid TTS: verified price per 1,000 chars required, budget reserved first."""
    if not engine_entry(vs.engine).get("paid"):
        return None
    price = unit_price_jpy(f"tts:{vs.engine}:{vs.voice}")
    cost = None if price is None else (price * Decimal(chars) / Decimal(1000))
    session.commit()
    return BudgetService().reserve(
        project_id=project.id,
        category="narration",
        provider=vs.engine,
        model=vs.voice,
        task="tts",
        estimated_cost=cost,
    )


def generate_narration(session: Session, project: Project, language: str) -> dict[str, Any]:
    settings = get_settings()
    sections = _sections(project, language)
    if not sections:
        raise NarrationUnavailableError(f"script for {language} missing")
    vs = get_voice(session, language)
    engine, vs, mock = choose_engine(vs)
    out_dir = settings.path("projects", str(project.id), "audio")
    pause_s = vs.pause if vs.pause > 0 else PAUSE_SECONDS
    pause = out_dir / f"pause_{int(pause_s * 1000)}.wav"
    if not pause.exists():
        run_ffmpeg(
            ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", f"{pause_s:.3f}", str(pause)]
        )
    chars = sum(len(s["narration"]) for s in sections)
    reservation = _paid_guard(session, project, vs, chars)
    timings = []
    inputs: list[Path] = []
    cursor = 0.0
    for sec in sections:
        path = synthesize_section(sec["narration"], language, engine, vs)
        dur = probe(path).duration + pause_s
        timings.append({"id": sec["id"], "start": round(cursor, 3), "duration": round(dur, 3)})
        cursor += dur
        inputs.extend([path, pause])
    if reservation is not None:
        BudgetService().settle(reservation, reservation.reserved_jpy)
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
    engine_name = "silence" if isinstance(engine, MockEngine) else engine.name
    plan = dict(project.scene_plan or {})
    narr = dict(plan.get("narration") or {})
    narr[language] = {
        "path": str(final),
        "sections": timings,
        "total": round(total, 3),
        "mock": mock,
        "engine": engine_name,
        "voice": vs.voice,
        "settings": {"speed": vs.speed, "volume": vs.volume, "pitch": vs.pitch, "pause": pause_s},
    }
    plan["narration"] = narr
    project.scene_plan = plan
    if mock:
        project.contains_mock = True
    paid = bool(engine_entry(vs.engine).get("paid"))
    usage.record(session, "tts_chars", chars, engine=f"{engine_name}:{vs.voice}", paid=paid,
                 project_id=project.id, channel_id=project.channel_id)  # fmt: skip
    usage.record(session, "tts_seconds", total, engine=f"{engine_name}:{vs.voice}", paid=paid,
                 project_id=project.id, channel_id=project.channel_id)  # fmt: skip
    _record_output(session, project, "audio", language, final, {"engine": engine_name})
    return narr[language]


def preview(session: Session, language: str, text: str) -> Path:
    """Short voice preview for the dashboard (local engines only, cached)."""
    vs = get_voice(session, language)
    engine = get_engine(vs.engine)
    ok, why = engine.available(vs)
    if not ok:
        raise NarrationUnavailableError(f"{vs.engine}: {why}")
    if engine_entry(vs.engine).get("paid"):
        raise NarrationUnavailableError("有料TTSの試聴は予算確認のためジョブから実行してください")
    return synthesize_section(text[:200], language, engine, vs)


def cleanup_unused_audio(project_dir: Path) -> None:
    shutil.rmtree(project_dir / "audio" / "tmp", ignore_errors=True)
