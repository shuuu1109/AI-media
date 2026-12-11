"""Text-to-speech engines behind one interface.

Engines: Piper (CLI), VOICEVOX ENGINE (local HTTP), Open JTalk (CLI),
Kokoro (Python package), eSpeak NG (CLI, test quality only) and a mock engine
(timed silence, never publishable). None of them is a paid API; a paid engine
would have to declare ``paid: true`` and is then routed through the budget
service by ``app.services.narration``.

Every engine writes a mono WAV. Speed / volume / pitch that an engine cannot
apply natively are applied afterwards with FFmpeg (``post_process``).
"""

from __future__ import annotations

import importlib.util
import math
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app.config import CONFIG_DIR, get_settings, load_yaml


class TTSUnavailableError(RuntimeError):
    pass


@dataclass
class VoiceSettings:
    engine: str
    voice: str
    speed: float = 1.0  # 0.5 - 2.0
    volume: float = 1.0  # linear gain 0.1 - 2.0
    pitch: float = 0.0  # semitones -6 .. +6
    pause: float = 0.4  # seconds between sentences/sections
    extra: dict[str, Any] = field(default_factory=dict)

    def clamp(self) -> VoiceSettings:
        self.speed = min(2.0, max(0.5, float(self.speed)))
        self.volume = min(2.0, max(0.1, float(self.volume)))
        self.pitch = min(6.0, max(-6.0, float(self.pitch)))
        self.pause = min(2.0, max(0.0, float(self.pause)))
        return self

    def cache_tag(self) -> str:
        return f"{self.engine}|{self.voice}|{self.speed:.2f}|{self.volume:.2f}|{self.pitch:.1f}"


def voices_config() -> dict[str, Any]:
    if not (CONFIG_DIR / "voices.yaml").exists():
        return {"engines": {}, "defaults": {}}
    return load_yaml("voices.yaml")


def voice_entry(engine: str, voice: str) -> dict[str, Any]:
    return dict(
        ((voices_config().get("engines") or {}).get(engine) or {}).get("voices", {}).get(voice)
        or {}
    )


def engine_entry(engine: str) -> dict[str, Any]:
    return dict((voices_config().get("engines") or {}).get(engine) or {})


def _ffmpeg() -> str:
    return get_settings().ffmpeg_path


def post_process(src: Path, dst: Path, vs: VoiceSettings, native: dict[str, Any]) -> Path:
    """Apply speed/volume/pitch that the engine did not apply natively; resample to 48k mono."""
    filters = []
    if native.get("pitch") == "post" and abs(vs.pitch) > 0.01:
        ratio = 2 ** (vs.pitch / 12)
        filters.append(f"asetrate=48000*{ratio:.5f},aresample=48000,atempo={1 / ratio:.5f}")
    if native.get("speed") == "post" and abs(vs.speed - 1) > 0.01:
        filters.append(f"atempo={vs.speed:.3f}")
    if native.get("volume") == "post" and abs(vs.volume - 1) > 0.01:
        filters.append(f"volume={vs.volume:.3f}")
    chain = ",".join(["aresample=48000", *filters, "aformat=channel_layouts=mono"])
    proc = subprocess.run(
        [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-af", chain,
         "-c:a", "pcm_s16le", str(dst)],
        capture_output=True, text=True, timeout=600, check=False,
    )  # fmt: skip
    if proc.returncode != 0 or not dst.exists():
        raise TTSUnavailableError(f"audio post-processing failed: {proc.stderr[-300:]}")
    return dst


class TTSEngine:
    name = "base"
    #: how each parameter is applied: True = natively, "post" = by ffmpeg afterwards
    native: dict[str, Any] = {"speed": "post", "volume": "post", "pitch": "post"}

    def available(self, vs: VoiceSettings) -> tuple[bool, str]:
        raise NotImplementedError

    def _raw(self, text: str, vs: VoiceSettings, out: Path) -> Path:
        raise NotImplementedError

    def synthesize(self, text: str, vs: VoiceSettings, out: Path) -> Path:
        ok, why = self.available(vs)
        if not ok:
            raise TTSUnavailableError(f"{self.name}: {why}")
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            raw = self._raw(text, vs, Path(tmp) / "raw.wav")
            if not raw.exists() or raw.stat().st_size < 100:
                raise TTSUnavailableError(f"{self.name}: no audio produced")
            post_process(raw, out, vs, self.native)
        return out


