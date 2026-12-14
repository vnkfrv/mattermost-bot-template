"""Этап 1: каркас, реестр, оба меню, группа «Сообщения». Запуск: tests/run_all.sh"""

import json
import logging
import time

from harness import check, click, demo_click, fake, reset, run_suite, say, sent, settle

import aiohttp.test_utils

import config
import db
import dispatch
import health
import http_server
import main
import preflight
import registry
import router
import scheduler
import texts
import timeutil


def ws_event(message, channel_type="D", user_id="u1", mentions=None, post_type="", props=None, sender="@anna"):
    post = {"id": "m1", "user_id": user_id, "channel_id": "c1", "message": message, "type": post_type,
            "props": props or {}}
    data = {"post": json.dumps(post), "channel_type": channel_type, "sender_name": sender}
    if mentions is not None:
        data["mentions"] = json.dumps(mentions)
    return json.dumps({"event": "posted", "data": data})


CHANNEL_CTX = registry.Ctx("u1", "anna", "c1", "m1", is_dm=False)
DM_CTX = registry.Ctx("u1", "anna", "dm1", "m1", is_dm=True)


# ---------------------------------------------------------------------------
# Тесты
# ---------------------------------------------------------------------------

async def test_menus():
    print("Меню")
    names = ["echo", "me", "status", "format", "thread", "reaction", "edit"]
    group = [d.name for d in registry.DEMOS.values() if d.group == "Сообщения"]
    check("зарегистрированы все команды группы", group == names, group)

    text = registry.text_menu(DM_CTX)
    check("текстовое меню: все команды", all(f"`{n}" in text for n in names), text)
    check("текстовое меню: параметр показан", "`echo <текст>`" in text)
    check("текстовое меню: группа", "**Сообщения**" in text)
    check("в канале команды с упоминанием", "`@templatebot me`" in registry.text_menu(CHANNEL_CTX))

    props = registry.button_menu(DM_CTX)
    actions = [a for att in props["attachments"] for a in att["actions"]]
    contexts = [a["integration"]["context"] for a in actions]
    check("кнопок столько же, сколько команд", [c["cmd"] for c in contexts] == list(registry.DEMOS))
    check("контекст подписан", all(dispatch.verify(c) for c in contexts))
    check("id кнопки — латиница и цифры, без повторов",
          all(a["id"].isalnum() for a in actions) and len({a["id"] for a in actions}) == len(actions))
    check("надписи на кнопках до 24 символов (заголовок модалки)",
          all(len(d.label) <= 24 for d in registry.DEMOS.values()))
    check("кнопка ведёт на /button", actions[0]["integration"]["url"] == "http://10.0.0.1:8089/button")
    check("в личке кнопка помнит личку", contexts[0]["dm"] == "1")
    check("в канале кнопка помнит канал", registry.button_menu(CHANNEL_CTX)["attachments"][0]["actions"][0]
          ["integration"]["context"]["dm"] == "0")
    threaded = registry.Ctx("u1", "anna", "dm1", "m1", is_dm=True, root_id="root7")
    check("кнопка помнит тред", registry.button_menu(threaded)["attachments"][0]["actions"][0]
          ["integration"]["context"]["root"] == "root7")


async def test_not_configured():
    print("Необязательные возможности")
    reset()

    async def handler(ctx, value):
        await ctx.reply("сработало")

    registry.demo("x_llm", group="ИИ", label="Вопрос", about="вопрос к модели", needs="llm",
                  arg=registry.Arg("<вопрос>", "Вопрос", example="как дела"))(handler)
    registry.demo("x_only_dm", group="Файлы", label="Файл", about="только личка", dm_only=True)(handler)
    try:
        check("текстовое меню помечает", "(не настроено)" in registry.text_menu(DM_CTX))
        labels = [a["name"] for att in registry.button_menu(DM_CTX)["attachments"] for a in att["actions"]]
        check("кнопка помечена", "Вопрос (не настроено)" in labels, labels)
        groups = [att["text"] for att in registry.button_menu(DM_CTX)["attachments"]]
        check("группы в порядке регистрации", groups[0] == "**Сообщения**" and groups[-1] == "**ИИ**" and "**Файлы**" in groups, groups)

        await say("x_llm как дела")
        check("команда объясняет, чего не хватает", sent() == [texts.NOT_CONFIGURED.format(
            what=texts.FEATURE_HINTS["llm"])], sent())

        reset()
        await dispatch.handle_button(demo_click("x_llm"))
        check("кнопка объясняет и форму не открывает",
              "MAGNIT_API_URL" in sent()[0] and not fake.integration_actions.opened, sent())

        reset()
        await say("x_only_dm", channel_id="c1", is_dm=False)
        check("только личка: отказ в канале", sent() == [texts.DM_ONLY], sent())
        reset()
        await dispatch.handle_button(demo_click("x_only_dm", dm="0", channel_id="c1"))
        check("только личка: отказ на кнопку в канале", sent() == [texts.DM_ONLY], sent())
    finally:
        del registry.DEMOS["x_llm"], registry.DEMOS["x_only_dm"]


