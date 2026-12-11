"""Video/audio/subtitle processing and QA detectors, JA/EN asset sharing, local TTS,
AI-image guard rails and 'no dummy data' rules outside mock mode."""

from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.database import session_scope
from app.models import Asset
from app.providers.image import ProgrammaticImageProvider, _wrap, font_supports
from app.services.quality_checker import FAIL, check_subtitles, check_video_file
from app.services.renderer import (
    RenderCancelledError,
    crossfade_clips,
    detect_intervals,
    probe,
    render_clip,
    run_ffmpeg,
    stream_durations,
)
from app.services.subtitles import chunk_text
from tests.conftest import make_project, requires_ffmpeg


def _img(tmp_path: Path, name: str, color: str = "Scene") -> Path:
    return ProgrammaticImageProvider().card(tmp_path / f"{name}.png", color, "", 400, 300)


@requires_ffmpeg
def test_crossfade_keeps_total_length(tmp_path):
    t = 0.4
    slots = [1.5, 1.0, 1.2]
    clips = []
    for i, d in enumerate(slots):
        last = i == len(slots) - 1
        clips.append(
            render_clip(
                _img(tmp_path, str(i)),
                tmp_path / f"c{i}.mp4",
                d + (0 if last else t),
                320,
                180,
                15,
                "zoom_in",
                t / 2,
                "ultrafast",
                21,
                i == 0,
                last,
            )  # fmt: skip
        )
    durations = [probe(c).duration for c in clips]
    out = crossfade_clips(clips, durations, tmp_path / "x.mp4", t, 15, "ultrafast")
    assert abs(probe(out).duration - sum(slots)) < 0.25


