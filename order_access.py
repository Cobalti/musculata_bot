"""
Выдаёт и отзывает доступ в закрытые канал и чат Сообщества.

В обоих чатах боту нужны права приглашать и блокировать участников.
Доступ сверяется со сроком членства и датами заморозки.
"""

import logging

from config import ORDER_CHANNEL_ID, ORDER_CHAT_ID
import subscriptions_db

logger = logging.getLogger("order_access")


def _configured() -> bool:
    return bool(ORDER_CHANNEL_ID and ORDER_CHAT_ID)


def grant_access(bot, telegram_id: int) -> bool:
    """Отправляет ссылки на канал и чат с member_limit=1 и отмечает выдачу доступа."""
    if not _configured():
        logger.warning("Доступ не выдан: не заданы ORDER_CHANNEL_ID/ORDER_CHAT_ID")
        return False

    if not subscriptions_db.has_active_subscription(telegram_id):
        return False

    try:
        channel_link = bot.create_chat_invite_link(ORDER_CHANNEL_ID, member_limit=1).invite_link
        chat_link = bot.create_chat_invite_link(ORDER_CHAT_ID, member_limit=1).invite_link
    except Exception as e:
        logger.error("Не удалось создать пригласительные ссылки для telegram_id=%s: %s", telegram_id, e)
        return False

    try:
        bot.send_message(
            telegram_id,
            "🛡 <b>Доступ в сообщество открыт!</b>\n\n"
            f"Канал: {channel_link}\n"
            f"Общий чат: {chat_link}\n\n"
            "Каждая ссылка действует один раз. Воспользуйся ими сам.",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.error("Не удалось отправить ссылки на канал/чат telegram_id=%s: %s", telegram_id, e)
        return False

    subscriptions_db.set_access_granted(telegram_id, True)
    logger.info("Доступ в канал/чат Сообщества выдан: telegram_id=%s", telegram_id)
    return True


def revoke_access(bot, telegram_id: int) -> bool:
    """Исключает участника из канала и чата без постоянного бана."""
    if not _configured():
        return False

    success = True
    for chat_id in (ORDER_CHANNEL_ID, ORDER_CHAT_ID):
        try:
            if not bot.unban_chat_member(chat_id, telegram_id, only_if_banned=False):
                success = False
        except Exception:
            success = False
            logger.warning("Не удалось отозвать доступ в chat_id=%s", chat_id)
    if not success:
        return False

    subscriptions_db.set_access_granted(telegram_id, False)
    logger.info("Доступ в канал/чат Сообщества отозван: telegram_id=%s", telegram_id)
    return True


def reconcile_access(bot) -> None:
    """Приводит доступ в Telegram в соответствие со статусом подписки."""
    if not _configured():
        return

    mismatches = subscriptions_db.get_access_mismatches()
    if not mismatches:
        return

    logger.info("Сверка доступа в Сообщество: %s расхождений", len(mismatches))
    for item in mismatches:
        telegram_id = item["telegram_id"]
        try:
            if item["should_have_access"]:
                grant_access(bot, telegram_id)
            else:
                revoke_access(bot, telegram_id)
        except Exception:
            logger.exception("Ошибка при сверке доступа для telegram_id=%s", telegram_id)
