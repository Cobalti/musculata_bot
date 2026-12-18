"""Локальный запуск Musculata с отдельным тестовым ботом."""

import os
from pathlib import Path
import re
import runpy

from dotenv import dotenv_values
from telebot import TeleBot


ROOT = Path(__file__).resolve().parent
PRODUCTION_BOT_USERNAME = "musculataclub_bot"


def main() -> None:
    env_file = ROOT / ".env.local"
    if not env_file.is_file():
        raise SystemExit("Скопируй .env.local.example в .env.local и заполни данные тестового бота.")

    settings = dotenv_values(env_file, interpolate=False, encoding="utf-8-sig")
    token = settings.get("TEST_BOT_TOKEN") or ""
    username = (settings.get("TEST_BOT_USERNAME") or "").lstrip("@").lower()
    admin_id = settings.get("TEST_ADMIN_CHAT_ID") or ""
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise SystemExit("Укажи TEST_BOT_TOKEN в .env.local.")
    if not re.fullmatch(r"[a-z0-9_]+bot", username):
        raise SystemExit("Укажи TEST_BOT_USERNAME в .env.local.")
    if username == PRODUCTION_BOT_USERNAME:
        raise SystemExit("Для локального запуска нужен отдельный тестовый бот.")
    if admin_id and not re.fullmatch(r"[1-9][0-9]*", admin_id):
        raise SystemExit("TEST_ADMIN_CHAT_ID должен быть числовым ID личного чата.")

    # До проверки выполняем только чтение данных о боте.
    bot = TeleBot(token, threaded=False)
    try:
        actual_username = (bot.get_me().username or "").lower()
    except Exception:
        raise SystemExit("Не удалось проверить токен через Telegram. Проверь токен и подключение.") from None
    if actual_username == PRODUCTION_BOT_USERNAME or actual_username != username:
        raise SystemExit("Токен не принадлежит указанному тестовому боту. Запуск остановлен.")

    try:
        has_webhook = bool(bot.get_webhook_info().url)
    except Exception:
        raise SystemExit("Не удалось проверить настройки вебхука тестового бота.") from None
    if has_webhook:
        raise SystemExit("У тестового бота настроен вебхук. Запуск остановлен, настройки Telegram не изменены.")

    data_dir = ROOT / ".local-data"
    if data_dir.resolve() != data_dir:
        raise SystemExit("Папка .local-data должна находиться внутри проекта.")
    data_dir.mkdir(exist_ok=True)
    os.environ.update({
        "MUSCULATA_LOCAL": "1",
        "MUSCULATA_DATA_DIR": str(data_dir),
        "MUSCULATA_LOCAL_BOT_USERNAME": actual_username,
        "BOT_TOKEN": token,
        "ADMIN_CHAT_ID": admin_id,
        "X_BOT_TOKEN": "",
        "X_WP_SECRET": "",
        "YOOKASSA_PROVIDER_TOKEN": "",
        "YOOKASSA_TEST_PROVIDER_TOKEN": "",
        "YOOKASSA_TEST_USER_ID": "",
        "ORDER_CHANNEL_ID": "",
        "ORDER_CHAT_ID": "",
        "PUBLIC_WEBHOOK_URL": "",
        "TELEGRAM_WEBHOOK_SECRET": "",
        "SITE_ORDER_ENDPOINT": "https://shop.invalid/orders",
        "SITE_OATH_EVENTS_ENDPOINT": "https://shop.invalid/oath-events",
    })
    runpy.run_module("main", run_name="__main__")


if __name__ == "__main__":
    main()
