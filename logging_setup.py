"""Настраивает вывод в консоль и ротацию logs/bot.log. Импортируется до запуска бота."""

import logging
import os
from logging.handlers import RotatingFileHandler

from config import LOG_FILE, LOG_MAX_BYTES, LOG_BACKUP_COUNT, LOG_DIR
from redaction import redact_secrets



class _RedactingFormatter(logging.Formatter):
    def format(self, record):
        return redact_secrets(super().format(record))


_formatter = _RedactingFormatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

_console_handler = logging.StreamHandler()
_console_handler.setFormatter(_formatter)

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
if os.environ.get("MUSCULATA_JOURNAL_ONLY") != "1":
    os.makedirs(LOG_DIR, exist_ok=True)
    _file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8"
    )
    _file_handler.setFormatter(_formatter)
    root_logger.addHandler(_file_handler)
root_logger.addHandler(_console_handler)

# Скрываем штатные сообщения polling при завершении.
logging.getLogger("TeleBot").setLevel(logging.CRITICAL)