async def test_text_routing():
    print("Разбор сообщений")
    reset()
    await say("привет")
    check("любое сообщение → приветствие", sent() == [texts.WELCOME.format(prefix="")], sent())
    check("приветствие называет обе команды", "`text_msg`" in sent()[0] and "`buttons`" in sent()[0])

    reset()
    await say("Отмена")
    check("«отмена» без ожидания → приветствие", sent() == [texts.WELCOME.format(prefix="")], sent())

    reset()
    await say("text_msg")
    check("text_msg", sent() == [registry.text_menu(DM_CTX)], sent())

    reset()
    await say("TEXT_MSG")
    check("регистр не важен", sent() == [registry.text_menu(DM_CTX)], sent())

    reset()
    await say("buttons")
    post = fake.posts.created[0]
    check("buttons: сообщение с кнопками", post["message"] == texts.BUTTON_MENU_TITLE
          and len(post["props"]["attachments"]) == len({d.group for d in registry.DEMOS.values()}), post)

    reset()
    await say("echo  привет,\nмир")
    check("параметр — всё после команды", sent() == ["привет,\nмир"], sent())

    reset()
    await say("echo\nвторая строка")
    check("параметр с новой строки", sent() == ["вторая строка"], sent())

    reset()
    await say("echoo привет")
    check("почти команда → приветствие", sent() == [texts.WELCOME.format(prefix="")], sent())

    reset()
    await say("me лишний текст")
    check("лишний параметр игнорируется", sent()[0].startswith("**Ваш профиль**"), sent())

    reset()
    await say("echo @channel и @ALL и @here и @channelname и @anna")
    message = sent()[0]
    check("массовые упоминания обезврежены", "@channel " not in message and "@ALL" not in message
          and "@here" not in message, message)
    check("обычные упоминания не тронуты", "@anna" in message and "@channelname" in message, message)

    reset()
    await say("me", root_id="root7")
    check("ответ остаётся в треде", fake.posts.created[0].get("root_id") == "root7", fake.posts.created)


async def test_waiting():
    print("Ожидание ввода")
    reset()
    await say("echo")
    check("без параметра бот спрашивает", sent() == [texts.ARG_PROMPT.format(label="текст")], sent())
    check("ожидание запомнено", "u1" in router._waiting)

    await say("me")
    check("команды в ожидании не распознаются", sent()[-1] == "me", sent())
    check("ожидание снято после ответа", "u1" not in router._waiting)

    reset()
    await say("echo")
    await say("ОТМЕНА")
    check("отмена", sent()[-1] == texts.CANCELLED and "u1" not in router._waiting, sent())

    reset()
    await say("echo")
    await say("", files=["f1"])
    check("только файл: просим текст и ждём дальше",
          sent()[-1] == texts.TEXT_EXPECTED and "u1" in router._waiting, sent())

    reset()
    await say("echo")
    await say("чужой ответ", user_id="u2")
    check("ожидание не задевает другого пользователя",
          sent()[-1] == texts.WELCOME.format(prefix="") and "u1" in router._waiting, sent())

    reset()
    await say("echo")
    await say("@templatebot me", channel_id="c1", is_dm=False)
    check("упоминание в канале не отвечает на ожидание из лички", "u1" in router._waiting)

    reset()
    await say("echo")
    router._waiting["u1"].deadline = time.monotonic() - 1
    await scheduler.tick()
    check("просрочка: бот сообщает и снимает ожидание",
          sent()[-1] == texts.WAIT_EXPIRED and "u1" not in router._waiting, sent())

    reset()
    await say("echo")
    await scheduler.tick()
    check("свежее ожидание не снимается", "u1" in router._waiting)

    reset()
    await say("echo", channel_id="c1", is_dm=False)
    check("в канале подсказка вместо ожидания", sent() == [texts.ARG_HINT.format(
        prefix="@templatebot ", name="echo", example="привет")] and not router._waiting, sent())

    reset()
    await say("echo")
    await dispatch.handle_button(demo_click("me"))
    await settle()
    check("нажатие прерывает ожидание", "u1" not in router._waiting)


