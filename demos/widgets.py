"""
Группа «Интерактив»: выпадающий список, модалка, эфемерные сообщения, подтверждение и
экраны на месте (§4.2 TZ.md).

Обработчики нажатий здесь отвечают обновлением нажатого поста (update): в личке
эфемерный ответ не отображается, а новое сообщение на каждое нажатие захламило бы ленту.
"""

import time
from datetime import datetime
from urllib.parse import urlparse

import common
import dispatch
import interactive
import texts
import timeutil
from common import driver, neutralize_mass_mentions, run_in_thread
from config import BOT_USERNAME
from registry import Ctx, demo

GROUP = "Интерактив"

_ACTION_SELECT = "select_pick"
_ACTION_FORM = "form_open"
_ACTION_EPHEMERAL_THREAD = "ephemeral_thread"
_ACTION_EPHEMERAL_FEED = "ephemeral_feed"
_ACTION_CONFIRM = "confirm_answer"
_ACTION_PAGE = "page_show"
_DIALOG_FORM = "demo_form"

_COUNT_MIN, _COUNT_MAX = 1, 100
# Наибольшая длина полей формы. max_length действует только в браузере: отправку можно
# собрать вручную, поэтому бот проверяет то же самое сам.
_FIELD_MAX = {"title": 150, "about": 3000, "count": 10, "link": 500, "choice": 50, "user": 64,
              "variant": 50, "day": 20, "moment": 40}
_CONFIRM_TTL_SEC = 60
# Сколько помним отвеченные вопросы: дольше живёт только сама кнопка в чате, а после
# срока ответа она и так не сработает.
_ANSWERED_KEEP_SEC = 2 * _CONFIRM_TTL_SEC


def _options(labels: dict) -> list:
    return [{"text": text, "value": value} for value, text in labels.items()]


# ---------------------------------------------------------------------------
# select
# ---------------------------------------------------------------------------

def _select_action(ctx: Ctx, default: str | None = None) -> dict:
    return ctx.select(texts.SELECT_PLACEHOLDER, _ACTION_SELECT, _options(texts.SELECT_OPTIONS), default=default)


@demo("select", group=GROUP, label="Выбор из списка", about="выпадающий список в сообщении")
async def select(ctx):
    await ctx.reply(texts.SELECT_PROMPT, [_select_action(ctx)])


async def _on_select(payload: dict) -> dict:
    value = (payload.get("context") or {}).get("selected_option")
    choice = texts.SELECT_OPTIONS.get(value)
    if choice is None:  # значение не подписано: настоящий клиент такого не пришлёт
        return {"ephemeral_text": texts.SELECT_UNKNOWN}
    return interactive.update_response(texts.SELECT_CHOSEN.format(choice=choice),
                                       [_select_action(Ctx.from_click(payload), default=value)])


# ---------------------------------------------------------------------------
# modal
# ---------------------------------------------------------------------------

def _form(ctx: Ctx, with_dates: bool = True) -> dict:
    labels = texts.FORM_FIELDS
    dates = [
        {"display_name": labels["day"], "name": "day", "type": "date", "optional": True},
        {"display_name": labels["moment"], "name": "moment", "type": "datetime", "optional": True},
    ]
    return {
        "callback_id": _DIALOG_FORM,
        "title": texts.FORM_TITLE,
        "introduction_text": texts.FORM_INTRO,
        "submit_label": texts.BTN_SUBMIT,
        "state": ctx.state(),
        "elements": [
            {"display_name": labels["title"], "name": "title", "type": "text", "max_length": _FIELD_MAX["title"]},
            {"display_name": labels["about"], "name": "about", "type": "textarea", "optional": True,
             "max_length": _FIELD_MAX["about"]},
            {"display_name": labels["count"], "name": "count", "type": "text", "subtype": "number",
             "max_length": _FIELD_MAX["count"], "help_text": texts.FORM_COUNT_HELP},
            {"display_name": labels["link"], "name": "link", "type": "text", "subtype": "url", "optional": True,
             "max_length": _FIELD_MAX["link"], "help_text": texts.FORM_LINK_HELP},
            {"display_name": labels["choice"], "name": "choice", "type": "select",
             "options": _options(texts.SELECT_OPTIONS)},
            {"display_name": labels["user"], "name": "user", "type": "select", "data_source": "users",
             "optional": True},
            {"display_name": labels["agree"], "name": "agree", "type": "bool", "placeholder": texts.FORM_AGREE_HINT,
             "optional": True},
            {"display_name": labels["variant"], "name": "variant", "type": "radio",
             "options": _options(texts.FORM_VARIANTS), "default": "first"},
            *(dates if with_dates else []),
        ],
    }


