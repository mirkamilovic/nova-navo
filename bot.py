"""
NavoBot — hammasi bitta faylda (Render uchun).

  • havola → video/audio/rasm (@kuynavobot → cobalt → yt-dlp(+cookies) → embed → FastSaver)
  • matn / ovozli xabar / video → @kuynavobot ga uzatiladi, fayl foydalanuvchiga beriladi
    (zaxira: yt-dlp qidiruv va Shazam)
  • Render bepul tarif: veb-server (PORT) + har 5 daqiqada o'zini uyg'otuvchi funksiya

Ishga tushirish:      python bot.py
Userbot akkaunti:     bot ishlagach owner botga /userbot deb yozadi (telefon + kod)
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import html
import io
import json
import logging
import mimetypes
import os
import random
import re
import shutil
import sqlite3
import sys
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urlparse

import aiohttp
from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import BaseFilter, Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand, BotCommandScopeChat, BotCommandScopeDefault, CallbackQuery, ErrorEvent, FSInputFile,
    InlineKeyboardMarkup, InputMediaPhoto, InputMediaVideo, Message,
)
from aiogram.types import InlineKeyboardButton as Btn
from aiogram.utils.keyboard import InlineKeyboardBuilder

log = logging.getLogger("navobot")
START_TS = time.time()


# ======================================================================
#  SOZLAMALAR
# ======================================================================
# Sozlamalar: hammasi muhit o'zgaruvchilaridan (Render → Environment) o'qiladi.


def _env(*names: str, default: str = "") -> str:
    for n in names:
        v = os.getenv(n)
        if v is not None and v.strip() != "":
            return v.strip()
    return default


def _bool(v: str) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on", "ha")


def _int(v: str, default: int) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def _load_dotenv() -> None:
    """Oddiy .env o'quvchi (mavjud o'zgaruvchilarni almashtirmaydi)."""
    for base in (Path.cwd(), Path(__file__).resolve().parent):
        f = base / ".env"
        if not f.is_file():
            continue
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        except OSError:
            pass


@dataclass
class Config:
    token: str
    owner_ids: set[int]
    data_dir: Path
    db_path: Path
    tmp_dir: Path
    cookies_dir: Path
    local_api: bool
    bot_api_url: str
    max_upload_mb: int
    cobalt_url: str
    cobalt_key: str
    proxy: str
    fastsaver_key: str
    source_order: list[str]
    max_parallel: int
    method_timeout: int
    source_explicit: bool
    port: int
    keepalive_url: str
    keepalive_interval: int
    tg_api_id: int
    tg_api_hash: str
    tg_session: str
    kuynavo_bot: str
    kuynavo_timeout: int


def load_config() -> Config:
    _load_dotenv()
    token = _env("BOT_TOKEN", "TOKEN", "TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("BOT_TOKEN o'rnatilmagan! Render → Environment ga BOT_TOKEN qo'shing.")

    owners: set[int] = set()
    for part in _env("OWNER_IDS", "OWNER_ID", "ADMIN_IDS").replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            owners.add(int(part))

    # Render bepul tarifda disk vaqtinchalik (restartda o'chadi). Pullik Disk ulasangiz DATA_DIR ni shu yo'lga qo'ying.
    data_dir = Path(_env("DATA_DIR", "RAILWAY_VOLUME_MOUNT_PATH", default="./data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = data_dir / "tmp"
    cookies_dir = data_dir / "cookies"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    cookies_dir.mkdir(parents=True, exist_ok=True)

    local_api = _bool(_env("LOCAL_API", default="0"))
    default_mb = 1900 if local_api else 50
    explicit = bool(_env("SOURCE_ORDER"))
    order = [x.strip().lower() for x in _env("SOURCE_ORDER", default="kuynavo,cobalt,ytdlp,embed,api").split(",") if x.strip()]

    return Config(
        token=token,
        owner_ids=owners,
        data_dir=data_dir,
        db_path=Path(_env("DB_PATH", default=str(data_dir / "bot.db"))),
        tmp_dir=tmp_dir,
        cookies_dir=cookies_dir,
        local_api=local_api,
        bot_api_url=_env("BOT_API_URL", default="http://localhost:8081"),
        max_upload_mb=_int(_env("MAX_UPLOAD_MB", default=str(default_mb)), default_mb),
        cobalt_url=_env("COBALT_API_URL", "COBALT_URL"),
        cobalt_key=_env("COBALT_API_KEY"),
        proxy=_env("PROXY_URL", "YTDLP_PROXY"),
        fastsaver_key=_env("FASTSAVER_API_KEY"),
        source_order=order,
        max_parallel=max(1, _int(_env("MAX_PARALLEL", default="3"), 3)),
        method_timeout=max(30, _int(_env("METHOD_TIMEOUT", default="150"), 150)),
        source_explicit=explicit,
        port=_int(_env("PORT", default="10000"), 10000),
        keepalive_url=_env("KEEPALIVE_URL", "SELF_URL", "RENDER_EXTERNAL_URL").rstrip("/"),
        keepalive_interval=max(60, _int(_env("KEEPALIVE_INTERVAL", default="300"), 300)),
        tg_api_id=_int(_env("TG_API_ID", "API_ID"), 0),
        tg_api_hash=_env("TG_API_HASH", "API_HASH"),
        tg_session=_env("TG_SESSION", "SESSION_STRING"),
        kuynavo_bot=_env("KUYNAVO_BOT", default="kuynavobot").lstrip("@"),
        kuynavo_timeout=max(30, _int(_env("KUYNAVO_TIMEOUT", default="90"), 90)),
    )


# ======================================================================
#  MATNLAR
# ======================================================================
# Foydalanuvchiga ko'rsatiladigan matnlar. Admin `text:<kalit>` sozlamasi bilan o'zgartira oladi.


DEFAULTS: dict[str, str] = {
    "start": (
        "👋 Salom, <b>{name}</b>!\n\n"
        "Men video va musiqa yuklovchi botman.\n\n"
        "📥 <b>Video yuklash:</b> Instagram, TikTok, YouTube, Pinterest, Facebook, X, Threads havolasini yuboring.\n"
        "🎧 <b>Musiqa topish:</b> qo'shiq nomi yoki matnini yozing, ovozli xabar / video yuboring.\n\n"
        "ℹ️ Yordam: /help"
    ),
    "downloading": "⏳ Yuklanmoqda...",
    "searching": "🔎 Qidirilmoqda...",
    "recognizing": "🎧 Aniqlanmoqda...",
    "caption": "📥 {bot}",
    "busy": "⏳ Oldingi so'rovingiz hali tugamadi, biroz kuting.",
    "unsupported_link": "❌ Bu havola qo'llab-quvvatlanmaydi.\nInstagram, TikTok, YouTube, Pinterest, Facebook, X yoki Threads havolasini yuboring.",
    "sub_required": "📢 Botdan foydalanish uchun quyidagi kanallarga obuna bo'ling, so'ng «✅ Tekshirish» tugmasini bosing:",
    "err_private": "🔒 Bu post yopiq (private) yoki yosh cheklovi bor, uni yuklab bo'lmaydi.",
    "err_not_found": "❌ Post topilmadi yoki o'chirilgan. Havolani tekshiring.",
    "err_too_large": "📦 Fayl juda katta — Telegram orqali yuborib bo'lmaydi.",
    "err_blocked": (
        "⚠️ Platforma hozir serverimizga yuklashga ruxsat bermayapti.\n"
        "Admin xabardor qilindi, birozdan keyin qayta urinib ko'ring."
    ),
    "err_unsupported": "❌ Bu havoladan media topilmadi.",
    "err_generic": "⚠️ Yuklab bo'lmadi. Havolani tekshiring yoki keyinroq urinib ko'ring.",
    "no_results": "😕 Hech narsa topilmadi. Boshqacha yozib ko'ring.",
    "pick_track": "🎧 <b>Topilgan qo'shiqlar</b> — yuklash uchun raqamni bosing:",
    "recognized": "🎵 <b>{title}</b>\n👤 {artist}",
    "not_recognized": "😕 Qo'shiq aniqlanmadi. Aniqroq / uzunroq (10–20 soniya) parcha yuboring.",
    "file_too_big_tg": "📦 Fayl 20 MB dan katta — Telegram bot uni yuklab ola olmaydi. Qisqaroq parcha yuboring.",
    "limit_reached": "🚫 Bugungi bepul limit ({limit} ta) tugadi.\n💎 Cheksiz foydalanish uchun /premium",
    "top_empty": "Hozircha ro'yxat bo'sh. Qo'shiq aniqlatib ko'ring!",
    "banned": "🚫 Siz botdan foydalana olmaysiz.",
}


class _Safe(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class Texts:
    def __init__(self, db: Any):
        self.db = db
        self._over: dict[str, str] = {}

    async def load(self) -> None:
        rows = await self.db.settings_like("text:")
        self._over = {k[5:]: v for k, v in rows.items()}

    def t(self, key: str, **kw: Any) -> str:
        raw = self._over.get(key) or DEFAULTS.get(key, key)
        try:
            return raw.format_map(_Safe(kw))
        except (ValueError, IndexError):
            return raw


# ======================================================================
#  BAZA (SQLite)
# ======================================================================
# SQLite (standart kutubxona). Barcha chaqiruvlar thread'da bajariladi, bot bloklanmaydi.


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY,
    username TEXT,
    full_name TEXT,
    joined INTEGER,
    last_seen INTEGER,
    banned INTEGER DEFAULT 0,
    active INTEGER DEFAULT 1,
    ref_by INTEGER,
    downloads INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS channels(chat_id INTEGER PRIMARY KEY, title TEXT, link TEXT);
CREATE TABLE IF NOT EXISTS downloads(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER, platform TEXT, ts INTEGER, ok INTEGER, via TEXT, error TEXT
);
CREATE INDEX IF NOT EXISTS ix_dl_ts ON downloads(ts);
CREATE INDEX IF NOT EXISTS ix_dl_user ON downloads(user_id, ts);
CREATE TABLE IF NOT EXISTS tracks(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT, artist TEXT, ts INTEGER, hits INTEGER DEFAULT 1,
    UNIQUE(title, artist)
);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._conn: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ yadro
    async def connect(self) -> None:
        def _open() -> sqlite3.Connection:
            conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(SCHEMA)
            conn.commit()
            return conn

        self._conn = await asyncio.to_thread(_open)

    async def close(self) -> None:
        if self._conn:
            conn, self._conn = self._conn, None
            await asyncio.to_thread(conn.close)

    async def _run(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        assert self._conn is not None, "Database.connect() chaqirilmagan"
        async with self._lock:
            def _call() -> Any:
                try:
                    res = fn(self._conn)
                    self._conn.commit()
                    return res
                except Exception:
                    self._conn.rollback()
                    raise

            return await asyncio.to_thread(_call)

    async def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        return await self._run(lambda c: c.execute(sql, args).fetchall())

    async def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        return await self._run(lambda c: c.execute(sql, args).fetchone())

    async def _exec(self, sql: str, args: tuple = ()) -> int:
        return await self._run(lambda c: c.execute(sql, args).rowcount)

    async def cleanup(self) -> None:
        cut = int(time.time()) - 90 * 86400
        await self._exec("DELETE FROM downloads WHERE ts < ?", (cut,))

    # ------------------------------------------------------------------ sozlamalar
    async def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = await self._one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    async def set_setting(self, key: str, value: str) -> None:
        await self._exec(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    async def del_setting(self, key: str) -> None:
        await self._exec("DELETE FROM settings WHERE key=?", (key,))

    async def settings_like(self, prefix: str) -> dict[str, str]:
        rows = await self._all("SELECT key,value FROM settings WHERE key LIKE ?", (prefix + "%",))
        return {r["key"]: r["value"] for r in rows}

    # ------------------------------------------------------------------ foydalanuvchilar
    async def touch_user(self, user: Any) -> bool:
        """Foydalanuvchini yozadi/yangilaydi. Yangi bo'lsa True qaytaradi."""
        now = int(time.time())
        username = getattr(user, "username", None) or ""
        full = getattr(user, "full_name", None) or ""

        def _do(c: sqlite3.Connection) -> bool:
            cur = c.execute(
                "INSERT OR IGNORE INTO users(id,username,full_name,joined,last_seen) VALUES(?,?,?,?,?)",
                (user.id, username, full, now, now),
            )
            if cur.rowcount == 1:
                return True
            c.execute(
                "UPDATE users SET username=?, full_name=?, last_seen=?, active=1 WHERE id=?",
                (username, full, now, user.id),
            )
            return False

        return await self._run(_do)

    async def get_user(self, uid: int) -> sqlite3.Row | None:
        return await self._one("SELECT * FROM users WHERE id=?", (uid,))

    async def is_banned(self, uid: int) -> bool:
        row = await self._one("SELECT banned FROM users WHERE id=?", (uid,))
        return bool(row and row["banned"])

    async def set_banned(self, uid: int, banned: bool) -> bool:
        return (await self._exec("UPDATE users SET banned=? WHERE id=?", (1 if banned else 0, uid))) > 0

    async def set_active(self, uid: int, active: bool) -> None:
        await self._exec("UPDATE users SET active=? WHERE id=?", (1 if active else 0, uid))

    async def set_ref(self, uid: int, ref_by: int) -> None:
        await self._exec("UPDATE users SET ref_by=? WHERE id=? AND ref_by IS NULL", (ref_by, uid))

    async def ref_count(self, uid: int) -> int:
        row = await self._one("SELECT COUNT(*) AS n FROM users WHERE ref_by=?", (uid,))
        return int(row["n"]) if row else 0

    async def user_ids(self) -> list[int]:
        rows = await self._all("SELECT id FROM users WHERE active=1 AND banned=0")
        return [int(r["id"]) for r in rows]

    # ------------------------------------------------------------------ adminlar / kanallar
    async def admin_ids(self) -> list[int]:
        return [int(r["id"]) for r in await self._all("SELECT id FROM admins")]

    async def add_admin(self, uid: int) -> None:
        await self._exec("INSERT OR IGNORE INTO admins(id) VALUES(?)", (uid,))

    async def del_admin(self, uid: int) -> None:
        await self._exec("DELETE FROM admins WHERE id=?", (uid,))

    async def channels(self) -> list[sqlite3.Row]:
        return await self._all("SELECT chat_id,title,link FROM channels ORDER BY rowid")

    async def add_channel(self, chat_id: int, title: str, link: str) -> None:
        await self._exec(
            "INSERT INTO channels(chat_id,title,link) VALUES(?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, link=excluded.link",
            (chat_id, title, link),
        )

    async def del_channel(self, chat_id: int) -> None:
        await self._exec("DELETE FROM channels WHERE chat_id=?", (chat_id,))

    # ------------------------------------------------------------------ yuklashlar
    async def log_download(self, uid: int, platform: str, ok: bool, via: str = "", error: str = "") -> None:
        now = int(time.time())

        def _do(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT INTO downloads(user_id,platform,ts,ok,via,error) VALUES(?,?,?,?,?,?)",
                (uid, platform, now, 1 if ok else 0, via, error[:500]),
            )
            if ok:
                c.execute("UPDATE users SET downloads=downloads+1 WHERE id=?", (uid,))

        await self._run(_do)

    async def downloads_today(self, uid: int) -> int:
        cut = int(time.time()) - 86400
        row = await self._one("SELECT COUNT(*) AS n FROM downloads WHERE user_id=? AND ok=1 AND ts>=?", (uid, cut))
        return int(row["n"]) if row else 0

    async def stats_summary(self) -> dict[str, Any]:
        now = int(time.time())
        day, week = now - 86400, now - 7 * 86400

        def _do(c: sqlite3.Connection) -> dict[str, Any]:
            def n(sql: str, *a: Any) -> int:
                return int(c.execute(sql, a).fetchone()[0])

            plats = c.execute(
                "SELECT platform, COUNT(*) AS n FROM downloads WHERE ok=1 AND ts>=? "
                "GROUP BY platform ORDER BY n DESC LIMIT 10",
                (week,),
            ).fetchall()
            return {
                "total": n("SELECT COUNT(*) FROM users"),
                "active": n("SELECT COUNT(*) FROM users WHERE active=1 AND banned=0"),
                "new_day": n("SELECT COUNT(*) FROM users WHERE joined>=?", day),
                "new_week": n("SELECT COUNT(*) FROM users WHERE joined>=?", week),
                "online_day": n("SELECT COUNT(*) FROM users WHERE last_seen>=?", day),
                "dl_day": n("SELECT COUNT(*) FROM downloads WHERE ok=1 AND ts>=?", day),
                "dl_total": n("SELECT COUNT(*) FROM downloads WHERE ok=1"),
                "fail_day": n("SELECT COUNT(*) FROM downloads WHERE ok=0 AND ts>=?", day),
                "platforms": [(r["platform"] or "?", int(r["n"])) for r in plats],
            }

        return await self._run(_do)

    # ------------------------------------------------------------------ qo'shiqlar
    async def add_track(self, title: str, artist: str) -> None:
        now = int(time.time())
        await self._exec(
            "INSERT INTO tracks(title,artist,ts) VALUES(?,?,?) "
            "ON CONFLICT(title,artist) DO UPDATE SET hits=hits+1, ts=excluded.ts",
            (title, artist, now),
        )

    async def top_tracks(self, limit: int = 10) -> list[sqlite3.Row]:
        return await self._all("SELECT title,artist,hits FROM tracks ORDER BY hits DESC, ts DESC LIMIT ?", (limit,))

    async def new_tracks(self, limit: int = 10) -> list[sqlite3.Row]:
        return await self._all("SELECT title,artist,hits FROM tracks ORDER BY ts DESC LIMIT ?", (limit,))


# ======================================================================
#  MAJBURIY OBUNA
# ======================================================================
# Majburiy obuna (kanallarga a'zolikni tekshirish).


_OK_TTL = 60  # soniya: a'zo deb tasdiqlangan holat shuncha vaqt eslab qolinadi


class SubService:
    def __init__(self, db: Any):
        self.db = db
        self.broken: set[int] = set()  # bot admin bo'lmagan / topilmagan kanallar
        self._ok: dict[tuple[int, int], float] = {}

    async def enabled(self) -> bool:
        return (await self.db.get_setting("subs_enabled", "0")) == "1"

    async def set_enabled(self, on: bool) -> None:
        await self.db.set_setting("subs_enabled", "1" if on else "0")

    async def missing(self, bot: Any, uid: int, fresh: bool = False) -> list[dict[str, Any]]:
        """Foydalanuvchi a'zo bo'lmagan kanallar ro'yxati."""
        out: list[dict[str, Any]] = []
        now = time.time()
        if len(self._ok) > 20000:
            self._ok.clear()
        for ch in await self.db.channels():
            chat_id = int(ch["chat_id"])
            if not fresh and self._ok.get((uid, chat_id), 0) > now:
                continue
            try:
                member = await bot.get_chat_member(chat_id, uid)
            except Exception as e:  # noqa: BLE001
                # bot kanalda admin emas yoki kanal o'chgan — foydalanuvchini bloklamaymiz
                if chat_id not in self.broken:
                    log.warning("Kanal %s tekshirilmadi: %s", chat_id, e)
                self.broken.add(chat_id)
                continue
            self.broken.discard(chat_id)
            status = str(getattr(member.status, "value", member.status))
            joined = status in ("creator", "administrator", "member") or (
                status == "restricted" and getattr(member, "is_member", True)
            )
            if joined:
                self._ok[(uid, chat_id)] = now + _OK_TTL
            else:
                out.append({"chat_id": chat_id, "title": ch["title"], "link": ch["link"]})
        return out


