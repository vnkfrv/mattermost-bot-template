"""Группа «Сообщения»: базовые возможности постов (§4.1 TZ.md)."""

import asyncio

import common
import db
import health
import interactive
import texts
import timeutil
from common import driver, neutralize_mass_mentions, run_in_thread
from config import FEATURES, SCHEDULER_TICK_SEC
from registry import Arg, demo

GROUP = "Сообщения"

_CARD_COLOR = "#2D9CDB"
_REACTION = "white_check_mark"
_COUNTDOWN_FROM = 5


@demo("echo", group=GROUP, label="Эхо", about="повторяет текст",
      arg=Arg("<текст>", "Текст", example="привет", long=True))
async def echo(ctx, text):
    await ctx.reply(neutralize_mass_mentions(text))


@demo("me", group=GROUP, label="Мой профиль", about="показывает ваш профиль")
async def me(ctx):
    user = await run_in_thread(driver.users.get_user, ctx.user_id)
    full_name = " ".join(filter(None, (user.get("first_name"), user.get("last_name"))))
    await ctx.reply(texts.ME.format(username=user.get("username"), full_name=full_name or texts.NOT_SPECIFIED,
                                    user_id=ctx.user_id))


def _configured(feature: str) -> str:
    return texts.STATUS_CONFIGURED if FEATURES[feature] else texts.STATUS_NOT_CONFIGURED


@demo("status", group=GROUP, label="Статус бота", about="аптайм, связь с Tag, что настроено")
async def status(ctx):
    _, info = health.snapshot(SCHEDULER_TICK_SEC)
    await ctx.reply(texts.STATUS.format(
        uptime=timeutil.fmt_duration(health.uptime_sec()),
        websocket=texts.STATUS_YES if info["websocket"] == "connected" else texts.STATUS_NO,
        database=texts.STATUS_DB_OK if await db.ping() else texts.STATUS_DB_FAILED,
        llm=_configured("llm"),
        mail=_configured("mail"),
    ))


@demo("format", group=GROUP, label="Оформление", about="оформление: markdown и карточка-рамка")
async def format_text(ctx):
    card = {
        "color": _CARD_COLOR,
        "title": texts.FORMAT_CARD_TITLE,
        "text": texts.FORMAT_CARD_TEXT,
        "fields": [
            {"short": True, "title": texts.FORMAT_CARD_FIELD_1, "value": texts.FORMAT_CARD_VALUE_1},
            {"short": True, "title": texts.FORMAT_CARD_FIELD_2, "value": texts.FORMAT_CARD_VALUE_2},
        ],
    }
    await ctx.reply(texts.FORMAT, props={"attachments": [card]})


@demo("thread", group=GROUP, label="Ответ в тред", about="отвечает в тред")
async def thread(ctx):
    await ctx.reply(texts.THREAD_REPLY, root_id=ctx.root_id or ctx.post_id)


@demo("reaction", group=GROUP, label="Реакция", about="ставит реакцию на сообщение")
async def reaction(ctx):
    await run_in_thread(driver.reactions.create_reaction,
                        {"user_id": common.BOT_ID, "post_id": ctx.post_id, "emoji_name": _REACTION})
    await ctx.reply(texts.REACTION_DONE)


@demo("edit", group=GROUP, label="Правка поста", about="обратный отсчёт в одном посте, затем удаление")
async def edit(ctx):
    post_id = await ctx.reply(texts.EDIT_COUNTDOWN.format(n=_COUNTDOWN_FROM))
    if post_id is None:
        return
    for n in range(_COUNTDOWN_FROM - 1, -1, -1):
        await asyncio.sleep(1)
        await interactive.patch_post(post_id, texts.EDIT_COUNTDOWN.format(n=n))
    await asyncio.sleep(1)
    await interactive.delete_post(post_id)
