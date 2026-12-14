"""Ревью 2026-12-16: каждая находка закрыта проверкой, которая падает на прежнем коде."""

import asyncio
import io
import logging
import os
import subprocess
import sys

from PIL import Image

from harness import (check, click, demo_click, fake, reset, run_suite, sent, settle)

import db  # noqa: E402
import dispatch  # noqa: E402
import image_utils  # noqa: E402
import preflight  # noqa: E402
import registry  # noqa: E402
import report  # noqa: E402
import router  # noqa: E402
import texts  # noqa: E402
import timeutil  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def _open_echo_form(user_id="u1", channel_id="dm1"):
    reset()
    await dispatch.handle_button(demo_click("echo", user_id=user_id, channel_id=channel_id))
    return fake.integration_actions.opened[-1]["dialog"]


def _submit(dialog, value, user_id="u1", channel_id="dm1"):
    return {"user_id": user_id, "channel_id": channel_id, "callback_id": dialog["callback_id"],
            "state": dialog["state"], "submission": {"value": value}}


def _posts_in(channel_id):
    return [p for p in fake.posts.created if p["channel_id"] == channel_id]


async def test_dialog_bound():
    print("Форма привязана к человеку и каналу")
    dialog = await _open_echo_form()
    # Через API Mattermost форму можно отправить с любым каналом, который человек может читать.
    await dispatch.handle_dialog(_submit(dialog, "текст от имени бота", channel_id="town"))
    await settle()
    check("ответ формы не уходит в чужой канал", not _posts_in("town"), _posts_in("town"))
    check("ответ — туда, где форму открыли", any("текст от имени бота" in p["message"] for p in _posts_in("dm1")))

    resp = await dispatch.handle_dialog(_submit(dialog, "второй раз"))
    await settle()
    check("одну форму нельзя отправить дважды", "error" in resp and not any("второй раз" in m for m in sent()), resp)

    dialog = await _open_echo_form()
    resp = await dispatch.handle_dialog(_submit(dialog, "чужая форма", user_id="u2"))
    await settle()
    check("чужую форму не отправить", "error" in resp and not any("чужая форма" in m for m in sent()), resp)

    dialog = await _open_echo_form()
    resp = await dispatch.handle_dialog({**_submit(dialog, ""), "submission": {"value": ""}})
    check("ошибка в поле не тратит форму", "errors" in resp, resp)
    await dispatch.handle_dialog(_submit(dialog, "после исправления"))
    await settle()
    check("после ошибки форму можно отправить", any("после исправления" in m for m in sent()))


async def test_dialog_lengths():
    print("Длина полей проверяется ботом, а не только браузером")
    dialog = await _open_echo_form()
    resp = await dispatch.handle_dialog(_submit(dialog, "я" * 5000))
    await settle()
    check("слишком длинный текст — ошибка в поле", "value" in (resp.get("errors") or {}) and not sent(), resp)

    reset()
    await dispatch.handle_button(demo_click("modal"))
    await settle()
    form = fake.integration_actions.opened[-1]["dialog"]
    resp = await dispatch.handle_dialog({"user_id": "u1", "channel_id": "dm1", "callback_id": form["callback_id"],
                                         "state": form["state"],
                                         "submission": {"title": "x" * 1000, "count": "5", "choice": "a"}})
    await settle()
    check("длинное название формы — ошибка в поле", "title" in (resp.get("errors") or {}) and not sent(), resp)


async def test_message_right_after_scenario():
    print("Ответ, присланный сразу за командой сценария")
    reset()
    answer = texts.QUIZ[0][1][0]
    first = asyncio.create_task(router.handle_message({"id": "m1", "root_id": "", "file_ids": []},
                                                      "u1", "anna", "quiz", "dm1", True))
    second = asyncio.create_task(router.handle_message({"id": "m2", "root_id": "", "file_ids": []},
                                                       "u1", "anna", answer, "dm1", True))
    await asyncio.wait({first, second})
    await settle()
    messages = sent()
    check("второе сообщение — ответ на вопрос, а не приветствие",
          any(texts.QUIZ_RIGHT in m for m in messages) and texts.WELCOME.format(prefix="") not in messages, messages)
    router.stop_waiting("u1")


def _mpo() -> bytes:
    first = Image.new("RGB", (64, 48), (200, 50, 50))
    second = Image.new("RGB", (64, 48), (50, 50, 200))
    out = io.BytesIO()
    first.save(out, format="MPO", save_all=True, append_images=[second])
    return out.getvalue()


