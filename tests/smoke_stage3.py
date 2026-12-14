"""Этап 3: сценарии и файлы. Запуск: tests/run_all.sh"""

import asyncio
import csv
import io
import logging
import os
import subprocess
import sys
import time
import zipfile
from datetime import timedelta

from harness import TMP, check, demo_click, fake, post_actions, press, reset, run_suite, say, sent, settle

from PIL import Image

import db
import demos.scenarios
import dispatch
import fuzzy
import image_utils
import main
import preflight
import registry
import report
import router
import scheduler
import texts
import timeutil

CHANNEL = {"channel_id": "c1", "is_dm": False}


def jpeg(width=3000, height=2000):
    """Шумная картинка: такая плохо сжимается, поэтому результат заметно меняет размер."""
    img = Image.effect_noise((width, height), 80).convert("RGB")
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=95)
    return out.getvalue()


def png_with_alpha():
    out = io.BytesIO()
    Image.new("RGBA", (100, 100), (255, 0, 0, 128)).save(out, format="PNG")
    return out.getvalue()


def future_date():
    return timeutil.fmt(timeutil.now_utc() + timedelta(days=3))


def quiet():
    """Для проверок, где ошибка в логе ожидаема."""
    class Quiet:
        def __enter__(self):
            logging.disable(logging.CRITICAL)

        def __exit__(self, *_):
            logging.disable(logging.NOTSET)
    return Quiet()


def button(post, label):
    return next(a for a in post_actions(post) if a["name"] == label)


async def to_step(step):
    """Проводит анкету до шага step."""
    await say("wizard")
    await settle()
    if step == "name":
        return
    await say("Корпоратив")
    if step == "count":
        return
    await say("25")
    if step == "date":
        return
    await say(future_date())
    if step == "photo":
        return
    await say("пропустить")


async def test_menu():
    print("Меню")
    group = [d.name for d in registry.DEMOS.values() if d.group == "Сценарии"]
    check("группа «Сценарии»", group == ["wizard", "quiz"], group)
    group = [d.name for d in registry.DEMOS.values() if d.group == "Файлы"]
    check("группа «Файлы»", group == ["photo", "report", "send_file", "send_photo"], group)
    check("только в личке — сценарии и приём файлов",
          [d.name for d in registry.DEMOS.values() if d.dm_only] == ["wizard", "quiz", "photo"])
    check("надписи до 24 символов", all(len(d.label) <= 24 for d in registry.DEMOS.values()))
    with quiet():
        check("тексты проходят проверку", preflight._text_problems() == [], preflight._text_problems())
        check("при рабочих настройках нет ✗", preflight.log_report() == 0)


