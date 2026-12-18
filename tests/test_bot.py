from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


USER_ID = 101
INVITEE_ID = 202
SITE_HEADERS = {"X-WP-Secret": "test-site-secret"}
TELEGRAM_HEADERS = {"X-Telegram-Bot-Api-Secret-Token": "test-telegram-secret"}


def message(user_id, **fields):
    return SimpleNamespace(
        chat=SimpleNamespace(id=user_id, type="private"),
        from_user=SimpleNamespace(id=user_id, username="test_user"),
        message_id=1,
        **fields,
    )


def telegram_payment(main, user_id, tier, *, switch=False):
    if switch:
        sent = main.payments.send_tier_switch_invoice(main.bot, user_id, user_id, tier, 100)
    else:
        sent = main.payments.send_membership_invoice(main.bot, user_id, user_id, tier)
    if not sent:
        pytest.fail("The test invoice was not sent")
    invoice = main.bot.send_invoice.call_args.kwargs
    return message(user_id, successful_payment=SimpleNamespace(
        invoice_payload=invoice["invoice_payload"],
        currency=invoice["currency"],
        total_amount=invoice["prices"][0].amount,
        telegram_payment_charge_id=f"telegram-{invoice['invoice_payload']}",
        provider_payment_charge_id=f"provider-{invoice['invoice_payload']}",
    ))


def test_membership_invoice_discount_and_pre_checkout(app):
    main = app.bot_main
    tier = main.subscription_tiers.TIERS[0]
    assert main.payments.send_membership_invoice(main.bot, USER_ID, USER_ID, tier, discount_percent=20)
    invoice = main.bot.send_invoice.call_args.kwargs
    assert invoice["prices"][0].amount == round(tier["price_year"] * 0.8) * 100
    assert invoice["currency"] == "RUB"
    display_price = f"{invoice['prices'][0].amount // 100:,}".replace(",", " ")
    assert f"{display_price} ₽ / год" in main._tier_detail_text(tier, False, 20)
    menu = main.keyboards.order_menu_keyboard_dict(False, 20)
    assert f"{display_price} ₽/год" in menu["inline_keyboard"][0][0]["text"]
    keyboard = main.keyboards.tier_detail_keyboard_dict(tier["id"], False, False, 20)
    assert f"{display_price} ₽/год" in keyboard["inline_keyboard"][0][0]["text"]
    saved_invoice = main.subscriptions_db.get_telegram_invoice(invoice["invoice_payload"])
    assert (saved_invoice["telegram_id"], saved_invoice["tier_id"]) == (USER_ID, tier["id"])

    assert main.referrals_db.register_referral(INVITEE_ID, USER_ID)[0]
    query = SimpleNamespace(
        id="test-query",
        from_user=SimpleNamespace(id=USER_ID),
        invoice_payload=invoice["invoice_payload"],
        total_amount=invoice["prices"][0].amount,
        currency=invoice["currency"],
    )
    main.handle_pre_checkout_query(query)
    assert main.bot.answer_pre_checkout_query.call_args.args[0] == query.id
    assert main.bot.answer_pre_checkout_query.call_args.kwargs["ok"] is True


def test_paid_tier_switch_preserves_subscription_dates(app):
    main = app.bot_main
    db = main.subscriptions_db
    initial_tier, new_tier = main.subscription_tiers.TIERS[:2]
    main.handle_successful_payment(telegram_payment(main, USER_ID, initial_tier))
    before = db.get_subscription(USER_ID)
    assert db.has_active_subscription(USER_ID)
    assert datetime.fromisoformat(before["expires_at"]) - datetime.fromisoformat(before["started_at"]) == timedelta(days=365)

    paid = telegram_payment(main, USER_ID, new_tier, switch=True)
    main.handle_successful_payment(paid)
    main.handle_successful_payment(paid)
    after = db.get_subscription(USER_ID)
    assert after["tier_id"] == new_tier["id"]
    for field in ("started_at", "expires_at", "subscription_id"):
        assert after[field] == before[field]
    events = db.get_payment_oath_events()
    assert [event["is_upgrade"] for event in events] == [0, 1]
    assert events[1]["payment_id"] == paid.successful_payment.telegram_payment_charge_id
    with db._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM legacy_telegram_payments").fetchone()[0] == 0


