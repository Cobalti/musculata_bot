"""События бота в CSV: ID и имя пользователя, тип события и служебные детали. Текст сообщений в аналитику не попадает."""

import csv
import logging
import os
from datetime import datetime

from config import ANALYTICS_FILE

logger = logging.getLogger("analytics")
_HEADER = ["timestamp", "user_id", "username", "event", "details"]

if os.name == "nt":
    import msvcrt

    def _lock_file(stream):
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
else:
    import fcntl

    def _lock_file(stream):
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)


def log_event(user_id: int, username: str, event: str, details: str = ""):
    try:
        with open(ANALYTICS_FILE, "a", newline="", encoding="utf-8") as stream:
            _lock_file(stream)
            writer = csv.writer(stream)
            if os.fstat(stream.fileno()).st_size == 0:
                writer.writerow(_HEADER)
            writer.writerow([
                datetime.now().isoformat(timespec="seconds"), user_id, username or "", event, details,
            ])
    except Exception:
        # Аналитика не должна ронять бота, даже если диск переполнен
        # или файл временно занят другим процессом.
        logger.exception("Не удалось записать событие аналитики")
