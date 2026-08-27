"""
oath_sync.py — отправка событий синхронизации присяги на сайт Фёдора,
по документации (subscription_doc.pdf), эндпоинт /oath-events.

Бот — единственный источник правды по срокам присяги. Каждый раз, когда
что-то меняется (активация, продление, смена уровня, заморозка/
разморозка, отзыв) — отправляем сайту событие, он хранит копию дат и
сам вычисляет по ним, применять ли скидку/бесплатную доставку.

ИСПОЛЬЗОВАНИЕ (из main.py, subscriptions_db.py):
    oath_sync.send_activated(telegram_id, tier_id, payment_id=...)
    oath_sync.send_level_changed(telegram_id, new_tier_id)
    oath_sync.send_freeze(telegram_id, frozen_from, frozen_until)
    oath_sync.send_unfreeze(telegram_id)

Каждая из этих функций:
    1. Собирает JSON строго по формату документации
    2. Кладёт в очередь (oath_events_db.enqueue) — переживает рестарт
    3. Сразу же пробует отправить один раз (для скорости — большинство
       запросов пройдут с первого раза, очередь и фоновый процесс
       нужны только на случай сбоя)

Реальную повторную отправку из очереди делает process_due_events() —
вызывается периодически из run.py.
"""

import logging
import os
import uuid
from datetime import datetime, timezone

import requests

import oath_events_db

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
    """
    Уникальный event_id — допустимы латинские буквы, цифры, . _ : -
    (см. документацию, п.3). uuid4().hex даёт только [0-9a-f], этого достаточно.
    """
    return f"evt-{prefix}-{uuid.uuid4().hex[:20]}"


def _level_code(tier_id: int) -> str | None:
    code = LEVEL_CODE_BY_TIER_ID.get(tier_id)
    if not code:
        logger.error("Неизвестный tier_id=%s — нет соответствия level_code для сайта", tier_id)
    return code


def _post_event(event_id: str, telegram_id: int, payload: dict) -> None:
    """
    Кладёт событие в очередь и сразу пробует отправить один раз. Если
    получилось — сразу помечаем sent/ignored. Если нет — запись остаётся
    в очереди со статусом pending, фоновый процесс (process_due_events)
    подхватит её позже по расписанию 60/300/900 сек.
    """
    oath_events_db.enqueue(event_id, telegram_id, payload)
    _attempt_send(event_id, payload)


def _attempt_send(event_id: str, payload: dict) -> bool:
    """
    Одна попытка реальной отправки. Возвращает True при успехе
    (processed/duplicate — оба считаем успехом, событие дошло, дальше
    повторять не нужно) или False при неудаче (сеть, 5xx — запланирует
    повтор через oath_events_db.record_failure).

    ВАЖНО: 4xx-ошибки (400/401/409/413/422) НЕ повторяем автоматически —
    документация прямо говорит, что они означают проблему в данных или
    секрете, повторный точно такой же запрос ничего не изменит без
    вмешательства человека. Такие события сразу уходят в failed.
    """
    if not X_BOT_TOKEN:
        logger.error("X_BOT_TOKEN не задан — событие %s не отправлено, останется в очереди", event_id)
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
        logger.warning("Сайт вернул %s для события %s — повторим позже", response.status_code, event_id)
        oath_events_db.record_failure(event_id, f"HTTP {response.status_code}: {response.text[:200]}")
        return False

    if response.status_code >= 400:
        # 4xx — данные/секрет некорректны, повторять точно такой же запрос
        # бессмысленно. Логируем громко — это повод посмотреть руками.
        logger.error(
            "Сайт отклонил событие %s с HTTP %s (данные или секрет некорректны, "
            "повтор не поможет — нужно смотреть руками): %s",
            event_id, response.status_code, response.text[:300],
        )
        oath_events_db.record_failure(event_id, f"HTTP {response.status_code} (не повторяем): {response.text[:200]}")
        # Форсируем как окончательно проваленное, а не ждём 3 попытки —
        # 4xx не станет лучше от повтора.
        with oath_events_db._connect() as conn:
            conn.execute("UPDATE oath_events SET status = 'failed' WHERE event_id = ?", (event_id,))
        return False

    try:
        data = response.json()
    except ValueError:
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
        logger.info("Событие %s проигнорировано сайтом (устаревшая revision) — это нормально", event_id)
        return True
    else:
        logger.warning("Событие %s: сайт вернул неожиданный processing_status=%r", event_id, processing_status)
        oath_events_db.record_failure(event_id, f"неожиданный processing_status={processing_status!r}")
        return False


def process_due_events() -> None:
    """Досылает всё, что накопилось в очереди и уже пора повторить — вызывать периодически из run.py."""
    due = oath_events_db.get_due_events()
    if not due:
        return
    logger.info("Досылаю %s событий синхронизации присяги из очереди", len(due))
    for event in due:
        _attempt_send(event["event_id"], event["payload"])


# ---------- Функции для конкретных событий — вызывать из main.py/subscriptions_db.py ----------

def send_renewed(telegram_id: int, tier_id: int, subscription_id: str, revision: int,
                  starts_at: str, expires_at: str, payment_id: str | None = None) -> None:
    """
    Продление УЖЕ активной присяги без смены уровня — например, реферальный
    бонус +N месяцев (см. main.py, _notify_referral_conversion,
    subscriptions_db.extend_subscription) или будущее ручное продление.
    """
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


def send_activated(telegram_id: int, tier_id: int, subscription_id: str, revision: int,
                    starts_at: str, expires_at: str, payment_id: str | None = None) -> None:
    """Первая успешная оплата присяги."""
    level_code = _level_code(tier_id)
    if not level_code:
        return
    payload = {
        "schema_version": 1,
        "event_id": _new_event_id("activated"),
        "event_type": "subscription.activated",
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


def send_level_changed(telegram_id: int, new_tier_id: int, subscription_id: str, revision: int,
                        starts_at: str, expires_at: str, payment_id: str | None = None) -> None:
    """Смена уровня (апгрейд) в рамках уже активной присяги."""
    level_code = _level_code(new_tier_id)
    if not level_code:
        return
    payload = {
        "schema_version": 1,
        "event_id": _new_event_id("levelchanged"),
        "event_type": "subscription.level_changed",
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
    """
    Заморозка ИЛИ снятие заморозки — оба через subscription.updated
    (см. документацию, п.5). Чтобы снять заморозку — вызвать с
    frozen_from=None, frozen_until=None.
    """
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
