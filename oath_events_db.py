"""
oath_events_db.py — очередь исходящих событий синхронизации присяги
с сайтом Фёдора (см. subscription_doc.pdf, эндпоинт /oath-events).

ЗАЧЕМ ОТДЕЛЬНАЯ ОЧЕРЕДЬ, А НЕ ПРОСТО "ОТПРАВИЛ И ЗАБЫЛ":
Документация явно требует: при сетевой ошибке или HTTP 5xx — повторять
тот же запрос с тем же event_id и телом, с задержками 60/300/900 секунд.
Если делать это просто в памяти процесса (например, обычный retry с
time.sleep внутри одной функции) — при перезапуске бота (а перезапуски
случаются: обновления кода, падения, рестарт сервера) недоотправленное
событие потеряется навсегда, и сайт Фёдора никогда не узнает об
изменении присяги. Здесь события хранятся в SQLite — переживают
перезапуск, фоновый процесс (см. run.py) регулярно проверяет и досылает
всё, что ещё не подтверждено.

СХЕМА:
    oath_events (
        event_id      -- PK, уникальный ID события (см. oath_sync.py,
                         генерируется нами же)
        telegram_id
        payload_json  -- сам JSON, который отправляем — хранится как
                         есть, чтобы при повторе слать БУКВАЛЬНО то же
                         самое тело (документация явно требует этого —
                         "повтор того же event_id должен иметь полностью
                         такой же JSON")
        status        -- 'pending' (ещё не подтверждено) /
                         'sent' (сайт принял — processed или duplicate) /
                         'failed' (исчерпали попытки — см. MAX_ATTEMPTS)
        attempts       -- сколько раз уже пробовали отправить
        next_attempt_at -- когда пробовать следующий раз (растущая
                          задержка — 60/300/900 секунд, как в документации)
        created_at
        last_error     -- текст последней ошибки, для диагностики в /stats
                          или логах, не для показа пользователю
    )
"""

import sqlite3
import os
import json
import logging
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager

logger = logging.getLogger("oath_events_db")

DB_PATH = os.path.join(os.path.dirname(__file__), "oath_events.db")

# Задержки между повторами — ровно как в документации Фёдора (п. 10).
RETRY_DELAYS_SECONDS = [60, 300, 900]
MAX_ATTEMPTS = len(RETRY_DELAYS_SECONDS)


def _init_db():
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS oath_events (
                event_id        TEXT PRIMARY KEY,
                telegram_id     INTEGER NOT NULL,
                payload_json    TEXT NOT NULL,
                status          TEXT NOT NULL DEFAULT 'pending',
                attempts        INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                created_at      TEXT NOT NULL,
                last_error      TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_oath_events_status ON oath_events(status)")


@contextmanager
def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def enqueue(event_id: str, telegram_id: int, payload: dict) -> None:
    """
    Кладёт новое событие в очередь на отправку — вызывается ПЕРЕД
    попыткой реальной отправки (см. oath_sync.py). Если событие с таким
    event_id уже есть (маловероятно, но на всякий случай) — не трогаем
    существующую запись, просто молча пропускаем.
    """
    with _connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO oath_events
                (event_id, telegram_id, payload_json, status, attempts, next_attempt_at, created_at)
            VALUES (?, ?, ?, 'pending', 0, ?, ?)
            """,
            (event_id, telegram_id, json.dumps(payload, ensure_ascii=False), _now().isoformat(), _now().isoformat()),
        )


def mark_sent(event_id: str) -> None:
    """Событие подтверждено сайтом (processed или duplicate) — успех, больше не трогаем."""
    with _connect() as conn:
        conn.execute("UPDATE oath_events SET status = 'sent' WHERE event_id = ?", (event_id,))


def mark_ignored(event_id: str) -> None:
    """
    Сайт ответил processing_status="ignored" (пришла устаревшая revision) —
    это НЕ ошибка с нашей стороны в смысле "надо повторить", событие
    просто устарело относительно того, что сайт уже видел. Помечаем как
    успешно завершённое (в терминах очереди — больше повторять не нужно).
    """
    with _connect() as conn:
        conn.execute("UPDATE oath_events SET status = 'sent' WHERE event_id = ?", (event_id,))


def record_failure(event_id: str, error_text: str) -> None:
    """
    Отправка не удалась (сеть/5xx) — увеличиваем счётчик попыток,
    планируем следующую попытку через RETRY_DELAYS_SECONDS[attempts],
    либо помечаем окончательно проваленным, если попытки исчерпаны
    (тогда нужно вмешательство человека — см. get_failed_events).
    """
    with _connect() as conn:
        row = conn.execute("SELECT attempts FROM oath_events WHERE event_id = ?", (event_id,)).fetchone()
        if not row:
            return
        attempts = row["attempts"] + 1

        if attempts >= MAX_ATTEMPTS:
            conn.execute(
                "UPDATE oath_events SET status = 'failed', attempts = ?, last_error = ? WHERE event_id = ?",
                (attempts, error_text, event_id),
            )
            logger.error("Событие %s окончательно не доставлено после %s попыток: %s", event_id, attempts, error_text)
        else:
            delay = RETRY_DELAYS_SECONDS[attempts - 1]
            next_attempt = _now() + timedelta(seconds=delay)
            conn.execute(
                "UPDATE oath_events SET attempts = ?, next_attempt_at = ?, last_error = ? WHERE event_id = ?",
                (attempts, next_attempt.isoformat(), error_text, event_id),
            )
            logger.warning(
                "Событие %s не доставлено (попытка %s/%s), повтор через %s сек: %s",
                event_id, attempts, MAX_ATTEMPTS, delay, error_text,
            )


def get_due_events() -> list[dict]:
    """
    События, которые пора (пере)отправить — либо совсем новые (next_attempt_at
    в прошлом сразу после enqueue), либо те, чья запланированная задержка
    уже прошла. Используется фоновым процессом (см. run.py).
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM oath_events WHERE status = 'pending' AND next_attempt_at <= ? ORDER BY created_at",
            (_now().isoformat(),),
        ).fetchall()
    return [
        {**dict(row), "payload": json.loads(row["payload_json"])}
        for row in rows
    ]


def get_failed_events() -> list[dict]:
    """Окончательно не доставленные события — попытки исчерпаны, нужно смотреть руками (см. /stats или логи)."""
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM oath_events WHERE status = 'failed' ORDER BY created_at").fetchall()
    return [{**dict(row), "payload": json.loads(row["payload_json"])} for row in rows]


def count_pending() -> int:
    with _connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM oath_events WHERE status = 'pending'").fetchone()
    return row["c"]


def count_failed() -> int:
    with _connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM oath_events WHERE status = 'failed'").fetchone()
    return row["c"]


_init_db()
