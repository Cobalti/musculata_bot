"""Счета Telegram Payments за членство и смену тарифа через ЮKassa."""

import logging
import os
from uuid import uuid4

from telebot.types import LabeledPrice

import subscription_tiers
import subscriptions_db

logger = logging.getLogger("payments")

YOOKASSA_PROVIDER_TOKEN = os.environ.get("YOOKASSA_PROVIDER_TOKEN", "")

# Суммы в Telegram Payments передаются в копейках.
CURRENCY = "RUB"


def is_configured() -> bool:
    """Проверяет наличие токена платёжного провайдера."""
    return bool(YOOKASSA_PROVIDER_TOKEN)


def _save_invoice(telegram_id: int, tier_id: int, amount: int, *, is_upgrade: bool) -> str:
    payload = uuid4().hex
    subscriptions_db.save_telegram_invoice(payload, telegram_id, tier_id, amount, CURRENCY, is_upgrade)
    return payload


def validate_invoice(payment, telegram_id: int) -> dict | None:
    invoice = subscriptions_db.get_telegram_invoice(payment.invoice_payload)
    if (
        invoice is None
        or invoice["telegram_id"] != telegram_id
        or invoice["amount"] != payment.total_amount
        or invoice["currency"] != payment.currency
        or not subscription_tiers.get_tier(invoice["tier_id"])
    ):
        return None
    return invoice


def send_tier_switch_invoice(bot, chat_id: int, telegram_id: int, new_tier: dict, prorated_price: int) -> bool:
    """Выставляет счёт на доплату за смену тарифа."""
    if not is_configured():
        logger.warning("Смена тарифа недоступна: YOOKASSA_PROVIDER_TOKEN не задан")
        return False

    amount_kopecks = prorated_price * 100

    try:
        payload = _save_invoice(telegram_id, new_tier["id"], amount_kopecks, is_upgrade=True)
        bot.send_invoice(
            chat_id,
            title=f"Смена тарифа: {new_tier['name']}",
            description=f"Доплата за переход на уровень «{new_tier['name']}» "
                        f"до конца текущего срока членства.",
            invoice_payload=payload,
            provider_token=YOOKASSA_PROVIDER_TOKEN,
            currency=CURRENCY,
            prices=[LabeledPrice(label=f"Доплата до «{new_tier['name']}»", amount=amount_kopecks)],
            start_parameter=f"tierswitch-{new_tier['id']}",
        )
        logger.info("Счёт на смену тарифа отправлен: telegram_id=%s new_tier_id=%s доплата=%s ₽",
                     telegram_id, new_tier["id"], prorated_price)
        return True
    except Exception as e:
        logger.error("Не удалось отправить счёт на смену тарифа telegram_id=%s: %s", telegram_id, e)
        return False


def send_membership_invoice(bot, chat_id: int, telegram_id: int, tier: dict, discount_percent: int = 0) -> bool:
    """Выставляет счёт на годовое членство с учётом скидки приглашённого."""
    if not is_configured():
        logger.warning("Оплата членства недоступна: YOOKASSA_PROVIDER_TOKEN не задан")
        return False

    price = subscription_tiers.membership_price(tier, discount_percent)

    # Telegram ожидает сумму в копейках.
    amount_kopecks = price * 100

    try:
        payload = _save_invoice(telegram_id, tier["id"], amount_kopecks, is_upgrade=False)
        bot.send_invoice(
            chat_id,
            title=f"Членство в Сообществе: {tier['name']}",
            description=f"Годовое членство, уровень «{tier['name']}». "
                        f"{tier['tagline']}.",
            invoice_payload=payload,
            provider_token=YOOKASSA_PROVIDER_TOKEN,
            currency=CURRENCY,
            prices=[LabeledPrice(label=f"Членство «{tier['name']}» на год", amount=amount_kopecks)],
            start_parameter=f"membership-{tier['id']}",
        )
        logger.info("Счёт на членство отправлен: telegram_id=%s tier_id=%s сумма=%s ₽",
                     telegram_id, tier["id"], price)
        return True
    except Exception as e:
        logger.error("Не удалось отправить счёт на членство telegram_id=%s: %s", telegram_id, e)
        return False
