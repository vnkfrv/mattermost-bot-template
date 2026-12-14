"""Живая проверка этапа 1. Как запускать — в live_mm.py."""

import time

from live_mm import BOT, Tester, button_labels, check, finish, now_ms

COMMANDS = ["echo", "me", "status", "format", "thread", "reaction", "edit"]
LABELS = ["Эхо", "Мой профиль", "Статус бота", "Оформление", "Ответ в тред", "Реакция", "Правка поста"]


def test_dm_text(t):
    print("Личка, текст")
    dm = t.dm_id
    _, replies = t.ask(dm, "привет")
    check("приветствие", replies and "text_msg" in replies[0]["message"] and "buttons" in replies[0]["message"], replies)

    _, replies = t.ask(dm, "text_msg")
    check("text_msg: все команды", replies and all(f"`{c}" in replies[0]["message"] for c in COMMANDS), replies)

    _, replies = t.ask(dm, "echo живая проверка")
    check("echo", replies and replies[0]["message"] == "живая проверка", replies)

    _, replies = t.ask(dm, "echo")
    check("echo без параметра спрашивает", replies and "следующим сообщением" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "ответ на вопрос")
    check("ответ принят", replies and replies[0]["message"] == "ответ на вопрос", replies)

    t.ask(dm, "echo")
    _, replies = t.ask(dm, "отмена")
    check("отмена", replies and replies[0]["message"] == "Отменено.", replies)

    _, replies = t.ask(dm, "me")
    check("me", replies and t.user["username"] in replies[0]["message"], replies)

    _, replies = t.ask(dm, "status")
    check("status: связь и БД", replies and "Связь с Tag: есть" in replies[0]["message"]
          and "База данных: в порядке" in replies[0]["message"], replies)

    _, replies = t.ask(dm, "format")
    check("format: markdown и карточка", replies and "**Жирный**" in replies[0]["message"]
          and replies[0]["props"]["attachments"][0]["title"], replies)

    post, replies = t.ask(dm, "thread")
    check("thread: ответ в тред", replies and replies[0]["root_id"] == post["id"], replies)

    post, replies = t.ask(dm, "reaction")
    reactions = t.api("GET", f"/posts/{post['id']}/reactions").json()
    check("reaction", replies and reactions and reactions[0]["user_id"] == t.bot_id, reactions)

    post, replies = t.ask(dm, "edit")
    check("edit: пост появился", bool(replies), replies)
    if replies:
        target = replies[0]["id"]
        time.sleep(3)
        current = t.api("GET", f"/posts/{target}").json()
        check("edit: текст меняется на месте", current["message"] != replies[0]["message"], current)
        time.sleep(5)
        check("edit: пост удалён", t.api("GET", f"/posts/{target}").status_code == 404)


def test_dm_buttons(t):
    print("Личка, кнопки")
    dm = t.dm_id
    _, replies = t.ask(dm, "buttons")
    check("меню: все кнопки", replies and set(LABELS) <= set(button_labels(replies[0])), replies)
    menu = replies[0]

    since = now_ms()
    response = t.click(menu, "Мой профиль")
    replies = t.wait_reply(dm, since)
    check("кнопка без параметра", response.status_code == 200 and replies
          and t.user["username"] in replies[0]["message"], (response.status_code, replies))

    since = now_ms()
    t.click(menu, "Ответ в тред")
    replies = t.wait_reply(dm, since)
    check("кнопка «Ответ в тред»", replies and replies[0]["root_id"] == menu["id"], replies)

    since = now_ms()
    t.click(menu, "Реакция")
    t.wait_reply(dm, since)
    reactions = t.api("GET", f"/posts/{menu['id']}/reactions").json()
    check("кнопка «Реакция»: на пост меню", bool(reactions), reactions)

    check("очередь модалок пуста", t.dialogs.empty())
    response = t.click(menu, "Эхо")
    dialog = t.next_dialog()
    check("кнопка с параметром открывает модалку", response.status_code == 200 and dialog
          and dialog["dialog"]["title"] == "Эхо", (response.status_code, dialog))
    if dialog:
        response = t.submit(dialog, dm, {"value": "  "})
        check("пустая форма: ошибка в поле", response.json().get("errors", {}).get("value"), response.text)

        since = now_ms()
        response = t.submit(dialog, dm, {"value": "из модалки"})
        replies = t.wait_reply(dm, since)
        check("форма отправлена", response.status_code == 200 and replies
              and replies[0]["message"] == "из модалки", (response.text, replies))


def test_channel(t):
    print("Канал")
    channel = t.channel_id
    post = t.say(channel, "обычное сообщение без упоминания")
    check("без упоминания бот молчит", t.silence(channel, post["create_at"]))

    _, replies = t.ask(channel, f"@{BOT}")
    check("упоминание без команды: приветствие", replies and f"@{BOT} text_msg" in replies[0]["message"], replies)

    _, replies = t.ask(channel, f"@{BOT} text_msg")
    check("text_msg с упоминанием", replies and f"`@{BOT} me`" in replies[0]["message"], replies)

    _, replies = t.ask(channel, f"@{BOT} echo")
    check("без параметра — подсказка", replies and f"@{BOT} echo привет" in replies[0]["message"], replies)

    _, replies = t.ask(channel, f"@{BOT} echo привет всем @channel")
    check("echo: @channel обезврежен", replies and replies[0]["message"] == "привет всем @​channel", replies)

    post = t.say(channel, "корень треда")
    _, replies = t.ask(channel, f"@{BOT} me", root_id=post["id"])
    check("в треде ответ остаётся в треде", replies and replies[0]["root_id"] == post["id"], replies)

    _, replies = t.ask(channel, f"@{BOT} buttons")
    check("меню в канале", replies and set(LABELS) <= set(button_labels(replies[0])), replies)
    if replies:
        menu = replies[0]
        since = now_ms()
        t.click(menu, "Статус бота")
        replies = t.wait_reply(channel, since)
        check("кнопка в канале", replies and "Статус бота" in replies[0]["message"], replies)

        t.click(menu, "Эхо")
        dialog = t.next_dialog()
        check("модалка в канале", bool(dialog), dialog)
        if dialog:
            since = now_ms()
            t.submit(dialog, channel, {"value": "из модалки в канале"})
            replies = t.wait_reply(channel, since)
            check("форма в канале", replies and replies[0]["message"] == "из модалки в канале", replies)


if __name__ == "__main__":
    tester = Tester()
    test_dm_text(tester)
    test_dm_buttons(tester)
    test_channel(tester)
    finish()
