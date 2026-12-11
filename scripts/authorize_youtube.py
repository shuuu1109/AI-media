"""Authorize YouTube (OAuth 2.0) from a terminal.

1. Create an OAuth client in Google Cloud Console (see docs/YOUTUBE_SETUP.md)
2. Set YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REDIRECT_URI /
   YOUTUBE_TOKEN_ENCRYPTION_KEY in .env
3. python scripts/authorize_youtube.py --channel archaeology
4. Open the printed URL, approve, then paste the ``code`` parameter from the
   redirect URL back here. The token is stored encrypted in data/secrets/.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.providers.youtube import YouTubeClient  # noqa: E402


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="", help="channel id from channels.yaml")
    args = parser.parse_args()
    client = YouTubeClient(channel_id=args.channel or None)
    state = secrets.token_urlsafe(16)
    print("Open this URL, sign in with the channel owner account and approve:\n")
    print(client.authorization_url(state))
    raw = input("\nPaste the full redirect URL (or just the code): ").strip()
    code = raw
    if raw.startswith("http"):
        query = parse_qs(urlparse(raw).query)
        if query.get("state", [""])[0] != state:
            print("state mismatch - aborting", file=sys.stderr)
            return 1
        code = query.get("code", [""])[0]
    if not code:
        print("no code supplied", file=sys.stderr)
        return 1
    client.exchange_code(code)
    channel = client.my_channel()
    print(f"Authorized channel: {channel['snippet']['title']} ({channel['id']})")
    print("Set this id as youtube_channel_id in config/channels.yaml.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
