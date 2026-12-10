import os
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

DB_PATH = os.getenv(
    "DB_PATH",
    str(Path(__file__).resolve().parent / "data" / "werthycap.db"),
)


def _today() -> str:
    # Daily free request resets at 00:00 UTC.
    return datetime.now(timezone.utc).date().isoformat()


async def init_db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                free_requests INTEGER NOT NULL DEFAULT 1,
                unlimited INTEGER NOT NULL DEFAULT 0,
                referred_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor = await db.execute("PRAGMA table_info(users)")
        columns = {row[1] for row in await cursor.fetchall()}

        if "daily_used_date" not in columns:
            await db.execute(
                "ALTER TABLE users ADD COLUMN daily_used_date TEXT"
            )

        if "bonus_requests" not in columns:
            await db.execute(
                "ALTER TABLE users ADD COLUMN bonus_requests INTEGER NOT NULL DEFAULT 0"
            )
            # Preserve requests accumulated by users in the previous version.
            if "free_requests" in columns:
                await db.execute("""
                    UPDATE users
                    SET bonus_requests = MAX(COALESCE(free_requests, 0), 0)
                """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                charge_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                currency TEXT NOT NULL DEFAULT 'XTR',
                payload TEXT NOT NULL DEFAULT 'werthy_unlimited_100',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await db.commit()


async def register_user(user_id: int, referrer_id: int | None = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")

        cursor = await db.execute(
            "SELECT user_id FROM users WHERE user_id = ?",
            (user_id,),
        )
        if await cursor.fetchone():
            await db.commit()
            return False, False

        if referrer_id == user_id:
            referrer_id = None

        if referrer_id:
            cursor = await db.execute(
                "SELECT user_id FROM users WHERE user_id = ?",
                (referrer_id,),
            )
            if not await cursor.fetchone():
                referrer_id = None

        await db.execute(
            """
            INSERT INTO users (user_id, free_requests, unlimited, referred_by,
                               daily_used_date, bonus_requests)
            VALUES (?, 1, 0, ?, NULL, 0)
            """,
            (user_id, referrer_id),
        )
