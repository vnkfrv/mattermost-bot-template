"""
Конфигурация бота-шаблона: логирование, чтение .env, подключение к Mattermost,
HTTP-сервер, хранилище, часовой пояс и необязательные возможности (LLM, почта).

Валидация в два слоя:
  1) здесь при импорте — жёстко обязательные для старта процесса (URL/BOT_TOKEN/
     BOT_USERNAME): без них клиент MM не создать, сразу выходим;
  2) `preflight.log_report()` при старте main — полная проверка ВСЕХ переменных с
     понятным отчётом (✓/⚠/✗); при ошибках (✗) бот не стартует.

Время: в БД и во всех сравнениях — UTC. Пользователь видит время в DISPLAY_TZ
(по умолчанию Europe/Moscow) — см. timeutil.py.
"""

import logging
import os
import sys
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

import logutil

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("template-bot")

# ---------------------------------------------------------------------------
# Жёстко обязательные переменные (без них не создать MM-клиент) — проверяем сразу
# ---------------------------------------------------------------------------

_REQUIRED_ENV_VARS = ["URL", "BOT_TOKEN", "BOT_USERNAME"]

_missing = [v for v in _REQUIRED_ENV_VARS if not (os.getenv(v) or "").strip()]
if _missing:
    for _v in _missing:
        log.critical("Отсутствует обязательная переменная окружения: %s", _v)
    log.critical("Проверьте .env — обязательны: %s", ", ".join(_REQUIRED_ENV_VARS))
    sys.exit(1)


def _env_str(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


# Опечатки в числах и флагах .env. preflight показывает их как ✗ и бот не стартует: иначе
# он молча работал бы со значением по умолчанию, а не с тем, что написано в .env.
CONFIG_PROBLEMS: list[str] = []


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name, str(default))
    try:
        return int(raw)
    except ValueError:
        CONFIG_PROBLEMS.append(f"{name}={raw!r} — нужно целое число")
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env_str(name, "true" if default else "false").lower()
    if raw in ("1", "true", "yes", "on", "да"):
        return True
    if raw in ("0", "false", "no", "off", "нет", ""):
        return False
    CONFIG_PROBLEMS.append(f"{name}={raw!r} — нужно true или false")
    return default


# ---------------------------------------------------------------------------
# Логи: ошибки одной строкой; полные трейсбеки — только по LOG_TRACEBACKS=true
# ---------------------------------------------------------------------------

LOG_TRACEBACKS = _env_bool("LOG_TRACEBACKS", False)
logutil.install(LOG_TRACEBACKS)

# ---------------------------------------------------------------------------
# Mattermost
# ---------------------------------------------------------------------------

URL = _env_str("URL")
BOT_TOKEN = _env_str("BOT_TOKEN")
# username в MM всегда в нижнем регистре — сравниваем строчные.
BOT_USERNAME = _env_str("BOT_USERNAME").lstrip("@").lower()
MM_SCHEME = _env_str("MM_SCHEME", "https").lower()
MM_PORT = _env_int("MM_PORT", 443)
# Таймаут одного REST-запроса к MM, с. Без него зависший запрос навсегда занял бы
# поток из пула, и бот со временем перестал бы отвечать.
MM_REQUEST_TIMEOUT_SEC = _env_int("MM_REQUEST_TIMEOUT_SEC", 30)

# ---------------------------------------------------------------------------
# HTTP-сервер (health-check, кнопки, модалки)
# ---------------------------------------------------------------------------

BUTTON_PORT = _env_int("BUTTON_PORT", 8081)
# Адрес бота, доступный С СЕРВЕРА MM (со схемой и портом, без /button).
BOT_PUBLIC_URL = _env_str("BOT_PUBLIC_URL").rstrip("/")
# Ключ HMAC-подписи контекста кнопок и состояния модалок (dispatch). Обязателен.
BUTTON_SECRET = _env_str("BUTTON_SECRET")
# Внешний порт на хосте (docker-compose публикует его на BUTTON_PORT контейнера).
# Сам бот его не слушает — preflight сверяет его с портом в BOT_PUBLIC_URL.
BOT_HOST_PORT = _env_str("BOT_HOST_PORT")

# ---------------------------------------------------------------------------
# Хранилище: только SQLite, присланные файлы на диск не пишем (§5 TZ.md)
# ---------------------------------------------------------------------------

# Относительный путь считаем от папки проекта: иначе запуск из другой папки молча создал
# бы новую пустую БД, и защита от второго экземпляра (её файл лежит рядом с БД) не сработала.
_PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(_PROJECT_DIR, _env_str("DB_PATH", "data/bot.db"))
# Больше этого входящий файл не скачиваем: он целиком лежал бы в памяти, МБ.
MAX_FILE_MB = _env_int("MAX_FILE_MB", 15)

# ---------------------------------------------------------------------------
# Часовой пояс
# ---------------------------------------------------------------------------

UTC = timezone.utc
DISPLAY_TZ_NAME = _env_str("DISPLAY_TZ", "Europe/Moscow")
DISPLAY_TZ_ERROR: str | None = None  # текст ошибки для preflight (✗), если пояс не найден
try:
    DISPLAY_TZ = ZoneInfo(DISPLAY_TZ_NAME)
except Exception as _e:  # noqa: BLE001 — ZoneInfoNotFoundError / ValueError на кривое имя
    if DISPLAY_TZ_NAME == "Europe/Moscow":
        # Нет базы часовых поясов в образе — Москва без перехода на летнее время,
        # фиксированное смещение UTC+3 даёт тот же результат.
        DISPLAY_TZ = timezone(timedelta(hours=3), "MSK")
        log.warning("База часовых поясов недоступна — использую фиксированный UTC+3 для Москвы")
    else:
        DISPLAY_TZ = UTC
        DISPLAY_TZ_ERROR = f"часовой пояс {DISPLAY_TZ_NAME!r} не найден: {_e}"

# ---------------------------------------------------------------------------
# Планировщик и ожидание ввода
# ---------------------------------------------------------------------------

SCHEDULER_TICK_SEC = _env_int("SCHEDULER_TICK_SEC", 5)
# Сколько бот ждёт следующее сообщение пользователя (§2.5 TZ.md), мин.
INPUT_TIMEOUT_MIN = _env_int("INPUT_TIMEOUT_MIN", 10)

# ---------------------------------------------------------------------------
# Необязательные возможности: без настроек бот работает, демо помечено «не настроено»
# ---------------------------------------------------------------------------

MAGNIT_API_URL = _env_str("MAGNIT_API_URL")
MAGNIT_API_KEY = _env_str("MAGNIT_API_KEY")
MAIL_SYSTEM = _env_str("MAIL_SYSTEM").lower()

# Ключ — значение Demo.needs в реестре; подсказки — texts.FEATURE_HINTS.
FEATURES = {
    "llm": bool(MAGNIT_API_URL and MAGNIT_API_KEY),
    "mail": bool(MAIL_SYSTEM),
}
