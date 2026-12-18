"""Хранит приглашения, первые оплаты и достигнутые ступени. Приглашённый получает скидку на первое годовое членство."""

import sqlite3
import os
import logging
from datetime import datetime, timezone
from contextlib import contextmanager

logger = logging.getLogger("referrals_db")

DB_PATH = os.path.join(os.environ.get("MUSCULATA_DATA_DIR", os.path.dirname(__file__)), "referrals.db")

# Скидка на первое годовое членство.
INVITEE_DISCOUNT_PERCENT = 20

# Награды за 1, 3 и 6 первых оплат. Подарки отправляются вручную.
MILESTONE_REWARDS: dict[int, dict] = {
    1: {"extra_days": 30, "merch_gift": None},
    3: {"extra_days": 90, "merch_gift": "эксклюзивный стикерпак"},
    6: {"extra_days": 180, "merch_gift": "фирменный мерч-набор (футболка/шейкер)"},
}
MILESTONES = sorted(MILESTONE_REWARDS.keys())


def _init_db():
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS referrals (
                invitee_id   INTEGER PRIMARY KEY,
                referrer_id  INTEGER NOT NULL,
                status       TEXT NOT NULL DEFAULT 'pending',
                invited_at   TEXT NOT NULL,
                converted_at TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ref_referrer ON referrals(referrer_id)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS milestones_reached (
                referrer_id INTEGER NOT NULL,
                milestone   INTEGER NOT NULL,
                reached_at  TEXT NOT NULL,
                PRIMARY KEY (referrer_id, milestone)
            )
            """
        )


@contextmanager
def _connect():
    # WAL и busy_timeout снижают риск ошибки при конкурентной записи.
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- Связи ----------

def get_referral(invitee_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM referrals WHERE invitee_id = ?", (invitee_id,)).fetchone()
    return dict(row) if row else None


def register_referral(referrer_id: int, invitee_id: int) -> tuple[bool, str]:
    """Связывает приглашённого с первым пригласившим. Самоприглашение отклоняется."""
    if referrer_id == invitee_id:
        return False, "self_referral"
    with _connect() as conn:
        result = conn.execute(
            "INSERT INTO referrals (invitee_id, referrer_id, status, invited_at) VALUES (?, ?, 'pending', ?) "
            "ON CONFLICT(invitee_id) DO NOTHING",
            (invitee_id, referrer_id, _now()),
        )
        if not result.rowcount:
            return False, "already_has_referrer"
    logger.info("Реферальная связь: referrer=%s invitee=%s", referrer_id, invitee_id)
    return True, "ok"


# ---------- Скидка приглашённому ----------

def has_pending_invitee_discount(invitee_id: int) -> bool:
    """Проверяет право на скидку до первой оплаты членства."""
    ref = get_referral(invitee_id)
    return ref is not None and ref["status"] == "pending"


# ---------- Конверсия и ступени ----------

def count_converted(referrer_id: int) -> int:
    """Сколько приглашённых РЕАЛЬНО оплатили подписку (ступени считаются по этому числу)."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM referrals WHERE referrer_id = ? AND status = 'converted'",
            (referrer_id,),
        ).fetchone()
    return row["c"]


def count_pending(referrer_id: int) -> int:
    """Сколько перешли по ссылке, но ещё не оплатили подписку."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM referrals WHERE referrer_id = ? AND status = 'pending'",
            (referrer_id,),
        ).fetchone()
    return row["c"]


def mark_converted(invitee_id: int) -> dict | None:
    """
    Вызывается, когда приглашённый оплатил свою ПЕРВУЮ подписку.

    Переводит связь в 'converted' (скидка 20% больше не действует) и
    проверяет, не достиг ли пригласивший новой ступени.

    Возвращает None, если связи нет или она уже была converted
    (защита от повторного вебхука). Иначе:
        {
          "referrer_id": int,
          "converted_count": int,        # сколько всего оплативших привёл
          "milestone_reached": int|None, # какая ступень взята прямо сейчас
          "reward": dict|None,           # {"extra_days": int, "merch_gift": str|None}
        }
    Продление выполняет referral_rewards.apply_referral_reward.
    """
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ref = conn.execute(
            "SELECT referrer_id FROM referrals WHERE invitee_id = ? AND status = 'pending'",
            (invitee_id,),
        ).fetchone()
        if not ref:
            return None
        referrer_id = ref["referrer_id"]
        conn.execute(
            "UPDATE referrals SET status = 'converted', converted_at = ? WHERE invitee_id = ?",
            (_now(), invitee_id),
        )
        converted_count = conn.execute(
            "SELECT COUNT(*) FROM referrals WHERE referrer_id = ? AND status = 'converted'",
            (referrer_id,),
        ).fetchone()[0]
        milestone_reached = None
        if converted_count in MILESTONE_REWARDS:
            inserted = conn.execute(
                """
                INSERT INTO milestones_reached (referrer_id, milestone, reached_at) VALUES (?, ?, ?)
                ON CONFLICT (referrer_id, milestone) DO NOTHING
                """,
                (referrer_id, converted_count, _now()),
            )
            if inserted.rowcount:
                milestone_reached = converted_count

    logger.info(
        "Реферал конвертирован: invitee=%s referrer=%s всего=%s ступень=%s",
        invitee_id, referrer_id, converted_count, milestone_reached,
    )
    return {
        "referrer_id": referrer_id,
        "converted_count": converted_count,
        "milestone_reached": milestone_reached,
        "reward": MILESTONE_REWARDS.get(milestone_reached) if milestone_reached else None,
    }


def next_milestone(converted_count: int) -> int | None:
    """Возвращает следующую ступень программы приглашений."""
    for m in MILESTONES:
        if converted_count < m:
            return m
    return None


def count_stats() -> dict:
    """Возвращает число приглашений и первых оплат для /stats."""
    with _connect() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM referrals").fetchone()["c"]
        converted = conn.execute("SELECT COUNT(*) AS c FROM referrals WHERE status = 'converted'").fetchone()["c"]
    return {"total": total, "converted": converted}


_init_db()
