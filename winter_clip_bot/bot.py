
"""
Winter Clip Bot — Telegram-бот для нарезки видео на клипы.
Запуск: python bot.py
"""

from __future__ import annotations

import os
import asyncio
import html
import json
import logging
import random
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from aiohttp import web
from aiogram.types import Update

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
    Message,
)

import clipper
import database
from clipper import DownloadError, fmt_time, safe_name


# ---------------------------------------------------------------- настройки

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PROXIES = [
    p.strip()
    for p in os.getenv("PROXY", "").split(",")
    if p.strip()
]

TRY_DIRECT = os.getenv("TRY_DIRECT", "1") == "1"
COOKIES_FILE = os.getenv("COOKIES_FILE", "data/cookies.txt")
TG_PROXY = os.getenv("TG_PROXY", "").strip() or None
TG_API_URL = os.getenv("TG_API_URL", "").strip() or None
COBALT_API_URL = os.getenv("COBALT_API_URL", "").strip() or None
COBALT_API_KEY = os.getenv("COBALT_API_KEY", "").strip() or None

CLIPS_COUNT = int(os.getenv("CLIPS_COUNT", "5"))
CLIP_SECONDS = int(os.getenv("CLIP_SECONDS", "45"))

DEFAULT_FORMAT = os.getenv("CLIP_FORMAT", "blur")
if DEFAULT_FORMAT not in ("blur", "crop"):
    DEFAULT_FORMAT = "blur"

MAX_VIDEO_MINUTES = int(os.getenv("MAX_VIDEO_MINUTES", "180"))
MAX_PARALLEL_JOBS = int(os.getenv("MAX_PARALLEL_JOBS", "2"))
CACHE_MINUTES = int(os.getenv("CACHE_MINUTES", "60"))

ALLOWED_USERS = {
    int(x) for x in re.findall(r"\d+", os.getenv("ALLOWED_USERS", ""))
}

STICKER_SET = os.getenv("STICKER_SET", "").strip()
MAX_FILE_MB = 1950.0 if TG_API_URL else 48.0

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

log = logging.getLogger("winterbot")

router = Router()
semaphore = asyncio.Semaphore(MAX_PARALLEL_JOBS)

active_users: set[int] = set()
waiting = 0

jobs: dict[str, dict] = {}


FORMAT_NAMES = {
    "blur": "📱 9:16 + видео целиком (размытый фон)",
    "crop": "📲 9:16 на весь экран (обрезка по бокам)",
}

LENGTHS = [15, 30, 45, 60]

WINTER_EMOJI = [
    "❄️", "☃️", "⛄", "🎄", "🌨", "🎅", "🦌", "🧊", "🎁", "✨"
]

SNOW_STAGES = {
    "info": "🔎 Ищу видео в сугробах интернета",
    "download": "🛷 Везу видео на санях",
    "analyze": "🧭 Ищу самые эпичные моменты",
    "render": "🎬 Нарезаю клипы",
    "upload": "📦 Упаковываю подарки",
}


# ---------------------------------------------------------------- хранилище

def _load(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except Exception:
        return default


def _save(path: Path, data) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=1),
        "utf-8",
    )


settings: dict = _load(SETTINGS_FILE, {})
stickers: list[str] = _load(STICKERS_FILE, [])


def chat_settings(chat_id: int) -> dict:
    s = settings.get(str(chat_id), {})
    fmt = s.get("format", DEFAULT_FORMAT)

    return {
        "format": fmt if fmt in FORMAT_NAMES else DEFAULT_FORMAT,
        "length": int(s.get("length", CLIP_SECONDS)),
    }


def set_chat(chat_id: int, **kw) -> None:
    s = settings.setdefault(str(chat_id), {})
    s.update(kw)
    _save(SETTINGS_FILE, settings)


async def send_sticker(
    bot: Bot,
    chat_id: int,
    mood: str = "happy",
) -> None:
    try:
        if stickers:
            await bot.send_sticker(
                chat_id,
                random.choice(stickers),
            )
        else:
            pool = {
                "happy": ["☃️", "🎄", "❄️", "🎅", "🎁"],
                "sad": ["🥶", "😢", "☃️"],
                "work": ["⛄", "❄️", "🌨"],
            }[mood]

            await bot.send_message(
                chat_id,
                random.choice(pool),
            )

    except Exception as e:
        log.debug("sticker fail: %s", e)


def snow_bar(p: float, n: int = 10) -> str:
    p = max(0.0, min(1.0, p))
    k = int(round(p * n))

    return (
        "❄️" * k
        + "▫️" * (n - k)
        + f"  {int(p * 100)}%"
    )


URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)


def extract_url(text: str) -> Optional[str]:
    m = URL_RE.search(text or "")

    if not m:
        bare = re.search(
            r"((?:www\.|m\.)?(?:youtube\.com|youtu\.be|rutube\.ru|vkvideo\.ru|vk\.com)/\S+)",
            text or "",
            re.I,
        )

        return ("https://" + bare.group(1)) if bare else None

    return m.group(0).rstrip(").,!»")


def allowed(user_id: int) -> bool:
    return not ALLOWED_USERS or user_id in ALLOWED_USERS


# ---------------------------------------------------------------- прогресс

class Progress:
    def __init__(self, msg: Message, title: str = ""):
        self.msg = msg
        self.stage = "info"
        self.p = 0.0
        self.extra = ""
        self.title = title
        self._last = ""
        self._task: Optional[asyncio.Task] = None
        self._flake = 0

    def set(
        self,
        p: float,
        stage: Optional[str] = None,
        extra: Optional[str] = None,
    ):
        self.p = p

        if stage:
            self.stage = stage

        if extra is not None:
            self.extra = extra

    def text(self) -> str:
        self._flake = (self._flake + 1) % 3
        dots = ["❄", "❄❅", "❄❅❆"][self._flake]

        head = (
            f"🎬 <b>{self.title}</b>\n\n"
            if self.title
            else ""
        )

        return (
            f"{head}{SNOW_STAGES.get(self.stage, '')} {dots}\n"
            f"{snow_bar(self.p)}"
            + (f"\n<i>{self.extra}</i>" if self.extra else "")
        )

    async def _loop(self):
        while True:
            await asyncio.sleep(2.5)
            await self.flush()

    async def flush(self):
        t = self.text()

        if t == self._last:
            return

        self._last = t

        try:
            await self.msg.edit_text(t)
        except Exception:
            pass

    def start(self):
        self._task = asyncio.create_task(self._loop())

    async def stop(self, final: Optional[str] = None):
        if self._task:
            self._task.cancel()
            self._task = None

        if final:
            try:
                await self.msg.edit_text(final)
            except Exception:
                pass


# ---------------------------------------------------------------- клавиатуры

def settings_kb(chat_id: int) -> InlineKeyboardMarkup:
    s = chat_settings(chat_id)

    rows = [
        [
            InlineKeyboardButton(
                text=("✅ " if s["format"] == k else "") + v,
                callback_data=f"fmt:{k}",
            )
        ]
        for k, v in FORMAT_NAMES.items()
    ]

    rows.append([
        InlineKeyboardButton(
            text=("✅ " if s["length"] == L else "") + f"{L} сек",
            callback_data=f"len:{L}",
        )
        for L in LENGTHS
    ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def clip_kb(job: str, i: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="📥 Скачать файлом (без сжатия)",
                callback_data=f"f:{job}:{i}",
            )
        ]]
    )


def all_kb(job: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="📦 Все клипы файлами",
                callback_data=f"fa:{job}",
            )
        ]]
    )


# ---------------------------------------------------------------- команды

WELCOME = (
    "❄️☃️ <b>Зимний нарезчик клипов</b> ☃️❄️\n\n"
    "Пришли мне ссылку на видео — и я сразу вырежу "
    "<b>{n} самых эпичных моментов</b> "
    "для TikTok, YouTube Shorts и Reels 🎬\n\n"
    "🔥 Где у видео есть «Самые популярные фрагменты» YouTube — "
    "беру моменты, которые люди пересматривают чаще всего.\n"
    "🔊 Где их нет — нахожу самые громкие и «взрывные» куски.\n\n"
    "🌐 Работаю с: YouTube, Rutube, VK Video, Дзен, Twitch-клипы "
    "и ещё 1000+ сайтов.\n\n"
    "⚙️ Формат и длина клипов — /settings\n"
    "Сейчас: {fmt}, {length} сек\n\n"
    "🎁 Пришли мне любой стикер — добавлю его в зимнюю коллекцию бота."
)


