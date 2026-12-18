import importlib
from pathlib import Path
import sqlite3
from unittest.mock import Mock

import dotenv
import pytest
import requests


@pytest.fixture
def app(monkeypatch, tmp_path):
    settings = {
        "BOT_TOKEN": "123456:unit-test",
        "ADMIN_CHAT_ID": "101",
        "TELEGRAM_WEBHOOK_SECRET": "test-telegram-secret",
        "X_WP_SECRET": "test-site-secret",
        "YOOKASSA_PROVIDER_TOKEN": "test-provider",
        "YOOKASSA_TEST_PROVIDER_TOKEN": "",
        "YOOKASSA_TEST_USER_ID": "",
        "ORDER_CHANNEL_ID": "",
        "ORDER_CHAT_ID": "",
        "X_BOT_TOKEN": "",
        "PUBLIC_WEBHOOK_URL": "",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(dotenv, "load_dotenv", Mock(return_value=False))

    def deny_http(*args, **kwargs):
        pytest.fail("Unexpected external HTTP request")

    monkeypatch.setattr(requests.sessions.Session, "send", deny_http)
    connect = sqlite3.connect

    def connect_temporary(database, *args, **kwargs):
        if kwargs.get("uri"):
            assert database.startswith(f"{tmp_path.as_uri()}/")
            return connect(database, *args, **kwargs)
        return connect(tmp_path / Path(database).name, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect_temporary)

    config = importlib.import_module("config")
    monkeypatch.setattr(config, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "LOG_FILE", str(tmp_path / "bot.log"))
    monkeypatch.setattr(config, "ANALYTICS_FILE", str(tmp_path / "analytics.csv"))
    # These modules initialize their databases on first import.
    for name in (
        "consent_db", "orders_db", "subscriptions_db", "referrals_db",
        "pack4_db", "oath_events_db",
    ):
        importlib.import_module(name)._init_db()

    wsgi = importlib.import_module("wsgi")
    main = wsgi.bot_main
    monkeypatch.setattr(main.payment_test, "DB", str(tmp_path / "payments.db"))
    monkeypatch.setattr(main.payment_test, "USER_ID", 0)
    monkeypatch.setattr(main.payment_test, "TOKEN", "")
    monkeypatch.setattr(main.cart, "_carts", {})
    monkeypatch.setattr(main.cart, "_checkouts", {})
    monkeypatch.setattr(main.analytics, "ANALYTICS_FILE", config.ANALYTICS_FILE)
    monkeypatch.setattr(importlib.import_module("errors"), "is_rate_limited", Mock(return_value=False))
    for method in (
        "send_message", "delete_message", "send_invoice", "answer_pre_checkout_query",
    ):
        monkeypatch.setattr(main.bot, method, Mock())
    monkeypatch.setattr(main.oath_sync, "send_renewed", Mock())
    monkeypatch.setattr(main.order_access, "grant_access", Mock(wraps=main.order_access.grant_access))
    monkeypatch.setattr(wsgi.app, "testing", True)
    return wsgi
