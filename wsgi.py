"""Точка входа Gunicorn для вебхуков Telegram и сайта."""

import hmac
import logging
from uuid import uuid4

from flask import request, jsonify
from telebot import types as telebot_types

import main as bot_main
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
