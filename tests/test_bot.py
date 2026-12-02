from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3
from threading import Barrier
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
        telegram_payment_charge_id="test-telegram-charge",
        provider_payment_charge_id="test-provider-charge",
    ))


def test_membership_invoice_discount_and_pre_checkout(app):
    main = app.bot_main
    tier = main.subscription_tiers.TIERS[0]
    assert main.payments.send_membership_invoice(main.bot, USER_ID, USER_ID, tier, discount_percent=20)
    invoice = main.bot.send_invoice.call_args.kwargs
    assert invoice["prices"][0].amount == round(tier["price_year"] * 0.8) * 100
    assert invoice["currency"] == "RUB"
    assert main.payments.parse_membership_payload(invoice["invoice_payload"]) == (USER_ID, tier["id"])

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

    main.handle_successful_payment(telegram_payment(main, USER_ID, new_tier, switch=True))
    after = db.get_subscription(USER_ID)
    assert after["tier_id"] == new_tier["id"]
    for field in ("started_at", "expires_at", "subscription_id"):
        assert after[field] == before[field]
    main.oath_sync.send_level_changed.assert_called_once()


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


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Dispatch failure is acknowledged with HTTP 200")
def test_telegram_webhook_signals_transient_dispatch_failure(app, monkeypatch):
    dispatch = Mock(side_effect=RuntimeError("test dispatch failure"))
    monkeypatch.setattr(app.bot_main.bot, "process_new_updates", dispatch)
    with app.app.test_client() as client:
        response = client.post("/telegram-webhook", json={"update_id": 1}, headers=TELEGRAM_HEADERS)
    if not dispatch.called:
        pytest.fail("The update never reached the dispatcher")
    assert 500 <= response.status_code < 600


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
                    "telegram_id": INVITEE_ID, "order_id": 42, "total": 1200,
                    "type": "subscription", "tier_id": tier["id"],
                })
                assert response.status_code == 200

    after = datetime.fromisoformat(db.get_subscription(USER_ID)["expires_at"])
    assert after - before == timedelta(days=30)
    assert main.referrals_db.count_converted(USER_ID) == 1
    assert not main.referrals_db.has_pending_invitee_discount(INVITEE_ID)


@pytest.mark.parametrize("channel", ["telegram", "site"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Redelivery resets the subscription period")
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
                    "telegram_id": USER_ID, "order_id": 42, "total": 1200,
                    "type": "subscription", "tier_id": tier["id"],
                })
                if response.status_code != 200:
                    pytest.fail("The payment webhook did not acknowledge the event")
            subscription = db.get_subscription(USER_ID)
            snapshots.append((subscription["started_at"], subscription["expires_at"]))
    assert snapshots[0] == snapshots[1]


def test_pack_price_applies_additive_discount_then_surcharge(app):
    packs = app.bot_main.packs
    pack = packs.PACKS[0]
    expected_price = round(pack["retail_total"] * 0.85) + 400
    assert packs.price_for(pack["id"]) == expected_price


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Displayed savings percent excludes the surcharge")
def test_pack_displayed_discount_matches_final_price(app):
    main = app.bot_main
    packs = main.packs
    pack = packs.PACKS[0]
    final_price = packs.price_for(pack["id"])
    effective_percent = round(100 * (pack["retail_total"] - final_price) / pack["retail_total"])
    assert f"(−{effective_percent}%)" in main._pack_detail_text(pack, tier_id=None)


@pytest.mark.parametrize("user_id, allowed", [(USER_ID, True), (INVITEE_ID, False)])
def test_stats_requires_admin_in_private_chat(app, user_id, allowed):
    main = app.bot_main
    main.handle_stats(message(user_id))
    if allowed:
        main.bot.send_message.assert_called_once()
        assert main.bot.send_message.call_args.args[0] == user_id
    else:
        main.bot.send_message.assert_not_called()


def test_monthly_pack_can_be_claimed_once_per_month(app, monkeypatch):
    db = app.bot_main.pack4_db
    month = Mock(return_value="2026-01")
    monkeypatch.setattr(db, "current_month_key", month)
    assert db.claim(USER_ID) is True
    assert db.claim(USER_ID) is False
    month.return_value = "2026-02"
    assert db.claim(USER_ID) is True


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Concurrent insert raises IntegrityError")
def test_concurrent_monthly_claim_returns_one_success_and_one_refusal(app, monkeypatch):
    db = app.bot_main.pack4_db
    original_has_claimed = db.has_claimed
    both_checked = Barrier(2, timeout=5)

    def synchronized_check(user_id):
        claimed = original_has_claimed(user_id)
        both_checked.wait()
        return claimed

    def claim():
        try:
            return db.claim(USER_ID)
        except sqlite3.IntegrityError:
            return "integrity error"

    monkeypatch.setattr(db, "current_month_key", lambda: "2026-01")
    monkeypatch.setattr(db, "has_claimed", synchronized_check)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(claim) for _ in range(2)]
        outcomes = [attempt.result() for attempt in attempts]

    if not original_has_claimed(USER_ID):
        pytest.fail("The winning claim was not persisted")
    assert outcomes.count(True) == outcomes.count(False) == 1
