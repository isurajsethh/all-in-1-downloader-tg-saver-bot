# All-in-1 Downloader & TG Saver Bot

Python (Telethon + `yt-dlp` + `aiohttp`) unified bot for Render Web Service deployment with UptimeRobot `/health` keep-alive.

## Features
- Owner Lock by default (`OWNER_ID`), `/public` & `/lock` toggle (owner-only admin commands even in public mode)
- Exact `/start` banner + reply keyboard buttons
- All-in-1 API endpoints (`aiov6`..`aiov3`, `igv2`, `igstory`, `facebookv2`, `facebook`, `gdrive`, `github`, `ytdlv9`..`ytdlv1`, `ytmp3`)
- YouTube link check -> **3x3 Quality Grid (9 options)** -> live status delete/replace -> `Done ✅`
- Instagram Reels/Posts/Stories via API + `yt-dlp` fallback
- `/mp3` for any supported link
- Telethon `/login` & `/logout` for public/private Telegram channels & groups (Option B progress bar status)
- `/set` & `/setchannel`, `/upload`, `/reset`
- `/batch` with **Direct Channel / Group Link** and **Any Link** buttons (Option 1 counter + progress bar, 1-by-1 download -> upload -> immediate delete)
- `/log` & `/livelog` (copy-on-tap monospace block)
- 0% storage cleanup after every item/task + clean state refresh

## Render Setup
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `python bot.py`
- **Health Check Path:** `/health`
