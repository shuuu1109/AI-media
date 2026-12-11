"""SRT subtitle generation from measured narration timings (no AI)."""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Project

MAX_CHARS = {"ja": 22, "en": 42}
_SPLIT_RE = re.compile(r"(?<=[。、！？!?.,;:])\s*")


def format_ts(seconds: float) -> str:
    seconds = max(0.0, seconds)
    ms = int(round(seconds * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def chunk_text(text: str, language: str) -> list[str]:
    limit = MAX_CHARS.get(language, 40)
    chunks: list[str] = []
    for piece in (p.strip() for p in _SPLIT_RE.split(text) if p.strip()):
        if language == "ja":
            while len(piece) > limit:
                chunks.append(piece[:limit])
                piece = piece[limit:]
            if piece:
                chunks.append(piece)
        else:
            line = ""
            for word in piece.split():
                if line and len(line) + 1 + len(word) > limit:
                    chunks.append(line)
                    line = word
                else:
                    line = f"{line} {word}".strip()
            if line:
                chunks.append(line)
    merged: list[str] = []
    for c in chunks:  # merge very short fragments into the previous cue
        if merged and len(c) < 4 and len(merged[-1]) + len(c) <= limit:
            merged[-1] += c
        else:
            merged.append(c)
    return merged


def build_srt(sections: list[dict], timings: list[dict], language: str) -> str:
    by_id = {t["id"]: t for t in timings}
    cues: list[str] = []
    n = 1
    for sec in sections:
        t = by_id.get(sec["id"])
        if not t:
            continue
        chunks = chunk_text(sec["narration"], language)
        total_chars = sum(len(c) for c in chunks) or 1
        speak = max(0.1, float(t["duration"]) - 0.4)
        cursor = float(t["start"])
        for c in chunks:
            dur = speak * len(c) / total_chars
            cues.append(f"{n}\n{format_ts(cursor)} --> {format_ts(cursor + dur)}\n{c}\n")
            cursor += dur
            n += 1
    return "\n".join(cues)


def generate_subtitles(session: Session, project: Project, language: str) -> Path:
    from app.services.renderer import _record_output

    script = project.script if language == "ja" else project.script_en
    narration = ((project.scene_plan or {}).get("narration") or {}).get(language)
    if not script or not narration:
        raise ValueError(f"script/narration missing for {language}")
    srt = build_srt(script["sections"], narration["sections"], language)
    path = get_settings().path("projects", str(project.id), "subtitles") / f"{language}.srt"
    path.write_text(srt, encoding="utf-8")
    _record_output(session, project, "subtitle", language, path)
    return path
