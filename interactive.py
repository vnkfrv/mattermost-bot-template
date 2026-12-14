"""
Хелперы интерактивных сообщений Mattermost: кнопки с подписанным контекстом,
посты, правка и удаление своих постов, модалки.

Раскладка сообщения с кнопками: текст — в message (обычный markdown поста),
кнопки — во вложении props.attachments[0].actions. Исключение — «карточка»
(card=True): message пустой, текст и кнопки в одном вложении, одной рамкой.

Правило для ЛС: эфемерные ответы (ephemeral_text) там не отображаются, поэтому
ответ на кнопку в ЛС — update нажатого поста и/или новое сообщение.
"""

import asyncio
import time

import common
import dispatch
from common import driver, run_in_thread
import logutil
from config import BOT_PUBLIC_URL, log

# Отправка «не удалась», а сервер сообщение всё же создал (таймаут ответа, ошибка
# прокси перед MM) — бывает на стенде. Через столько секунд после ошибки ищем своё
# сообщение в канале; допуск — на расхождение часов бота и сервера, мс.
LOST_RESPONSE_CHECK_SEC = 1.5
_CLOCK_SKEW_MS = 5000


def _callback_url(path: str) -> str:
    base = BOT_PUBLIC_URL
    if not base:
        log.warning("BOT_PUBLIC_URL не задан — кнопки и модалки Mattermost работать не будут.")
    elif not base.startswith(("http://", "https://")):
        log.warning("BOT_PUBLIC_URL=%r без схемы — подставляю http://", base)
        base = "http://" + base
    return f"{base}{path}"


def make_action(name: str, context: dict, style: str | None = None, action_id: str | None = None) -> dict:
    """Кнопка для attachment. context обязан содержать 'action' (см. dispatch);
    все значения приводятся к строкам и подписываются.

    У кнопки явный type и постоянный id. Id попадает в адрес нажатия
    /api/v4/posts/{post}/actions/{id}, поэтому только латиница и цифры (подчёркивание
    ломает маршрут MM → 404) и уникален в посте. По умолчанию он берётся из подписи
    контекста: у разных кнопок контексты разные, а при перерисовке того же поста id не
    меняется — иначе нажатие из клиента, который ещё не подтянул правку, упало бы с
    «Action integration error»."""
    ctx = dispatch.sign({k: str(v) for k, v in context.items()})
    action = {
        "id": action_id or "b" + ctx["_sig"][:16],
        "type": "button",
        "name": name,
        "integration": {"url": _callback_url("/button"), "context": ctx},
    }
    if style:
        action["style"] = style
    return action


def make_select(placeholder: str, context: dict, options: list, default: str | None = None) -> dict:
    """Выпадающий список для attachment. Выбор приходит на /button как нажатие, значение
    option['value'] — в context.selected_option. Контекст подписан, как у кнопки, а само
    значение — нет: обработчик проверяет его по своему списку."""
    ctx = dispatch.sign({k: str(v) for k, v in context.items()})
    action = {
        "id": "s" + ctx["_sig"][:16],
        "type": "select",
        "name": placeholder,
        "options": options,
        "integration": {"url": _callback_url("/button"), "context": ctx},
    }
    if default:
        action["default_option"] = default
    return action


def attachments(actions: list | None, card_text: str | None = None) -> list:
    """props.attachments для набора кнопок ([] — без кнопок). С card_text текст
    идёт во вложение вместе с кнопками (карточка остаётся и без кнопок)."""
    if card_text is not None:
        return [{"text": card_text, **({"actions": actions} if actions else {})}]
    return [{"actions": actions}] if actions else []


def update_response(message: str, actions: list | None = None, card: bool = False) -> dict:
    """Ответ на нажатие: заменить нажатый пост текстом message и набором кнопок
    (actions=None — кнопки убрать). card=True — текст и кнопки одной карточкой.
    Mattermost заменяет пост целиком и СТИРАЕТ его файлы: для поста с файлами — patch_post."""
    if card:
        return {"update": {"message": "", "props": {"attachments": attachments(actions, card_text=message)}}}
    return {"update": {"message": message, "props": {"attachments": attachments(actions)}}}


async def create_post(channel_id: str, message: str, actions: list | None = None,
                      root_id: str | None = None, file_ids: list | None = None,
                      props: dict | None = None, card: bool = False) -> dict:
    """Создаёт пост и возвращает его объект. Ошибку MM ПРОБРАСЫВАЕТ — для мест,
    где важно знать, что пост реально создан.
    card=True — текст и кнопки одним вложением-карточкой (message пустой)."""
    all_props = dict(props or {})
    if card:
        all_props["attachments"] = attachments(actions, card_text=message)
        message = ""
    elif actions:
        all_props["attachments"] = attachments(actions)
    options = {"channel_id": channel_id, "message": message}
    if all_props:
        options["props"] = all_props
    if root_id:
        options["root_id"] = root_id
    if file_ids:
        options["file_ids"] = list(file_ids)
    return await run_in_thread(driver.posts.create_post, options=options)


