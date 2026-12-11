"""FREE_ASSISTED workflow: production modes, subscription-AI prompts and imports,
manual assets, asset/voice licence management."""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image
from sqlalchemy import select

from app.database import session_scope
from app.models import Asset, Project, ProjectStatus
from app.services import production_mode, runtime_flags
from app.services.asset_policy import (
    MAX_UPLOAD_BYTES,
    AssetUploadError,
    assign_to_scene,
    upload_asset,
)
from app.services.manual_import import (
    ImportFormatError,
    decode_upload,
    import_script_en,
    import_script_ja,
    import_sources,
)
from app.services.prompt_builder import PROMPT_KINDS, build, build_all
from app.services.research import add_manual_source
from app.services.voice_settings import (
    VoiceConfigError,
    confirm_terms,
    get_voice,
    set_voice,
    terms_status,
)
from tests.conftest import make_project

SCRIPT_MD = """# LiDARが明かしたマヤの都市
hook: 森の下に都市があった
unique_angle: 測量データの読み方に注目する
viewer_takeaway: LiDARで何が分かり何が分からないか
differentiation: 誇張報道と論文の差を比較する
description: 説明文
tags: マヤ, LiDAR
timeline: 250年: 古典期; 900年: 衰退

## sec1 導入
sources: S1
claims: C1
LiDARは航空機からレーザーを照射して地表の形を測る技術です。

## sec2 発見
sources: S1, S2
claims: C2
調査では多数の建造物が確認されたと報告されています。

## claims
- C1 [major] LiDARは航空機からレーザーで地形を測る (S1, S2)
- C2 調査で多数の建造物が報告された (S2)
"""

EN_MD = """# Maya City Revealed by LiDAR
description: English description
tags: Maya, LiDAR

## sec1 Intro
LiDAR measures the ground with laser pulses from an aircraft.

## sec2 Findings
The survey reported many structures.
"""


