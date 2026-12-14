"""
Картинки в памяти (§5 TZ.md): на диск ничего не пишем. Проверка, что файл действительно
JPEG/PNG/WEBP, поворот по EXIF, ресайз и перекодирование.

Результат не больше 1920×1080 (вертикальная — 1080×1920) и не больше 3 МБ.
Перекодирование заодно удаляет метаданные EXIF (в том числе геолокацию с телефона).
Изображение с прозрачностью сохраняется в PNG, остальные — в JPEG.
"""

import asyncio
import warnings
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps

import interactive
import logutil
import texts
from config import MAX_FILE_MB, log

_MAX_LONG_SIDE = 1920
_MAX_SHORT_SIDE = 1080
_MAX_BYTES = 3 * 1024 * 1024

# Защита от «декомпрессионной бомбы»: проверяем габариты ДО декодирования растра.
# JPEG декодируется сразу уменьшенным (draft), поэтому ему можно больше: так проходят
# снимки 108–200 Мп с современных телефонов. PNG/WEBP раскрываются целиком.
MAX_PIXELS = 64_000_000           # ~64 Мп для PNG/WEBP
MAX_PIXELS_JPEG = 250_000_000     # ~250 Мп для JPEG
Image.MAX_IMAGE_PIXELS = MAX_PIXELS_JPEG
# Если в 3 МБ не уложились и при низком качестве — уменьшаем шагами, но не мельче этого.
_MIN_LONG_SIDE = 480
_JPEG_QUALITIES = (88, 80, 70, 60, 50)

# Формат определяем по содержимому, а не по расширению файла. MPO — тот же JPEG с
# дополнительным кадром: так Pillow видит HDR-снимки современных телефонов (iPhone,
# Ultra HDR у Android). Без него обычное фото с телефона «не открывается».
_JPEG_FORMATS = {"JPEG", "MPO"}
_ALLOWED_FORMATS = _JPEG_FORMATS | {"PNG", "WEBP"}
_ALLOWED_EXT = {"jpg", "jpeg", "png", "webp"}
_ALLOWED_MIME = {"image/jpeg", "image/png", "image/webp"}

# Сколько картинок обрабатываем разом: каждая целиком лежит в памяти.
_SLOTS = asyncio.Semaphore(2)


def _has_alpha(img: Image.Image) -> bool:
    if img.mode in ("RGBA", "LA", "PA"):
        return True
    return img.mode == "P" and "transparency" in img.info


def _fit(size: tuple[int, int]) -> tuple[int, int]:
    """Размер, вписанный в 1920×1080 (вертикальный — в 1080×1920); не увеличиваем."""
    w, h = size
    scale = min(1.0, _MAX_LONG_SIDE / max(w, h), _MAX_SHORT_SIDE / min(w, h))
    return max(1, round(w * scale)), max(1, round(h * scale))


def _encode(img: Image.Image, alpha: bool) -> bytes:
    """Кодирует в JPEG (или PNG при прозрачности) не больше _MAX_BYTES: сначала
    снижаем качество JPEG, потом уменьшаем картинку шагами по 20%."""
    while True:
        if alpha:
            out = BytesIO()
            img.save(out, format="PNG", optimize=True)
            if out.tell() <= _MAX_BYTES:
                return out.getvalue()
        else:
            for quality in _JPEG_QUALITIES:
                out = BytesIO()
                img.save(out, format="JPEG", quality=quality, optimize=True)
                if out.tell() <= _MAX_BYTES:
                    return out.getvalue()
        w, h = img.size
        if max(w, h) <= _MIN_LONG_SIDE:
            return out.getvalue()  # мельче не ужимаем: такой файл почти наверняка < 3 МБ
        img = img.resize((max(1, int(w * 0.8)), max(1, int(h * 0.8))), Image.LANCZOS)


def normalize(data: bytes) -> tuple[bytes, str] | None:
    """Байты исходника -> (байты результата, расширение 'jpg'|'png') или None,
    если это не поддерживаемое изображение или его не удалось обработать."""
    try:
        with warnings.catch_warnings():
            # Слишком большой растр — сразу отказ (а не предупреждение в stderr).
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(BytesIO(data))
        if (img.format or "").upper() not in _ALLOWED_FORMATS:
            log.info("Картинка отклонена: формат %r не поддерживается", img.format)
            return None
        width, height = img.size
        limit = MAX_PIXELS_JPEG if img.format in _JPEG_FORMATS else MAX_PIXELS
        if width * height > limit:
            log.info("Картинка отклонена: %dx%d больше %d пикселей", width, height, limit)
            return None
        if img.format in _JPEG_FORMATS:
            # JPEG умеет декодироваться сразу в 1/2, 1/4, 1/8 размера (не меньше
            # нужного): фото 8000×6000 займёт в памяти 4000×3000 вместо полного.
            img.draft(img.mode, (_MAX_SHORT_SIDE, _MAX_SHORT_SIDE))
        img.load()
        img = ImageOps.exif_transpose(img)
        target = _fit(img.size)
        if target != img.size:
            img = img.resize(target, Image.LANCZOS)
        alpha = _has_alpha(img)
        return _encode(img.convert("RGBA" if alpha else "RGB"), alpha), "png" if alpha else "jpg"
    except Exception as e:  # noqa: BLE001 — битый/неподдерживаемый файл = просто отказ
        log.info("Не удалось обработать картинку: %s", logutil.brief(e))
        return None


async def file_problem(file_id: str) -> str | None:
    """Почему файл нельзя взять как картинку (текст для пользователя); None — можно.
    Смотрим только метаданные, сам файл пока не скачиваем."""
    meta = await interactive.get_file_metadata(file_id)
    if meta is None:
        return texts.IMAGE_FAILED
    if (meta.get("size") or 0) > MAX_FILE_MB * 1024 * 1024:
        return texts.FILE_TOO_BIG.format(max=MAX_FILE_MB)
    ext = (meta.get("extension") or "").lower().lstrip(".")
    if ext not in _ALLOWED_EXT and (meta.get("mime_type") or "").lower() not in _ALLOWED_MIME:
        return texts.IMAGE_EXPECTED
    return None


async def load_compressed(file_id: str) -> tuple[bytes, str, int] | None:
    """Скачивает файл и ужимает его в памяти: (результат, расширение, размер исходника).
    None — не удалось скачать или это не картинка."""
    async with _SLOTS:
        source = await interactive.download_file(file_id)
        result = await asyncio.to_thread(normalize, source) if source else None
    return (*result, len(source)) if result else None


def fmt_size(size: int) -> str:
    if size < 1024 * 1024:
        return f"{max(1, round(size / 1024))} КБ"
    return f"{size / (1024 * 1024):.1f} МБ".replace(".", ",")


def demo_picture(label: str) -> bytes:
    """Картинка для send_photo, рисуется в памяти: готовых файлов в проекте нет.
    Подпись — латиницей: встроенный шрифт Pillow кириллицу не знает."""
    width, height = 800, 450
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    for x in range(width):
        share = x / width
        draw.line([(x, 0), (x, height)], fill=(30 + int(30 * share), 60 + int(90 * share), 110 + int(120 * share)))
    draw.ellipse((590, 60, 730, 200), fill=(242, 201, 76))
    draw.text((60, 190), label, fill=(255, 255, 255), font=ImageFont.load_default(size=56))
    out = BytesIO()
    img.save(out, format="JPEG", quality=88)
    return out.getvalue()
