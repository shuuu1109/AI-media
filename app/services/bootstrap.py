"""Startup helpers shared by web, worker, scheduler and CLI."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Channel

FEATURES = [
    # (name, status, note) status: available / disabled / unsupported
    ("ネタ収集（OpenAlex・RSS）", "available", "無料API。Mockモードではデモ企画"),
    ("企画評価（ルールベース100点）", "available", "AI不使用"),
    ("重複判定", "available", "ハッシュ・類似度"),
    ("資料収集・圧縮（Crossref・OpenAlex）", "available", "抽出要約はAI不使用"),
    ("台本生成（AI）／手動インポート", "available", "AIは有料API設定時のみ"),
    ("英語ローカライズ", "available", ""),
    ("事実確認（ルール＋AI）", "available", "AIは格上げ不可"),
    ("素材収集（Wikimedia Commons）", "available", "ライセンス不明は使用不可"),
    ("ナレーション（Piper）", "available", "Mockモードでは無音デモ音声"),
    ("字幕・動画編集・サムネイル・Shorts", "available", "FFmpeg / Pillow"),
    ("品質チェック", "available", ""),
    ("人間による公開承認", "available", "必須"),
    ("YouTubeアップロード・公開予約", "available", "OAuth設定後に利用可"),
    ("再生数分析・次回企画への反映", "available", ""),
    ("競合チャンネル調査", "available", "公開データのみ"),
    ("AI画像生成", "disabled", "settings.yaml assets.ai_image_enabled"),
    ("AI動画生成", "unsupported", "初期版では未対応"),
    ("自動公開（承認なし）", "disabled", "初期版では承認必須"),
    ("CHANNEL-04 歴史ミステリーの公開", "unsupported", "独立審査ルール未実装のため公開不可"),
]


def configure_logging() -> None:
    settings = get_settings()
    root = logging.getLogger()
    if any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        return
    root.setLevel(settings.log_level.upper())
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handler = RotatingFileHandler(
        settings.path("logs") / "app.log", maxBytes=5_000_000, backupCount=10, encoding="utf-8"
    )
    handler.setFormatter(fmt)
    root.addHandler(handler)
    if not any(type(h) is logging.StreamHandler for h in root.handlers):
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        root.addHandler(stream)


def sync_channels(session: Session) -> None:
    """Insert channels from channels.yaml; keep the operator's enabled toggle.

    ``publishing_allowed`` always follows the YAML so it cannot be unlocked
    from the dashboard.
    """
    for cfg in get_settings().channel_defs:
        ch = session.get(Channel, cfg["id"])
        if ch is None:
            ch = Channel(id=cfg["id"], enabled=bool(cfg.get("enabled", False)))
            session.add(ch)
        ch.name_ja = cfg.get("name_ja", cfg["id"])
        ch.name_en = cfg.get("name_en", cfg["id"])
        ch.publishing_allowed = bool(cfg.get("publishing_allowed", True))
        ch.youtube_channel_id = cfg.get("youtube_channel_id")
        ch.config = {k: v for k, v in cfg.items() if k not in {"id", "name_ja", "name_en"}}
    session.flush()
