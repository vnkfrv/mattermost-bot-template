"""
Разбор сообщений и нажатий (§2.4 TZ.md).

Порядок проверки сообщения:
  1) «отмена» и активное ожидание ввода: сообщение идёт туда, команды не распознаются;
  2) известная команда — запуск, первое слово без учёта регистра, остальное — параметр;
  3) всё остальное — приветствие.

Команды идут отдельными задачами: долгая (LLM, файлы) не должна задерживать ответ на
нажатие и следующие сообщения. Ответ на ожидание, наоборот, обрабатывается под замком
пользователя: так второе быстрое сообщение дождётся, пока сценарий разберёт первое.
Команды «только в личке» (сценарии, приём файлов) тоже идут под замком: они просят
следующее сообщение, и оно не должно успеть прийти раньше, чем команда начнёт его ждать.

Сценарий просит следующее сообщение вызовом expect(). Ожидание живёт в памяти; если
сценарий должен пережить рестарт, он хранит своё состояние в БД и снова вызывает
expect() при старте (см. registry.on_startup).
"""

import asyncio
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

import dispatch
import interactive
import logutil
import registry
import texts
from config import INPUT_TIMEOUT_MIN, log
from registry import Ctx, Demo

_TEXT_MENU = "text_msg"
_BUTTON_MENU = "buttons"
_CANCEL = "отмена"

# Запущенные команды (держим ссылки, иначе их может собрать GC; main дожидается их при остановке).
background: set[asyncio.Task] = set()


@dataclass
class _Waiting:
    handler: Callable[[Ctx, str], Awaitable]   # получит ctx ответа и его текст
    ctx: Ctx                                   # куда писать, если ответа не будет
    deadline: float
    on_end: Callable[[str], Awaitable] | None  # есть у сценариев: уборка при отмене и просрочке


# user_id -> что ждёт следующее сообщение. Только личка: в канале бот видит лишь
# сообщения с упоминанием.
_waiting: dict[str, _Waiting] = {}
_locks: dict[str, asyncio.Lock] = {}


def user_lock(user_id: str) -> asyncio.Lock:
    """Замок пользователя: его сообщения и нажатия в сценарии идут по очереди (FIFO)."""
    return _locks.setdefault(user_id, asyncio.Lock())


def expect(ctx: Ctx, handler, on_end=None, seconds: float | None = None):
    """Следующее сообщение пользователя получит handler(ctx, text). Вызывать ДО отправки
    вопроса, чтобы быстрый ответ не проскочил мимо. После ответа ожидание снято: нужен
    ещё ответ — вызвать expect снова. on_end(user_id) — уборка, если сценарий прервут;
    его наличие делает ожидание сценарием: кнопки меню его не прерывают."""
    timeout = INPUT_TIMEOUT_MIN * 60 if seconds is None else seconds
    _waiting[ctx.user_id] = _Waiting(handler, ctx, time.monotonic() + timeout, on_end)


def stop_waiting(user_id: str):
    _waiting.pop(user_id, None)


async def _run(demo: Demo, ctx: Ctx, *args):
    try:
        await demo.handler(ctx, *args)
    except Exception as e:  # noqa: BLE001 — сбой команды не должен оставлять пользователя без ответа
        log.error("Ошибка команды %s (%s): %s", demo.name, ctx.user_id, logutil.brief(e),
                  exc_info=logutil.tracebacks_enabled())
        await ctx.reply(texts.GENERIC_ERROR)


def _spawn(coro):
    task = asyncio.create_task(coro)
    background.add(task)
    task.add_done_callback(background.discard)


async def _run_locked(demo: Demo, ctx: Ctx, *args):
    async with user_lock(ctx.user_id):
        await _run(demo, ctx, *args)


async def _launch(demo: Demo, ctx: Ctx, *args, locked: bool):
    """Запуск команды. locked — замок пользователя уже взят (запуск из сообщения).
    Команда «только в личке» может ждать следующее сообщение, поэтому идёт под замком:
    при запуске из сообщения выполняется сразу, иначе — задачей, которая возьмёт замок.
    Иначе сообщение, присланное сразу за командой, обработалось бы раньше неё (приветствие
    вместо ответа, а сценарий потом ждал бы зря). Остальные команды — фоном, без замка."""
    if not demo.dm_only:
        _spawn(_run(demo, ctx, *args))
    elif locked:
        await _run(demo, ctx, *args)
    else:
        _spawn(_run_locked(demo, ctx, *args))


def _refusal(demo: Demo, ctx: Ctx) -> str | None:
    """Почему команду нельзя запустить здесь и сейчас; None — можно."""
    if demo.dm_only and not ctx.is_dm:
        return texts.DM_ONLY
    if not demo.configured:
        return texts.NOT_CONFIGURED.format(what=texts.FEATURE_HINTS[demo.needs])
    return None


def _arg_answer(demo: Demo):
    """Обработчик ответа на вопрос о параметре команды."""
    async def answer(ctx: Ctx, text: str):
        if text:
            await _launch(demo, ctx, text, locked=True)
        else:  # прислали только файл: ждём дальше
            expect(ctx, answer)
            await ctx.reply(texts.TEXT_EXPECTED)
    return answer


