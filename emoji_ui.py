"""Прямые вызовы Telegram Bot API для сообщений и клавиатур с кастомными эмодзи."""

import json
import logging
import os
if os.environ.get("MUSCULATA_TRANSIT") == "1":
    import telegram_transport as requests
else:
    import requests

logger = logging.getLogger("emoji_ui")

BOT_TOKEN = os.environ.get("BOT_TOKEN")
API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"


def send_message_with_emoji(chat_id: int, html_text: str, reply_markup: dict | None = None) -> dict:
    """Отправляет HTML-сообщение с клавиатурой в формате Bot API."""
    payload = {
        "chat_id": chat_id,
        "text": html_text,
        "parse_mode": "HTML",
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup

    response = requests.post(f"{API_BASE}/sendMessage", json=payload, timeout=10)
    data = response.json()
    if not data.get("ok"):
        logger.error("sendMessage с эмодзи не удался: %s", data)
    return data


def edit_message_with_emoji(chat_id: int, message_id: int, html_text: str,
                              reply_markup: dict | None = None) -> dict:
    """Редактирует HTML-сообщение с клавиатурой в формате Bot API."""
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": html_text,
        "parse_mode": "HTML",
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup

    response = requests.post(f"{API_BASE}/editMessageText", json=payload, timeout=10)
    data = response.json()
    if not data.get("ok"):
        # Повторное нажатие может вернуть "message is not modified".
        desc = data.get("description", "")
        if "not modified" not in desc:
            logger.warning("editMessageText не удался: %s", data)
    return data


def send_photo_with_emoji(chat_id: int, photo_file, caption_html: str,
                            reply_markup: dict | None = None) -> dict:
    """Отправляет фото из открытого файла или по Telegram file_id."""
    data_fields = {
        "chat_id": chat_id,
        "caption": caption_html,
        "parse_mode": "HTML",
    }
    if reply_markup:
        data_fields["reply_markup"] = json.dumps(reply_markup)

    if isinstance(photo_file, str):
        # Для file_id достаточно обычного поля.
        data_fields["photo"] = photo_file
        response = requests.post(f"{API_BASE}/sendPhoto", data=data_fields, timeout=10)
    else:
        # Открытый файл отправляем через multipart.
        response = requests.post(
            f"{API_BASE}/sendPhoto",
            data=data_fields,
            files={"photo": photo_file},
            timeout=30,
        )

    result = response.json()
    if not result.get("ok"):
        logger.error("sendPhoto с эмодзи не удался: %s", result)
    return result


def build_emoji_button(text: str, callback_data: str | None = None, url: str | None = None,
                        icon_custom_emoji_id: str | None = None) -> dict:
    """Собирает словарь inline-кнопки для Telegram Bot API."""
    button = {"text": text}
    if callback_data:
        button["callback_data"] = callback_data
    if url:
        button["url"] = url
    if icon_custom_emoji_id:
        button["icon_custom_emoji_id"] = icon_custom_emoji_id
    return button


def build_emoji_keyboard(rows: list[list[dict]]) -> dict:
    """Собирает строки кнопок в inline-клавиатуру."""
    return {"inline_keyboard": rows}