def test_paid_upgrade_that_can_no_longer_be_applied_is_saved_once(app):
    main = app.bot_main
    db = main.subscriptions_db
    tier = main.subscription_tiers.TIERS[1]
    already_upgraded = telegram_payment(main, USER_ID, tier, switch=True)
    db.activate_subscription(USER_ID, tier_id=tier["id"])
    before = db.get_subscription(USER_ID)

    main.handle_successful_payment(already_upgraded)
    main.handle_successful_payment(already_upgraded)

    with db._connect() as conn:
        rows = conn.execute("SELECT telegram_charge_id FROM legacy_telegram_payments").fetchall()
    assert [row[0] for row in rows] == [already_upgraded.successful_payment.telegram_payment_charge_id]
    assert db.get_subscription(USER_ID) == before
    assert db.get_payment_oath_events() == []


@pytest.mark.parametrize("charge_field", ["telegram_payment_charge_id", "provider_payment_charge_id"])
def test_telegram_charge_is_unique_across_invoices(app, charge_field):
    main = app.bot_main
    tier = main.subscription_tiers.TIERS[0]
    original = telegram_payment(main, USER_ID, tier)
    another_invoice = telegram_payment(main, INVITEE_ID, tier)
    setattr(
        another_invoice.successful_payment, charge_field,
        getattr(original.successful_payment, charge_field),
    )

    main.handle_successful_payment(original)
    main.handle_successful_payment(another_invoice)
    main.handle_successful_payment(another_invoice)

    assert main.subscriptions_db.has_active_subscription(USER_ID)
    assert main.subscriptions_db.get_subscription(INVITEE_ID) is None
    assert len(main.subscriptions_db.get_payment_oath_events()) == 1
    with main.subscriptions_db._connect() as conn:
        rows = conn.execute("SELECT telegram_charge_id FROM legacy_telegram_payments").fetchall()
    expected = [another_invoice.successful_payment.telegram_payment_charge_id] if charge_field.startswith("provider") else []
    assert [row[0] for row in rows] == expected


@pytest.mark.parametrize("route, headers", [
    ("/telegram-webhook", TELEGRAM_HEADERS),
    ("/webhook/payment-success", SITE_HEADERS),
])
def test_configured_webhook_rejects_missing_header(app, route, headers, monkeypatch):
    dispatch = Mock()
    monkeypatch.setattr(app.bot_main.bot, "process_new_updates", dispatch)
    with app.app.test_client() as client:
        assert client.post(route, json={"update_id": 1}).status_code == 401
        response = client.post(route, json={"update_id": 1}, headers=headers)
    if route == "/telegram-webhook":
        assert response.status_code == 200
        dispatch.assert_called_once()
        assert dispatch.call_args.args[0][0].update_id == 1
    else:
        assert response.status_code == 400
        dispatch.assert_not_called()


def test_telegram_webhook_is_unavailable_without_configured_secret(app, monkeypatch):
    dispatch = Mock()
    monkeypatch.setattr(app, "TELEGRAM_WEBHOOK_SECRET", "")
    monkeypatch.setattr(app.bot_main.bot, "process_new_updates", dispatch)
    with app.app.test_client() as client:
        response = client.post("/telegram-webhook", json={"update_id": 1})
    assert response.status_code == 503
    dispatch.assert_not_called()


