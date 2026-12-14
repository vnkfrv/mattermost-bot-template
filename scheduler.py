"""
Планировщик: раз в SCHEDULER_TICK_SEC выполняет шаг tick() и снимает просроченные
ожидания ввода. Повторяющийся сбой (например, MM недоступен) пишется в лог не на
каждом шаге, а раз в 5 минут.
"""

import asyncio

import health
import logutil
import router
from config import SCHEDULER_TICK_SEC, log


async def tick():
    health.mark_tick()
    await _guarded("waiting", "снятие просроченных ожиданий", router.expire_waiting())


async def _guarded(key: str, what: str, coro):
    """Выполняет шаг; неожиданная ошибка — одна строка в лог (повторы — раз в 5 мин)."""
    try:
        await coro
    except Exception as e:  # noqa: BLE001 — один сбой не должен останавливать остальное
        logutil.warn_throttled(log, f"scheduler:{key}", "Планировщик: ошибка (%s): %s", what, logutil.brief(e))
    else:
        logutil.reset_throttle(f"scheduler:{key}")


async def run():
    log.info("Планировщик запущен: шаг %d с", SCHEDULER_TICK_SEC)
    while True:
        await _guarded("tick", "шаг планировщика", tick())
        await asyncio.sleep(SCHEDULER_TICK_SEC)