async def _open_form(ctx: Ctx):
    if await interactive.open_dialog(ctx.trigger_id, _form(ctx)):
        return
    # Поля дат появились в Mattermost недавно: старый сервер откажет всей форме из-за них.
    if not await interactive.open_dialog(ctx.trigger_id, _form(ctx, with_dates=False)):
        await ctx.reply(texts.DIALOG_FAILED)


@demo("modal", group=GROUP, label="Форма", about="модальное окно со всеми типами полей")
async def modal(ctx):
    if ctx.trigger_id:
        await _open_form(ctx)
    else:
        await ctx.reply(texts.MODAL_PROMPT, [ctx.button(texts.BTN_OPEN_FORM, _ACTION_FORM)])


async def _on_form_button(payload: dict) -> dict:
    await _open_form(Ctx.from_click(payload))
    return {}


def _text(submission: dict, name: str) -> str:
    return str(submission.get(name) if submission.get(name) is not None else "").strip()


def _is_web_link(value: str) -> bool:
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _form_errors(submission: dict) -> dict:
    """Проверка на стороне бота: ошибки показываются под полями, форма остаётся открытой."""
    errors = {}
    for name, limit in _FIELD_MAX.items():
        if len(_text(submission, name)) > limit:
            errors[name] = texts.FIELD_TOO_LONG.format(max=limit)
    if errors:
        return errors
    if not _text(submission, "title"):
        errors["title"] = texts.FIELD_EMPTY
    try:
        in_range = _COUNT_MIN <= int(_text(submission, "count")) <= _COUNT_MAX
    except ValueError:
        in_range = False
    if not in_range:
        errors["count"] = texts.FORM_COUNT_ERROR
    link = _text(submission, "link")
    if link and not _is_web_link(link):
        errors["link"] = texts.FORM_LINK_ERROR
    return errors


def _show_day(value: str) -> str:
    """Поле date приходит как '2026-11-19', без времени и часового пояса."""
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return value


def _show_moment(value: str) -> str:
    """Поле datetime приходит в UTC ('2026-11-20T03:00:00Z'), показываем по Москве."""
    try:
        return timeutil.fmt(timeutil.from_iso(value))
    except ValueError:
        return value


async def _username(user_id: str) -> str:
    """Логин выбранного пользователя; пустая строка, если не выбран."""
    if not user_id:
        return ""
    try:
        user = await run_in_thread(driver.users.get_user, user_id)
    except common.NOT_AVAILABLE:
        return user_id
    return user.get("username") or user_id


async def _form_result(submission: dict) -> str:
    username = await _username(_text(submission, "user"))
    values = {
        "title": _text(submission, "title"),
        "about": _text(submission, "about"),
        "count": _text(submission, "count"),
        "link": _text(submission, "link"),
        "choice": texts.SELECT_OPTIONS.get(_text(submission, "choice"), ""),
        "user": f"`{username}`" if username else "",
        "agree": texts.FORM_YES if submission.get("agree") else texts.FORM_NO,
        "variant": texts.FORM_VARIANTS.get(_text(submission, "variant"), ""),
        "day": _show_day(_text(submission, "day")),
        "moment": _show_moment(_text(submission, "moment")),
    }
    lines = [texts.FORM_RESULT_TITLE]
    for name, label in texts.FORM_FIELDS.items():
        value = neutralize_mass_mentions(values[name]) or texts.NOT_SPECIFIED
        lines.append(texts.FORM_RESULT_LINE.format(label=label, value=value))
    return "\n".join(lines)


async def _on_form(payload: dict, state: dict) -> dict:
    submission = payload.get("submission") or {}
    errors = _form_errors(submission)
    if errors:
        return {"errors": errors}
    await Ctx.from_dialog(payload, state).reply(await _form_result(submission))
    return {}


# ---------------------------------------------------------------------------
# ephemeral
# ---------------------------------------------------------------------------