@pytest.mark.parametrize("secret", ["", "invalid secret", "test-registration-secret"])
def test_telegram_webhook_registration_requires_valid_secret(app, monkeypatch, secret):
    import run as runner

    telegram = Mock()
    telegram.set_webhook.return_value = True
    monkeypatch.setattr(runner, "PUBLIC_WEBHOOK_URL", "https://example.invalid")
    monkeypatch.setattr(runner, "TELEGRAM_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(app.bot_main, "bot", telegram)

    runner.register_telegram_webhook()

    telegram.remove_webhook.assert_not_called()
    if secret == "test-registration-secret":
        telegram.set_webhook.assert_called_once_with(
            url="https://example.invalid/telegram-webhook", secret_token=secret,
            max_connections=1, drop_pending_updates=False,
        )
    else:
        telegram.set_webhook.assert_not_called()


@pytest.mark.parametrize("field, value", [
    ("total_amount", 1),
    ("currency", "USD"),
    ("payer", INVITEE_ID),
    ("tier", 99999),
    ("invoice_payload", "unregistered-invoice"),
])
def test_telegram_payment_requires_matching_invoice(app, field, value):
    main = app.bot_main
    paid = telegram_payment(main, USER_ID, main.subscription_tiers.TIERS[0])
    payment = paid.successful_payment
    if field == "payer":
        paid.from_user.id = value
    elif field == "tier":
        with main.subscriptions_db._connect() as conn:
            conn.execute("UPDATE telegram_invoices SET tier_id = ?", (value,))
    else:
        setattr(payment, field, value)
    query = SimpleNamespace(
        id="test-query",
        from_user=paid.from_user,
        invoice_payload=payment.invoice_payload,
        total_amount=payment.total_amount,
        currency=payment.currency,
    )
    main.handle_pre_checkout_query(query)
    assert main.bot.answer_pre_checkout_query.call_args.kwargs["ok"] is False
    main.handle_successful_payment(paid)
    main.handle_successful_payment(paid)
    assert main.subscriptions_db.get_subscription(USER_ID) is None
    assert main.subscriptions_db.get_subscription(INVITEE_ID) is None
    assert main.subscriptions_db.get_payment_oath_events() == []
    with main.subscriptions_db._connect() as conn:
        rows = conn.execute("SELECT telegram_charge_id, payer_id, amount, currency FROM legacy_telegram_payments").fetchall()
    assert [tuple(row) for row in rows] == [
        (payment.telegram_payment_charge_id, paid.from_user.id, payment.total_amount, payment.currency),
    ]


def test_telegram_webhook_signals_transient_dispatch_failure(app, monkeypatch):
    dispatch = Mock(side_effect=RuntimeError("test dispatch failure"))
    monkeypatch.setattr(app.bot_main.bot, "process_new_updates", dispatch)
    with app.app.test_client() as client:
        response = client.post("/telegram-webhook", json={"update_id": 1}, headers=TELEGRAM_HEADERS)
    if not dispatch.called:
        pytest.fail("The update never reached the dispatcher")
    assert 500 <= response.status_code < 600


def test_telegram_webhook_retries_failed_handler_and_skips_processed_update(app, monkeypatch):
    main = app.bot_main
    stats = Mock(side_effect=[RuntimeError("test handler failure"), {
        "total": 0, "paid": 0, "pending": 0, "missing_items": 0, "revenue": 0,
    }])
    monkeypatch.setattr(main.orders_db, "get_stats", stats)
    update = {
        "update_id": 88,
        "message": {
            "message_id": 9, "date": 1700000000, "text": "/stats",
            "chat": {"id": USER_ID, "type": "private"},
            "from": {"id": USER_ID, "is_bot": False, "first_name": "Test"},
        },
    }

    with app.app.test_client() as client:
        statuses = [
            client.post("/telegram-webhook", headers=TELEGRAM_HEADERS, json=update).status_code
            for _ in range(3)
        ]
    assert statuses == [500, 200, 200]
    assert stats.call_count == 2


def test_telegram_webhook_defers_update_already_in_progress(app, monkeypatch):
    started = Event()
    release = Event()

    def dispatch(updates):
        started.set()
        assert release.wait(5)

    process_update = Mock(side_effect=dispatch)
    monkeypatch.setattr(app.bot_main.bot, "process_new_updates", process_update)

    def deliver():
        with app.app.test_client() as client:
            return client.post("/telegram-webhook", headers=TELEGRAM_HEADERS, json={"update_id": 88}).status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(deliver)
        try:
            assert started.wait(5)
            assert deliver() == 503
        finally:
            release.set()
        assert first.result() == 200
    assert deliver() == 200
    process_update.assert_called_once()


def test_expired_update_lease_can_be_reclaimed(app, monkeypatch):
    db = app.bot_main.subscriptions_db
    clock = Mock(return_value=1000)
    monkeypatch.setattr(db, "time", SimpleNamespace(time=clock))
    assert db.claim_telegram_update(88, "first") == "claimed"
    clock.return_value += 121
    assert db.claim_telegram_update(88, "second") == "claimed"
    assert db.finish_telegram_update(88, "first", processed=True) is False
    assert db.finish_telegram_update(88, "second", processed=True) is True
    assert db.claim_telegram_update(88, "third") == "processed"


def test_malformed_telegram_update_is_not_acknowledged(app, monkeypatch):
    dispatch = Mock()
    monkeypatch.setattr(app.bot_main.bot, "process_new_updates", dispatch)
    with app.app.test_client() as client:
        response = client.post("/telegram-webhook", headers=TELEGRAM_HEADERS, json={"update_id": "88"})
    assert response.status_code == 400
    dispatch.assert_not_called()


def test_site_order_payment_records_revenue(app):
    db = app.bot_main.orders_db
    db.create_order_record(USER_ID, 42, None, [1])
    with app.app.test_client() as client:
        response = client.post("/webhook/payment-success", headers=SITE_HEADERS, json={
            "telegram_id": USER_ID, "order_id": 42, "total": 1200,
        })
    assert response.status_code == 200
    stats = db.get_stats()
    assert (stats["total"], stats["paid"], stats["revenue"]) == (1, 1, 1200)
    app.bot_main.bot.send_message.assert_called_once()


def test_checkout_retry_reuses_site_request_and_local_order(app, monkeypatch):
    import integrations

    main = app.bot_main
    main.consent_db.give_consent(USER_ID)
    callback = SimpleNamespace(
        id="12345", from_user=SimpleNamespace(id=USER_ID, username="test_user"),
        message=message(USER_ID),
    )
    post = Mock(return_value=Mock(json=Mock(return_value={
        "order_id": 42, "checkout_url": "https://example.invalid/checkout",
    })))
    monkeypatch.setattr(integrations, "X_BOT_TOKEN", "test-token")
    monkeypatch.setattr(integrations.requests, "post", post)
    monkeypatch.setattr(main.cart, "get_cart", Mock(return_value={1: 1}))
    monkeypatch.setattr(main.cart, "clear_cart", Mock())
    monkeypatch.setattr(main.state, "set_content", Mock())
    monkeypatch.setattr(main, "safe_answer_callback_query", Mock())
    monkeypatch.setattr(main.emoji_ui, "send_message_with_emoji", Mock(side_effect=[
        RuntimeError("test response failure"), {"ok": True, "result": {"message_id": 1}},
    ]))

    with pytest.raises(RuntimeError, match="test response failure"):
        main.handle_checkout(callback)
    main.handle_checkout(callback)

    post.assert_called_once()
    assert post.call_args.kwargs["json"]["request_id"] == "order-tg-12345"
    order, = main.orders_db.get_user_orders(USER_ID)
    assert order["site_order_id"] == 42


def test_site_order_payment_is_applied_once_concurrently(app):
    db = app.bot_main.orders_db
    db.create_order_record(USER_ID, 42, None, [1])
    start = Barrier(2, timeout=5)

    def deliver():
        with app.app.test_client() as client:
            start.wait()
            return client.post("/webhook/payment-success", headers=SITE_HEADERS, json={
                "telegram_id": USER_ID, "order_id": 42, "total": 1200,
            }).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _: deliver(), range(2))) == [200, 200]
    assert db.get_stats()["revenue"] == 1200
    app.bot_main.bot.send_message.assert_called_once()


