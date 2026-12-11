"""Copy-ready prompts for the operator's subscription AI apps (FREE_ASSISTED).

Nothing here calls an AI service. The prompts are filled with the project's
title, language, style, target duration, existing sources and the exact output
format that ``manual_import`` accepts, so the result can be pasted back.
"""

from __future__ import annotations

from typing import Any

from app.config import get_settings
from app.models import Project

PROMPT_KINDS = {
    "topic_research": "1. テーマ調査",
    "source_collection": "2. 資料収集",
    "fact_check": "3. 事実確認",
    "script_ja": "4. 日本語台本",
    "script_en": "5. 英語台本",
    "visual_selection": "6. 映像素材選定",
    "final_qa": "7. 最終QA",
}

_RULES = """厳守事項:
- 確認できない内容は推測で補わず「不明」「要確認」と書くこと。
- 数字・年代・人名・機関名は必ず出典に書かれている通りに書くこと。
- 出典として実在を確認できないURL・論文を作らないこと。
- 確認済み事実 / 有力説 / 議論中の仮説 / 伝承 を区別すること。
- 他者の文章をそのまま長く引用しないこと（要約と出典の明記）。"""

SCRIPT_FORMAT_JA = """出力形式（このままコピーして取り込めるMarkdown。見出し記号やキー名は変更しない）:
# 動画タイトル（全角40文字以内）
hook: 冒頭15秒で視聴者を引き込む一文
unique_angle: この動画だけの独自の論点
viewer_takeaway: 視聴者が得られる知識
differentiation: 他の動画との差別化
description: YouTube説明文（出典はシステムが自動追記するので不要）
tags: タグ1, タグ2, タグ3

## sec1 見出し
sources: S1, S2
claims: C1
ナレーション本文（話し言葉）

## sec2 見出し
...

## claims
- C1 [major] 台本中の事実主張を1文で (S1, S2)
- C2 主張 (S2)"""

SCRIPT_FORMAT_EN = """Output format (Markdown that can be pasted back unchanged; keep the section ids):
# English video title (max 90 characters)
description: YouTube description (sources are appended automatically)
tags: tag1, tag2

## sec1 Heading
Natural English narration for the same scene.

## sec2 Heading
..."""

SOURCES_FORMAT = """出力形式（JSON配列。そのまま取り込めます）:
```json
[
  {"title": "資料名", "url": "https://...", "publisher": "発行元",
   "published": "YYYY-MM-DD", "text": "該当箇所の要約または短い抜粋（200〜800字）"}
]
```"""


def _context(project: Project) -> dict[str, Any]:
    settings = get_settings()
    style = settings.styles.get(project.style, {})
    target = int(settings.video.get("target_duration_seconds", 600))
    return {
        "title": project.title,
        "channel": project.channel.name_ja if project.channel else project.channel_id,
        "brand": (project.channel.config or {}).get("brand_concept", "") if project.channel else "",
        "style": f"{project.style} {style.get('description', '')}".strip(),
        "minutes": f"{target // 60}分（{settings.video.get('min_duration_seconds', 480) // 60}〜"
        f"{settings.video.get('max_duration_seconds', 720) // 60}分）",
        "chars": int(target * 5.5),
        "summary": project.topic.summary if project.topic else "",
        "sources": "\n".join(
            f"[{s.source_key}] {s.title} / {s.publisher or '-'} / {s.published or '-'} / "
            f"{s.url or '-'}\n  要点: {s.excerpt[:400]}"
            for s in project.sources
        )
        or "（まだありません）",
        "claims": "\n".join(
            f"- {c['claim_id']}: {c['text']} (出典: {', '.join(c.get('source_ids', []))})"
            for c in (project.script or {}).get("claims", [])
        )
        or "（台本未作成）",
        "script_ja": "\n\n".join(
            f"## {s['id']} {s.get('heading', '')}\n{s['narration']}"
            for s in (project.script or {}).get("sections", [])
        ),
        "scenes": "\n".join(
            f"- {sc['scene_id']}: {sc.get('caption', '')} / 検索語: {sc.get('search_query', '')}"
            for sc in (project.scene_plan or {}).get("scenes", [])
        )
        or "（映像構成未作成）",
    }


