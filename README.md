# AI MEDIA STUDIO

低コストで運営できる、YouTube向けAIメディア自動制作システムです。
ネタ収集から調査・事実確認・台本・英語化・映像構成・素材収集・ナレーション・字幕・動画編集・サムネイル・Shorts・品質チェック・**人間による承認**・YouTubeアップロード／公開予約・分析までを、1つのジョブキューで順に処理します。

> ブランドコンセプト（CHANNEL-01）: **ロマンを壊さないが、嘘はつかない。**

## 特長

| 方針 | 実装 |
|---|---|
| ランニングコスト最小 | SQLite + 単一ワーカー。Redis/Celery/Kubernetes 不要。AIを使わない工程はPython/FFmpegで処理 |
| トークン最小 | 資料は抽出要約に圧縮して送信。AIキャッシュ（モデル・バージョン・プロンプト版・入力SHA-256・言語・設定・出力形式）。企画あたり最大10回・入力10万・出力2万トークン |
| 予算ガード | 有料APIは必ず `BudgetService` 経由。`BEGIN IMMEDIATE` で予約→実行→精算。タイムアウト時は `reconciliation_required` として予約を保持。未確認単価は実行拒否 |
| 誤情報を出さない | 主張ごとに6分類。数値・年代が出典に無ければ「未検証」。AIは分類を**格上げできない**。未検証・誤情報が残る企画は公開保留 |
| 著作権 | ライセンス不明・NC・ND素材は使用不可。SAは人間確認。CC BY はクレジットを説明文へ自動追記 |
| 公開の安全装置 | Mockデータ・品質不合格・CHANNEL-04 は承認／アップロード不可。チャンネルID照合、同一ファイルの二重投稿防止、緊急停止 |
| iPhone 管理画面 | ダッシュボード、企画、制作進捗、承認、予算、分析、設定。CSRF・署名付きセッション・CSP |

## クイックスタート（Mockモード：APIキー不要）

```bash
git clone <this repo> && cd AI-media
./scripts/setup.sh                       # venv, 依存関係, .env, DB, 管理者パスワード
source .venv/bin/activate
uvicorn app.main:app --port 8000         # 管理画面 http://localhost:8000
./scripts/run_worker.sh                  # 別ターミナルでワーカー
python scripts/seed_demo.py              # デモ企画を投入（Mockデータ・公開不可）
```

Docker の場合:

```bash
cp .env.example .env
python -m app.cli generate-keys          # APP_SECRET_KEY 等を .env に設定
python -m app.cli hash-password          # ADMIN_PASSWORD_HASH を .env に設定
docker compose up -d --build             # web + worker + scheduler
```

## 構成

```
iPhone ─▶ FastAPI(管理画面) ─▶ SQLite(WAL, 永続ボリューム)
                                  ▲
Scheduler ─▶ ジョブ登録 ──▶ Worker ─▶ research → script → localize → fact_check
                                      → plan_scenes → collect_assets → narrate
                                      → render → shorts → quality_check
                                      → (人間の承認) → upload → analytics
Budget Manager / Emergency Stop は全ての有料処理・ジョブ取得の前に確認
```

詳細は [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## ドキュメント

- [SETUP.md](docs/SETUP.md) — インストール、Piper音声、運用環境
- [API_SETUP.md](docs/API_SETUP.md) — Gemini / OpenAI / Anthropic / Crossref / OpenAlex の設定
- [COST_MANAGEMENT.md](docs/COST_MANAGEMENT.md) — 予算・トークン・キャッシュ
- [CONTENT_POLICY.md](docs/CONTENT_POLICY.md) — 事実確認・著作権・チャンネル別ルール
- [YOUTUBE_SETUP.md](docs/YOUTUBE_SETUP.md) — OAuth・アップロード・公開予約
- [OPERATIONS.md](docs/OPERATIONS.md) — 日常運用・緊急停止・スケジューラー・バックアップ
- [ASSISTED_WORKFLOW.md](docs/ASSISTED_WORKFLOW.md) — 無料・半自動モード（サブスクAIの貼り付け）の iPhone 操作手順
- [TTS.md](docs/TTS.md) — ナレーションエンジンの比較・規約・推奨
- [CLOUD_HOSTING.md](docs/CLOUD_HOSTING.md) — 運用サーバーの比較（料金は未確認）
- [AUDIT.md](docs/AUDIT.md) — 機能ごとの実装・検証状況
- [projects/ARCH-001.md](docs/projects/ARCH-001.md) — 最初の実企画の検証項目と必要な設定

## 機能の状態

| 機能 | 状態 |
|---|---|
| ネタ収集・企画評価・重複判定・資料収集・事実確認・台本（AI/手動インポート）・英語化・映像構成・素材収集・ナレーション・字幕・動画編集・サムネイル・Shorts・品質チェック・承認・YouTube投稿/予約・分析・競合調査 | 利用可能 |
| 制作モード（FREE_ASSISTED 既定 / LOW_COST_AUTO / FULL_AUTO は .env で許可した場合のみ） | 利用可能 |
| サブスクAI用プロンプト7種・テキスト/Markdown/JSON/ファイル取り込み | 利用可能（非公式API・ブラウザ自動操作は不使用） |
| ナレーション: Open JTalk・eSpeak NG | 実音声で動作確認済み |
| ナレーション: VOICEVOX・Kokoro・Piper | 実装済み・**未検証** |
| 場面切り替え（クロスフェード）・字幕焼き込み（任意）・無音/黒画面/音声と映像の長さ/字幕の検査 | 利用可能 |
| 素材の手動アップロード・場面割り当て・重複検出・AI画像の表示 | 利用可能 |
| 再開可能アップロード・チャンネル別認証・クォータ管理・公開予約の取り消し | 実装済み・テストはモックのみ（実アカウント未接続） |
| AI画像生成 | 無効（設定で有効化。予算経由・解像度別単価が必要） |
| AI動画生成 | 未対応 |
| 承認なしの自動公開 | 無効（初期版は承認必須） |
| CHANNEL-02 企業史 / CHANNEL-03 日本神話 | 実装済み・初期無効（管理画面で有効化） |
| CHANNEL-04 歴史ミステリーの公開 | 未対応（独立審査ルール未実装のため公開不可） |

## 開発

```bash
pip install -r requirements.txt pytest ruff
ruff check . && ruff format --check .
pytest -q            # FFmpeg があれば動画レンダリングを含む全工程をMockで検証
alembic upgrade head && alembic check
```

## 注意

- APIのモデルID・料金・YouTubeの仕様と収益化ポリシーは変わります。**実装時点の公式資料で確認**してから `.env` / `config/pricing.yaml` を設定してください。本リポジトリには推測のモデルIDや未確認の単価は含まれていません。
- ローカルの予算管理は外部請求額を完全には保証しません。各プロバイダーの利用上限設定も併用してください。

ライセンス: MIT