async def test_wizard_steps():
    print("Анкета: шаги и проверки")
    reset()
    await say("wizard", **CHANNEL)
    check("в канале отказ", sent() == [texts.DM_ONLY], sent())

    reset()
    await to_step("name")
    check("первый вопрос", sent() == [texts.WIZARD_NAME_PROMPT], sent())
    draft = await db.get_draft("u1")
    check("черновик в БД", draft and draft["step"] == "name" and draft["data"]["channel_id"] == "dm1", draft)

    await say("x" * 101)
    check("длинное название", sent()[-1] == texts.WIZARD_NAME_ERROR.format(max=100), sent())
    await say("  Корпоратив   @channel ")
    check("название принято, идём дальше", sent()[-1] == texts.WIZARD_COUNT_PROMPT, sent())

    for bad in ("много", "0", "1001", "2.5"):
        await say(bad)
        check(f"число {bad!r}", sent()[-1] == texts.WIZARD_COUNT_ERROR.format(min=1, max=1000), sent()[-1])
    await say("25")
    check("дата: вопрос с примером", sent()[-1].startswith("**Шаг 3 из 4.**"), sent()[-1])

    await say("завтра")
    check("плохая дата", sent()[-1].startswith("Не получилось"), sent()[-1])
    await say("31.02.2030 12:00")
    check("несуществующая дата", sent()[-1].startswith("Не получилось"), sent()[-1])
    await say("01.01.2020 12:00")
    check("прошедшая дата", sent()[-1] == texts.WIZARD_DATE_PAST, sent()[-1])
    await say(future_date())
    check("вопрос о картинке", sent()[-1] == texts.WIZARD_PHOTO_PROMPT, sent()[-1])
    check("кнопка «Пропустить»", [a["name"] for a in post_actions(fake.posts.created[-1])] == [texts.BTN_SKIP])

    await say("что-то")
    check("текст вместо картинки", sent()[-1] == texts.WIZARD_PHOTO_EXPECTED, sent()[-1])
    await say("ПРОПУСТИТЬ")
    post = fake.posts.created[-1]
    check("предпросмотр без файла", "Мероприятие: Корпоратив @​channel" in post["message"]
          and "Гостей: 25" in post["message"] and "file_ids" not in post, post)
    check("кнопки подтверждения", [a["name"] for a in post_actions(post)]
          == [texts.BTN_WIZARD_OK, texts.BTN_WIZARD_CANCEL], post)

    await say("всё хорошо")
    check("текст на предпросмотре", sent()[-1] == texts.WIZARD_USE_BUTTONS, sent()[-1])

    response = await dispatch.handle_button(press(button(post, texts.BTN_WIZARD_OK), post_id="p9"))
    post_id, patch = fake.posts.patched[-1]
    check("принято: кнопки сняты", post_id == "p9" and patch["props"] == {"attachments": []}
          and texts.WIZARD_DONE in patch["message"] and "Гостей: 25" in patch["message"], patch)
    check("пост правится, а не заменяется: иначе пропадёт картинка", response == {} and "file_ids" not in patch, response)
    check("данные удалены", await db.get_draft("u1") is None)
    check("ожидание снято", "u1" not in router._waiting)
    response = await dispatch.handle_button(press(button(post, texts.BTN_WIZARD_OK), post_id="p9"))
    check("двойной клик ничего не делает", response == {}, response)

    await say("после анкеты")
    check("дальше обычный режим", sent()[-1] == texts.WELCOME.format(prefix=""), sent()[-1])

    reset()
    await to_step("preview")
    post = fake.posts.created[-1]
    response = await dispatch.handle_button(press(button(post, texts.BTN_WIZARD_CANCEL), post_id="p9"))
    check("кнопка «Отменить»", response == {} and texts.WIZARD_CANCELLED in fake.posts.patched[-1][1]["message"], response)
    check("данные удалены", await db.get_draft("u1") is None)

    reset()
    await to_step("count")
    await say("Отмена")
    check("«отмена» текстом", sent()[-1] == texts.CANCELLED, sent()[-1])
    check("черновик удалён", await db.get_draft("u1") is None)


