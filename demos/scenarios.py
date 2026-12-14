"""
Группа «Сценарии»: диалоги из нескольких шагов (§4.3 TZ.md).

Анкета хранит состояние в БД и переживает рестарт, викторина — в памяти. Каждый шаг
просит следующее сообщение через router.expect; нажатия идут под тем же замком
пользователя, поэтому ответ текстом и кнопка не перемешают шаги.

Кнопки анкеты несут её токен: кнопка от прошлой анкеты или повторное нажатие просто
ничего не делает. Фото в черновике — только file_id, сам файл бот забирает в память
на время предпросмотра (§5 TZ.md).
"""

import secrets
from datetime import timedelta

import db
import dispatch
import fuzzy
import image_utils
import interactive
import router
import texts
import timeutil
from common import neutralize_mass_mentions
from config import INPUT_TIMEOUT_MIN
from registry import Ctx, demo, on_startup

GROUP = "Сценарии"

_ACTION_SKIP = "wizard_skip"
_ACTION_FINISH = "wizard_finish"

_STEP_NAME, _STEP_COUNT, _STEP_DATE, _STEP_PHOTO, _STEP_PREVIEW = "name", "count", "date", "photo", "preview"

_NAME_MAX = 100
_COUNT_MIN, _COUNT_MAX = 1, 1000
_SKIP = "пропустить"


# ---------------------------------------------------------------------------
# wizard
# ---------------------------------------------------------------------------

def _date_example() -> str:
    return timeutil.fmt((timeutil.now_utc() + timedelta(days=7)).replace(minute=0))


def _check_name(text: str):
    name = " ".join(text.split())
    if not 1 <= len(name) <= _NAME_MAX:
        return None, texts.WIZARD_NAME_ERROR.format(max=_NAME_MAX)
    return name, None


def _check_count(text: str):
    try:
        count = int(text)
    except ValueError:
        count = None
    if count is None or not _COUNT_MIN <= count <= _COUNT_MAX:
        return None, texts.WIZARD_COUNT_ERROR.format(min=_COUNT_MIN, max=_COUNT_MAX)
    return count, None


def _check_date(text: str):
    moment = timeutil.parse_local(text)
    if moment is None:
        return None, texts.WIZARD_DATE_ERROR.format(example=_date_example())
    if moment <= timeutil.now_utc():
        return None, texts.WIZARD_DATE_PAST
    return timeutil.to_iso(moment), None


# Шаг -> проверка ответа и следующий шаг.
_TEXT_STEPS = {
    _STEP_NAME: (_check_name, _STEP_COUNT),
    _STEP_COUNT: (_check_count, _STEP_DATE),
    _STEP_DATE: (_check_date, _STEP_PHOTO),
}


def _wait(ctx: Ctx):
    router.expect(ctx, _wizard_answer, _wizard_end)


async def _wizard_end(user_id: str):
    await db.delete_draft(user_id)


def _preview_text(data: dict) -> str:
    return texts.WIZARD_PREVIEW.format(name=neutralize_mass_mentions(data["name"]), count=data["count"],
                                       date=timeutil.fmt(timeutil.from_iso(data["date"])))


async def _show_preview(ctx: Ctx, data: dict):
    file_ids = None
    if data.get("photo"):
        image = await image_utils.load_compressed(data["photo"])
        if image is None:
            del data["photo"]
            await ctx.reply(texts.IMAGE_FAILED)
            await _go_to(ctx, _STEP_PHOTO, data)
            return
        content, ext, _ = image
        file_id = await interactive.upload_bytes(ctx.channel_id, f"preview.{ext}", content)
        file_ids = [file_id] if file_id else None
    token = data["token"]
    await ctx.reply(f"{_preview_text(data)}\n\n{texts.WIZARD_CONFIRM}", file_ids=file_ids, actions=[
        ctx.button(texts.BTN_WIZARD_OK, _ACTION_FINISH, style="primary", draft=token, answer="yes"),
        ctx.button(texts.BTN_WIZARD_CANCEL, _ACTION_FINISH, draft=token, answer="no"),
    ])


async def _go_to(ctx: Ctx, step: str, data: dict):
    await db.save_draft(ctx.user_id, step, data)
    _wait(ctx)
    if step == _STEP_NAME:
        await ctx.reply(texts.WIZARD_NAME_PROMPT)
    elif step == _STEP_COUNT:
        await ctx.reply(texts.WIZARD_COUNT_PROMPT)
    elif step == _STEP_DATE:
        await ctx.reply(texts.WIZARD_DATE_PROMPT.format(example=_date_example()))
    elif step == _STEP_PHOTO:
        await ctx.reply(texts.WIZARD_PHOTO_PROMPT, [ctx.button(texts.BTN_SKIP, _ACTION_SKIP, draft=data["token"])])
    else:
        await _show_preview(ctx, data)


@demo("wizard", group=GROUP, label="Анкета", about="анкета из нескольких шагов с предпросмотром", dm_only=True)
async def wizard(ctx):
    # Команда только в личке: router запускает её под замком пользователя.
    data = {"token": secrets.token_hex(4), "channel_id": ctx.channel_id, "username": ctx.username}
    await _go_to(ctx, _STEP_NAME, data)


