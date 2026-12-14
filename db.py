"""
Слой БД (§5 TZ.md): SQLite через aiosqlite, схема, миграции (PRAGMA user_version)
и общие примитивы доступа.

Бот хранит минимум. Таблиц две, и запись живёт, только пока нужна:
  drafts          — анкета wizard: удаляется после завершения, отмены или таймаута;
  scheduled_tasks — отложенные задачи: удаляется сразу после выполнения.
Все даты — строки ISO в UTC (timeutil.to_iso).

Соединение одно на процесс и открыто в autocommit (isolation_level=None):
одиночная запись атомарна сама по себе, а многошаговые транзакции идут через
`transaction()` (BEGIN IMMEDIATE … COMMIT). ВСЕ обращения — и записи, и чтения —
сериализуются общим asyncio.Lock: на одном соединении корутина, вклинившаяся между
BEGIN и COMMIT другой корутины, попала бы в чужую транзакцию, а чтение увидело бы
ещё не закоммиченные данные. Внутри transaction() функции этого модуля не вызывать —
только c.execute (замок не реентерабельный).
"""

import asyncio
import json
import os
import sqlite3
from contextlib import asynccontextmanager

import aiosqlite

from config import DB_PATH, log
from timeutil import now_iso

SCHEMA_VERSION = 1

_conn: aiosqlite.Connection | None = None
_lock = asyncio.Lock()

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS drafts (
    user_id    TEXT PRIMARY KEY,
    step       TEXT NOT NULL,
    data       TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL CHECK (kind IN ('remind', 'delete_channel')),
    run_at     TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    user_id    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_run_at ON scheduled_tasks (run_at);
"""

# Пошаговые миграции: версия -> SQL, переводящий схему из (версия-1) в версию.
_MIGRATIONS = {1: _SCHEMA_V1}


async def connect() -> aiosqlite.Connection:
    global _conn
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)

    _conn = await aiosqlite.connect(DB_PATH, isolation_level=None)
    _conn.row_factory = aiosqlite.Row
    await _conn.execute("PRAGMA journal_mode = WAL")
    await _conn.execute("PRAGMA synchronous = NORMAL")
    await _conn.execute("PRAGMA busy_timeout = 5000")
    await _conn.execute("PRAGMA foreign_keys = ON")
    await _migrate()
    return _conn


def conn() -> aiosqlite.Connection:
    if _conn is None:
        raise RuntimeError("БД не инициализирована — сначала вызовите db.connect()")
    return _conn


async def close():
    global _conn
    if _conn is not None:
        await _conn.close()
        _conn = None


async def _migrate():
    cur = await _conn.execute("PRAGMA user_version")
    (version,) = await cur.fetchone()

    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Схема БД v{version} новее, чем умеет этот код (v{SCHEMA_VERSION}) — "
            "обновите бота или проверьте DB_PATH."
        )
    if version == SCHEMA_VERSION:
        log.info("БД на schema v%s: %s", version, DB_PATH)
        return

    for target in range(version + 1, SCHEMA_VERSION + 1):
        async with _lock:
            # executescript сам коммитит; user_version внутри скрипта — чтобы версия
            # и таблицы менялись вместе.
            await _conn.executescript(
                "BEGIN;\n" + _MIGRATIONS[target] + f"\nPRAGMA user_version = {target};\nCOMMIT;"
            )
        log.info("БД мигрирована до schema v%s: %s", target, DB_PATH)


# ---------------------------------------------------------------------------
# Примитивы доступа
# ---------------------------------------------------------------------------

@asynccontextmanager
async def transaction():
    """Многошаговая транзакция: async with db.transaction() as c: await c.execute(...)

    BEGIN и COMMIT — внутри try: если отмена задачи пришлась на BEGIN или COMMIT не прошёл
    (диск полон, отложенная проверка ключа), соединение не должно остаться внутри
    транзакции — иначе каждая следующая транзакция падала бы с «cannot start a transaction
    within a transaction» до перезапуска. Откат защищён от повторной отмены (shield);
    «транзакции уже нет» при откате — не ошибка. Как в mattermost-giveaway-bot."""
    c = conn()
    async with _lock:
        try:
            await c.execute("BEGIN IMMEDIATE")
            yield c
            await c.execute("COMMIT")
        except BaseException:
            await asyncio.shield(_rollback(c))
            raise


async def _rollback(c: aiosqlite.Connection):
    try:
        await c.execute("ROLLBACK")
    except sqlite3.OperationalError:
        pass  # транзакции нет: BEGIN не прошёл, COMMIT успел, или SQLite откатил сам


async def execute(sql: str, params=()) -> int:
    """Одиночная запись (autocommit). Возвращает число изменённых строк."""
    c = conn()
    async with _lock:
        cur = await c.execute(sql, params)
        return cur.rowcount


async def fetchone(sql: str, params=()) -> dict | None:
    c = conn()
    async with _lock:
        cur = await c.execute(sql, params)
        row = await cur.fetchone()
    return dict(row) if row is not None else None


async def fetchall(sql: str, params=()) -> list[dict]:
    c = conn()
    async with _lock:
        cur = await c.execute(sql, params)
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def fetchval(sql: str, params=()):
    c = conn()
    async with _lock:
        cur = await c.execute(sql, params)
        row = await cur.fetchone()
    return row[0] if row is not None else None


async def ping() -> bool:
    """Отвечает ли БД (для команды status). Не бросает."""
    try:
        return await fetchval("SELECT 1") == 1
    except Exception as e:  # noqa: BLE001
        log.warning("БД не отвечает: %s", e)
        return False


# ---------------------------------------------------------------------------
# Черновики анкет
# ---------------------------------------------------------------------------

def _draft(row: dict) -> dict:
    return {**row, "data": json.loads(row["data"])}


async def save_draft(user_id: str, step: str, data: dict):
    await execute(
        "INSERT INTO drafts (user_id, step, data, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (user_id) DO UPDATE SET step = excluded.step, data = excluded.data, "
        "updated_at = excluded.updated_at",
        (user_id, step, json.dumps(data, ensure_ascii=False), now_iso()),
    )


async def get_draft(user_id: str) -> dict | None:
    row = await fetchone("SELECT * FROM drafts WHERE user_id = ?", (user_id,))
    return _draft(row) if row else None


async def delete_draft(user_id: str):
    await execute("DELETE FROM drafts WHERE user_id = ?", (user_id,))


async def list_drafts() -> list[dict]:
    return [_draft(row) for row in await fetchall("SELECT * FROM drafts")]
