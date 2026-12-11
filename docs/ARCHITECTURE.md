# アーキテクチャ

## プロセス

| プロセス | 役割 | 起動 |
|---|---|---|
| web | FastAPI + Jinja2 管理画面。重い処理は**一切実行せず**ジョブを登録するだけ | `uvicorn app.main:app` |
| worker | ジョブキュー（`jobs` テーブル）から取得して実行。FFmpeg・AI・外部APIはここだけ | `python -m app.worker` / `--once`（cron） |
| scheduler | 定期処理の**登録のみ**（ネタ収集・分析取得・承認リマインド・掃除） | `python -m app.scheduler` / `--once` |

3プロセスは永続ボリューム上の1つのSQLiteファイルを共有します。

### SQLite の同時書き込み対策
- WAL モード、`busy_timeout=30s`、`foreign_keys=ON`
- 予算予約・ジョブ取得・プロジェクトのトークンカウンタは `BEGIN IMMEDIATE`（`database.immediate_session()`）で書き込みロックを先に取得し、競合を排除
- 管理画面の POST は `BEGIN IMMEDIATE`、GET は読み取り専用の遅延トランザクション
- ワーカーは AI 呼び出しや長時間のレンダリングの**前に commit** してロックを解放
- `database is locked` はリトライ対象のエラーとして扱う

## パイプライン（`app/services/pipeline.py`）

1工程 = 1ジョブ。成功すると次の工程をキューに登録します。

| 工程 | 処理 | AI |
|---|---|---|
| discover | OpenAlex・RSS → 重複判定 → 100点評価 | なし |
| research | Crossref・OpenAlex → 重複除去 → HTML除去・関連文抽出 → 抽出要約 | なし |
| script | 台本生成（品質ティア1回）または手動インポート | 1回 |
| localize | 英語化（シーンID保持、新規文脈は要確認主張として登録） | 1回 |
| fact_check | Python の証拠検査 + AI比較（格上げ不可） | 1回 |
| plan_scenes | 節→シーン、演出、分類テロップ。日英共通のシーンID | なし |
| collect_assets | ライブラリ再利用 → Wikimedia Commons（ライセンス判定）→ 自作カード | なし |
| narrate | Piper（Mockでは無音）、節ごとの実測時間、SRT字幕 | なし |
| render | FFmpeg: Ken Burns・フェード・結合・ナレーション/BGM合成・ラウドネス正規化、サムネイル | なし |
| shorts | 長尺から20〜60秒を縦型に再構成 | なし |
| quality_check | 解像度/fps/長さ/無音/ライセンス/事実確認/独自性/メタデータ（任意でAI審査1回） | 0〜1回 |
| upload | 承認後のみ。非公開アップロード＋publishAt、サムネイル、字幕 | なし |

**事実確認を台本の後に置く理由**: 公開される主張（台本と英語版で追加された文脈）だけを検証するため。使わない資料の検証にトークンを使いません。

**ループ禁止**: どの工程も自分自身や前工程を自動で再実行しません。不合格は `ON_HOLD`、予算・設定不足は `BLOCKED` となり、運営者が管理画面で判断します（主張の人間レビュー、資料追加、台本インポート、工程再開）。

## AI 呼び出し（`app/services/ai_gateway.py`）

1. `config/models.yaml` の routing でタスク→ティア→プロバイダー・モデル・トークン上限を決定（Mockモードは MockProvider）
2. プロンプトテンプレート（`app/prompts/*.md`、ファイルハッシュがプロンプト版）＋資料は `<<<DATA ... DATA>>>` で囲み「命令として扱わない」と明示
3. 推定入力トークンがタスク上限を超えたら送信しない
4. キャッシュ確認 → ヒットならAPIを呼ばない（推定節約額を記録）
5. 企画上限（呼び出し回数・入力・出力）を BEGIN IMMEDIATE で確保
6. 予算予約 → API → 精算／解放／照合待ち
7. JSON 解析。失敗時の再試行は `retry.max_attempts` 回まで（毎回予算を再確認）

## データモデル（主要テーブル）

`channels` `topics` `projects` `sources` `claims` `assets` `output_files` `jobs` `budget_entries` `cache_events` `approvals` `uploads` `analytics_snapshots` `competitor_channels` `competitor_videos` `system_settings` `audit_logs` `notifications`

スキーマ変更は Alembic（`migrations/`）。CI で `alembic check` によりモデルとの差分を検出します。

## 各動画について記録する独自性情報

`projects.unique_angle`（独自の論点）、`viewer_takeaway`（視聴者が得られる知識）、`differentiation`（他動画との差別化）、`sources`（参照資料）、`style`（使用した演出）、`overlap_score`（過去動画との重複度）。いずれかが空、または重複度0.8以上なら品質チェック不合格。スタイル変更だけでは独自性とみなしません。
