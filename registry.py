"""
Реестр демо-команд (§6.2 TZ.md): одна функция и одна запись дают и текстовую команду,
и кнопку. Оба меню строятся отсюда, поэтому всегда совпадают.

    @demo("echo", group="Сообщения", label="Эхо", about="повторяет текст",
          arg=Arg("<текст>", "Текст", example="привет"))
    async def echo(ctx, text):
        await ctx.reply(text)

Функция получает Ctx, а параметр — только если он описан в arg. Откуда пришёл запуск,
она не знает: сообщение или нажатие выглядят для неё одинаково.
"""

from dataclasses import dataclass

import dispatch
import interactive
import texts
from config import BOT_USERNAME, FEATURES

# Действие кнопки меню (context.action) и callback модалки с параметром команды.
ACTION_DEMO = "demo"
DIALOG_ARG = "demo_arg"


@dataclass(frozen=True)
class Arg:
    """Параметр команды. В тексте идёт в строке команды, для кнопки становится полем модалки."""
    usage: str             # как показан в списке команд: «<текст>»
    label: str             # подпись поля и вопрос следующим сообщением
    example: str           # пример для подсказки в канале
    long: bool = False     # многострочное поле модалки


@dataclass(frozen=True)
class Demo:
    name: str
    group: str
    label: str             # надпись на кнопке и заголовок модалки (до 24 символов)
    about: str             # одна строка в списке команд
    handler: object
    arg: Arg | None = None
    # Только в личке: нужен файл или следующее сообщение. Такая команда выполняется под
    # замком пользователя (router._launch) — сама замок не берёт.
    dm_only: bool = False
    needs: str | None = None  # ключ config.FEATURES

    @property
    def configured(self) -> bool:
        return self.needs is None or FEATURES.get(self.needs, False)


DEMOS: dict[str, Demo] = {}
# Что выполнить при старте, когда БД уже открыта (например, восстановить черновики).
STARTUP: list = []


def on_startup(func):
    """Декоратор: main вызовет функцию один раз при старте, до приёма сообщений."""
    STARTUP.append(func)
    return func


def demo(name: str, group: str, label: str, about: str, arg: Arg | None = None,
         dm_only: bool = False, needs: str | None = None):
    """Декоратор: регистрирует функцию как демо-команду."""
    def register(handler):
        if name in DEMOS:
            raise ValueError(f"Команда {name!r} зарегистрирована дважды")
        DEMOS[name] = Demo(name, group, label, about, handler, arg, dm_only, needs)
        return handler
    return register


def find(name: str) -> Demo | None:
    return DEMOS.get(name)


@dataclass
class Ctx:
    """Откуда пришёл запуск. Скрывает разницу между сообщением и нажатием."""
    user_id: str
    username: str
    channel_id: str
    post_id: str           # сообщение пользователя или нажатый пост
    is_dm: bool
    root_id: str = ""      # тред, в котором идёт разговор; "" — общая лента
    trigger_id: str = ""   # есть только у нажатия, нужен для модалки
    file_ids: tuple = ()   # файлы из сообщения пользователя

    @classmethod
    def from_click(cls, payload: dict) -> "Ctx":
        """Из нажатия кнопки. dm и root есть только в контексте кнопки (см. button)."""
        context = payload.get("context") or {}
        return cls(user_id=payload.get("user_id") or "", username=payload.get("user_name") or "",
                   channel_id=payload.get("channel_id") or "", post_id=payload.get("post_id") or "",
                   is_dm=context.get("dm") == "1", root_id=context.get("root") or "",
                   trigger_id=payload.get("trigger_id") or "")

    @classmethod
    def from_dialog(cls, payload: dict, state: dict) -> "Ctx":
        """Из отправки модалки: остальное лежит в её подписанном state (см. state).
        Канал — тоже из state: channel_id отправки присылает клиент, и он может быть любым."""
        return cls(user_id=state.get("uid") or "", username=state.get("username") or "",
                   channel_id=state.get("ch") or "", post_id=state.get("post") or "",
                   is_dm=state.get("dm") == "1", root_id=state.get("root") or "")

    @property
    def prefix(self) -> str:
        """Что писать перед командой: в канале бот отвечает только на упоминание."""
        return "" if self.is_dm else f"@{BOT_USERNAME} "

    def _action_context(self, action: str, extra: dict) -> dict:
        return {"action": action, "dm": int(self.is_dm), "root": self.root_id, **extra}

    def button(self, label: str, action: str, style: str | None = None, **extra) -> dict:
        """Кнопка, которая помнит, чего нет в запросе нажатия: личка ли это и в каком
        треде идёт разговор. extra — данные для обработчика, значения приводятся к строкам."""
        return interactive.make_action(label, self._action_context(action, extra), style=style)

    def select(self, placeholder: str, action: str, options: list, default: str | None = None, **extra) -> dict:
        """Выпадающий список. Обработчик проверяет context.selected_option по своему списку."""
        return interactive.make_select(placeholder, self._action_context(action, extra), options, default)

    def state(self, **extra) -> str:
        """Подписанное поле state модалки: кому и где она открыта и всё, чего не будет в
        её отправке. Одноразовый номер и срок добавляет dispatch.sign_state."""
        return dispatch.sign_state({"uid": self.user_id, "ch": self.channel_id, "dm": str(int(self.is_dm)),
                                    "root": self.root_id, "post": self.post_id, "username": self.username,
                                    **extra})

    async def reply(self, message: str, actions: list | None = None, root_id: str | None = None,
                    file_ids: list | None = None, props: dict | None = None, card: bool = False) -> str | None:
        """Сообщение туда, откуда пришёл запуск; id поста или None при сбое (он в логе)."""
        return await interactive.send(self.channel_id, message, actions,
                                      root_id=self.root_id if root_id is None else root_id,
                                      file_ids=file_ids, props=props, card=card)


def _by_group() -> dict[str, list[Demo]]:
    """Демо по группам. Порядок групп — порядок импорта в demos/__init__.py."""
    groups: dict[str, list[Demo]] = {}
    for item in DEMOS.values():
        groups.setdefault(item.group, []).append(item)
    return groups


def _mark(item: Demo) -> str:
    return "" if item.configured else texts.NOT_CONFIGURED_MARK


def text_menu(ctx: Ctx) -> str:
    lines = [texts.TEXT_MENU_TITLE]
    for group, items in _by_group().items():
        lines.append("")
        lines.append(texts.MENU_GROUP.format(group=group))
        for item in items:
            command = f"{item.name} {item.arg.usage}" if item.arg else item.name
            lines.append(texts.MENU_LINE.format(prefix=ctx.prefix, command=command, about=item.about,
                                                mark=_mark(item)))
    return "\n".join(lines)


def button_menu(ctx: Ctx) -> dict:
    """props поста с меню: группы — отдельными вложениями."""
    attachments = []
    for group, items in _by_group().items():
        actions = [ctx.button(item.label + _mark(item), ACTION_DEMO, cmd=item.name) for item in items]
        attachments.append({"text": texts.MENU_GROUP.format(group=group), "actions": actions})
    return {"attachments": attachments}
