"""
Фоновый процесс на сервере: регистрация вебхука, сверка доступа и отправка событий присяги.

Входящие запросы принимает Gunicorn через wsgi.py.
Прямой запуск main.py предназначен для разработки в режиме polling.
"""

import logging
import re
import threading
import time

import main as bot_main
import catalog_sync
import order_access
import oath_sync
import subscriptions_db
from config import PUBLIC_WEBHOOK_URL, TELEGRAM_WEBHOOK_SECRET

logger = logging.getLogger("run")


def register_telegram_webhook():
    """Регистрирует вебхук Telegram при запуске фонового процесса."""
    if not PUBLIC_WEBHOOK_URL:
        logger.warning(
            "В .env не задан PUBLIC_WEBHOOK_URL. Вебхук Telegram не зарегистрирован, "
            "бот не получит сообщения. Укажи публичный адрес HTTPS и перезапусти."
        )
        return

    # Для secret_token нужен набор символов, совместимый с openssl rand -hex.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", TELEGRAM_WEBHOOK_SECRET):
        logger.error(
            "TELEGRAM_WEBHOOK_SECRET должен содержать от 1 до 256 символов A-Z/a-z/0-9/_/-. "
            "Вебхук не зарегистрирован. Сгенерируй секрет командой "
            "'openssl rand -hex 32' (не -base64) и впиши заново в .env."
        )
        return

    webhook_url = f"{PUBLIC_WEBHOOK_URL}/telegram-webhook"
    try:
        registered = bot_main.bot.set_webhook(
            url=webhook_url,
            secret_token=TELEGRAM_WEBHOOK_SECRET,
            max_connections=1,
            drop_pending_updates=False,
        )
        if registered:
            logger.info("Webhook Telegram зарегистрирован: %s", webhook_url)
        else:
            logger.error("Telegram не подтвердил регистрацию вебхука")
    except Exception:
        logger.exception("Не удалось зарегистрировать webhook Telegram")


def start_order_access_reconciliation(interval_seconds: int = 900):
    """Периодически сверяет доступ к каналу и чату со статусом подписки."""
    def _loop():
        while True:
            time.sleep(interval_seconds)
            try:
                order_access.reconcile_access(bot_main.bot)
            except Exception:
                logger.exception("Ошибка в фоновой сверке доступа Сообщества")

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    logger.info("Фоновая сверка доступа Сообщества запущена (каждые %s сек.)", interval_seconds)


def start_oath_events_retry(interval_seconds: int = 30):
    """Периодически отправляет накопившиеся события присяги."""
    def _loop():
        while True:
            time.sleep(interval_seconds)
            try:
                oath_sync.process_due_events()
            except Exception:
                logger.exception("Ошибка при обработке очереди событий синхронизации присяги")

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    logger.info("Фоновая отправка событий синхронизации присяги запущена (каждые %s сек.)", interval_seconds)


def start_unfreeze_detection(interval_seconds: int = 300):
    """Снимает истёкшие отметки заморозки и сообщает сайту."""
    def _loop():
        while True:
            time.sleep(interval_seconds)
            try:
                expired = subscriptions_db.get_expired_freezes()
                for sub in expired:
                    telegram_id = sub["telegram_id"]
                    oath_sync.send_freeze_update(
                        telegram_id=telegram_id,
                        tier_id=sub["tier_id"],
                        subscription_id=sub["subscription_id"],
                        revision=subscriptions_db.bump_revision(telegram_id),
                        starts_at=sub["started_at"],
                        expires_at=sub["expires_at"],
                        frozen_from=None,
                        frozen_until=None,
                    )
                    subscriptions_db.set_freeze_dates(telegram_id, None, None)
                    logger.info("Заморозка снята (истёк срок): telegram_id=%s", telegram_id)
            except Exception:
                logger.exception("Ошибка при проверке истёкших заморозок")

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    logger.info("Фоновая проверка истёкших заморозок запущена (каждые %s сек.)", interval_seconds)


def main():
    # Диагностика запускается сразу и по расписанию.
    bot_main.run_startup_healthcheck()
    bot_main.health_check.start_periodic_check(bot_main.BOT_TOKEN)

    register_telegram_webhook()
    catalog_sync.start()
    start_order_access_reconciliation()
    start_oath_events_retry()
    start_unfreeze_detection()

    # Фоновые потоки работают, пока жив процесс.
    logger.info("Фоновый процесс запущен и работает (webhook-режим, без polling).")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