@demo("ephemeral", group=GROUP, label="Эфемерное сообщение", about="сообщение, видное только вам: в тред и в ленту")
async def ephemeral(ctx):
    if ctx.is_dm:
        await ctx.reply(texts.EPHEMERAL_DM.format(bot=BOT_USERNAME))
        return
    await ctx.reply(texts.EPHEMERAL_PROMPT, [ctx.button(texts.BTN_EPHEMERAL_THREAD, _ACTION_EPHEMERAL_THREAD),
                                             ctx.button(texts.BTN_EPHEMERAL_FEED, _ACTION_EPHEMERAL_FEED)])


async def _on_ephemeral_thread(_payload: dict) -> dict:
    """Ответ на нажатие: Mattermost сам кладёт его в тред нажатого поста, права не нужны."""
    return {"ephemeral_text": texts.EPHEMERAL_THREAD}


async def _on_ephemeral_feed(payload: dict) -> dict:
    """REST /posts/ephemeral попадает в общую ленту, но доступен только system admin."""
    ctx = Ctx.from_click(payload)
    post = {"channel_id": ctx.channel_id, "message": texts.EPHEMERAL_FEED}
    try:
        await run_in_thread(driver.posts.create_ephemeral_post, {"user_id": ctx.user_id, "post": post})
    except common.NOT_AVAILABLE:
        await ctx.reply(texts.EPHEMERAL_NO_ROLE)
    return {}


# ---------------------------------------------------------------------------
# confirm
# ---------------------------------------------------------------------------

# post_id -> когда ответили. Первое нажатие снимает кнопки, но клиент мог ещё не успеть
# их убрать: второе нажатие не должно выполнить действие повторно.
_answered: dict[str, float] = {}


def _first_answer(post_id: str) -> bool:
    now = time.monotonic()
    for key in [k for k, t in _answered.items() if now - t > _ANSWERED_KEEP_SEC]:
        del _answered[key]
    if post_id in _answered:
        return False
    _answered[post_id] = now
    return True


@demo("confirm", group=GROUP, label="Подтверждение", about="вопрос «Да» или «Нет» с ограничением по времени")
async def confirm(ctx):
    context = {"uid": ctx.user_id, "exp": int(time.time()) + _CONFIRM_TTL_SEC}
    await ctx.reply(texts.CONFIRM_QUESTION, [
        ctx.button(texts.BTN_YES, _ACTION_CONFIRM, style="primary", answer="yes", **context),
        ctx.button(texts.BTN_NO, _ACTION_CONFIRM, answer="no", **context),
    ])


async def _on_confirm(payload: dict) -> dict:
    context = payload.get("context") or {}
    if payload.get("user_id") != context.get("uid"):
        return {"ephemeral_text": texts.CONFIRM_NOT_YOURS}
    if not _first_answer(payload.get("post_id") or ""):
        return {}
    if time.time() > int(context.get("exp") or 0):
        return interactive.update_response(texts.CONFIRM_EXPIRED)
    return interactive.update_response(texts.CONFIRM_YES if context.get("answer") == "yes" else texts.CONFIRM_NO)


# ---------------------------------------------------------------------------
# pages
# ---------------------------------------------------------------------------

def _page_actions(ctx: Ctx, page: int) -> list:
    actions = []
    if page > 0:
        actions.append(ctx.button(texts.BTN_BACK, _ACTION_PAGE, page=page - 1))
    if page < len(texts.PAGES) - 1:
        actions.append(ctx.button(texts.BTN_FORWARD, _ACTION_PAGE, page=page + 1))
    return actions


@demo("pages", group=GROUP, label="Экраны", about="экраны, которые сменяются на месте")
async def pages(ctx):
    await ctx.reply(texts.PAGES[0], _page_actions(ctx, 0))


async def _on_page(payload: dict) -> dict:
    page = int((payload.get("context") or {}).get("page") or 0)
    return interactive.update_response(texts.PAGES[page], _page_actions(Ctx.from_click(payload), page))


dispatch.register(_ACTION_SELECT, _on_select)
dispatch.register(_ACTION_FORM, _on_form_button)
dispatch.register(_ACTION_EPHEMERAL_THREAD, _on_ephemeral_thread)
dispatch.register(_ACTION_EPHEMERAL_FEED, _on_ephemeral_feed)
dispatch.register(_ACTION_CONFIRM, _on_confirm)
dispatch.register(_ACTION_PAGE, _on_page)
dispatch.register_dialog(_DIALOG_FORM, _on_form)