async def test_wizard_photo():
    print("Анкета: картинка")
    reset()
    await to_step("photo")
    post = fake.posts.created[-1]
    await say("пропустить")
    preview = fake.posts.created[-1]
    posts_before = len(fake.posts.created)
    response = await dispatch.handle_button(press(button(post, texts.BTN_SKIP)))
    check("старая кнопка «Пропустить» ничего не делает", response == {} and len(fake.posts.created) == posts_before,
          (response, len(fake.posts.created)))
    await dispatch.handle_button(press(button(preview, texts.BTN_WIZARD_CANCEL)))

    reset()
    await to_step("photo")
    skip = button(fake.posts.created[-1], texts.BTN_SKIP)
    response = await dispatch.handle_button(press(skip))
    check("кнопка «Пропустить»: снята, дальше предпросмотр",
          response == {"update": {"message": texts.WIZARD_PHOTO_PROMPT, "props": {"attachments": []}}}
          and "**Анкета**" in sent()[-1], (response, sent()[-1]))
    response = await dispatch.handle_button(press(skip))
    check("повторное нажатие", response == {}, response)
    await dispatch.handle_button(press(button(fake.posts.created[-1], texts.BTN_WIZARD_CANCEL)))

    reset()
    await to_step("photo")
    fake.files.add("doc", b"%PDF", name="a.pdf", mime="application/pdf")
    await say("", files=["doc"])
    check("не картинка", sent()[-1] == texts.IMAGE_EXPECTED, sent()[-1])
    fake.files.add("big", b"x", size=16 * 1024 * 1024)
    await say("", files=["big"])
    check("слишком большой файл", sent()[-1] == texts.FILE_TOO_BIG.format(max=15), sent()[-1])
    check("большой файл не скачивался", fake.files.downloaded == [], fake.files.downloaded)

    fake.files.add("pic", jpeg(800, 600))
    await say("", files=["pic"])
    draft = await db.get_draft("u1")
    post = fake.posts.created[-1]
    check("в черновике только file_id", draft["data"]["photo"] == "pic", draft)
    check("предпросмотр с файлом", post.get("file_ids") == ["up1"] and fake.files.uploaded[0][1] == "preview.jpg", post)
    await dispatch.handle_button(press(button(post, texts.BTN_WIZARD_OK)))

    reset()
    await to_step("photo")
    fake.files.add("broken", b"not an image")
    await say("", files=["broken"])
    check("битый файл: снова вопрос о картинке", sent()[-2:] == [texts.IMAGE_FAILED, texts.WIZARD_PHOTO_PROMPT], sent())
    draft = await db.get_draft("u1")
    check("битый файл забыт", draft["step"] == "photo" and "photo" not in draft["data"], draft)
    await db.delete_draft("u1")


async def test_wizard_restart():
    print("Анкета: рестарт и таймаут")
    reset()
    await to_step("date")
    router._waiting.clear()  # так выглядит процесс после рестарта: в памяти пусто, в БД черновик
    await demos.scenarios._restore_wizards()
    check("ожидание восстановлено", "u1" in router._waiting)
    await say(future_date())
    check("анкета продолжается с того же шага", sent()[-1] == texts.WIZARD_PHOTO_PROMPT, sent()[-1])
    await say("пропустить")
    check("данные на месте", "Мероприятие: Корпоратив" in sent()[-1] and "Гостей: 25" in sent()[-1], sent()[-1])
    await db.delete_draft("u1")

    reset()
    await to_step("count")
    router._waiting.clear()
    await db.execute("UPDATE drafts SET updated_at = ? WHERE user_id = 'u1'",
                     (timeutil.to_iso(timeutil.now_utc() - timedelta(hours=1)),))
    await demos.scenarios._restore_wizards()
    await scheduler.tick()
    check("просроченный черновик удаляется", await db.get_draft("u1") is None)
    check("пользователь предупреждён", sent()[-1] == texts.WAIT_EXPIRED, sent()[-1])

    reset()
    await to_step("count")
    router._waiting["u1"].deadline = time.monotonic() - 1
    await scheduler.tick()
    check("таймаут в работе: черновик удалён", await db.get_draft("u1") is None and "u1" not in router._waiting)
    check("таймаут: сообщение", sent()[-1] == texts.WAIT_EXPIRED, sent()[-1])