@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_start(message: Message, bot: Bot):
    user_id = message.from_user.id

    referrer_id = None

    if message.text and message.text.startswith("/start"):
        parts = message.text.split(maxsplit=1)

        if len(parts) > 1 and parts[1].startswith("ref_"):
            value = parts[1][4:]

            if value.isdigit():
                referrer_id = int(value)

    await database.register_user(user_id, referrer_id)

    if referrer_id and referrer_id != user_id:
        account = await database.get_user(user_id)

        if account and account.get("referred_by") == referrer_id:
            pass

    s = chat_settings(message.chat.id)
    user = await database.get_user(user_id)

    if not user:
        await database.register_user(user_id)
        user = await database.get_user(user_id)

    me = await bot.get_me()
    invite_link = f"https://t.me/{me.username}?start=ref_{user_id}"

    await send_sticker(bot, message.chat.id, "happy")

    if user["unlimited"]:
        balance = "⭐ У тебя вечный безлимит!"
    else:
        balance = (
            f"🎁 Бесплатных запросов: {user['free_requests']}"
        )

    await message.answer(
        WELCOME.format(
            n=CLIPS_COUNT,
            fmt=FORMAT_NAMES[s["format"]],
            length=s["length"],
        )
        + f"\n\n{balance}"
        + "\n\n🎅 Приглашай друзей и получай запросы!"
        + f"\nТвоя ссылка:\n{invite_link}"
    )


@router.message(Command("settings", "format"))
async def cmd_settings(message: Message):
    await message.answer(
        "⚙️ <b>Настройки клипов</b>\nВыбери формат и длину:",
        reply_markup=settings_kb(message.chat.id),
    )


@router.callback_query(
    F.data.startswith("fmt:") | F.data.startswith("len:")
)
async def cb_settings(cb: CallbackQuery):
    kind, val = cb.data.split(":", 1)

    if kind == "fmt" and val in FORMAT_NAMES:
        set_chat(cb.message.chat.id, format=val)

    elif kind == "len" and val.isdigit():
        length = int(val)

        if length in LENGTHS:
            set_chat(cb.message.chat.id, length=length)

    try:
        await cb.message.edit_reply_markup(
            reply_markup=settings_kb(cb.message.chat.id)
        )
    except Exception:
        pass

    await cb.answer("Сохранил ❄️")


@router.message(F.sticker)
async def on_sticker(message: Message):
    fid = message.sticker.file_id

    if fid not in stickers:
        stickers.append(fid)
        _save(STICKERS_FILE, stickers)

        await message.reply(
            f"🎁 Добавил стикер в зимнюю коллекцию! Всего: {len(stickers)}"
        )
    else:
        await message.reply("☃️ Этот стикер уже в коллекции")


# ---------------------------------------------------------------- скачать файлом

@router.callback_query(
    F.data.startswith("f:") | F.data.startswith("fa:")
)
async def cb_file(cb: CallbackQuery, bot: Bot):
    parts = cb.data.split(":")
    job = jobs.get(parts[1])

    if not job:
        await cb.answer(
            "Клипы уже растаяли 💧 Пришли ссылку заново",
            show_alert=True,
        )
        return

    await cb.answer("Отправляю файлом 📥")

    if parts[0] == "f":
        idx = [int(parts[2])]
    else:
        idx = list(range(len(job["files"])))

    for i in idx:
        if i < len(job["files"]) and job["files"][i].exists():
            await bot.send_document(
                cb.message.chat.id,
                FSInputFile(job["files"][i]),
                caption=f"❄️ Клип #{i + 1}",
                request_timeout=900,
            )


# ---------------------------------------------------------------- обработка видео

