"""Application configuration.

Values come from (lowest to highest priority):
1. YAML files in ``config/``
2. Environment variables (``.env`` is loaded if present)

Runtime switches that the operator flips from the dashboard (emergency stop,
paid API, channel enable) are stored in the database and layered on top by
``app.services.job_manager.RuntimeFlags``.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", PROJECT_ROOT / "config"))
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (does not override already-set variables)."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


def _env_bool(name: str, default: bool) -> bool:
    value = _env(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    return default if value is None else int(value)


def _env_decimal(name: str, default: Decimal) -> Decimal:
    value = _env(name)
    return default if value is None else Decimal(value)


def load_yaml(name: str) -> dict[str, Any]:
    path = CONFIG_DIR / name
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{name} must contain a mapping")
    return data


@dataclass
class Settings:
    app_name: str = "AI MEDIA STUDIO"
    app_env: str = "development"
    app_host: str = "0.0.0.0"  # noqa: S104 - container default, documented
    app_port: int = 8000
    timezone: str = "Asia/Tokyo"
    secret_key: str = ""
    secret_key_is_ephemeral: bool = False
    admin_username: str = "admin"
    admin_password_hash: str = ""
    database_url: str = "sqlite:///./data/database/media_studio.db"
    data_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data")

    mock_mode: bool = True
    paid_api_enabled: bool = False
    auto_publish_enabled: bool = False
    require_human_approval: bool = True
    emergency_stop: bool = False

    monthly_budget_jpy: Decimal = Decimal("10000")
    monthly_infrastructure_reserve_jpy: Decimal = Decimal("2000")
    project_budget_jpy: Decimal = Decimal("650")
    daily_budget_jpy: Decimal = Decimal("1500")
    usd_jpy_rate: Decimal = Decimal("150")
    cost_safety_multiplier: Decimal = Decimal("1.20")
    max_monthly_projects: int = 12
    max_project_input_tokens: int = 100_000
    max_project_output_tokens: int = 20_000
    max_project_llm_calls: int = 10
    max_project_ai_images: int = 12
    max_project_ai_video_seconds: int = 0

    gemini_api_key: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    gemini_model: str = ""
    openai_model: str = ""
    anthropic_model: str = ""
    crossref_contact_email: str = ""
    openalex_api_key: str = ""

    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_redirect_uri: str = ""
    youtube_token_encryption_key: str = ""

    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    piper_enabled: bool = False
    piper_ja_model_path: str = ""
    piper_en_model_path: str = ""
    notification_webhook_url: str = ""

    video_width: int = 1920
    video_height: int = 1080
    video_fps: int = 30
    shorts_width: int = 1080
    shorts_height: int = 1920
    log_level: str = "INFO"

    app_yaml: dict[str, Any] = field(default_factory=dict)
    channels_yaml: dict[str, Any] = field(default_factory=dict)
    models_yaml: dict[str, Any] = field(default_factory=dict)
    pricing_yaml: dict[str, Any] = field(default_factory=dict)
    budgets_yaml: dict[str, Any] = field(default_factory=dict)
    sources_yaml: dict[str, Any] = field(default_factory=dict)
    styles_yaml: dict[str, Any] = field(default_factory=dict)

    # ---- convenience -------------------------------------------------
    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    def section(self, name: str) -> dict[str, Any]:
        value = self.app_yaml.get(name, {})
        return value if isinstance(value, dict) else {}

    @property
    def video(self) -> dict[str, Any]:
        merged = dict(self.section("video"))
        merged.update(
            {"width": self.video_width, "height": self.video_height, "fps": self.video_fps}
        )
        return merged

    @property
    def shorts(self) -> dict[str, Any]:
        merged = dict(self.section("shorts"))
        merged.update({"width": self.shorts_width, "height": self.shorts_height})
        return merged

    @property
    def languages(self) -> list[str]:
        return list(self.section("languages").get("enabled", ["ja", "en"]))

    def path(self, *parts: str) -> Path:
        p = self.data_dir.joinpath(*parts)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def styles(self) -> dict[str, Any]:
        return dict(self.styles_yaml.get("styles", {}))

    @property
    def channel_defs(self) -> list[dict[str, Any]]:
        return list(self.channels_yaml.get("channels", []))


def build_settings() -> Settings:
    _load_dotenv(PROJECT_ROOT / ".env")
    app_yaml = load_yaml("settings.yaml")
    budgets = load_yaml("budgets.yaml")
    pricing = load_yaml("pricing.yaml")
    op = app_yaml.get("operation", {}) or {}
    application = app_yaml.get("application", {}) or {}
    project_limits = budgets.get("project_limits", {}) or {}

    data_dir = Path(_env("DATA_DIR", str(PROJECT_ROOT / "data")) or "data")
    if not data_dir.is_absolute():
        data_dir = (PROJECT_ROOT / data_dir).resolve()

    app_env = _env("APP_ENV", "development") or "development"
    secret = _env("APP_SECRET_KEY", "") or ""
    ephemeral = False
    if not secret:
        if app_env.lower() == "production":
            raise RuntimeError("APP_SECRET_KEY must be set in production")
        secret = secrets.token_urlsafe(48)
        ephemeral = True

    db_url = _env("DATABASE_URL", "sqlite:///./data/database/media_studio.db") or ""
    if db_url.startswith("sqlite:///./"):
        db_url = "sqlite:///" + str((PROJECT_ROOT / db_url[len("sqlite:///./") :]).resolve())

    s = Settings(
        app_name=_env("APP_NAME", application.get("name", "AI MEDIA STUDIO")) or "",
        app_env=app_env,
        app_host=_env("APP_HOST", "0.0.0.0") or "0.0.0.0",  # noqa: S104
        app_port=_env_int("APP_PORT", 8000),
        timezone=_env("APP_TIMEZONE", application.get("timezone", "Asia/Tokyo")) or "Asia/Tokyo",
        secret_key=secret,
        secret_key_is_ephemeral=ephemeral,
        admin_username=_env("ADMIN_USERNAME", "admin") or "admin",
        admin_password_hash=_env("ADMIN_PASSWORD_HASH", "") or "",
        database_url=db_url,
        data_dir=data_dir,
        mock_mode=_env_bool("MOCK_MODE", bool(application.get("mock_mode", True))),
        paid_api_enabled=_env_bool("PAID_API_ENABLED", bool(op.get("paid_api_enabled", False))),
        auto_publish_enabled=_env_bool(
            "AUTO_PUBLISH_ENABLED", bool(op.get("auto_publish_enabled", False))
        ),
        require_human_approval=_env_bool(
            "REQUIRE_HUMAN_APPROVAL", bool(op.get("require_human_approval", True))
        ),
        emergency_stop=_env_bool("EMERGENCY_STOP", bool(op.get("emergency_stop", False))),
        monthly_budget_jpy=_env_decimal(
            "MONTHLY_BUDGET_JPY", Decimal(str(budgets.get("monthly_limit", 10000)))
        ),
        monthly_infrastructure_reserve_jpy=_env_decimal(
            "MONTHLY_INFRASTRUCTURE_RESERVE_JPY",
            Decimal(str(budgets.get("infrastructure_reserve", 2000))),
        ),
        project_budget_jpy=_env_decimal(
            "PROJECT_BUDGET_JPY", Decimal(str(budgets.get("project_limit", 650)))
        ),
        daily_budget_jpy=_env_decimal(
            "DAILY_BUDGET_JPY", Decimal(str(budgets.get("daily_limit", 1500)))
        ),
        usd_jpy_rate=_env_decimal("USD_JPY_RATE", Decimal(str(pricing.get("usd_jpy_rate", 150)))),
        cost_safety_multiplier=_env_decimal(
            "COST_SAFETY_MULTIPLIER", Decimal(str(budgets.get("safety_multiplier", "1.20")))
        ),
        max_monthly_projects=_env_int(
            "MAX_MONTHLY_PROJECTS", int(op.get("max_monthly_projects", 12))
        ),
        max_project_input_tokens=_env_int(
            "MAX_PROJECT_INPUT_TOKENS", int(project_limits.get("input_tokens", 100_000))
        ),
        max_project_output_tokens=_env_int(
            "MAX_PROJECT_OUTPUT_TOKENS", int(project_limits.get("output_tokens", 20_000))
        ),
        max_project_llm_calls=_env_int(
            "MAX_PROJECT_LLM_CALLS", int(project_limits.get("llm_calls", 10))
        ),
        max_project_ai_images=_env_int(
            "MAX_PROJECT_AI_IMAGES", int(project_limits.get("ai_images", 12))
        ),
        max_project_ai_video_seconds=_env_int(
            "MAX_PROJECT_AI_VIDEO_SECONDS", int(project_limits.get("ai_video_seconds", 0))
        ),
        gemini_api_key=_env("GEMINI_API_KEY", "") or "",
        openai_api_key=_env("OPENAI_API_KEY", "") or "",
        anthropic_api_key=_env("ANTHROPIC_API_KEY", "") or "",
        gemini_model=_env("GEMINI_MODEL", "") or "",
        openai_model=_env("OPENAI_MODEL", "") or "",
        anthropic_model=_env("ANTHROPIC_MODEL", "") or "",
        crossref_contact_email=_env("CROSSREF_CONTACT_EMAIL", "") or "",
        openalex_api_key=_env("OPENALEX_API_KEY", "") or "",
        youtube_client_id=_env("YOUTUBE_CLIENT_ID", "") or "",
        youtube_client_secret=_env("YOUTUBE_CLIENT_SECRET", "") or "",
        youtube_redirect_uri=_env("YOUTUBE_REDIRECT_URI", "") or "",
        youtube_token_encryption_key=_env("YOUTUBE_TOKEN_ENCRYPTION_KEY", "") or "",
        ffmpeg_path=_env("FFMPEG_PATH", "ffmpeg") or "ffmpeg",
        ffprobe_path=_env("FFPROBE_PATH", "ffprobe") or "ffprobe",
        piper_enabled=_env_bool("PIPER_ENABLED", False),
        piper_ja_model_path=_env("PIPER_JA_MODEL_PATH", "") or "",
        piper_en_model_path=_env("PIPER_EN_MODEL_PATH", "") or "",
        notification_webhook_url=_env("NOTIFICATION_WEBHOOK_URL", "") or "",
        video_width=_env_int("VIDEO_WIDTH", int(app_yaml.get("video", {}).get("width", 1920))),
        video_height=_env_int("VIDEO_HEIGHT", int(app_yaml.get("video", {}).get("height", 1080))),
        video_fps=_env_int("VIDEO_FPS", int(app_yaml.get("video", {}).get("fps", 30))),
        shorts_width=_env_int("SHORTS_WIDTH", int(app_yaml.get("shorts", {}).get("width", 1080))),
        shorts_height=_env_int(
            "SHORTS_HEIGHT", int(app_yaml.get("shorts", {}).get("height", 1920))
        ),
        log_level=_env("LOG_LEVEL", "INFO") or "INFO",
        app_yaml=app_yaml,
        channels_yaml=load_yaml("channels.yaml"),
        models_yaml=load_yaml("models.yaml"),
        pricing_yaml=pricing,
        budgets_yaml=budgets,
        sources_yaml=load_yaml("sources.yaml"),
        styles_yaml=load_yaml("styles.yaml"),
    )
    if s.is_production and s.mock_mode:
        # demo/mock data must never exist on a production deployment
        raise RuntimeError("APP_ENV=production では MOCK_MODE=false が必要です（ダミーデータ禁止）")
    for sub in ("database", "projects", "assets", "cache", "exports", "logs"):
        (s.data_dir / sub).mkdir(parents=True, exist_ok=True)
    return s


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return build_settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
