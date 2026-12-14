"""
Отчёты в памяти: CSV и ZIP. На диск ничего не пишем.

UTF-8 с BOM и разделитель «;» — так файл сразу правильно открывается в Excel с
русской локалью. Апостроф ставится перед тем, что Excel выполнил бы как формулу
(CSV-инъекция) или исказил: ведущие нули и числа длиннее 11 цифр (номер карты, чека,
телефона без «+»). Как в mattermost-promo-bot.
"""

import csv
import io
import re
import zipfile

_EXCEL_BREAKS = re.compile(r"[=+\-@\t\r\n]|(0\d+|\d{12,})$")


def _csv_safe(value) -> str:
    s = "" if value is None else str(value)
    return "'" + s if _EXCEL_BREAKS.match(s) else s


def csv_bytes(header: list[str], rows) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(header)
    writer.writerows([_csv_safe(cell) for cell in row] for row in rows)
    return buf.getvalue().encode("utf-8-sig")


def zip_bytes(files: dict[str, bytes]) -> bytes:
    """Архив из файлов {имя: содержимое}."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buf.getvalue()