async def _answer_photo(ctx: Ctx, data: dict, text: str):
    if ctx.file_ids:
        problem = await image_utils.file_problem(ctx.file_ids[0])
        if problem:
            _wait(ctx)
            await ctx.reply(problem)
            return
        data["photo"] = ctx.file_ids[0]
    elif text.lower() != _SKIP:
        _wait(ctx)
        await ctx.reply(texts.WIZARD_PHOTO_EXPECTED)
        return
    await _go_to(ctx, _STEP_PREVIEW, data)


async def _wizard_answer(ctx: Ctx, text: str):
    draft = await db.get_draft(ctx.user_id)
    if draft is None:  # анкету закрыли кнопкой, а сообщение уже стояло в очереди
        await ctx.reply(texts.WELCOME.format(prefix=ctx.prefix))
        return
    step, data = draft["step"], draft["data"]
    if step == _STEP_PHOTO:
        await _answer_photo(ctx, data, text)
    elif step == _STEP_PREVIEW:
        _wait(ctx)
        await ctx.reply(texts.WIZARD_USE_BUTTONS)
    else:
        check, next_step = _TEXT_STEPS[step]
        value, error = check(text)
        if error:
            _wait(ctx)
            await ctx.reply(error)
        else:
            data[step] = value
            await _go_to(ctx, next_step, data)


async def _on_skip(payload: dict) -> dict:
    ctx = Ctx.from_click(payload)
    token = (payload.get("context") or {}).get("draft")
    async with router.user_lock(ctx.user_id):
        draft = await db.get_draft(ctx.user_id)
        if draft is None or draft["step"] != _STEP_PHOTO or draft["data"]["token"] != token:
            return {}
        await _go_to(ctx, _STEP_PREVIEW, draft["data"])
    return interactive.update_response(texts.WIZARD_PHOTO_PROMPT)


async def _on_finish(payload: dict) -> dict:
    context = payload.get("context") or {}
    ctx = Ctx.from_click(payload)
    async with router.user_lock(ctx.user_id):
        draft = await db.get_draft(ctx.user_id)
        if draft is None or draft["step"] != _STEP_PREVIEW or draft["data"]["token"] != context.get("draft"):
            return {}  # двойной клик или кнопка от прошлой анкеты
        router.stop_waiting(ctx.user_id)
        await db.delete_draft(ctx.user_id)
    outcome = texts.WIZARD_DONE if context.get("answer") == "yes" else texts.WIZARD_CANCELLED
    # В предпросмотре может быть картинка: update_response стёр бы её из поста.
    await interactive.patch_post(ctx.post_id, f"{_preview_text(draft['data'])}\n\n{outcome}")
    return {}


@on_startup
async def _restore_wizards():
    """Анкеты из БД снова ждут ответ, срок считается от последнего шага."""
    for draft in await db.list_drafts():
        data = draft["data"]
        ctx = Ctx(user_id=draft["user_id"], username=data["username"], channel_id=data["channel_id"],
                  post_id="", is_dm=True)
        age = (timeutil.now_utc() - timeutil.from_iso(draft["updated_at"])).total_seconds()
        router.expect(ctx, _wizard_answer, _wizard_end, seconds=max(0, INPUT_TIMEOUT_MIN * 60 - age))


# ---------------------------------------------------------------------------
# quiz
# ---------------------------------------------------------------------------

# user_id -> номер вопроса и счёт. Результаты не храним: в конце бот показывает счёт и забывает.
_quizzes: dict[str, dict] = {}


async def _quiz_end(user_id: str):
    _quizzes.pop(user_id, None)


@demo("quiz", group=GROUP, label="Викторина", about="мини-викторина, опечатки в ответах прощаются", dm_only=True)
async def quiz(ctx):
    _quizzes[ctx.user_id] = {"index": 0, "score": 0}
    router.expect(ctx, _quiz_answer, _quiz_end)
    await ctx.reply(f"{texts.QUIZ_INTRO}\n\n{texts.QUIZ[0][0]}")


async def _quiz_answer(ctx: Ctx, text: str):
    if not text:
        router.expect(ctx, _quiz_answer, _quiz_end)
        await ctx.reply(texts.TEXT_EXPECTED)
        return
    state = _quizzes[ctx.user_id]
    _, answers = texts.QUIZ[state["index"]]
    right = any(fuzzy.is_match(text, answer) for answer in answers)
    state["score"] += int(right)
    state["index"] += 1
    verdict = texts.QUIZ_RIGHT if right else texts.QUIZ_WRONG.format(answer=answers[0])
    if state["index"] < len(texts.QUIZ):
        router.expect(ctx, _quiz_answer, _quiz_end)
        await ctx.reply(f"{verdict}\n\n{texts.QUIZ[state['index']][0]}")
    else:
        del _quizzes[ctx.user_id]
        await ctx.reply(f"{verdict}\n\n{texts.QUIZ_RESULT.format(score=state['score'], total=len(texts.QUIZ))}")


dispatch.register(_ACTION_SKIP, _on_skip)
dispatch.register(_ACTION_FINISH, _on_finish)
