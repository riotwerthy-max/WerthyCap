"""
Winter Clip Bot / WerthyCap
Aiogram 3 + SQLite + Telegram Stars + Render webhook.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import random
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional

from aiohttp import web
from dotenv import load_dotenv

load_dotenv()

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    Update,
)

import clipper
import database
from clipper import DownloadError, fmt_time, safe_name


# -------------------- CONFIG --------------------

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "").strip().rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()

TG_PROXY = os.getenv("TG_PROXY", "").strip() or None
TG_API_URL = os.getenv("TG_API_URL", "").strip() or None
COBALT_API_URL = os.getenv("COBALT_API_URL", "").strip() or None
COBALT_API_KEY = os.getenv("COBALT_API_KEY", "").strip() or None

PROXIES = [p.strip() for p in os.getenv("PROXY", "").split(",") if p.strip()]
TRY_DIRECT = os.getenv("TRY_DIRECT", "1") == "1"
COOKIES_FILE = os.getenv("COOKIES_FILE", "data/cookies.txt")

CLIPS_COUNT = int(os.getenv("CLIPS_COUNT", "5"))
CLIP_SECONDS = int(os.getenv("CLIP_SECONDS", "45"))
MAX_VIDEO_MINUTES = int(os.getenv("MAX_VIDEO_MINUTES", "180"))
MAX_PARALLEL_JOBS = int(os.getenv("MAX_PARALLEL_JOBS", "2"))
CACHE_MINUTES = int(os.getenv("CACHE_MINUTES", "60"))
MAX_FILE_MB = 1950.0 if TG_API_URL else 48.0

DEFAULT_FORMAT = os.getenv("CLIP_FORMAT", "blur")
if DEFAULT_FORMAT not in ("blur", "crop"):
    DEFAULT_FORMAT = "blur"

ALLOWED_USERS = {
    int(x) for x in re.findall(r"\d+", os.getenv("ALLOWED_USERS", ""))
}
STICKER_SET = os.getenv("STICKER_SET", "").strip()

PRICE_STARS = 100
PAYLOAD_UNLIMITED = "werthy_unlimited_100"

BASE = Path(__file__).resolve().parent
WORK = BASE / "work"
DATA = BASE / "data"
DATA.mkdir(exist_ok=True)

SETTINGS_FILE = DATA / "settings.json"
STICKERS_FILE = DATA / "stickers.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("werthycap")

router = Router()
