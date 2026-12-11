# セットアップ

## 必要なもの
- Python 3.12 以上
- FFmpeg / FFprobe
- 日本語フォント（Noto Sans CJK 推奨。Debian/Ubuntu: `fonts-noto-cjk`）
- （任意）Piper TTS と音声モデル

## ローカル

```bash
./scripts/setup.sh
source .venv/bin/activate
uvicorn app.main:app --host 127.0.0.1 --port 8000
./scripts/run_worker.sh            # 別ターミナル
python -m app.scheduler            # 別ターミナル（または cron で --once）
```

`setup.sh` は `.env` を作成し、`APP_SECRET_KEY` と `YOUTUBE_TOKEN_ENCRYPTION_KEY` を自動生成、DBを初期化し、管理者パスワードのハッシュを設定します。手動の場合:

```bash
python -m app.cli generate-keys
python -m app.cli hash-password
python -m app.cli init-db
```

## Docker

```bash
docker compose up -d --build
```
`web` は `127.0.0.1:8000` のみで待ち受けます。iPhone から使う場合は TLS 付きのリバースプロキシ（Caddy、Cloudflare Tunnel、Tailscale 等）を前段に置き、`.env` で `APP_ENV=production`（Cookie に Secure 属性、HSTS、APIドキュメント無効化）にしてください。

## cron で運用する場合（常駐させない構成）

```cron
*/10 * * * * cd /srv/ai-media && .venv/bin/python -m app.scheduler --once
*/5  * * * * cd /srv/ai-media && flock -n /tmp/ams-worker.lock .venv/bin/python -m app.worker --once
0 4  * * *   cd /srv/ai-media && .venv/bin/python scripts/backup.py
```

## ナレーション（ローカル音声合成・無料）

エンジンの比較・規約・推奨は [TTS.md](TTS.md)。

- **Open JTalk / eSpeak NG**: Docker イメージに同梱（`INSTALL_LOCAL_TTS=true`、既定）。ローカルでは `sudo apt install open-jtalk open-jtalk-mecab-naist-jdic hts-voice-nitech-jp-atr503-m001 espeak-ng`
- **VOICEVOX**: `docker compose --profile voicevox up -d` と `.env` の `VOICEVOX_URL=http://voicevox:50021`（未検証）
- **Kokoro**: `pip install kokoro`（日本語は `misaki[ja]` も）（未検証）

管理画面「その他 → ナレーション」で言語ごとに選び、規約確認を記録してください。

## Piper

1. Piper をインストールし `piper` コマンドにパスを通す
2. 日本語・英語の音声モデル（`.onnx` と `.onnx.json`）をダウンロード
   - **音声モデルごとのライセンスを確認**し、商用利用可能なものを選ぶこと
3. `.env`:
   ```
   PIPER_ENABLED=true
   PIPER_JA_MODEL_PATH=/models/ja.onnx
   PIPER_EN_MODEL_PATH=/models/en.onnx
   ```
Mockモードで音声エンジンが使えない場合は推定時間の無音を使用します（その企画は公開不可）。Mockモード以外で選択したエンジンが使えない場合、ナレーション工程は停止し管理画面に表示されます。

## BGM（任意）
`data/assets/bgm/` に音源と同名の `*.license.txt`（入手元・ライセンス）を置いた場合のみ使用され、ナレーションに合わせて自動で音量を下げます。

## Mockモードから本番へ
1. `MOCK_MODE=false`（`APP_ENV=production` で `MOCK_MODE=true` の場合は起動を拒否します）
   - 制作モードは初期値 FREE_ASSISTED（有料APIなし）。FULL_AUTO を選べるようにするには `.env` の `FULL_AUTO_ALLOWED=true` も必要
2. 台本・事実確認にAIを使う場合は [API_SETUP.md](API_SETUP.md) と [COST_MANAGEMENT.md](COST_MANAGEMENT.md) に従ってモデルと**確認済み単価**を登録し `PAID_API_ENABLED=true`
   - AIを使わず、契約中のチャットサービスで台本を作って管理画面から JSON をインポートする運用も可能です（API料金なし）
3. ナレーションのエンジンを設定し、規約確認を記録
4. [YOUTUBE_SETUP.md](YOUTUBE_SETUP.md) に従って OAuth と `youtube_channel_id` を設定
