"""Content-addressed JSON cache for AI results, research and other expensive work.

Keys are SHA-256 over a canonical JSON payload. ``ai_cache_payload`` builds the
payload that the spec requires: model id, model version, prompt version, input
SHA-256, language, generation settings and output format.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import CacheEvent


class FileCache:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def make_key(self, namespace: str, payload: dict[str, Any]) -> str:
        serialized = json.dumps(
            {"namespace": namespace, "payload": payload},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _path(self, key: str) -> Path:
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("Invalid cache key")
        return self.root / f"{key}.json"

    def get(self, key: str) -> dict[str, Any] | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as file:
                result = json.load(file)
            if not isinstance(result, dict):
                return None
            return result
        except (OSError, json.JSONDecodeError):
            return None

    def set(self, key: str, value: dict[str, Any]) -> Path:
        destination = self._path(key)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.root, delete=False
            ) as file:
                temp_path = Path(file.name)
                json.dump(value, file, ensure_ascii=False, sort_keys=True)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp_path, destination)
            return destination
        finally:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink()

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.exists():
            path.unlink()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ai_cache_payload(
    *,
    provider: str,
    model_id: str,
    model_version: str,
    prompt_version: str,
    prompt: str,
    language: str,
    generation_settings: dict[str, Any],
    output_format: str,
) -> dict[str, Any]:
    return {
        "provider": provider,
        "model_id": model_id,
        "model_version": model_version,
        "prompt_version": prompt_version,
        "input_sha256": sha256_text(prompt),
        "language": language,
        "generation_settings": generation_settings,
        "output_format": output_format,
    }


def record_cache_event(
    session: Session,
    namespace: str,
    hit: bool,
    estimated_saved_jpy: Decimal = Decimal("0"),
    project_id: int | None = None,
) -> None:
    session.add(
        CacheEvent(
            namespace=namespace,
            hit=hit,
            estimated_saved_jpy=estimated_saved_jpy if hit else Decimal("0"),
            project_id=project_id,
        )
    )


def cache_stats(session: Session) -> dict[str, Any]:
    hits = session.execute(select(func.count()).where(CacheEvent.hit.is_(True))).scalar_one()
    misses = session.execute(select(func.count()).where(CacheEvent.hit.is_(False))).scalar_one()
    saved = session.execute(
        select(func.coalesce(func.sum(CacheEvent.estimated_saved_jpy), 0))
    ).scalar_one()
    total = hits + misses
    return {
        "hits": int(hits),
        "misses": int(misses),
        "avoided_api_calls": int(hits),
        "hit_rate": (hits / total) if total else 0.0,
        "estimated_saved_jpy": Decimal(str(saved)),
    }
