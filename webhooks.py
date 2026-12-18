"""Вебхуки магазина и HTTP-проверка доступности."""

from flask import Flask, request, jsonify
from decimal import Decimal, InvalidOperation
import logging
import os
import hmac

import orders_db
import subscriptions_db
import order_access
from referral_rewards import apply_referral_reward
import emoji_ids

logger = logging.getLogger("webhooks")

app = Flask(__name__)

X_WP_SECRET = os.environ.get("X_WP_SECRET", "")

bot = None


def set_bot_instance(bot_instance):
    global bot
    bot = bot_instance


def _check_secret(req) -> bool:
    if not X_WP_SECRET:
        logger.warning("Вебхук отклонён: не задан X_WP_SECRET")
        return False
    incoming = req.headers.get("X-WP-Secret", "")
    return hmac.compare_digest(incoming.encode(), X_WP_SECRET.encode())


def _notify(telegram_id: int, text: str, parse_mode: str | None = None):
    """Отправляет сообщение пользователю, если бот подключён; иначе логирует."""
    if bot is None:
        logger.info("[DRY-RUN] Сообщение для %s: %s", telegram_id, text)
        return
    try:
        bot.send_message(telegram_id, text, parse_mode=parse_mode)
    except Exception as e:
        logger.error("Не удалось отправить сообщение telegram_id=%s: %s", telegram_id, e)


@app.route("/webhook/missing-items", methods=["POST"])
def missing_items():
    if not _check_secret(request):
        return jsonify({"error": "invalid secret"}), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("missing_items"), list) or not data["missing_items"]:
        return jsonify({"error": "bad payload"}), 400
    try:
        telegram_id = _positive_id(data.get("telegram_id"))
        order_id = _positive_id(data["order_id"]) if "order_id" in data else None
        missing = [_positive_id(item) for item in data["missing_items"]]
    except ValueError:
        return jsonify({"error": "bad payload"}), 400

    result = orders_db.mark_order_missing_items(order_id, telegram_id, missing)
    if result == "unknown":
        return jsonify({"error": "unknown order or items"}), 404
    if result == "ambiguous":
        return jsonify({"error": "order_id required"}), 409
    if result == "duplicate":
        return jsonify({"status": "ok"}), 200

    ids_str = ", ".join(str(i) for i in missing)
    text = (
        f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji> '
        f"К сожалению, некоторых товаров (ID {ids_str}) сейчас нет в наличии.\n"
        f"Мы сформировали счёт на доступные позиции."
    )

    _notify(telegram_id, text, parse_mode="HTML")

    logger.info("missing-items обработан: telegram_id=%s items=%s", telegram_id, missing)
    return jsonify({"status": "ok"}), 200


@app.route("/webhook/payment-success", methods=["POST"])
def payment_success():
    """Фиксирует оплату обычного заказа или подписки по данным сайта."""
    if not _check_secret(request):
        return jsonify({"error": "invalid secret"}), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "bad payload"}), 400

    payment_type = data.get("type", "order")
    try:
        telegram_id = _positive_id(data.get("telegram_id"))
        order_id = _positive_id(data.get("order_id"))
        tier_id = _positive_id(data["tier_id"]) if data.get("tier_id") is not None else None
        total = Decimal(str(data.get("total")))
        if (
            not total.is_finite()
            or not 0 < total <= Decimal("92233720368547758.07")
            or total != total.quantize(Decimal("0.01"))
            or data.get("currency", "RUB") != "RUB"
            or payment_type not in ("order", "subscription")
        ):
            raise ValueError
    except (ValueError, InvalidOperation):
        return jsonify({"error": "bad payload"}), 400

    amount_kopeks = int(total * 100)
    total = format(total.quantize(Decimal("0.01")), "f").rstrip("0").rstrip(".")

    if payment_type == "subscription":
        # Сайт уже знает о своей оплате. Обновляем локальную подписку.
        # Если сайт не передал tier_id, берём выбранный тариф из pending_subscriptions.
        result = subscriptions_db.apply_site_subscription_payment(order_id, telegram_id, tier_id, amount_kopeks)
        if result == "duplicate":
            return jsonify({"status": "ok"}), 200
        if result == "conflict":
            return jsonify({"error": "subscription payment mismatch"}), 409
        if result == "wrong_amount":
            return jsonify({"error": "invalid subscription amount"}), 400
        if result == "invalid":
            return jsonify({"error": "invalid subscription tier"}), 400

        sub = subscriptions_db.get_subscription(telegram_id)
        tier_name = sub.get("tier_name") if sub else "Сообщество"
        _notify(
            telegram_id,
            f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji> '
            f"<b>Добро пожаловать в сообщество!</b>\n\n"
            f"Уровень «{tier_name}» активирован, оплата {total} ₽ получена.\n"
            f"Подробности о ранге и его привилегиях в разделе «Сообщество».",
            parse_mode="HTML",
        )

        # Вознаграждение начисляется после первой оплаты членства.
        apply_referral_reward(telegram_id, _notify)

        # Выдаём доступ сразу. Фоновая сверка служит запасным путём.
        order_access.grant_access(bot, telegram_id)

        logger.info("payment-success (членство): telegram_id=%s order_id=%s tier=%s",
                     telegram_id, order_id, tier_name)
        return jsonify({"status": "ok"}), 200

    result = orders_db.mark_order_paid(site_order_id=order_id, telegram_id=telegram_id, total=total)
    if result == "duplicate":
        return jsonify({"status": "ok"}), 200
    if result == "conflict":
        return jsonify({"error": "order amount mismatch"}), 409
    if result == "unknown":
        logger.warning(
            "payment-success: заказ order_id=%s telegram_id=%s не найден в orders_db",
            order_id, telegram_id,
        )
        return jsonify({"error": "unknown order"}), 404

    text = (
        f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji> '
        f"Оплата заказа #{order_id} на сумму {total} ₽ успешно получена! Спасибо за покупку."
    )
    _notify(telegram_id, text, parse_mode="HTML")

    logger.info("payment-success обработан: telegram_id=%s order_id=%s total=%s", telegram_id, order_id, total)
    return jsonify({"status": "ok"}), 200


def _positive_id(value) -> int:
    value = str(value)
    if not (1 <= len(value) <= 19 and value.isascii() and value.isdecimal()):
        raise ValueError
    number = int(value)
    if not 0 < number <= 2**63 - 1:
        raise ValueError
    return number


@app.route("/health", methods=["GET"])
def health():
    """Отвечает на HTTP-проверку доступности веб-сервера."""
    return jsonify({"status": "ok"}), 200
