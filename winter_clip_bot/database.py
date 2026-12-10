
import os
import aiosqlite
from pathlib import Path

DB_PATH = os.getenv(
    "DB_PATH",
    str(Path(__file__).resolve().parent / "data" / "werthycap.db")
)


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

        await db.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                charge_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await db.commit()


async def register_user(user_id: int, referrer_id: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT user_id FROM users WHERE user_id = ?",
            (user_id,)
        )
        exists = await cursor.fetchone()

        if exists:
            return False, False

        if referrer_id == user_id:
            referrer_id = None

        if referrer_id:
            cursor = await db.execute(
                "SELECT user_id FROM users WHERE user_id = ?",
                (referrer_id,)
            )
            if not await cursor.fetchone():
                referrer_id = None

        await db.execute(
            """INSERT INTO users (user_id, free_requests, referred_by)
               VALUES (?, 1, ?)""",
            (user_id, referrer_id)
        )

        awarded = False

        if referrer_id:
            await db.execute(
                """UPDATE users
                   SET free_requests = free_requests + 1
                   WHERE user_id = ?""",
                (referrer_id,)
            )
            awarded = True

        await db.commit()
        return True, awarded


async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM users WHERE user_id = ?",
            (user_id,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def use_request(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            UPDATE users
            SET free_requests = free_requests - 1
            WHERE user_id = ?
              AND unlimited = 0
              AND free_requests > 0
        """, (user_id,))

        await db.commit()

        if cursor.rowcount == 1:
            return True

        cursor = await db.execute(
            "SELECT unlimited FROM users WHERE user_id = ?",
            (user_id,)
        )
        row = await cursor.fetchone()
        return bool(row and row[0])


async def activate_unlimited(user_id: int, charge_id: str, amount: int):
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute(
                """INSERT INTO payments (charge_id, user_id, amount)
                   VALUES (?, ?, ?)""",
                (charge_id, user_id, amount)
            )
        except aiosqlite.IntegrityError:
            return False

        await db.execute(
            "UPDATE users SET unlimited = 1 WHERE user_id = ?",
            (user_id,)
        )
        await db.commit()
        return True


async def refund_request(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """UPDATE users
               SET free_requests = free_requests + 1
               WHERE user_id = ? AND unlimited = 0""",
            (user_id,)
        )
        await db.commit()
