"""Проверка Telegram API, свободного места и SQLite при старте и по расписанию."""

import os
import json
import shutil
import sqlite3
import logging
import threading
import time
if os.environ.get("MUSCULATA_TRANSIT") == "1":
    import telegram_transport as requests
else:
    import requests
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from redaction import redact_secrets

logger = logging.getLogger("health_check")

STATUS_FILE = os.path.join(os.environ.get("MUSCULATA_DATA_DIR", os.path.dirname(__file__)), "health_status.json")
MIN_FREE_DISK_MB = 200  # ниже этого порога считаем ситуацию с диском проблемной
DB_TABLES = {
    "orders.db": {"orders"},
    "subscriptions.db": {"subscriptions", "payment_oath_events", "telegram_updates"},
    "consent.db": {"consent"},
    "referrals.db": {"referrals"},
    "pack4.db": {"pack4_composition", "pack4_claims"},
    "oath_events.db": {"oath_events"},
}


# ---------- Отдельные проверки ----------

def _check_telegram_api(bot_token: str) -> tuple[bool, str]:
    if not bot_token:
        return False, "BOT_TOKEN не задан"
    try:
        resp = requests.get(f"https://api.telegram.org/bot{bot_token}/getMe", timeout=10)
        data = resp.json()
        if data.get("ok"):
            return True, "Telegram API доступен"
        return False, redact_secrets(f"Telegram API вернул ошибку: {data.get('description', 'без описания')}")
    except requests.exceptions.RequestException:
        return False, "Telegram API недоступен"


def _check_disk_space() -> tuple[bool, str]:
    try:
        usage = shutil.disk_usage(os.path.dirname(__file__) or ".")
        free_mb = usage.free / (1024 * 1024)
        if free_mb < MIN_FREE_DISK_MB:
            return False, f"Мало места на диске: {free_mb:.0f} МБ свободно (порог {MIN_FREE_DISK_MB} МБ)"
        return True, f"Диск в порядке: {free_mb:.0f} МБ свободно"
    except Exception as e:
        return False, f"Не удалось проверить диск: {e}"


def _check_databases() -> tuple[bool, str]:
    problems = []
    directory = Path(os.environ.get("MUSCULATA_DATA_DIR", Path(__file__).parent)).resolve()
    for db_name, expected_tables in DB_TABLES.items():
        path = directory / db_name
        try:
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if missing := expected_tables - tables:
                problems.append(f"{db_name}: нет таблиц {', '.join(sorted(missing))}")
        except sqlite3.Error as e:
            problems.append(f"{db_name}: {e}")
    if problems:
        return False, "Проблемы с базами данных: " + "; ".join(problems)
    return True, "Базы данных доступны"


def run_checks(bot_token: str) -> dict:
    """
    Прогоняет все проверки. Возвращает:
        {"ok": bool, "problems": [str, ...], "details": [str, ...], "checked_at": iso}
    """
    checks = [
        _check_telegram_api(bot_token),
        _check_disk_space(),
        _check_databases(),
    ]
    problems = [detail for ok, detail in checks if not ok]
    details = [detail for _, detail in checks]
    return {
        "ok": len(problems) == 0,
        "problems": problems,
        "details": details,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------- Персистентный статус (чтобы не дублировать одну и ту же запись в логе) ----------

def _load_last_status() -> dict | None:
    if not os.path.exists(STATUS_FILE):
        return None
    try:
        with open(STATUS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning("Не удалось прочитать health_status.json: %s", e)
        return None


def _save_status(status: dict) -> None:
    try:
        with open(STATUS_FILE, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning("Не удалось сохранить health_status.json: %s", e)


# ---------- Публичный интерфейс ----------

def check_and_log(bot_token: str) -> dict:
    """Запускает диагностику. При изменении статуса пишет результат в консоль и журнал."""
    result = run_checks(bot_token)
    last = _load_last_status()
    _save_status(result)

    if last is None:
        # При первом запуске выводим результат.
        if result["ok"]:
            logger.info("Проверка сервера при запуске: всё в порядке")
            print("🛡 Проверка сервера при запуске: всё в порядке")
        else:
            logger.warning("Проверка сервера при запуске обнаружила проблемы: %s", result["problems"])
            print("⚠️ Проверка сервера при запуске обнаружила проблемы:")
        for detail in result["details"]:
            print(f"   • {detail}")

    elif last["ok"] and not result["ok"]:
        logger.warning("Сервер перешёл в состояние проблемы: %s", result["problems"])
        print("⚠️ Обнаружена проблема с сервером:")
        for p in result["problems"]:
            print(f"   • {p}")

    elif not last["ok"] and result["ok"]:
        logger.info("Проблема с сервером устранена, всё снова в порядке")
        print("✅ Проблема с сервером устранена, всё снова в порядке.")

    else:
        # Без изменений достаточно записи уровня DEBUG.
        logger.debug("Проверка сервера: статус не изменился (ok=%s)", result["ok"])

    return result


def start_periodic_check(bot_token: str, interval_seconds: int = 300):
    """Повторяет диагностику с заданным интервалом."""
    def _loop():
        while True:
            time.sleep(interval_seconds)
            try:
                check_and_log(bot_token)
            except Exception:
                logger.exception("Ошибка в фоновой проверке состояния сервера")

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    logger.info("Фоновая проверка состояния сервера запущена (каждые %s сек.)", interval_seconds)
