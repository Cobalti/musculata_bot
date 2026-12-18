import os

from dotenv import load_dotenv

LOCAL_MODE = os.environ.get("MUSCULATA_LOCAL") == "1"
if not LOCAL_MODE:
    load_dotenv()

DATA_DIR = os.environ.get("MUSCULATA_DATA_DIR", os.path.dirname(__file__))

BOT_TOKEN = os.environ.get("BOT_TOKEN")

if not BOT_TOKEN:
    raise RuntimeError(
        "Не найден BOT_TOKEN. Создай файл .env рядом с main.py и впиши туда:\n"
        "BOT_TOKEN=твой_токен_от_BotFather"
    )

ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID")

# Ротация сохраняет до LOG_BACKUP_COUNT архивных файлов.
LOG_DIR = os.path.join(DATA_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "bot.log")
LOG_MAX_BYTES = 2 * 1024 * 1024  # 2 МБ на файл
LOG_BACKUP_COUNT = 5             # итого максимум ~12 МБ логов на диске

ANALYTICS_FILE = os.path.join(DATA_DIR, "analytics.csv")

RATE_LIMIT_MAX_ACTIONS = 15      # не больше стольких действий
RATE_LIMIT_WINDOW_SECONDS = 10   # за столько секунд

# Боту нужны права приглашать и блокировать участников. ID чатов числовые.
_channel_id = os.environ.get("ORDER_CHANNEL_ID")
_chat_id = os.environ.get("ORDER_CHAT_ID")
ORDER_CHANNEL_ID = int(_channel_id) if _channel_id else None
ORDER_CHAT_ID = int(_chat_id) if _chat_id else None

PUBLIC_WEBHOOK_URL = os.environ.get("PUBLIC_WEBHOOK_URL", "").rstrip("/")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")

if os.environ.get("MUSCULATA_TRANSIT") == "1":
    import telegram_transport
    telegram_transport.configure()