async def test_websocket():
    print("События websocket")
    calls = []
    real = router.handle_message

    async def record(post, user_id, username, text, channel_id, is_dm):
        calls.append((username, text, is_dm))

    router.handle_message = record
    try:
        async def event(*args, **kwargs):
            calls.clear()
            await main._on_ws_event(ws_event(*args, **kwargs))
            await settle()
            return list(calls)

        check("личка: любое сообщение", await event("привет") == [("anna", "привет", True)], calls)
        check("личка: упоминание по привычке не мешает", await event("@templatebot me") == [("anna", "me", True)], calls)
        check("канал без упоминания — молчит", await event("привет", channel_type="O", mentions=[]) == [], calls)
        check("канал: событие без mentions — молчит", await event("привет", channel_type="O") == [], calls)
        check("канал с упоминанием", await event("@templatebot me", channel_type="O", mentions=["bot1"])
              == [("anna", "me", False)], calls)
        check("упоминание в любом месте и в любом регистре",
              await event("скажи @TemplateBot echo да", channel_type="P", mentions=["bot1"])
              == [("anna", "скажи   echo да", False)], calls)
        check("чужое упоминание не трогаем",
              await event("@templatebot echo @templatebot2", channel_type="O", mentions=["bot1"])
              == [("anna", "echo @templatebot2", False)], calls)
        check("групповой чат — как канал", await event("привет", channel_type="G", mentions=[]) == [], calls)
        check("свой пост", await event("x", user_id="bot1") == [], calls)
        check("чужой бот", await event("x", props={"from_bot": "true"}) == [], calls)
        check("вебхук", await event("x", props={"from_webhook": "true"}) == [], calls)
        check("системный пост", await event("x", post_type="system_join_channel") == [], calls)
        check("пустое сообщение без файла", await event("   ") == [], calls)

        calls.clear()
        await main._on_ws_event(json.dumps({"event": "typing", "data": {}}))
        await main._on_ws_event("не json")
        await settle()
        check("другие события и мусор не ломают обработчик", calls == [], calls)
    finally:
        router.handle_message = real


async def test_buttons():
    print("Кнопки и модалки")
    reset()
    response = await dispatch.handle_button(demo_click("status"))
    await settle()
    check("кнопка запускает команду", sent()[0].startswith("**Статус бота**") and response == {}, sent())

    reset()
    tampered = demo_click("me")
    tampered["context"]["cmd"] = "edit"
    response = await dispatch.handle_button(tampered)
    await settle()
    check("подделанный контекст отклонён", "ephemeral_text" in response and not sent(), response)

    reset()
    response = await dispatch.handle_button(click({"action": "нет такого"}))
    check("неизвестное действие", "ephemeral_text" in response, response)

    reset()
    await dispatch.handle_button(demo_click("удалённая"))
    check("кнопка удалённой команды", sent() == [texts.STALE_BUTTON.format(prefix="")], sent())

    reset()
    await dispatch.handle_button(demo_click("echo"))
    opened = fake.integration_actions.opened
    check("параметр — через модалку", len(opened) == 1 and not sent(), opened)
    dialog = opened[0]["dialog"]
    check("trigger_id передан", opened[0]["trigger_id"] == "trig1")
    check("модалка отправляется на /dialog", opened[0]["url"] == "http://10.0.0.1:8089/dialog")
    check("заголовок и поле", dialog["title"] == "Эхо" and dialog["elements"][0]["name"] == "value"
          and dialog["elements"][0]["type"] == "textarea", dialog)

    def submission(value, state=None, channel_id="dm1"):
        return {"type": "dialog_submission", "callback_id": dialog["callback_id"], "user_id": "u1",
                "channel_id": channel_id, "state": state or dialog["state"], "submission": {"value": value}}

    response = await dispatch.handle_dialog(submission("   "))
    check("пустое поле — ошибка в поле", response == {"errors": {"value": texts.FIELD_EMPTY}}, response)

    response = await dispatch.handle_dialog(submission("из формы @channel"))
    await settle()
    check("отправка формы запускает команду", response == {} and sent() == ["из формы @​channel"], sent())

    forged = json.loads(dialog["state"])
    forged["cmd"] = "edit"
    response = await dispatch.handle_dialog(submission("x", state=json.dumps(forged)))
    check("подделанный state отклонён", "error" in response, response)
    check("мусор в state отклонён", "error" in await dispatch.handle_dialog(submission("x", state="не json")))
    missing = {k: v for k, v in submission("x").items() if k != "state"}
    check("без state отклонено", "error" in await dispatch.handle_dialog(missing))
    response = await dispatch.handle_dialog({**submission("x"), "callback_id": "чужая"})
    check("неизвестная модалка", "error" in response, response)

    reset()
    stale_state = dispatch.sign_state({"cmd": "удалённая", "dm": "1", "root": "", "post": "p", "username": "a"})
    response = await dispatch.handle_dialog({"callback_id": registry.DIALOG_ARG, "state": stale_state,
                                             "user_id": "u1", "channel_id": "dm1",
                                             "submission": {"value": "x"}})
    check("форма удалённой команды", "error" in response, response)

    reset()
    await dispatch.handle_button(demo_click("echo", root="root7", channel_id="c1", dm="0"))
    state = fake.integration_actions.opened[0]["dialog"]["state"]
    await dispatch.handle_dialog({"callback_id": registry.DIALOG_ARG, "state": state, "user_id": "u1",
                                  "channel_id": "c1", "submission": {"value": "в тред"}})
    await settle()
    check("форма из треда отвечает в тред", fake.posts.created[0].get("root_id") == "root7", fake.posts.created)

    reset()
    fake.integration_actions.fail = True
    await dispatch.handle_button(demo_click("echo"))
    check("форма не открылась — бот сообщает", sent() == [texts.DIALOG_FAILED], sent())

    reset()
    await dispatch.handle_button(demo_click("echo", trigger_id=""))
    check("нет trigger_id — бот сообщает", sent() == [texts.DIALOG_FAILED], sent())