async def test_order_and_errors():
    print("Порядок сообщений и сбои")
    reset()
    await to_step("name")
    slow = db.save_draft

    async def delayed(*args):
        await asyncio.sleep(0.05)
        await slow(*args)

    demos.scenarios.db.save_draft = delayed
    try:
        first = asyncio.create_task(say("Быстрое название", post_id="m1"))
        second = asyncio.create_task(say("40", post_id="m2"))
        await asyncio.gather(first, second)
    finally:
        demos.scenarios.db.save_draft = slow
    draft = await db.get_draft("u1")
    check("быстрые сообщения идут по очереди", draft["step"] == "date" and draft["data"]["name"] == "Быстрое название"
          and draft["data"]["count"] == 40, draft)
    await db.delete_draft("u1")

    reset()
    await to_step("count")

    async def broken(*_args):
        raise RuntimeError("БД занята")

    demos.scenarios.db.save_draft = broken
    try:
        with quiet():
            await say("30")
    finally:
        demos.scenarios.db.save_draft = slow
    check("сбой на шаге: бот сообщает", sent()[-1] == texts.GENERIC_ERROR, sent()[-1])
    check("сбой на шаге: ожидание осталось", "u1" in router._waiting)
    await say("30")
    draft = await db.get_draft("u1")
    check("повторный ответ принят", draft["step"] == "date" and draft["data"]["count"] == 30, draft)
    await db.delete_draft("u1")

    reset()
    await to_step("count")
    await dispatch.handle_button(demo_click("status"))
    await settle()
    check("кнопка меню не прерывает сценарий", sent()[-1] == texts.FINISH_SCENARIO
          and "u1" in router._waiting, sent()[-1])
    await say("30")
    check("сценарий продолжается", (await db.get_draft("u1"))["step"] == "date")
    await db.delete_draft("u1")

    reset()
    await say("echo")
    await dispatch.handle_button(demo_click("status"))
    await settle()
    check("простой вопрос нажатие снимает", "u1" not in router._waiting and sent()[-1].startswith("**Статус"), sent())

    reset()
    await to_step("preview")
    old = button(fake.posts.created[-1], texts.BTN_WIZARD_OK)
    await db.delete_draft("u1")
    router._waiting.clear()
    await to_step("preview")
    response = await dispatch.handle_button(press(old))
    check("кнопка прошлой анкеты не закрывает новую", response == {} and await db.get_draft("u1") is not None, response)
    await db.delete_draft("u1")


async def test_quiz():
    print("Викторина")
    check("сравнение: опечатка", fuzzy.is_match("Пириж", "Париж"))
    check("сравнение: регистр и ё", fuzzy.is_match("ЮПИТЁР", "Юпитер"))
    check("сравнение: порядок слов", fuzzy.is_match("Пушкин Александр", "Александр Пушкин"))
    check("сравнение: чужой ответ", not fuzzy.is_match("Рим", "Париж"))
    check("сравнение: пусто", not fuzzy.is_match("", "Париж"))

    reset()
    await say("quiz", **CHANNEL)
    check("в канале отказ", sent() == [texts.DM_ONLY], sent())

    reset()
    await say("quiz")
    check("первый вопрос", texts.QUIZ[0][0] in sent()[-1], sent())
    await say("пириж")
    check("опечатка засчитана", sent()[-1].startswith(texts.QUIZ_RIGHT) and texts.QUIZ[1][0] in sent()[-1], sent()[-1])
    await say("пушкин")
    check("один из вариантов ответа", sent()[-1].startswith(texts.QUIZ_RIGHT), sent()[-1])
    await say("Сатурн")
    check("неверный ответ и итог", "Правильный ответ: Юпитер" in sent()[-1]
          and texts.QUIZ_RESULT.format(score=2, total=3) in sent()[-1], sent()[-1])
    check("состояние очищено", not demos.scenarios._quizzes and "u1" not in router._waiting)
    check("в БД ничего", await db.fetchval("SELECT COUNT(*) FROM drafts") == 0)
    await say("дальше")
    check("обычный режим", sent()[-1] == texts.WELCOME.format(prefix=""), sent()[-1])

    reset()
    await say("quiz")
    await say("", files=["f1"])
    check("файл вместо ответа", sent()[-1] == texts.TEXT_EXPECTED and "u1" in router._waiting, sent()[-1])
    await say("отмена")
    check("отмена", sent()[-1] == texts.CANCELLED and not demos.scenarios._quizzes, sent()[-1])

    reset()
    await say("quiz")
    router._waiting["u1"].deadline = time.monotonic() - 1
    await scheduler.tick()
    check("таймаут", sent()[-1] == texts.WAIT_EXPIRED and not demos.scenarios._quizzes, sent()[-1])


