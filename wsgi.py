"""Точка входа Gunicorn для вебхуков Telegram и сайта."""

import hmac
from contextlib import closing
import logging
from uuid import uuid4

from flask import request, jsonify
from telebot import types as telebot_types

import main as bot_main
import payment_test
import subscriptions_db
import webhooks
from config import TELEGRAM_WEBHOOK_SECRET

logger = logging.getLogger("wsgi")

webhooks.set_bot_instance(bot_main.bot)

app = webhooks.app


@app.route("/telegram-webhook", methods=["POST"])
def telegram_webhook():
    """Проверяет секрет и обрабатывает обновление Telegram один раз после успешной доставки."""
    if not TELEGRAM_WEBHOOK_SECRET:
        logger.error("telegram-webhook: секрет не настроен")
        return jsonify({"error": "webhook unavailable"}), 503

    incoming_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(incoming_secret.encode(), TELEGRAM_WEBHOOK_SECRET.encode()):
        logger.warning("telegram-webhook: неверный секрет в заголовке")
        return jsonify({"error": "invalid secret"}), 401

    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "invalid update"}), 400
    update_id = data.get("update_id")
    if type(update_id) is not int or not 0 <= update_id < 2**63:
        return jsonify({"error": "invalid update ID"}), 400
    try:
        update = telebot_types.Update.de_json(data)
    except (AttributeError, KeyError, TypeError, ValueError):
        return jsonify({"error": "invalid update"}), 400

    query = update.pre_checkout_query
    if query and query.invoice_payload.startswith(payment_test.PREFIX):
        try:
            ok = False
            if payment_test.enabled() and query.from_user.id == payment_test.USER_ID:
                with closing(payment_test.connect()) as db:
                    ok = payment_test.valid(db, query, query.from_user.id)
        except Exception:
            logger.exception("Test checkout validation failed")
            ok = False

        response = {
            "method": "answerPreCheckoutQuery",
            "pre_checkout_query_id": query.id,
            "ok": ok,
        }
        if not ok:
            response["error_message"] = "Недействительный тестовый счёт"

        logger.info("Test checkout: approved=%s", ok)
        return jsonify(response), 200

    owner = uuid4().hex
    try:
        claimed = subscriptions_db.claim_telegram_update(update_id, owner)
        if claimed == "processed":
            return jsonify({"status": "ok"}), 200
        if claimed == "busy":
            return jsonify({"error": "update in progress"}), 503

        try:
            bot_main.bot.process_new_updates([update])
        except Exception:
            subscriptions_db.finish_telegram_update(update_id, owner, processed=False)
            raise

        if not subscriptions_db.finish_telegram_update(update_id, owner, processed=True):
            return jsonify({"error": "update lease expired"}), 503
    except Exception:
        logger.exception("Ошибка обработки апдейта Telegram: update_id=%s", update_id)
        return jsonify({"error": "update processing failed"}), 500

    return jsonify({"status": "ok"}), 200
