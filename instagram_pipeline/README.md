# Instagram Reel -> Inhouse Frame Pipeline

Receives Instagram Messaging webhooks, downloads shared reels with `yt-dlp`,
then sends them through `Inhouse_Video_Generator` (port 8000) for keyframe
extraction and Groq vision analysis.

## Run

```powershell
cd "C:\Users\Shashank Singh\Desktop\instagram_webhook"
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8010
```

Health: `http://127.0.0.1:8010/health`

## Local test (no Meta app needed)

```powershell
# 1. Dry-run mode in .env to avoid downloads
$env:DRY_RUN="1"   # or set DRY_RUN=1 in .env

# 2. Webhook verification handshake
curl "http://127.0.0.1:8010/webhook/instagram?hub.mode=subscribe&hub.verify_token=<token>&hub.challenge=12345"

# 3. Simulated reel message
curl -X POST http://127.0.0.1:8010/webhook/instagram ^
  -H "Content-Type: application/json" ^
  -d "{\"object\":\"instagram\",\"entry\":[{\"messaging\":[{\"sender\":{\"id\":\"123\"},\"message\":{\"mid\":\"m1\",\"attachments\":[{\"type\":\"ig_reel\",\"payload\":{\"url\":\"https://www.instagram.com/reel/ABC123/\"}}]}}]}]}"

# 4. Inspect
curl http://127.0.0.1:8010/reels
```

## Meta setup (Instagram API with Instagram Login)

1. Account must be **Creator/Business**.
2. developers.facebook.com -> Create App (Business) -> add **Instagram**
   -> **API setup with Instagram login**.
3. Permissions: `instagram_business_basic`, `instagram_business_manage_messages`.
4. Add your IG account as an **Instagram Tester** and accept the invite in
   Instagram -> Settings -> Apps and websites -> Tester invites.
5. Expose port 8010 publicly (Cloudflare quick tunnel):
   ```powershell
   .\tools\cloudflared.exe tunnel --url http://127.0.0.1:8010
   ```
6. Meta app -> Webhooks -> Instagram:
   - Callback URL: `https://<tunnel>.trycloudflare.com/webhook/instagram`
   - Verify token: the `IG_VERIFY_TOKEN` from `.env`
   - Subscribe to the `messages` field.
7. Send a reel from another account to the Creator account; watch `GET /reels`.

## Notes

- Webhook is reply-only (the sender must message you first), which matches this use case.
- Instagram downloads often need a logged-in session. Set
  `YTDLP_COOKIES_FROM_BROWSER=chrome` or point `IG_COOKIES_FILE` at a
  Netscape-format `cookies.txt` export.
- The quick-tunnel URL changes every run. For a stable URL use a named tunnel.
- Frames are written by Inhouse into `Inhouse_Video_Generator/static/keyframes/`.

## Running alongside the analyser (Windows)

This folder is the Instagram DM pipeline (port 8010). It hands every reel to the
analyser and web app in the repository root (port 8000), which shows the results.

1. Copy `.env.example` to `.env` and fill in your own Meta app values. Never commit `.env`.
2. Download `cloudflared.exe` from Cloudflare and put it in `tools/` (not included here).
3. Start the analyser (`run_server.py` in the root), then this pipeline (`run_server.py` here).
4. The watchdog (`delivery.py`) starts the Cloudflare tunnel if it is not running and keeps
   Meta's webhook pointed at its current address. Problems show in the web app at
   http://127.0.0.1:8000/ as a red "DM delivery" box.

Runtime data stays local and is ignored by git: `data/` (reel database), `downloads/`
(the downloaded reels), `logs/`, `tools/`.