# ======================================================================
#  MIDDLEWARE
# ======================================================================
# Foydalanuvchini ro'yxatga olish, ban va majburiy obuna tekshiruvi.


class UserMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        app = data.get("app")
        user = data.get("event_from_user")
        if app is None or user is None or user.is_bot:
            return await handler(event, data)

        chat = None
        if isinstance(event, Message):
            chat = event.chat
        elif isinstance(event, CallbackQuery) and event.message is not None:
            chat = event.message.chat
        if chat is not None and chat.type != "private":
            return await handler(event, data)

        data["is_new_user"] = await app.db.touch_user(user)

        if app.is_admin(user.id):
            return await handler(event, data)

        if await app.db.is_banned(user.id):
            await self._say(event, app.texts.t("banned"))
            return None

        if await self._gate(app, event, data):
            return None
        return await handler(event, data)

    async def _gate(self, app: Any, event: Any, data: dict[str, Any]) -> bool:
        """True qaytarsa — hodisa to'xtatiladi (obuna talab qilinadi)."""
        if not await app.subs.enabled():
            return False
        if not await app.db.channels():
            return False
        bot = data["bot"]
        user = data["event_from_user"]
        missing = await app.subs.missing(bot, user.id)
        if not missing:
            return False

        kb = InlineKeyboardBuilder()
        for ch in missing:
            if ch["link"]:
                kb.row(Btn(text=f"📢 {ch['title']}", url=ch["link"]))
        kb.row(Btn(text="✅ Tekshirish", callback_data="sub:check"))
        text = app.texts.t("sub_required")
        if isinstance(event, CallbackQuery):
            await event.answer("📢 Avval kanallarga obuna bo'ling", show_alert=True)
            if event.message is not None:
                try:
                    await event.message.answer(text, reply_markup=kb.as_markup())
                except Exception:  # noqa: BLE001
                    pass
        elif isinstance(event, Message):
            await event.answer(text, reply_markup=kb.as_markup())
        return True

    @staticmethod
    async def _say(event: Any, text: str) -> None:
        try:
            if isinstance(event, Message):
                await event.answer(text)
            elif isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
        except Exception:  # noqa: BLE001
            pass


# ======================================================================
#  APP KONTEKSTI
# ======================================================================
# Umumiy kontekst: handlerlar `app: App` argumenti orqali oladi.


@dataclass
class App:
    cfg: Any
    db: Any
    texts: Any
    media: Any
    shazam: Any
    subs: Any
    bot_username: str = ""
    admins: set[int] = field(default_factory=set)
    _notify_counts: dict[str, int] = field(default_factory=dict)

    async def load_admins(self) -> None:
        self.admins = set(self.cfg.owner_ids) | set(await self.db.admin_ids())

    def all_admins(self) -> list[int]:
        return sorted(self.admins)

    def is_owner(self, uid: int) -> bool:
        return uid in self.cfg.owner_ids

    def is_admin(self, uid: int) -> bool:
        return uid in self.admins

    async def add_admin(self, uid: int) -> None:
        await self.db.add_admin(uid)
        self.admins.add(uid)

    async def remove_admin(self, uid: int) -> None:
        if uid in self.cfg.owner_ids:
            return
        await self.db.del_admin(uid)
        self.admins.discard(uid)

    async def notify_admins(self, bot: Any, key: str, text: str, every: int = 1) -> None:
        """Adminlarga xabar. every=N bo'lsa shu kalitdagi har N-hodisadan faqat bittasi yuboriladi."""
        if len(self._notify_counts) > 5000:
            self._notify_counts.clear()
        n = self._notify_counts.get(key, 0) + 1
        self._notify_counts[key] = n
        if every > 1 and (n - 1) % every:
            return
        for uid in self.all_admins():
            try:
                await bot.send_message(uid, text)
            except Exception:  # noqa: BLE001
                pass


# ======================================================================
#  «/» MENYUSI
# ======================================================================
USER_MENU = [
    BotCommand(command="start", description="🏠 Bosh menyu"),
    BotCommand(command="premium", description="💎 Premium"),
    BotCommand(command="help", description="📥 Qanday yuklash"),
    BotCommand(command="ref", description="🎁 Do'st taklif qilish"),
    BotCommand(command="promo", description="🎟 Promokod"),
    BotCommand(command="rate", description="⭐ Botni baholash"),
    BotCommand(command="contact", description="✉️ Adminga yozish"),
    BotCommand(command="paysupport", description="💳 To'lov yordami"),
]
ADMIN_MENU = [
    BotCommand(command="admin", description="🛠 Admin panel"),
    BotCommand(command="stats", description="📊 Statistika"),
    BotCommand(command="broadcast", description="📣 Reklama"),
    BotCommand(command="channels", description="📡 Kanallar"),
    BotCommand(command="user", description="🔎 User kartochkasi"),
    BotCommand(command="income", description="💰 Daromad (owner)"),
    BotCommand(command="test", description="🧪 Havolani sinash"),
    BotCommand(command="diag", description="🔌 Yuklash manbalari"),
    BotCommand(command="adminhelp", description="📖 Barcha buyruqlar"),
    BotCommand(command="cancel", description="❌ Amalni bekor qilish"),
]
# «/» menyusi. main.py bu ro'yxatlarni joyida almashtiradi (USER_MENU[:] = ...).


DESCRIPTION = (
    "📥 Instagram, TikTok, YouTube, Pinterest, Facebook, X dan video va musiqa yuklovchi bot.\n"
    "🎧 Qo'shiq nomi, ovozli xabar yoki video yuboring — musiqani topib beraman."
)
SHORT_DESCRIPTION = "📥 Video va musiqa yuklovchi · 🎧 Shazam"


async def set_user_commands(bot: Bot) -> None:
    await bot.set_my_commands(list(USER_MENU), scope=BotCommandScopeDefault())


async def set_descriptions(bot: Bot) -> None:
    await bot.set_my_description(DESCRIPTION)
    await bot.set_my_short_description(SHORT_DESCRIPTION)


async def set_admin_commands(bot: Bot, uid: int) -> None:
    try:
        await bot.set_my_commands(
            list(USER_MENU) + list(ADMIN_MENU), scope=BotCommandScopeChat(chat_id=uid)
        )
    except Exception:  # noqa: BLE001  (admin botni hali /start qilmagan bo'lishi mumkin)
        pass


# ======================================================================
#  YUKLASH XIZMATI
# ======================================================================
# Yuklash xizmati. Bitta usulga bog'lanib qolmaydi — zanjir bo'yicha sinaydi:
#
#     cobalt  →  yt-dlp (cookies / proxy bilan)  →  instagram-embed  →  pullik API (FastSaver)
#
# Qaysi usul ishlamasa, keyingisiga o'tadi. Hammasi muvaffaqiyatsiz bo'lsa DownloadFailed
# ko'tariladi va unda har bir usulning aniq sababi bo'ladi (admin /test bilan ko'radi).


URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)

PLATFORM_HOSTS: dict[str, tuple[str, ...]] = {
    "instagram": ("instagram.com", "instagr.am"),
    "tiktok": ("tiktok.com",),
    "youtube": ("youtube.com", "youtu.be", "youtube-nocookie.com"),
    "facebook": ("facebook.com", "fb.watch", "fb.com"),
    "twitter": ("twitter.com", "x.com", "t.co"),
    "pinterest": ("pinterest.com", "pin.it"),
    "snapchat": ("snapchat.com",),
    "threads": ("threads.net", "threads.com"),
    "soundcloud": ("soundcloud.com",),
}
COOKIE_PLATFORMS = ("instagram", "youtube", "tiktok", "facebook", "twitter")
COOKIE_DOMAINS = {
    "instagram": [".instagram.com"],
    "youtube": [".youtube.com", ".google.com"],
    "tiktok": [".tiktok.com"],
    "facebook": [".facebook.com"],
    "twitter": [".x.com", ".twitter.com"],
}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".flv", ".3gp"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".flac"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic"}
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)


# ====================================================================== URL yordamchilari
def extract_url(text: str) -> str | None:
    m = URL_RE.search(text or "")
    return m.group(0).rstrip(").,;!?»>") if m else None


def detect_platform(url: str) -> str | None:
    host = (urlparse(url).netloc or "").lower().split("@")[-1].split(":")[0]
    for plat, hosts in PLATFORM_HOSTS.items():
        for h in hosts:
            if host == h or host.endswith("." + h):
                return plat
    return None


def normalize_url(url: str, platform: str | None) -> str:
    """Kuzatuv parametrlari (utm_source, igsh, si ...) ko'pincha xatoga sabab bo'ladi — tozalaymiz."""
    p = urlparse(url)
    path = p.path or "/"
    if platform == "instagram":
        m = re.match(r"^/(?:[A-Za-z0-9_.]+/)?(reels?|p|tv)/([A-Za-z0-9_-]+)", path)
        if m:
            kind = "reel" if m.group(1).startswith("reel") else m.group(1)
            return f"https://www.instagram.com/{kind}/{m.group(2)}/"
        return f"https://www.instagram.com{path}"
    if platform == "youtube":
        host = p.netloc.lower()
        if host.endswith("youtu.be"):
            vid = path.strip("/").split("/")[0]
            return f"https://www.youtube.com/watch?v={vid}" if vid else url
        m = re.match(r"^/(shorts|live|embed)/([A-Za-z0-9_-]{6,})", path)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(2)}" if m.group(1) != "shorts" else f"https://www.youtube.com/shorts/{m.group(2)}"
        v = parse_qs(p.query).get("v", [""])[0]
        if v:
            return f"https://www.youtube.com/watch?v={v}"
        return url
    if platform == "facebook":
        v = parse_qs(p.query).get("v", [""])[0]
        return f"https://www.facebook.com{path}?v={v}" if v else f"{p.scheme}://{p.netloc}{path}"
    if platform in ("tiktok", "twitter", "threads", "pinterest"):
        return f"{p.scheme}://{p.netloc}{path}"
    return url