@pytest.mark.parametrize("fields, status", [
    ({"total": "NaN"}, 400),
    ({"currency": "USD"}, 400),
    ({"telegram_id": INVITEE_ID}, 404),
    ({"type": "subscription", "tier_id": 99999}, 400),
])
def test_site_payment_rejects_invalid_details(app, fields, status):
    main = app.bot_main
    main.orders_db.create_order_record(USER_ID, 42, None, [1])
    data = {"telegram_id": USER_ID, "order_id": 42, "total": 1200}
    data.update(fields)
    with app.app.test_client() as client:
        response = client.post("/webhook/payment-success", headers=SITE_HEADERS, json=data)
    assert response.status_code == status
    assert main.orders_db.get_stats()["paid"] == 0
    assert main.subscriptions_db.get_subscription(USER_ID) is None
    main.bot.send_message.assert_not_called()


@pytest.mark.parametrize("channel", ["telegram", "site"])
def test_first_referral_reward_is_granted_once(app, channel):
    main = app.bot_main
    db = main.subscriptions_db
    tier = main.subscription_tiers.TIERS[0]
    db.activate_subscription(USER_ID, tier_id=tier["id"])
    before = datetime.fromisoformat(db.get_subscription(USER_ID)["expires_at"])
    assert main.referrals_db.register_referral(USER_ID, INVITEE_ID)[0]

    if channel == "telegram":
        paid = telegram_payment(main, INVITEE_ID, tier)
        main.handle_successful_payment(paid)
        main.handle_successful_payment(paid)
    else:
        with app.app.test_client() as client:
            for _ in range(2):
                response = client.post("/webhook/payment-success", headers=SITE_HEADERS, json={
                    "telegram_id": INVITEE_ID, "order_id": 42, "total": 9504,
                    "type": "subscription", "tier_id": tier["id"],
                })
                assert response.status_code == 200

    referrer = db.get_subscription(USER_ID)
    after = datetime.fromisoformat(referrer["expires_at"])
    assert after - before == timedelta(days=30)
    assert main.referrals_db.count_converted(USER_ID) == 1
    assert not main.referrals_db.has_pending_invitee_discount(INVITEE_ID)
    main.oath_sync.send_renewed.assert_called_once_with(
        telegram_id=USER_ID, tier_id=tier["id"], subscription_id=referrer["subscription_id"],
        revision=1, starts_at=referrer["started_at"], expires_at=referrer["expires_at"],
        payment_id="referral-milestone-1",
    )
    outgoing_activations = db.get_payment_oath_events()
    assert [event["telegram_id"] for event in outgoing_activations] == (
        [INVITEE_ID] if channel == "telegram" else []
    )