async def test_phone_photo():
    print("HDR-фото с телефона (MPO)")
    data = _mpo()
    check("снимок действительно MPO", Image.open(io.BytesIO(data)).format == "MPO")
    check("MPO принимается как JPEG", image_utils.normalize(data) is not None)


async def test_far_date():
    print("Дата у края календаря")
    try:
        result = timeutil.parse_local("01.01.0001 00:00")
        crashed = False
    except OverflowError:
        result, crashed = None, True
    check("01.01.0001 00:00 — «не разобрать», а не сбой", not crashed and result is None)


async def test_short_secret():
    print("Короткий BUTTON_SECRET")
    logging.disable(logging.CRITICAL)
    saved = preflight.BUTTON_SECRET
    try:
        preflight.BUTTON_SECRET = "short"
        check("секрет короче 16 символов — бот не стартует", preflight.log_report() >= 1)
    finally:
        preflight.BUTTON_SECRET = saved
        logging.disable(logging.NOTSET)


def _preflight_with(**env) -> int:
    """Число ✗ в отдельном процессе с другими переменными окружения."""
    base = {k: v for k, v in os.environ.items()}
    base.update(env)
    code = "import logging, preflight; logging.disable(logging.CRITICAL); print(preflight.log_report())"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=base, capture_output=True, text=True)
    try:
        return int(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return -1


async def test_bad_numbers():
    print("Опечатка в числе или флаге .env")
    check("рабочие настройки проходят", _preflight_with() == 0)
    check("MAX_FILE_MB=15мб — бот не стартует", _preflight_with(MAX_FILE_MB="15мб") >= 1)
    check("LOG_TRACEBACKS=ага — бот не стартует", _preflight_with(LOG_TRACEBACKS="ага") >= 1)


async def test_listen_port():
    print("Порт, который слушает бот")
    check("без Docker: порт в BOT_PUBLIC_URL ≠ BUTTON_PORT — бот не стартует",
          _preflight_with(BOT_HOST_PORT="", BOT_PUBLIC_URL="http://10.0.0.1:8089", BUTTON_PORT="8081") >= 1)
    with open(os.path.join(ROOT, ".env.example"), encoding="utf-8") as f:
        active = [line.split("=", 1)[0] for line in f if "=" in line and not line.lstrip().startswith("#")]
    check(".env.example задаёт BUTTON_PORT вне закомментированных блоков", "BUTTON_PORT" in active, active)


async def test_transaction():
    print("Сбой COMMIT не оставляет открытую транзакцию")
    await db.execute("CREATE TABLE IF NOT EXISTS t_parent (id INTEGER PRIMARY KEY)")
    await db.execute("CREATE TABLE IF NOT EXISTS t_child (pid INTEGER REFERENCES t_parent(id) "
                     "DEFERRABLE INITIALLY DEFERRED)")
    failed = False
    try:
        async with db.transaction() as c:
            await c.execute("INSERT INTO t_child VALUES (42)")  # нарушение ключа видно только на COMMIT
    except Exception:  # noqa: BLE001
        failed = True
    check("COMMIT упал", failed)
    check("после сбоя соединение не внутри транзакции", not db.conn().in_transaction)
    try:
        async with db.transaction() as c:
            await c.execute("INSERT INTO t_parent VALUES (1)")
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    check("следующая транзакция проходит", ok)
    await db.execute("DROP TABLE t_child")
    await db.execute("DROP TABLE t_parent")


async def test_csv_guard():
    print("CSV для Excel")
    out = report.csv_bytes(["a"], [["0012"], ["123456789012"], ["89161234567"], ["12"], ["\tx"]]).decode("utf-8-sig")
    lines = out.splitlines()[1:]
    check("ведущие нули и длинные числа — текстом", lines[0] == "'0012" and lines[1] == "'123456789012", lines)
    check("короткие числа не тронуты", lines[2] == "89161234567" and lines[3] == "12", lines)
    check("управляющий символ в начале — текстом", lines[4].startswith("'"), lines)


run_suite(test_dialog_bound, test_dialog_lengths, test_message_right_after_scenario, test_phone_photo,
          test_far_date, test_short_secret, test_bad_numbers, test_listen_port, test_transaction, test_csv_guard)
