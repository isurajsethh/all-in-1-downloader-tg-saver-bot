#!/usr/bin/env python3
import asyncio
import json
import os
import random
import re
import shutil
import sqlite3
import string
import sys
import time
from collections import deque
from datetime import datetime, timezone
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
import yt_dlp
from telethon import Button, TelegramClient, events, functions, types
from telethon.errors import (
    FloodWaitError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    RPCError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession
from telethon.tl.types import (
    DocumentAttributeAudio,
    DocumentAttributeFilename,
    DocumentAttributeVideo,
    MessageMediaDocument,
    MessageMediaPhoto,
)

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

# ───────────────────────── CONFIG ─────────────────────────

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
API_ID_ENV = int(os.getenv("API_ID", "0").strip() or "0")
API_HASH_ENV = os.getenv("API_HASH", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0").strip() or "0")
PORT = int(os.getenv("PORT", "10000").strip() or "10000")

# Public Telegram Desktop pair for bot client & default fallback
PUB_ID = 2040
PUB_HASH = "b18441a1ff607e10a989891a5462e627"

if not BOT_TOKEN:
    print("FATAL: BOT_TOKEN missing in environment variables.", flush=True)
    sys.exit(1)
if not OWNER_ID:
    print("FATAL: OWNER_ID missing in environment variables.", flush=True)
    sys.exit(1)

# ───────────────────────── PATHS & STATE ─────────────────────────

CFG_PATH = "saverbot.json"
DB_PATH = "saverbot.db"
MEDIA_DIR = "media"
TEMP_REELS_DIR = "temp_reels"
TMP_ROOT = "tmp"
USER_SESS = "user_session.session"

for d in (MEDIA_DIR, TEMP_REELS_DIR, TMP_ROOT):
    os.makedirs(d, exist_ok=True)

RUNTIME = {
    "target_channel": "",
    "session": "",
    "owner": OWNER_ID,
    "api_id": API_ID_ENV or PUB_ID,
    "api_hash": API_HASH_ENV or PUB_HASH,
    "public_mode": False,
}

if os.path.exists(CFG_PATH):
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                RUNTIME.update(loaded)
    except Exception:
        pass

if OWNER_ID:
    RUNTIME["owner"] = OWNER_ID
if API_ID_ENV:
    RUNTIME["api_id"] = API_ID_ENV
if API_HASH_ENV:
    RUNTIME["api_hash"] = API_HASH_ENV


def cfg_save():
    try:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(RUNTIME, f, indent=2)
    except Exception as ex:
        push_log("ERROR", f"Config save failed: {ex}")


def owner() -> int:
    return OWNER_ID or int(RUNTIME.get("owner") or 0)


def is_owner(uid: int) -> bool:
    o = owner()
    return bool(o) and int(uid) == o


def is_public() -> bool:
    return bool(RUNTIME.get("public_mode", False))


def allowed(uid: int) -> bool:
    return is_owner(uid) or is_public()


def get_target_channel():
    raw = str(RUNTIME.get("target_channel") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return raw


# ───────────────────────── LOGGING BUFFER ─────────────────────────

RECENT_LOGS = deque(maxlen=150)


def push_log(level: str, msg: str):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    line = f"[{ts}] [{level}] {msg}"
    RECENT_LOGS.append(line)
    print(line, flush=True)


# ───────────────────────── DB (STATS) ─────────────────────────

DB = sqlite3.connect(DB_PATH, check_same_thread=False)
DB.execute(
    """CREATE TABLE IF NOT EXISTS saved (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER, msg_id INTEGER, kind TEXT, caption TEXT,
        one_time INTEGER DEFAULT 0, restricted INTEGER DEFAULT 0,
        saved_at TEXT, UNIQUE(chat_id, msg_id)
    )"""
)
DB.commit()


def record_stat(chat_id, msg_id, kind, caption, one_time=0, restricted=0):
    try:
        DB.execute(
            "INSERT OR IGNORE INTO saved (chat_id,msg_id,kind,caption,one_time,restricted,saved_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                int(chat_id),
                int(msg_id),
                kind,
                caption,
                int(one_time),
                int(restricted),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        DB.commit()
    except sqlite3.Error:
        pass


# ───────────────────────── UI HELPERS ─────────────────────────

SC_MAP = dict(zip("abcdefghijklmnopqrstuvwxyz", "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘqʀꜱᴛᴜᴠᴡxʏᴢ"))
FRAMES = "◐◓◑◒"


def sc(s: str) -> str:
    return "".join(SC_MAP.get(c, c) for c in s)


def bar(pct: int, w: int = 14) -> str:
    f = max(0, min(w, int(w * pct / 100)))
    return "▰" * f + "▱" * (w - f)


def safe_text(text: str, n: int = 900) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:n]


def html_escape(s: str) -> str:
    return (
        str(s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def title_of(ent) -> str:
    return getattr(ent, "title", None) or getattr(ent, "username", None) or str(ent.id)


START_MESSAGE = (
    "╔══════════════════════════════════════╗\n"
    "║   ⚡ ALL-IN-1 DOWNLOADER BOT ⚡      ║\n"
    "╚══════════════════════════════════════╝\n\n"
    "Namaste! Main aapka All-in-1 Media & File Downloader Bot hoon.\n"
    "Koi bhi link bhejein — main check karke download aur send kar dunga.\n\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    "📦 KYA-KYA DOWNLOAD KAR SAKTA HOON\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "🎬 **YouTube**\n"
    "   ▸ Videos, Shorts & Audio/MP3\n"
    "   ▸ Link bhejne par **3×3 Quality Grid (9 options)** aayega\n\n"
    "🎵 **MP3 Mode (`/mp3`)**\n"
    "   ▸ Kisi bhi supported link ka direct MP3 / Audio\n\n"
    "📸 **Instagram**\n"
    "   ▸ Reels, Posts & Stories\n\n"
    "📘 **Facebook**\n"
    "   ▸ Videos & Reels\n\n"
    "📁 **Google Drive**\n"
    "   ▸ Shared / Public Files\n\n"
    "💻 **GitHub**\n"
    "   ▸ Repositories & Specific Branches\n\n"
    "🌐 **Other Links (All-in-One)**\n"
    "   ▸ Baaki supported sites (AIO endpoints)\n"
    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    "👉 **Abhi koi bhi link bhejein!**"
)


def reply_keyboard(uid: int):
    rows = [
        [Button.text("📋 Supported List", resize=True), Button.text("🎵 MP3 Mode", resize=True)],
        [Button.text("🆔 My ID", resize=True), Button.text("❓ Help", resize=True)],
    ]
    if is_owner(uid):
        lock_btn = "🔒 Lock Bot (/lock)" if is_public() else "🌐 Public Bot (/public)"
        rows.append([Button.text(lock_btn, resize=True), Button.text("📜 Live Logs (/livelog)", resize=True)])
        rows.append([Button.text("📢 Upload Mode (/upload)", resize=True), Button.text("📦 Batch (/batch)", resize=True)])
    return rows


CANCEL_ROW = [[Button.inline("✖ Cancel", b"cancel")]]

# ───────────────────────── CLIENTS & RUNTIME MAPS ─────────────────────────

bot = TelegramClient("bot_session", API_ID_ENV or PUB_ID, API_HASH_ENV or PUB_HASH)
user = None

STATE = {}
LAST_URL = {}
YT_SESSIONS = {}
ACTIVE_JOBS = {}


async def need_user() -> bool:
    if user is None or not user.is_connected():
        return False
    try:
        return bool(await user.is_user_authorized())
    except RPCError:
        return False


def make_job_dir():
    jid = f"{int(time.time())}_{''.join(random.choices(string.ascii_lowercase + string.digits, k=6))}"
    jdir = os.path.join(TMP_ROOT, jid)
    os.makedirs(jdir, exist_ok=True)
    ACTIVE_JOBS[jid] = {"cancelled": False}
    return jid, jdir


def cleanup_job(jid: str, jdir: str):
    if jid:
        ACTIVE_JOBS.pop(jid, None)
    for target_dir in (jdir, TEMP_REELS_DIR):
        if target_dir and os.path.exists(target_dir):
            try:
                if target_dir == TEMP_REELS_DIR:
                    for fn in os.listdir(target_dir):
                        fp = os.path.join(target_dir, fn)
                        if os.path.isfile(fp) or os.path.islink(fp):
                            os.remove(fp)
                        elif os.path.isdir(fp):
                            shutil.rmtree(fp, ignore_errors=True)
                else:
                    shutil.rmtree(target_dir, ignore_errors=True)
            except Exception as ex:
                push_log("ERROR", f"Cleanup failed for {target_dir}: {ex}")


def cleanup_file(path: str):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


# ───────────────────────── REGEX & URL HELPERS ─────────────────────────

TG_LINK = re.compile(
    r"(?:https?://)?(?:www\.)?t(?:elegram)?\.me/(?:c/(\d+)|([A-Za-z0-9_+]+))(?:/(\d+))?",
    re.I,
)
WEB_URL = re.compile(r"https?://[^\s]+", re.I)


def extract_web_url(text: str):
    m = WEB_URL.search(text or "")
    if not m:
        return None
    return m.group(0).rstrip(")>.,!?")


def is_tg_url(text: str) -> bool:
    return bool(TG_LINK.search(text or ""))


def is_yt_url(url: str) -> bool:
    return bool(re.search(r"(?:youtube\.com|youtu\.be)", url or "", re.I))


def is_ig_url(url: str) -> bool:
    return bool(re.search(r"(?:instagram\.com|instagr\.am)", url or "", re.I))


# ───────────────────────── TELETHON MEDIA HELPERS ─────────────────────────

def ext_for(msg) -> str:
    if isinstance(msg.media, MessageMediaPhoto):
        return ".jpg"
    if isinstance(msg.media, MessageMediaDocument):
        for a in msg.media.document.attributes:
            if isinstance(a, DocumentAttributeFilename):
                e = os.path.splitext(a.file_name)[1]
                if e:
                    return e.lower()[:8]
        bits = (msg.media.document.mime_type or "").split("/")
        if len(bits) == 2:
            return "." + bits[1].split(";")[0].replace("x-", "")[:8]
    return ".bin"


def kind_of(msg) -> str:
    if isinstance(msg.media, MessageMediaPhoto):
        return "photo"
    for a in (msg.media.document.attributes if msg.media else []):
        if isinstance(a, DocumentAttributeVideo):
            return "video"
        if isinstance(a, DocumentAttributeAudio):
            return "voice" if a.voice else "audio"
    return "file"


def target_media_path(chat_id, msg_id, ext, folder=MEDIA_DIR):
    os.makedirs(folder, exist_ok=True)
    rand = "".join(random.choices(string.ascii_lowercase, k=5))
    return os.path.join(folder, f"{int(time.time())}_{chat_id}_{msg_id}_{rand}{ext}")


async def tg_prog_option_b(status_msg, kind_label: str, source_name: str):
    last = [0.0]

    async def cb(cur, total):
        if not total or not status_msg:
            return
        now = time.time()
        if now - last[0] < 0.9:
            return
        last[0] = now
        pct = cur * 100 // total
        text = (
            f"⬇️ <b>{sc('downloading ' + kind_label)}</b>\n"
            f"<code>{bar(pct)}</code> <b>{pct}%</b>\n"
            f"📁 Source: <b>{html_escape(source_name)}</b>"
        )
        try:
            await status_msg.edit(text, parse_mode="html")
        except RPCError:
            pass

    return cb


async def grab_tg_media(client, msg, status_msg=None, source_name="Channel / Group", folder=MEDIA_DIR):
    if not msg or not msg.media:
        return None
    out_path = target_media_path(msg.chat_id, msg.id, ext_for(msg), folder=folder)
    k_label = kind_of(msg)
    cb = await tg_prog_option_b(status_msg, k_label, source_name) if status_msg else None
    try:
        got = await client.download_media(msg, file=out_path, progress_callback=cb)
    except FloodWaitError as ex:
        await asyncio.sleep(ex.seconds + 2)
        got = await client.download_media(msg, file=out_path)
    except RPCError as ex:
        push_log("ERROR", f"TG download RPCError: {ex}")
        return None

    if not got or not os.path.exists(got):
        return None

    ttl = int(bool(getattr(msg.media, "ttl_seconds", None)))
    prot = int(bool(getattr(getattr(msg, "chat", None), "has_protected_content", False)))
    record_stat(msg.chat_id, msg.id, k_label, safe_text(msg.text), ttl, prot)
    return got


async def resolve_tg_link(arg: str):
    m = TG_LINK.search(arg or "")
    if not m:
        return None, None, "Valid t.me link bhejein."
    internal, username, mid = m.group(1), m.group(2), m.group(3)
    mid = int(mid) if mid else None
    try:
        if internal:
            cid = int(f"-100{internal}")
            try:
                ent = await user.get_entity(cid)
            except (ValueError, RPCError):
                await user.get_dialogs()
                ent = await user.get_entity(cid)
        elif username.startswith("+"):
            inv = await user(functions.messages.CheckChatInviteRequest(username))
            if isinstance(inv, types.ChatInviteAlready):
                ent = inv.chat
            else:
                return None, None, "Pehle logged-in account se is invite link ko join karein."
        else:
            ent = await user.get_entity(username)
    except FloodWaitError as ex:
        await asyncio.sleep(ex.seconds + 2)
        return None, None, "FloodWait aaya hai, thodi der baad retry karein."
    except RPCError as ex:
        return None, None, f"{ex.__class__.__name__} — pehle session account se channel/group join karein."
    except ValueError:
        return None, None, "Channel/Group nahi mila — pehle session account se join karein."
    return ent, mid, ""


# ───────────────────────── ALL ENDPOINTS + YT-DLP ─────────────────────────

ALL_API_ENDPOINTS = [
    "/download/ytdlv9",
    "/download/ytdlv8",
    "/download/ytdlv6",
    "/download/ytdlv4",
    "/download/ytdlv3",
    "/download/ytdlv2",
    "/download/ytdlv1",
    "/download/ytmp3",
    "/download/igv2",
    "/download/igstory",
    "/download/facebookv2",
    "/download/facebook",
    "/download/gdrive",
    "/download/github",
    "/download/aiov6",
    "/download/aiov5",
    "/download/aiov4",
    "/download/aiov3",
]


def get_yt_endpoints():
    return [
        "/download/ytdlv9",
        "/download/ytdlv8",
        "/download/ytdlv6",
        "/download/ytdlv4",
        "/download/ytdlv3",
        "/download/ytdlv2",
        "/download/ytdlv1",
        "/download/ytmp3",
    ]


def get_non_yt_endpoints(url: str, mp3_mode: bool = False):
    low = url.lower()
    if mp3_mode:
        if is_ig_url(low):
            prioritized = [
                ("/download/igv2", {"url": url}),
                ("/download/igstory", {"url": url}),
                ("/download/aiov6", {"url": url}),
                ("/download/aiov5", {"url": url}),
                ("/download/aiov4", {"url": url}),
                ("/download/aiov3", {"url": url}),
            ]
        elif "facebook.com" in low or "fb.watch" in low or "fb.com" in low:
            prioritized = [
                ("/download/facebookv2", {"url": url}),
                ("/download/facebook", {"url": url}),
                ("/download/aiov6", {"url": url}),
                ("/download/aiov5", {"url": url}),
                ("/download/aiov4", {"url": url}),
                ("/download/aiov3", {"url": url}),
            ]
        else:
            prioritized = [
                ("/download/ytmp3", {"url": url}),
                ("/download/aiov6", {"url": url}),
                ("/download/aiov5", {"url": url}),
                ("/download/aiov4", {"url": url}),
                ("/download/aiov3", {"url": url}),
            ]
    elif "instagram.com/stories/" in low:
        prioritized = [
            ("/download/igstory", {"url": url}),
            ("/download/igv2", {"url": url, "type": "story"}),
            ("/download/aiov6", {"url": url}),
            ("/download/aiov5", {"url": url}),
            ("/download/aiov4", {"url": url}),
            ("/download/aiov3", {"url": url}),
        ]
    elif is_ig_url(low):
        prioritized = [
            ("/download/igv2", {"url": url}),
            ("/download/igstory", {"url": url}),
            ("/download/aiov6", {"url": url}),
            ("/download/aiov5", {"url": url}),
            ("/download/aiov4", {"url": url}),
            ("/download/aiov3", {"url": url}),
        ]
    elif "facebook.com" in low or "fb.watch" in low or "fb.com" in low:
        prioritized = [
            ("/download/facebookv2", {"url": url}),
            ("/download/facebook", {"url": url}),
            ("/download/aiov6", {"url": url}),
            ("/download/aiov5", {"url": url}),
            ("/download/aiov4", {"url": url}),
            ("/download/aiov3", {"url": url}),
        ]
    elif "drive.google.com" in low or "docs.google.com" in low:
        prioritized = [
            ("/download/gdrive", {"url": url}),
            ("/download/aiov6", {"url": url}),
            ("/download/aiov5", {"url": url}),
            ("/download/aiov4", {"url": url}),
            ("/download/aiov3", {"url": url}),
        ]
    elif "github.com" in low:
        prioritized = [
            ("/download/github", {"url": url}),
            ("/download/aiov6", {"url": url}),
            ("/download/aiov5", {"url": url}),
            ("/download/aiov4", {"url": url}),
            ("/download/aiov3", {"url": url}),
        ]
    else:
        prioritized = [
            ("/download/aiov6", {"url": url}),
            ("/download/aiov5", {"url": url}),
            ("/download/aiov4", {"url": url}),
            ("/download/aiov3", {"url": url}),
        ]

    seen_paths = {ep for ep, _ in prioritized}
    for ep in ALL_API_ENDPOINTS:
        if ep not in seen_paths:
            prioritized.append((ep, {"url": url}))
            seen_paths.add(ep)
    return prioritized


async def call_downloader_api(session: aiohttp.ClientSession, ep_path: str, params: dict):
    base_url = os.getenv("API_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        raise RuntimeError("No external base URL configured")
    clean_params = {k: str(v) for k, v in params.items() if v is not None and str(v) != ""}
    full_url = f"{base_url}{ep_path}?{urlencode(clean_params)}"
    timeout = aiohttp.ClientTimeout(total=40)
    async with session.get(full_url, timeout=timeout) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}")
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype:
            data = await resp.json()
            if isinstance(data, dict) and data.get("error"):
                raise RuntimeError(str(data["error"]))
            return {"kind": "json", "data": data}
        raw = await resp.read()
        disp = resp.headers.get("Content-Disposition") or ""
        fn_m = re.search(r'filename="?([^";]+)"?', disp, re.I)
        return {
            "kind": "buffer",
            "buffer": raw,
            "filename": fn_m.group(1) if fn_m else "download.bin",
        }


def collect_media_items(payload, original_url: str):
    items = []
    seen = set()

    def add(u, kind="auto", label="", fmt_id=""):
        if not u or not isinstance(u, str) or not u.startswith("http"):
            return
        if u == original_url or u in seen:
            return
        seen.add(u)
        items.append({"url": u, "kind": kind, "label": str(label or ""), "formatId": str(fmt_id or "")})

    def walk(node, title_hint=""):
        if not node:
            return
        if isinstance(node, str):
            if (
                node.startswith("http")
                and node != original_url
                and re.search(r"\.(mp4|mp3|m4a|webm|mkv|mov|jpg|jpeg|png|webp|zip|pdf)(\?|$)", node, re.I)
            ):
                add(node, "auto", title_hint)
            return
        if isinstance(node, list):
            for el in node:
                walk(el, title_hint)
            return
        if isinstance(node, dict):
            title = node.get("title") or node.get("name") or node.get("filename") or title_hint or ""
            qtag = node.get("quality") or node.get("resolution") or node.get("height") or node.get("label") or ""
            fid = node.get("formatId") or node.get("format_id") or node.get("itag") or ""
            keys = [
                "downloadUrl",
                "download_url",
                "url",
                "link",
                "video",
                "video_url",
                "audio",
                "audio_url",
                "hd",
                "sd",
            ]
            for k in keys:
                val = node.get(k)
                if isinstance(val, str) and val.startswith("http") and val != original_url:
                    kind = "auto"
                    if "audio" in k or str(title).lower().endswith(".mp3"):
                        kind = "audio"
                    elif "video" in k or k in ("hd", "sd") or str(title).lower().endswith(".mp4"):
                        kind = "video"
                    lbl = str(qtag) if qtag else str(title)
                    add(val, kind, lbl, fid)
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v, title)

    walk(payload)
    return items


def build_yt_3x3_grid(session_id: str, items: list):
    defaults = [
        ("1080p", "q:1080p"),
        ("720p", "q:720p"),
        ("480p", "q:480p"),
        ("360p", "q:360p"),
        ("240p", "q:240p"),
        ("144p", "q:144p"),
        ("🎵 MP3", "q:mp3"),
        ("⚡ Best", "q:best"),
        ("🔄 Next API", "q:next"),
    ]
    btns = []
    for i in range(9):
        if i < 6 and i < len(items):
            lbl = (items[i].get("label") or defaults[i][0])[:14]
            btns.append(Button.inline(lbl, f"yt:{session_id}:{i}".encode()))
        else:
            lbl, code = defaults[i]
            btns.append(Button.inline(lbl, f"yt:{session_id}:{code}".encode()))
    return [
        [btns[0], btns[1], btns[2]],
        [btns[3], btns[4], btns[5]],
        [btns[6], btns[7], btns[8]],
    ]


def _ytdlp_media_sync(url: str, job_dir: str, audio_only: bool = False):
    m = re.search(r"/(?:reel|p|tv|stories)/([^/?#]+)", url, re.I)
    shortcode = m.group(1) if m else str(int(time.time()))
    outtmpl = os.path.join(job_dir, f"{shortcode}.%(ext)s")
    ydl_opts = {
        "outtmpl": outtmpl,
        "format": "bestaudio/best" if audio_only else "best",
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": True,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            )
        },
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            fp = ydl.prepare_filename(info)
            if not os.path.exists(fp):
                for fn in os.listdir(job_dir):
                    if fn.startswith(shortcode):
                        fp = os.path.join(job_dir, fn)
                        break
            if os.path.exists(fp) and os.path.getsize(fp) > 0:
                return fp
    except Exception as ex:
        push_log("ERROR", f"yt-dlp download error: {ex}")
    return None


async def download_with_ytdlp(url: str, job_dir: str, audio_only: bool = False):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _ytdlp_media_sync, url, job_dir, audio_only)


async def download_remote_file(session: aiohttp.ClientSession, media_url: str, job_dir: str, hint: str = "media"):
    timeout = aiohttp.ClientTimeout(total=180)
    async with session.get(media_url, timeout=timeout) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"Media HTTP {resp.status}")
        ext_m = re.search(r"\.[a-z0-9]{2,5}$", media_url.split("?")[0], re.I)
        safe_hint = re.sub(r"[^a-zA-Z0-9._-]", "_", os.path.basename(hint)) or "file"
        if not os.path.splitext(safe_hint)[1]:
            safe_hint += ext_m.group(0) if ext_m else ".mp4"
        out_path = os.path.join(job_dir, safe_hint)
        with open(out_path, "wb") as f:
            async for chunk in resp.content.iter_chunked(65536):
                f.write(chunk)
        return out_path


# ───────────────────────── UNIFIED EXECUTION FLOWS ─────────────────────────

async def run_web_download(
    chat_id: int,
    url: str,
    mp3_mode: bool = False,
    upload_to_channel: bool = False,
    selected_item: dict = None,
    quality_choice: str = None,
    start_yt_idx: int = 0,
):
    jid, jdir = make_job_dir()
    tch = get_target_channel()
    dest_chat = tch if (upload_to_channel and tch) else chat_id
    status_msg = None

    try:
        status_msg = await bot.send_message(chat_id, "Download / fetch ho raha hai...")

        media_items = []
        last_err = None
        has_api = bool(os.getenv("API_BASE_URL", "").strip())

        async with aiohttp.ClientSession() as http_sess:
            if selected_item and selected_item.get("url"):
                media_items = [selected_item]

            elif is_yt_url(url) and not mp3_mode:
                yt_eps = get_yt_endpoints()
                chosen_idx = start_yt_idx % len(yt_eps)
                if has_api:
                    for offset in range(len(yt_eps)):
                        idx = (start_yt_idx + offset) % len(yt_eps)
                        ep = yt_eps[idx]
                        params = {"url": url}
                        if quality_choice == "q:mp3":
                            params["audioOnly"] = "true"
                        elif (
                            quality_choice
                            and quality_choice.startswith("q:")
                            and quality_choice not in ("q:best", "q:next")
                        ):
                            params["quality"] = quality_choice.replace("q:", "")

                        try:
                            res = await call_downloader_api(http_sess, ep, params)
                            if res["kind"] == "buffer":
                                fp = os.path.join(jdir, res["filename"] or "video.mp4")
                                with open(fp, "wb") as f:
                                    f.write(res["buffer"])
                                media_items = [
                                    {
                                        "localPath": fp,
                                        "kind": "audio" if quality_choice == "q:mp3" else "video",
                                    }
                                ]
                                chosen_idx = idx
                                break
                            found = collect_media_items(res["data"], url)
                            if found:
                                media_items = found
                                chosen_idx = idx
                                break
                            last_err = RuntimeError(f"Empty response from {ep}")
                        except Exception as ex:
                            last_err = ex

                if not media_items:
                    yt_fp = await download_with_ytdlp(url, jdir, audio_only=(quality_choice == "q:mp3"))
                    if yt_fp:
                        media_items = [{"localPath": yt_fp, "kind": "audio" if quality_choice == "q:mp3" else "video"}]
                    elif last_err:
                        raise last_err
                    else:
                        raise RuntimeError("YouTube download failed.")

                if not quality_choice and not media_items[0].get("localPath"):
                    sid = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
                    YT_SESSIONS[sid] = {
                        "url": url,
                        "upload_to_channel": upload_to_channel,
                        "endpoint_index": chosen_idx,
                        "items": media_items,
                    }
                    try:
                        await status_msg.delete()
                    except RPCError:
                        pass
                    await bot.send_message(
                        chat_id,
                        "🎬 **YouTube Link Check Ho Gaya!**\nNeeche **3×3 Grid** se quality / option chunein:",
                        buttons=build_yt_3x3_grid(sid, media_items),
                    )
                    return

            else:
                if is_yt_url(url) and mp3_mode:
                    candidates = [
                        ("/download/ytmp3", {"url": url}),
                        ("/download/ytdlv1", {"url": url, "audioOnly": "true"}),
                    ]
                    seen_c = {ep for ep, _ in candidates}
                    for ep in ALL_API_ENDPOINTS:
                        if ep not in seen_c:
                            candidates.append((ep, {"url": url}))
                            seen_c.add(ep)
                else:
                    candidates = get_non_yt_endpoints(url, mp3_mode=mp3_mode)

                if has_api:
                    for ep, params in candidates:
                        if ACTIVE_JOBS.get(jid, {}).get("cancelled"):
                            raise RuntimeError("Cancelled by user.")
                        try:
                            res = await call_downloader_api(http_sess, ep, params)
                            if res["kind"] == "buffer":
                                fp = os.path.join(jdir, res["filename"] or ("audio.mp3" if mp3_mode else "file.bin"))
                                with open(fp, "wb") as f:
                                    f.write(res["buffer"])
                                media_items = [{"localPath": fp, "kind": "audio" if mp3_mode else "auto"}]
                                break
                            found = collect_media_items(res["data"], url)
                            if found:
                                media_items = found
                                break
                            last_err = RuntimeError(f"Empty from {ep}")
                        except Exception as ex:
                            last_err = ex

                if not media_items:
                    yt_fp = await download_with_ytdlp(url, jdir, audio_only=mp3_mode)
                    if yt_fp:
                        media_items = [{"localPath": yt_fp, "kind": "audio" if mp3_mode else "video"}]

                if not media_items:
                    raise last_err or RuntimeError("Download link not found.")

            first = media_items[0]
            local_file = first.get("localPath")
            if not local_file:
                local_file = await download_remote_file(
                    http_sess, first["url"], jdir, first.get("label") or "download"
                )

        if status_msg:
            try:
                await status_msg.delete()
            except RPCError:
                pass
        status_msg = await bot.send_message(chat_id, "Telegram par bhej raha hoon...")

        audio_pref = mp3_mode or (quality_choice == "q:mp3") or (first.get("kind") == "audio")
        is_mp3_ext = local_file.lower().endswith((".mp3", ".m4a", ".ogg", ".opus", ".wav"))

        await bot.send_file(
            dest_chat,
            local_file,
            caption="Done ✅",
            voice_note=False,
            force_document=False,
            supports_streaming=not (audio_pref or is_mp3_ext),
        )

        if status_msg:
            try:
                await status_msg.delete()
            except RPCError:
                pass

        if upload_to_channel and tch:
            await bot.send_message(chat_id, f"✅ Target channel (`{tch}`) mein upload ho gaya: Done ✅")
        push_log("INFO", f"Completed web download for chat {chat_id}")

    except Exception as ex:
        push_log("ERROR", f"Web download error: {ex}")
        if status_msg:
            try:
                await status_msg.delete()
            except RPCError:
                pass
        await bot.send_message(chat_id, f"❌ Error: {ex}")
    finally:
        cleanup_job(jid, jdir)


async def run_single_tg_download(chat_id: int, tg_link: str, upload_to_channel: bool = False):
    if not await need_user():
        return await bot.send_message(chat_id, "🔐 Pehle `/login` se Telegram account connect karein.")

    jid, jdir = make_job_dir()
    tch = get_target_channel()
    dest_chat = tch if (upload_to_channel and tch) else chat_id
    status_msg = await bot.send_message(chat_id, "🔎 Telegram link check ho raha hai...")

    try:
        ent, mid, err = await resolve_tg_link(tg_link)
        if not ent:
            return await status_msg.edit(f"❌ {err}")
        if not mid:
            return await status_msg.edit(
                "⚠️ Yeh channel/group link hai. Poora channel/group 1-1 download karne ke liye `/batch` use karein, ya kisi 1 media post ka direct link bhejein."
            )

        try:
            msg = await user.get_messages(ent, ids=mid)
        except FloodWaitError as ex:
            await asyncio.sleep(ex.seconds + 2)
            msg = await user.get_messages(ent, ids=mid)

        if not msg or not msg.media:
            return await status_msg.edit("❌ Is link par koi media nahi mila.")

        src_name = title_of(ent)
        local_path = await grab_tg_media(user, msg, status_msg=status_msg, source_name=src_name, folder=jdir)
        if not local_path:
            return await status_msg.edit("❌ Download fail ho gaya (private/restricted ya expire ho sakta hai).")

        try:
            await status_msg.delete()
        except RPCError:
            pass
        status_msg = await bot.send_message(chat_id, "Telegram par bhej raha hoon...")

        cap_extra = safe_text(msg.text, 700)
        final_caption = f"{cap_extra}\n\nDone ✅".strip() if cap_extra else "Done ✅"
        await bot.send_file(
            dest_chat,
            local_path,
            caption=final_caption,
            supports_streaming=True,
        )

        try:
            await status_msg.delete()
        except RPCError:
            pass

        if upload_to_channel and tch:
            await bot.send_message(chat_id, f"✅ Target channel (`{tch}`) mein upload ho gaya: Done ✅")
        push_log("INFO", f"Completed TG single media download from {src_name}")

    except Exception as ex:
        push_log("ERROR", f"Single TG download failed: {ex}")
        try:
            await status_msg.edit(f"❌ Error: {ex}")
        except RPCError:
            pass
    finally:
        cleanup_job(jid, jdir)


async def run_batch_transfer(chat_id: int, link: str):
    if not await need_user():
        return await bot.send_message(chat_id, "🔐 Pehle `/login` se Telegram account connect karein.")

    tch = get_target_channel()
    if not tch:
        return await bot.send_message(
            chat_id,
            "⚠️ Pehle `/setchannel <channel_id>` ya `/set <channel_id>` se target channel set karein.",
        )

    jid, jdir = make_job_dir()
    status_msg = await bot.send_message(chat_id, "🔎 Batch source check ho raha hai...")

    try:
        ent, _, err = await resolve_tg_link(link)
        if not ent:
            return await status_msg.edit(f"❌ {err}")

        src_name = title_of(ent)
        await status_msg.edit(f"📊 <b>{html_escape(src_name)}</b> scan ho raha hai...", parse_mode="html")
        total_media = 0
        async for m in user.iter_messages(ent, reverse=True):
            if m.media and not isinstance(m.media, types.MessageMediaWebPage):
                total_media += 1

        if total_media == 0:
            return await status_msg.edit("❌ Is channel/group mein koi media nahi mila.")

        done = 0
        fail = 0
        idx = 0

        async for msg in user.iter_messages(ent, reverse=True):
            if ACTIVE_JOBS.get(jid, {}).get("cancelled"):
                await status_msg.edit(
                    f"✖ Batch cancelled — <b>{done}</b> / {total_media} done · ❌ <b>{fail}</b> failed",
                    parse_mode="html",
                )
                return

            if not msg.media or isinstance(msg.media, types.MessageMediaWebPage):
                continue

            idx += 1
            pct = (done + fail) * 100 // max(1, total_media)
            try:
                await status_msg.edit(
                    f"📦 <b>Batch Upload:</b> {done} / {total_media} done · ❌ {fail} failed\n"
                    f"<code>{bar(pct)}</code> <b>{pct}%</b>\n"
                    f"🔄 Current: Downloading &amp; uploading #{idx}...",
                    parse_mode="html",
                )
            except RPCError:
                pass

            item_path = None
            try:
                item_path = await grab_tg_media(user, msg, status_msg=None, source_name=src_name, folder=jdir)
                if not item_path:
                    fail += 1
                    continue

                cap_text = safe_text(msg.text, 800)
                final_cap = f"{cap_text}\n\nDone ✅".strip() if cap_text else "Done ✅"
                await bot.send_file(
                    tch,
                    item_path,
                    caption=final_cap,
                    supports_streaming=True,
                )
                done += 1
            except FloodWaitError as ex:
                await asyncio.sleep(ex.seconds + 2)
                fail += 1
            except Exception as ex:
                push_log("ERROR", f"Batch item #{idx} failed: {ex}")
                fail += 1
            finally:
                cleanup_file(item_path)

        await status_msg.edit(
            f"✅ <b>Batch Complete!</b> {done} / {total_media} done · ❌ {fail} failed\n"
            f"<code>{bar(100)}</code> <b>100%</b>\n"
            f"🧹 Server storage 100% clean &amp; refreshed.",
            parse_mode="html",
        )
        push_log("INFO", f"Batch completed: {done}/{total_media} uploaded to {tch}")

    except Exception as ex:
        push_log("ERROR", f"Batch fatal error: {ex}")
        try:
            await status_msg.edit(f"❌ Batch Error: {ex}")
        except RPCError:
            pass
    finally:
        cleanup_job(jid, jdir)


# ───────────────────────── LIVE LOGS (/log & /livelog) ─────────────────────────

def get_live_logs_text() -> str:
    if not RECENT_LOGS:
        return "No live logs yet."
    return "\n".join(list(RECENT_LOGS)[-30:])[-3500:]


# ───────────────────────── TELETHON USER SESSION (API_ID -> API_HASH -> PHONE -> CODE) ─────────────────────────

async def build_user_client(api_id_val: int, api_hash_val: str, session_str: str = ""):
    global user
    if user is not None:
        try:
            await user.disconnect()
        except Exception:
            pass
    user = TelegramClient(
        StringSession(session_str),
        int(api_id_val),
        str(api_hash_val),
        device_model="AllIn1Saver",
        system_version="Android 13",
    )
    await user.connect()
    return user


async def start_login_flow(event):
    uid = event.sender_id
    STATE[uid] = {"step": "api_id"}
    note = (
        "\n\n<i>Purana session already connected hai — naya complete karne par replace ho jayega.</i>"
        if await need_user()
        else ""
    )
    msg_txt = (
        "🔐 <b>" + sc("telegram login") + "</b>  <i>1/4</i>\n\n"
        "Apna <code>api_id</code> bhejein\n<i>(my.telegram.org se milega)</i>" + note
    )
    if hasattr(event, "edit") and getattr(event, "data", None):
        await event.edit(msg_txt, parse_mode="html", buttons=CANCEL_ROW)
    else:
        await event.reply(msg_txt, parse_mode="html", buttons=CANCEL_ROW)


async def finish_login_flow(event):
    uid = event.sender_id
    me = await user.get_me()
    RUNTIME["session"] = user.session.save()
    cfg_save()
    STATE.pop(uid, None)
    uname = f"@{me.username}" if me.username else me.first_name
    push_log("INFO", f"Telethon user logged in: {uname} ({me.id})")
    await event.reply(
        f"✅ <b>{sc('connected')}</b>\n\n"
        f"Logged in as: <b>{html_escape(uname)}</b>\n"
        f"User ID: <code>{me.id}</code>\n\n"
        f"Ab aap kisi bhi public/private Telegram channel ya group ka media link bhej sakte hain ya <code>/batch</code> chala sakte hain.",
        parse_mode="html",
    )


async def logout_user_session(event):
    global user
    STATE.pop(event.sender_id, None)
    if user is not None:
        try:
            if await user.is_user_authorized():
                await user.log_out()
        except RPCError:
            pass
        try:
            await user.disconnect()
        except Exception:
            pass
        user = None
    for f in (USER_SESS, USER_SESS + "-journal"):
        cleanup_file(f)
    RUNTIME.update(session="", api_id=API_ID_ENV or PUB_ID, api_hash=API_HASH_ENV or PUB_HASH)
    cfg_save()
    push_log("INFO", "Telethon user session logged out & wiped.")
    txt = "🗑 <b>" + sc("logged out") + "</b>\n\nTelegram user session delete aur logout ho gaya hai."
    if hasattr(event, "edit") and getattr(event, "data", None):
        await event.edit(txt, parse_mode="html")
    else:
        await event.reply(txt, parse_mode="html")


# ───────────────────────── COMMAND HANDLERS ─────────────────────────

@bot.on(events.NewMessage(pattern=r"^/start(?:\s|$)", incoming=True))
async def cmd_start(e):
    uid = e.sender_id
    if not allowed(uid):
        return await e.reply("🔒 Bot abhi Owner Lock mein hai.")
    STATE.pop(uid, None)
    await e.reply(START_MESSAGE, buttons=reply_keyboard(uid))


@bot.on(events.NewMessage(pattern=r"^/help(?:\s|$)", incoming=True))
async def cmd_help(e):
    uid = e.sender_id
    if not allowed(uid):
        return await e.reply("🔒 Bot abhi Owner Lock mein hai.")
    await e.reply(START_MESSAGE, buttons=reply_keyboard(uid))


@bot.on(events.NewMessage(pattern=r"^/id(?:\s|$)", incoming=True))
async def cmd_id(e):
    uid = e.sender_id
    if not allowed(uid):
        return await e.reply("🔒 Bot abhi Owner Lock mein hai.")
    lines = [
        f"🆔 **Your User ID:** `{uid}`",
        f"💬 **Current Chat ID:** `{e.chat_id}`",
    ]
    fwd = getattr(e.message, "fwd_from", None)
    if fwd and getattr(fwd, "from_id", None):
        cid = getattr(fwd.from_id, "channel_id", None)
        if cid:
            lines.append(f"📢 **Forwarded Channel ID:** `-100{cid}`")
    await e.reply("\n".join(lines))


@bot.on(events.NewMessage(pattern=r"^/public(?:\s|$)", incoming=True))
async def cmd_public(e):
    if not is_owner(e.sender_id):
        return await e.reply("⛔ Yeh command sirf Owner ke liye hai.")
    RUNTIME["public_mode"] = True
    cfg_save()
    push_log("INFO", "Switched to PUBLIC mode")
    await e.reply(
        "🌐 Bot ab **PUBLIC** ho gaya hai — koi bhi user use kar sakta hai.",
        buttons=reply_keyboard(e.sender_id),
    )


@bot.on(events.NewMessage(pattern=r"^/lock(?:\s|$)", incoming=True))
async def cmd_lock(e):
    if not is_owner(e.sender_id):
        return await e.reply("⛔ Yeh command sirf Owner ke liye hai.")
    RUNTIME["public_mode"] = False
    cfg_save()
    push_log("INFO", "Switched to OWNER LOCK mode")
    await e.reply(
        "🔒 Bot waapis **OWNER LOCK** mein chala gaya hai.",
        buttons=reply_keyboard(e.sender_id),
    )


@bot.on(events.NewMessage(pattern=r"^/(?:set|setchannel)(?:\s+(.+))?$", incoming=True))
async def cmd_setchannel(e):
    if not is_owner(e.sender_id):
        return await e.reply("⛔ Yeh command sirf Owner ke liye hai.")
    raw = (e.pattern_match.group(1) or "").strip()
    if not raw:
        cur = get_target_channel() or "Not set"
        return await e.reply(
            f"📢 **Current Target Channel:** `{cur}`\nSet karne ke liye bhejein: `/setchannel -1001234567890`"
        )
    if not re.match(r"^-?\d+$", raw):
        return await e.reply("⚠️ Numerical channel ID dein. Example: `/setchannel -1001234567890`")
    RUNTIME["target_channel"] = str(int(raw))
    cfg_save()
    push_log("INFO", f"Target channel set to {RUNTIME['target_channel']}")
    await e.reply(
        f"✅ Target channel set ho gaya: `{RUNTIME['target_channel']}`\n"
        f"⚠️ Dhyan rakhein: Is channel mein bot ko **Admin** zaroor bana dein."
    )


@bot.on(events.NewMessage(pattern=r"^/reset(?:\s|$)", incoming=True))
async def cmd_reset(e):
    if not is_owner(e.sender_id):
        return await e.reply("⛔ Yeh command sirf Owner ke liye hai.")
    RUNTIME["target_channel"] = ""
    cfg_save()
    STATE.pop(e.sender_id, None)
    push_log("INFO", "Target channel reset")
    await e.reply("♻️ Target channel reset/remove ho gaya hai.")


@bot.on(events.NewMessage(pattern=r"^/upload(?:\s|$)", incoming=True))
async def cmd_upload(e):
    uid = e.sender_id
    if not allowed(uid):
        return await e.reply("🔒 Bot abhi Owner Lock mein hai.")
    tch = get_target_channel()
    if not tch:
        return await e.reply("⚠️ Pehle `/setchannel -100...` ya `/set -100...` se target channel set karein.")
    STATE[uid] = {"step": "upload_wait"}
    await e.reply(START_MESSAGE, buttons=reply_keyboard(uid))


@bot.on(events.NewMessage(pattern=r"^/login(?:\s|$)", incoming=True))
async def cmd_login(e):
    if not is_owner(e.sender_id):
        return await e.reply("⛔ Yeh command sirf Owner ke liye hai.")
    await start_login_flow(e)


@bot.on(events.NewMessage(pattern=r"^/logout(?:\s|$)", incoming=True))
async def cmd_logout(e):
    if not is_owner(e.sender_id):
        return await e.reply("⛔ Yeh command sirf Owner ke liye hai.")
    await logout_user_session(e)


@bot.on(events.NewMessage(pattern=r"^/batch(?:\s+(.+))?$", incoming=True))
async def cmd_batch(e):
    uid = e.sender_id
    if not allowed(uid):
        return await e.reply("🔒 Bot abhi Owner Lock mein hai.")
    if not await need_user():
        return await e.reply("🔐 Pehle `/login` se Telegram account connect karein.")
    if not get_target_channel():
        return await e.reply("⚠️ Pehle `/setchannel <channel_id>` se target channel set karein.")

    direct_arg = (e.pattern_match.group(1) or "").strip()
    if direct_arg and is_tg_url(direct_arg):
        return await run_batch_transfer(e.chat_id, direct_arg)

    STATE[uid] = {"step": "batch_pick"}
    await e.reply(
        "📦 **Batch Mode**\nNeeche se link type chunein:",
        buttons=[
            [Button.inline("📢 Direct Channel / Group Link", b"batch_mode:direct")],
            [Button.inline("🔗 Any Link", b"batch_mode:any")],
            [Button.inline("✖ Cancel", b"cancel")],
        ],
    )


@bot.on(events.NewMessage(pattern=r"^/mp3(?:\s+(.+))?$", incoming=True))
async def cmd_mp3(e):
    uid = e.sender_id
    if not allowed(uid):
        return await e.reply("🔒 Bot abhi Owner Lock mein hai.")
    arg = (e.pattern_match.group(1) or "").strip()
    url = extract_web_url(arg) or LAST_URL.get(e.chat_id)
    if not url:
        return await e.reply("🎵 Koi supported link bhejein ya likhein: `/mp3 https://...`")
    LAST_URL[e.chat_id] = url
    await run_web_download(e.chat_id, url, mp3_mode=True, upload_to_channel=False)


@bot.on(events.NewMessage(pattern=r"^/(?:log|livelog)(?:\s|$)", incoming=True))
async def cmd_livelog(e):
    if not is_owner(e.sender_id):
        return await e.reply("⛔ Yeh command sirf Owner ke liye hai.")
    logs = get_live_logs_text()
    await e.reply(
        f"📜 <b>Live Logs (Tap to copy):</b>\n<pre>{html_escape(logs)}</pre>",
        parse_mode="html",
        buttons=[[Button.inline("🔄 Refresh Live Log", b"refresh_log")]],
    )


@bot.on(events.NewMessage(pattern=r"^/cancel(?:\s|$)", incoming=True))
async def cmd_cancel(e):
    uid = e.sender_id
    if not allowed(uid):
        return
    STATE.pop(uid, None)
    for j in ACTIVE_JOBS.values():
        j["cancelled"] = True
    await e.reply("✖ Process cancel kar diya gaya hai.")


# ───────────────────────── CALLBACK QUERIES ─────────────────────────

@bot.on(events.CallbackQuery())
async def on_callback(e):
    uid = e.sender_id
    if not allowed(uid):
        return await e.answer("Access denied", alert=True)

    data = (e.data or b"").decode("utf-8", errors="ignore")
    await e.answer()

    if data == "cancel":
        STATE.pop(uid, None)
        for j in ACTIVE_JOBS.values():
            j["cancelled"] = True
        try:
            await e.edit("✖ Cancelled.")
        except RPCError:
            pass
        return

    if data == "refresh_log":
        if not is_owner(uid):
            return
        logs = get_live_logs_text()
        try:
            await e.edit(
                f"📜 <b>Live Logs (Tap to copy):</b>\n<pre>{html_escape(logs)}</pre>",
                parse_mode="html",
                buttons=[[Button.inline("🔄 Refresh Live Log", b"refresh_log")]],
            )
        except RPCError:
            pass
        return

    if data.startswith("batch_mode:"):
        mode = data.split(":", 1)[1]
        STATE[uid] = {"step": "batch_link", "batch_mode": mode}
        if mode == "direct":
            prompt = (
                "📢 **Direct Channel / Group Link**\n"
                "Channel ya group ka direct link bhejein — starting se end tak 1-1 karke download aur target channel mein upload hoga:"
            )
        else:
            prompt = (
                "🔗 **Any Link**\n"
                "Us channel ya group ke kisi bhi 1 media post ka link bhejein — starting se end tak usi kram mein 1-1 download aur upload hoga:"
            )
        await e.edit(prompt, buttons=CANCEL_ROW)
        return

    if data.startswith("yt:"):
        _, sid, action = data.split(":", 2)
        sess = YT_SESSIONS.pop(sid, None)
        if not sess:
            return await bot.send_message(e.chat_id, "⚠️ Yeh quality grid expire ho gaya hai. Link dobara bhejein.")

        if action == "q:next":
            await run_web_download(
                e.chat_id,
                sess["url"],
                mp3_mode=False,
                upload_to_channel=sess["upload_to_channel"],
                start_yt_idx=sess["endpoint_index"] + 1,
            )
            return

        if action.isdigit():
            idx = int(action)
            chosen = sess["items"][idx] if idx < len(sess["items"]) else sess["items"][0]
            await run_web_download(
                e.chat_id,
                sess["url"],
                mp3_mode=False,
                upload_to_channel=sess["upload_to_channel"],
                selected_item=chosen,
            )
            return

        await run_web_download(
            e.chat_id,
            sess["url"],
            mp3_mode=(action == "q:mp3"),
            upload_to_channel=sess["upload_to_channel"],
            quality_choice=action,
            start_yt_idx=sess["endpoint_index"],
        )


# ───────────────────────── MESSAGE ROUTER ─────────────────────────

@bot.on(events.NewMessage(incoming=True))
async def on_message(e):
    if not e.is_private:
        return
    uid = e.sender_id
    text = (e.raw_text or "").strip()
    if not text or text.startswith("/"):
        return

    if not allowed(uid):
        return await e.reply("🔒 Bot abhi Owner Lock mein hai.")

    if text in ("📋 Supported List", "❓ Help"):
        return await e.reply(START_MESSAGE, buttons=reply_keyboard(uid))

    if text == "🎵 MP3 Mode":
        prev = LAST_URL.get(e.chat_id)
        if not prev:
            return await e.reply("🎵 Pehle koi link bhejein ya `/mp3 <link>` likhein.")
        return await run_web_download(e.chat_id, prev, mp3_mode=True)

    if text == "🆔 My ID":
        return await e.reply(f"🆔 **Your User ID:** `{uid}`\n💬 **Chat ID:** `{e.chat_id}`")

    if text == "🌐 Public Bot (/public)":
        if not is_owner(uid):
            return await e.reply("⛔ Sirf Owner ke liye.")
        RUNTIME["public_mode"] = True
        cfg_save()
        return await e.reply("🌐 Bot ab **PUBLIC** hai.", buttons=reply_keyboard(uid))

    if text == "🔒 Lock Bot (/lock)":
        if not is_owner(uid):
            return await e.reply("⛔ Sirf Owner ke liye.")
        RUNTIME["public_mode"] = False
        cfg_save()
        return await e.reply("🔒 Bot ab **OWNER LOCK** mein hai.", buttons=reply_keyboard(uid))

    if text == "📜 Live Logs (/livelog)":
        if not is_owner(uid):
            return await e.reply("⛔ Sirf Owner ke liye.")
        logs = get_live_logs_text()
        return await e.reply(
            f"📜 <b>Live Logs (Tap to copy):</b>\n<pre>{html_escape(logs)}</pre>",
            parse_mode="html",
            buttons=[[Button.inline("🔄 Refresh Live Log", b"refresh_log")]],
        )

    if text == "📢 Upload Mode (/upload)":
        if not get_target_channel():
            return await e.reply("⚠️ Pehle `/setchannel <channel_id>` set karein.")
        STATE[uid] = {"step": "upload_wait"}
        return await e.reply(START_MESSAGE, buttons=reply_keyboard(uid))

    if text == "📦 Batch (/batch)":
        if not await need_user():
            return await e.reply("🔐 Pehle `/login` se Telegram account connect karein.")
        if not get_target_channel():
            return await e.reply("⚠️ Pehle `/setchannel <channel_id>` se target channel set karein.")
        STATE[uid] = {"step": "batch_pick"}
        return await e.reply(
            "📦 **Batch Mode**\nNeeche se link type chunein:",
            buttons=[
                [Button.inline("📢 Direct Channel / Group Link", b"batch_mode:direct")],
                [Button.inline("🔗 Any Link", b"batch_mode:any")],
                [Button.inline("✖ Cancel", b"cancel")],
            ],
        )

    st = STATE.get(uid) or {}
    step = st.get("step")

    if step == "api_id":
        if not text.isdigit():
            return await e.reply("❗️ Sirf digits mein `api_id` bhejein.", buttons=CANCEL_ROW)
        STATE[uid] = {"step": "api_hash", "api_id": int(text)}
        return await e.reply(
            "🔐 <b>" + sc("telegram login") + "</b>  <i>2/4</i>\n\nApna <code>api_hash</code> bhejein:",
            parse_mode="html",
            buttons=CANCEL_ROW,
        )

    if step == "api_hash":
        STATE[uid]["api_hash"] = text
        STATE[uid]["step"] = "phone"
        return await e.reply(
            "📱 <b>" + sc("telegram login") + "</b>  <i>3/4</i>\n\n"
            "Phone number international format mein bhejein\n<i>(e.g. +919876543210)</i>",
            parse_mode="html",
            buttons=CANCEL_ROW,
        )

    if step == "phone":
        RUNTIME["api_id"] = int(st["api_id"])
        RUNTIME["api_hash"] = str(st["api_hash"]).strip()
        cfg_save()
        note = await e.reply(f"<b>{FRAMES[1]}</b> OTP code request bhej raha hoon...", parse_mode="html")
        try:
            await build_user_client(RUNTIME["api_id"], RUNTIME["api_hash"], "")
            sent = await user.send_code_request(text)
        except (PhoneNumberInvalidError, FloodWaitError, RPCError) as ex:
            return await note.edit(f"❌ {ex.__class__.__name__} — phone number dobara bhejein.", buttons=CANCEL_ROW)
        STATE[uid]["phone"] = text
        STATE[uid]["phone_code_hash"] = sent.phone_code_hash
        STATE[uid]["step"] = "code"
        return await note.edit(
            "🔑 <b>" + sc("telegram login") + "</b>  <i>4/4</i>\n\n"
            "Telegram par aaya login code bhejein\n<i>(spaces chalenge, e.g. 1 2 3 4 5)</i>",
            parse_mode="html",
            buttons=CANCEL_ROW,
        )

    if step == "code":
        code = re.sub(r"\D", "", text)
        try:
            await user.sign_in(phone=st["phone"], code=code, phone_code_hash=st["phone_code_hash"])
        except SessionPasswordNeededError:
            STATE[uid]["step"] = "password"
            return await e.reply("🔒 2FA password enabled hai — apna password bhejein:", buttons=CANCEL_ROW)
        except (PhoneCodeInvalidError, PhoneCodeExpiredError):
            return await e.reply("❌ Code galat ya expire ho gaya — dobara bhejein:", buttons=CANCEL_ROW)
        except RPCError as ex:
            return await e.reply(f"❌ {ex.__class__.__name__}", buttons=CANCEL_ROW)
        return await finish_login_flow(e)

    if step == "password":
        try:
            await user.sign_in(password=text)
        except RPCError as ex:
            return await e.reply(f"❌ {ex.__class__.__name__} — password dobara bhejein:", buttons=CANCEL_ROW)
        return await finish_login_flow(e)

    if step == "batch_link":
        STATE.pop(uid, None)
        if not is_tg_url(text):
            return await e.reply("⚠️ Kripya valid Telegram channel/group ya post link bhejein.")
        return await run_batch_transfer(e.chat_id, text)

    upload_mode = False
    if step == "upload_wait":
        STATE.pop(uid, None)
        upload_mode = True

    if is_tg_url(text):
        return await run_single_tg_download(e.chat_id, text, upload_to_channel=upload_mode)

    web_url = extract_web_url(text)
    if web_url:
        LAST_URL[e.chat_id] = web_url
        return await run_web_download(e.chat_id, web_url, mp3_mode=False, upload_to_channel=upload_mode)

    await e.reply("👉 Kripya ek valid link bhejein ya `/start` dabayein.")


# ───────────────────────── HTTP KEEP-ALIVE (UPTIMEROBOT) ─────────────────────────

async def start_http_server():
    app = web.Application()

    async def handle_health(request):
        return web.json_response(
            {
                "status": "ok",
                "uptime_seconds": int(time.monotonic()),
                "mode": "public" if is_public() else "owner_lock",
                "target_channel": get_target_channel(),
            }
        )

    app.router.add_get("/", handle_health)
    app.router.add_get("/health", handle_health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    push_log("INFO", f"Keep-alive HTTP server running on 0.0.0.0:{PORT}")


# ───────────────────────── MAIN ENTRYPOINT ─────────────────────────

async def main():
    global user
    await start_http_server()

    await bot.connect()
    if not await bot.is_user_authorized():
        await bot.start(bot_token=BOT_TOKEN)
    else:
        me = await bot.get_me()
        if not me.bot:
            await bot.log_out()
            await bot.start(bot_token=BOT_TOKEN)

    if RUNTIME.get("session") and RUNTIME.get("api_id") and RUNTIME.get("api_hash"):
        try:
            await build_user_client(RUNTIME["api_id"], RUNTIME["api_hash"], RUNTIME["session"])
            if not await need_user():
                user = None
                RUNTIME.update(session="", api_id=API_ID_ENV or PUB_ID, api_hash=API_HASH_ENV or PUB_HASH)
                cfg_save()
            else:
                push_log("INFO", "Restored saved Telethon user session.")
        except Exception as ex:
            push_log("ERROR", f"Session restore failed: {ex}")
            user = None

    push_log("INFO", "All-in-1 Downloader & TG Saver Bot is live!")
    await bot.run_until_disconnected()


if __name__ == "__main__":
    while True:
        try:
            asyncio.run(main())
        except KeyboardInterrupt:
            break
        except Exception as fatal_ex:
            print(f"Restarting after error: {fatal_ex}", flush=True)
            time.sleep(5)