async def process(
    message: Message,
    bot: Bot,
    url: str,
    s: dict,
    prog: Progress,
):
    job_id = uuid.uuid4().hex[:10]

    workdir = WORK / job_id
    workdir.mkdir(parents=True, exist_ok=True)

    loop = asyncio.get_running_loop()

    def on_progress(p: float, stage: str):
        loop.call_soon_threadsafe(prog.set, p, stage)

    proxies: list[Optional[str]] = (
        ([None] if TRY_DIRECT or not PROXIES else [])
        + PROXIES
    )

    cookies = (
        str(BASE / COOKIES_FILE)
        if COOKIES_FILE and not os.path.isabs(COOKIES_FILE)
        else COOKIES_FILE
    )

    info, src = await clipper.download_video(
        url,
        workdir,
        proxies=proxies,
        cookies=cookies,
        max_duration=MAX_VIDEO_MINUTES * 60,
        cobalt_url=COBALT_API_URL,
        cobalt_key=COBALT_API_KEY,
        progress=on_progress,
    )

    title = (info.get("title") or "video")[:80]
    prog.title = html.escape(title)

    duration = (
        float(info.get("duration") or 0)
        or await clipper.probe_duration(src)
    )

    if duration < 5:
        raise DownloadError(
            "Видео слишком короткое для нарезки ❄️"
        )

    prog.set(
        0.0,
        "analyze",
        "Смотрю, где больше всего пересматривали 👀",
    )

    moments = await clipper.find_moments(
        info,
        src,
        duration,
        s["length"],
        CLIPS_COUNT,
    )

    src_kind = (
        "🔥 по «Самым популярным фрагментам» YouTube"
        if any(m.source == "heatmap" for m in moments)
        else "🔊 по самым громким/взрывным моментам"
    )

    files: list[Path] = []
    base_name = safe_name(title)

    for i, m in enumerate(moments):
        prog.set(
            i / len(moments),
            "render",
            f"Клип {i + 1} из {len(moments)} ✂️",
        )

        out = workdir / f"{base_name}_clip{i + 1}.mp4"

        await clipper.render_clip(
            src,
            out,
            m,
            s["format"],
            MAX_FILE_MB,
        )

        files.append(out)

    try:
        src.unlink()
    except OSError:
        pass

    jobs[job_id] = {
        "dir": workdir,
        "files": files,
        "created": time.time(),
    }

    prog.set(1.0, "upload", "Отправляю клипы 🎁")
    await prog.flush()

    w, h = clipper.FORMATS[s["format"]]

    for i, (m, f) in enumerate(zip(moments, files)):
        fire = "🔥" * max(1, round(m.score * 3))

        cap = (
            f"{random.choice(WINTER_EMOJI)} "
            f"<b>Клип #{i + 1}</b> {fire}\n"
            f"⏱ {fmt_time(m.start)} – {fmt_time(m.end)} "
            f"({int(m.duration)} сек)\n"
            f"🎬 {prog.title}"
        )

        await bot.send_video(
            message.chat.id,
            FSInputFile(f),
            caption=cap,
            width=w,
            height=h,
            duration=int(m.duration),
            supports_streaming=True,
            reply_markup=clip_kb(job_id, i),
            request_timeout=900,
        )

    await prog.stop(
        f"✅ <b>Готово!</b> {len(files)} клипов из «{prog.title}»\n"
        f"Моменты выбраны {src_kind}."
    )

    await bot.send_message(
        message.chat.id,
        "☃️ Все клипы готовы! Сохраняй и заливай в TikTok / Shorts 🚀\n"
        f"Файлы хранятся {CACHE_MINUTES} мин — потом растают 💧",
        reply_markup=all_kb(job_id),
    )

    await send_sticker(bot, message.chat.id, "happy")


# ---------------------------------------------------------------- главное

@router.message(F.text | F.caption)
async def on_link(message: Message, bot: Bot):
    global waiting

    user = (
        message.from_user.id
        if message.from_user
        else message.chat.id
    )

    if not allowed(user):
        await message.answer("🔒 Этот бот приватный.")
        return

    url = extract_url(message.text or message.caption or "")

    if not url:
        await message.answer(
            "❄️ Пришли ссылку на видео "
            "(YouTube, Rutube, VK Video…) — и я нарежу клипы!"
        )
        return

    if user in active_users:
        await message.answer(
            "⛄ Я ещё режу твоё прошлое видео — подожди немного!"
        )
        return

    account = await database.get_user(user)

    if not account:
        await database.register_user(user)
        account = await database.get_user(user)

    if not account["unlimited"] and account["free_requests"] <= 0:
        await message.answer(
            "🥶 Бесплатные запросы закончились!\n\n"
            "🎅 Пригласи друга, чтобы получить ещё один запрос."
        )
        return

    active_users.add(user)

    queued = False
    request_used = False
    prog = None

    try:
        s = chat_settings(message.chat.id)

        status = await message.answer(
            "❄️ Принял ссылку! Начинаю…"
        )

        prog = Progress(status)

        if semaphore.locked():
            waiting += 1
            queued = True

            prog.set(
                0,
                "info",
                f"Ты в очереди ({waiting}-й) ⏳ Скоро начну!",
            )

            await prog.flush()

        async with semaphore:
            can_process = await database.use_request(user)

            if not can_process:
                await prog.stop(
                    "🥶 Бесплатные запросы закончились!"
                )
                return

            current_account = await database.get_user(user)
            request_used = bool(
                current_account and not current_account["unlimited"]
            )

            prog.set(0, "info", "")
            prog.start()

            await process(
                message,
                bot,
                url,
                s,
                prog,
            )

    except DownloadError as e:
        if request_used:
            await database.refund_request(user)

        error_text = (
            f"🥶 <b>Не получилось</b>\n"
            f"{html.escape(str(e))}"
        )

        if prog:
            await prog.stop(error_text)
        else:
            await message.answer(error_text)

        await send_sticker(bot, message.chat.id, "sad")

    except Exception as e:
        if request_used:
            await database.refund_request(user)

        log.exception("job failed")

        error_text = (
            f"🥶 <b>Что-то замёрзло</b>: "
            f"<code>{html.escape(str(e)[:300])}</code>\n"
            f"Попробуй ещё раз."
        )

        if prog:
            await prog.stop(error_text)
        else:
            await message.answer(error_text)

        await send_sticker(bot, message.chat.id, "sad")

    finally:
        if queued:
            waiting = max(0, waiting - 1)

        active_users.discard(user)