async def test_demos():
    print("Группа «Сообщения»")
    reset()
    await say("me")
    check("me: профиль", "`anna`" in sent()[0] and "Анна Петрова" in sent()[0] and "`u1`" in sent()[0], sent())
    check("me: логин без упоминания", "@anna" not in sent()[0])

    reset()
    fake.users.profile = {"username": "anna"}
    await say("me")
    check("me: без ФИО", texts.NOT_SPECIFIED in sent()[0], sent())

    reset()
    health.set_ws_connected(True)
    await say("status")
    check("status: всё показано", all(s in sent()[0] for s in (
        "Работает:", "Связь с Tag: есть", "База данных: в порядке", "LLM: не настроено", "Почта: не настроено")), sent())

    reset()
    health.set_ws_connected(False)
    await say("status")
    check("status: нет связи", texts.STATUS_NO in sent()[0], sent())

    reset()
    await say("format")
    post = fake.posts.created[0]
    card = post["props"]["attachments"][0]
    check("format: markdown", all(s in post["message"] for s in ("**Жирный**", "> Цитата", "|---|", "```")), post)
    check("format: карточка", card["color"] and card["title"] and len(card["fields"]) == 2, card)

    reset()
    await say("thread", post_id="m5")
    check("thread: ответ в тред сообщения", fake.posts.created[0].get("root_id") == "m5", fake.posts.created)

    reset()
    await say("thread", post_id="m5", root_id="root7")
    check("thread: уже в треде — туда же", fake.posts.created[0].get("root_id") == "root7", fake.posts.created)

    reset()
    await dispatch.handle_button(demo_click("thread", post_id="menu9"))
    await settle()
    check("thread: кнопка — тред меню", fake.posts.created[0].get("root_id") == "menu9", fake.posts.created)

    reset()
    await say("reaction", post_id="m5")
    reaction = fake.reactions.created[0]
    check("reaction: на сообщение", reaction["post_id"] == "m5" and reaction["user_id"] == "bot1"
          and reaction["emoji_name"], reaction)
    check("reaction: подтверждение", sent() == [texts.REACTION_DONE], sent())

    reset()
    await dispatch.handle_button(demo_click("reaction", post_id="menu9"))
    await settle()
    check("reaction: кнопка — на пост меню", fake.reactions.created[0]["post_id"] == "menu9")

    reset()
    await say("edit")
    check("edit: один пост", sent() == [texts.EDIT_COUNTDOWN.format(n=5)], sent())
    check("edit: отсчёт до нуля", [o["message"] for _, o in fake.posts.patched]
          == [texts.EDIT_COUNTDOWN.format(n=n) for n in (4, 3, 2, 1, 0)], fake.posts.patched)
    check("edit: удаляет свой пост", fake.posts.deleted == ["post1"], fake.posts.deleted)

    reset()
    fake.users.get_user = lambda _user_id: 1 / 0
    logging.disable(logging.CRITICAL)
    await say("me")
    logging.disable(logging.NOTSET)
    check("сбой команды: пользователь получает ответ", sent() == [texts.GENERIC_ERROR], sent())


