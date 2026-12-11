"""Per-language narration voice settings and per-voice terms confirmation.

Settings live in system_settings (``voice:<lang>``) so they can be changed from
the iPhone dashboard. A voice's terms are "confirmed" only when the operator
records it (``voice_terms:<engine>:<voice>``, with name and date) after reading
the official terms; voices.yaml alone never counts as confirmation.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditLog, SystemSetting
from app.providers.tts import ENGINES, VoiceSettings, engine_entry, voice_entry, voices_config


class VoiceConfigError(ValueError):
    pass


def _get_json(session: Session, key: str) -> dict[str, Any] | None:
    row = session.get(SystemSetting, key)
    if row is None:
        return None
    try:
        value = json.loads(row.value)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _put_json(session: Session, key: str, value: dict[str, Any], actor: str) -> None:
    row = session.get(SystemSetting, key)
    text = json.dumps(value, ensure_ascii=False)
    if row is None:
        session.add(SystemSetting(key=key, value=text, updated_by=actor))
    else:
        row.value = text
        row.updated_by = actor


def default_for(language: str) -> dict[str, Any]:
    if get_settings().piper_enabled:
        return {"engine": "piper", "voice": f"piper_{language}_custom", "speed": 1.0,
                "volume": 1.0, "pitch": 0.0, "pause": 0.4}  # fmt: skip
    return dict((voices_config().get("defaults") or {}).get(language) or {})


def get_voice(session: Session, language: str) -> VoiceSettings:
    data = _get_json(session, f"voice:{language}") or default_for(language)
    vs = VoiceSettings(
        engine=str(data.get("engine", "mock")),
        voice=str(data.get("voice", "")),
        speed=float(data.get("speed", 1.0)),
        volume=float(data.get("volume", 1.0)),
        pitch=float(data.get("pitch", 0.0)),
        pause=float(data.get("pause", 0.4)),
        extra={"language": language},
    )
    return vs.clamp()


def set_voice(session: Session, language: str, data: dict[str, Any], actor: str) -> VoiceSettings:
    engine = str(data.get("engine", ""))
    voice = str(data.get("voice", ""))
    if engine not in ENGINES or engine == "mock":
        raise VoiceConfigError("エンジンが不正です")
    entry = voice_entry(engine, voice)
    if not entry:
        raise VoiceConfigError("voices.yaml に存在しない音声です")
    if entry.get("language") not in {None, language}:
        raise VoiceConfigError(f"この音声は {entry.get('language')} 用です")
    try:
        vs = VoiceSettings(
            engine=engine,
            voice=voice,
            speed=float(data.get("speed", 1.0)),
            volume=float(data.get("volume", 1.0)),
            pitch=float(data.get("pitch", 0.0)),
            pause=float(data.get("pause", 0.4)),
        ).clamp()
    except (TypeError, ValueError) as exc:
        raise VoiceConfigError("数値が不正です") from exc
    _put_json(
        session,
        f"voice:{language}",
        {"engine": vs.engine, "voice": vs.voice, "speed": vs.speed, "volume": vs.volume,
         "pitch": vs.pitch, "pause": vs.pause},
        actor,
    )  # fmt: skip
    session.add(AuditLog(actor=actor, action="voice_settings", target=language,
                         detail={"engine": engine, "voice": voice}))  # fmt: skip
    return vs


def terms_status(session: Session, engine: str, voice: str) -> dict[str, Any]:
    entry = voice_entry(engine, voice)
    record = _get_json(session, f"voice_terms:{engine}:{voice}")
    return {
        "engine": engine,
        "voice": voice,
        "label": entry.get("label", voice),
        "engine_label": engine_entry(engine).get("label", engine),
        "engine_note": engine_entry(engine).get("engine_license_note", ""),
        "official_url": engine_entry(engine).get("official_url", ""),
        "model_license": entry.get("model_license", "要確認"),
        "commercial_use": entry.get("commercial_use", "unknown"),
        "credit": entry.get("credit", ""),
        "terms_url": entry.get("terms_url", ""),
        "paid": bool(engine_entry(engine).get("paid", False)),
        "confirmed": bool(record),
        "confirmed_by": (record or {}).get("by"),
        "confirmed_at": (record or {}).get("at"),
    }


def confirm_terms(
    session: Session, engine: str, voice: str, actor: str, commercial_ok: bool, note: str = ""
) -> None:
    if not voice_entry(engine, voice):
        raise VoiceConfigError("voices.yaml に存在しない音声です")
    if not commercial_ok:
        raise VoiceConfigError("商用利用（収益化）可能と確認できない音声は使用できません")
    _put_json(
        session,
        f"voice_terms:{engine}:{voice}",
        {"by": actor, "at": datetime.now(UTC).isoformat(timespec="seconds"), "note": note[:500]},
        actor,
    )
    session.add(AuditLog(actor=actor, action="voice_terms_confirmed", target=f"{engine}:{voice}",
                         detail={"note": note[:500]}))  # fmt: skip


def revoke_terms(session: Session, engine: str, voice: str, actor: str) -> None:
    row = session.get(SystemSetting, f"voice_terms:{engine}:{voice}")
    if row is not None:
        session.delete(row)
    session.add(AuditLog(actor=actor, action="voice_terms_revoked", target=f"{engine}:{voice}"))


def all_voices(session: Session) -> list[dict[str, Any]]:
    out = []
    for engine, cfg in (voices_config().get("engines") or {}).items():
        for voice, entry in (cfg.get("voices") or {}).items():
            st = terms_status(session, engine, voice)
            st["language"] = entry.get("language")
            out.append(st)
    return out
