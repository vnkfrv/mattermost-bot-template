"""
Живая проверка этапа 2. Как запускать — в live_mm.py.

Эфемерку в ленту с ролью system admin здесь не проверяем: если человек-админ на сервере
один, снять роль с бота сервер не даёт (TZ.md, §3), и сбой теста оставил бы бота админом.
"""

import os
import time

from live_mm import BOT, Tester, button_labels, check, finish, now_ms

GOOD_FORM = {"title": "Живая форма", "about": "Описание", "count": "7", "link": "https://example.com",
             "choice": "tea", "agree": True, "variant": "second", "day": "2026-12-31",
             "moment": "2026-12-31T12:00:00Z"}


def wait_change(t, post_id, old_message, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = t.post(post_id)
        if current["message"] != old_message:
            return current
        time.sleep(0.2)
    return t.post(post_id)


def test_select(t):
    print("select")
    dm = t.dm_id
    _, replies = t.ask(dm, "select")
    check("сообщение со списком", replies and "Выбрать напиток" in button_labels(replies[0]), replies)
    post = replies[0]
    response = t.click(post, "Выбрать напиток", selected="tea")
    current = wait_change(t, post["id"], post["message"])
    check("выбор дошёл с верной подписью", response.status_code == 200 and "Чай" in current["message"],
          (response.status_code, current["message"]))
    check("пост обновлён на месте, новых нет", len(t.bot_posts(dm, post["create_at"])) == 1)
    action = current["props"]["attachments"][0]["actions"][0]
    check("список остался и показывает выбор", action.get("default_option") == "tea", action)

    response = t.click(current, "Выбрать напиток", selected="cocoa")
    current = wait_change(t, post["id"], current["message"])
    check("можно выбрать другое", "Какао" in current["message"], current["message"])


def test_modal(t):
    print("modal")
    dm = t.dm_id
    _, replies = t.ask(dm, "modal")
    check("текст: кнопка", replies and button_labels(replies[0]) == ["Открыть форму"], replies)
    t.click(replies[0], "Открыть форму")
    opened = t.next_dialog()
    check("сервер принял форму со всеми полями, включая даты", bool(opened), t.bot_posts(dm, replies[0]["create_at"]))
    if not opened:
        return
    types = [e["type"] for e in opened["dialog"]["elements"]]
    check("дошли все типы", types == ["text", "textarea", "text", "text", "select", "select", "bool", "radio",
                                      "date", "datetime"], types)

    response = t.submit(opened, dm, {**GOOD_FORM, "count": "1000", "link": "нет"})
    errors = response.json().get("errors") or {}
    check("ошибки в полях", set(errors) == {"count", "link"}, response.text)

    since = now_ms()
    response = t.submit(opened, dm, {**GOOD_FORM, "user": t.user["id"]})
    replies = t.wait_reply(dm, since)
    message = replies[0]["message"] if replies else ""
    check("форма принята", response.status_code == 200 and "Форма заполнена" in message, (response.text, replies))
    for expected in ("Название: Живая форма", "Число: 7", "Напиток: Чай", f"Пользователь: `{t.user['username']}`",
                     "Галочка: да", "Вариант: Второй", "Дата: 31.12.2026", "Дата и время: 31.12.2026 15:00"):
        check(f"итог: {expected}", expected in message, message)

    _, replies = t.ask(dm, "buttons")
    t.click(replies[0], "Форма")
    check("из меню форма открывается сразу", bool(t.next_dialog()))


def test_ephemeral_dm(t):
    print("ephemeral в личке")
    _, replies = t.ask(t.dm_id, "ephemeral")
    check("объяснение вместо кнопок", replies and "не отображаются" in replies[0]["message"]
          and "attachments" not in replies[0].get("props", {}), replies)


def test_ephemeral_channel(t):
    print("ephemeral в канале")
    channel = t.channel_id
    _, replies = t.ask(channel, f"@{BOT} ephemeral")
    check("две кнопки", replies and button_labels(replies[0]) == ["В тред", "В ленту"], replies)
    post = replies[0]

    t.click(post, "В тред")
    ephemeral = t.next_ephemeral()
    check("в тред: дошло только нажавшему и в тред нажатого поста",
          ephemeral and ephemeral["root_id"] == post["id"] and "в треде" in ephemeral["message"], ephemeral)

    since = now_ms()
    t.click(post, "В ленту")
    replies = t.wait_reply(channel, since)
    check("в ленту без роли: бот говорит об этом", replies and "system admin" in replies[0]["message"], replies)


def test_confirm(t, admin):
    print("confirm")
    dm = t.dm_id
    _, replies = t.ask(dm, "confirm")
    check("вопрос с кнопками", replies and button_labels(replies[0]) == ["Да", "Нет"], replies)
    post = replies[0]
    t.click(post, "Да")
    current = wait_change(t, post["id"], post["message"])
    check("да: кнопки сняты", current["message"] == "Подтверждено."
          and not current["props"].get("attachments"), current)

    _, replies = t.ask(dm, "confirm")
    t.click(replies[0], "Нет")
    current = wait_change(t, replies[0]["id"], replies[0]["message"])
    check("нет", current["message"] == "Отменено.", current["message"])

    if admin is None:
        return
    channel = t.channel_id
    admin.api("POST", f"/channels/{channel}/members", json={"user_id": admin.user["id"]})
    _, replies = t.ask(channel, f"@{BOT} confirm")
    post = replies[0]
    admin.click(post, "Да")
    ephemeral = admin.next_ephemeral()
    check("чужой ответ: отказ только нажавшему", ephemeral and "не вам" in ephemeral["message"], ephemeral)
    check("вопрос остался открыт", t.post(post["id"])["message"] == post["message"])
    t.click(post, "Да")
    current = wait_change(t, post["id"], post["message"])
    check("свой ответ принят", current["message"] == "Подтверждено.", current["message"])


def test_pages(t):
    print("pages")
    _, replies = t.ask(t.dm_id, "pages")
    post = replies[0]
    check("первый экран", "Экран 1 из 3" in post["message"] and button_labels(post) == ["Вперёд"], post)
    t.click(post, "Вперёд")
    current = wait_change(t, post["id"], post["message"])
    check("второй экран", "Экран 2 из 3" in current["message"] and button_labels(current) == ["Назад", "Вперёд"], current)
    t.click(current, "Вперёд")
    current2 = wait_change(t, post["id"], current["message"])
    check("третий экран", "Экран 3 из 3" in current2["message"] and button_labels(current2) == ["Назад"], current2)
    t.click(current2, "Назад")
    current3 = wait_change(t, post["id"], current2["message"])
    check("назад", "Экран 2 из 3" in current3["message"], current3["message"])
    check("всё в одном посте", len(t.bot_posts(t.dm_id, post["create_at"])) == 1)


if __name__ == "__main__":
    tester = Tester()
    admin_user = Tester(os.environ["LIVE_ADMIN_USER"], os.environ["LIVE_ADMIN_PASSWORD"]) \
        if os.environ.get("LIVE_ADMIN_USER") else None
    test_select(tester)
    test_modal(tester)
    test_ephemeral_dm(tester)
    test_ephemeral_channel(tester)
    test_confirm(tester, admin_user)
    test_pages(tester)
    finish()