class PiperEngine(TTSEngine):
    name = "piper"
    native = {"speed": True, "volume": "post", "pitch": "post"}

    def _model(self, vs: VoiceSettings) -> str:
        s = get_settings()
        entry = voice_entry("piper", vs.voice)
        if entry.get("model_path"):
            return str(entry["model_path"])
        return s.piper_ja_model_path if entry.get("language") == "ja" else s.piper_en_model_path

    def available(self, vs: VoiceSettings) -> tuple[bool, str]:
        if not shutil.which("piper"):
            return False, "piper コマンドが見つかりません"
        model = self._model(vs)
        if not model or not Path(model).exists():
            return False, "Piperの音声モデル(.onnx)が設定されていません"
        return True, ""

    def _raw(self, text: str, vs: VoiceSettings, out: Path) -> Path:
        subprocess.run(
            ["piper", "--model", self._model(vs), "--output_file", str(out),
             "--length_scale", f"{1 / vs.speed:.3f}", "--sentence_silence", f"{vs.pause:.2f}"],
            input=text.encode("utf-8"), check=True, capture_output=True, timeout=600,
        )  # fmt: skip
        return out


class OpenJTalkEngine(TTSEngine):
    name = "openjtalk"
    native = {"speed": True, "volume": True, "pitch": True}

    def available(self, vs: VoiceSettings) -> tuple[bool, str]:
        entry = voice_entry("openjtalk", vs.voice)
        if not shutil.which("open_jtalk"):
            return False, "open_jtalk コマンドが見つかりません"
        if not Path(str(entry.get("model_path", ""))).exists():
            return False, "HTS voice ファイルが見つかりません"
        if not Path(str(entry.get("dictionary", ""))).exists():
            return False, "辞書ディレクトリが見つかりません"
        return True, ""

    def _raw(self, text: str, vs: VoiceSettings, out: Path) -> Path:
        entry = voice_entry("openjtalk", vs.voice)
        gain_db = 20 * math.log10(max(0.01, vs.volume))
        txt = out.with_suffix(".txt")
        # Open JTalk reads one utterance per line
        txt.write_text(" ".join(text.split()), encoding="utf-8")
        subprocess.run(
            ["open_jtalk", "-x", str(entry["dictionary"]), "-m", str(entry["model_path"]),
             "-r", f"{vs.speed:.3f}", "-fm", f"{vs.pitch:.2f}", "-g", f"{gain_db:.2f}",
             "-ow", str(out), str(txt)],
            check=True, capture_output=True, timeout=600,
        )  # fmt: skip
        return out


class ESpeakEngine(TTSEngine):
    name = "espeak"
    native = {"speed": True, "volume": True, "pitch": "post"}

    def available(self, vs: VoiceSettings) -> tuple[bool, str]:
        if not shutil.which("espeak-ng"):
            return False, "espeak-ng コマンドが見つかりません"
        return True, ""

    def _raw(self, text: str, vs: VoiceSettings, out: Path) -> Path:
        entry = voice_entry("espeak", vs.voice)
        subprocess.run(
            ["espeak-ng", "-v", str(entry.get("voice", "en-us")), "-s", str(int(165 * vs.speed)),
             "-a", str(int(min(200, 100 * vs.volume))), "-w", str(out), text],
            check=True, capture_output=True, timeout=600,
        )  # fmt: skip
        return out


