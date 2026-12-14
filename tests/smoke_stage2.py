"""Этап 2: группа «Интерактив». Запуск: tests/run_all.sh"""

import json
import logging
import time

from harness import check, demo_click, fake, post_actions, press, reset, run_suite, say, sent, settle

import common
import demos.widgets
import dispatch
import preflight
import registry
import texts

CHANNEL = {"channel_id": "c1", "is_dm": False}


def only_action(post):
    return post_actions(post)[0]


def choose(action, value, **kwargs):
    """Выбор в select: Mattermost дописывает значение в контекст сам, после подписи."""
    payload = press(action, **kwargs)
    payload["context"]["selected_option"] = value
    return payload


def button(post, label):
    return next(a for a in post_actions(post) if a["name"] == label)


def submission(dialog, values, channel_id="dm1", state=None):
    return {"type": "dialog_submission", "callback_id": dialog["callback_id"], "user_id": "u1",
            "channel_id": channel_id, "state": state or dialog["state"], "submission": values}


GOOD_FORM = {"title": "Заголовок", "count": "5", "choice": "tea", "variant": "second"}


async def test_menu():
    print("Меню")
    interactive_group = [d.name for d in registry.DEMOS.values() if d.group == "Интерактив"]
    check("все команды группы", interactive_group == ["select", "modal", "ephemeral", "confirm", "pages"],
          interactive_group)
    check("надписи до 24 символов", all(len(d.label) <= 24 for d in registry.DEMOS.values()))
    logging.disable(logging.CRITICAL)
    try:
        check("тексты проходят проверку", preflight._text_problems() == [], preflight._text_problems())
    finally:
        logging.disable(logging.NOTSET)


async def test_select():
    print("select")
    reset()
    await say("select")
    post = fake.posts.created[0]
    action = only_action(post)
    check("сообщение со списком", post["message"] == texts.SELECT_PROMPT and action["type"] == "select", post)
    check("все варианты", [o["value"] for o in action["options"]] == ["coffee", "tea", "cocoa"], action)
    check("контекст подписан", dispatch.verify(action["integration"]["context"]))
    check("id без подчёркиваний", action["id"].isalnum(), action["id"])

    response = await dispatch.handle_button(choose(action, "tea"))
    update = response.get("update") or {}
    check("выбор принят, хотя значение не подписано", "Чай" in (update.get("message") or ""), response)
    new_action = only_action(update) if update else {}
    check("список остаётся", new_action.get("type") == "select", update)
    check("список показывает выбранное", new_action.get("default_option") == "tea", new_action)
    check("в личке новое сообщение не отправлено", len(fake.posts.created) == 1, fake.posts.created)

    response = await dispatch.handle_button(choose(new_action, "cocoa"))
    check("можно выбрать другое", "Какао" in response["update"]["message"], response)

    response = await dispatch.handle_button(choose(action, "взлом"))
    check("чужое значение отклонено", response == {"ephemeral_text": texts.SELECT_UNKNOWN}, response)

    tampered = choose(action, "tea")
    tampered["context"]["dm"] = "0"
    response = await dispatch.handle_button(tampered)
    check("подделка контекста отклонена", "update" not in response, response)

    reset()
    await say("select", root_id="root7")
    action = only_action(fake.posts.created[0])
    response = await dispatch.handle_button(choose(action, "tea"))
    context = only_action(response["update"])["integration"]["context"]
    check("после выбора список помнит тред", context["root"] == "root7", context)

    reset()
    await dispatch.handle_button(demo_click("select"))
    await settle()
    check("кнопка меню", only_action(fake.posts.created[0])["type"] == "select", fake.posts.created)