def kind_of(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in PHOTO_EXT:
        return "photo"
    if ext in AUDIO_EXT:
        return "audio"
    return "video"


# ====================================================================== ma'lumot turlari
class MethodError(Exception):
    """Bitta usul muvaffaqiyatsiz. reason: private|not_found|too_large|blocked|unsupported|network|config|other"""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


class DownloadFailed(Exception):
    def __init__(self, attempts: list[tuple[str, str, str]]):
        super().__init__("; ".join(f"{m}={r}" for m, r, _ in attempts) or "usul yo'q")
        self.attempts = attempts

    @property
    def reason(self) -> str:
        # embed — eng ishonchsiz usul: uning noaniq natijalari umumiy sababni buzmasin
        rs = [r for m, r, _d in self.attempts if not (m in ("embed", "kuynavo") and r in ("blocked", "network", "other"))]
        for key in ("private", "too_large"):
            if key in rs:
                return key
        real = [r for r in rs if r != "config"]
        if real and all(r == "not_found" for r in real):
            return "not_found"
        if "blocked" in rs or "network" in rs:
            return "blocked"
        if real and all(r == "unsupported" for r in real):
            return "unsupported"
        return "other"

    def summary(self) -> str:
        return "\n".join(f"• {m}: {r} — {d[:160]}" for m, r, d in self.attempts) or "—"


@dataclass
class MediaFile:
    path: Path
    kind: str  # video | audio | photo
    title: str = ""
    performer: str = ""
    duration: int = 0
    width: int = 0
    height: int = 0


@dataclass
class MediaResult:
    files: list[MediaFile]
    via: str
    platform: str
    workdir: Path
    attempts: list[tuple[str, str, str]] = field(default_factory=list)

    def cleanup(self) -> None:
        shutil.rmtree(self.workdir, ignore_errors=True)


@dataclass
class Hit:
    id: str
    title: str
    uploader: str
    duration: int
    url: str
    source: str  # youtube | soundcloud | api

    @property
    def label(self) -> str:
        m, s = divmod(int(self.duration or 0), 60)
        t = f" ({m}:{s:02d})" if self.duration else ""
        who = f" — {self.uploader}" if self.uploader else ""
        return f"{html.escape(self.title)}{html.escape(who)}{t}"


# ====================================================================== xato tasnifi
def classify_text(msg: str) -> str:
    m = (msg or "").lower()
    if any(k in m for k in ("private video", "video is private", "account is private", "this account is private",
                            "protected tweet", "members-only", "members only", "age-restricted", "age restricted",
                            "confirm your age", "error.api.content.video.private", "error.api.content.video.age")):
        return "private"
    if any(k in m for k in ("sign in to confirm", "not a bot", "login required", "log in", "rate-limit", "rate limit",
                            "too many requests", "429", "403", "forbidden", "requested content is not available",
                            "cookies", "checkpoint", "challenge", "error.api.youtube.login", "error.api.fetch.rate",
                            "error.api.rate_exceeded", "error.api.fetch.fail", "error.api.fetch.critical",
                            "decipher", "captcha", "blocked")):
        return "blocked"
    if any(k in m for k in ("unsupported url", "unsupported_url", "service.unsupported", "link.unsupported",
                            "link.invalid", "is not a valid url", "no video in this post", "there is no video")):
        return "unsupported"
    if any(k in m for k in ("too_long", "too large", "larger than", "file is larger")):
        return "too_large"
    if any(k in m for k in ("not found", "404", "unavailable", "not available", "does not exist", "removed", "deleted", "no longer available",
                            "post.unavailable", "video.unavailable", "fetch.empty")):
        return "not_found"
    if any(k in m for k in ("timed out", "timeout", "connection", "network", "name or service", "temporary failure")):
        return "network"
    if "ffmpeg" in m and ("not found" in m or "not installed" in m):
        return "config"
    return "other"


# ====================================================================== @kuynavobot (userbot)
class KuynavoClient:
    """@kuynavobot bilan «odam» sifatida yozishadi (Telethon userbot): havola / matn / ovozni yuboradi,
    kelgan faylni oladi. Bot botga yoza olmaydi, shuning uchun oddiy akkaunt kerak (owner /userbot orqali botning o'zida ulaydi)."""

    def __init__(self, cfg: Any):
        self.cfg = cfg
        self.client: Any = None
        self.entity: Any = None
        self.ready = False
        self.error = "sozlanmagan — owner /userbot orqali kiritadi"
        self._q: asyncio.Queue = asyncio.Queue()
        self._lock = asyncio.Lock()  # bir vaqtda bitta suhbat — javoblar aralashib ketmasligi uchun
        self._media_types: tuple = ()

    @property
    def api_file(self) -> Path:
        return self.cfg.data_dir / "userbot.api.json"

    def _api(self) -> tuple[int, str]:
        if self.cfg.tg_api_id and self.cfg.tg_api_hash:
            return self.cfg.tg_api_id, self.cfg.tg_api_hash
        try:
            d = json.loads(self.api_file.read_text(encoding="utf-8"))
            return int(d.get("api_id") or 0), str(d.get("api_hash") or "")
        except (OSError, ValueError):
            return 0, ""

    @property
    def api_id(self) -> int:
        return self._api()[0]

    @property
    def api_hash(self) -> str:
        return self._api()[1]

    def set_api(self, api_id: int, api_hash: str) -> None:
        """API_ID / API_HASH ni bot ichidan saqlaydi (env berilmagan bo'lsa shu ishlatiladi)."""
        self.api_file.write_text(json.dumps({"api_id": api_id, "api_hash": api_hash}), encoding="utf-8")

    @property
    def configured(self) -> bool:
        return bool(self.api_id and self.api_hash)

    @property
    def session_file(self) -> Path:
        return self.cfg.data_dir / "userbot.session"

    def _load_session(self) -> str:
        if self.cfg.tg_session:
            return self.cfg.tg_session
        try:
            return self.session_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def save_session(self, sess: str) -> None:
        self.session_file.write_text(sess, encoding="utf-8")

    def _import(self) -> tuple[Any, Any, Any]:
        try:
            from telethon import TelegramClient, events
            from telethon.sessions import StringSession
            from telethon.tl.types import MessageMediaDocument, MessageMediaPhoto
        except ImportError as e:
            self.error = "telethon o'rnatilmagan (requirements.txt ga telethon qo'shing)"
            raise RuntimeError(self.error) from e
        self._media_types = (MessageMediaPhoto, MessageMediaDocument)
        return TelegramClient, events, StringSession

    def new_client(self) -> Any:
        """Botning o'zida login qilish uchun yangi (bo'sh) klient."""
        TelegramClient, _events, StringSession = self._import()
        return TelegramClient(StringSession(), self.api_id, self.api_hash)

    async def start(self) -> None:
        if not self.configured:
            self.error = "API_ID / API_HASH kiritilmagan — owner botga /userbot deb yozsin"
            log.info("@%s: API_ID/API_HASH yo'q — bu usul o'chiq", self.cfg.kuynavo_bot)
            return
        sess = self._load_session()
        if not sess:
            self.error = "akkaunt ulanmagan — owner botga /userbot deb yozsin"
            log.info("@%s: sessiya yo'q — owner /userbot orqali ulaydi", self.cfg.kuynavo_bot)
            return
        try:
            TelegramClient, _events, StringSession = self._import()
            client = TelegramClient(StringSession(sess), self.api_id, self.api_hash)
            await client.connect()
            if not await client.is_user_authorized():
                self.error = "sessiya yaroqsiz yoki muddati o'tgan — owner /userbot orqali qaytadan ulasin"
                log.error(self.error)
                await client.disconnect()
                return
            await self.attach(client)
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"[:200]
            log.error("@%s ulanmadi: %s", self.cfg.kuynavo_bot, self.error)

    async def attach(self, client: Any) -> None:
        """Tayyor (avtorizatsiyadan o'tgan) klientni ulaydi: bot topiladi, tinglovchilar qo'yiladi."""
        _TC, events, _SS = self._import()
        if self.client is not None and self.client is not client:
            await self.stop()
        entity = await client.get_entity(self.cfg.kuynavo_bot)
        client.add_event_handler(self._on_msg, events.NewMessage(incoming=True, from_users=entity))
        client.add_event_handler(self._on_msg, events.MessageEdited(incoming=True, from_users=entity))
        try:
            if not await client.get_messages(entity, limit=1):  # birinchi marta — /start
                await client.send_message(entity, "/start")
                await asyncio.sleep(3)
        except Exception:  # noqa: BLE001
            pass
        self.client, self.entity, self.ready, self.error = client, entity, True, ""
        self._drain()
        log.info("@%s userbot tayyor", self.cfg.kuynavo_bot)

    async def logout(self) -> None:
        await self.stop()
        self.client = None
        self.session_file.unlink(missing_ok=True)
        self.error = "akkaunt uzildi — /userbot orqali qaytadan ulang"

    async def stop(self) -> None:
        if self.client:
            with contextlib.suppress(Exception):
                await self.client.disconnect()
        self.ready = False

    async def _on_msg(self, event: Any) -> None:
        self._q.put_nowait(event.message)

    def _drain(self) -> None:
        while not self._q.empty():
            with contextlib.suppress(Exception):
                self._q.get_nowait()

    def _has_media(self, m: Any) -> bool:
        return isinstance(getattr(m, "media", None), self._media_types) and not getattr(m, "sticker", None)

    async def ask(self, workdir: Path, *, text: str | None = None, path: Path | None = None,
                  voice: bool = False) -> tuple[list[MediaFile], list[str]]:
        """Botga yuboradi va javobni kutadi. (fayllar, matnlar) qaytaradi."""
        if not self.ready:
            raise MethodError("config", self.error)
        async with self._lock:
            self._drain()
            try:
                if path is not None:
                    await self.client.send_file(self.entity, str(path), voice_note=voice)
                else:
                    await self.client.send_message(self.entity, text or "")
            except Exception as e:  # noqa: BLE001
                n = type(e).__name__
                raise MethodError("blocked" if "FloodWait" in n else "network", f"{n}: {e}"[:200]) from e
            numbered = path is None and "://" not in (text or "")
            msgs = await self._collect(numbered)
            return await self._save(msgs, workdir)

    async def _collect(self, numbered: bool) -> dict[int, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.cfg.kuynavo_timeout
        msgs: dict[int, Any] = {}
        clicked: set[tuple[int, bytes]] = set()
        sent_num = False
        while True:
            left = deadline - loop.time()
            if left <= 0:
                break
            has_media = any(self._has_media(m) for m in msgs.values())
            if has_media:
                quiet = 4.0
            elif len(clicked) < 3 and self._pending_button(msgs, clicked):
                quiet = 3.0  # natijalar ro'yxati keldi — uzoq kutmaymiz
            elif numbered and not sent_num and self._has_numbered(msgs):
                quiet = 3.0
            else:
                quiet = 25.0 if msgs else 30.0
            try:
                m = await asyncio.wait_for(self._q.get(), timeout=min(quiet, left))
                msgs[m.id] = m
                continue
            except asyncio.TimeoutError:
                pass
            if has_media:
                break
            # sukunat va fayl yo'q: natijalar ro'yxati bo'lsa — birinchisini tanlaymiz
            if len(clicked) < 3 and await self._click_first(msgs, clicked):
                continue
            if numbered and not sent_num and self._has_numbered(msgs):
                sent_num = True
                with contextlib.suppress(Exception):
                    await self.client.send_message(self.entity, "1")
                continue
            if msgs:
                break  # bot gapirdi-yu, fayl bermadi
        return msgs

    @staticmethod
    def _has_numbered(msgs: dict[int, Any]) -> bool:
        return any(re.search(r"(?m)^\s*1[.)]\s", getattr(x, "raw_text", "") or "") for x in msgs.values())

    @staticmethod
    def _pending_button(msgs: dict[int, Any], clicked: set[tuple[int, bytes]]) -> bool:
        for m in msgs.values():
            for row in (getattr(m, "buttons", None) or []):
                for b in row:
                    d = getattr(b, "data", None)
                    if d and (m.id, bytes(d)) not in clicked:
                        return True
        return False

    async def _click_first(self, msgs: dict[int, Any], clicked: set[tuple[int, bytes]]) -> bool:
        for m in sorted(msgs.values(), key=lambda x: x.id, reverse=True):
            for row in (getattr(m, "buttons", None) or []):
                for b in row:
                    data = getattr(b, "data", None)
                    if not data:
                        continue  # havola tugmalari — bosilmaydi
                    key = (m.id, bytes(data))
                    if key in clicked:
                        continue
                    clicked.add(key)
                    try:
                        await asyncio.wait_for(b.click(), 15)
                    except Exception as e:  # noqa: BLE001
                        log.debug("tugma bosilmadi: %s", e)
                    return True
        return False

    async def _save(self, msgs: dict[int, Any], workdir: Path) -> tuple[list[MediaFile], list[str]]:
        ordered = sorted(msgs.values(), key=lambda x: x.id)
        texts = [(getattr(m, "raw_text", "") or "").strip() for m in ordered]
        texts = [t for t in texts if t]
        limit = int(self.cfg.max_upload_mb) * 1024 * 1024
        files: list[MediaFile] = []
        for m in [x for x in ordered if self._has_media(x)][:10]:
            f = getattr(m, "file", None)
            if (getattr(f, "size", 0) or 0) > limit:
                raise MethodError("too_large", f"@{self.cfg.kuynavo_bot} fayli {self.cfg.max_upload_mb} MB dan katta")
            p = await self.client.download_media(m, file=str(workdir / f"kv_{m.id}"))
            if not p:
                continue
            p = Path(p)
            files.append(MediaFile(
                p, kind_of(p), title=str(getattr(f, "title", "") or ""), performer=str(getattr(f, "performer", "") or ""),
                duration=int(getattr(f, "duration", 0) or 0), width=int(getattr(f, "width", 0) or 0),
                height=int(getattr(f, "height", 0) or 0)))
        if any(x.kind == "audio" for x in files) and not any(x.kind == "video" for x in files):
            files = [x for x in files if x.kind != "photo"]  # qo'shiq muqovasini tashlab yuboramiz
        return files, texts


# ====================================================================== asosiy xizmat
class MediaService:
    def __init__(self, cfg: Any, db: Any):
        self.cfg = cfg
        self.db = db
        self._sem = asyncio.Semaphore(cfg.max_parallel)
        self.stats: dict[str, list[int]] = {}  # usul -> [muvaffaqiyat, xato]
        self.last_errors: dict[str, str] = {}
        self.kuynavo = KuynavoClient(cfg)

    async def start_kuynavo(self) -> None:
        await self.kuynavo.start()

    async def stop_kuynavo(self) -> None:
        await self.kuynavo.stop()

    def method_timeout_for(self, name: str) -> float:
        if name == "kuynavo":
            return max(self.cfg.method_timeout, self.cfg.kuynavo_timeout + 90)  # navbat kutish uchun zaxira
        return self.cfg.method_timeout

    # ---------------------------------------------------------------- umumiy
    @property
    def limit_bytes(self) -> int:
        return int(self.cfg.max_upload_mb) * 1024 * 1024

    def new_workdir(self) -> Path:
        d = self.cfg.tmp_dir / uuid.uuid4().hex[:12]
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    async def run(*cmd: str, timeout: float = 300) -> tuple[int, str, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
        except (FileNotFoundError, PermissionError):
            return 127, "", f"{cmd[0]} topilmadi"
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return 124, "", "timeout"
        except FileNotFoundError:
            return 127, "", f"{cmd[0]} topilmadi"
        return proc.returncode or 0, out.decode("utf-8", "ignore"), err.decode("utf-8", "ignore")

    def _count(self, method: str, ok: bool) -> None:
        self.stats.setdefault(method, [0, 0])[0 if ok else 1] += 1

    # ---------------------------------------------------------------- cookies
    def cookie_path(self, platform: str) -> Path:
        return self.cfg.cookies_dir / f"{platform}.txt"

    def has_cookies(self, platform: str) -> bool:
        p = self.cookie_path(platform)
        return p.is_file() and p.stat().st_size > 20

    def delete_cookies(self, platform: str) -> None:
        self.cookie_path(platform).unlink(missing_ok=True)

    def save_cookies(self, platform: str, raw: str) -> int:
        """Netscape matn, JSON (EditThisCookie) yoki 'a=b; c=d' qatorini qabul qiladi. Yozuvlar sonini qaytaradi."""
        if platform not in COOKIE_PLATFORMS:
            raise ValueError("Noma'lum platforma")
        raw = (raw or "").lstrip("﻿").strip()
        if not raw:
            raise ValueError("Bo'sh matn")
        lines: list[str] = []
        if raw[0] in "[{":
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as e:
                raise ValueError(f"JSON o'qilmadi: {e}") from e
            if isinstance(data, dict):
                data = data.get("cookies") or []
            for c in data:
                dom = str(c.get("domain", "")).strip()
                if not dom or not c.get("name"):
                    continue
                exp = int(float(c.get("expirationDate") or c.get("expires") or 0)) if c.get("expirationDate") or c.get("expires") else 0
                lines.append("\t".join([
                    dom, "TRUE" if dom.startswith(".") else "FALSE", c.get("path", "/") or "/",
                    "TRUE" if c.get("secure") else "FALSE", str(max(exp, 0)), str(c["name"]), str(c.get("value", "")),
                ]))
        elif "\t" in raw:
            for ln in raw.splitlines():
                s = ln.rstrip("\r")
                if not s.strip():
                    continue
                if s.startswith("#") and not s.startswith("#HttpOnly_"):
                    continue
                if len(s.split("\t")) >= 7:
                    lines.append(s)
        elif re.search(r"^\S+\s+(?:TRUE|FALSE)\s+/", raw, re.M | re.I):
            # Tab o'rniga bo'shliq bilan nusxalangan Netscape matni
            for ln in raw.splitlines():
                s2 = ln.strip()
                if not s2 or (s2.startswith("#") and not s2.startswith("#HttpOnly_")):
                    continue
                parts = re.split(r"\s+", s2, maxsplit=6)
                if len(parts) == 7:
                    lines.append("\t".join(parts))
        elif "=" in raw:
            # «Cookie:» sarlavhasi ko'rinishi: a=b; c=d
            far = int(time.time()) + 365 * 86400
            for part in raw.replace("Cookie:", "").replace("cookie:", "").split(";"):
                if "=" not in part:
                    continue
                k, v = part.strip().split("=", 1)
                for dom in COOKIE_DOMAINS[platform]:
                    lines.append("\t".join([dom, "TRUE", "/", "TRUE", str(far), k.strip(), v.strip()]))
        if not lines:
            raise ValueError(
                "Cookies o'qilmadi. Netscape formatidagi cookies.txt (brauzer kengaytmasi «Get cookies.txt LOCALLY») yuboring."
            )
        body = "# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n"
        self.cookie_path(platform).write_text(body, encoding="utf-8")
        return len(lines)

    def _cookie_copy(self, platform: str, workdir: Path) -> str | None:
        """yt-dlp cookie faylini qayta yozadi, shuning uchun nusxasi beriladi."""
        if not self.has_cookies(platform):
            return None
        dst = workdir / f"cookies_{platform}.txt"
        shutil.copyfile(self.cookie_path(platform), dst)
        return str(dst)

    # ---------------------------------------------------------------- zanjir
    def _order(self, platform: str, audio: bool) -> list[str]:
        order = [m for m in self.cfg.source_order if m in ("kuynavo", "cobalt", "ytdlp", "embed", "api")]
        for m in ("kuynavo", "cobalt", "ytdlp", "embed", "api"):
            if m not in order:
                order.append(m)
        # Cookies yoki proxy sozlangan bo'lsa yt-dlp ishonchliroq — oldinga
        if "ytdlp" in order and (self.has_cookies(platform) or self.cfg.proxy):
            order.remove("ytdlp")
            order.insert(0, "ytdlp")
        # @kuynavobot ulangan bo'lsa — hamma narsa avval o'sha yerga boradi (SOURCE_ORDER qo'lda berilmagan bo'lsa)
        if "kuynavo" in order and not self.cfg.source_explicit:
            order.remove("kuynavo")
            order.insert(0, "kuynavo")
        return [m for m in order if self._usable(m, platform, audio)]

    def _usable(self, method: str, platform: str, audio: bool) -> bool:
        if method == "kuynavo":
            return self.kuynavo.ready
        if method == "cobalt":
            return bool(self.cfg.cobalt_url)
        if method == "embed":
            return platform == "instagram" and not audio
        if method == "api":
            return bool(self.cfg.fastsaver_key)
        return True

    async def download(self, url: str, *, audio: bool = False, platform: str | None = None) -> MediaResult:
        platform = platform or detect_platform(url) or "other"
        url = normalize_url(url, platform)
        workdir = self.new_workdir()
        attempts: list[tuple[str, str, str]] = []
        async with self._sem:
            for name in self._order(platform, audio):
                t0 = time.time()
                try:
                    fn = getattr(self, f"_m_{name}")
                    files = await asyncio.wait_for(fn(url, platform, audio, workdir), self.method_timeout_for(name))
                    if not files:
                        raise MethodError("other", "bo'sh natija")
                    files = await self._finalize(files, audio)
                    self._count(name, True)
                    log.info("%s OK via %s (%.1fs): %s", platform, name, time.time() - t0, url)
                    return MediaResult(files, via=name, platform=platform, workdir=workdir, attempts=attempts)
                except MethodError as e:
                    attempts.append((name, e.reason, e.detail))
                except asyncio.TimeoutError:
                    attempts.append((name, "network", f"{int(self.method_timeout_for(name))}s ichida tugamadi"))
                except Exception as e:  # noqa: BLE001
                    log.exception("%s usuli kutilmagan xato", name)
                    attempts.append((name, classify_text(str(e)), f"{type(e).__name__}: {e}"))
                self._count(name, False)
                self.last_errors[f"{platform}/{name}"] = f"{attempts[-1][1]}: {attempts[-1][2][:200]}"
                self._purge(workdir)
        shutil.rmtree(workdir, ignore_errors=True)
        log.warning("%s yuklanmadi: %s | %s", platform, url, attempts)
        raise DownloadFailed(attempts)

    @staticmethod
    def _purge(workdir: Path) -> None:
        for f in workdir.iterdir():
            try:
                shutil.rmtree(f) if f.is_dir() else f.unlink()
            except OSError:
                pass

    # ---------------------------------------------------------------- yakuniy ishlov (hajm, format)
    async def probe(self, path: Path) -> dict[str, Any]:
        rc, out, _e = await self.run("ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
                                     "-show_format", str(path), timeout=60)
        if rc != 0:
            return {}
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return {}

    async def _finalize(self, files: list[MediaFile], audio: bool) -> list[MediaFile]:
        done: list[MediaFile] = []
        for f in files:
            if not f.path.exists() or f.path.stat().st_size == 0:
                raise MethodError("other", f"{f.path.name} bo'sh yoki yo'q")
            f.kind = kind_of(f.path)
            if audio and f.kind != "audio":
                f = await self._to_mp3(f)
            elif f.kind == "video":
                f = await self._ensure_h264(f)
            if f.path.stat().st_size > self.limit_bytes:
                raise MethodError("too_large", f"{f.path.stat().st_size // 1048576} MB > {self.cfg.max_upload_mb} MB")
            done.append(f)
        return done

    async def _to_mp3(self, f: MediaFile) -> MediaFile:
        out = f.path.with_suffix(".mp3")
        if out == f.path:
            out = f.path.with_name(f.path.stem + "_a.mp3")
        rc, _o, err = await self.run("ffmpeg", "-y", "-i", str(f.path), "-vn", "-c:a", "libmp3lame", "-b:a", "192k",
                                     str(out), timeout=300)
        if rc != 0 or not out.exists():
            raise MethodError("config" if rc == 127 else "other", f"mp3 ga o'tkazib bo'lmadi: {err[-150:]}")
        f.path.unlink(missing_ok=True)
        info = await self.probe(out)
        f.path, f.kind = out, "audio"
        f.duration = int(float((info.get("format") or {}).get("duration") or f.duration or 0))
        return f

    async def _ensure_h264(self, f: MediaFile) -> MediaFile:
        """Telegram uchun MP4/H.264 + AAC bo'lishi kerak; bo'lmasa qayta kodlaymiz."""
        info = await self.probe(f.path)
        streams = info.get("streams") or []
        v = next((s for s in streams if s.get("codec_type") == "video"), None)
        a = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if v:
            f.width, f.height = int(v.get("width") or 0), int(v.get("height") or 0)
        f.duration = int(float((info.get("format") or {}).get("duration") or f.duration or 0))
        ok = (v is not None and v.get("codec_name") == "h264" and f.path.suffix.lower() in (".mp4", ".m4v", ".mov")
              and (a is None or a.get("codec_name") in ("aac", "mp3")) and v.get("pix_fmt", "yuv420p") == "yuv420p")
        if ok or v is None:
            return f
        out = f.path.with_name(f.path.stem + "_tg.mp4")
        rc, _o, err = await self.run(
            "ffmpeg", "-y", "-i", str(f.path), "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out), timeout=600,
        )
        if rc != 0 or not out.exists():
            log.warning("transcode xatosi: %s", err[-200:])
            return f  # asl fayl bilan urinib ko'ramiz
        f.path.unlink(missing_ok=True)
        f.path = out
        return f

    # ---------------------------------------------------------------- fayl yuklab olish (HTTP)
    async def _fetch_file(self, session: Any, url: str, workdir: Path, name_hint: str | None = None,
                          proxy: str | None = None, headers: dict[str, str] | None = None) -> Path:
        async with session.get(url, proxy=proxy, headers=headers or {"User-Agent": BROWSER_UA}) as r:
            if r.status >= 400:
                raise MethodError(classify_text(str(r.status)) if r.status in (401, 403, 404, 429) else "other",
                                  f"HTTP {r.status} fayl yuklashda")
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            ext = Path(urlparse(name_hint or "").path).suffix.lower() if name_hint else ""
            if not ext:
                ext = Path(urlparse(url).path).suffix.lower()
            if ext not in VIDEO_EXT | AUDIO_EXT | PHOTO_EXT:
                ext = mimetypes.guess_extension(ctype) or ".mp4"
                if ext == ".jpe":
                    ext = ".jpg"
            if ctype.startswith("text/") or ctype == "application/json":
                raise MethodError("other", f"fayl o'rniga {ctype} keldi")
            path = workdir / f"{uuid.uuid4().hex[:8]}{ext}"
            size = 0
            with path.open("wb") as fh:
                async for chunk in r.content.iter_chunked(256 * 1024):
                    size += len(chunk)
                    if size > self.limit_bytes:
                        fh.close()
                        path.unlink(missing_ok=True)
                        raise MethodError("too_large", f">{self.cfg.max_upload_mb} MB")
                    fh.write(chunk)
        if size == 0:
            raise MethodError("other", "bo'sh fayl keldi")
        return path

    @staticmethod
    def _session(total: float) -> Any:
        import aiohttp

        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=total))

    # ================================================================ USUL 0: @kuynavobot
    async def _m_kuynavo(self, url: str, platform: str, audio: bool, workdir: Path) -> list[MediaFile]:
        files, texts = await self.kuynavo.ask(workdir, text=url)
        if files:
            return files
        joined = " | ".join(texts)
        if any(k in joined.lower() for k in ("obuna", "подпис", "subscribe")):
            raise MethodError("config", f"@{self.cfg.kuynavo_bot} majburiy obuna so'rayapti — userbot akkauntini o'sha kanallarga a'zo qiling")
        if texts:
            raise MethodError(classify_text(joined), f"@{self.cfg.kuynavo_bot}: {joined}"[:300])
        raise MethodError("other", f"@{self.cfg.kuynavo_bot} fayl yubormadi")

    async def relay(self, *, text: str | None = None, path: Path | None = None, voice: bool = False) -> MediaResult | None:
        """Matn (qo'shiq nomi) yoki ovoz/video faylni @kuynavobot ga yuboradi. Fayl kelsa MediaResult, bo'lmasa None."""
        if not self.kuynavo.ready:
            return None
        workdir = self.new_workdir()
        t0 = time.time()
        try:
            async with self._sem:
                files, texts = await asyncio.wait_for(
                    self.kuynavo.ask(workdir, text=text, path=path, voice=voice), self.method_timeout_for("kuynavo"))
                if not files:
                    raise MethodError("other", ("; ".join(texts) or "fayl kelmadi")[:200])
                files = await self._finalize(files, False)
            self._count("kuynavo", True)
            log.info("kuynavo relay OK (%.1fs)", time.time() - t0)
            return MediaResult(files, via="kuynavo", platform="kuynavo", workdir=workdir)
        except MethodError as e:
            self.last_errors["relay/kuynavo"] = f"{e.reason}: {e.detail[:200]}"
        except asyncio.TimeoutError:
            self.last_errors["relay/kuynavo"] = "network: vaqt tugadi"
        except Exception as e:  # noqa: BLE001
            log.exception("kuynavo relay xatosi")
            self.last_errors["relay/kuynavo"] = f"{type(e).__name__}: {e}"[:200]
        self._count("kuynavo", False)
        shutil.rmtree(workdir, ignore_errors=True)
        return None

    # ================================================================ USUL 1: cobalt
    @staticmethod
    def _cobalt_reason(code: str) -> str:
        c = code.lower()
        if "auth" in c:
            return "config"
        r = classify_text(c)
        return r if r != "other" else ("not_found" if "content" in c else "other")

    async def _m_cobalt(self, url: str, platform: str, audio: bool, workdir: Path) -> list[MediaFile]:
        base = self.cfg.cobalt_url.rstrip("/")
        headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "NavoBot/2.0"}
        if self.cfg.cobalt_key:
            headers["Authorization"] = f"Api-Key {self.cfg.cobalt_key}"
        qualities = ["720"] if audio else ["720", "360"]
        async with self._session(self.cfg.method_timeout) as s:
            too_big: MethodError | None = None
            for q in qualities:
                body: dict[str, Any] = {"url": url, "filenameStyle": "basic"}
                if audio:
                    body.update(downloadMode="audio", audioFormat="mp3")
                else:
                    body.update(downloadMode="auto", videoQuality=q, youtubeVideoCodec="h264")
                try:
                    async with s.post(base + "/", json=body, headers=headers) as r:
                        try:
                            data = await r.json(content_type=None)
                        except Exception:  # noqa: BLE001
                            raise MethodError("other", f"cobalt javobi JSON emas (HTTP {r.status})") from None
                        http = r.status
                except MethodError:
                    raise
                except Exception as e:  # noqa: BLE001
                    raise MethodError("network", f"cobalt ga ulanib bo'lmadi: {e}") from e
                if http in (401, 403) and not data.get("status"):
                    raise MethodError("config", f"cobalt ruxsat bermadi (HTTP {http}) — COBALT_API_KEY kerak bo'lishi mumkin")
                status = data.get("status")
                if status == "error":
                    code = str((data.get("error") or {}).get("code") or data)
                    raise MethodError(self._cobalt_reason(code), code)
                try:
                    if status in ("tunnel", "redirect"):
                        p = await self._fetch_file(s, data["url"], workdir, data.get("filename"))
                        return [MediaFile(p, kind_of(p), title=Path(data.get("filename") or "").stem)]
                    if status == "picker":
                        files = []
                        for it in (data.get("picker") or [])[:10]:
                            if not it.get("url"):
                                continue
                            p = await self._fetch_file(s, it["url"], workdir, None)
                            files.append(MediaFile(p, kind_of(p)))
                        if not files and data.get("audio"):
                            p = await self._fetch_file(s, data["audio"], workdir, "a.mp3")
                            files.append(MediaFile(p, "audio"))
                        if files:
                            return files
                        raise MethodError("other", "cobalt picker bo'sh")
                except MethodError as e:
                    if e.reason == "too_large" and q != qualities[-1]:
                        too_big = e
                        self._purge(workdir)
                        continue
                    raise
                raise MethodError("other", f"cobalt kutilmagan status: {status}")
            if too_big:
                raise too_big
        raise MethodError("other", "cobalt natija bermadi")

    # ================================================================ USUL 2: yt-dlp
    @staticmethod
    def _import_ytdlp() -> Any:
        try:
            import yt_dlp
        except ImportError as e:
            raise MethodError("config", "yt-dlp o'rnatilmagan") from e
        return yt_dlp

    def ytdlp_version(self) -> str:
        try:
            from yt_dlp.version import __version__

            return __version__
        except Exception:  # noqa: BLE001
            return "o'rnatilmagan"

    async def update_ytdlp(self) -> str:
        """yt-dlp ni (nightly) yangilaydi va xotiradagi modulni tozalaydi."""
        rc, _out, err = await self.run(sys.executable, "-m", "pip", "install", "-U", "--pre",
                                       "--break-system-packages", "yt-dlp[default]", timeout=400)
        if rc != 0:
            # eski pip --break-system-packages ni tanimasa
            rc, _out, err = await self.run(sys.executable, "-m", "pip", "install", "-U", "--pre", "yt-dlp[default]",
                                           timeout=400)
        if rc != 0:
            return f"❌ Yangilanmadi: {err[-300:]}"
        import importlib

        for m in [m for m in sys.modules if m == "yt_dlp" or m.startswith("yt_dlp.")]:
            del sys.modules[m]
        importlib.invalidate_caches()
        return f"✅ yt-dlp: {self.ytdlp_version()}"

    def _ytdlp_opts(self, platform: str, workdir: Path) -> dict[str, Any]:
        o: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "outtmpl": str(workdir / "%(id)s.%(ext)s"),
            "retries": 3,
            "fragment_retries": 3,
            "socket_timeout": 30,
            "restrictfilenames": True,
            "concurrent_fragment_downloads": 4,
            "merge_output_format": "mp4",
            "http_headers": {"User-Agent": BROWSER_UA},
        }
        if self.cfg.proxy:
            o["proxy"] = self.cfg.proxy
        if platform == "youtube" and not shutil.which("deno") and shutil.which("node"):
            o["js_runtimes"] = {"node": {}}  # YouTube challenge uchun JS runtime
        ck = self._cookie_copy(platform, workdir)
        if ck:
            o["cookiefile"] = ck
        return o

    async def _m_ytdlp(self, url: str, platform: str, audio: bool, workdir: Path) -> list[MediaFile]:
        return await asyncio.to_thread(self._ytdlp_sync, url, platform, audio, workdir)

    def _ytdlp_sync(self, url: str, platform: str, audio: bool, workdir: Path) -> list[MediaFile]:
        yt_dlp = self._import_ytdlp()
        opts = self._ytdlp_opts(platform, workdir)
        heights = [None] if audio else [720, 360]
        last_big: MethodError | None = None
        for h in heights:
            o = dict(opts)
            if audio:
                o["format"] = "bestaudio[ext=m4a]/bestaudio/best"
                o["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
            else:
                o["format"] = (f"bv*[height<={h}][vcodec^=avc1]+ba[acodec^=mp4a]/bv*[height<={h}]+ba/"
                               f"b[height<={h}]/bv*+ba/b")
            try:
                with yt_dlp.YoutubeDL(o) as ydl:
                    info = ydl.extract_info(url, download=True)
                    files = self._collect_ytdlp(ydl, info, workdir, audio)
            except MethodError:
                raise
            except Exception as e:  # noqa: BLE001
                msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
                raise MethodError(classify_text(msg), msg.strip().splitlines()[-1][:300] if msg.strip() else type(e).__name__) from e
            if not files:
                raise MethodError("other", "yt-dlp fayl yaratmadi")
            if any(f.path.stat().st_size > self.limit_bytes for f in files) and h and h > 360:
                last_big = MethodError("too_large", f"{h}p hajmi katta, 360p sinaladi")
                self._purge(workdir)
                if opts.get("cookiefile"):
                    opts["cookiefile"] = self._cookie_copy(platform, workdir)
                continue
            return files
        raise last_big or MethodError("too_large", "fayl juda katta")

    def _collect_ytdlp(self, ydl: Any, info: dict[str, Any] | None, workdir: Path, audio: bool) -> list[MediaFile]:
        if not info:
            return []
        entries = info.get("entries")
        items = [e for e in (entries or [info]) if e][:10]
        out: list[MediaFile] = []
        for e in items:
            path: Path | None = None
            rd = e.get("requested_downloads") or []
            if rd and rd[-1].get("filepath"):
                path = Path(rd[-1]["filepath"])
            if path is None or not path.exists():
                try:
                    cand = Path(ydl.prepare_filename(e))
                    if audio:
                        cand = cand.with_suffix(".mp3")
                    path = cand if cand.exists() else None
                except Exception:  # noqa: BLE001
                    path = None
            if path is None:
                continue
            out.append(MediaFile(
                path=path, kind=kind_of(path), title=str(e.get("track") or e.get("title") or ""),
                performer=str(e.get("artist") or e.get("uploader") or e.get("channel") or ""),
                duration=int(e.get("duration") or 0), width=int(e.get("width") or 0), height=int(e.get("height") or 0),
            ))
        if not out:  # zaxira: papkadagi yangi fayllar
            for p in sorted(workdir.iterdir(), key=lambda x: x.stat().st_mtime):
                if p.suffix.lower() in VIDEO_EXT | AUDIO_EXT | PHOTO_EXT:
                    out.append(MediaFile(p, kind_of(p)))
        return out

    # ================================================================ USUL 3: instagram embed (ochiq postlar)
    async def _m_embed(self, url: str, platform: str, audio: bool, workdir: Path) -> list[MediaFile]:
        m = re.search(r"instagram\.com/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", url)
        if not m:
            raise MethodError("unsupported", "post havolasi emas")
        code = m.group(1)
        proxy = self.cfg.proxy or None
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
        async with self._session(60) as s:
            try:
                async with s.get(f"https://www.instagram.com/p/{code}/embed/captioned/", headers=headers, proxy=proxy) as r:
                    if r.status == 404:
                        raise MethodError("not_found", "embed HTTP 404")
                    if r.status != 200:
                        raise MethodError("blocked", f"embed HTTP {r.status}")
                    page = await r.text()
            except MethodError:
                raise
            except Exception as e:  # noqa: BLE001
                raise MethodError("network", str(e)) from e
            media_url = None
            vm = re.search(r'"video_url"\s*:\s*"([^"]+)"', page)
            if vm:
                try:
                    media_url = json.loads('"' + vm.group(1) + '"')
                except json.JSONDecodeError:
                    media_url = vm.group(1).replace("\\u0026", "&").replace("\\/", "/")
            else:
                im = re.search(r'class="EmbeddedMediaImage"[^>]*\ssrc="([^"]+)"', page)
                if im:
                    media_url = html.unescape(im.group(1))
            if not media_url:
                raise MethodError("other", "embed sahifasida media topilmadi (post yopiq yoki format o'zgargan)")
            p = await self._fetch_file(s, media_url, workdir, None, proxy=proxy)
        return [MediaFile(p, kind_of(p))]

    # ================================================================ USUL 4: pullik API (FastSaver)
    async def _m_api(self, url: str, platform: str, audio: bool, workdir: Path) -> list[MediaFile]:
        try:
            from fastsaver import AsyncFastSaver
        except ImportError as e:
            raise MethodError("config", "fastsaver o'rnatilmagan (pip install fastsaver)") from e
        targets: list[tuple[str, str]] = []
        try:
            async with AsyncFastSaver(api_key=self.cfg.fastsaver_key) as client:
                if platform == "youtube":
                    res = await client.youtube.download(url, format="audio" if audio else "720p")
                    targets.append((res.download_url, "audio" if audio else "video"))
                else:
                    res = await client.fetch(url)
                    if getattr(res, "is_album", False) and res.items:
                        targets = [(i.download_url, str(i.type)) for i in res.items[:10] if i.download_url]
                    elif audio and getattr(res, "music", None) and getattr(res.music, "download_url", None):
                        targets = [(res.music.download_url, "audio")]
                    else:
                        targets = [(res.download_url, str(res.type))]
        except MethodError:
            raise
        except Exception as e:  # noqa: BLE001
            name = type(e).__name__
            reason = {"NotFoundError": "not_found", "RateLimitError": "blocked", "InsufficientCreditsError": "config",
                      "AuthenticationError": "config", "ConfigurationError": "config",
                      "RequestTimeoutError": "network", "TransportError": "network"}.get(name) or classify_text(str(e))
            raise MethodError(reason, f"{name}: {e}"[:300]) from e
        targets = [(u, k) for u, k in targets if u]
        if not targets:
            raise MethodError("other", "API havola bermadi")
        files: list[MediaFile] = []
        async with self._session(self.cfg.method_timeout) as s:
            for u, _k in targets:
                p = await self._fetch_file(s, u, workdir, None)
                files.append(MediaFile(p, kind_of(p)))
        return files

    # ================================================================ QIDIRUV (musiqa)
    async def search(self, query: str, n: int = 5) -> list[Hit]:
        query = query.strip()[:200]
        hits: list[Hit] = []
        for prefix, source in (("ytsearch", "youtube"), ("scsearch", "soundcloud")):
            try:
                hits = await asyncio.wait_for(asyncio.to_thread(self._search_sync, f"{prefix}{n + 3}:{query}", source), 60)
            except Exception as e:  # noqa: BLE001
                log.warning("%s qidiruvi xato: %s", source, e)
                hits = []
            if hits:
                return hits[:n]
        if self.cfg.fastsaver_key:
            try:
                from fastsaver import AsyncFastSaver

                async with AsyncFastSaver(api_key=self.cfg.fastsaver_key) as c:
                    res = await c.youtube.search(query)
                    for it in (res.items or [])[:n]:
                        hits.append(Hit(str(it.video_id), str(it.title), "", int(it.duration_seconds or 0),
                                        str(it.url), "api"))
            except Exception as e:  # noqa: BLE001
                log.warning("api qidiruvi xato: %s", e)
        return hits[:n]

    def _search_sync(self, q: str, source: str) -> list[Hit]:
        yt_dlp = self._import_ytdlp()
        o: dict[str, Any] = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True,
                             "socket_timeout": 25, "http_headers": {"User-Agent": BROWSER_UA}}
        if self.cfg.proxy:
            o["proxy"] = self.cfg.proxy
        with yt_dlp.YoutubeDL(o) as ydl:
            info = ydl.extract_info(q, download=False)
        hits: list[Hit] = []
        for e in (info or {}).get("entries") or []:
            if not e:
                continue
            dur = int(e.get("duration") or 0)
            if dur > 1500:  # 25 daqiqadan uzun — musiqa emas
                continue
            url = e.get("webpage_url") or e.get("url") or ""
            if source == "youtube" and e.get("id") and not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={e['id']}"
            if not url.startswith("http"):
                continue
            hits.append(Hit(str(e.get("id") or ""), str(e.get("title") or "?"),
                            str(e.get("uploader") or e.get("channel") or ""), dur, url, source))
        return hits

    async def download_hit(self, hit: Hit) -> MediaResult:
        """Qidiruv natijasini audio qilib yuklaydi. YouTube bloklasa SoundCloud'dan o'sha nomli trekni oladi."""
        try:
            res = await self.download(hit.url, audio=True)
        except DownloadFailed as first:
            if hit.source == "soundcloud":
                raise
            try:
                alt = await asyncio.wait_for(
                    asyncio.to_thread(self._search_sync, f"scsearch3:{hit.title}", "soundcloud"), 45)
            except Exception:  # noqa: BLE001
                alt = []
            if not alt:
                raise first from None
            res = await self.download(alt[0].url, audio=True)
        for f in res.files:
            f.title = hit.title
            f.performer = hit.uploader or f.performer
        return res

    # ================================================================ DIAGNOSTIKA
    async def health(self) -> list[tuple[str, bool, str]]:
        """Jonli tekshiruv: Cobalt javob beryaptimi, API kalit haqiqiymi, ffmpeg/yt-dlp bormi."""
        out: list[tuple[str, bool, str]] = []
        ff = shutil.which("ffmpeg")
        out.append(("ffmpeg", bool(ff), "bor" if ff else "TOPILMADI — video/audio ishlamaydi"))
        out.append(("yt-dlp", self.ytdlp_version() != "o'rnatilmagan", self.ytdlp_version()))
        out.append(("kuynavobot", self.kuynavo.ready,
                    f"@{self.cfg.kuynavo_bot} userbot ulangan" if self.kuynavo.ready else self.kuynavo.error))
        if self.cfg.cobalt_url:
            try:
                async with self._session(15) as s:
                    async with s.get(self.cfg.cobalt_url + "/", headers={"Accept": "application/json", "User-Agent": "NavoBot/2.0"}) as r:
                        txt = await r.text()
                        if r.status == 200 and "cobalt" in txt.lower():
                            try:
                                ver = (json.loads(txt).get("cobalt") or {}).get("version", "?")
                            except Exception:  # noqa: BLE001
                                ver = "?"
                            out.append(("cobalt", True, f"javob beryapti, versiya {ver}"))
                        else:
                            out.append(("cobalt", False, f"HTTP {r.status} — Cobalt servisi yoqilmagan yoki URL xato"))
            except Exception as e:  # noqa: BLE001
                out.append(("cobalt", False, f"ulanib bo'lmadi: {type(e).__name__}: {str(e)[:120]}"))
        else:
            out.append(("cobalt", False, "COBALT_API_URL yo'q"))
        if self.cfg.fastsaver_key:
            try:
                from fastsaver import AsyncFastSaver

                async with AsyncFastSaver(api_key=self.cfg.fastsaver_key) as c:
                    b = await asyncio.wait_for(c.balance(), 20)
                out.append(("api", True, f"kalit to'g'ri · reja={getattr(b, 'plan', '?')} · kredit={getattr(b, 'credits', '?')}"))
            except ImportError:
                out.append(("api", False, "fastsaver paketi o'rnatilmagan (requirements.txt ni tekshiring)"))
            except Exception as e:  # noqa: BLE001
                out.append(("api", False, f"{type(e).__name__}: {str(e)[:140]}"))
        else:
            out.append(("api", False, "FASTSAVER_API_KEY yo'q"))
        return out

    async def diagnose(self, url: str) -> list[tuple[str, bool, str]]:
        """Har bir usulni alohida sinab, natijani qaytaradi (/test uchun)."""
        platform = detect_platform(url) or "other"
        url = normalize_url(url, platform)
        out: list[tuple[str, bool, str]] = []
        for name in ("kuynavo", "cobalt", "ytdlp", "embed", "api"):
            if not self._usable(name, platform, False):
                why = {"kuynavo": f"userbot ulanmagan: {self.kuynavo.error}", "cobalt": "COBALT_API_URL sozlanmagan", "embed": "faqat Instagram uchun",
                       "api": "FASTSAVER_API_KEY sozlanmagan"}.get(name, "")
                out.append((name, False, f"o'tkazib yuborildi — {why}"))
                continue
            workdir = self.new_workdir()
            t0 = time.time()
            try:
                fn = getattr(self, f"_m_{name}")
                files = await asyncio.wait_for(fn(url, platform, False, workdir), self.method_timeout_for(name))
                files = await self._finalize(files, False)
                size = sum(f.path.stat().st_size for f in files) / 1048576
                out.append((name, True, f"{time.time() - t0:.1f}s · {len(files)} fayl · {size:.1f} MB"))
            except MethodError as e:
                out.append((name, False, f"{e.reason} — {e.detail[:200]}"))
            except asyncio.TimeoutError:
                out.append((name, False, "timeout"))
            except Exception as e:  # noqa: BLE001
                out.append((name, False, f"{type(e).__name__}: {str(e)[:200]}"))
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
        return out


