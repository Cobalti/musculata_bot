"""Уведомления администратору. Ошибки доставки пишутся в журнал."""

import logging
from config import ADMIN_CHAT_ID
from redaction import redact_secrets

logger = logging.getLogger("notifier")


def notify_admin(bot, text: str):
    if not ADMIN_CHAT_ID:
        return
    try:
        # Telegram ограничивает длину сообщения ~4096 символами
        bot.send_message(ADMIN_CHAT_ID, redact_secrets(text)[:4000])
    except Exception:
        logger.exception("Не удалось отправить уведомление администратору")
