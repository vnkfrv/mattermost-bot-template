"""
Реестр обработчиков нажатий кнопок и отправок модалок Mattermost, подпись их контекста.

Модули регистрируют обработчики: кнопки — по имени действия (context.action), модалки —
по callback_id. http_server вызывает handle_button для POST /button и handle_dialog для
POST /dialog. Ответ — dict в формате MM: update / ephemeral_text у кнопки, errors / error
у модалки.

Подпись. Кнопка несёт context (действие + id), и любой, кто видит кнопку, видит и
её context. Поэтому в context кладётся не сам секрет (как в прошлых ботах), а
подпись _sig = HMAC-SHA256(BUTTON_SECRET, канонический JSON контекста без _sig).
Без секрета нельзя ни подделать чужую кнопку, ни поменять id в своей. Модалка
подписана так же: Mattermost возвращает её поле state без изменений.

Значения контекста — строки: MM гоняет context через Go map[string]interface{},
строки возвращаются байт-в-байт, а числа могли бы поменять представление.

Модалка — не кнопка. Её state Mattermost отдаёт браузеру вместе с формой, а отправку
человек может собрать сам через API (/actions/dialogs/submit) с любым каналом, который
может читать, и сколько угодно раз. Поэтому state несёт: кому форма открыта (uid),
одноразовый номер (n) и срок (exp). Канал ответа берётся из state, а не из отправки:
иначе бот писал бы чужой текст в любой канал. Ответ с ошибками в полях форму не тратит.
"""

import hashlib
import hmac
import json
import secrets
import time

import logutil
import texts
from config import BUTTON_SECRET, log

ACTION_HANDLERS = {}
DIALOG_HANDLERS = {}

_SIG_KEY = "_sig"
# Выбранное значение Mattermost дописывает в context сам, поэтому в подпись оно не входит
# и подделывается: обработчик select обязан проверить его по своему списку.
_UNSIGNED_KEYS = {_SIG_KEY, "selected_option"}


def register(action: str, handler):
    ACTION_HANDLERS[action] = handler


def register_dialog(callback_id: str, handler):
    DIALOG_HANDLERS[callback_id] = handler


def _canonical(context: dict) -> bytes:
    data = {k: v for k, v in context.items() if k not in _UNSIGNED_KEYS}
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _signature(context: dict) -> str:
    return hmac.new(BUTTON_SECRET.encode("utf-8"), _canonical(context), hashlib.sha256).hexdigest()


def sign(context: dict) -> dict:
    """Копия context с подписью _sig."""
    ctx = {k: v for k, v in context.items() if k != _SIG_KEY}
    ctx[_SIG_KEY] = _signature(ctx)
    return ctx


def verify(context: dict) -> bool:
    """True, если подпись context верна. Без BUTTON_SECRET — всегда False
    (preflight не даёт стартовать без секрета)."""
    sig = context.get(_SIG_KEY)
    if not BUTTON_SECRET or not isinstance(sig, str):
        return False
    return hmac.compare_digest(sig, _signature(context))


# Сколько живёт открытая форма и сколько помним отправленные.
STATE_TTL_SEC = 24 * 3600
_used_states: dict[str, float] = {}  # номер формы -> до какого времени помнить


def sign_state(state: dict) -> str:
    """Поле state модалки: подписанный JSON с одноразовым номером и сроком. Значения —
    строки, как в контексте кнопки."""
    state = {**state, "n": secrets.token_hex(8), "exp": str(int(time.time()) + STATE_TTL_SEC)}
    return json.dumps(sign(state), ensure_ascii=False)


def _forget_old_states(now: float):
    for key in [k for k, until in _used_states.items() if until < now]:
        del _used_states[key]


def read_state(raw) -> dict | None:
    """Разбирает state модалки; None, если он не наш или подпись неверна."""
    try:
        state = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return state if isinstance(state, dict) and verify(state) else None


async def handle_button(payload: dict) -> dict:
    context = payload.get("context") or {}
    if not isinstance(context, dict) or not verify(context):
        # Перебор/сканирование порта не должно заливать лог: строка раз в 5 мин.
        logutil.warn_throttled(log, "button:bad_signature",
                               "Отклонён /button с неверной подписью (action=%r, user_id=%r)",
                               str(context.get("action"))[:50] if isinstance(context, dict) else None,
                               str(payload.get("user_id"))[:50])
        return {"ephemeral_text": "Запрос не прошёл проверку подлинности."}

    action = context.get("action")
    handler = ACTION_HANDLERS.get(action)
    if handler is None:
        log.warning("Нажата кнопка с неизвестным действием: %r", action)
        return {"ephemeral_text": "Неизвестное или устаревшее действие."}
    try:
        return await handler(payload) or {}
    except Exception as e:
        log.error("Ошибка обработки кнопки %r (%s): %s", action, payload.get("user_id"), logutil.brief(e),
                  exc_info=logutil.tracebacks_enabled())
        return {"ephemeral_text": "Произошла ошибка. Попробуйте ещё раз."}


async def handle_dialog(payload: dict) -> dict:
    state = read_state(payload.get("state"))
    if state is None:
        logutil.warn_throttled(log, "dialog:bad_signature",
                               "Отклонён /dialog с неверной подписью (callback_id=%r, user_id=%r)",
                               str(payload.get("callback_id"))[:50], str(payload.get("user_id"))[:50])
        return {"error": "Запрос не прошёл проверку подлинности."}

    if state.get("uid") != str(payload.get("user_id") or ""):
        logutil.warn_throttled(log, "dialog:foreign", "Отклонена чужая форма (callback_id=%r, user_id=%r)",
                               str(payload.get("callback_id"))[:50], str(payload.get("user_id"))[:50])
        return {"error": texts.FORM_FORBIDDEN}
    now = time.time()
    try:
        expires = int(state.get("exp") or 0)
    except ValueError:
        expires = 0
    if expires < now:
        return {"error": texts.FORM_EXPIRED}
    _forget_old_states(now)
    number = state.get("n") or ""
    if not number or number in _used_states:
        return {"error": texts.FORM_USED}

    callback_id = payload.get("callback_id")
    handler = DIALOG_HANDLERS.get(callback_id)
    if handler is None:
        log.warning("Отправлена модалка с неизвестным callback_id: %r", callback_id)
        return {"error": "Неизвестное или устаревшее действие."}
    # Номер занят до запуска обработчика: две одновременные отправки не пройдут обе.
    _used_states[number] = expires
    try:
        response = await handler(payload, state) or {}
    except Exception as e:
        _used_states.pop(number, None)
        log.error("Ошибка обработки модалки %r (%s): %s", callback_id, payload.get("user_id"), logutil.brief(e),
                  exc_info=logutil.tracebacks_enabled())
        return {"error": "Произошла ошибка. Попробуйте ещё раз."}
    if response.get("errors") or response.get("error"):
        _used_states.pop(number, None)  # форма осталась открытой: её отправят снова
    return response
