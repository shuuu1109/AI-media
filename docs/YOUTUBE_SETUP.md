# YouTube 設定

公式の YouTube Data API v3 / YouTube Analytics API のみを使用します。非公式API・利用制限の回避は行いません。
API の仕様・クォータ・収益化ポリシーは変わるため、運用開始時に公式ドキュメントを確認してください。

## 1. Google Cloud
1. プロジェクトを作成し、**YouTube Data API v3** と **YouTube Analytics API** を有効化
2. OAuth 同意画面を設定（テストユーザーにチャンネル所有者のアカウントを追加）
3. OAuth クライアントIDを作成（ウェブアプリケーション）。リダイレクトURI: `https://<管理画面のドメイン>/publishing/oauth/callback`

> 未審査の OAuth アプリからアップロードした動画は非公開に制限される場合があります。公式の監査（API Services Audit）の要否を確認してください。

## 2. .env
```
YOUTUBE_CLIENT_ID=...
YOUTUBE_CLIENT_SECRET=...
YOUTUBE_REDIRECT_URI=https://<domain>/publishing/oauth/callback
YOUTUBE_TOKEN_ENCRYPTION_KEY=<python -m app.cli generate-keys の出力>
```

## 3. 認可
**チャンネルごと**に認可します（チャンネルを取り違えないため）。

- 管理画面: `/publishing/oauth/start?channel=archaeology` を開く（`channel` はチャンネルキー）
- ターミナル: `python scripts/authorize_youtube.py --channel archaeology`（URL を開き、リダイレクトURLを貼り付け）

トークンは Fernet で暗号化して `data/secrets/youtube_token_<チャンネルキー>.enc` に保存されます（旧形式の `youtube_token.enc` は予備として読み込み）。認可後、画面に認可したチャンネルIDが表示されます。

## 4. チャンネルの本人確認
`config/channels.yaml` の `youtube_channel_id` に、認可したアカウントのチャンネルID（`UC...`）を設定します。アップロード前に `channels.list(mine=true)` の結果と照合し、一致しなければ中止します。

## 5. 公開の流れ
1. 品質チェック合格 → 「承認」画面で人間が承認（任意で公開予約日時を指定。未指定ならチャンネルの `publish_times` / `publish_weekdays` の次の枠）
   - 承認時に全ファイルの SHA-256 を記録。承認後に動画・字幕・サムネイルが1つでも変わると承認は自動で取り消され、再承認が必要です
2. ワーカーがアップロード:
   - 常に `privacyStatus=private`。予約日時がある場合は `publishAt` を設定（YouTube の仕様上 private が必須）
   - サムネイル・字幕（SRT）を設定
   - 説明文に出典・画像クレジット・分類表示・合成音声/AI再現の開示を自動追記
   - 同じファイル（SHA-256）は二度アップロードしない
   - **再開可能アップロード**: 通信が切れても、保存したセッションURLから送信済みの続きを再開します
   - 公開予約の取り消し: 緊急停止画面から（予約を外して非公開に戻す）
3. 予約なしの場合は非公開のまま。YouTube Studio で最終確認して公開してください（`allow_public_upload: false`）

## 6. 分析
スケジューラが毎日 Analytics API から自チャンネルの日別指標（再生数・総再生時間・平均視聴時間・高評価・コメント・登録者増）を取得します。実測値（デモを除く）はキーワード単位で次回の企画評価に反映されます。

## クォータ
動画アップロードは大きなクォータを消費します。システムは操作ごとの消費単位を記録し、日次上限を超える操作は実行前に止めます（「その他 → API・トークン」に表示）。
`config/settings.yaml` の `publishing.quota` の単位（アップロード1600、字幕400、サムネイル50、更新50、一覧1）と日次上限10,000は**未確認の初期値**（`verified: false`）です。公式ドキュメントと Google Cloud コンソールで確認してから運用してください。
