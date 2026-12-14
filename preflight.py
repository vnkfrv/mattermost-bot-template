"""
Проверка конфигурации при старте: печатает понятный отчёт по ВСЕМ переменным
(✓ ок / ⚠ предупреждение / ✗ критично).

`log_report()` возвращает число критичных проблем (✗). main НЕ стартует, если оно > 0 —
так «какая-то переменная не задана/неверна» → бот не поднимется, а в логах видно почему.
Необязательные возможности (LLM, почта) дают только ⚠: без них бот работает.
"""

import os
import string
from urllib.parse import urlparse

import registry
import texts
from config import (
    CONFIG_PROBLEMS, URL, BOT_USERNAME, MM_SCHEME, MM_PORT, MM_REQUEST_TIMEOUT_SEC, LOG_TRACEBACKS,
    BOT_PUBLIC_URL, BOT_HOST_PORT, BUTTON_SECRET, BUTTON_PORT,
    DB_PATH, DISPLAY_TZ_NAME, DISPLAY_TZ_ERROR, FEATURES, MAX_FILE_MB,
    SCHEDULER_TICK_SEC, INPUT_TIMEOUT_MIN,
    log,
)

_OK, _WARN, _CRIT = "✓", "⚠", "✗"

_MIN_SECRET_LEN = 16

# Подстановки, которые код передаёт в шаблоны texts.py (сверено с вызовами .format).
# texts.py правят руками: лишняя {подстановка} или одиночная скобка сломали бы
# сообщение только в момент отправки — preflight ловит это при старте. Строки, которых
# тут нет, подстановок не имеют.
_TEXT_FIELDS = {
    "ARG_HINT": {"example", "name", "prefix"},
    "ARG_PROMPT": {"label"},
    "EDIT_COUNTDOWN": {"n"},
    "EPHEMERAL_DM": {"bot"},
    "FIELD_TOO_LONG": {"max"},
    "FILE_TOO_BIG": {"max"},
    "FORM_RESULT_LINE": {"label", "value"},
    "PHOTO_DONE": {"after", "before"},
    "QUIZ_RESULT": {"score", "total"},
    "QUIZ_WRONG": {"answer"},
    "WIZARD_DATE_PROMPT": {"example"},
    "WIZARD_NAME_ERROR": {"max"},
    "WIZARD_COUNT_ERROR": {"max", "min"},
    "WIZARD_DATE_ERROR": {"example"},
    "WIZARD_PREVIEW": {"count", "date", "name"},
    "MENU_GROUP": {"group"},
    "MENU_LINE": {"about", "command", "mark", "prefix"},
    "ME": {"full_name", "user_id", "username"},
    "NOT_CONFIGURED": {"what"},
    "SELECT_CHOSEN": {"choice"},
    "STALE_BUTTON": {"prefix"},
    "STATUS": {"database", "llm", "mail", "uptime", "websocket"},
    "WELCOME": {"prefix"},
}


def _text_problems() -> list[str]:
    """Проблемы в texts.py, из-за которых сообщение упало бы при отправке."""
    problems = [f"{name}: текст отсутствует" for name in _TEXT_FIELDS if not hasattr(texts, name)]
    for name, value in vars(texts).items():
        if not name.isupper() or not isinstance(value, str):
            continue
        if not value.strip():
            problems.append(f"{name}: текст пустой")
            continue
        allowed = _TEXT_FIELDS.get(name, set())
        try:
            fields = {f for _, f, _, _ in string.Formatter().parse(value) if f is not None}
        except ValueError as e:
            problems.append(f"{name}: {e} — фигурную скобку как символ пишите удвоенной: {{{{ и }}}}")
            continue
        unknown = fields - allowed
        if unknown:
            hint = ", ".join("{%s}" % f for f in sorted(allowed)) or "подстановок нет"
            problems.append(f"{name}: неизвестная подстановка {', '.join('{%s}' % f for f in sorted(unknown))}"
                            f" (доступно: {hint})")
            continue
        try:
            value.format(**{f: "X" for f in allowed})
        except (ValueError, KeyError, IndexError) as e:
            problems.append(f"{name}: шаблон не форматируется — {e}")
    for feature in FEATURES:
        if not texts.FEATURE_HINTS.get(feature):
            problems.append(f"FEATURE_HINTS: нет подсказки для «{feature}»")
    return problems