def test_concurrent_referrals_apply_all_milestones_once(app):
    main = app.bot_main
    db = main.subscriptions_db
    db.activate_subscription(USER_ID, tier_id=main.subscription_tiers.TIERS[0]["id"])
    before = datetime.fromisoformat(db.get_subscription(USER_ID)["expires_at"])
    invitees = list(range(201, 207))
    for invitee in invitees:
        assert main.referrals_db.register_referral(USER_ID, invitee)[0]

    def convert(invitee):
        main.apply_referral_reward(invitee, main.bot.send_message)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(convert, invitees * 2))
    assert main.referrals_db.count_converted(USER_ID) == 6
    assert main.bot.send_message.call_count == 6
    renewal_calls = [call.kwargs for call in main.oath_sync.send_renewed.call_args_list]
    assert {kwargs["payment_id"] for kwargs in renewal_calls} == {
        "referral-milestone-1", "referral-milestone-3", "referral-milestone-6",
    }
    renewals = sorted(renewal_calls, key=lambda kwargs: kwargs["revision"])
    assert [kwargs["revision"] for kwargs in renewals] == [1, 2, 3]
    assert [kwargs["expires_at"] for kwargs in renewals] == sorted(kwargs["expires_at"] for kwargs in renewals)
    assert datetime.fromisoformat(db.get_subscription(USER_ID)["expires_at"]) - before == timedelta(days=300)


@pytest.mark.parametrize("channel", ["telegram", "site"])
def test_payment_redelivery_preserves_subscription_dates(app, monkeypatch, channel):
    main = app.bot_main
    db = main.subscriptions_db
    tier = main.subscription_tiers.TIERS[0]
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    clock = Mock(return_value=now)
    monkeypatch.setattr(db, "_now", clock)
    paid = telegram_payment(main, USER_ID, tier) if channel == "telegram" else None
    with app.app.test_client() as client:
        snapshots = []
        for delivery in range(2):
            clock.return_value = now + timedelta(hours=delivery)
            if channel == "telegram":
                main.handle_successful_payment(paid)
            else:
                response = client.post("/webhook/payment-success", headers=SITE_HEADERS, json={
                    "telegram_id": USER_ID, "order_id": 42, "total": 11880,
                    "type": "subscription", "tier_id": tier["id"],
                })
                if response.status_code != 200:
                    pytest.fail("The payment webhook did not acknowledge the event")
            subscription = db.get_subscription(USER_ID)
            snapshots.append((subscription["started_at"], subscription["expires_at"]))
    assert snapshots[0] == snapshots[1]
    main.bot.send_message.assert_called_once()
    main.order_access.grant_access.assert_called_once()