async def send(channel_id: str, message: str, actions: list | None = None,
               root_id: str | None = None, file_ids: list | None = None,
               props: dict | None = None, card: bool = False) -> str | None:
    """Как create_post, но не бросает: возвращает id поста или None (сбой в логе).
    Если сервер ответил ошибкой, но сообщение всё же создал, возвращает его id —
    иначе вызывающий отправил бы его повторно (дубль у пользователя)."""
    started_ms = int(time.time() * 1000)
    try:
        post = await create_post(channel_id, message, actions, root_id=root_id, file_ids=file_ids,
                                 props=props, card=card)
        return post.get("id") if isinstance(post, dict) else None
    except Exception as e:
        post_id = await created_despite_error(channel_id, message, root_id, started_ms, card=card)
        if post_id:
            log.warning("Отправка в канал %s вернула ошибку (%s), но сообщение создано (%s) — считаю доставленным",
                        channel_id, logutil.brief(e), post_id)
            return post_id
        log.warning("Не удалось отправить сообщение в канал %s: %s", channel_id, logutil.brief(e))
        return None


def _card_text(post: dict) -> str | None:
    atts = (post.get("props") or {}).get("attachments") or []
    return atts[0].get("text") if atts and isinstance(atts[0], dict) else None


async def created_despite_error(channel_id: str, message: str, root_id: str | None, started_ms: int,
                                card: bool = False) -> str | None:
    """id своего сообщения с тем же текстом, созданного не раньше started_ms, или None.
    Для карточки текст сверяется во вложении (message у всех карточек пустой).
    Сбой поиска (MM недоступен) = None: тогда сообщение точно не создано."""
    await asyncio.sleep(LOST_RESPONSE_CHECK_SEC)
    since = started_ms - _CLOCK_SKEW_MS
    try:
        resp = await run_in_thread(driver.posts.get_posts_for_channel, channel_id, params={"since": since})
    except Exception:  # noqa: BLE001 — не нашли = не создано
        return None
    posts = (resp or {}).get("posts") or {}
    for post_id in (resp or {}).get("order") or posts.keys():
        post = posts.get(post_id) or {}
        if (post.get("user_id") == common.BOT_ID and not post.get("delete_at")
                and (post.get("create_at") or 0) >= since
                and (post.get("message") == "" and _card_text(post) == message if card
                     else post.get("message") == message and not _card_text(post))
                and (post.get("root_id") or "") == (root_id or "")):
            return post_id
    return None


async def patch_post(post_id: str, message: str, actions: list | None = None,
                     props: dict | None = None, card: bool = False) -> bool:
    """Переписывает свой пост на месте: текст + кнопки (None — убрать) + доп. props.
    Файлы поста не трогаются. card=True — как в create_post. False при сбое (в логе)."""
    if not post_id:
        log.warning("patch_post: пустой post_id — пост не обновлён")
        return False
    all_props = dict(props or {})
    if card:
        all_props["attachments"] = attachments(actions, card_text=message)
        message = ""
    else:
        all_props["attachments"] = attachments(actions)
    try:
        await run_in_thread(driver.posts.patch_post, post_id,
                            options={"message": message, "props": all_props})
    except Exception as e:
        logutil.warn_throttled(log, f"patch:{post_id}", "Не удалось обновить пост %s: %s",
                               post_id, logutil.brief(e))
        return False
    logutil.reset_throttle(f"patch:{post_id}")
    return True


async def delete_post(post_id: str | None, quiet: bool = False) -> bool:
    """Удаляет свой пост. Поста уже нет (удалили вручную) — тоже успех. False при сбое
    (в лог, если не quiet — повторные попытки пишет в лог вызывающий)."""
    if not post_id:
        return True
    try:
        await run_in_thread(driver.posts.delete_post, post_id)
        return True
    except common.ResourceNotFound:
        return True
    except Exception as e:
        if not quiet:
            log.warning("Не удалось удалить пост %s: %s", post_id, logutil.brief(e))
        return False


async def get_file_metadata(file_id: str) -> dict | None:
    try:
        return await run_in_thread(driver.files.get_file_metadata, file_id)
    except Exception as e:
        log.warning("Не удалось получить метаданные файла %s: %s", file_id, logutil.brief(e))
        return None


async def download_file(file_id: str) -> bytes | None:
    """Содержимое файла в памяти. Размер проверять ДО вызова (см. get_file_metadata)."""
    try:
        resp = await run_in_thread(driver.files.get_file, file_id)
    except Exception as e:
        log.warning("Не удалось скачать файл %s: %s", file_id, logutil.brief(e))
        return None
    if isinstance(resp, (bytes, bytearray)):
        return bytes(resp)
    if hasattr(resp, "content"):
        return resp.content
    log.warning("Неожиданный тип ответа при скачивании файла %s", file_id)
    return None


async def upload_bytes(channel_id: str, filename: str, data: bytes) -> str | None:
    """Загружает байты как файл в канал MM, возвращает file_id (или None)."""
    def _upload():
        resp = driver.files.upload_file(channel_id=channel_id, files={"files": (filename, data)})
        infos = resp.get("file_infos") or []
        return infos[0]["id"] if infos else None

    try:
        return await run_in_thread(_upload)
    except Exception as e:
        log.warning("Не удалось загрузить %s в канал %s: %s", filename, channel_id, logutil.brief(e))
        return None


async def open_dialog(trigger_id: str, dialog: dict) -> bool:
    """Открывает модалку. trigger_id приходит только с нажатия и живёт 3 секунды,
    поэтому вызывать надо сразу, в обработчике нажатия. False при сбое (в логе)."""
    if not trigger_id:
        log.warning("open_dialog: пустой trigger_id — модалку открыть нельзя")
        return False
    try:
        await run_in_thread(driver.integration_actions.open_dialog,
                            {"trigger_id": trigger_id, "url": _callback_url("/dialog"), "dialog": dialog})
        return True
    except Exception as e:
        log.warning("Не удалось открыть модалку: %s", logutil.brief(e))
        return False
