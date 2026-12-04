"""Ограничение частоты, проверка согласия и обработка ошибок Telegram-обработчиков."""

import functools
import logging

import consent_db
from notifier import notify_admin
from rate_limit import is_rate_limited

logger = logging.getLogger("handlers")


def _chat_id_of(update):
    """Достаёт chat_id и из Message, и из CallbackQuery."""
    chat = getattr(update, "chat", None)
    if chat:
        return chat.id
    msg = getattr(update, "message", None)
    if msg:
        return msg.chat.id
    return None


def _is_private_chat(update) -> bool:
    """При неизвестном типе чата сохраняет поведение личного диалога."""
    chat = getattr(update, "chat", None)
    if chat is None:
        msg = getattr(update, "message", None)
        chat = getattr(msg, "chat", None) if msg else None
    chat_type = getattr(chat, "type", "private")
    return chat_type == "private"


def _reply(bot, update, text: str):
    """Отправляет текст в тот же чат, откуда пришло сообщение/колбэк."""
    chat_id = _chat_id_of(update)
    if chat_id is not None:
        try:
            bot.send_message(chat_id, text)
        except Exception:
            logger.exception("Не удалось отправить сообщение пользователю")

    # Закрываем индикатор на inline-кнопке.
    if hasattr(update, "id") and hasattr(update, "data"):
        try:
            bot.answer_callback_query(update.id)
        except Exception:
            pass


def _remind_consent(bot, update):
    # Напоминание о согласии отправляем только в личном чате.
    if not _is_private_chat(update):
        return
    _reply(
        bot, update,
        "Чтобы пользоваться ботом, сначала нажми «Принимаю» под "
        "условиями обработки персональных данных выше ⬆️",
    )


def safe_handler(bot, require_consent: bool = True, *, rate_limit: bool = True):
    def decorator(func):
        @functools.wraps(func)
        def wrapper(update, *args, **kwargs):
            user = getattr(update, "from_user", None)
            user_id = user.id if user else None

            if rate_limit and user_id is not None and is_rate_limited(user_id):
                logger.warning("Rate limit сработал для user_id=%s", user_id)
                return

            if require_consent and user_id is not None and not consent_db.has_consent(user_id):
                _remind_consent(bot, update)
                return

            try:
                return func(update, *args, **kwargs)
            except Exception as e:
                logger.exception("Ошибка в обработчике %s", func.__name__)
                notify_admin(
                    bot,
                    f"⚠️ Ошибка в обработчике `{func.__name__}`\n"
                    f"user_id: {user_id}\n"
                    f"{type(e).__name__}: {e}",
                )
                _reply(
                    bot, update,
                    "🛠 Что-то пошло не так. Попробуй ещё раз через минуту. "
                    "Если ошибка повторится, напиши в поддержку.",
                )
                if not bot.threaded:
                    raise

        return wrapper

    return decorator