def _public_port_problem(public_url: str, host_port: str, listen_port: int | None = None) -> str | None:
    """Сверка BOT_PUBLIC_URL с BOT_HOST_PORT — портом, на котором docker-compose
    публикует контейнер, а без Docker (BOT_HOST_PORT пуст) — с BUTTON_PORT, который бот
    слушает сам. Бот сам принимает только обычный HTTP:
    - http://…:порт — порт должен совпадать с BOT_HOST_PORT, иначе Mattermost стучится
      туда, где никого нет («Action integration error», в логе бота пусто);
    - https:// прямо на порт бота — Mattermost заговорит с ним по TLS, и каждое
      нажатие даст «Action integration error» (в логе бота "UNKNOWN / HTTP/1.0" 400).
      https:// на другой порт — значит, перед ботом стоит TLS-прокси (nginx): ок.
    Без явного порта в http-адресе (бот за прокси на 80) не сверяем."""
    try:
        parsed = urlparse(public_url)
        url_port = parsed.port
    except ValueError:
        return f"BOT_PUBLIC_URL: неверный порт в адресе {public_url}"
    if not host_port:
        if listen_port is not None and parsed.scheme == "http" and url_port is not None and url_port != listen_port:
            return (f"BOT_PUBLIC_URL ведёт на порт {url_port}, а бот слушает BUTTON_PORT={listen_port}: Mattermost "
                    "будет стучаться не туда («Action integration error»). Сделайте порты одинаковыми в .env")
        return None
    if not host_port.isdigit():
        return f"BOT_HOST_PORT={host_port!r} — нужен номер порта"
    if parsed.scheme == "https":
        if (url_port or 443) == int(host_port):
            return (f"BOT_PUBLIC_URL начинается с https://, но ведёт прямо на порт бота ({host_port}), а бот "
                    "принимает только обычный HTTP: каждое нажатие даст «Action integration error» (в логе бота — "
                    f"\"UNKNOWN / HTTP/1.0\" 400). Пишите http://…:{host_port} (или поставьте перед ботом nginx с HTTPS)")
        return None
    if url_port is not None and url_port != int(host_port):
        return (f"BOT_PUBLIC_URL ведёт на порт {url_port}, а контейнер опубликован на BOT_HOST_PORT={host_port}: "
                "Mattermost будет стучаться не туда («Action integration error»). Сделайте порты одинаковыми в .env")
    return None


def _dir_writable(path: str) -> str | None:
    """None, если в каталог можно писать (создаёт его при необходимости), иначе текст ошибки."""
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        return str(e)
    if not os.access(path, os.W_OK):
        return "нет прав на запись"
    return None


def _check_range(c, name: str, value: int, lo: int, hi: int | None = None):
    if value < lo or (hi is not None and value > hi):
        bounds = f"{lo}..{hi}" if hi is not None else f"≥ {lo}"
        c.append((_CRIT, f"{name}={value} вне допустимого диапазона ({bounds})"))


