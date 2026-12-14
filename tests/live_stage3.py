"""Живая проверка этапа 3. Как запускать — в live_mm.py."""

import csv
import io
import sys
import time
import zipfile
from datetime import datetime, timedelta

from PIL import Image

from live_mm import BOT, Tester, button_labels, check, finish

CHECK_DATE = (datetime.now() + timedelta(days=3)).strftime("%d.%m.%Y 12:00")


def jpeg(width, height):
    img = Image.effect_noise((width, height), 80).convert("RGB")
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=95)
    return out.getvalue()


def wait_change(t, post_id, old_message, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = t.post(post_id)
        if current["message"] != old_message:
            return current
        time.sleep(0.2)
    return t.post(post_id)


def test_photo(t):
    print("photo")
    dm = t.dm_id
    _, replies = t.ask(dm, "photo")
    check("просьба прислать", replies and "Пришлите фото" in replies[0]["message"], replies)
    source = jpeg(3000, 2000)
    file_id = t.upload(dm, "снимок.jpg", source)
    _, replies = t.ask(dm, "", file_ids=[file_id])
    check("ответ с размерами", replies and "было" in replies[0]["message"], replies)
    files = t.post_files(replies[0]) if replies else []
    check("вернул файл", len(files) == 1 and files[0]["name"] == "compressed.jpg", files)
    if files:
        result = t.download(files[0]["id"])
        size = Image.open(io.BytesIO(result)).size
        check("файл настоящий и меньше исходного", max(size) <= 1920 and len(result) < len(source),
              (size, len(result), len(source)))

    t.ask(dm, "photo")
    file_id = t.upload(dm, "не картинка.txt", "просто текст".encode("utf-8"))
    _, replies = t.ask(dm, "", file_ids=[file_id])
    check("текстовый файл: отказ", replies and "Нужна картинка" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "отмена")
    check("отмена", replies and replies[0]["message"] == "Отменено.", replies)

    _, replies = t.ask(dm, "photo")
    file_id = t.upload(dm, "обман.jpg", b"<html>not an image</html>")
    _, replies = t.ask(dm, "", file_ids=[file_id])
    check("файл с чужим расширением: проверка по содержимому", replies and "Не удалось" in replies[0]["message"], replies)
    t.ask(dm, "отмена")


def go_to_photo_step(t):
    dm = t.dm_id
    t.ask(dm, "wizard")
    t.ask(dm, "Живая анкета")
    t.ask(dm, "25")
    return t.ask(dm, CHECK_DATE)[1]


def test_wizard(t):
    print("wizard")
    dm = t.dm_id
    _, replies = t.ask(dm, "wizard")
    check("шаг 1", replies and "Шаг 1 из 4" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "x" * 101)
    check("слишком длинное название", replies and "от 1 до 100" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "Живая анкета @channel")
    check("шаг 2", replies and "Шаг 2 из 4" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "много")
    check("не число", replies and "целое число" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "25")
    check("шаг 3", replies and "Шаг 3 из 4" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "01.01.2020 12:00")
    check("прошедшая дата", replies and "уже прошла" in replies[0]["message"], replies)
    _, replies = t.ask(dm, CHECK_DATE)
    check("шаг 4 с кнопкой", replies and button_labels(replies[0]) == ["Пропустить"], replies)

    picture = jpeg(800, 600)
    file_id = t.upload(dm, "картинка.jpg", picture)
    _, replies = t.ask(dm, "", file_ids=[file_id])
    check("предпросмотр", replies and button_labels(replies[0]) == ["Всё верно", "Отменить"], replies)
    preview = replies[0]
    check("в предпросмотре картинка", [f["name"] for f in t.post_files(preview)] == ["preview.jpg"], t.post_files(preview))
    check("упоминание обезврежено", "@channel" not in preview["message"] and "Живая анкета" in preview["message"],
          preview["message"])

    _, replies = t.ask(dm, "ещё текст")
    check("текст на предпросмотре", replies and "кнопку" in replies[0]["message"], replies)

    t.click(preview, "Всё верно")
    current = wait_change(t, preview["id"], preview["message"])
    check("принято, кнопки сняты", "Анкета принята" in current["message"] and not current["props"].get("attachments"), current)
    check("картинка осталась в посте", len(t.post_files(current)) == 1, t.post_files(current))
    _, replies = t.ask(dm, "после анкеты")
    check("обычный режим", replies and "text_msg" in replies[0]["message"], replies)

    replies = go_to_photo_step(t)
    post = replies[0]
    t.click(post, "Пропустить")
    replies = t.wait_reply(dm, post["create_at"], count=2)
    check("кнопка «Пропустить»: предпросмотр без файла", len(replies) == 2 and not t.post_files(replies[1]), replies)
    current = t.post(post["id"])
    check("кнопка снята", not current["props"].get("attachments"), current)
    preview = replies[1]
    t.click(preview, "Отменить")
    current = wait_change(t, preview["id"], preview["message"])
    check("кнопка «Отменить»", "отменена" in current["message"], current["message"])

    go_to_photo_step(t)
    _, replies = t.ask(dm, "отмена")
    check("«отмена» текстом", replies and replies[0]["message"] == "Отменено.", replies)

    _, replies = t.ask(dm, "buttons")
    menu = replies[0]
    t.ask(dm, "wizard")
    since = int(time.time() * 1000)
    t.click(menu, "Статус бота")
    replies = t.wait_reply(dm, since)
    check("меню не прерывает сценарий", replies and "идёт сценарий" in replies[0]["message"], replies)
    t.ask(dm, "отмена")


def test_order(t):
    print("Порядок быстрых сообщений")
    dm = t.dm_id
    t.ask(dm, "wizard")
    first = t.say(dm, "Быстрая анкета")
    t.say(dm, "7")
    t.say(dm, CHECK_DATE)
    replies = t.wait_reply(dm, first["create_at"], count=3)
    messages = [r["message"] for r in replies]
    check("три сообщения подряд — три шага", len(replies) == 3 and "Шаг 4 из 4" in messages[-1], messages)
    t.ask(dm, "отмена")


def test_quiz(t):
    print("quiz")
    dm = t.dm_id
    _, replies = t.ask(dm, "quiz")
    check("первый вопрос", replies and "Вопрос 1" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "Парижж")
    check("опечатка прощена", replies and replies[0]["message"].startswith("Верно") and "Вопрос 2" in replies[0]["message"],
          replies)
    _, replies = t.ask(dm, "Лермонтов")
    check("неверный ответ", replies and "Пушкин" in replies[0]["message"], replies)
    _, replies = t.ask(dm, "юпитер")
    check("итог", replies and "2 из 3" in replies[0]["message"], replies)


def test_sending(t):
    print("Файлы от бота")
    dm = t.dm_id
    _, replies = t.ask(dm, "report")
    files = t.post_files(replies[0]) if replies else []
    names = sorted(f["name"] for f in files)
    check("отчёт: два файла", names == ["report.csv", "report.zip"], files)
    if names:
        by_name = {f["name"]: f["id"] for f in files}
        table = t.download(by_name["report.csv"])
        rows = list(csv.reader(io.StringIO(table.decode("utf-8-sig")), delimiter=";"))
        check("CSV читается", table.startswith(b"\xef\xbb\xbf") and rows[0][0] == "Сотрудник", rows)
        with zipfile.ZipFile(io.BytesIO(t.download(by_name["report.zip"]))) as archive:
            check("ZIP читается", sorted(archive.namelist()) == ["readme.txt", "report.csv"], archive.namelist())

    _, replies = t.ask(dm, "send_file")
    files = t.post_files(replies[0]) if replies else []
    check("файл", [f["name"] for f in files] == ["demo.txt"], files)
    if files:
        check("содержимое файла", "создал в памяти" in t.download(files[0]["id"]).decode("utf-8"))

    _, replies = t.ask(dm, "send_photo")
    files = t.post_files(replies[0]) if replies else []
    check("картинка", [f["name"] for f in files] == ["demo.jpg"], files)
    if files:
        check("картинка открывается", Image.open(io.BytesIO(t.download(files[0]["id"]))).size == (800, 450))

    channel = t.channel_id
    _, replies = t.ask(channel, f"@{BOT} send_file")
    check("в канале работает", replies and [f["name"] for f in t.post_files(replies[0])] == ["demo.txt"], replies)
    _, replies = t.ask(channel, f"@{BOT} wizard")
    check("анкета в канале: отказ", replies and "в личке" in replies[0]["message"], replies)


def restart_begin(t):
    """Шаг 1 проверки рестарта: анкета на шаге 3. Дальше бота перезапускают вручную."""
    t.ask(t.dm_id, "wizard")
    t.ask(t.dm_id, "Анкета через рестарт")
    _, replies = t.ask(t.dm_id, "12")
    check("анкета дошла до шага 3", replies and "Шаг 3 из 4" in replies[0]["message"], replies)


def restart_end(t):
    """Шаг 2: бот перезапущен, анкета должна продолжиться с того же места."""
    _, replies = t.ask(t.dm_id, CHECK_DATE)
    check("после рестарта анкета продолжилась", replies and "Шаг 4 из 4" in replies[0]["message"], replies)
    _, replies = t.ask(t.dm_id, "пропустить")
    check("данные на месте", replies and "Анкета через рестарт" in replies[0]["message"]
          and "Гостей: 12" in replies[0]["message"], replies)
    if replies:
        t.click(replies[0], "Отменить")


if __name__ == "__main__":
    tester = Tester()
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "restart-begin":
        restart_begin(tester)
    elif mode == "restart-end":
        restart_end(tester)
    else:
        test_photo(tester)
        test_wizard(tester)
        test_order(tester)
        test_quiz(tester)
        test_sending(tester)
    finish()