# ======================================================================
#  SHAZAM
# ======================================================================
# Musiqa aniqlash (shazamio). Ovoz/video fayldan 20 soniyalik parcha olinadi.


@dataclass
class Track:
    title: str
    artist: str
    cover: str = ""
    url: str = ""

    @property
    def query(self) -> str:
        return f"{self.artist} - {self.title}".strip(" -")


class ShazamService:
    def __init__(self, media: Any):
        self.media = media
        self._sh: Any = None

    async def _clip(self, src: Path) -> Path:
        """Manbadan mono WAV (20 soniya). Video bo'lsa faqat audio olinadi."""
        out = src.with_suffix(".clip.wav")
        rc, _o, err = await self.media.run(
            "ffmpeg", "-y", "-i", str(src), "-vn", "-t", "20", "-ac", "1", "-ar", "44100", str(out), timeout=120
        )
        if rc != 0 or not out.exists():
            raise RuntimeError(f"ffmpeg xatosi: {err[-200:]}")
        return out

    async def recognize(self, path: Path) -> Track | None:
        try:
            from shazamio import Shazam
        except ImportError as e:
            raise RuntimeError("shazamio o'rnatilmagan (requirements.txt ga qo'shing)") from e
        clip = await self._clip(path)
        if self._sh is None:
            self._sh = Shazam()
        fn = getattr(self._sh, "recognize", None) or getattr(self._sh, "recognize_song")
        out = await asyncio.wait_for(fn(str(clip)), timeout=60)
        track = (out or {}).get("track") if isinstance(out, dict) else None
        if not track:
            return None
        images = track.get("images") or {}
        return Track(
            title=str(track.get("title") or "").strip(),
            artist=str(track.get("subtitle") or "").strip(),
            cover=str(images.get("coverart") or ""),
            url=str(track.get("url") or ""),
        )