def _collect() -> list[tuple[str, str]]:
    c: list[tuple[str, str]] = []

    # --- Опечатки в числах и флагах ---
    for problem in CONFIG_PROBLEMS:
        c.append((_CRIT, problem))

    # --- Mattermost ---
    c.append((_OK, f"Mattermost URL: {URL}"))
    c.append((_OK, "BOT_TOKEN: задан"))  # наличие уже проверено в config при импорте
    c.append((_OK, f"BOT_USERNAME: {BOT_USERNAME}"))
    c.append((_OK if MM_SCHEME in ("http", "https") else _CRIT,
              f"MM_SCHEME: {MM_SCHEME or 'НЕ ЗАДАН'} (ожидается http/https)"))
    c.append((_OK if 1 <= MM_PORT <= 65535 else _CRIT, f"MM_PORT: {MM_PORT}"))
    _check_range(c, "MM_REQUEST_TIMEOUT_SEC", MM_REQUEST_TIMEOUT_SEC, 5, 300)
    if LOG_TRACEBACKS:
        c.append((_WARN, "LOG_TRACEBACKS=true — в логах будут полные трейсбеки (для отладки)"))

    # --- Кнопки ---
    if not BOT_PUBLIC_URL:
        c.append((_CRIT, "BOT_PUBLIC_URL не задан — интерактивные кнопки работать НЕ будут"))
    elif not BOT_PUBLIC_URL.startswith(("http://", "https://")):
        c.append((_CRIT, f"BOT_PUBLIC_URL без схемы (нужно http://…): {BOT_PUBLIC_URL}"))
    else:
        c.append((_OK, f"BOT_PUBLIC_URL: {BOT_PUBLIC_URL} (нажатия кнопок → {BOT_PUBLIC_URL}/button)"))
        problem = _public_port_problem(BOT_PUBLIC_URL, BOT_HOST_PORT, BUTTON_PORT)
        if problem:
            c.append((_CRIT, problem))
    if not BUTTON_SECRET:
        c.append((_CRIT, "BUTTON_SECRET пуст — без него кнопки можно подделать (задайте длинную "
                         "случайную строку)"))
    elif len(BUTTON_SECRET) < _MIN_SECRET_LEN:
        # Короткий секрет подбирается перебором через порт бота — тогда подделываются кнопки.
        c.append((_CRIT, f"BUTTON_SECRET короче {_MIN_SECRET_LEN} символов — подбирается перебором "
                         "(сгенерируйте: openssl rand -hex 32)"))
    else:
        c.append((_OK, "BUTTON_SECRET: задан"))
    _check_range(c, "BUTTON_PORT", BUTTON_PORT, 1, 65535)

    # --- Хранилище ---
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    err = _dir_writable(db_dir)
    c.append((_CRIT, f"Каталог БД {db_dir}: {err}") if err else (_OK, f"БД: {DB_PATH}"))
    _check_range(c, "MAX_FILE_MB", MAX_FILE_MB, 1, 500)

    # --- Время ---
    if DISPLAY_TZ_ERROR:
        c.append((_CRIT, f"DISPLAY_TZ: {DISPLAY_TZ_ERROR}"))
    else:
        c.append((_OK, f"Часовой пояс пользователей: {DISPLAY_TZ_NAME} (в БД — UTC)"))

    # --- Планировщик и ожидание ввода ---
    _check_range(c, "SCHEDULER_TICK_SEC", SCHEDULER_TICK_SEC, 1, 60)
    _check_range(c, "INPUT_TIMEOUT_MIN", INPUT_TIMEOUT_MIN, 1)

    # --- Необязательные возможности ---
    for feature, enabled in FEATURES.items():
        if enabled:
            c.append((_OK, f"Возможность «{feature}»: настроена"))
        else:
            c.append((_WARN, f"Возможность «{feature}» выключена: {texts.FEATURE_HINTS[feature]}"))

    # --- Команды ---
    c.append((_OK, f"Демо-команд: {len(registry.DEMOS)}"))

    # --- Тексты ---
    problems = _text_problems()
    for p in problems:
        c.append((_CRIT, f"texts.py — {p}"))
    if not problems:
        c.append((_OK, "Тексты (texts.py): подстановки в порядке"))

    return c


def log_report() -> int:
    """Печатает отчёт; возвращает число критичных проблем (✗)."""
    checks = _collect()
    log.info("══════════════ Проверка конфигурации (бот-шаблон) ══════════════")
    for sym, msg in checks:
        line = "  %s %s" % (sym, msg)
        if sym == _CRIT:
            log.error(line)
        elif sym == _WARN:
            log.warning(line)
        else:
            log.info(line)
    n_crit = sum(1 for s, _ in checks if s == _CRIT)
    n_warn = sum(1 for s, _ in checks if s == _WARN)
    if n_crit:
        log.error("Итог: %d критично (✗), %d предупреждений (⚠).", n_crit, n_warn)
    elif n_warn:
        log.warning("Итог: %d предупреждений (⚠). Критичных проблем нет.", n_warn)
    else:
        log.info("Итог: конфигурация в порядке ✓")
    log.info("════════════════════════════════════════════════════════════════")
    return n_crit