def _png(size=(640, 360), color=(120, 80, 40), fmt="PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def _with_sources(s):
    p = make_project(s)
    for title in ("LiDAR survey paper", "Museum press release"):
        add_manual_source(
            s, p, title=title, url="https://example.org/" + title.replace(" ", "-"),
            text="LiDAR measures terrain with laser pulses. Many structures were reported.",
        )  # fmt: skip
    return p


# --- production modes -------------------------------------------------------


def test_default_mode_is_free_assisted_and_blocks_paid_api(settings):
    settings.paid_api_enabled = True  # even if .env allows paid APIs
    with session_scope() as s:
        assert production_mode.get_mode(s) == production_mode.FREE_ASSISTED
        assert runtime_flags.paid_api_enabled(s) is False
        production_mode.set_mode(s, production_mode.LOW_COST_AUTO, "op")
    with session_scope() as s:
        assert runtime_flags.paid_api_enabled(s) is True


def test_full_auto_requires_explicit_env_permission(monkeypatch):
    with session_scope() as s, pytest.raises(production_mode.ModeChangeError):
        production_mode.set_mode(s, production_mode.FULL_AUTO, "op")
    monkeypatch.setenv("FULL_AUTO_ALLOWED", "true")
    with session_scope() as s:
        production_mode.set_mode(s, production_mode.FULL_AUTO, "op")
        assert production_mode.get_mode(s) == production_mode.FULL_AUTO
        # auto production still needs the separate dashboard switch
        assert runtime_flags.auto_production_enabled(s) is False
    monkeypatch.delenv("FULL_AUTO_ALLOWED")
    with session_scope() as s:  # permission withdrawn -> safest mode
        assert production_mode.get_mode(s) == production_mode.FREE_ASSISTED


def test_free_assisted_non_mock_waits_for_manual_script(settings):
    from app.models import Job
    from app.services.pipeline import _stage_localize, _stage_script

    settings.mock_mode = False
    with session_scope() as s:
        p = _with_sources(s)
        job = Job(job_type="script", project_id=p.id, payload={})
        res = _stage_script(s, p, job)
        assert res["halt"] and p.status == ProjectStatus.AWAITING_INPUT
        assert not p.contains_mock and not p.script  # no demo/dummy script
        import_script_ja(s, p, SCRIPT_MD)
        res = _stage_localize(s, p, Job(job_type="localize", project_id=p.id, payload={}))
        assert res["halt"] and p.status == ProjectStatus.AWAITING_INPUT
        import_script_en(s, p, EN_MD)
        res = _stage_localize(s, p, Job(job_type="localize", project_id=p.id, payload={}))
        assert res.get("manual") and "halt" not in res


# --- manual import ----------------------------------------------------------


def test_markdown_script_import_validates_and_keeps_scene_ids():
    with session_scope() as s:
        p = _with_sources(s)
        script = import_script_ja(s, p, SCRIPT_MD)
        assert [x["id"] for x in script["sections"]] == ["sec1", "sec2"]
        assert script["claims"][0]["importance"] == "major"
        assert script["timeline"][1] == {"year": "900年", "label": "衰退"}
        assert p.unique_angle and p.video_metadata["ja"]["tags"] == ["マヤ", "LiDAR"]
        en = import_script_en(s, p, EN_MD)
        assert en["imported"] and p.video_metadata["en"]["title"].startswith("Maya City")
        # English must keep the Japanese scene ids
        with pytest.raises(ImportFormatError, match="シーンID"):
            import_script_en(s, p, EN_MD.replace("## sec2", "## sec9"))


def test_json_script_import_and_unknown_source_rejected():
    with session_scope() as s:
        p = _with_sources(s)
        data = {
            "title": "T", "hook": "h", "unique_angle": "u", "viewer_takeaway": "v",
            "sections": [{"id": "sec1", "narration": "本文", "source_ids": ["S9"]}],
            "claims": [{"claim_id": "C1", "text": "主張", "source_ids": ["S1"]}],
        }  # fmt: skip
        with pytest.raises(ImportFormatError, match="S9"):
            import_script_ja(s, p, "```json\n" + json.dumps(data, ensure_ascii=False) + "\n```")
        data["sections"][0]["source_ids"] = ["S1"]
        assert import_script_ja(s, p, json.dumps(data))["title"] == "T"


@pytest.mark.parametrize("bad", ['{"title": "x",', "[1, 2, 3]", '{"title": "x"}', "   "])
def test_invalid_json_is_rejected_without_changes(bad):
    with session_scope() as s:
        p = _with_sources(s)
        with pytest.raises(ImportFormatError):
            import_script_ja(s, p, bad, "json" if bad.strip() else "auto")
        assert p.script == {}


def test_source_import_is_all_or_nothing():
    with session_scope() as s:
        p = make_project(s)
        good = {"title": "Paper", "url": "https://doi.org/10.1/x", "text": "x" * 40}
        with pytest.raises(ImportFormatError):
            import_sources(s, p, json.dumps([good, {"title": "no text"}]))
        assert p.sources == []
        md = "## Paper A\nurl: https://example.org/a\npublisher: Univ\n" + "本文の抜粋です。" * 5
        added = import_sources(s, p, md)
        assert [x.source_key for x in added] == ["S1"] and added[0].publisher == "Univ"


def test_uploaded_text_file_limits():
    with pytest.raises(ImportFormatError, match="大きすぎ"):
        decode_upload("a.md", b"x" * 300_001)
    with pytest.raises(ImportFormatError, match="形式"):
        decode_upload("a.exe", b"hello")
    with pytest.raises(ImportFormatError, match="UTF-8"):
        decode_upload("a.txt", "日本語".encode("shift_jis"))
    assert decode_upload("a.json", b'{"a":1}') == ('{"a":1}', "json")


def test_prompts_are_filled_with_project_context():
    with session_scope() as s:
        p = _with_sources(s)
        prompts = build_all(p)
        assert [x["kind"] for x in prompts] == list(PROMPT_KINDS)
        ja = build(p, "script_ja")
        assert p.title in ja and "[S1]" in ja and "## claims" in ja and "分" in ja
        assert "source" in build(p, "source_collection").lower() or "json" in build(
            p, "source_collection"
        )


# --- manual assets ----------------------------------------------------------


def test_manual_asset_upload_and_duplicate_prevention():
    with session_scope() as s:
        data = _png()
        res = upload_asset(s, data, filename="a.png", category="public_domain", actor="op",
                           license_name="Public domain", source_url="https://example.org/a")  # fmt: skip
        assert not res.duplicate and res.asset.publication_allowed
        again = upload_asset(s, data, filename="copy.png", category="public_domain", actor="op",
                             license_name="Public domain")  # fmt: skip
        assert again.duplicate and again.asset.asset_id == res.asset.asset_id
        assert len(s.execute(select(Asset)).scalars().all()) == 1


def test_upload_size_limit():
    with session_scope() as s, pytest.raises(AssetUploadError, match="大きすぎ"):
        upload_asset(s, b"\0" * (MAX_UPLOAD_BYTES + 1), filename="big.png",
                     category="real_photo", actor="op")  # fmt: skip


@pytest.mark.parametrize(
    "data,name",
    [
        (b"not an image at all", "fake.png"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "x.svg"),
        (None, "anim.gif"),
    ],
)
def test_upload_rejects_invalid_types(data, name):
    if data is None:
        data = _png(fmt="GIF")
    with session_scope() as s, pytest.raises(AssetUploadError):
        upload_asset(s, data, filename=name, category="real_photo", actor="op",
                     license_name="CC BY 4.0")  # fmt: skip


def test_asset_license_management():
    with session_scope() as s:
        nc = upload_asset(s, _png(color=(1, 2, 3)), filename="nc.jpg", category="real_photo",
                          actor="op", license_name="CC BY-NC 4.0").asset  # fmt: skip
        assert not nc.publication_allowed
        pd = upload_asset(s, _png(color=(4, 5, 6)), filename="pd.png", category="public_domain",
                          actor="op", license_name="CC BY 4.0").asset  # fmt: skip
        assert not pd.publication_allowed  # labelled PD but licence is not PD/CC0
        ai_unconfirmed = upload_asset(s, _png(color=(7, 8, 9)), filename="ai.png",
                                      category="ai_still", actor="op").asset  # fmt: skip
        assert ai_unconfirmed.ai_generated and not ai_unconfirmed.publication_allowed
        ai_ok = upload_asset(s, _png(color=(9, 9, 9)), filename="ai2.png", category="ai_still",
                             actor="op", ai_tool="SomeImageApp", ai_terms_confirmed=True).asset  # fmt: skip
        assert ai_ok.publication_allowed and ai_ok.label == "AI再現イメージ"
        assert ai_ok.local_path.endswith(".labelled.png")  # label burned into the frame
        own = upload_asset(s, _png(color=(3, 3, 3)), filename="map.png", category="own_map",
                           actor="op").asset  # fmt: skip
        assert own.publication_allowed and own.origin == "original"
        with pytest.raises(AssetUploadError):
            upload_asset(
                s, _png(color=(2, 2, 2)), filename="v.png", category="ai_video", actor="op"
            )


def test_manual_scene_assignment_is_shared_by_languages_and_survives_replanning():
    from app.services.asset_manager import collect_assets
    from app.services.scene_planner import plan_scenes

    with session_scope() as s:
        p = _with_sources(s)
        import_script_ja(s, p, SCRIPT_MD)
        plan = plan_scenes(s, p)
        assert any(sc["visual_type"] == "timeline" for sc in plan["scenes"])
        photo = next(sc["scene_id"] for sc in plan["scenes"] if sc["visual_type"] == "photo")
        asset = upload_asset(s, _png(), filename="p.png", category="public_domain", actor="op",
                             license_name="CC0").asset  # fmt: skip
        assign_to_scene(s, p, photo, asset.asset_id)
        plan_scenes(s, p)  # re-plan keeps the manual choice
        mapping = collect_assets(s, p)
        assert mapping[photo] == {"shared": asset.asset_id}
        tl = next(k for k in mapping if k.endswith("-timeline"))
        assert set(mapping[tl]) == {"ja", "en"}  # own timeline, text per language


# --- voices -----------------------------------------------------------------


def test_voice_settings_and_terms_management():
    with session_scope() as s:
        vs = get_voice(s, "ja")
        assert vs.engine == "voicevox"  # default from voices.yaml
        with pytest.raises(VoiceConfigError):
            set_voice(s, "ja", {"engine": "kokoro", "voice": "af_heart"}, "op")  # English voice
        vs = set_voice(s, "ja", {"engine": "openjtalk", "voice": "nitech_m001", "speed": 9,
                                 "pitch": -20}, "op")  # fmt: skip
        assert vs.speed == 2.0 and vs.pitch == -6.0  # clamped
        st = terms_status(s, "openjtalk", "nitech_m001")
        assert not st["confirmed"] and "CC-BY-3.0" in st["model_license"]
        with pytest.raises(VoiceConfigError, match="商用"):
            confirm_terms(s, "openjtalk", "nitech_m001", "op", commercial_ok=False)
        confirm_terms(s, "openjtalk", "nitech_m001", "op", commercial_ok=True, note="checked")
    with session_scope() as s:
        st = terms_status(s, "openjtalk", "nitech_m001")
        assert st["confirmed"] and st["confirmed_by"] == "op"


def test_unconfirmed_voice_fails_quality_gate_and_credit_in_description():
    from app.services.publisher import build_description
    from app.services.quality_checker import run_quality_check

    with session_scope() as s:
        p = _with_sources(s)
        p.scene_plan = {"narration": {"ja": {"engine": "voicevox", "voice": "voicevox_3"}}}
        report = run_quality_check(s, p)
        voice = next(c for c in report["checks"] if c["id"] == "voice_ja")
        assert voice["status"] == "fail"
        confirm_terms(s, "voicevox", "voicevox_3", "op", commercial_ok=True)
        report = run_quality_check(s, p)
        assert next(c for c in report["checks"] if c["id"] == "voice_ja")["status"] == "pass"
        assert "VOICEVOX:ずんだもん" in build_description(s, p, "ja")


def test_project_count_uses_current_month_only(settings):
    from app.services.pipeline import MonthlyProjectLimitError, create_project, month_key

    settings.max_monthly_projects = 2
    with session_scope() as s:
        old = make_project(s)
        old.month_key = "2020-01"
        cur = make_project(s)
        cur.month_key = month_key()
        topic = make_project(s).topic
        from app.services.pipeline import projects_this_month

        # only rows whose month_key is the current Asia/Tokyo month are counted
        expected = sum(
            1 for x in s.execute(select(Project)).scalars() if x.month_key == month_key()
        )
        assert projects_this_month(s) == expected
        while projects_this_month(s) < 2:
            create_project(s, topic, start=False)
        with pytest.raises(MonthlyProjectLimitError):
            create_project(s, topic, start=False)
