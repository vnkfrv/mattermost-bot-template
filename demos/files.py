"""
Группа «Файлы»: приём и отправка файлов (§4.4 TZ.md). Всё в памяти: присланное бот
обрабатывает и забывает, отправляемое создаёт в момент команды (§5 TZ.md).
"""

import asyncio

import image_utils
import interactive
import report
import router
import texts
from registry import Ctx, demo

GROUP = "Файлы"

_PICTURE_LABEL = "Bot template"


async def _send_files(ctx: Ctx, message: str, files: dict[str, bytes]):
    """Загружает файлы {имя: содержимое} и отправляет их одним сообщением."""
    file_ids = [await interactive.upload_bytes(ctx.channel_id, name, content) for name, content in files.items()]
    if None in file_ids:
        await ctx.reply(texts.FILE_UPLOAD_FAILED)
    else:
        await ctx.reply(message, file_ids=file_ids)


@demo("photo", group=GROUP, label="Сжать фото", about="присылаете фото, бот сжимает и возвращает", dm_only=True)
async def photo(ctx):
    router.expect(ctx, _photo_answer)
    await ctx.reply(texts.PHOTO_PROMPT)


async def _photo_answer(ctx: Ctx, _text: str):
    problem = await image_utils.file_problem(ctx.file_ids[0]) if ctx.file_ids else texts.IMAGE_EXPECTED
    image = None if problem else await image_utils.load_compressed(ctx.file_ids[0])
    if image is None:
        router.expect(ctx, _photo_answer)
        await ctx.reply(problem or texts.IMAGE_FAILED)
        return
    content, ext, source_size = image
    await _send_files(ctx, texts.PHOTO_DONE.format(before=image_utils.fmt_size(source_size),
                                                   after=image_utils.fmt_size(len(content))),
                      {f"compressed.{ext}": content})


@demo("report", group=GROUP, label="Отчёт", about="бот присылает CSV и ZIP")
async def report_files(ctx):
    table = report.csv_bytes(texts.REPORT_HEADER, texts.REPORT_ROWS)
    archive = report.zip_bytes({"report.csv": table, "readme.txt": texts.REPORT_README.encode("utf-8")})
    await _send_files(ctx, texts.REPORT_DONE, {"report.csv": table, "report.zip": archive})


@demo("send_file", group=GROUP, label="Файл от бота", about="бот присылает файл")
async def send_file(ctx):
    await _send_files(ctx, texts.SEND_FILE_DONE, {"demo.txt": texts.SEND_FILE_CONTENT.encode("utf-8")})


@demo("send_photo", group=GROUP, label="Фото от бота", about="бот присылает картинку")
async def send_photo(ctx):
    picture = await asyncio.to_thread(image_utils.demo_picture, _PICTURE_LABEL)
    await _send_files(ctx, texts.SEND_PHOTO_DONE, {"demo.jpg": picture})
