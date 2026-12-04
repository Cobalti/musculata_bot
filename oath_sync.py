"""Синхронизация сроков и уровня присяги с сайтом через /oath-events. Фоновые повторы отправляют то же событие из очереди."""

import logging
import os
import uuid
from datetime import datetime, timezone
from hashlib import sha256

import requests

import oath_events_db
import subscriptions_db

logger = logging.getLogger("oath_sync")

OATH_EVENTS_ENDPOINT = os.environ.get(
    "SITE_OATH_EVENTS_ENDPOINT",
    "https://mashinabodystore.ru/wp-json/v2/integrations/musculata/oath-events",
)
X_BOT_TOKEN = os.environ.get("X_BOT_TOKEN", "")
REQUEST_TIMEOUT_SECONDS = 10

# Наши ID уровней -> код уровня, который ожидает сайт (см. документацию, п.3).
LEVEL_CODE_BY_TIER_ID = {
    20001: "squire",   # Оруженосец
    20002: "knight",   # Рыцарь
    20003: "warlord",  # Военачальник
}


def _new_event_id(prefix: str) -> str:
    """Создаёт ID события с заданным префиксом."""
    return f"evt-{prefix}-{uuid.uuid4().hex[:20]}"


def _level_code(tier_id: int) -> str | None:
    code = LEVEL_CODE_BY_TIER_ID.get(tier_id)
    if not code:
        logger.error("Для tier_id=%s не задан level_code сайта", tier_id)
    return code


def _post_event(event_id: str, telegram_id: int, payload: dict) -> None:
    """Сохраняет событие в очереди и пробует отправить его."""
    oath_events_db.enqueue(event_id, telegram_id, payload)
    _attempt_send(event_id, payload)


def _attempt_send(event_id: str, payload: dict) -> bool:
    """Отправляет событие. После сетевого сбоя или HTTP 5xx очередь повторит попытку. HTTP 4xx требует проверки."""
    if not X_BOT_TOKEN:
        logger.error("Событие %s осталось в очереди: не задан X_BOT_TOKEN", event_id)
        oath_events_db.record_failure(event_id, "X_BOT_TOKEN не настроен")
        return False

    headers = {"Content-Type": "application/json", "X-Bot-Token": X_BOT_TOKEN}

    try:
        response = requests.post(
            OATH_EVENTS_ENDPOINT, json=payload, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except requests.exceptions.RequestException as e:
        logger.warning("Сетевая ошибка при отправке события %s: %s", event_id, e)
        oath_events_db.record_failure(event_id, str(e))
        return False

    if response.status_code >= 500:
        logger.warning("Сайт вернул %s для события %s. Повторим отправку позже", response.status_code, event_id)
        oath_events_db.record_failure(event_id, f"HTTP {response.status_code}")
        return False

    if response.status_code >= 400:
        # Ошибки 4xx требуют проверки данных или секрета.
        logger.error(
            "Сайт отклонил событие %s с HTTP %s. Проверьте данные и секрет.",
            event_id, response.status_code,
        )
        oath_events_db.record_failure(event_id, f"HTTP {response.status_code} (не повторяем)")
        # Помечаем событие как failed без повторной отправки.
        with oath_events_db._connect() as conn:
            conn.execute(
                "UPDATE oath_events SET status = 'failed' WHERE event_id = ? AND status = 'pending'",
                (event_id,),
            )
        return False

    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        logger.error("Сайт вернул невалидный JSON для события %s", event_id)
        oath_events_db.record_failure(event_id, "невалидный JSON в ответе")
        return False

    processing_status = data.get("processing_status")
    if processing_status in ("processed", "duplicate"):
        oath_events_db.mark_sent(event_id)
        logger.info(
            "Событие %s принято сайтом: %s | oath_state=%s pack_discount=%s%% free_shipping=%s",
            event_id, processing_status,
            data.get("oath_state"), data.get("pack_discount_percent"), data.get("free_shipping"),
        )
        return True
    elif processing_status == "ignored":
        oath_events_db.mark_ignored(event_id)
        logger.info("Сайт пропустил событие %s из-за устаревшей revision", event_id)
        return True
    else:
        logger.warning("Событие %s: сайт вернул неожиданный processing_status=%r", event_id, processing_status)
        oath_events_db.record_failure(event_id, f"неожиданный processing_status={processing_status!r}")
        return False


def process_due_events() -> None:
    """Переносит оплаченные подписки в очередь и отправляет события по расписанию."""
    for payment in subscriptions_db.get_payment_oath_events():
        level_code = _level_code(payment["tier_id"])
        if not level_code:
            continue
        payment_id = payment["payment_id"]
        event_id = "evt-payment-" + sha256(payment_id.encode()).hexdigest()[:32]
        event = {
            "schema_version": 1,
            "event_id": event_id,
            "event_type": "subscription.level_changed" if payment["is_upgrade"] else "subscription.activated",
            "occurred_at": payment["occurred_at"],
            "revision": payment["revision"],
            "telegram_id": payment["telegram_id"],
            "subscription_id": payment["subscription_id"],
            "level_code": level_code,
            "status": "active",
            "starts_at": payment["starts_at"],
            "expires_at": payment["expires_at"],
            "payment_id": payment_id,
            "frozen_from": None,
            "frozen_until": None,
        }
        oath_events_db.enqueue(event_id, payment["telegram_id"], event)
        # Повторный перенос после сбоя сохранит ту же запись в очереди.
        subscriptions_db.remove_payment_oath_event(payment_id)

    due = oath_events_db.get_due_events()
    if not due:
        return
    logger.info("Досылаю %s событий синхронизации присяги из очереди", len(due))
    for event in due:
        _attempt_send(event["event_id"], event["payload"])


# ---------- События присяги ----------

def send_renewed(telegram_id: int, tier_id: int, subscription_id: str, revision: int,
                  starts_at: str, expires_at: str, payment_id: str | None = None) -> None:
    """Отправляет новый срок присяги, например после реферальной награды."""
    level_code = _level_code(tier_id)
    if not level_code:
        return
    payload = {
        "schema_version": 1,
        "event_id": _new_event_id("renewed"),
        "event_type": "subscription.renewed",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
        "telegram_id": telegram_id,
        "subscription_id": subscription_id,
        "level_code": level_code,
        "status": "active",
        "starts_at": starts_at,
        "expires_at": expires_at,
        "payment_id": payment_id,
        "frozen_from": None,
        "frozen_until": None,
    }
    _post_event(payload["event_id"], telegram_id, payload)


def send_freeze_update(telegram_id: int, tier_id: int, subscription_id: str, revision: int,
                        starts_at: str, expires_at: str,
                        frozen_from: str | None, frozen_until: str | None) -> None:
    """Отправляет subscription.updated при заморозке и её снятии. Для снятия обе даты передаются как None."""
    level_code = _level_code(tier_id)
    if not level_code:
        return
    payload = {
        "schema_version": 1,
        "event_id": _new_event_id("freeze"),
        "event_type": "subscription.updated",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
        "telegram_id": telegram_id,
        "subscription_id": subscription_id,
        "level_code": level_code,
        "status": "active",
        "starts_at": starts_at,
        "expires_at": expires_at,
        "frozen_from": frozen_from,
        "frozen_until": frozen_until,
    }
    _post_event(payload["event_id"], telegram_id, payload)