async def test_logs():
    print("Логи")
    reset()
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Capture()
    config.log.addHandler(handler)
    try:
        await main._on_ws_event(ws_event("секретный текст 42"))
        await settle()
    finally:
        config.log.removeHandler(handler)
    check("сообщение в логе есть", any("сообщение (18 симв.)" in r for r in records), records)
    check("текста сообщения в логе нет", not any("секретный" in r for r in records), records)


async def test_http():
    print("HTTP")
    client = aiohttp.test_utils.TestClient(aiohttp.test_utils.TestServer(http_server.build_app()))
    await client.start_server()
    try:
        reset()
        health.mark_tick()
        health.set_ws_connected(True)
        response = await client.get("/health")
        body = await response.json()
        check("/health 200", response.status == 200 and body["status"] == "ok", body)

        response = await client.post("/button", data="не json")
        check("/button: не JSON", response.status == 400)
        response = await client.post("/button", json=[1])
        check("/button: не объект", response.status == 400)
        response = await client.post("/dialog", data="не json")
        check("/dialog: не JSON", response.status == 400)
        response = await client.post("/dialog", json={"state": "x"})
        body = await response.json()
        check("/dialog: без подписи", response.status == 200 and "error" in body, body)
        response = await client.post("/button", json=demo_click("status"))
        await settle()
        check("/button: команда выполнена", response.status == 200 and sent()[0].startswith("**Статус"), sent())
    finally:
        await client.close()


async def test_db():
    print("БД")
    tables = {r["name"] for r in await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'"
                                                   " AND name NOT LIKE 'sqlite_%'")}
    check("две таблицы", tables == {"drafts", "scheduled_tasks"}, tables)
    check("ping", await db.ping())
    await db.execute("INSERT INTO scheduled_tasks (kind, run_at, channel_id, user_id) VALUES (?, ?, ?, ?)",
                     ("remind", timeutil.now_iso(), "c1", "u1"))
    await db.close()
    check("ping без соединения не падает", await _ping_quietly() is False)
    await db.connect()
    check("данные и схема пережили переоткрытие",
          await db.fetchval("SELECT COUNT(*) FROM scheduled_tasks") == 1
          and await db.fetchval("PRAGMA user_version") == db.SCHEMA_VERSION)
    await db.execute("DELETE FROM scheduled_tasks")


async def _ping_quietly():
    logging.disable(logging.CRITICAL)
    try:
        return await db.ping()
    finally:
        logging.disable(logging.NOTSET)


async def test_preflight():
    print("Проверка настроек")
    logging.disable(logging.CRITICAL)
    try:
        check("при рабочих настройках нет ✗", preflight.log_report() == 0)

        original = texts.ME
        texts.ME = "{username} {неизвестно}"
        check("неизвестная подстановка", any("неизвестно" in p for p in preflight._text_problems()))
        texts.ME = "{"
        check("одиночная скобка", any("ME:" in p for p in preflight._text_problems()))
        texts.ME = "  "
        check("пустой текст", any("ME: текст пустой" in p for p in preflight._text_problems()))
        del texts.ME
        check("текст отсутствует", any("ME: текст отсутствует" in p for p in preflight._text_problems()))
        texts.ME = original

        saved = preflight.BOT_PUBLIC_URL, preflight.BUTTON_SECRET
        preflight.BOT_PUBLIC_URL, preflight.BUTTON_SECRET = "", ""
        check("нет адреса и секрета — бот не стартует", preflight.log_report() == 2)
        preflight.BOT_PUBLIC_URL, preflight.BUTTON_SECRET = "http://10.0.0.1:9999", "s" * 32
        check("порт не совпадает с BOT_HOST_PORT", preflight.log_report() == 1)
        preflight.BOT_PUBLIC_URL, preflight.BUTTON_SECRET = saved
    finally:
        logging.disable(logging.NOTSET)


async def test_time():
    print("Время")
    check("меньше минуты", timeutil.fmt_duration(59) == "меньше минуты")
    check("минуты", timeutil.fmt_duration(300) == "5 мин")
    check("часы", timeutil.fmt_duration(3 * 3600 + 300) == "3 ч 5 мин")
    check("дни", timeutil.fmt_duration(2 * 86400 + 3 * 3600) == "2 д 3 ч")
    registry_error = None
    try:
        registry.demo("echo", group="x", label="x", about="x")(None)
    except ValueError as e:
        registry_error = e
    check("повторная регистрация команды — ошибка", registry_error is not None)


run_suite(test_menus, test_not_configured, test_text_routing, test_waiting, test_websocket, test_buttons,
          test_demos, test_logs, test_http, test_db, test_preflight, test_time)