async def test_photo():
    print("Фото")
    reset()
    await say("photo", **CHANNEL)
    check("в канале отказ", sent() == [texts.DM_ONLY], sent())

    reset()
    await say("photo")
    check("просьба прислать", sent() == [texts.PHOTO_PROMPT] and "u1" in router._waiting, sent())
    await say("вот")
    check("текст вместо фото", sent()[-1] == texts.IMAGE_EXPECTED and "u1" in router._waiting, sent()[-1])
    await say("отмена")
    check("отмена", sent()[-1] == texts.CANCELLED, sent()[-1])

    reset()
    source = jpeg()
    fake.files.add("pic", source)
    await say("photo")
    await say("", files=["pic"])
    name, data = fake.files.uploaded[0][1:]
    result = Image.open(io.BytesIO(data))
    check("вернул файл", fake.posts.created[-1].get("file_ids") == ["up1"] and name == "compressed.jpg", fake.posts.created[-1])
    check("уменьшил до 1920", max(result.size) <= 1920 and len(data) < len(source), (result.size, len(data)))
    check("написал размеры", sent()[-1].startswith("Готово: было ") and "стало" in sent()[-1], sent()[-1])
    check("ожидание снято", "u1" not in router._waiting)

    reset()
    fake.files.add("alpha", png_with_alpha(), name="a.png", mime="image/png")
    await say("photo")
    await say("", files=["alpha"])
    check("прозрачность: остаётся PNG", fake.files.uploaded[0][1] == "compressed.png", fake.files.uploaded)

    reset()
    out = io.BytesIO()
    Image.new("RGB", (640, 480), "red").save(out, format="WEBP")
    fake.files.add("web", out.getvalue(), name="a.webp", mime="image/webp")
    await say("photo")
    await say("", files=["web"])
    check("WEBP принимается", fake.files.uploaded[0][1] == "compressed.jpg", fake.files.uploaded)

    reset()
    fake.files.add("fake", b"<html>", name="evil.jpg", mime="image/jpeg")
    await say("photo")
    await say("", files=["fake"])
    check("расширение врёт: проверка по содержимому", sent()[-1] == texts.IMAGE_FAILED and "u1" in router._waiting, sent()[-1])

    reset()
    out = io.BytesIO()
    Image.new("1", (9000, 9000)).save(out, format="PNG")
    fake.files.add("bomb", out.getvalue(), name="bomb.png", mime="image/png")
    await say("photo")
    await say("", files=["bomb"])
    check("бомба: маленький файл с огромным растром", sent()[-1] == texts.IMAGE_FAILED, (len(out.getvalue()), sent()[-1]))

    reset()
    fake.files.add("big", b"x", size=15 * 1024 * 1024 + 1)
    await say("photo")
    await say("", files=["big"])
    check("больше лимита: отказ без скачивания", sent()[-1] == texts.FILE_TOO_BIG.format(max=15)
          and fake.files.downloaded == [], (sent()[-1], fake.files.downloaded))

    reset()
    await say("photo")
    with quiet():
        await say("", files=["нет такого"])
    check("нет метаданных", sent()[-1] == texts.IMAGE_FAILED, sent()[-1])

    reset()
    fake.files.add("pic", jpeg(300, 200))
    fake.files.fail_upload = True
    await say("photo")
    with quiet():
        await say("", files=["pic"])
    check("не загрузилось", sent()[-1] == texts.FILE_UPLOAD_FAILED, sent()[-1])

    check("размеры", image_utils.fmt_size(10) == "1 КБ" and image_utils.fmt_size(2048) == "2 КБ"
          and image_utils.fmt_size(2621440) == "2,5 МБ",
          (image_utils.fmt_size(10), image_utils.fmt_size(2048), image_utils.fmt_size(2621440)))