async def test_modal():
    print("modal")
    reset()
    await say("modal")
    post = fake.posts.created[0]
    check("текст: кнопка вместо формы", post["message"] == texts.MODAL_PROMPT
          and not fake.integration_actions.opened, post)

    response = await dispatch.handle_button(press(button(post, texts.BTN_OPEN_FORM)))
    opened = fake.integration_actions.opened
    check("кнопка открывает форму", response == {} and len(opened) == 1 and opened[0]["trigger_id"] == "trig1", opened)

    reset()
    await dispatch.handle_button(demo_click("modal"))
    await settle()
    opened = fake.integration_actions.opened
    check("из меню форма сразу", len(opened) == 1 and not sent(), (opened, sent()))
    dialog = opened[0]["dialog"]
    check("форма идёт на /dialog", opened[0]["url"] == "http://10.0.0.1:8089/dialog")
    elements = {e["name"]: e for e in dialog["elements"]}
    types = {name: (e["type"], e.get("subtype"), e.get("data_source")) for name, e in elements.items()}
    check("все типы полей", types == {
        "title": ("text", None, None), "about": ("textarea", None, None), "count": ("text", "number", None),
        "link": ("text", "url", None), "choice": ("select", None, None), "user": ("select", None, "users"),
        "agree": ("bool", None, None), "variant": ("radio", None, None), "day": ("date", None, None),
        "moment": ("datetime", None, None)}, types)
    check("подписи до 24 символов", all(len(e["display_name"]) <= 24 for e in dialog["elements"])
          and len(dialog["title"]) <= 24)
    check("у каждого поля есть подпись для итога", set(elements) == set(texts.FORM_FIELDS))

    fake.users.profile = {"username": "boris"}
    response = await dispatch.handle_dialog(submission(dialog, {
        "title": "Заголовок @channel", "about": "Описание", "count": 7, "link": "https://example.com/a",
        "choice": "tea", "user": "u9", "agree": True, "variant": "second", "day": "2026-11-05",
        "moment": "2026-11-05T12:00:00Z"}))
    message = sent()[0] if sent() else ""
    check("отправка принята", response == {}, response)
    for expected in ("**Форма заполнена**", "Название: Заголовок @​channel", "Описание: Описание", "Число: 7",
                     "Ссылка: https://example.com/a", "Напиток: Чай", "Пользователь: `boris`", "Галочка: да",
                     "Вариант: Второй", "Дата: 05.11.2026", "Дата и время: 05.11.2026 15:00"):
        check(f"итог: {expected}", expected in message, message)

    reset()
    await dispatch.handle_dialog(submission(dialog, {**GOOD_FORM, "day": "не дата", "moment": "тоже не дата"}))
    check("незнакомый формат даты показан как есть", "Дата: не дата" in sent()[0]
          and "Дата и время: тоже не дата" in sent()[0], sent())

    reset()
    await dispatch.handle_dialog(submission(dialog, GOOD_FORM))
    message = sent()[0]
    check("необязательные поля", "Описание: не указано" in message and "Галочка: нет" in message
          and "Пользователь: не указано" in message and "Дата: не указано" in message
          and "Дата и время: не указано" in message, message)

    async def errors(values):
        reset()
        response = await dispatch.handle_dialog(submission(dialog, {**GOOD_FORM, **values}))
        return response.get("errors", {}), sent()

    bad, posted = await errors({"title": "   "})
    check("пустое название", bad == {"title": texts.FIELD_EMPTY} and not posted, (bad, posted))
    for value in ("abc", "0", "101", "1.5", "", None):
        bad, posted = await errors({"count": value})
        check(f"число {value!r}", bad == {"count": texts.FORM_COUNT_ERROR} and not posted, (bad, posted))
    for value in ("1", "100", 42):
        bad, _ = await errors({"count": value})
        check(f"число {value!r} подходит", bad == {}, bad)
    for value in ("example.com", "ftp://example.com", "http://", "http://[oops"):
        bad, _ = await errors({"link": value})
        check(f"ссылка {value!r}", bad == {"link": texts.FORM_LINK_ERROR}, bad)
    bad, _ = await errors({"title": "", "count": "x", "link": "x"})
    check("несколько ошибок сразу", set(bad) == {"title", "count", "link"}, bad)

    reset()
    forged = json.loads(dialog["state"])
    forged["dm"] = "0"
    response = await dispatch.handle_dialog(submission(dialog, GOOD_FORM, state=json.dumps(forged)))
    check("подделанный state отклонён", "error" in response and not sent(), response)

    reset()
    await say("modal", channel_id="c1", is_dm=False, root_id="root7")
    await dispatch.handle_button(press(button(fake.posts.created[0], texts.BTN_OPEN_FORM), channel_id="c1"))
    dialog = fake.integration_actions.opened[0]["dialog"]
    await dispatch.handle_dialog(submission(dialog, GOOD_FORM, channel_id="c1"))
    posted = fake.posts.created[-1]
    check("итог в тот же тред и канал", posted.get("root_id") == "root7" and posted["channel_id"] == "c1", posted)

    reset()
    await say("modal")
    fake.integration_actions.fail = True
    logging.disable(logging.CRITICAL)
    await dispatch.handle_button(press(button(fake.posts.created[0], texts.BTN_OPEN_FORM)))
    logging.disable(logging.NOTSET)
    check("форма не открылась — бот сообщает", sent()[-1] == texts.DIALOG_FAILED, sent())

    reset()
    await say("modal")
    opened = []

    def old_server(options):
        if any(e["type"] in ("date", "datetime") for e in options["dialog"]["elements"]):
            raise RuntimeError("неизвестный тип поля")
        opened.append(options)

    fake.integration_actions.open_dialog = old_server
    logging.disable(logging.CRITICAL)
    await dispatch.handle_button(press(button(fake.posts.created[0], texts.BTN_OPEN_FORM)))
    logging.disable(logging.NOTSET)
    names = [e["name"] for e in opened[0]["dialog"]["elements"]] if opened else []
    check("старый сервер: форма открывается без дат", len(names) == 8 and "day" not in names
          and sent() == [texts.MODAL_PROMPT], (names, sent()))
    await dispatch.handle_dialog(submission(opened[0]["dialog"], GOOD_FORM))
    check("старый сервер: итог без дат не падает", "Дата: не указано" in sent()[-1], sent())


