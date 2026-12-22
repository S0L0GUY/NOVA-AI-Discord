"""Sets up logging: a short console view, a full log file and an errors-only log file.

Every module gets its logger with ``logging.getLogger(__name__)``; this file
decides where the lines go.

- Console: the level from config.yaml (``log_level``), e.g. "14:02:11 INFO  NOVA sent a message".
- logs/nova_bot.log: the same level, with dates and module names. Rotates at
  10 MB and keeps 5 old files.
- logs/nova_bot_errors.log: warnings and errors only, with full tracebacks.
  Rotates at 5 MB and keeps 3 old files.
"""

import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler
from typing import Any

from constants import ERROR_LOG_PATH, LOG_FOLDER, MAIN_LOG_PATH

FILE_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
CONSOLE_FORMAT = "%(asctime)s %(levelname)-7s %(message)s"
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

# Libraries that are too chatty below WARNING.
_NOISY = ("discord", "websockets", "httpx", "httpcore", "aiohttp", "asyncio", "PIL", "google_genai")

log = logging.getLogger(__name__)

# The console and main-log handlers, whose level follows config.yaml.
_LEVELLED: list[logging.Handler] = []


# Harmless warnings that would only clutter the logs:
# - LM Studio's "for already closed channel": the rest of a reply NOVA stopped
#   waiting for, one line per word, arriving just before the connection closes.
# - discord.py's "voice will NOT be supported": NOVA doesn't use voice.
HIDDEN_PHRASES = ("for already closed channel", "voice will NOT be supported")


class HideNoise(logging.Filter):
    """Hide the harmless warnings in HIDDEN_PHRASES."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Decide whether to keep a log line.

        Args:
            record (logging.LogRecord): The log line.

        Returns:
            bool: False for lines containing one of HIDDEN_PHRASES, True otherwise.
        """
        message = record.getMessage()
        return not any(phrase in message for phrase in HIDDEN_PHRASES)


def level_number(level: str) -> int:
    """Turn a level name from config.yaml into a logging level.

    Args:
        level (str): "DEBUG", "INFO", "WARNING", "ERROR" or "CRITICAL" (any case).

    Returns:
        int: The logging level; INFO if the name isn't one of those.
    """
    name = str(level).strip().upper()
    return getattr(logging, name) if name in LEVELS else logging.INFO


def setup_logging(level: str = "INFO") -> None:
    """Send log lines to the console and the log files. Call once at startup.

    Args:
        level (str): The lowest level to show in the console and the main log
            ("DEBUG" shows everything). The errors log always gets WARNING and up.
    """
    LOG_FOLDER.mkdir(parents=True, exist_ok=True)
    chosen = level_number(level)
    noise = HideNoise()

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(chosen)
    console.setFormatter(logging.Formatter(CONSOLE_FORMAT, datefmt="%H:%M:%S"))

    main_file = RotatingFileHandler(MAIN_LOG_PATH, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    main_file.setLevel(chosen)
    main_file.setFormatter(logging.Formatter(FILE_FORMAT))

    error_file = RotatingFileHandler(ERROR_LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    error_file.setLevel(logging.WARNING)
    error_file.setFormatter(logging.Formatter(FILE_FORMAT))

    root = logging.getLogger()
    for handler in list(root.handlers):  # Don't add handlers twice.
        root.removeHandler(handler)
    root.setLevel(logging.DEBUG)
    for handler in (console, main_file, error_file):
        handler.addFilter(noise)
        root.addHandler(handler)

    _LEVELLED[:] = [console, main_file]
    _quiet_libraries(chosen)
    sys.excepthook = _log_uncaught
    log.info("Logging started (level %s). Log files are in %s", logging.getLevelName(chosen), LOG_FOLDER)


def set_log_level(level: str) -> None:
    """Change the level of the console and the main log (e.g. after reading config.yaml).

    Args:
        level (str): "DEBUG", "INFO", "WARNING", "ERROR" or "CRITICAL" (any case).
    """
    chosen = level_number(level)
    if all(handler.level == chosen for handler in _LEVELLED):
        return
    for handler in _LEVELLED:
        handler.setLevel(chosen)
    _quiet_libraries(chosen)
    log.info("Log level is now %s", logging.getLevelName(chosen))


def _quiet_libraries(chosen: int) -> None:
    """Keep chatty libraries at INFO or WARNING, even when NOVA logs DEBUG.

    Args:
        chosen (int): The level chosen in config.yaml.
    """
    for name in _NOISY:
        logging.getLogger(name).setLevel(max(chosen, logging.INFO if name == "discord" else logging.WARNING))
    logging.getLogger("lmstudio").setLevel(max(chosen, logging.INFO))


def _log_uncaught(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
    """Log a crash that nothing else caught, with its traceback.

    Args:
        exc_type (type[BaseException]): The exception's type.
        exc (BaseException): The exception.
        tb (Any): Its traceback.
    """
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    logging.getLogger("crash").critical("NOVA crashed", exc_info=(exc_type, exc, tb))


def log_task_errors(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """Log errors from background tasks that nothing waited for.

    Install with ``loop.set_exception_handler(log_task_errors)``.

    Args:
        loop (asyncio.AbstractEventLoop): The event loop (unused).
        context (dict): What went wrong; "exception" holds the error if there is one.
    """
    error = context.get("exception")
    message = context.get("message", "Error in a background task")
    if error is not None:
        logging.getLogger("tasks").error(message, exc_info=error)
    else:
        logging.getLogger("tasks").error(message)