class VoicevoxEngine(TTSEngine):
    """VOICEVOX ENGINE HTTP API (run the engine locally, e.g. its official Docker image).
    POST /audio_query?text=..&speaker=ID  ->  POST /synthesis?speaker=ID"""

    name = "voicevox"
    native = {"speed": True, "volume": True, "pitch": True}

    def __init__(self, base_url: str | None = None, transport: httpx.BaseTransport | None = None):
        import os

        self.base_url = (base_url or os.environ.get("VOICEVOX_URL") or "").rstrip("/")
        self.transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, timeout=120, transport=self.transport)

    def available(self, vs: VoiceSettings) -> tuple[bool, str]:
        if not self.base_url:
            return False, "VOICEVOX_URL が未設定です（例: http://127.0.0.1:50021）"
        if voice_entry("voicevox", vs.voice).get("speaker_id") is None:
            return False, "voices.yaml に speaker_id がありません"
        try:
            with self._client() as c:
                r = c.get("/version")
            return (r.status_code == 200, "" if r.status_code == 200 else f"HTTP {r.status_code}")
        except httpx.HTTPError as exc:
            return False, f"VOICEVOX ENGINE に接続できません: {exc}"

    def _raw(self, text: str, vs: VoiceSettings, out: Path) -> Path:
        speaker = voice_entry("voicevox", vs.voice)["speaker_id"]
        with self._client() as c:
            q = c.post("/audio_query", params={"text": text, "speaker": speaker})
            q.raise_for_status()
            query = q.json()
            query["speedScale"] = vs.speed
            query["volumeScale"] = vs.volume
            # pitchScale is an offset (about -0.15..0.15); map semitones conservatively
            query["pitchScale"] = round(vs.pitch * 0.025, 3)
            query["postPhonemeLength"] = vs.pause
            query["outputSamplingRate"] = 48000
            query["outputStereo"] = False
            r = c.post("/synthesis", params={"speaker": speaker}, json=query)
            r.raise_for_status()
            out.write_bytes(r.content)
        return out


class KokoroEngine(TTSEngine):
    """Kokoro-82M via the ``kokoro`` Python package (installed separately by the operator:
    ``pip install kokoro soundfile``; Japanese also needs ``misaki[ja]``)."""

    name = "kokoro"
    native = {"speed": True, "volume": "post", "pitch": "post"}

    def available(self, vs: VoiceSettings) -> tuple[bool, str]:
        if importlib.util.find_spec("kokoro") is None:
            return False, "kokoro パッケージが未インストールです（pip install kokoro）"
        return True, ""

    def _raw(self, text: str, vs: VoiceSettings, out: Path) -> Path:
        from kokoro import KPipeline  # type: ignore[import-not-found]

        entry = voice_entry("kokoro", vs.voice)
        pipeline = KPipeline(lang_code=str(entry.get("lang_code", "a")))
        frames: list[bytes] = []
        for _gs, _ps, audio in pipeline(text, voice=vs.voice, speed=vs.speed):
            data = audio.numpy() if hasattr(audio, "numpy") else audio
            frames.append((data.clip(-1, 1) * 32767).astype("<i2").tobytes())
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"".join(frames))
        return out


class MockEngine(TTSEngine):
    """Timed silence. Output is flagged as mock and can never be published."""

    name = "mock"
    native = {"speed": True, "volume": True, "pitch": True}

    def available(self, vs: VoiceSettings) -> tuple[bool, str]:
        return True, ""

    def _raw(self, text: str, vs: VoiceSettings, out: Path) -> Path:
        from app.services.script_generator import estimate_duration

        lang = str(vs.extra.get("language", "ja"))
        seconds = max(1.5, estimate_duration(text, lang) / vs.speed)
        subprocess.run(
            [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", "anullsrc=r=48000:cl=mono", "-t", f"{seconds:.2f}", str(out)],
            check=True, capture_output=True, timeout=120,
        )  # fmt: skip
        return out


ENGINES: dict[str, type[TTSEngine]] = {
    "piper": PiperEngine,
    "voicevox": VoicevoxEngine,
    "openjtalk": OpenJTalkEngine,
    "kokoro": KokoroEngine,
    "espeak": ESpeakEngine,
    "mock": MockEngine,
}


def get_engine(name: str) -> TTSEngine:
    if name not in ENGINES:
        raise TTSUnavailableError(f"unknown TTS engine {name}")
    return ENGINES[name]()