@pytest.mark.parametrize("channel", ["telegram", "site"])
def test_subscription_payment_is_atomic_on_failure_and_retry(app, monkeypatch, channel):
    main = app.bot_main
    db = main.subscriptions_db
    tier = main.subscription_tiers.TIERS[0]
    paid = telegram_payment(main, USER_ID, tier).successful_payment if channel == "telegram" else None
    activate = db._activate_subscription

    def fail_after_writing(*args):
        activate(*args)
        raise RuntimeError("test transaction failure")

    def apply_payment():
        if channel == "site":
            return db.apply_site_subscription_payment(42, USER_ID, tier["id"], 1188000) == "applied"
        invoice = db.get_telegram_invoice(paid.invoice_payload)
        return db.apply_telegram_payment(
            invoice, paid.telegram_payment_charge_id, paid.provider_payment_charge_id,
        )

    with monkeypatch.context() as patches:
        patches.setattr(db, "_activate_subscription", fail_after_writing)
        with pytest.raises(RuntimeError, match="test transaction failure"):
            apply_payment()
    assert db.get_subscription(USER_ID) is None

    start = Barrier(2, timeout=5)

    def deliver(_):
        start.wait()
        return apply_payment()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(deliver, range(2))) == [False, True]
    assert db.get_subscription(USER_ID)["tier_id"] == tier["id"]


def test_payment_migration_preserves_existing_site_subscription(app):
    main = app.bot_main
    db = main.subscriptions_db
    tier_id = main.subscription_tiers.TIERS[0]["id"]
    with db._connect() as conn:
        conn.execute("DROP TABLE paid_site_subscriptions")
        conn.execute("DROP TABLE telegram_invoices")
    db.activate_subscription(USER_ID, site_order_id=42, tier_id=tier_id)
    before = db.get_subscription(USER_ID)
    db._init_db()
    db._init_db()
    assert db.apply_site_subscription_payment(42, USER_ID, tier_id, 1188000) == "duplicate"
    assert db.get_subscription(USER_ID) == before


def test_site_subscription_accepts_existing_pending_tier(app):
    main = app.bot_main
    tier_id = main.subscription_tiers.TIERS[0]["id"]
    main.subscriptions_db.record_pending_subscription(USER_ID, tier_id)
    with app.app.test_client() as client:
        response = client.post("/webhook/payment-success", headers=SITE_HEADERS, json={
            "telegram_id": USER_ID, "order_id": 42, "total": "11880.00", "type": "subscription",
        })
    assert response.status_code == 200
    assert main.subscriptions_db.get_subscription(USER_ID)["tier_id"] == tier_id


def test_paid_subscription_sync_survives_failed_handoff_and_retries_delivery(app, monkeypatch):
    main = app.bot_main
    sync = main.oath_sync
    db = main.subscriptions_db
    queue = sync.oath_events_db
    paid = telegram_payment(main, USER_ID, main.subscription_tiers.TIERS[0])

    main.handle_successful_payment(paid)
    before = db.get_subscription(USER_ID)
    assert before["revision"] == 1
    enqueue = queue.enqueue

    def fail_after_enqueue(*args):
        enqueue(*args)
        raise RuntimeError("test handoff crash")

    with monkeypatch.context() as patches:
        patches.setattr(queue, "enqueue", fail_after_enqueue)
        with pytest.raises(RuntimeError, match="test handoff crash"):
            sync.process_due_events()
    assert len(db.get_payment_oath_events()) == 1
    queued, = queue.get_due_events()

    main.handle_successful_payment(paid)
    assert db.get_subscription(USER_ID) == before
    assert len(db.get_payment_oath_events()) == 1

    post = Mock(side_effect=[
        Mock(status_code=503, text="retry"),
        Mock(status_code=200, json=Mock(return_value={"processing_status": "duplicate"})),
    ])
    now = Mock(return_value=datetime.now(timezone.utc) + timedelta(seconds=1))
    monkeypatch.setattr(queue, "_now", now)
    monkeypatch.setattr(sync, "X_BOT_TOKEN", "test-token")
    monkeypatch.setattr(sync.requests, "post", post)

    sync.process_due_events()
    assert db.get_payment_oath_events() == []
    assert queue.count_pending() == 1
    now.return_value += timedelta(minutes=2)
    sync.process_due_events()
    assert queue.count_pending() == 0
    assert queue.count_failed() == 0
    assert [call.kwargs["json"] for call in post.call_args_list] == [queued["payload"]] * 2
    queue.record_failure(queued["event_id"], "late error from another worker")
    assert queue.count_pending() == queue.count_failed() == 0


