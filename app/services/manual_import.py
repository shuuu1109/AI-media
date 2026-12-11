"""Import results produced with the operator's subscription AI apps.

Accepted inputs: pasted plain text / Markdown / JSON, or an uploaded .txt/.md/.json
file. Imported content goes through exactly the same validation, fact check,
licence and quality gates as API-generated content; importing never marks
anything as verified.

Markdown script format (also accepted as plain text)::

    # タイトル
    hook: 冒頭の一文
    unique_angle: 独自の論点
    viewer_takeaway: 視聴者が得られる知識
    differentiation: 他動画との差別化
    description: 動画説明文
    tags: タグ1, タグ2
    timeline: 250年: 古典期の始まり; 900年: 低地南部の衰退

    ## sec1 見出し
    sources: S1, S2
    claims: C1
    ナレーション本文...

    ## claims
    - C1 [major] 主張の本文 (S1, S2)
    - C2 主張の本文 (S2)
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.models import Project, Source
from app.services.localization import LocalizationError, validate_localization
from app.services.research import add_manual_source
from app.services.script_generator import ScriptValidationError, apply_script, validate_script

MAX_IMPORT_BYTES = 300_000
ALLOWED_EXTENSIONS = {".txt", ".md", ".markdown", ".json"}
FORMATS = ("auto", "json", "markdown", "text")


class ImportFormatError(ValueError):
    pass


_META_KEYS = {
    "hook",
    "unique_angle",
    "viewer_takeaway",
    "differentiation",
    "description",
    "tags",
    "title",
    "url",
    "publisher",
    "published",
    "timeline",
}
_META_RE = re.compile(r"^([a-z_]+)\s*[:：]\s*(.*)$")
_CLAIM_RE = re.compile(
    r"^[-*]\s*(?P<id>[A-Z]{1,3}\d+)\s*(?:\[(?P<imp>major|normal)\])?\s*(?P<text>.+?)"
    r"\s*(?:[(（](?P<src>[^)）]*)[)）])?\s*$"
)


def decode_upload(filename: str, data: bytes) -> tuple[str, str]:
    """Validate an uploaded text file; return (text, format)."""
    if len(data) > MAX_IMPORT_BYTES:
        raise ImportFormatError(f"ファイルが大きすぎます（上限 {MAX_IMPORT_BYTES // 1000}KB）")
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise ImportFormatError(f"対応していないファイル形式です: {ext or '拡張子なし'}")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportFormatError("UTF-8 のテキストファイルを指定してください") from exc
    fmt = "json" if ext == ".json" else "markdown"
    return text, fmt


def check_size(text: str) -> None:
    if not text.strip():
        raise ImportFormatError("内容が空です")
    if len(text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise ImportFormatError(f"内容が大きすぎます（上限 {MAX_IMPORT_BYTES // 1000}KB）")


def _strip_fence(text: str) -> str:
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    return m.group(1) if m else text


def detect_format(text: str) -> str:
    body = _strip_fence(text).strip()
    if body.startswith("{") or body.startswith("["):
        return "json"
    return "markdown"


def parse_json(text: str) -> Any:
    try:
        return json.loads(_strip_fence(text).strip())
    except json.JSONDecodeError as exc:
        raise ImportFormatError(
            f"JSONの形式が正しくありません（{exc.lineno}行目: {exc.msg}）"
        ) from exc


def _split_list(value: str) -> list[str]:
    return [v.strip() for v in re.split(r"[,、，\s]+", value) if v.strip()]


def parse_markdown_script(text: str) -> dict[str, Any]:
    data: dict[str, Any] = {"sections": [], "claims": [], "metadata": {}}
    section: dict[str, Any] | None = None
    in_claims = False
    body: list[str] = []

    def flush() -> None:
        if section is not None:
            section["narration"] = "\n".join(body).strip()
            data["sections"].append(section)

    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("# ") and not data.get("title"):
            data["title"] = line[2:].strip()
            continue
        if line.startswith("## "):
            flush()
            body = []
            head = line[3:].strip()
            if head.lower() in {"claims", "主張", "主張一覧"}:
                section, in_claims = None, True
                continue
            in_claims = False
            parts = head.split(None, 1)
            sid = parts[0] if re.fullmatch(r"[A-Za-z]+\d+", parts[0]) else ""
            heading = parts[1] if sid and len(parts) > 1 else ("" if sid else head)
            section = {
                "id": sid or f"sec{len(data['sections']) + 1}",
                "heading": heading,
                "source_ids": [],
                "claim_ids": [],
            }
            continue
        if in_claims:
            m = _CLAIM_RE.match(line)
            if m:
                data["claims"].append(
                    {
                        "claim_id": m.group("id"),
                        "text": m.group("text").strip(),
                        "importance": m.group("imp") or "normal",
                        "source_ids": _split_list(m.group("src") or ""),
                    }
                )
            continue
        m = _META_RE.match(line)
        if m and section is not None and m.group(1) in {"sources", "claims", "visual"}:
            key = {"sources": "source_ids", "claims": "claim_ids", "visual": "visual_suggestions"}
            section[key[m.group(1)]] = _split_list(m.group(2))
            continue
        if m and section is None and m.group(1) in _META_KEYS:
            key, value = m.group(1), m.group(2).strip()
            if key == "timeline":
                data["timeline"] = [
                    {"year": y.strip(), "label": lbl.strip()}
                    for y, _, lbl in (
                        item.partition(":") if ":" in item else item.partition("：")
                        for item in re.split(r"[;；]", value)
                    )
                    if lbl.strip()
                ]
            elif key in {"description", "tags"}:
                data["metadata"][key] = _split_list(value) if key == "tags" else value
            else:
                data[key] = value
            continue
        if section is not None:
            body.append(raw.rstrip())
    flush()
    return data


def parse_script(text: str, fmt: str = "auto") -> dict[str, Any]:
    check_size(text)
    fmt = detect_format(text) if fmt == "auto" else fmt
    if fmt == "json":
        data = parse_json(text)
        if not isinstance(data, dict):
            raise ImportFormatError("台本JSONはオブジェクト形式 {...} で指定してください")
        return data
    if fmt not in {"markdown", "text"}:
        raise ImportFormatError(f"未対応の形式: {fmt}")
    return parse_markdown_script(text)


def import_script_ja(session: Session, project: Project, text: str, fmt: str = "auto") -> dict:
    data = parse_script(text, fmt)
    try:
        script = validate_script(data, {s.source_key for s in project.sources})
    except ScriptValidationError as exc:
        raise ImportFormatError(f"台本の内容に問題があります: {exc}") from exc
    script["imported"] = True
    apply_script(session, project, script, mock=False)
    # A new Japanese script invalidates any English adaptation of the old one.
    project.script_en = {}
    return script


def import_script_en(session: Session, project: Project, text: str, fmt: str = "auto") -> dict:
    if not (project.script or {}).get("sections"):
        raise ImportFormatError("先に日本語台本を取り込んでください")
    data = parse_script(text, fmt)
    try:
        en = validate_localization(data, project.script or {})
    except LocalizationError as exc:
        raise ImportFormatError(
            f"英語台本の内容に問題があります: {exc}（シーンIDは日本語版と同じにしてください）"
        ) from exc
    en["imported"] = True
    project.script_en = en
    meta = dict(project.video_metadata or {})
    md = data.get("metadata") or {}
    meta["en"] = {
        "title": str(en.get("title", ""))[:100],
        "description": str(en.get("description") or md.get("description", "")),
        "tags": list(en.get("tags") or md.get("tags") or [])[:15],
    }
    project.video_metadata = meta
    return en


def _markdown_sources(text: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## ") or line.startswith("# "):
            if cur:
                items.append(cur)
            cur = {"title": line.lstrip("#").strip(), "text": ""}
            continue
        if cur is None:
            continue
        m = _META_RE.match(line)
        if m and m.group(1) in {"url", "publisher", "published"}:
            cur[m.group(1)] = m.group(2).strip()
        else:
            cur["text"] += raw + "\n"
    if cur:
        items.append(cur)
    return items


def import_sources(
    session: Session, project: Project, text: str, fmt: str = "auto"
) -> list[Source]:
    check_size(text)
    fmt = detect_format(text) if fmt == "auto" else fmt
    if fmt == "json":
        data = parse_json(text)
        items = data.get("sources") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ImportFormatError('資料JSONは配列、または {"sources": [...]} で指定してください')
    else:
        items = _markdown_sources(text)
    added: list[Source] = []
    for i, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ImportFormatError(f"資料{i}の形式が正しくありません")
        title = str(item.get("title", "")).strip()
        body = str(item.get("text") or item.get("excerpt") or "").strip()
        url = str(item.get("url") or "").strip() or None
        if not title or len(body) < 20:
            raise ImportFormatError(f"資料{i}: タイトルと本文の抜粋（20文字以上）が必要です")
        if url and not re.match(r"^https?://", url):
            raise ImportFormatError(f"資料{i}: URLは http(s):// で始めてください")
    for item in items:
        added.append(
            add_manual_source(
                session,
                project,
                title=str(item["title"]).strip(),
                url=(str(item.get("url") or "").strip() or None),
                text=str(item.get("text") or item.get("excerpt")),
                publisher=item.get("publisher"),
                published=str(item["published"]) if item.get("published") else None,
            )
        )
    return added