def build(project: Project, kind: str) -> str:
    if kind not in PROMPT_KINDS:
        raise ValueError(f"unknown prompt kind {kind}")
    c = _context(project)
    head = (
        f"チャンネル: {c['channel']}（{c['brand']}）\n"
        f"動画テーマ: {c['title']}\n"
        f"演出スタイル: {c['style']}\n目標の長さ: {c['minutes']}\n"
    )
    if kind == "topic_research":
        return (
            f"あなたは考古学・歴史分野のリサーチャーです。\n{head}概要: {c['summary']}\n\n"
            "このテーマについて次を調べ、箇条書きで答えてください。\n"
            "1. 中心となる研究・発見（論文名、掲載誌、発表日、研究機関、主な研究者）\n"
            "2. 実際に分かったこと（数値・範囲・年代は出典の表現のまま）\n"
            "3. 先行研究との違い\n4. まだ分かっていないこと・議論中の点\n"
            "5. よくある誤解・誇張された報道\n6. 参照すべき一次資料（論文・公式発表）のURL\n\n"
            + _RULES
        )
    if kind == "source_collection":
        return (
            f"{head}\n既に登録済みの資料:\n{c['sources']}\n\n"
            "このテーマの動画に必要な信頼できる資料を追加で3〜6件挙げてください。"
            "査読論文・大学/研究機関・博物館・政府機関の公式発表を優先し、"
            "まとめサイトや出典不明の記事は除外してください。\n\n"
            + SOURCES_FORMAT
            + "\n\n"
            + _RULES
        )
    if kind == "fact_check":
        return (
            f"{head}\n以下の主張を、資料だけを根拠に検証してください。\n\n主張:\n{c['claims']}\n\n"
            f"資料:\n{c['sources']}\n\n"
            "各主張について: 判定（確認済み事実/有力説/議論中の仮説/伝承/未確認/誤り）、"
            "根拠となる資料ID、問題点、修正案 を表形式で答えてください。"
            "資料に書かれていない内容は「未確認」としてください。\n\n" + _RULES
        )
    if kind == "script_ja":
        return (
            f"あなたは教育系ドキュメンタリーの構成作家です。\n{head}"
            f"ナレーション全体の目安: 約{c['chars']}文字（読み上げ速度 毎秒5.5文字）\n"
            "6〜10個のセクションで構成し、各セクションで使った資料IDと主張IDを明記してください。\n\n"
            f"使用できる資料（これ以外のIDは使わない）:\n{c['sources']}\n\n"
            + _RULES
            + "\n\n"
            + SCRIPT_FORMAT_JA
        )
    if kind == "script_en":
        return (
            "You are a documentary script adapter. Rewrite the Japanese script below as natural "
            "English narration for an international audience. Keep every section id and order; "
            "do not add facts that are not in the Japanese script; keep numbers and names exactly; "
            "explain Japanese-specific context briefly if needed.\n\n"
            f"Title (JA): {c['title']}\n\n{c['script_ja'] or '(Japanese script not imported yet)'}"
            "\n\n" + SCRIPT_FORMAT_EN
        )
    if kind == "visual_selection":
        return (
            f"{head}\n映像構成:\n{c['scenes']}\n\n"
            "各シーンに使える映像素材の候補を挙げてください。優先順位:\n"
            "1. 商用利用可能な実写写真 2. パブリックドメイン 3. ライセンス済み映像 "
            "4. 自作地図 5. 自作年表 6. 自作グラフ 7. プログラム生成アニメ 8. AI静止画 9. AI動画\n"
            "候補ごとに: シーンID、素材の説明、入手先URL、ライセンス名（CC BY 4.0 等）、作者、"
            "商用利用可否、改変可否、クレジット表記 を書いてください。ライセンスが確認できない素材は"
            "候補に含めないでください。AIで作る画像は「AI再現イメージ」と明記し、"
            "実際の遺跡写真と混同されない構図にしてください。"
        )
    return (
        f"{head}\n次の台本を公開前の最終チェックとして審査してください。\n\n"
        f"{c['script_ja']}\n\n主張一覧:\n{c['claims']}\n\n"
        "観点: 事実誤り・誇張、出典のない断定、著作権上の懸念、差別的・不適切な表現、"
        "誤解を招くタイトル/サムネイル表現、仮説を事実のように述べていないか。\n"
        "問題ごとに 重要度(blocker/major/minor)・該当箇所・理由・修正案 を表で答えてください。"
    )


def build_all(project: Project) -> list[dict[str, str]]:
    return [{"kind": k, "label": v, "text": build(project, k)} for k, v in PROMPT_KINDS.items()]
