"""Удаляет секреты из диагностических строк перед выводом."""

import os
import re
from urllib.parse import quote, quote_plus


_SECRET_NAMES = (
    "BOT_TOKEN", "TEST_BOT_TOKEN", "X_BOT_TOKEN", "X_WP_SECRET",
    "TELEGRAM_WEBHOOK_SECRET", "YOOKASSA_PROVIDER_TOKEN", "YOOKASSA_TEST_PROVIDER_TOKEN",
)
_TELEGRAM_URL_TOKEN = re.compile(r"(/bot)[0-9]+(?::|%3a)[A-Za-z0-9_-]+", re.IGNORECASE)


def redact_secrets(text: str) -> str:
    values = set()
    for name in _SECRET_NAMES:
        if value := os.environ.get(name):
            values.update((value, quote(value, safe=""), quote_plus(value, safe="")))
    if values:
        pattern = "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))
        text = re.sub(pattern, "[REDACTED]", text)
    return _TELEGRAM_URL_TOKEN.sub(r"\1[REDACTED]", text)