@pytest.mark.parametrize("body", [ValueError("test JSON error"), None, [], 42, "ok"])
def test_sync_bad_json_schedules_retry_and_does_not_block_next_event(app, monkeypatch, body):
    sync = app.bot_main.oath_sync
    queue = sync.oath_events_db
    now = Mock(return_value=datetime.now(timezone.utc))
    monkeypatch.setattr(queue, "_now", now)
    queue.enqueue("first", USER_ID, {"event_id": "first"})
    now.return_value += timedelta(seconds=1)
    queue.enqueue("next", USER_ID, {"event_id": "next"})
    bad = Mock(status_code=200)
    if isinstance(body, ValueError):
        bad.json.side_effect = body
    else:
        bad.json.return_value = body
    good = Mock(status_code=200, json=Mock(return_value={"processing_status": "processed"}))
    post = Mock(side_effect=[bad, good, good])
    monkeypatch.setattr(sync, "X_BOT_TOKEN", "test-token")
    monkeypatch.setattr(sync.requests, "post", post)

    sync.process_due_events()
    with queue._connect() as conn:
        rows = conn.execute("SELECT event_id, status, attempts FROM oath_events ORDER BY created_at").fetchall()
    assert [tuple(row) for row in rows] == [("first", "pending", 1), ("next", "sent", 0)]

    now.return_value += timedelta(minutes=2)
    sync.process_due_events()
    assert queue.count_pending() == queue.count_failed() == 0
    assert [call.kwargs["json"]["event_id"] for call in post.call_args_list] == ["first", "next", "first"]


def test_pack_price_applies_additive_discount_then_surcharge(app):
    packs = app.bot_main.packs
    pack = packs.PACKS[0]
    expected_price = round(pack["retail_total"] * 0.85) + 400
    assert packs.price_for(pack["id"]) == expected_price


@pytest.mark.parametrize("tier_index", [None, 0, 1, 2])
def test_pack_displayed_discount_matches_final_price(app, monkeypatch, tier_index):
    main = app.bot_main
    packs = main.packs
    tier = None if tier_index is None else main.subscription_tiers.TIERS[tier_index]
    tier_id = tier["id"] if tier else None
    tier_discount = tier["pack_discount"] if tier else 0
    quantities = {pack["id"]: index + 1 for index, pack in enumerate(packs.PACKS)}
    product = next(iter(main.PRODUCTS_BY_ID.values()))
    quantities[product["id"]] = 2
    monkeypatch.setattr(main.cart, "get_cart", Mock(return_value=quantities))
    monkeypatch.setattr(main.cart, "_tier_of", Mock(return_value=tier_id))
    keyboard = main.keyboards.packs_list_keyboard_dict(tier_id)
    cart_text = main.cart.cart_text(USER_ID)
    total = product["price"] * 2
    assert f"2 шт. × {product['price']} ₽ = <b>{total} ₽</b>" in cart_text
    for pack, row in zip(packs.PACKS, keyboard["inline_keyboard"]):
        retail = pack["retail_total"]
        final_price = round(retail * (1 - (0.15 + tier_discount))) + 400
        savings = retail - final_price
        effective_percent = round(100 * savings / retail)
        qty = quantities[pack["id"]]
        total += final_price * qty
        detail = main._pack_detail_text(pack, tier_id)
        assert f"{final_price} ₽</b>" in detail
        assert f"Экономия: <b>{savings} ₽</b> (−{effective_percent}%)" in detail
        assert f"{final_price:,} ₽".replace(",", " ") in row[0]["text"]
        assert f"{qty} шт. × {final_price} ₽ = <b>{final_price * qty} ₽</b>" in cart_text
        assert f"Экономия: {savings * qty} ₽ (−{effective_percent}%)" in cart_text
        if tier is None:
            min_member_price = min(packs.price_for(pack["id"], rank["id"]) for rank in main.subscription_tiers.TIERS)
            assert f"от {min_member_price} ₽" in detail
    assert f"Итого: {total} ₽" in cart_text
    assert "400 ₽" in main._pack_intro_text(tier_id)
    assert "дешевле на <b>15%" not in main._pack_intro_text(tier_id)


