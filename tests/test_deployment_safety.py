import logging
import sys
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import requests


def test_site_order_migration_preserves_text_numeric_and_existing_deduplication(app):
    main = app.bot_main
    db = main.subscriptions_db
    tier = main.subscription_tiers.TIERS[0]["id"]
    db.activate_subscription(101, site_order_id=42, tier_id=tier)
    db.activate_subscription(202, tier_id=tier)
    with db._connect() as conn:
        conn.execute("UPDATE subscriptions SET site_order_id = ? WHERE telegram_id = 202", ("Woo-007",))
        conn.execute("DROP TABLE paid_site_subscriptions")
        conn.execute("CREATE TABLE paid_site_subscriptions (order_id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO paid_site_subscriptions VALUES (99)")
    before = [db.get_subscription(user) for user in (101, 202)]

    db._init_db()
    db._init_db()

    assert [db.get_subscription(user) for user in (101, 202)] == before
    with db._connect() as conn:
        assert {row[0] for row in conn.execute("SELECT order_id FROM paid_site_subscriptions")} == {
            "42", "99", "Woo-007",
        }
    assert db.apply_site_subscription_payment(42, 101, tier, 1188000) == "duplicate"
    assert db.apply_site_subscription_payment(99, 101, tier, 1188000) == "duplicate"


@pytest.mark.parametrize("kind", ["membership", "tierswitch"])
def test_legacy_invoice_is_rejected_at_pre_checkout_and_paid_receipt_saved_once(app, kind):
    main = app.bot_main
    db = main.subscriptions_db
    tier = main.subscription_tiers.TIERS[0]["id"]
    payload = f"{kind}:101:{tier}"
    if kind == "tierswitch":
        db.activate_subscription(101, tier_id=tier)
    before = db.get_subscription(101)
    main.handle_pre_checkout_query(SimpleNamespace(
        id="legacy-query", from_user=SimpleNamespace(id=101),
        invoice_payload=payload, total_amount=120000, currency="RUB",
    ))
    assert main.bot.answer_pre_checkout_query.call_args.kwargs["ok"] is False
    update = {
        "update_id": 88,
        "message": {
            "message_id": 9, "date": 1700000000,
            "chat": {"id": 101, "type": "private"},
            "from": {"id": 101, "is_bot": False, "first_name": "Test"},
            "successful_payment": {
                "invoice_payload": payload, "total_amount": 120000, "currency": "RUB",
                "telegram_payment_charge_id": "test-legacy-charge",
                "provider_payment_charge_id": "test-legacy-provider-charge",
            },
        },
    }
    with app.app.test_client() as client:
        for update_id in (88, 89):
            update["update_id"] = update_id
            response = client.post(
                "/telegram-webhook", json=update,
                headers={"X-Telegram-Bot-Api-Secret-Token": "test-telegram-secret"},
            )
            assert response.status_code == 200

    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT telegram_charge_id, provider_charge_id, invoice_payload, payer_id, amount, currency
            FROM legacy_telegram_payments
            """
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("test-legacy-charge", "test-legacy-provider-charge", payload, 101, 120000, "RUB"),
    ]
    assert db.get_subscription(101) == before
    assert db.get_payment_oath_events() == []
    main.bot.send_message.assert_not_called()


def test_diagnostics_redact_secrets_in_messages_tracebacks_and_queue(app, monkeypatch):
    import logging_setup
    import notifier

    main = app.bot_main
    secret = "fixture-secret:+/"
    bot_token = "432109:fixture-bot-secret"
    monkeypatch.setenv("X_BOT_TOKEN", secret)
    monkeypatch.setenv("BOT_TOKEN", bot_token)
    url = f"https://api.telegram.org/bot{bot_token}/getMe"
    encoded = quote(secret, safe="")
    try:
        raise RuntimeError(f"request: {url}; header: {encoded}")
    except RuntimeError:
        record = logging.LogRecord("test", logging.ERROR, __file__, 1, "header %s", (secret,), sys.exc_info())
    output = logging_setup._formatter.format(record)
    assert "RuntimeError" in output and "[REDACTED]" in output
    assert all(value not in output for value in (secret, encoded, bot_token))

    notifier.notify_admin(main.bot, f"request: {url}; header: {secret}")
    notification = main.bot.send_message.call_args.args[1]
    assert secret not in notification and bot_token not in notification

    queue = main.oath_sync.oath_events_db
    queue.enqueue("test-event", 101, {})
    queue.record_failure("test-event", f"header: {encoded}")
    with queue._connect() as conn:
        error = conn.execute("SELECT last_error FROM oath_events").fetchone()[0]
    assert error == "header: [REDACTED]"


def test_health_check_suppresses_request_exception_url(app, monkeypatch):
    health = app.bot_main.health_check
    token = "432109:fixture-bot-secret"

    def failed_request(url, **kwargs):
        raise requests.ConnectionError(f"request failed: {url}")

    monkeypatch.setattr(health.requests, "get", failed_request)
    ok, detail = health._check_telegram_api(token)
    assert ok is False
    assert token not in detail and "api.telegram.org" not in detail
