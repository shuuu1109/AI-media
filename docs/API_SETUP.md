# API 設定

> モデルID・料金・パラメータは変更されます。**必ず実装・運用時点の公式ドキュメントで確認**してください。本システムはモデルIDを推測で固定していません。

## 月額契約と API 利用料金の区別
- ChatGPT / Claude / Gemini の**月額契約（チャット製品）**は API の利用枠を含みません。本システムが API を呼ぶと、契約とは別に **API 利用料金**が発生します。
- API を使わない運用: 契約中のチャット製品で台本を作成し、管理画面の企画詳細「台本JSONを手動インポート」から投入できます。インポートされた台本も同じ事実確認・品質チェックを通過します。

## AI プロバイダー（任意）

| プロバイダー | 環境変数 | 実装 |
|---|---|---|
| Gemini | `GEMINI_API_KEY`, `GEMINI_MODEL` | `generateContent` REST |
| OpenAI | `OPENAI_API_KEY`, `OPENAI_MODEL` | Responses API |
| Anthropic | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Messages API |

手順:
1. 公式ドキュメントでモデルIDと料金を確認
2. `.env` にキーとモデルIDを設定
3. `config/models.yaml` で `providers.<name>.enabled: true`、`tiers` で economy / quality に割り当て
4. `config/pricing.yaml` に確認済み単価を登録（`verified_at` と `source_url` 必須。無い場合は実行拒否）
   ```yaml
   models:
     "gemini:<確認したモデルID>":
       input_per_million_usd: "<公式の値>"
       output_per_million_usd: "<公式の値>"
       verified_at: "2026-12-01"
       source_url: "<公式料金ページ>"
   ```
5. `PAID_API_ENABLED=true`（管理画面からは停止のみ可能。有効化は .env が必要）
6. 各プロバイダーの管理画面で**利用上限（ハードリミット）**も設定

トークン数は API の usage を使って精算します（推論/思考トークンは出力として計上）。予約時はバイト数/2 の保守的な推定＋最大出力トークンで見積もります。

## 無料の研究 API
- **Crossref**: キー不要。`CROSSREF_CONTACT_EMAIL` を設定すると polite pool を利用（連絡先は運営者自身のものを設定）
- **OpenAlex**: キー不要（`OPENALEX_API_KEY` は任意）
- **Wikimedia Commons**: キー不要。ライセンスメタデータ（extmetadata）を取得して判定

`config/sources.yaml` の `min_interval_seconds` でホストごとのリクエスト間隔を制御します。robots.txt・利用規約・レート制限を守り、有料記事やアクセス制限は回避しません。