@pytest.mark.parametrize("user_id, allowed", [(USER_ID, True), (INVITEE_ID, False)])
def test_stats_requires_admin_in_private_chat(app, user_id, allowed):
    main = app.bot_main
    main.handle_stats(message(user_id))
    if allowed:
        main.bot.send_message.assert_called_once()
        assert main.bot.send_message.call_args.args[0] == user_id
    else:
        main.bot.send_message.assert_not_called()


@pytest.mark.parametrize("handler", ["handle_stats", "handle_setpack4_command"])
def test_admin_commands_ignore_group_chat(app, monkeypatch, handler):
    main = app.bot_main
    setup = Mock()
    monkeypatch.setattr(main.state, "set_awaiting_pack4_setup", setup)
    update = message(USER_ID)
    update.chat = SimpleNamespace(id=-100, type="supergroup")

    getattr(main, handler)(update)

    main.bot.send_message.assert_not_called()
    main.bot.delete_message.assert_not_called()
    setup.assert_not_called()


def test_setpack4_requires_private_admin(app, monkeypatch):
    main = app.bot_main
    setup = Mock()
    monkeypatch.setattr(main.state, "set_awaiting_pack4_setup", setup)
    main.handle_setpack4_command(message(INVITEE_ID))
    main.handle_setpack4_command(message(USER_ID))
    setup.assert_called_once_with(USER_ID)
    main.bot.send_message.assert_called_once()


def test_analytics_records_event_without_message_content(app, monkeypatch):
    main = app.bot_main
    main.consent_db.give_consent(INVITEE_ID)
    monkeypatch.setattr(main, "show_content", Mock())
    monkeypatch.setattr(main.bot, "reply_to", Mock())
    main.bot.send_message.return_value = SimpleNamespace(message_id=55)

    user_message = message(INVITEE_ID, text="private user text")
    user_message.from_user.first_name = "Test"
    user_message.from_user.last_name = None
    main.handle_free_text(user_message)
    main.handle_support_message(user_message)
    reply = message(USER_ID, text="private support reply", reply_to_message=SimpleNamespace(message_id=55))
    main.handle_admin_reply(reply)

    with Path(main.analytics.ANALYTICS_FILE).open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(row["event"], row["details"]) for row in rows] == [
        ("free_text", ""), ("support_question", ""), ("support_reply_sent", ""),
    ]


def test_health_check_reports_missing_database_and_tables(app, monkeypatch, tmp_path):
    health = app.bot_main.health_check
    assert {"referrals.db", "pack4.db", "oath_events.db"} <= health.DB_TABLES.keys()
    monkeypatch.setattr(health, "__file__", str(tmp_path / "health_check.py"))
    assert health._check_databases()[0] is True

    with app.bot_main.pack4_db._connect() as conn:
        conn.execute("DROP TABLE pack4_claims")
    (tmp_path / "oath_events.db").unlink()
    ok, detail = health._check_databases()
    assert not ok
    assert "pack4_claims" in detail
    assert "oath_events.db" in detail
    assert not (tmp_path / "oath_events.db").exists()


def test_monthly_pack_can_be_claimed_once_per_month(app, monkeypatch):
    db = app.bot_main.pack4_db
    month = Mock(return_value="2026-01")
    monkeypatch.setattr(db, "current_month_key", month)
    assert db.claim(USER_ID) is True
    assert db.claim(USER_ID) is False
    month.return_value = "2026-02"
    assert db.claim(USER_ID) is True


def test_monthly_pack_claim_uses_composition_month(app, monkeypatch):
    db = app.bot_main.pack4_db
    monkeypatch.setattr(db, "current_month_key", lambda: "2026-02")
    assert db.claim(USER_ID, "2026-01") is True
    assert db.claim(USER_ID, "2026-01") is False
    assert not db.has_claimed(USER_ID)
    assert db.claim(USER_ID) is True


def test_concurrent_monthly_claim_returns_one_success_and_one_refusal(app, monkeypatch):
    db = app.bot_main.pack4_db
    ready = Barrier(2, timeout=5)

    def claim():
        ready.wait()
        return db.claim(USER_ID)

    monkeypatch.setattr(db, "current_month_key", lambda: "2026-01")
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(claim) for _ in range(2)]
        outcomes = [attempt.result() for attempt in attempts]

    assert db.has_claimed(USER_ID)
    assert outcomes.count(True) == outcomes.count(False) == 1