async def _launch_text(demo: Demo, ctx: Ctx, value: str):
    refusal = _refusal(demo, ctx)
    if refusal:
        await ctx.reply(refusal)
    elif demo.arg is None:
        await _launch(demo, ctx, locked=True)
    elif value:
        await _launch(demo, ctx, value, locked=True)
    elif ctx.is_dm:
        expect(ctx, _arg_answer(demo))
        await ctx.reply(texts.ARG_PROMPT.format(label=demo.arg.label.lower()))
    else:
        await ctx.reply(texts.ARG_HINT.format(prefix=ctx.prefix, name=demo.name, example=demo.arg.example))


async def _answer_waiting(waiting: _Waiting, ctx: Ctx, text: str):
    del _waiting[ctx.user_id]
    if text.lower() == _CANCEL:
        if waiting.on_end:
            await waiting.on_end(ctx.user_id)
        await ctx.reply(texts.CANCELLED)
        return
    try:
        await waiting.handler(ctx, text)
    except Exception as e:  # noqa: BLE001 — при сбое пользователь остаётся на том же шаге
        log.error("Ошибка обработки ответа (%s): %s", ctx.user_id, logutil.brief(e),
                  exc_info=logutil.tracebacks_enabled())
        expect(ctx, waiting.handler, waiting.on_end)
        await ctx.reply(texts.GENERIC_ERROR)


async def _route(ctx: Ctx, text: str):
    parts = text.split(maxsplit=1)
    word = parts[0].lower() if parts else ""
    value = parts[1] if len(parts) > 1 else ""
    demo = registry.find(word)
    if word == _TEXT_MENU:
        await ctx.reply(registry.text_menu(ctx))
    elif word == _BUTTON_MENU:
        await ctx.reply(texts.BUTTON_MENU_TITLE, props=registry.button_menu(ctx))
    elif demo is not None:
        await _launch_text(demo, ctx, value)
    else:
        await ctx.reply(texts.WELCOME.format(prefix=ctx.prefix))


async def handle_message(post: dict, user_id: str, username: str, text: str, channel_id: str, is_dm: bool):
    """text — сообщение без упоминания бота."""
    ctx = Ctx(user_id=user_id, username=username, channel_id=channel_id, post_id=post["id"], is_dm=is_dm,
              root_id=post.get("root_id") or "", file_ids=tuple(post.get("file_ids") or ()))
    async with user_lock(user_id):
        waiting = _waiting.get(user_id) if is_dm else None
        if waiting is not None:
            await _answer_waiting(waiting, ctx, text)
        else:
            await _route(ctx, text)


async def expire_waiting():
    """Снимает ожидания без ответа дольше INPUT_TIMEOUT_MIN (вызывается из планировщика)."""
    now = time.monotonic()
    for user_id in [u for u, w in _waiting.items() if w.deadline <= now]:
        async with user_lock(user_id):
            waiting = _waiting.get(user_id)
            if waiting is None or waiting.deadline > now:  # пока ждали замок, пришёл ответ
                continue
            del _waiting[user_id]
            if waiting.on_end:
                await waiting.on_end(user_id)
            await waiting.ctx.reply(texts.WAIT_EXPIRED)


def _arg_max(demo: Demo) -> int:
    """Наибольшая длина параметра в модалке: та же граница проверяется и при отправке —
    max_length действует только в браузере."""
    return 3000 if demo.arg.long else 150


def _arg_dialog(demo: Demo, ctx: Ctx) -> dict:
    """Модалка с параметром команды."""
    return {
        "callback_id": registry.DIALOG_ARG,
        "title": demo.label,
        "submit_label": texts.BTN_SUBMIT,
        "state": ctx.state(cmd=demo.name),
        "elements": [{
            "display_name": demo.arg.label,
            "name": "value",
            "type": "textarea" if demo.arg.long else "text",
            "placeholder": demo.arg.example,
            "max_length": _arg_max(demo),
        }],
    }


async def _on_demo_button(payload: dict) -> dict:
    ctx = Ctx.from_click(payload)
    demo = registry.find((payload.get("context") or {}).get("cmd"))
    if demo is None:  # кнопка из старого меню, команды уже нет
        await ctx.reply(texts.STALE_BUTTON.format(prefix=ctx.prefix))
        return {}
    waiting = _waiting.get(ctx.user_id)
    if waiting is not None and waiting.on_end is not None:
        await ctx.reply(texts.FINISH_SCENARIO)
        return {}
    stop_waiting(ctx.user_id)  # простой вопрос о параметре нажатие отменяет

    refusal = _refusal(demo, ctx)
    if refusal:
        await ctx.reply(refusal)
    elif demo.arg is None:
        await _launch(demo, ctx, locked=False)
    elif not await interactive.open_dialog(ctx.trigger_id, _arg_dialog(demo, ctx)):
        await ctx.reply(texts.DIALOG_FAILED)
    return {}


async def _on_arg_dialog(payload: dict, state: dict) -> dict:
    ctx = Ctx.from_dialog(payload, state)
    demo = registry.find(state.get("cmd"))
    if demo is None or demo.arg is None:
        return {"error": texts.STALE_BUTTON.format(prefix=ctx.prefix)}
    raw = (payload.get("submission") or {}).get("value")
    value = str(raw if raw is not None else "").strip()
    if not value:
        return {"errors": {"value": texts.FIELD_EMPTY}}
    if len(value) > _arg_max(demo):
        return {"errors": {"value": texts.FIELD_TOO_LONG.format(max=_arg_max(demo))}}
    await _launch(demo, ctx, value, locked=False)
    return {}


def register_actions():
    dispatch.register(registry.ACTION_DEMO, _on_demo_button)
    dispatch.register_dialog(registry.DIALOG_ARG, _on_arg_dialog)
