"""SQLAlchemy ORM models."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


MONEY = Numeric(12, 2)


class ProjectStatus:
    DRAFT = "draft"
    RESEARCHING = "researching"
    FACT_CHECKING = "fact_checking"
    SCRIPTING = "scripting"
    LOCALIZING = "localizing"
    PLANNING = "planning"
    COLLECTING_ASSETS = "collecting_assets"
    NARRATING = "narrating"
    RENDERING = "rendering"
    QUALITY_CHECK = "quality_check"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    UPLOADING = "uploading"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    ON_HOLD = "on_hold"
    FAILED = "failed"
    AWAITING_INPUT = "awaiting_input"

    ALL = [
        DRAFT, RESEARCHING, FACT_CHECKING, SCRIPTING, LOCALIZING, PLANNING,
        COLLECTING_ASSETS, NARRATING, RENDERING, QUALITY_CHECK, AWAITING_APPROVAL,
        APPROVED, REJECTED, UPLOADING, SCHEDULED, PUBLISHED, ON_HOLD, FAILED, AWAITING_INPUT,
    ]  # fmt: skip

    LABELS_JA = {
        DRAFT: "下書き", RESEARCHING: "資料収集中", FACT_CHECKING: "事実確認中",
        SCRIPTING: "台本制作中", LOCALIZING: "多言語化中", PLANNING: "映像構成中",
        COLLECTING_ASSETS: "素材収集中", NARRATING: "ナレーション生成中",
        RENDERING: "動画編集中", QUALITY_CHECK: "品質チェック中",
        AWAITING_APPROVAL: "承認待ち", APPROVED: "承認済み", REJECTED: "差し戻し",
        UPLOADING: "アップロード中", SCHEDULED: "公開予約済み", PUBLISHED: "アップロード済み",
        ON_HOLD: "保留", FAILED: "エラー", AWAITING_INPUT: "手動入力待ち",
    }  # fmt: skip


class JobStatus:
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class ReservationStatus:
    RESERVED = "reserved"
    SETTLED = "settled"
    RELEASED = "released"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class Channel(Base):
    __tablename__ = "channels"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name_ja: Mapped[str] = mapped_column(String(200))
    name_en: Mapped[str] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    publishing_allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    youtube_channel_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Topic(Base):
    __tablename__ = "topics"
    __table_args__ = (Index("ix_topics_channel_status", "channel_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id"))
    title: Mapped[str] = mapped_column(String(300))
    title_en: Mapped[str | None] = mapped_column(String(300), nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    keywords: Mapped[list[str]] = mapped_column(JSON, default=list)
    source_kind: Mapped[str] = mapped_column(String(40), default="manual")
    source_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20), default="new")
    score_total: Mapped[float] = mapped_column(Float, default=0.0)
    score_breakdown: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    duplicate_of_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    similarity: Mapped[float] = mapped_column(Float, default=0.0)
    contains_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id"))
    topic_id: Mapped[int | None] = mapped_column(ForeignKey("topics.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(300))
    style: Mapped[str] = mapped_column(String(40), default="documentary")
    status: Mapped[str] = mapped_column(String(30), default=ProjectStatus.DRAFT, index=True)
    month_key: Mapped[str] = mapped_column(String(7), index=True)

    unique_angle: Mapped[str] = mapped_column(Text, default="")
    viewer_takeaway: Mapped[str] = mapped_column(Text, default="")
    differentiation: Mapped[str] = mapped_column(Text, default="")
    overlap_score: Mapped[float] = mapped_column(Float, default=0.0)
    contains_mock: Mapped[bool] = mapped_column(Boolean, default=False)

    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    ai_images: Mapped[int] = mapped_column(Integer, default=0)

    research_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    script: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    script_en: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    scene_plan: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    video_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    quality_report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    scheduled_publish_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    channel: Mapped[Channel] = relationship()
    topic: Mapped[Topic | None] = relationship()
    sources: Mapped[list[Source]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    claims: Mapped[list[Claim]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    outputs: Mapped[list[OutputFile]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )

    @property
    def status_label(self) -> str:
        return ProjectStatus.LABELS_JA.get(self.status, self.status)


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    source_key: Mapped[str] = mapped_column(String(20))  # S1, S2 ... used in scripts
    source_type: Mapped[str] = mapped_column(String(30), default="web")
    provider: Mapped[str] = mapped_column(String(30), default="manual")
    title: Mapped[str] = mapped_column(String(500))
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    doi: Mapped[str | None] = mapped_column(String(200), nullable=True)
    authors: Mapped[list[str]] = mapped_column(JSON, default=list)
    published: Mapped[str | None] = mapped_column(String(40), nullable=True)
    publisher: Mapped[str | None] = mapped_column(String(300), nullable=True)
    trusted: Mapped[bool] = mapped_column(Boolean, default=False)
    peer_reviewed: Mapped[bool] = mapped_column(Boolean, default=False)
    content_hash: Mapped[str] = mapped_column(String(64))
    excerpt: Mapped[str] = mapped_column(Text, default="")  # compressed text kept for audit
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    relevance: Mapped[float] = mapped_column(Float, default=0.0)
    contains_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="sources")


class Claim(Base):
    __tablename__ = "claims"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    claim_key: Mapped[str] = mapped_column(String(30))
    text: Mapped[str] = mapped_column(Text)
    classification: Mapped[str] = mapped_column(String(30), default="unverified")
    supporting_source_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    contradicting_source_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    explanation: Mapped[str] = mapped_column(Text, default="")
    recommended_revision: Mapped[str] = mapped_column(Text, default="")
    importance: Mapped[str] = mapped_column(String(10), default="normal")  # normal / major
    publication_blocked: Mapped[bool] = mapped_column(Boolean, default=True)
    reviewed_by_human: Mapped[bool] = mapped_column(Boolean, default=False)

    project: Mapped[Project] = relationship(back_populates="claims")


class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(80), unique=True)
    asset_type: Mapped[str] = mapped_column(String(20), default="image")
    origin: Mapped[str] = mapped_column(String(30), default="external")
    source_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    original_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    creator: Mapped[str | None] = mapped_column(String(300), nullable=True)
    license: Mapped[str | None] = mapped_column(String(100), nullable=True)
    license_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    commercial_use_allowed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    modification_allowed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    attribution_required: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    share_alike: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    attribution_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    local_path: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=False)
    # real_photo / public_domain / licensed_footage / own_map / own_timeline / own_graph /
    # programmatic / ai_still / ai_video  (see app.services.asset_policy.PRIORITY)
    category: Mapped[str] = mapped_column(String(30), default="programmatic")
    # on-screen label, e.g. "AI再現イメージ" (never shown for real photos)
    label: Mapped[str] = mapped_column(String(100), default="")
    uploaded_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    license_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    publication_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    license_notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OutputFile(Base):
    __tablename__ = "output_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))  # video/shorts/thumbnail/audio/subtitle
    language: Mapped[str] = mapped_column(String(5))
    path: Mapped[str] = mapped_column(String(1000))
    sha256: Mapped[str] = mapped_column(String(64))
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="outputs")


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status_run_after", "status", "run_after"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_type: Mapped[str] = mapped_column(String(40))
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    channel_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=JobStatus.QUEUED)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_after: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    locked_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BudgetEntry(Base):
    """Ledger of paid-API reservations and actual spend."""

    __tablename__ = "budget_entries"
    __table_args__ = (Index("ix_budget_month_status", "month_key", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    category: Mapped[str] = mapped_column(String(30), default="text_ai")
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(120), default="")
    task: Mapped[str] = mapped_column(String(60), default="")
    status: Mapped[str] = mapped_column(String(30), default=ReservationStatus.RESERVED)
    estimated_jpy: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    reserved_jpy: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    actual_jpy: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    request_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    day_key: Mapped[str] = mapped_column(String(10), index=True)
    month_key: Mapped[str] = mapped_column(String(7))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class CacheEvent(Base):
    __tablename__ = "cache_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    namespace: Mapped[str] = mapped_column(String(60))
    hit: Mapped[bool] = mapped_column(Boolean)
    estimated_saved_jpy: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String(20))  # approved / rejected / revoked
    actor: Mapped[str] = mapped_column(String(100))
    comment: Mapped[str] = mapped_column(Text, default="")
    # sha256 of every output file at approval time: {"video:ja:": "...", ...}
    file_hashes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Upload(Base):
    __tablename__ = "uploads"
    __table_args__ = (UniqueConstraint("file_sha256", name="uq_upload_file_sha256"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    language: Mapped[str] = mapped_column(String(5))
    kind: Mapped[str] = mapped_column(String(10), default="long")  # long / shorts
    channel_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # resumable upload session (YouTube upload URI) and bytes confirmed by the server
    session_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    bytes_sent: Mapped[int] = mapped_column(Integer, default=0)
    youtube_video_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    privacy_status: Mapped[str] = mapped_column(String(20), default="private")
    publish_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    file_sha256: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(300), default="")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    contains_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AnalyticsSnapshot(Base):
    __tablename__ = "analytics_snapshots"
    __table_args__ = (UniqueConstraint("youtube_video_id", "day", name="uq_analytics_video_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    upload_id: Mapped[int | None] = mapped_column(ForeignKey("uploads.id"), nullable=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    channel_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    youtube_video_id: Mapped[str] = mapped_column(String(40))
    day: Mapped[str] = mapped_column(String(10))
    views: Mapped[int] = mapped_column(Integer, default=0)
    watch_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    average_view_duration: Mapped[float] = mapped_column(Float, default=0.0)
    likes: Mapped[int] = mapped_column(Integer, default=0)
    comments: Mapped[int] = mapped_column(Integer, default=0)
    subscribers_gained: Mapped[int] = mapped_column(Integer, default=0)
    estimated_revenue_jpy: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    contains_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CompetitorChannel(Base):
    __tablename__ = "competitor_channels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel_id: Mapped[str] = mapped_column(String(64))  # our channel
    youtube_channel_id: Mapped[str] = mapped_column(String(64), unique=True)
    title: Mapped[str] = mapped_column(String(300))
    subscriber_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    video_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uploads_per_month: Mapped[float | None] = mapped_column(Float, nullable=True)
    popular_themes: Mapped[list[str]] = mapped_column(JSON, default=list)
    style_trends: Mapped[list[str]] = mapped_column(JSON, default=list)
    contains_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CompetitorVideo(Base):
    __tablename__ = "competitor_videos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competitor_id: Mapped[int] = mapped_column(
        ForeignKey("competitor_channels.id", ondelete="CASCADE")
    )
    youtube_video_id: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(300))
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    view_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    relative_growth: Mapped[float | None] = mapped_column(Float, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UsageEvent(Base):
    """Non-monetary usage counters: TTS characters/seconds, AI images, YouTube quota units."""

    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_kind_day", "kind", "day_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))  # tts_chars/tts_seconds/ai_image/yt_quota
    engine: Mapped[str] = mapped_column(String(60), default="")  # engine / API operation
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    channel_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    day_key: Mapped[str] = mapped_column(String(10))
    month_key: Mapped[str] = mapped_column(String(7))
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str] = mapped_column(String(100), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(80))
    target: Mapped[str] = mapped_column(String(200), default="")
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    level: Mapped[str] = mapped_column(String(10), default="info")
    title: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text, default="")
    delivered: Mapped[bool] = mapped_column(Boolean, default=False)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
