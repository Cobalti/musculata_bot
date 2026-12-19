"""Создание заказов через API магазина."""

import requests
import logging
import os
import uuid

logger = logging.getLogger("integrations")

# Эндпоинт создания заказа из wp_endpoints_api.pdf.
SITE_ORDER_ENDPOINT = os.environ.get(
    "SITE_ORDER_ENDPOINT",
    "https://mashinabodystore.ru/wp-json/v2/integrations/musculata",
)

X_BOT_TOKEN = os.environ.get("X_BOT_TOKEN", "")

REQUEST_TIMEOUT_SECONDS = 5

# Промокоды обычных заказов из wp_endpoints_api.pdf. REF20 применяется к членству.
ALLOWED_ORDER_PROMOTIONS = {"TELEGRAM10", "PROMO_10", "PROMO_15", "FREE_SHIPPING"}


def create_order(telegram_id: int, items: list[int], promotions: str | None = None,
                 *, request_id: str | None = None) -> dict:
    """Отправляет корзину в магазин. Повтор с тем же request_id использует тот же заказ."""
    if not X_BOT_TOKEN:
        logger.error("Заказ не отправлен: не задан X_BOT_TOKEN")
        return _error_response()

    payload = {
        "telegram_id": telegram_id,
        "items": items,
        "request_id": request_id or f"order-{uuid.uuid4().hex[:20]}",
    }
    if promotions:
        if promotions not in ALLOWED_ORDER_PROMOTIONS:
            logger.warning(
                "Промокод %r отправлен на проверку сайту. Его нет в списке (%s)",
                promotions, ALLOWED_ORDER_PROMOTIONS,
            )
        payload["promotions"] = promotions

    headers = {
        "Content-Type": "application/json",
        "X-Bot-Token": X_BOT_TOKEN,
    }

    try:
        response = requests.post(
            SITE_ORDER_ENDPOINT, json=payload, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        if response.is_redirect is True:
            return _error_response()
        response.raise_for_status()
        data = response.json()
        logger.info(
            "Заказ создан: telegram_id=%s order_id=%s missing_items=%s request_id=%s",
            telegram_id, data.get("order_id"), data.get("missing_items_reported"), payload["request_id"],
        )
        return data
    except requests.exceptions.RequestException as e:
        logger.error("Ошибка при создании заказа для telegram_id=%s: %s", telegram_id, type(e).__name__)
        return _error_response()
    except ValueError as e:
        logger.error("Сайт вернул невалидный JSON для telegram_id=%s: %s", telegram_id, e)
        return _error_response()


def _error_response() -> dict:
    return {
        "status": "error",
        "order_id": None,
        "checkout_url": None,
        "missing_items_reported": False,
    }