# ======================================================================
#  ADMIN / OWNER PANELI
# ======================================================================
# Admin / owner paneli: cookies, yuklash manbalari, majburiy obuna, adminlar, reklama.


owner_router = Router(name="owner")

PLATFORM_TITLES = {
    "instagram": "📸 Instagram", "youtube": "▶️ YouTube", "tiktok": "🎵 TikTok",
    "facebook": "📘 Facebook", "twitter": "🐦 X / Twitter",
}


class AdminFilter(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery, app: App) -> bool:
        u = getattr(event, "from_user", None)
        return bool(u and app.is_admin(u.id))


class OwnerFilter(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery, app: App) -> bool:
        u = getattr(event, "from_user", None)
        return bool(u and app.is_owner(u.id))


class St(StatesGroup):
    ub_api = State()
    ub_phone = State()
    ub_code = State()
    ub_pass = State()
    cookies = State()
    add_channel = State()
    add_admin = State()


# ====================================================================== yordamchilar
async def _edit(c: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
    try:
        await c.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            await c.message.answer(text, reply_markup=kb)


def _kb(*rows: list[Btn]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for r in rows:
        b.row(*r)
    return b.as_markup()


BACK_HOME = [Btn(text="⬅️ Ortga", callback_data="adm:home")]


def panel_kb(is_owner: bool) -> InlineKeyboardMarkup:
    rows = [
        [Btn(text="📊 Statistika", callback_data="adm:stats"), Btn(text="🍪 Cookies", callback_data="adm:ck")],
        [Btn(text="🔌 Yuklash manbalari", callback_data="adm:src"), Btn(text="📢 Majburiy obuna", callback_data="adm:subs")],
        [Btn(text="📣 Reklama (broadcast)", callback_data="adm:bc")],
    ]
    if is_owner:
        rows.append([Btn(text="👮 Adminlar", callback_data="adm:adm"), Btn(text="🤖 Userbot", callback_data="adm:ub")])
    return _kb(*rows)


async def stats_text(app: App) -> str:
    s = await app.db.stats_summary()
    plat = "\n".join(f"  • {p}: <b>{n}</b>" for p, n in s["platforms"]) or "  —"
    return (
        "📊 <b>Statistika</b>\n\n"
        f"👥 Jami: <b>{s['total']}</b> (faol: <b>{s['active']}</b>)\n"
        f"🆕 Bugun: <b>{s['new_day']}</b> · 7 kun: <b>{s['new_week']}</b>\n"
        f"🟢 24 soatda faol: <b>{s['online_day']}</b>\n\n"
        f"📥 Yuklashlar: bugun <b>{s['dl_day']}</b> · jami <b>{s['dl_total']}</b>\n"
        f"⚠️ Bugungi xatolar: <b>{s['fail_day']}</b>\n\n🌐 Platformalar (7 kun):\n{plat}"
    )


async def sources_text(app: App) -> str:
    cfg, media = app.cfg, app.media
    try:
        hl = await asyncio.wait_for(media.health(), 45)
    except Exception as e:  # noqa: BLE001
        hl = [("tekshiruv", False, f"{type(e).__name__}: {e}")]
    health = "\n".join(f"{'✅' if ok else '❌'} <b>{n}</b>: {html.escape(d, quote=False)}" for n, ok, d in hl)
    ck = ", ".join(f"{p} {'✅' if media.has_cookies(p) else '—'}" for p in COOKIE_PLATFORMS)
    st = "\n".join(
        f"  • {m}: ✅ {a} · ❌ {b}" for m, (a, b) in sorted(media.stats.items())
    ) or "  — (hali yuklash bo'lmagan)"
    errs = "\n".join(f"  • {html.escape(k)}: <code>{html.escape(v[:110])}</code>" for k, v in list(media.last_errors.items())[-6:]) or "  —"
    return (
        "🔌 <b>Yuklash manbalari</b>\n\n"
        f"🩺 <b>Jonli tekshiruv</b>\n{health}\n\n"
        f"• Cobalt: {'✅ ' + html.escape(cfg.cobalt_url) if cfg.cobalt_url else '⛔️ sozlanmagan (COBALT_API_URL)'}\n"
        f"• yt-dlp: <code>{html.escape(media.ytdlp_version())}</code>\n"
        f"• Proxy: {'✅ sozlangan' if cfg.proxy else '⛔️ yo`q (PROXY_URL)'}\n"
        f"• @{html.escape(cfg.kuynavo_bot)} userbot: {'✅ ulangan' if media.kuynavo.ready else '⛔️ ' + html.escape(media.kuynavo.error)}\n"
        f"• Pullik API (FastSaver): {'✅' if cfg.fastsaver_key else '⛔️ yo`q (FASTSAVER_API_KEY)'}\n"
        f"• Cookies: {ck}\n"
        f"• Tartib: <code>{' → '.join(cfg.source_order)}</code>\n"
        f"• Limit: {cfg.max_upload_mb} MB · parallel: {cfg.max_parallel}\n\n"
        f"📈 Natijalar (ishga tushgandan beri):\n{st}\n\n"
        f"🕓 Oxirgi xatolar:\n{errs}\n\n"
        "🧪 Aniq tekshirish: <code>/test HAVOLA</code>"
    )


# ====================================================================== panel
@owner_router.message(Command("cancel"))
async def cmd_cancel(m: Message, state: FSMContext) -> None:
    cur = await state.get_state()
    await state.clear()
    await m.answer("Bekor qilindi. /admin" if cur else "Bekor qilinadigan amal yo'q.")


@owner_router.message(Command("admin"), AdminFilter())
async def cmd_admin(m: Message, app: App, state: FSMContext) -> None:
    await state.clear()
    await m.answer("🛠 <b>Admin panel</b>", reply_markup=panel_kb(app.is_owner(m.from_user.id)))


@owner_router.callback_query(F.data == "adm:home", AdminFilter())
async def cb_home(c: CallbackQuery, app: App, state: FSMContext) -> None:
    await state.clear()
    await c.answer()
    await _edit(c, "🛠 <b>Admin panel</b>", panel_kb(app.is_owner(c.from_user.id)))


@owner_router.callback_query(F.data == "adm:stats", AdminFilter())
async def cb_stats(c: CallbackQuery, app: App) -> None:
    await c.answer()
    await _edit(c, await stats_text(app), _kb(BACK_HOME))


@owner_router.callback_query(F.data == "adm:bc", AdminFilter())
async def cb_bc(c: CallbackQuery) -> None:
    await c.answer()
    await _edit(c, "📣 <b>Reklama</b>\n\nYubormoqchi bo'lgan xabarni (matn, rasm, video — istalgani) botga yuboring, "
                   "so'ng shu xabarga <b>reply</b> qilib <code>/broadcast</code> deb yozing.", _kb(BACK_HOME))


# ====================================================================== cookies
def _ck_menu(app: App) -> tuple[str, InlineKeyboardMarkup]:
    rows = []
    for p in COOKIE_PLATFORMS:
        mark = "✅" if app.media.has_cookies(p) else "➕"
        rows.append([Btn(text=f"{mark} {PLATFORM_TITLES[p]}", callback_data=f"adm:ck:{p}")])
    rows.append(BACK_HOME)
    text = (
        "🍪 <b>Cookies</b>\n\n"
        "Platforma tanlang va <code>cookies.txt</code> yuboring.\n"
        "⚠️ <b>Muhim:</b> asosiy akkauntingizni ishlatmang — Instagram yuklovchi akkauntlarni cheklashi mumkin. "
        "Alohida (ikkinchi) akkaunt oching.\n\n"
        "Cookies muddati o'tsa, yuklash yana xato beradi — shunda qaytadan yuboring."
    )
    return text, _kb(*rows)


@owner_router.callback_query(F.data == "adm:ck", AdminFilter())
async def cb_ck(c: CallbackQuery, app: App, state: FSMContext) -> None:
    await state.clear()
    await c.answer()
    text, kb = _ck_menu(app)
    await _edit(c, text, kb)


@owner_router.callback_query(F.data.regexp(r"^adm:ck:[a-z]+$"), AdminFilter())
async def cb_ck_pick(c: CallbackQuery, app: App, state: FSMContext) -> None:
    platform = c.data.split(":")[2]
    if platform not in COOKIE_PLATFORMS:
        await c.answer("Noma'lum platforma", show_alert=True)
        return
    await c.answer()
    await state.set_state(St.cookies)
    await state.update_data(platform=platform)
    rows = [[Btn(text="⬅️ Ortga", callback_data="adm:ck")]]
    if app.media.has_cookies(platform):
        rows.insert(0, [Btn(text="🗑 Mavjud cookies'ni o'chirish", callback_data=f"adm:ckdel:{platform}")])
    await _edit(
        c,
        f"📥 <b>{platform}</b> uchun cookies.txt faylini yuboring (yoki matnini yopishtiring).\n\n"
        "Formatlar: Netscape <code>cookies.txt</code>, JSON (EditThisCookie) yoki <code>a=b; c=d</code>.\n"
        "Bekor qilish: /cancel",
        _kb(*rows),
    )


@owner_router.callback_query(F.data.regexp(r"^adm:ckdel:[a-z]+$"), AdminFilter())
async def cb_ck_del(c: CallbackQuery, app: App, state: FSMContext) -> None:
    platform = c.data.split(":")[2]
    if platform in COOKIE_PLATFORMS:
        app.media.delete_cookies(platform)
    await state.clear()
    await c.answer("🗑 O'chirildi")
    text, kb = _ck_menu(app)
    await _edit(c, text, kb)


async def _store_cookies(m: Message, app: App, state: FSMContext, raw: str) -> None:
    platform = (await state.get_data()).get("platform", "instagram")
    try:
        n = app.media.save_cookies(platform, raw)
    except ValueError as e:
        await m.answer(f"❌ {html.escape(str(e))}\n\nQayta yuboring yoki /cancel")
        return
    await state.clear()
    try:
        await m.delete()  # cookies maxfiy — chatdan olib tashlaymiz
    except Exception:  # noqa: BLE001
        pass
    await m.answer(f"✅ {platform} cookies saqlandi ({n} ta yozuv). /admin\n\nSinash: <code>/test HAVOLA</code>")


@owner_router.message(St.cookies, AdminFilter(), F.document)
async def got_cookie_file(m: Message, app: App, state: FSMContext, bot: Bot) -> None:
    doc = m.document
    if doc.file_size and doc.file_size > 2 * 1024 * 1024:
        await m.answer("❌ Fayl juda katta (2 MB dan kichik bo'lishi kerak).")
        return
    buf = io.BytesIO()
    await bot.download(doc, destination=buf)
    await _store_cookies(m, app, state, buf.getvalue().decode("utf-8", "ignore"))


@owner_router.message(St.cookies, AdminFilter(), F.text, ~F.text.startswith("/"))
async def got_cookie_text(m: Message, app: App, state: FSMContext) -> None:
    await _store_cookies(m, app, state, m.text)


# ====================================================================== manbalar / diagnostika
@owner_router.callback_query(F.data == "adm:src", AdminFilter())
async def cb_src(c: CallbackQuery, app: App) -> None:
    await c.answer()
    await _edit(c, await sources_text(app), _kb([Btn(text="🔄 yt-dlp ni yangilash", callback_data="adm:upd")], BACK_HOME))


@owner_router.callback_query(F.data == "adm:upd", AdminFilter())
async def cb_upd(c: CallbackQuery, app: App) -> None:
    await c.answer("⏳ Yangilanmoqda...")
    res = await app.media.update_ytdlp()
    await c.message.answer(res)


@owner_router.message(Command("diag"), AdminFilter())
async def cmd_diag(m: Message, app: App) -> None:
    await m.answer(await sources_text(app))


@owner_router.message(Command("update"), AdminFilter())
async def cmd_update(m: Message, app: App) -> None:
    note = await m.answer("⏳ yt-dlp yangilanmoqda...")
    await note.edit_text(await app.media.update_ytdlp())


@owner_router.message(Command("test"), AdminFilter())
async def cmd_test(m: Message, app: App, command: CommandObject) -> None:
    url = extract_url(command.args or "")
    if not url:
        await m.answer("🧪 Foydalanish: <code>/test https://www.instagram.com/reel/...</code>\n"
                       "Har bir usul alohida sinaladi va aniq sababi ko'rsatiladi.")
        return
    note = await m.answer(f"🧪 Sinalmoqda ({html.escape(detect_platform(url) or 'noma`lum')})... bu 1–3 daqiqa olishi mumkin.")
    rows = await app.media.diagnose(url)
    lines = ["🧪 <b>Natija</b>\n"]
    for name, ok, detail in rows:
        lines.append(f"{'✅' if ok else '❌'} <b>{name}</b> — {html.escape(detail)}")
    ok_any = any(ok for _n, ok, _d in rows)
    lines.append("\n" + ("✅ Kamida bitta usul ishlayapti — bot shu yo'l bilan yuklaydi." if ok_any else
                         "⛔️ Hech bir usul ishlamadi. Yechim: userbot (/userbot), cookies, proxy (PROXY_URL), Cobalt (COBALT_API_URL) "
                         "yoki pullik API (FASTSAVER_API_KEY) qo'shing; /update ham sinab ko'ring."))
    await note.edit_text("\n".join(lines))


# ====================================================================== majburiy obuna
async def _subs_view(app: App) -> tuple[str, InlineKeyboardMarkup]:
    on = await app.subs.enabled()
    chans = await app.db.channels()
    lines = [f"📢 <b>Majburiy obuna</b>: {'✅ yoqilgan' if on else '⛔️ o`chiq'}\n"]
    rows: list[list[Btn]] = []
    for ch in chans:
        warn = " ⚠️ bot admin emas" if ch["chat_id"] in app.subs.broken else ""
        lines.append(f"• {html.escape(ch['title'])}{warn}\n  <code>{ch['chat_id']}</code>")
        rows.append([Btn(text=f"🗑 {ch['title'][:28]}", callback_data=f"adm:chdel:{ch['chat_id']}")])
    if not chans:
        lines.append("Kanal yo'q. «➕ Kanal qo'shish» ni bosing.")
    lines.append("\nℹ️ Bot kanalda <b>admin</b> bo'lishi shart.")
    rows.append([Btn(text="⛔️ O'chirish" if on else "✅ Yoqish", callback_data="adm:subtoggle"),
                 Btn(text="➕ Kanal qo'shish", callback_data="adm:chadd")])
    rows.append(BACK_HOME)
    return "\n".join(lines), _kb(*rows)


@owner_router.callback_query(F.data == "adm:subs", AdminFilter())
async def cb_subs(c: CallbackQuery, app: App, state: FSMContext) -> None:
    await state.clear()
    await c.answer()
    text, kb = await _subs_view(app)
    await _edit(c, text, kb)


@owner_router.callback_query(F.data == "adm:subtoggle", AdminFilter())
async def cb_subtoggle(c: CallbackQuery, app: App) -> None:
    await app.subs.set_enabled(not await app.subs.enabled())
    await c.answer("Saqlandi")
    text, kb = await _subs_view(app)
    await _edit(c, text, kb)


@owner_router.callback_query(F.data.regexp(r"^adm:chdel:-?\d+$"), AdminFilter())
async def cb_chdel(c: CallbackQuery, app: App) -> None:
    await app.db.del_channel(int(c.data.split(":")[2]))
    await c.answer("🗑 O'chirildi")
    text, kb = await _subs_view(app)
    await _edit(c, text, kb)


@owner_router.callback_query(F.data == "adm:chadd", AdminFilter())
async def cb_chadd(c: CallbackQuery, state: FSMContext) -> None:
    await c.answer()
    await state.set_state(St.add_channel)
    await _edit(c, "➕ Kanal <code>@username</code> yoki ID sini yuboring, yoki kanaldan biror xabarni <b>forward</b> qiling.\n"
                   "Avval botni kanalga <b>admin</b> qilib qo'shing.\n\nBekor qilish: /cancel",
                _kb([Btn(text="⬅️ Ortga", callback_data="adm:subs")]))


@owner_router.message(St.add_channel, AdminFilter(), ~F.text.startswith("/"))
async def got_channel(m: Message, app: App, bot: Bot, state: FSMContext) -> None:
    ref: Any = None
    origin = getattr(m, "forward_origin", None)
    if origin is not None and getattr(origin, "chat", None) is not None:
        ref = origin.chat.id
    elif m.text:
        t = m.text.strip().replace("https://t.me/", "@").replace("http://t.me/", "@").replace("t.me/", "@")
        ref = int(t) if t.lstrip("-").isdigit() else (t if t.startswith("@") else "@" + t)
    if ref is None:
        await m.answer("❌ Kanalni aniqlab bo'lmadi. @username, ID yuboring yoki xabar forward qiling.")
        return
    try:
        chat = await bot.get_chat(ref)
        me = await bot.get_chat_member(chat.id, bot.id)
    except Exception as e:  # noqa: BLE001
        await m.answer(f"❌ Kanal topilmadi yoki bot unda yo'q: <code>{html.escape(str(e)[:150])}</code>")
        return
    status = str(getattr(me.status, "value", me.status))
    if status not in ("administrator", "creator"):
        await m.answer("❌ Bot bu kanalda admin emas. Avval botni admin qiling, so'ng qayta yuboring.")
        return
    link = f"https://t.me/{chat.username}" if chat.username else (getattr(chat, "invite_link", None) or "")
    if not link:
        try:
            link = await bot.export_chat_invite_link(chat.id)
        except Exception:  # noqa: BLE001
            link = ""
    await app.db.add_channel(chat.id, chat.title or str(chat.id), link)
    app.subs.broken.discard(chat.id)
    await state.clear()
    await m.answer(f"✅ Qo'shildi: <b>{html.escape(chat.title or str(chat.id))}</b>\n/admin → 📢 Majburiy obuna")


# ====================================================================== adminlar (faqat owner)
async def _adm_view(app: App) -> tuple[str, InlineKeyboardMarkup]:
    lines = ["👮 <b>Adminlar</b>\n"]
    rows: list[list[Btn]] = []
    for uid in app.all_admins():
        owner = app.is_owner(uid)
        lines.append(f"• <code>{uid}</code>{' 👑' if owner else ''}")
        if not owner:
            rows.append([Btn(text=f"🗑 {uid}", callback_data=f"adm:adel:{uid}")])
    rows.append([Btn(text="➕ Admin qo'shish", callback_data="adm:aadd")])
    rows.append(BACK_HOME)
    return "\n".join(lines), _kb(*rows)


@owner_router.callback_query(F.data == "adm:adm", OwnerFilter())
async def cb_adm(c: CallbackQuery, app: App, state: FSMContext) -> None:
    await state.clear()
    await c.answer()
    text, kb = await _adm_view(app)
    await _edit(c, text, kb)


@owner_router.callback_query(F.data.regexp(r"^adm:adel:\d+$"), OwnerFilter())
async def cb_adel(c: CallbackQuery, app: App, bot: Bot) -> None:
    uid = int(c.data.split(":")[2])
    await app.remove_admin(uid)
    try:
        await bot.set_my_commands(list(USER_MENU), scope=BotCommandScopeChat(chat_id=uid))
    except Exception:  # noqa: BLE001
        pass
    await c.answer("🗑 O'chirildi")
    text, kb = await _adm_view(app)
    await _edit(c, text, kb)


@owner_router.callback_query(F.data == "adm:aadd", OwnerFilter())
async def cb_aadd(c: CallbackQuery, state: FSMContext) -> None:
    await c.answer()
    await state.set_state(St.add_admin)
    await _edit(c, "➕ Yangi adminning Telegram ID sini yuboring (u botga /id yozib bilib oladi).\nBekor qilish: /cancel",
                _kb([Btn(text="⬅️ Ortga", callback_data="adm:adm")]))


@owner_router.message(St.add_admin, OwnerFilter(), F.text, ~F.text.startswith("/"))
async def got_admin(m: Message, app: App, bot: Bot, state: FSMContext) -> None:
    t = m.text.strip()
    if not t.isdigit():
        await m.answer("❌ Faqat raqamli ID yuboring yoki /cancel")
        return
    uid = int(t)
    await app.add_admin(uid)
    await set_admin_commands(bot, uid)
    await state.clear()
    await m.answer(f"✅ <code>{uid}</code> admin qilindi. /admin")


# ====================================================================== userbot (@kuynavobot uchun akkaunt)
_ub_login: dict[int, dict[str, Any]] = {}


async def _ub_drop(uid: int) -> None:
    st = _ub_login.pop(uid, None)
    if st:
        with contextlib.suppress(Exception):
            await st["client"].disconnect()


def _ub_view(app: App) -> tuple[str, InlineKeyboardMarkup]:
    k = app.media.kuynavo
    if not k.configured:
        return ("🤖 <b>Userbot</b>\n\n⛔️ Avval <b>API_ID</b> va <b>API_HASH</b> kerak.\n"
                "my.telegram.org → API development tools dan oling, so'ng «🔑 API kiritish» ni bosing."), \
            _kb([Btn(text="🔑 API kiritish", callback_data="adm:ubapi")], BACK_HOME)
    if k.ready:
        return (f"🤖 <b>Userbot</b>: ✅ ulangan\n@{html.escape(app.cfg.kuynavo_bot)} ga shu akkaunt orqali yoziladi.",
                _kb([Btn(text="🔁 Boshqa akkaunt", callback_data="adm:ubstart"),
                     Btn(text="🔑 API almashtirish", callback_data="adm:ubapi")],
                    [Btn(text="🚪 Uzish", callback_data="adm:ubout")], BACK_HOME))
    return (f"🤖 <b>Userbot</b>: ⛔️ ulanmagan\n<code>{html.escape(k.error)}</code>\n\n"
            "⚠️ <b>Alohida (ikkinchi) akkaunt</b> ishlating.",
            _kb([Btn(text="📱 Akkauntni ulash", callback_data="adm:ubstart"),
                 Btn(text="🔑 API almashtirish", callback_data="adm:ubapi")], BACK_HOME))


@owner_router.message(Command("userbot"), OwnerFilter())
async def cmd_userbot(m: Message, app: App, state: FSMContext) -> None:
    await state.clear()
    text, kb = _ub_view(app)
    await m.answer(text, reply_markup=kb)


@owner_router.callback_query(F.data == "adm:ub", OwnerFilter())
async def cb_ub(c: CallbackQuery, app: App, state: FSMContext) -> None:
    await state.clear()
    await c.answer()
    text, kb = _ub_view(app)
    await _edit(c, text, kb)


@owner_router.callback_query(F.data == "adm:ubapi", OwnerFilter())
async def cb_ubapi(c: CallbackQuery, state: FSMContext) -> None:
    await c.answer()
    await state.set_state(St.ub_api)
    await _edit(c, "🔑 <b>API_ID</b> va <b>API_HASH</b> ni bitta xabarda, bo'sh joy bilan yuboring:\n\n"
                   "<code>1234567 0123456789abcdef0123456789abcdef</code>\n\n"
                   "Xabar xavfsizlik uchun o'chiriladi. Bekor qilish: /cancel",
                _kb([Btn(text="⬅️ Ortga", callback_data="adm:ub")]))


@owner_router.message(St.ub_api, OwnerFilter(), F.text, ~F.text.startswith("/"))
async def got_ub_api(m: Message, app: App, state: FSMContext) -> None:
    with contextlib.suppress(Exception):
        await m.delete()  # maxfiy ma'lumot chatda qolmasin
    mi = re.search(r"\b(\d{4,10})\b", m.text)
    mh = re.search(r"\b([0-9a-fA-F]{32})\b", m.text)
    if not mi or not mh:
        await m.answer("❌ O'qilmadi. Format: <code>1234567 0123456789abcdef0123456789abcdef</code> "
                       "(raqam, so'ng 32 belgili hash). Qayta yuboring yoki /cancel")
        return
    app.media.kuynavo.set_api(int(mi.group(1)), mh.group(1).lower())
    await state.set_state(St.ub_phone)
    await m.answer("✅ API saqlandi.\n\n📱 Endi userbot akkauntining <b>telefon raqamini</b> yuboring "
                   "(masalan <code>+998901234567</code>).\nBekor qilish: /cancel")


@owner_router.callback_query(F.data == "adm:ubstart", OwnerFilter())
async def cb_ubstart(c: CallbackQuery, app: App, state: FSMContext) -> None:
    if not app.media.kuynavo.configured:
        await c.answer("Avval API kiriting", show_alert=True)
        return
    await c.answer()
    await _ub_drop(c.from_user.id)
    await state.set_state(St.ub_phone)
    await _edit(c, "📱 Userbot akkauntining <b>telefon raqamini</b> yuboring (masalan <code>+998901234567</code>).\n"
                   "Bekor qilish: /cancel", _kb([Btn(text="⬅️ Ortga", callback_data="adm:ub")]))


@owner_router.callback_query(F.data == "adm:ubout", OwnerFilter())
async def cb_ubout(c: CallbackQuery, app: App) -> None:
    await app.media.kuynavo.logout()
    await c.answer("🚪 Uzildi")
    text, kb = _ub_view(app)
    await _edit(c, text, kb)


@owner_router.message(St.ub_phone, OwnerFilter(), F.text, ~F.text.startswith("/"))
async def got_ub_phone(m: Message, app: App, state: FSMContext) -> None:
    uid = m.from_user.id
    digits = re.sub(r"\D", "", m.text)
    if len(digits) < 8:
        await m.answer("❌ Raqam noto'g'ri. Masalan: <code>+998901234567</code>")
        return
    phone = "+" + digits
    await _ub_drop(uid)
    client: Any = None
    try:
        client = app.media.kuynavo.new_client()
        await client.connect()
        sent = await client.send_code_request(phone)
    except Exception as e:  # noqa: BLE001
        if client is not None:
            with contextlib.suppress(Exception):
                await client.disconnect()
        await m.answer(f"❌ Kod yuborilmadi: <code>{html.escape(type(e).__name__ + ': ' + str(e)[:150])}</code>")
        return
    _ub_login[uid] = {"client": client, "phone": phone, "hash": sent.phone_code_hash}
    await state.set_state(St.ub_code)
    await m.answer("📨 Telegram shu akkauntga kod yubordi.\n\n"
                   "⚠️ Kodni <b>tire bilan</b> yuboring: <code>1-2-3-4-5</code> — oddiy yozsangiz Telegram kodni bekor qiladi.\n"
                   "Bekor qilish: /cancel")


async def _ub_finish(m: Message, app: App, state: FSMContext) -> None:
    uid = m.from_user.id
    st = _ub_login.pop(uid, None)
    await state.clear()
    if not st:
        await m.answer("❌ Sessiya topilmadi. /userbot dan qayta boshlang.")
        return
    client = st["client"]
    try:
        app.media.kuynavo.save_session(client.session.save())
        await app.media.kuynavo.attach(client)
    except Exception as e:  # noqa: BLE001
        await m.answer(f"❌ Ulanmadi: <code>{html.escape(type(e).__name__ + ': ' + str(e)[:150])}</code>")
        return
    await m.answer(f"✅ Userbot ulandi. Endi hamma narsa @{html.escape(app.cfg.kuynavo_bot)} orqali ketadi.\n"
                   "Sinash: <code>/test HAVOLA</code>")


@owner_router.message(St.ub_code, OwnerFilter(), F.text, ~F.text.startswith("/"))
async def got_ub_code(m: Message, app: App, state: FSMContext) -> None:
    uid = m.from_user.id
    st = _ub_login.get(uid)
    with contextlib.suppress(Exception):
        await m.delete()  # kod chatda qolmasin
    if not st:
        await state.clear()
        await m.answer("❌ Sessiya topilmadi. /userbot dan qayta boshlang.")
        return
    code = re.sub(r"\D", "", m.text)
    try:
        await st["client"].sign_in(phone=st["phone"], code=code, phone_code_hash=st["hash"])
    except Exception as e:  # noqa: BLE001
        n = type(e).__name__
        if n == "SessionPasswordNeededError":
            await state.set_state(St.ub_pass)
            await m.answer("🔐 Akkauntda 2 bosqichli parol bor. Parolni yuboring (xabar o'chiriladi).")
            return
        if n == "PhoneCodeInvalidError":
            await m.answer("❌ Kod noto'g'ri. Qayta yuboring: <code>1-2-3-4-5</code>")
            return
        await _ub_drop(uid)
        await state.clear()
        await m.answer(f"❌ <code>{html.escape(n)}</code> — kod eskirgan bo'lishi mumkin. /userbot dan qayta boshlang.")
        return
    await _ub_finish(m, app, state)


@owner_router.message(St.ub_pass, OwnerFilter(), F.text, ~F.text.startswith("/"))
async def got_ub_pass(m: Message, app: App, state: FSMContext) -> None:
    uid = m.from_user.id
    st = _ub_login.get(uid)
    pwd = m.text
    with contextlib.suppress(Exception):
        await m.delete()  # parol chatda qolmasin
    if not st:
        await state.clear()
        await m.answer("❌ Sessiya topilmadi. /userbot dan qayta boshlang.")
        return
    try:
        await st["client"].sign_in(password=pwd)
    except Exception as e:  # noqa: BLE001
        n = type(e).__name__
        if n == "PasswordHashInvalidError":
            await m.answer("❌ Parol noto'g'ri. Qayta yuboring yoki /cancel")
            return
        await _ub_drop(uid)
        await state.clear()
        await m.answer(f"❌ <code>{html.escape(n)}</code>. /userbot dan qayta boshlang.")
        return
    await _ub_finish(m, app, state)


# ====================================================================== ban / limit
@owner_router.message(Command("ban"), AdminFilter())
async def cmd_ban(m: Message, app: App, command: CommandObject) -> None:
    a = (command.args or "").strip()
    if not a.isdigit():
        await m.answer("Foydalanish: <code>/ban ID</code>")
        return
    if app.is_admin(int(a)):
        await m.answer("❌ Adminni ban qilib bo'lmaydi.")
        return
    ok = await app.db.set_banned(int(a), True)
    await m.answer("🚫 Ban qilindi." if ok else "❌ Bunday foydalanuvchi yo'q.")


@owner_router.message(Command("unban"), AdminFilter())
async def cmd_unban(m: Message, app: App, command: CommandObject) -> None:
    a = (command.args or "").strip()
    if not a.isdigit():
        await m.answer("Foydalanish: <code>/unban ID</code>")
        return
    ok = await app.db.set_banned(int(a), False)
    await m.answer("✅ Ban olib tashlandi." if ok else "❌ Bunday foydalanuvchi yo'q.")


@owner_router.message(Command("limit"), OwnerFilter())
async def cmd_limit(m: Message, app: App, command: CommandObject) -> None:
    a = (command.args or "").strip()
    if a.isdigit():
        await app.db.set_setting("daily_limit", a)
    cur = await app.db.get_setting("daily_limit", "0")
    await m.answer(f"📉 Bepul kunlik limit: <b>{'cheksiz' if cur in ('0', '') else cur}</b> ta yuklash\n"
                   "O'zgartirish: <code>/limit 20</code> (0 = cheksiz). Premium foydalanuvchilarga limit qo'llanmaydi.")


# ====================================================================== reklama
async def _broadcast(bot: Bot, app: App, status: Message, from_chat: int, msg_id: int) -> None:
    ids = await app.db.user_ids()
    total, ok, fail, started = len(ids), 0, 0, time.time()

    async def _progress(final: bool = False) -> None:
        head = "✅ <b>Yuborish tugadi</b>" if final else "🚀 <b>Yuborilmoqda...</b>"
        try:
            await status.edit_text(
                f"{head}\n\n📨 Yuborildi: <b>{ok}</b>\n⚠️ Yetmadi: <b>{fail}</b>\n👥 Jami: <b>{total}</b>"
                f"\n⏱ {int(time.time() - started)} soniya"
            )
        except Exception:  # noqa: BLE001
            pass

    for i, uid in enumerate(ids, 1):
        for attempt in (1, 2):
            try:
                await bot.copy_message(uid, from_chat, msg_id)
                ok += 1
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
                if attempt == 1:
                    continue
                fail += 1
            except TelegramForbiddenError:
                fail += 1
                await app.db.set_active(uid, False)
            except Exception:  # noqa: BLE001
                fail += 1
            break
        await asyncio.sleep(0.04)  # ~25 xabar/soniya
        if i % 100 == 0:
            await _progress()
    await _progress(final=True)


# ======================================================================
#  FOYDALANUVCHI TOMONI
# ======================================================================
# Foydalanuvchi tomoni: havola → video, matn → musiqa qidiruv, ovoz/video → Shazam.


user_router = Router(name="user")
user_router.message.filter(F.chat.type == "private")
user_router.callback_query.filter(F.message.chat.type == "private")

TG_DOWNLOAD_LIMIT = 20 * 1024 * 1024  # oddiy Bot API: bot yuklab oladigan fayl chegarasi


# ====================================================================== yordamchilar
class _Store:
    """Callback_data 64 baytdan oshmasligi uchun havola/natijalar xotirada saqlanadi."""

    def __init__(self, cap: int = 1000):
        self._d: OrderedDict[str, Any] = OrderedDict()
        self._cap = cap

    def put(self, value: Any) -> str:
        tok = uuid.uuid4().hex[:10]
        self._d[tok] = value
        while len(self._d) > self._cap:
            self._d.popitem(last=False)
        return tok

    def get(self, tok: str) -> Any:
        return self._d.get(tok)


tokens = _Store()
_busy: set[int] = set()


def _lock(uid: int) -> bool:
    if uid in _busy:
        return False
    _busy.add(uid)
    return True


def _unlock(uid: int) -> None:
    _busy.discard(uid)


@contextlib.asynccontextmanager
async def _action(bot: Bot, chat_id: int, action: ChatAction):
    """Yuklash davomida «yuklanmoqda...» holatini yangilab turadi."""
    async def loop() -> None:
        while True:
            try:
                await bot.send_chat_action(chat_id, action)
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(4)

    t = asyncio.create_task(loop())
    try:
        yield
    finally:
        t.cancel()


async def _safe_edit(msg: Message | None, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
    if msg is None:
        return
    try:
        await msg.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except Exception:  # noqa: BLE001
        pass


async def _safe_delete(msg: Message | None) -> None:
    if msg is None:
        return
    with contextlib.suppress(Exception):
        await msg.delete()


async def _over_limit(app: App, uid: int) -> int | None:
    if app.is_admin(uid):
        return None
    raw = await app.db.get_setting("daily_limit", "0") or "0"
    limit = int(raw) if raw.isdigit() else 0
    if limit <= 0:
        return None
    try:
        until = float(await app.db.get_setting(f"premium:{uid}", "0") or 0)
    except ValueError:
        until = 0.0
    if until > time.time():
        return None
    return limit if await app.db.downloads_today(uid) >= limit else None


def _safe_name(s: str, fallback: str = "audio") -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", s).strip(" .")
    return (s[:80] or fallback)


async def _send_file(target: Message, f: MediaFile, caption: str, kb: InlineKeyboardMarkup | None = None) -> None:
    """Bitta faylni turiga qarab yuboradi; Telegram rad etsa hujjat sifatida yuboradi."""
    try:
        if f.kind == "video":
            await target.answer_video(
                FSInputFile(f.path), caption=caption, duration=f.duration or None, width=f.width or None,
                height=f.height or None, supports_streaming=True, reply_markup=kb)
        elif f.kind == "photo":
            await target.answer_photo(FSInputFile(f.path), caption=caption, reply_markup=kb)
        else:
            name = _safe_name(f"{f.performer} - {f.title}" if f.performer and f.title else (f.title or "audio"))
            await target.answer_audio(
                FSInputFile(f.path, filename=f"{name}{f.path.suffix}"), caption=caption,
                title=(f.title or None), performer=(f.performer or None), duration=f.duration or None)
    except TelegramBadRequest as e:
        log.warning("Telegram %s ni qabul qilmadi (%s), hujjat sifatida yuboriladi", f.kind, e)
        await target.answer_document(FSInputFile(f.path), caption=caption)


async def _send_result(target: Message, app: App, res: MediaResult, mp3_url: str | None = None) -> None:
    caption = app.texts.t("caption", bot=f"@{app.bot_username}") if app.bot_username else ""
    files = res.files
    if len(files) == 1:
        f = files[0]
        kb = None
        if f.kind == "video" and mp3_url:
            kb = InlineKeyboardBuilder().row(Btn(text="🎵 MP3", callback_data=f"mp3:{tokens.put(mp3_url)}")).as_markup()
        await _send_file(target, f, caption, kb)
        return
    visual = [f for f in files if f.kind in ("photo", "video")]
    for i in range(0, len(visual), 10):
        chunk = visual[i:i + 10]
        if len(chunk) == 1:
            await _send_file(target, chunk[0], caption)
            continue
        media = []
        for j, f in enumerate(chunk):
            cap = caption if (i == 0 and j == 0) else None
            if f.kind == "photo":
                media.append(InputMediaPhoto(media=FSInputFile(f.path), caption=cap))
            else:
                media.append(InputMediaVideo(media=FSInputFile(f.path), caption=cap, duration=f.duration or None,
                                             width=f.width or None, height=f.height or None, supports_streaming=True))
        try:
            await target.answer_media_group(media)
        except TelegramBadRequest:
            for f in chunk:
                await _send_file(target, f, caption)
    for f in files:
        if f.kind == "audio":
            await _send_file(target, f, caption)


async def _report_failure(app: App, bot: Bot, uid: int, platform: str, url: str, err: DownloadFailed) -> str:
    """Xatoni bazaga yozadi, kerak bo'lsa adminga xabar beradi. Foydalanuvchi matnini qaytaradi."""
    reason = err.reason
    await app.db.log_download(uid, platform, False, "", err.summary())
    if reason in ("blocked", "other", "unsupported"):
        await app.notify_admins(
            bot, f"dlfail:{platform}",
            f"⚠️ <b>Yuklash xatosi</b> — {html.escape(platform)}\n\n{html.escape(err.summary())}\n\n"
            f"🔗 {html.escape(url)}\n🧪 Sinash: <code>/test {html.escape(url)}</code>",
            every=5,
        )
    key = {"private": "err_private", "not_found": "err_not_found", "too_large": "err_too_large",
           "blocked": "err_blocked", "unsupported": "err_unsupported"}.get(reason, "err_generic")
    return app.texts.t(key)


# ====================================================================== /start, obuna, /top, /new
@user_router.message(CommandStart())
async def cmd_start(m: Message, app: App, bot: Bot, command: CommandObject, is_new_user: bool = False) -> None:
    args = (command.args or "").strip()
    if is_new_user and args.startswith("ref_") and args[4:].isdigit():
        ref = int(args[4:])
        if ref != m.from_user.id and await app.db.get_user(ref):
            await app.db.set_ref(m.from_user.id, ref)
            with contextlib.suppress(Exception):
                await bot.send_message(ref, "🎉 Sizning havolangiz orqali yangi foydalanuvchi qo'shildi!")
    await m.answer(app.texts.t("start", name=html.escape(m.from_user.first_name or "do'st")))


@user_router.callback_query(F.data == "sub:check")
async def cb_sub_check(c: CallbackQuery, app: App, bot: Bot) -> None:
    if await app.subs.missing(bot, c.from_user.id, fresh=True):
        await c.answer("❌ Hali hamma kanalga obuna bo'lmadingiz", show_alert=True)
        return
    await c.answer("✅ Rahmat!")
    await _safe_delete(c.message)
    if c.message:
        await c.message.answer(app.texts.t("start", name=html.escape(c.from_user.first_name or "do'st")))


async def _tracks_list(m: Message, app: App, title: str, rows: list[Any]) -> None:
    if not rows:
        await m.answer(app.texts.t("top_empty"))
        return
    lines = [f"<b>{title}</b>\n"]
    kb = InlineKeyboardBuilder()
    btns = []
    for i, r in enumerate(rows, 1):
        name = f"{r['artist']} — {r['title']}" if r["artist"] else r["title"]
        lines.append(f"{i}. {html.escape(name)}")
        btns.append(Btn(text=str(i), callback_data=f"dq:{tokens.put(name)}"))
    for i in range(0, len(btns), 5):
        kb.row(*btns[i:i + 5])
    await m.answer("\n".join(lines) + "\n\n⬇️ Yuklash uchun raqamni bosing", reply_markup=kb.as_markup())


@user_router.message(Command("top"))
async def cmd_top(m: Message, app: App) -> None:
    await _tracks_list(m, app, "🔥 Mashhur qo'shiqlar", await app.db.top_tracks(10))


@user_router.message(Command("new"))
async def cmd_new(m: Message, app: App) -> None:
    await _tracks_list(m, app, "🆕 Yangi aniqlanganlar", await app.db.new_tracks(10))


# ====================================================================== havola → video
@user_router.message(F.text, F.text.contains("://"), ~F.text.startswith("/"))
async def on_link(m: Message, app: App, bot: Bot) -> None:
    url = extract_url(m.text)
    platform = detect_platform(url) if url else None
    if not url or (not platform and not app.media.kuynavo.ready):
        await m.answer(app.texts.t("unsupported_link"))
        return
    platform = platform or "other"  # noma'lum sayt — baribir @kuynavobot ga uzatib ko'ramiz
    uid = m.from_user.id
    lim = await _over_limit(app, uid)
    if lim:
        await m.answer(app.texts.t("limit_reached", limit=lim))
        return
    if not _lock(uid):
        await m.answer(app.texts.t("busy"))
        return
    status = await m.answer(app.texts.t("downloading"))
    audio = platform == "soundcloud"
    try:
        async with _action(bot, m.chat.id, ChatAction.UPLOAD_VIDEO):
            try:
                res = await app.media.download(url, platform=platform, audio=audio)
            except DownloadFailed as e:
                await _safe_edit(status, await _report_failure(app, bot, uid, platform, url, e))
                return
            try:
                await _send_result(m, app, res, mp3_url=None if audio else url)
                await app.db.log_download(uid, platform, True, res.via)
            finally:
                res.cleanup()
        await _safe_delete(status)
    except Exception as e:  # noqa: BLE001
        log.exception("on_link xatosi")
        await app.db.log_download(uid, platform, False, "", f"{type(e).__name__}: {e}")
        await _safe_edit(status, app.texts.t("err_generic"))
    finally:
        _unlock(uid)


@user_router.callback_query(F.data.startswith("mp3:"))
async def cb_mp3(c: CallbackQuery, app: App, bot: Bot) -> None:
    url = tokens.get(c.data[4:])
    if not url:
        await c.answer("Havola eskirgan — qayta yuboring", show_alert=True)
        return
    uid = c.from_user.id
    if not _lock(uid):
        await c.answer(app.texts.t("busy"), show_alert=True)
        return
    await c.answer("⏳ MP3 tayyorlanmoqda...")
    status = await c.message.answer("⏳ MP3 tayyorlanmoqda...")
    platform = detect_platform(url) or "other"
    try:
        async with _action(bot, c.message.chat.id, ChatAction.UPLOAD_VOICE):
            try:
                res = await app.media.download(url, platform=platform, audio=True)
            except DownloadFailed as e:
                await _safe_edit(status, await _report_failure(app, bot, uid, platform, url, e))
                return
            try:
                await _send_result(c.message, app, res)
                await app.db.log_download(uid, platform, True, res.via)
            finally:
                res.cleanup()
        await _safe_delete(status)
    except Exception:  # noqa: BLE001
        log.exception("cb_mp3 xatosi")
        await _safe_edit(status, app.texts.t("err_generic"))
    finally:
        _unlock(uid)


# ====================================================================== matn → musiqa qidiruv
@user_router.message(F.text, ~F.text.startswith("/"))
async def on_text(m: Message, app: App, bot: Bot) -> None:
    q = (m.text or "").strip()[:200]
    if len(q) < 2:
        return
    uid = m.from_user.id
    if not _lock(uid):
        await m.answer(app.texts.t("busy"))
        return
    status = await m.answer(app.texts.t("searching"))
    hits: list[Hit] = []
    try:
        # 1) matnni @kuynavobot ga yuboramiz, fayl kelsa darhol beramiz
        if app.media.kuynavo.ready and not await _over_limit(app, uid):
            try:
                async with _action(bot, m.chat.id, ChatAction.UPLOAD_VOICE):
                    res = await app.media.relay(text=q)
                    if res:
                        try:
                            await _send_result(m, app, res)
                            await app.db.log_download(uid, "kuynavo", True, res.via)
                        finally:
                            res.cleanup()
                if res:
                    await _safe_delete(status)
                    return
            except Exception:  # noqa: BLE001
                log.exception("kuynavo matn xatosi")
        # 2) zaxira: yt-dlp qidiruvi (ro'yxat bilan)
        hits = await app.media.search(q, 5)
    except Exception:  # noqa: BLE001
        log.exception("qidiruv xatosi")
        hits = []
    finally:
        _unlock(uid)
    if not hits:
        await _safe_edit(status, app.texts.t("no_results"))
        return
    tok = tokens.put(hits)
    lines = [app.texts.t("pick_track"), ""] + [f"{i}. {h.label}" for i, h in enumerate(hits, 1)]
    kb = InlineKeyboardBuilder()
    kb.row(*[Btn(text=str(i), callback_data=f"ys:{tok}:{i - 1}") for i in range(1, len(hits) + 1)])
    await _safe_edit(status, "\n".join(lines), kb.as_markup())


async def _deliver_hit(c: CallbackQuery, app: App, bot: Bot, hit: Hit) -> None:
    uid = c.from_user.id
    lim = await _over_limit(app, uid)
    if lim:
        await c.answer(app.texts.t("limit_reached", limit=lim), show_alert=True)
        return
    if not _lock(uid):
        await c.answer(app.texts.t("busy"), show_alert=True)
        return
    await c.answer("⏳ Yuklanmoqda...")
    status = await c.message.answer(f"⏳ {html.escape(hit.title[:70])}")
    try:
        async with _action(bot, c.message.chat.id, ChatAction.UPLOAD_VOICE):
            try:
                res = await app.media.download_hit(hit)
            except DownloadFailed as e:
                await _safe_edit(status, await _report_failure(app, bot, uid, hit.source, hit.url, e))
                return
            try:
                await _send_result(c.message, app, res)
                await app.db.log_download(uid, hit.source, True, res.via)
            finally:
                res.cleanup()
        await _safe_delete(status)
    except Exception:  # noqa: BLE001
        log.exception("_deliver_hit xatosi")
        await _safe_edit(status, app.texts.t("err_generic"))
    finally:
        _unlock(uid)


@user_router.callback_query(F.data.regexp(r"^ys:[0-9a-f]{10}:\d$"))
async def cb_pick(c: CallbackQuery, app: App, bot: Bot) -> None:
    _p, tok, idx = c.data.split(":")
    hits = tokens.get(tok)
    if not hits or int(idx) >= len(hits):
        await c.answer("Ro'yxat eskirgan — qayta qidiring", show_alert=True)
        return
    await _deliver_hit(c, app, bot, hits[int(idx)])


@user_router.callback_query(F.data.regexp(r"^dq:[0-9a-f]{10}$"))
async def cb_dq(c: CallbackQuery, app: App, bot: Bot) -> None:
    q = tokens.get(c.data[3:])
    if not q:
        await c.answer("Ro'yxat eskirgan — qayta urinib ko'ring", show_alert=True)
        return
    await c.answer("🔎 Qidirilmoqda...")
    try:
        hits = await app.media.search(q, 3)
    except Exception:  # noqa: BLE001
        hits = []
    if not hits:
        await c.message.answer(app.texts.t("no_results"))
        return
    await _deliver_hit(c, app, bot, hits[0])


# ====================================================================== ovoz / video → Shazam
@user_router.message(F.voice | F.audio | F.video | F.video_note)
async def on_media(m: Message, app: App, bot: Bot) -> None:
    obj = m.voice or m.audio or m.video or m.video_note
    if obj is None:
        return
    if (getattr(obj, "file_size", 0) or 0) > TG_DOWNLOAD_LIMIT and not app.cfg.local_api:
        await m.answer(app.texts.t("file_too_big_tg"))
        return
    uid = m.from_user.id
    if not _lock(uid):
        await m.answer(app.texts.t("busy"))
        return
    status = await m.answer(app.texts.t("recognizing"))
    workdir = app.media.new_workdir()
    track = None
    failed = False
    if m.voice:
        ext = ".ogg"
    elif m.audio:
        ext = Path(m.audio.file_name or "").suffix or ".mp3"
    else:
        ext = ".mp4"
    try:
        async with _action(bot, m.chat.id, ChatAction.TYPING):
            src = workdir / f"in_{obj.file_unique_id}{ext}"
            await bot.download(obj, destination=src)
            # 1) ovoz/videoni @kuynavobot ga yuboramiz — fayl (qo'shiq) kelsa darhol beramiz
            if app.media.kuynavo.ready and not await _over_limit(app, uid):
                res = await app.media.relay(path=src, voice=bool(m.voice))
                if res:
                    try:
                        await _send_result(m, app, res)
                        await app.db.log_download(uid, "kuynavo", True, res.via)
                    finally:
                        res.cleanup()
                    await _safe_delete(status)
                    return
            # 2) zaxira: Shazam
            track = await app.shazam.recognize(src)
    except Exception as e:  # noqa: BLE001
        failed = True
        log.exception("Shazam xatosi")
        await app.notify_admins(bot, "shazam_err", f"⚠️ Shazam xatosi: <code>{html.escape(str(e)[:300])}</code>", every=10)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        _unlock(uid)
    if failed:
        await _safe_edit(status, app.texts.t("err_generic"))
        return
    if not track or not track.title:
        await _safe_edit(status, app.texts.t("not_recognized"))
        return
    await app.db.add_track(track.title, track.artist)
    kb = InlineKeyboardBuilder()
    kb.row(Btn(text="⬇️ Yuklab olish", callback_data=f"dq:{tokens.put(track.query)}"))
    if track.url.startswith("http"):
        kb.row(Btn(text="🔗 Shazam", url=track.url))
    text = app.texts.t("recognized", title=html.escape(track.title), artist=html.escape(track.artist or "—"))
    sent = False
    if track.cover.startswith("http"):
        try:
            await m.answer_photo(track.cover, caption=text, reply_markup=kb.as_markup())
            sent = True
        except Exception:  # noqa: BLE001
            sent = False
    if not sent:
        await m.answer(text, reply_markup=kb.as_markup())
    await _safe_delete(status)


# ======================================================================
#  ASOSIY
# ======================================================================


FREE_COMMANDS = {"/start", "/id", "/help", "/contact", "/paysupport", "/premium"}


class Gate(UserMiddleware):
    """Majburiy obuna: yordam/aloqa buyruqlari obunasiz ham ishlaydi."""

    async def _gate(self, app: App, event: Any, data: dict[str, Any]) -> bool:
        if isinstance(event, Message) and event.text:
            cmd = event.text.split(maxsplit=1)[0].split("@")[0].lower()
            if cmd in FREE_COMMANDS:
                return False
        if isinstance(event, CallbackQuery) and (event.data or "").startswith(("rt:", "sub:")):
            return False
        return await super()._gate(app, event, data)


# =====================================================================
#  QO'SHIMCHA BUYRUQLAR
# =====================================================================
extras = Router(name="extras")
_tasks: set[asyncio.Task] = set()
_promo_lock = asyncio.Lock()

DEFAULT_HELP = (
    "📥 <b>Qanday yuklash?</b>\n\n"
    "Havolani yuboring — bot video/audioni yuklab beradi:\n"
    "• Instagram, TikTok, YouTube, Snapchat, Pinterest, Threads, Facebook, X\n\n"
    "🎧 <b>Musiqa topish:</b> qo'shiq nomi, matni, ovozli xabar, video yoki video xabar yuboring.\n\n"
    "📌 /top — mashhur qo'shiqlar · /new — yangilari\n"
    "📌 /premium · /ref · /promo · /rate · /contact"
)
DEFAULT_PREMIUM = (
    "💎 <b>Premium</b>\n\nReklamasiz, limitsiz va tezkor yuklash.\n"
    "Sotib olish uchun adminga yozing: /contact"
)
DEFAULT_PAY = (
    "💳 <b>To'lov yordami</b>\n\nTo'lov bilan muammo bo'lsa, quyidagicha yozing:\n"
    "<code>/paysupport muammo tavsifi</code>\nAdmin tez orada javob beradi."
)


async def _get(app: App, key: str, default: str = "") -> str:
    v = await app.db.get_setting(key, default)
    return v if v is not None else default


async def _num(app: App, key: str) -> float:
    try:
        return float(await _get(app, key, "0") or 0)
    except ValueError:
        return 0.0


async def _to_admins(bot: Bot, app: App, text: str) -> int:
    n = 0
    for uid in app.all_admins():
        try:
            await bot.send_message(uid, text)
            n += 1
        except Exception:  # noqa: BLE001
            pass
    return n


def _who(m: Message) -> str:
    u = m.from_user
    uname = f" @{u.username}" if u.username else ""
    return f"{html.escape(u.full_name)}{uname} (<code>{u.id}</code>)"


# ---------------------------------------------------------------- foydalanuvchi
@extras.message(Command("id"))
async def cmd_id(m: Message) -> None:
    await m.answer(f"🆔 Sizning ID: <code>{m.from_user.id}</code>")


@extras.message(Command("help"))
async def cmd_help(m: Message, app: App) -> None:
    await m.answer(await _get(app, "help_text", DEFAULT_HELP))


@extras.message(Command("premium"))
async def cmd_premium(m: Message, app: App) -> None:
    text = await _get(app, "premium_text", DEFAULT_PREMIUM)
    until = await _num(app, f"premium:{m.from_user.id}")
    if until > time.time():
        left = int((until - time.time()) // 86400) + 1
        text = f"✅ <b>Sizda Premium faol</b> — yana ~{left} kun.\n\n" + text
    await m.answer(text)


@extras.message(Command("ref"))
async def cmd_ref(m: Message, app: App) -> None:
    link = f"https://t.me/{app.bot_username}?start=ref_{m.from_user.id}"
    await m.answer(
        "🎁 <b>Do'st taklif qilish</b>\n\nSizning shaxsiy havolangiz:\n"
        f"<code>{link}</code>\n\nDo'stlaringizga yuboring — ular shu havola orqali botga kirsin."
    )


@extras.message(Command("promo"))
async def cmd_promo(m: Message, app: App, command: CommandObject) -> None:
    code = (command.args or "").strip().upper()
    if not code:
        await m.answer("🎟 Promokodni shunday yuboring:\n<code>/promo KOD</code>")
        return
    uid = m.from_user.id
    async with _promo_lock:
        raw = await _get(app, f"promo:{code}")
        if not raw:
            await m.answer("❌ Bunday promokod yo'q.")
            return
        if await _get(app, f"promo_used:{uid}:{code}"):
            await m.answer("⚠️ Bu promokodni allaqachon ishlatgansiz.")
            return
        try:
            days_s, left_s = raw.split("|")
            days, left = int(days_s), int(left_s)
        except ValueError:
            await m.answer("❌ Promokod buzilgan, adminga xabar bering.")
            return
        if left <= 0:
            await m.answer("❌ Bu promokod tugagan.")
            return
        base = max(await _num(app, f"premium:{uid}"), time.time())
        await app.db.set_setting(f"premium:{uid}", str(base + days * 86400))
        await app.db.set_setting(f"promo:{code}", f"{days}|{left - 1}")
        await app.db.set_setting(f"promo_used:{uid}:{code}", "1")
    await m.answer(f"✅ Promokod qabul qilindi! 💎 Premium: +{days} kun.")


@extras.message(Command("rate"))
async def cmd_rate(m: Message) -> None:
    b = InlineKeyboardBuilder()
    b.row(*[Btn(text="⭐" * i, callback_data=f"rt:{i}") for i in (1, 2, 3)])
    b.row(*[Btn(text="⭐" * i, callback_data=f"rt:{i}") for i in (4, 5)])
    await m.answer("⭐ Botimizni baholang:", reply_markup=b.as_markup())


@extras.callback_query(F.data.regexp(r"^rt:[1-5]$"))
async def cb_rate(c: CallbackQuery, app: App, bot: Bot) -> None:
    n = int(c.data.split(":")[1])
    await app.db.set_setting(f"rate:{c.from_user.id}", str(n))
    await c.answer("Rahmat! ❤️")
    try:
        await c.message.edit_text(f"Rahmat! Bahoyingiz: {'⭐' * n}")
    except Exception:  # noqa: BLE001
        pass
    await app.notify_admins(bot, f"rate:{c.from_user.id}",
                            f"⭐ Yangi baho: <b>{n}/5</b> — {html.escape(c.from_user.full_name)} "
                            f"(<code>{c.from_user.id}</code>)", every=1)


async def _support(m: Message, app: App, bot: Bot, command: CommandObject, tag: str, empty: str) -> None:
    text = (command.args or "").strip()
    if not text:
        await m.answer(empty)
        return
    sent = await _to_admins(bot, app, f"{tag} {_who(m)}\n\n{html.escape(text[:3000])}\n\n"
                                      f"↩️ Javob: <code>/reply {m.from_user.id} matn</code>")
    await m.answer("✅ Xabaringiz adminga yuborildi." if sent else "⚠️ Hozir adminlarga yetkazib bo'lmadi, keyinroq urinib ko'ring.")


@extras.message(Command("contact"))
async def cmd_contact(m: Message, app: App, bot: Bot, command: CommandObject) -> None:
    uname = await _get(app, "contact_username")
    empty = "✉️ <b>Adminga yozish</b>\n\n<code>/contact xabaringiz</code>"
    if uname:
        empty += f"\n\nYoki to'g'ridan-to'g'ri: {html.escape(uname)}"
    await _support(m, app, bot, command, "✉️", empty)


@extras.message(Command("paysupport"))
async def cmd_paysupport(m: Message, app: App, bot: Bot, command: CommandObject) -> None:
    await _support(m, app, bot, command, "💳 <b>To'lov</b>", await _get(app, "pay_text", DEFAULT_PAY))


# ---------------------------------------------------------------- admin
@extras.message(Command("adminhelp"), AdminFilter())
async def cmd_adminhelp(m: Message, app: App) -> None:
    text = (
        "📖 <b>Admin buyruqlari</b>\n\n"
        "/admin — panel\n/stats — statistika\n"
        "/broadcast — xabarga <b>reply</b> qilib yozing, hammaga yuboriladi\n"
        "/channels — majburiy obuna kanallari\n/user <code>ID</code> — foydalanuvchi kartochkasi\n"
        "/reply <code>ID matn</code> — foydalanuvchiga javob\n"
        "/addpromo <code>KOD KUN SONI</code> — promokod yaratish\n"
        "/test <code>HAVOLA</code> — har bir yuklash usulini alohida sinash\n"
        "/diag — yuklash manbalari holati · /update — yt-dlp yangilash\n"
        "/ban <code>ID</code> · /unban <code>ID</code> — bloklash\n/cancel — bekor qilish"
    )
    if app.is_owner(m.from_user.id):
        text += (
            "\n\n👑 <b>Owner</b>\n/income — daromad · <code>/income add SUMMA</code>\n"
            "/set <code>kalit qiymat</code> — kalitlar: <code>help_text premium_text pay_text contact_username</code>\n"
            "/limit <code>N</code> — bepul kunlik yuklash limiti (0 = cheksiz)\n"
            "/userbot — @kuynavobot uchun akkauntni botning o'zida ulash"
        )
    await m.answer(text)


@extras.message(Command("stats"), AdminFilter())
async def cmd_stats(m: Message, app: App) -> None:
    s = await app.db.stats_summary()
    plat = "\n".join(f"  • {p}: <b>{n}</b>" for p, n in s["platforms"]) or "  —"
    await m.answer(
        "📊 <b>Statistika</b>\n\n"
        f"👥 Jami: <b>{s['total']}</b> (faol: <b>{s['active']}</b>)\n"
        f"🆕 Bugun: <b>{s['new_day']}</b> · 7 kun: <b>{s['new_week']}</b>\n"
        f"🟢 24 soatda faol: <b>{s['online_day']}</b>\n\n"
        f"📥 Yuklashlar: bugun <b>{s['dl_day']}</b> · jami <b>{s['dl_total']}</b>\n"
        f"⚠️ Bugungi xatolar: <b>{s['fail_day']}</b>\n\n🌐 Platformalar (7 kun):\n{plat}"
    )


@extras.message(Command("channels"), AdminFilter())
async def cmd_channels(m: Message, app: App) -> None:
    chans = await app.db.channels()
    on = await app.subs.enabled()
    lines = [f"📡 <b>Kanallar</b> — majburiy obuna: {'✅' if on else '⛔️'}\n"]
    for ch in chans:
        warn = " ⚠️ bot admin emas" if ch["chat_id"] in app.subs.broken else ""
        lines.append(f"• {html.escape(ch['title'])}{warn}\n  <code>{ch['chat_id']}</code>")
    if not chans:
        lines.append("Hozircha kanal yo'q. Qo'shish: /admin → 📢 Majburiy obuna")
    await m.answer("\n".join(lines))


@extras.message(Command("user"), AdminFilter())
async def cmd_user(m: Message, app: App, command: CommandObject) -> None:
    arg = (command.args or "").strip()
    if not arg.lstrip("-").isdigit():
        await m.answer("🔎 Foydalanish: <code>/user 123456789</code>")
        return
    uid = int(arg)
    row = await app.db.get_user(uid)
    if not row:
        await m.answer("❌ Bunday foydalanuvchi bazada yo'q.")
        return
    try:
        data = dict(row)
    except Exception:  # noqa: BLE001
        data = {"info": str(row)}
    lines = [f"🔎 <b>Foydalanuvchi</b> <code>{uid}</code>\n"]
    for k, v in data.items():
        lines.append(f"• {html.escape(str(k))}: <code>{html.escape(str(v)[:100])}</code>")
    until = await _num(app, f"premium:{uid}")
    lines.append(f"• premium: {'✅ ' + time.strftime('%Y-%m-%d', time.localtime(until)) if until > time.time() else '—'}")
    await m.answer("\n".join(lines))


@extras.message(Command("reply"), AdminFilter())
async def cmd_reply(m: Message, bot: Bot, command: CommandObject) -> None:
    parts = (command.args or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[0].isdigit():
        await m.answer("Foydalanish: <code>/reply ID matn</code>")
        return
    try:
        await bot.send_message(int(parts[0]), f"📩 <b>Admin javobi:</b>\n\n{html.escape(parts[1])}")
        await m.answer("✅ Yuborildi.")
    except Exception as e:  # noqa: BLE001
        await m.answer(f"❌ Yuborilmadi: <code>{html.escape(str(e)[:150])}</code>")


@extras.message(Command("addpromo"), AdminFilter())
async def cmd_addpromo(m: Message, app: App, command: CommandObject) -> None:
    p = (command.args or "").split()
    if len(p) != 3 or not p[1].isdigit() or not p[2].isdigit():
        await m.answer("Foydalanish: <code>/addpromo KOD KUN SONI</code>\nMasalan: <code>/addpromo NAVO30 30 100</code>")
        return
    code = p[0].upper()
    await app.db.set_setting(f"promo:{code}", f"{int(p[1])}|{int(p[2])}")
    await m.answer(f"✅ Promokod <code>{html.escape(code)}</code>: {p[1]} kun Premium, {p[2]} ta foydalanuvchi.")


@extras.message(Command("broadcast"), AdminFilter())
async def cmd_broadcast(m: Message, app: App) -> None:
    src = m.reply_to_message
    if not src:
        await m.answer("📣 Yuboriladigan xabarga <b>reply</b> qilib <code>/broadcast</code> yozing.")
        return
    n = len(await app.db.user_ids())
    b = InlineKeyboardBuilder()
    b.row(Btn(text=f"✅ {n} ta foydalanuvchiga yuborish", callback_data=f"bx:{src.chat.id}:{src.message_id}"))
    b.row(Btn(text="❌ Bekor qilish", callback_data="bx:no"))
    await src.reply("Shu xabar hammaga yuboriladi. Tasdiqlaysizmi?", reply_markup=b.as_markup())


@extras.callback_query(F.data == "bx:no", AdminFilter())
async def cb_bx_no(c: CallbackQuery) -> None:
    await c.answer("Bekor qilindi")
    try:
        await c.message.delete()
    except Exception:  # noqa: BLE001
        pass


@extras.callback_query(F.data.regexp(r"^bx:-?\d+:\d+$"), AdminFilter())
async def cb_bx(c: CallbackQuery, app: App, bot: Bot) -> None:
    _p, chat, mid = c.data.split(":")
    await c.answer("🚀 Boshlandi")
    await c.message.edit_text("🚀 Yuborish boshlandi...")
    t = asyncio.create_task(_broadcast(bot, app, c.message, int(chat), int(mid)))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


@extras.message(Command("income"), AdminFilter())
async def cmd_income(m: Message, app: App, command: CommandObject) -> None:
    if not app.is_owner(m.from_user.id):
        await m.answer("👑 Bu buyruq faqat owner uchun.")
        return
    p = (command.args or "").split()
    if len(p) == 2 and p[0].lower() == "add" and p[1].lstrip("-").isdigit():
        total = await _num(app, "income_total") + int(p[1])
        await app.db.set_setting("income_total", str(int(total)))
    total = int(await _num(app, "income_total"))
    await m.answer(f"💰 <b>Daromad</b>: <b>{total:,}</b> so'm\n\nQo'shish: <code>/income add 50000</code>".replace(",", " "))


@extras.message(Command("set"), AdminFilter())
async def cmd_set(m: Message, app: App, command: CommandObject) -> None:
    if not app.is_owner(m.from_user.id):
        await m.answer("👑 Bu buyruq faqat owner uchun.")
        return
    parts = (command.args or "").split(maxsplit=1)
    allowed = {"help_text", "premium_text", "pay_text", "contact_username"}
    if len(parts) < 2 or parts[0] not in allowed:
        await m.answer("Foydalanish: <code>/set kalit qiymat</code>\nKalitlar: " + ", ".join(f"<code>{k}</code>" for k in sorted(allowed)))
        return
    value = m.html_text.split(None, 2)[2] if len(m.html_text.split(None, 2)) > 2 else parts[1]
    await app.db.set_setting(parts[0], value)
    await m.answer("✅ Saqlandi.")


# =====================================================================
#  ASOSIY
# =====================================================================
def make_bot(cfg: Config) -> Bot:
    if cfg.local_api:
        session = AiohttpSession(api=TelegramAPIServer.from_base(cfg.bot_api_url, is_local=True), timeout=900)
    else:
        session = AiohttpSession(timeout=300)
    return Bot(cfg.token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


async def build_app(cfg: Config, bot: Bot) -> App:
    """Baza, matnlar va xizmatlarni yig'adi."""
    db = Database(cfg.db_path)
    await db.connect()
    texts = Texts(db)
    await texts.load()
    media = MediaService(cfg, db)
    app = App(cfg=cfg, db=db, texts=texts, media=media, shazam=ShazamService(media), subs=SubService(db))
    await app.load_admins()
    load_env_cookies(media)
    await media.start_kuynavo()
    me = await bot.get_me()
    app.bot_username = me.username or ""
    return app


def build_dispatcher(app: App) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage(), app=app)
    mw = Gate()
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    dp.include_router(owner_router)   # owner birinchi: FSM holatlari qidiruvga tushib ketmasin
    dp.include_router(extras)         # buyruqlar user.py dagi umumiy matn qidiruvidan OLDIN
    dp.include_router(user_router)

    @dp.error()
    async def on_error(event: ErrorEvent) -> bool:
        log.error("Handler xatosi: %s", event.exception, exc_info=event.exception)
        try:
            upd = event.update
            if upd.message:
                await upd.message.answer("⚠️ Xatolik yuz berdi. Keyinroq urinib ko'ring.")
            elif upd.callback_query:
                await upd.callback_query.answer("⚠️ Xatolik yuz berdi", show_alert=True)
        except Exception:  # noqa: BLE001
            pass
        return True

    return dp


async def setup_bot(bot: Bot, app: App) -> None:
    for step in (set_user_commands(bot), set_descriptions(bot)):
        try:
            await step
        except Exception:  # noqa: BLE001
            log.exception("bot sozlamasini o'rnatib bo'lmadi")
    for uid in app.all_admins():
        await set_admin_commands(bot, uid)


def clean_tmp(cfg: Config, older_than: float = 0) -> None:
    cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
    for d in cfg.tmp_dir.iterdir():
        try:
            if d.is_dir() and time.time() - d.stat().st_mtime >= older_than:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


async def housekeeping(app: App) -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            await app.db.cleanup()
            clean_tmp(app.cfg, older_than=6 * 3600)
        except Exception:  # noqa: BLE001
            log.exception("housekeeping xatosi")


# =====================================================================
#  COOKIES: env / Secret File orqali (Render bepul tarifda disk o'chib ketadi)
# =====================================================================
def load_env_cookies(media: MediaService) -> None:
    """YOUTUBE_COOKIES, INSTAGRAM_COOKIES, TIKTOK_COOKIES, FACEBOOK_COOKIES, TWITTER_COOKIES (matn)
    yoki *_COOKIES_B64 (base64) yoki Render «Secret Files»: /etc/secrets/<platforma>.txt"""
    for p in COOKIE_PLATFORMS:
        raw = ""
        b64 = _env(f"{p.upper()}_COOKIES_B64")
        if b64:
            try:
                raw = base64.b64decode(b64).decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                log.warning("%s_COOKIES_B64 o'qilmadi", p.upper())
        if not raw:
            raw = _env(f"{p.upper()}_COOKIES").replace("\\n", "\n").replace("\\t", "\t")
        if not raw:
            for fn in (f"/etc/secrets/{p}.txt", f"/etc/secrets/cookies_{p}.txt", f"/etc/secrets/{p}_cookies.txt",
                       f"/etc/secrets/{p}"):
                f = Path(fn)
                if f.is_file():
                    raw = f.read_text(encoding="utf-8", errors="ignore")
                    break
        if not raw.strip():
            continue
        try:
            n = media.save_cookies(p, raw)
            log.info("%s cookies yuklandi (%d ta yozuv)", p, n)
        except ValueError as e:
            log.warning("%s cookies noto'g'ri: %s", p, e)


# =====================================================================
#  RENDER: veb-server + o'zini uyg'otish
# =====================================================================
async def start_web(cfg: Config, holder: dict[str, Any]) -> web.AppRunner:
    """Render «Web Service» ochiq port kutadi — shu yerda /health beriladi."""
    async def index(_r: web.Request) -> web.Response:
        return web.Response(text="NavoBot ishlayapti ✅")

    async def health(_r: web.Request) -> web.Response:
        app: App | None = holder.get("app")
        return web.json_response({
            "ok": True, "bot": getattr(app, "bot_username", ""), "uptime": int(time.time() - START_TS),
            "kuynavo": bool(app and app.media.kuynavo.ready),
        })

    wa = web.Application()
    wa.router.add_get("/", index)
    wa.router.add_get("/health", health)
    runner = web.AppRunner(wa, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", cfg.port).start()
    log.info("Veb-server: 0.0.0.0:%s", cfg.port)
    return runner


async def keepalive(cfg: Config) -> None:
    """Har 5 daqiqada (KEEPALIVE_INTERVAL) o'zining ochiq URL'iga so'rov yuboradi — Render 15 daqiqa
    jim turgan bepul servisni uxlatib qo'yadi. URL: RENDER_EXTERNAL_URL (Render o'zi beradi) yoki KEEPALIVE_URL."""
    if not cfg.keepalive_url:
        log.warning("KEEPALIVE_URL / RENDER_EXTERNAL_URL yo'q — o'zini uyg'otish o'chiq (tashqi pinger ishlating)")
        return
    url = cfg.keepalive_url + "/health"
    log.info("Keep-alive: har %s soniyada %s", cfg.keepalive_interval, url)
    await asyncio.sleep(45)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        while True:
            try:
                async with s.get(url, headers={"User-Agent": "NavoBot-KeepAlive"}) as r:
                    log.debug("keep-alive: HTTP %s", r.status)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("keep-alive xatosi: %s", e)
            await asyncio.sleep(cfg.keepalive_interval + random.uniform(-10, 10))


# =====================================================================
#  ISHGA TUSHIRISH
# =====================================================================
async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    if not cfg.owner_ids:
        log.warning("OWNER_IDS bo'sh! Owner paneli ishlamaydi. Botga /id yozib ID ni bilib oling.")
    if not shutil.which("ffmpeg"):
        log.error("ffmpeg topilmadi — audio/video ishlamaydi! (Dockerfile ishlating)")
    if not (shutil.which("node") or shutil.which("deno")):
        log.warning("node/deno topilmadi — YouTube yuklash ishlamasligi mumkin")
    clean_tmp(cfg)

    holder: dict[str, Any] = {}
    runner = await start_web(cfg, holder)  # port avval ochiladi — Render «live» deb belgilaydi
    ka_task = asyncio.create_task(keepalive(cfg))

    bot = make_bot(cfg)
    app: App | None = None
    task: asyncio.Task | None = None
    try:
        app = await build_app(cfg, bot)
        holder["app"] = app
        log.info("Bot ishga tushdi: @%s", app.bot_username)
        dp = build_dispatcher(app)
        await setup_bot(bot, app)
        task = asyncio.create_task(housekeeping(app))
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        ka_task.cancel()
        if task:
            task.cancel()
        if app:
            await app.media.stop_kuynavo()
            await app.db.close()
        await bot.session.close()
        with contextlib.suppress(Exception):
            await runner.cleanup()


def tg_login() -> None:
    """`python bot.py login` — userbot uchun TG_SESSION (StringSession) yaratadi. Kompyuteringizda bir marta ishga tushiring."""
    try:
        from telethon.sessions import StringSession
        from telethon.sync import TelegramClient
    except ImportError:
        raise SystemExit("Avval: pip install telethon")
    print("my.telegram.org → API development tools dan API_ID va API_HASH oling.\n")
    api_id = int(input("API_ID: ").strip())
    api_hash = input("API_HASH: ").strip()
    with TelegramClient(StringSession(), api_id, api_hash) as c:  # telefon raqam va kodni so'raydi
        me = c.get_me()
        print(f"\n✅ Kirdingiz: {me.first_name} (@{me.username})")
        print("\nQuyidagini Render → Environment ga TG_SESSION sifatida qo'ying (MAXFIY — hech kimga bermang!):\n")
        print(c.session.save())
        print("\nTG_API_ID va TG_API_HASH ni ham qo'shing.")


def run() -> None:
    if len(sys.argv) > 1 and sys.argv[1].lower() == "login":
        tg_login()
        return
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run()