@requires_ffmpeg
def test_qa_detects_black_frames_silence_and_av_mismatch(tmp_path):
    black = tmp_path / "black.mp4"
    run_ffmpeg(["-f", "lavfi", "-i", "color=c=black:s=320x180:r=15:d=4", "-f", "lavfi",
                "-i", "sine=frequency=440:sample_rate=48000:duration=1", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", "-c:a", "aac", str(black)])  # fmt: skip
    assert detect_intervals(black, "black", 2.0)
    sd = stream_durations(black)
    assert sd["video"] - sd["audio"] > 2
    problems = check_video_file(black, width=320, height=180, fps=15, min_d=1, max_d=60)
    text = " ".join(p[1] for p in problems)
    assert "黒画面" in text and "一致しません" in text
    # narration with a long gap of silence
    gap = tmp_path / "gap.mp4"
    run_ffmpeg(["-f", "lavfi", "-i", "color=c=gray:s=320x180:r=15:d=8", "-f", "lavfi",
                "-i", "sine=frequency=300:sample_rate=48000:duration=8", "-filter_complex",
                "[1:a]volume=enable='between(t,2,7)':volume=0[a]", "-map", "0:v", "-map", "[a]",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(gap)])  # fmt: skip
    problems = check_video_file(gap, width=320, height=180, fps=15, min_d=1, max_d=60)
    assert any("無音" in p[1] and p[0] == FAIL for p in problems)


def test_english_subtitles_never_split_words():
    text = ("The archaeologists documented interconnected causeways, reservoirs and "
            "monumental platforms extraordinarily well preserved beneath the canopy.")  # fmt: skip
    chunks = chunk_text(text, "en")
    words = text.replace(",", "").replace(".", "").split()
    rejoined = " ".join(chunks).replace(",", "").replace(".", "").split()
    assert rejoined == words and all(len(c) <= 42 for c in chunks)
    lines = _wrap("LiDARが明かした civilization と interconnected causeways", 12)
    assert not any(line.endswith("civ") or line.startswith("ilization") for line in lines)
    assert "civilization" in " ".join(lines)


def test_subtitle_checker_finds_overflow_midword_and_timing(tmp_path):
    srt = tmp_path / "en.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nThe survey found many struc\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\ntures under the forest\n\n"
        "3\n00:00:04,000 --> 00:00:30,000\n" + "x" * 80 + "\n",
        encoding="utf-8",
    )
    problems = " / ".join(
        p[1] for p in check_subtitles(srt, "en", "The survey found many structures", 10.0)
    )
    assert "途中で改行" in problems and "はみ出す" in problems and "超えています" in problems


def test_japanese_font_check():
    assert font_supports("考古学の字幕：マヤ文明（LiDAR）")
    assert not font_supports("\U0001f9ff\U0001fae8")  # glyphs the CJK font does not have


@requires_ffmpeg
def test_render_can_be_cancelled_and_cleans_temp_files(settings):
    from app.services.asset_manager import collect_assets
    from app.services.narration import generate_narration
    from app.services.renderer import render_long_video
    from app.services.research import collect_research
    from app.services.scene_planner import plan_scenes
    from app.services.script_generator import _demo_script, apply_script, validate_script

    with session_scope() as s:
        p = make_project(s, mock=True)
        collect_research(s, p)
        ids = {x.source_key for x in p.sources}
        apply_script(s, p, validate_script(_demo_script(p), ids), mock=True)
        plan_scenes(s, p)
        collect_assets(s, p, ["ja"])
        generate_narration(s, p, "ja")
        calls = {"n": 0}

        def stop_after_two() -> bool:
            calls["n"] += 1
            return calls["n"] > 2

        with pytest.raises(RenderCancelledError):
            render_long_video(s, p, "ja", should_stop=stop_after_two)
        clips = settings.data_dir / "projects" / str(p.id) / "render" / "ja" / "clips"
        assert not clips.exists()  # temp files removed on cancel
        assert not any(o.kind == "video" for o in p.outputs)


@requires_ffmpeg
def test_ja_en_share_assets_and_structure_only_durations_differ(settings):
    """English rendering must not collect/generate images again: photos are shared,
    scene ids are identical, only durations follow each language's narration."""
    from app.services.asset_manager import collect_assets
    from app.services.localization import localize_to_english
    from app.services.narration import generate_narration
    from app.services.renderer import render_long_video
    from app.services.research import collect_research
    from app.services.scene_planner import plan_scenes, scene_durations
    from app.services.script_generator import _demo_script, apply_script, validate_script

    with session_scope() as s:
        p = make_project(s, mock=True)
        collect_research(s, p)
        ids = {x.source_key for x in p.sources}
        apply_script(s, p, validate_script(_demo_script(p), ids), mock=True)
        localize_to_english(s, p)
        plan_scenes(s, p)
        collect_assets(s, p)
        n_assets = s.execute(select(func.count()).select_from(Asset)).scalar_one()
        for lang in ("ja", "en"):
            generate_narration(s, p, lang)
            render_long_video(s, p, lang)
        assert s.execute(select(func.count()).select_from(Asset)).scalar_one() == n_assets
        narr = p.scene_plan["narration"]
        dj = scene_durations(p.scene_plan, {x["id"]: x["duration"] for x in narr["ja"]["sections"]})
        de = scene_durations(p.scene_plan, {x["id"]: x["duration"] for x in narr["en"]["sections"]})
        assert set(dj) == set(de) and dj != de
        for entry in p.scene_plan["assets"].values():
            assert "shared" in entry or set(entry) == {"ja", "en"}


@pytest.mark.skipif(shutil.which("open_jtalk") is None, reason="open_jtalk not installed")
def test_open_jtalk_local_tts_produces_real_speech(tmp_path):
    from app.providers.tts import VoiceSettings, get_engine
    from app.services.renderer import volume_stats

    vs = VoiceSettings("openjtalk", "nitech_m001", speed=1.1, pitch=1.0, volume=1.0)
    out = get_engine("openjtalk").synthesize(
        "マヤ文明の都市が見つかりました。", vs, tmp_path / "a.wav"
    )
    info = probe(out)
    assert info.duration > 1.0 and volume_stats(out)["mean_volume"] > -40


def test_outside_mock_mode_no_dummy_narration_or_topics(settings, monkeypatch):
    from app.services import discovery
    from app.services.narration import NarrationUnavailableError, generate_narration

    settings.mock_mode = False
    with session_scope() as s:
        p = make_project(s)
        p.script = {"sections": [{"id": "sec1", "narration": "テスト"}]}
        with pytest.raises(NarrationUnavailableError):
            generate_narration(s, p, "ja")  # VOICEVOX not running -> error, never silence
        monkeypatch.setattr(discovery, "_research_candidates", lambda ch, per_topic=2: [])
        assert discovery.discover_topics(s, "archaeology") == []  # no demo topics


def test_production_env_refuses_mock_mode(monkeypatch):
    from app import config

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_MODE", "true")
    with pytest.raises(RuntimeError, match="ダミーデータ禁止"):
        config.build_settings()


def test_ai_image_limits_dedupe_and_unknown_price(settings, tmp_path):
    from app.services.asset_policy import AIImageLimitError, generate_ai_image
    from app.services.budget_manager import UnknownPricingError
    from tests.conftest import set_production_mode

    class FakeImages:
        model = "img-model"

        def __init__(self, price):
            self.price, self.calls = price, 0

        def enabled(self):
            return True

        def estimate_cost(self, size="1536x1024"):
            return self.price

        def generate(self, prompt, output, size="1536x1024"):
            self.calls += 1
            ProgrammaticImageProvider().card(output, prompt[:20], "", 640, 360)
            return output

    settings.paid_api_enabled = True
    set_production_mode("LOW_COST_AUTO")
    settings.max_project_ai_images = 1
    with session_scope() as s:
        p = make_project(s)
        with pytest.raises(UnknownPricingError):
            generate_ai_image(s, p, "Maya plaza reconstruction", provider=FakeImages(None))
        prov = FakeImages(Decimal("6"))
        a1 = generate_ai_image(s, p, "Maya plaza reconstruction", provider=prov)
        a2 = generate_ai_image(s, p, "Maya plaza reconstruction", provider=prov)
        assert a1.asset_id == a2.asset_id and prov.calls == 1  # never generated twice
        assert a1.ai_generated and a1.label == "AI再現イメージ"
        with pytest.raises(AIImageLimitError):
            generate_ai_image(s, p, "another image", provider=prov)


def test_project_input_token_limit(settings):
    from app.services.ai_gateway import AIGateway, ProjectLimitExceededError

    settings.max_project_input_tokens = 10
    with session_scope() as s:
        pid = make_project(s).id
    with pytest.raises(ProjectLimitExceededError, match="input token"):
        AIGateway(settings)._claim_project_call(pid, 50, 10)


def test_english_cards_do_not_reuse_japanese_headings():
    from app.services.asset_manager import _card_lang

    with session_scope() as s:
        p = make_project(s)
        p.script_en = {"title": "T", "sections": [{"id": "sec2", "heading": "What S2 shows"}]}
        scene = {"scene_id": "sec2-a", "section_id": "sec2", "visual_type": "photo",
                 "card": {"title": "資料S2が示すこと", "subtitle": ""}}  # fmt: skip
        assert _card_lang(scene, p, "en")[0] == "What S2 shows"
        assert _card_lang(scene, p, "ja")[0] == "資料S2が示すこと"
