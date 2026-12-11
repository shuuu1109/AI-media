"""Pre-publication quality gate (rule-based; optional single AI review)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Project
from app.providers.image import font_supports
from app.services.ai_gateway import AIGateway, AIUnavailableError
from app.services.asset_manager import project_assets
from app.services.renderer import (
    RenderError,
    detect_intervals,
    probe,
    stream_durations,
    volume_stats,
)
from app.services.subtitles import MAX_CHARS
from app.services.voice_settings import terms_status

PASS, WARN, FAIL = "pass", "warn", "fail"


def _check(
    checks: list[dict[str, Any]], cid: str, label: str, status: str, detail: str = ""
) -> None:
    checks.append({"id": cid, "label": label, "status": status, "detail": detail})


def check_video_file(
    path: Path,
    *,
    width: int,
    height: int,
    fps: int,
    min_d: float,
    max_d: float,
    require_audio: bool = True,
    deep: bool = True,
    narration: bool = True,
) -> list[tuple[str, str]]:
    """Return a list of (status, message) problems for a rendered file."""
    problems: list[tuple[str, str]] = []
    if not path.exists():
        return [(FAIL, "ファイルが存在しません")]
    try:
        info = probe(path)
    except RenderError as exc:
        return [(FAIL, str(exc))]
    if (info.width, info.height) != (width, height):
        problems.append((FAIL, f"解像度 {info.width}x{info.height} (期待値 {width}x{height})"))
    if info.fps and abs(info.fps - fps) > 0.5:
        problems.append((FAIL, f"フレームレート {info.fps} (期待値 {fps})"))
    if info.video_codec != "h264":
        problems.append((FAIL, f"映像コーデック {info.video_codec}"))
    if info.pixel_format != "yuv420p":
        problems.append((WARN, f"ピクセルフォーマット {info.pixel_format}"))
    if not (min_d <= info.duration <= max_d):
        problems.append((FAIL, f"長さ {info.duration:.1f}秒 (許容 {min_d:.0f}〜{max_d:.0f}秒)"))
    if require_audio:
        if not info.has_audio:
            problems.append((FAIL, "音声トラックがありません"))
        else:
            vol = volume_stats(path)
            if vol.get("mean_volume", -999) < -50:
                problems.append((FAIL, f"音声がほぼ無音です (mean {vol.get('mean_volume')} dB)"))
            if vol.get("max_volume", -999) > -0.1:
                problems.append((WARN, f"ピークが高すぎます (max {vol.get('max_volume')} dB)"))
            streams = stream_durations(path)
            if "video" in streams and "audio" in streams:
                gap = abs(streams["video"] - streams["audio"])
                if gap > 0.5:
                    problems.append((FAIL, f"映像と音声の長さが一致しません（差 {gap:.2f}秒）"))
            if deep and narration and vol.get("mean_volume", -999) >= -50:
                silences = detect_intervals(path, "silence", 4.0)
                if silences:
                    s0, e0 = silences[0]
                    problems.append(
                        (FAIL, f"4秒以上の無音が{len(silences)}箇所（最初: {s0:.1f}〜{e0:.1f}秒）")
                    )
    if deep:
        blacks = detect_intervals(path, "black", 2.0)
        if blacks:
            s0, e0 = blacks[0]
            problems.append(
                (FAIL, f"2秒以上の黒画面が{len(blacks)}箇所（最初: {s0:.1f}〜{e0:.1f}秒）")
            )
    return problems


_SRT_TIME = re.compile(r"(\d+):(\d+):(\d+),(\d+)\s*-->\s*(\d+):(\d+):(\d+),(\d+)")


def _ts(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def check_subtitles(
    path: Path, language: str, source_text: str, video_duration: float | None
) -> list[tuple[str, str]]:
    """Cue overflow (text that would be cut off), timing beyond the video, English words
    split across lines/cues, and glyph coverage of the subtitle/thumbnail font."""
    if not path.exists():
        return [(FAIL, "字幕ファイルがありません")]
    text = path.read_text(encoding="utf-8")
    problems: list[tuple[str, str]] = []
    limit = int(MAX_CHARS.get(language, 40) * 1.25)
    cues = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    lines_all: list[str] = []
    overflow = 0
    last_end = 0.0
    for block in cues:
        rows = block.splitlines()
        m = _SRT_TIME.search(block)
        if not m:
            problems.append((FAIL, "字幕の時刻形式が不正です"))
            break
        start, end = _ts(*m.groups()[:4]), _ts(*m.groups()[4:])
        if end <= start:
            problems.append((FAIL, f"字幕の表示時間が不正です（{rows[0]}）"))
        last_end = max(last_end, end)
        body = [r for r in rows[2:] if r.strip()]
        if len(body) > 2 or any(len(r) > limit for r in body):
            overflow += 1
        lines_all.extend(body)
    if overflow:
        problems.append((FAIL, f"画面からはみ出す可能性のある字幕が{overflow}件"))
    if video_duration is not None and last_end > video_duration + 0.5:
        problems.append((FAIL, f"字幕が動画の長さを超えています（{last_end:.1f}秒）"))
    if language == "en":
        words = set(re.findall(r"[A-Za-z][A-Za-z'’-]*", source_text))
        for a, b in zip(lines_all, lines_all[1:], strict=False):
            ma, mb = re.search(r"([A-Za-z]+)$", a), re.match(r"([A-Za-z]+)", b)
            if ma and mb and (ma.group(1) + mb.group(1)) in words and ma.group(1) not in words:
                problems.append(
                    (FAIL, f"英単語が途中で改行されています: {ma.group(1)}|{mb.group(1)}")
                )
                break
    if not font_supports("".join(lines_all)[:4000]):
        problems.append((FAIL, "字幕/サムネイル用フォントで表示できない文字があります（豆腐文字）"))
    return problems


def run_quality_check(
    session: Session, project: Project, gateway: AIGateway | None = None
) -> dict[str, Any]:
    settings = get_settings()
    q = settings.section("quality")
    checks: list[dict[str, Any]] = []

    _check(
        checks,
        "mock",
        "Mockデータ不使用",
        FAIL if project.contains_mock else PASS,
        "Mock/デモデータを含むため公開できません" if project.contains_mock else "",
    )
    _check(
        checks,
        "channel",
        "チャンネル公開可否",
        PASS if project.channel.enabled and project.channel.publishing_allowed else FAIL,
        "" if project.channel.publishing_allowed else "このチャンネルは公開機能が無効です",
    )

    min_src = int(q.get("minimum_research_sources", 2))
    trusted = [s for s in project.sources if s.trusted]
    counted = trusted if q.get("require_verified_sources", True) else project.sources
    _check(
        checks,
        "sources",
        f"信頼できる資料 {min_src}件以上",
        PASS if len(counted) >= min_src else FAIL,
        f"{len(counted)}件",
    )

    if q.get("require_fact_check", True):
        blocked = [c for c in project.claims if c.publication_blocked]
        status = FAIL if (blocked or not project.claims) else PASS
        detail = (
            f"公開不可の主張 {len(blocked)}件: " + ", ".join(c.claim_key for c in blocked)
            if blocked
            else f"{len(project.claims)}件の主張を確認済み"
        )
        _check(checks, "fact_check", "事実確認", status, detail)

    missing = [
        k
        for k, v in (
            ("独自の論点", project.unique_angle),
            ("視聴者が得られる知識", project.viewer_takeaway),
            ("他動画との差別化", project.differentiation),
        )
        if not str(v).strip()
    ]
    _check(checks, "uniqueness", "独自性の記録", FAIL if missing else PASS, ", ".join(missing))
    overlap_status = (
        FAIL if project.overlap_score >= 0.8 else WARN if project.overlap_score >= 0.5 else PASS
    )
    _check(checks, "overlap", "過去動画との重複度", overlap_status, f"{project.overlap_score:.2f}")

    assets = project_assets(session, project)
    if q.get("require_asset_license_check", True):
        bad = [a.asset_id for a in assets if not (a.license_verified and a.publication_allowed)]
        _check(
            checks,
            "licenses",
            "素材ライセンス",
            FAIL if bad else PASS,
            ("使用不可素材: " + ", ".join(bad)) if bad else f"{len(assets)}件確認済み",
        )
    ai_assets = [a for a in assets if a.ai_generated]
    if q.get("require_ai_disclosure_review", True):
        _check(
            checks,
            "ai_disclosure",
            "AI生成コンテンツの開示",
            WARN if ai_assets else PASS,
            f"AI生成素材 {len(ai_assets)}件: 承認時に開示設定を確認してください"
            if ai_assets
            else "AI生成の映像素材なし",
        )

    v = settings.video
    s_cfg = settings.shorts
    for lang in settings.languages:
        outputs = [o for o in project.outputs if o.language == lang]
        video = next((o for o in outputs if o.kind == "video"), None)
        if q.get("require_video_check", True) or q.get("require_audio_check", True):
            if video is None:
                _check(checks, f"video_{lang}", f"長尺動画 ({lang})", FAIL, "未レンダリング")
            else:
                problems = check_video_file(
                    Path(video.path),
                    width=int(v["width"]),
                    height=int(v["height"]),
                    fps=int(v["fps"]),
                    min_d=float(v.get("min_duration_seconds", 480)),
                    max_d=float(v.get("max_duration_seconds", 720)),
                    require_audio=bool(q.get("require_audio_check", True)),
                )
                status = FAIL if any(p[0] == FAIL for p in problems) else WARN if problems else PASS
                _check(
                    checks,
                    f"video_{lang}",
                    f"長尺動画 ({lang})",
                    status,
                    " / ".join(p[1] for p in problems),
                )
        for short in [o for o in outputs if o.kind == "shorts"]:
            problems = check_video_file(
                Path(short.path),
                width=int(s_cfg["width"]),
                height=int(s_cfg["height"]),
                fps=int(v["fps"]),
                min_d=float(s_cfg.get("min_duration_seconds", 20)),
                max_d=float(s_cfg.get("max_duration_seconds", 60)),
                require_audio=False,
                narration=False,
            )
            status = FAIL if any(p[0] == FAIL for p in problems) else WARN if problems else PASS
            _check(
                checks,
                f"shorts_{lang}_{short.id}",
                f"Shorts ({lang})",
                status,
                " / ".join(p[1] for p in problems),
            )
        thumb = next((o for o in outputs if o.kind == "thumbnail"), None)
        _check(
            checks,
            f"thumbnail_{lang}",
            f"サムネイル ({lang})",
            PASS if thumb and Path(thumb.path).exists() else FAIL,
        )
        subs = next((o for o in outputs if o.kind == "subtitle"), None)
        if subs is None:
            _check(checks, f"subtitle_{lang}", f"字幕 ({lang})", FAIL, "未生成")
        else:
            script = project.script if lang == "ja" else project.script_en
            problems = check_subtitles(
                Path(subs.path),
                lang,
                str((script or {}).get("narration", "")),
                video.duration_seconds if video else None,
            )
            _check(
                checks,
                f"subtitle_{lang}",
                f"字幕 ({lang})",
                FAIL if problems else PASS,
                " / ".join(p[1] for p in problems),
            )
        narr = ((project.scene_plan or {}).get("narration") or {}).get(lang) or {}
        engine = narr.get("engine")
        if engine and engine != "silence":
            st = terms_status(session, engine, str(narr.get("voice", "")))
            _check(
                checks,
                f"voice_{lang}",
                f"音声の利用規約 ({lang})",
                PASS if st["confirmed"] else FAIL,
                f"{st['engine_label']} / {st['label']}: "
                + ("確認済み" if st["confirmed"] else "運営者による利用規約の確認が未完了です"),
            )
        meta = (project.video_metadata or {}).get(lang) or {}
        title = str(meta.get("title", ""))
        _check(
            checks,
            f"metadata_{lang}",
            f"タイトル・説明文 ({lang})",
            PASS if title and len(title) <= 100 and meta.get("description") else FAIL,
            f"タイトル{len(title)}文字",
        )

    ai_review = None
    if q.get("ai_review", False) and not project.contains_mock:
        session.commit()
        try:
            res = (gateway or AIGateway()).generate_sync(
                task="quality_review",
                prompt_name="quality_check",
                project_id=project.id,
                data={
                    "script": {
                        "title": (project.script or {}).get("title"),
                        "sections": [
                            {"id": s["id"], "narration": s["narration"][:600]}
                            for s in (project.script or {}).get("sections", [])
                        ],
                    },
                    "claims": [
                        {"id": c.claim_key, "text": c.text, "class": c.classification}
                        for c in project.claims
                    ],
                },
            )
            ai_review = res.data
            blockers = [i for i in (res.data.get("issues") or []) if i.get("severity") == "blocker"]
            _check(
                checks,
                "ai_review",
                "AI品質審査",
                FAIL if blockers else PASS,
                "; ".join(str(b.get("description", "")) for b in blockers)[:1000],
            )
        except AIUnavailableError:
            _check(checks, "ai_review", "AI品質審査", WARN, "AIプロバイダー未設定のためスキップ")

    report = {
        "checks": checks,
        "passed": not any(c["status"] == FAIL for c in checks),
        "warnings": sum(1 for c in checks if c["status"] == WARN),
        "ai_review": ai_review,
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    project.quality_report = report
    return report
