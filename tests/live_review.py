"""Ревью 2026-12-16: живые проверки находок (запускает tests/live_run.py, можно и отдельно).

— форму нельзя отправить в чужой канал и нельзя отправить дважды;
— длину поля проверяет бот, а не только браузер;
— ответ, присланный сразу за командой сценария, попадает в сценарий;
— HDR-фото с телефона (MPO) принимается;
— дата «01.01.0001 00:00» — подсказка, а не «Произошла ошибка».
"""

import io
import time

from PIL import Image

from live_mm import Tester, check, finish, now_ms

WELCOME = "Привет! Я бот-шаблон"
GENERIC_ERROR = "Произошла ошибка"


def open_echo_form(t):
    _, replies = t.ask(t.dm_id, "buttons")
    t.click(replies[0], "Эхо")
    return t.next_dialog()


def test_forged_form(t):
    print("Форма и чужой канал")
    other = t.api("GET", f"/teams/{t.team['id']}/channels/name/bot-only").json()["id"]
    dialog = open_echo_form(t)
    check("форма открылась", dialog is not None)
    if dialog is None:
        return
    since = now_ms()
    response = t.submit(dialog, other, {"value": "Текст от имени бота"})
    time.sleep(3)
    check("API Mattermost приняло отправку с чужим каналом (у тестера есть право читать)",
          response.status_code == 200, response.text)
    check("бот не написал в канал, где тестера нет", not t.bot_posts(other, since), t.bot_posts(other, since))
    check("ответ пришёл туда, где форму открыли",
          any("Текст от имени бота" in p["message"] for p in t.bot_posts(t.dm_id, since)))
    since = now_ms()
    response = t.submit(dialog, t.dm_id, {"value": "повторная отправка"})
    time.sleep(2)
    check("ту же форму второй раз не отправить", "error" in response.json()
          and not any("повторная" in p["message"] for p in t.bot_posts(t.dm_id, since)), response.text)


def test_long_value(t):
    print("Длина поля")
    dialog = open_echo_form(t)
    if dialog is None:
        check("форма открылась", False)
        return
    since = now_ms()
    response = t.submit(dialog, t.dm_id, {"value": "я" * 5000})
    time.sleep(2)
    check("слишком длинный текст — ошибка в поле", "errors" in response.json()
          and not t.bot_posts(t.dm_id, since), response.text[:200])


def test_quick_answer(t):
    print("Ответ сразу за командой сценария")
    first = t.say(t.dm_id, "quiz")
    t.say(t.dm_id, "Париж")
    replies = t.wait_reply(t.dm_id, first["create_at"], count=2)
    messages = [p["message"] for p in replies]
    check("ответ засчитан, а не принят за приветствие",
          any("Верно!" in m for m in messages) and not any(m.startswith(WELCOME) for m in messages), messages)
    t.ask(t.dm_id, "отмена")


def _mpo() -> bytes:
    first = Image.new("RGB", (640, 480), (200, 60, 60))
    second = Image.new("RGB", (640, 480), (60, 60, 200))
    out = io.BytesIO()
    first.save(out, format="MPO", save_all=True, append_images=[second])
    return out.getvalue()


def test_phone_photo(t):
    print("HDR-фото с телефона (MPO)")
    t.ask(t.dm_id, "photo")
    file_id = t.upload(t.dm_id, "iphone.jpg", _mpo())
    _, replies = t.ask(t.dm_id, "", file_ids=[file_id])
    names = [f["name"] for p in replies for f in t.post_files(p)]
    check("бот вернул сжатое фото", "compressed.jpg" in names, [p["message"] for p in replies])
    if "compressed.jpg" not in names:
        t.ask(t.dm_id, "отмена")  # бот ещё ждёт фото: следующая проверка не должна в это попасть


def test_far_date(t):
    print("Дата у края календаря")
    t.ask(t.dm_id, "wizard")
    t.ask(t.dm_id, "Проверка даты")
    t.ask(t.dm_id, "3")
    _, replies = t.ask(t.dm_id, "01.01.0001 00:00")
    messages = [p["message"] for p in replies]
    check("подсказка о формате, а не «Произошла ошибка»",
          any("разобрать дату" in m for m in messages) and not any(GENERIC_ERROR in m for m in messages), messages)
    t.ask(t.dm_id, "отмена")


if __name__ == "__main__":
    tester = Tester()
    test_forged_form(tester)
    test_long_value(tester)
    test_quick_answer(tester)
    test_phone_photo(tester)
    test_far_date(tester)
    finish()