async def test_ephemeral():
    print("ephemeral")
    reset()
    await say("ephemeral")
    check("в личке объясняет", sent() == [texts.EPHEMERAL_DM.format(bot="templatebot")]
          and not post_actions(fake.posts.created[0]), sent())

    reset()
    await say("ephemeral", **CHANNEL)
    post = fake.posts.created[0]
    check("в канале две кнопки", [a["name"] for a in post_actions(post)]
          == [texts.BTN_EPHEMERAL_THREAD, texts.BTN_EPHEMERAL_FEED], post)

    response = await dispatch.handle_button(press(button(post, texts.BTN_EPHEMERAL_THREAD), channel_id="c1"))
    check("в тред: ответ на нажатие", response == {"ephemeral_text": texts.EPHEMERAL_THREAD}, response)

    response = await dispatch.handle_button(press(button(post, texts.BTN_EPHEMERAL_FEED), channel_id="c1"))
    sent_post = fake.posts.ephemeral[0] if fake.posts.ephemeral else {}
    check("в ленту: через REST, нажавшему", response == {} and sent_post.get("user_id") == "u1"
          and sent_post["post"]["channel_id"] == "c1" and "root_id" not in sent_post["post"], sent_post)

    def forbidden(_options):
        raise common.NotEnoughPermissions("нет прав")

    reset()
    await say("ephemeral", **CHANNEL)
    post = fake.posts.created[0]
    fake.posts.create_ephemeral_post = forbidden
    response = await dispatch.handle_button(press(button(post, texts.BTN_EPHEMERAL_FEED), channel_id="c1"))
    check("нет роли: бот говорит об этом", response == {} and sent()[-1] == texts.EPHEMERAL_NO_ROLE, sent())

    reset()
    await dispatch.handle_button(demo_click("ephemeral", dm="0", channel_id="c1"))
    await settle()
    check("кнопка меню в канале", len(post_actions(fake.posts.created[0])) == 2, fake.posts.created)


