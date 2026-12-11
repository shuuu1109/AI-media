"""Local text-to-speech with Piper (free, offline).

Piper is executed as a subprocess: ``piper --model <onnx> --output_file out.wav``
with the narration text on stdin. Model files are downloaded by the operator
(see docs/SETUP.md) and their voice licenses must permit commercial use.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from app.config import Settings, get_settings


class PiperUnavailableError(RuntimeError):
    pass


class PiperTTS:
    def __init__(self, settings: Settings | None = None, binary: str = "piper") -> None:
        self.settings = settings or get_settings()
        self.binary = binary

    def model_for(self, language: str) -> str:
        if language == "ja":
            return self.settings.piper_ja_model_path
        return self.settings.piper_en_model_path

    def available(self, language: str) -> bool:
        model = self.model_for(language)
        return bool(
            self.settings.piper_enabled
            and model
            and Path(model).exists()
            and shutil.which(self.binary)
        )

    def synthesize(self, text: str, language: str, output: Path) -> Path:
        if not self.available(language):
            raise PiperUnavailableError(f"Piper is not configured for language '{language}'")
        output.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [self.binary, "--model", self.model_for(language), "--output_file", str(output)],
            input=text.encode("utf-8"),
            check=True,
            capture_output=True,
            timeout=600,
        )
        if not output.exists() or output.stat().st_size == 0:
            raise PiperUnavailableError("Piper produced no audio")
        return output