# ---------------------------------------------------------------- служебное

async def janitor():
    while True:
        now = time.time()

        for jid, j in list(jobs.items()):
            if now - j["created"] > CACHE_MINUTES * 60:
                shutil.rmtree(j["dir"], ignore_errors=True)
                jobs.pop(jid, None)

        await asyncio.sleep(120)


async def load_sticker_set(bot: Bot):
    if not STICKER_SET:
        return

    try:
        st = await bot.get_sticker_set(STICKER_SET)

        for x in st.stickers:
            if x.file_id not in stickers:
                stickers.append(x.file_id)

        _save(STICKERS_FILE, stickers)

        log.info(
            "Загружено стикеров из набора %s: %d",
            STICKER_SET,
            len(st.stickers),
        )

    except Exception as e:
        log.warning(
            "Не смог загрузить набор стикеров %s: %s",
            STICKER_SET,
            e,
        )


# ---------------------------------------------------------------- запуск

async def main():
    await database.init_db()

    if not BOT_TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")

    if not shutil.which(clipper.FFMPEG) and not os.path.exists(
        clipper.FFMPEG
    ):
        raise SystemExit(
            "❌ Не найден ffmpeg. Установи его "
            "или укажи FFMPEG_BIN в .env"
        )

    if not shutil.which("deno") and not shutil.which("node"):
        log.warning(
            "⚠️ Не найден Deno/Node.js — YouTube может отдавать ошибки."
        )

    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(exist_ok=True)

    kw = {}

    if TG_API_URL:
        kw["api"] = TelegramAPIServer.from_base(
            TG_API_URL,
            is_local=True,
        )

    if TG_PROXY:
        kw["proxy"] = TG_PROXY

    session = AiohttpSession(**kw)

    bot = Bot(
        BOT_TOKEN,
        session=session,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML
        ),
    )

    dp = Dispatcher()
    dp.include_router(router)

    await bot.set_my_commands([
        BotCommand(command="start", description="❄️ Начать"),
        BotCommand(
            command="settings",
            description="⚙️ Формат и длина клипов",
        ),
        BotCommand(command="help", description="☃️ Помощь"),
    ])

    try:
        await bot.set_my_short_description(
            "❄️ Режу видео на эпичные клипы для TikTok и Shorts"
        )
    except Exception:
        pass

    await load_sticker_set(bot)

    asyncio.create_task(janitor())

    me = await bot.get_me()
    log.info("☃️ Бот @%s запущен", me.username)

    webhook_url = os.getenv(
        "WEBHOOK_URL",
        "",
    ).rstrip("/")

    webhook_secret = os.getenv(
        "WEBHOOK_SECRET",
        "",
    ).strip()

    if not webhook_url or not webhook_secret:
        raise SystemExit(
            "❌ Укажи WEBHOOK_URL и WEBHOOK_SECRET в Render Environment"
        )

    async def health(request):
        return web.Response(text="WerthyCap is running")

    async def telegram_webhook(request):
        if (
            request.headers.get(
                "X-Telegram-Bot-Api-Secret-Token"
            )
            != webhook_secret
        ):
            return web.Response(status=403)

        data = await request.json()

        update = Update.model_validate(
            data,
            context={"bot": bot},
        )

        await dp.feed_update(bot, update)

        return web.Response(text="OK")

    app = web.Application()

    app.router.add_get("/", health)
    app.router.add_post("/webhook", telegram_webhook)

    runner = web.AppRunner(app)
    await runner.setup()

    port = int(os.getenv("PORT", "10000"))

    site = web.TCPSite(
        runner,
        "0.0.0.0",
        port,
    )

    await site.start()

    await bot.set_webhook(
        f"{webhook_url}/webhook",
        secret_token=webhook_secret,
        allowed_updates=dp.resolve_used_update_types(),
    )

    log.info("☃️ WerthyCap запущен через Webhook")

    try:
        await asyncio.Event().wait()

    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