async def test_confirm():
    print("confirm")
    reset()
    await say("confirm")
    post = fake.posts.created[0]
    yes, no = button(post, texts.BTN_YES), button(post, texts.BTN_NO)
    context = yes["integration"]["context"]
    check("вопрос с кнопками", post["message"] == texts.CONFIRM_QUESTION and yes["style"] == "primary", post)
    check("срок — минута", 55 <= int(context["exp"]) - time.time() <= 60, context)

    response = await dispatch.handle_button(press(yes))
    check("да: кнопки сняты", response == {"update": {"message": texts.CONFIRM_YES, "props": {"attachments": []}}},
          response)
    response = await dispatch.handle_button(press(yes))
    check("двойной клик: ничего не происходит", response == {}, response)
    response = await dispatch.handle_button(press(no))
    check("вторая кнопка того же вопроса тоже", response == {}, response)

    reset()
    await say("confirm")
    response = await dispatch.handle_button(press(button(fake.posts.created[0], texts.BTN_NO)))
    check("нет", response["update"]["message"] == texts.CONFIRM_NO, response)

    reset()
    await say("confirm", **CHANNEL)
    post = fake.posts.created[0]
    response = await dispatch.handle_button(press(button(post, texts.BTN_YES), user_id="u2", channel_id="c1"))
    check("чужой ответ отклонён", response == {"ephemeral_text": texts.CONFIRM_NOT_YOURS}, response)
    response = await dispatch.handle_button(press(button(post, texts.BTN_YES), channel_id="c1"))
    check("после чужого нажатия вопрос открыт", response["update"]["message"] == texts.CONFIRM_YES, response)

    reset()
    expired = dispatch.sign({"action": "confirm_answer", "dm": "1", "root": "", "uid": "u1", "answer": "yes",
                             "exp": str(int(time.time()) - 1)})
    response = await dispatch.handle_button({"user_id": "u1", "post_id": "p1", "channel_id": "dm1", "context": expired})
    check("срок вышел: кнопки сняты", response == {"update": {"message": texts.CONFIRM_EXPIRED,
                                                              "props": {"attachments": []}}}, response)

    reset()
    await say("confirm")
    tampered = press(button(fake.posts.created[0], texts.BTN_YES))
    tampered["context"]["exp"] = str(int(time.time()) + 3600)
    response = await dispatch.handle_button(tampered)
    check("продлить срок подделкой нельзя", "update" not in response, response)

    reset()
    demos.widgets._answered["старый"] = time.monotonic() - 3600
    check("новый ответ принят", demos.widgets._first_answer("новый"))
    check("старые записи не копятся", "старый" not in demos.widgets._answered, demos.widgets._answered)


async def test_pages():
    print("pages")
    reset()
    await say("pages")
    post = fake.posts.created[0]
    check("первый экран: только вперёд", post["message"] == texts.PAGES[0]
          and [a["name"] for a in post_actions(post)] == [texts.BTN_FORWARD], post)

    response = await dispatch.handle_button(press(button(post, texts.BTN_FORWARD)))
    update = response["update"]
    check("второй экран: обе кнопки", update["message"] == texts.PAGES[1]
          and [a["name"] for a in post_actions(update)] == [texts.BTN_BACK, texts.BTN_FORWARD], update)

    response = await dispatch.handle_button(press(button(update, texts.BTN_FORWARD)))
    last = response["update"]
    check("третий экран: только назад", last["message"] == texts.PAGES[2]
          and [a["name"] for a in post_actions(last)] == [texts.BTN_BACK], last)

    response = await dispatch.handle_button(press(button(last, texts.BTN_BACK)))
    check("назад", response["update"]["message"] == texts.PAGES[1], response)
    check("новых постов нет", len(fake.posts.created) == 1, fake.posts.created)

    reset()
    await say("pages", root_id="root7")
    response = await dispatch.handle_button(press(post_actions(fake.posts.created[0])[0]))
    context = post_actions(response["update"])[0]["integration"]["context"]
    check("кнопки помнят тред", context["root"] == "root7", context)


run_suite(test_menu, test_select, test_modal, test_ephemeral, test_confirm, test_pages)