async def test_sending():
    print("Файлы от бота")
    reset()
    await say("report")
    names = [name for _, name, _ in fake.files.uploaded]
    check("отчёт: два файла", names == ["report.csv", "report.zip"] and fake.posts.created[-1]["file_ids"] == ["up1", "up2"],
          (names, fake.posts.created))
    table = fake.files.uploaded[0][2]
    check("CSV для Excel: BOM", table.startswith(b"\xef\xbb\xbf"))
    rows = list(csv.reader(io.StringIO(table.decode("utf-8-sig")), delimiter=";"))
    check("CSV: заголовок и строки", rows[0] == texts.REPORT_HEADER and len(rows) == 1 + len(texts.REPORT_ROWS), rows)
    with zipfile.ZipFile(io.BytesIO(fake.files.uploaded[1][2])) as archive:
        check("ZIP: содержимое", archive.namelist() == ["report.csv", "readme.txt"]
              and archive.read("report.csv") == table, archive.namelist())

    rows = list(csv.reader(io.StringIO(report.csv_bytes(["a"], [("=1+1",), ("@all",), ("обычное",)]).decode("utf-8-sig")),
                           delimiter=";"))
    check("формулы обезврежены", rows[1:] == [["'=1+1"], ["'@all"], ["обычное"]], rows)

    reset()
    await say("send_file")
    check("файл", fake.files.uploaded[0][1] == "demo.txt" and sent() == [texts.SEND_FILE_DONE]
          and fake.posts.created[0]["file_ids"] == ["up1"], fake.files.uploaded)

    reset()
    await say("send_photo")
    name, data = fake.files.uploaded[0][1:]
    picture = Image.open(io.BytesIO(data))
    check("картинка", name == "demo.jpg" and picture.format == "JPEG" and picture.size == (800, 450), picture)

    reset()
    await say("send_file", **CHANNEL)
    check("в канале работает", fake.posts.created[0]["channel_id"] == "c1"
          and fake.files.uploaded[0][0] == "c1", fake.files.uploaded)

    reset()
    await dispatch.handle_button(demo_click("report"))
    await settle()
    check("кнопка меню", len(fake.files.uploaded) == 2, fake.files.uploaded)

    reset()
    fake.files.fail_upload = True
    with quiet():
        await say("report")
    check("не загрузилось", sent() == [texts.FILE_UPLOAD_FAILED], sent())


async def test_nothing_on_disk():
    print("Хранение")
    project = os.path.dirname(os.path.abspath(db.__file__))
    env = {**os.environ, "DB_PATH": "data/x.db", "PYTHONPATH": project}
    result = subprocess.run([sys.executable, "-c", "import config; print(config.DB_PATH)"], cwd="/", env=env,
                            capture_output=True, text=True, timeout=30)
    check("относительный путь к БД считается от проекта, а не от текущей папки",
          result.stdout.strip() == os.path.join(project, "data/x.db"), (result.stdout, result.stderr))
    names = {name for _, _, files in os.walk(TMP) for name in files}
    check("на диске только база", all(name.startswith("bot.db") for name in names), names)
    tables = {r["name"] for r in await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'"
                                                   " AND name NOT LIKE 'sqlite_%'")}
    check("таблиц две", tables == {"drafts", "scheduled_tasks"}, tables)
    check("черновиков не осталось", await db.fetchval("SELECT COUNT(*) FROM drafts") == 0)
    check("замки не мешают завершению", not main._message_tasks and not router.background)


run_suite(test_menu, test_wizard_steps, test_wizard_photo, test_wizard_restart, test_order_and_errors, test_quiz,
          test_photo, test_sending, test_nothing_on_disk)
