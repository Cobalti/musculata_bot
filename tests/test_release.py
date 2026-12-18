from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


HEADERS = {"X-WP-Secret": "test-site-secret"}


def post(app, route, **fields):
    with app.app.test_client() as client:
        return client.post("/webhook/" + route, headers=HEADERS, json={"telegram_id": 101, **fields})


@pytest.mark.parametrize("price", ["0.01", "9504", "11879.99", "11880.01"])
def test_wrong_membership_amount_does_not_consume_order(app, price):
    main = app.bot_main
    db = main.subscriptions_db
    db.record_pending_subscription(101, 20001)
    fields = dict(order_id=7, type="subscription")
    assert post(app, "payment-success", total=price, **fields).status_code == 400
    assert db.get_subscription(101) is None
    main.order_access.grant_access.assert_not_called()
    assert post(app, "payment-success", total="11880.00", **fields).status_code == 200
    assert db.get_subscription(101)["tier_id"] == 20001


def test_order_amount_conflict(app):
    app.bot_main.orders_db.create_order_record(101, 7, None, [1])
    assert post(app, "payment-success", order_id=7, total=100).status_code == 200
    assert post(app, "payment-success", order_id=7, total=101).status_code == 409
    app.bot_main.bot.send_message.assert_called_once()


def test_checkout_retries_new_click_after_timeout(app, monkeypatch):
    main = app.bot_main
    main.consent_db.give_consent(101)
    monkeypatch.setattr(main.cart, "_carts", {101: {1: 1}})
    monkeypatch.setattr(main, "safe_answer_callback_query", Mock())
    monkeypatch.setattr(main, "show_content", Mock())
    create = Mock(return_value={"status": "error"})
    monkeypatch.setattr(main, "create_order", create)
    for click in ("first", "second"):
        main.handle_checkout(SimpleNamespace(
            id=click, from_user=SimpleNamespace(id=101, username="test"),
            message=SimpleNamespace(chat=SimpleNamespace(id=101, type="private"), message_id=1),
        ))
    assert [c.kwargs["request_id"] for c in create.call_args_list] == ["order-tg-first"] * 2
    main.cart.clear_cart(101)


def test_missing_items_selects_exact_order_once(app):
    db = app.bot_main.orders_db
    for order in (7, 8):
        db.create_order_record(101, order, None, [1, 2])
    assert post(app, "missing-items", missing_items=[1]).status_code == 409
    for _ in range(2):
        assert post(app, "missing-items", order_id=7, missing_items=[1]).status_code == 200
    assert {o["site_order_id"]: o["status"] for o in db.get_user_orders(101)} == {
        7: "missing_items", 8: "pending",
    }
    app.bot_main.bot.send_message.assert_called_once()


def test_subscription_renewal_and_freeze(app, monkeypatch):
    db = app.bot_main.subscriptions_db
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    clock = Mock(return_value=start)
    monkeypatch.setattr(db, "_now", clock)
    fields = dict(type="subscription", tier_id=20001, total=11880)
    assert post(app, "payment-success", order_id=7, **fields).status_code == 200
    assert db.has_active_subscription(101)
    assert not db.freeze_subscription(101, 31)["ok"]
    assert db.freeze_subscription(101, 30)["ok"]
    assert not db.freeze_subscription(101, 1)["ok"]
    assert not db.has_active_subscription(101)
    clock.return_value += timedelta(days=30)
    assert db.has_active_subscription(101)
    assert len(db.get_expired_freezes()) == 1
    assert post(app, "payment-success", order_id=8, **fields).status_code == 200
    sub = db.get_subscription(101)
    assert datetime.fromisoformat(sub["expires_at"]) == start + timedelta(days=760)
    assert datetime.fromisoformat(sub["started_at"]) == start
    clock.return_value = start + timedelta(days=760)
    assert not db.has_active_subscription(101)
    assert post(app, "payment-success", order_id=9, **fields).status_code == 200
    assert db.get_subscription(101)["started_at"] == clock.return_value.isoformat()


def test_freeze_is_atomic(app, monkeypatch):
    db = app.bot_main.subscriptions_db
    db.activate_subscription(101, tier_id=20001)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: db.freeze_subscription(101, 5), range(4)))
    assert sum(r["ok"] for r in results) == 1


def test_access_reconciliation_retries_partial_failure(app, monkeypatch):
    access = app.bot_main.order_access
    db = app.bot_main.subscriptions_db
    bot = Mock()
    monkeypatch.setattr(access, "ORDER_CHAT_ID", -1)
    monkeypatch.setattr(access, "ORDER_CHANNEL_ID", -2)
    clock = Mock(return_value=datetime(2026, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(db, "_now", clock)
    db.activate_subscription(101, tier_id=20001)
    bot.send_message.side_effect = TimeoutError
    access.reconcile_access(bot)
    assert not db.get_subscription(101)["access_granted"]
    bot.send_message.side_effect = None
    access.reconcile_access(bot)
    assert db.get_subscription(101)["access_granted"]
    db.freeze_subscription(101, 3)
    bot.unban_chat_member.side_effect = [TimeoutError, True]
    access.reconcile_access(bot)
    assert db.get_access_mismatches()
    assert all(c.kwargs == {"only_if_banned": False} for c in bot.unban_chat_member.call_args_list)
    bot.unban_chat_member.side_effect = None
    access.reconcile_access(bot)
    assert not db.get_subscription(101)["access_granted"]
    assert not access.grant_access(bot, 101)
    clock.return_value += timedelta(days=3)
    access.reconcile_access(bot)
    assert db.get_subscription(101)["access_granted"]
    clock.return_value += timedelta(days=365)
    access.reconcile_access(bot)
    assert not db.get_subscription(101)["access_granted"]
    assert not db.get_access_mismatches()


def test_frozen_member_cannot_buy_again(app, monkeypatch):
    main = app.bot_main
    main.consent_db.give_consent(101)
    main.subscriptions_db.activate_subscription(101, tier_id=20001)
    main.subscriptions_db.freeze_subscription(101, 1)
    monkeypatch.setattr(main, "safe_answer_callback_query", Mock())
    main.handle_tier_subscribe(SimpleNamespace(
        id="buy", data="tier_subscribe:20001", from_user=SimpleNamespace(id=101, username="u"),
        message=SimpleNamespace(chat=SimpleNamespace(id=101, type="private"), message_id=1),
    ))
    main.bot.send_invoice.assert_not_called()


def test_referral_concurrent_registration(app):
    refs = app.bot_main.referrals_db
    assert refs.register_referral(101, 101) == (False, "self_referral")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda ref: refs.register_referral(ref, 303), [101, 202]))
    assert sorted(results) == [(False, "already_has_referrer"), (True, "ok")]


def test_welcome_timeout_does_not_skip_referral(app):
    main = app.bot_main
    db = main.subscriptions_db
    db.activate_subscription(202, tier_id=20001)
    assert main.referrals_db.register_referral(202, 101)[0]
    tier = main.subscription_tiers.TIERS[0]
    main.payments.send_membership_invoice(main.bot, 101, 101, tier, discount_percent=20)
    invoice = main.bot.send_invoice.call_args.kwargs
    payment = SimpleNamespace(
        invoice_payload=invoice["invoice_payload"], currency="RUB", total_amount=950400,
        telegram_payment_charge_id="charge", provider_payment_charge_id="provider",
    )
    message = SimpleNamespace(chat=SimpleNamespace(id=101), from_user=SimpleNamespace(id=101, username="u"),
                              successful_payment=payment)
    main.bot.send_message.side_effect = [TimeoutError, None]
    main.handle_successful_payment(message)
    main.handle_successful_payment(message)
    assert main.referrals_db.count_converted(202) == 1
    main.oath_sync.send_renewed.assert_called_once()
    main.order_access.grant_access.assert_called_once()


def test_pack_admin_rejects_negative_price_without_replacing_data(app, monkeypatch):
    main = app.bot_main
    monkeypatch.setattr(main.state, "_awaiting_pack4_setup", set())
    m = SimpleNamespace(message_id=7, chat=SimpleNamespace(id=101, type="private"),
                        from_user=SimpleNamespace(id=101, username="admin"), text="A | Brand | 123")
    main.handle_setpack4_command(m)
    main.handle_pack4_setup_input(m)
    composition = main.pack4_db.get_current_composition()
    assert composition["items"][0]["price"] == 123
    m.text = "B | Brand | -10"
    main.handle_setpack4_command(m)
    main.handle_pack4_setup_input(m)
    assert main.pack4_db.get_current_composition() == composition


@pytest.mark.parametrize("param", ["0", "9999999999999999999999999"])
def test_invalid_referrer_id_ignored(app, param):
    main = app.bot_main
    main._handle_referral_start_param(SimpleNamespace(
        text="/start " + param, from_user=SimpleNamespace(id=101, username="u"),
    ))
    assert not main.referrals_db.has_pending_invitee_discount(101)
    main.bot.send_message.assert_not_called()


@pytest.mark.parametrize("fields, status", [
    ({"missing_items": "1"}, 400),
    ({"missing_items": ["<b>1</b>"]}, 400),
    ({"missing_items": [True]}, 400),
    ({"missing_items": [2]}, 404),
    ({"order_id": 8, "missing_items": [1]}, 404),
    ({"telegram_id": 202, "missing_items": [1]}, 404),
])
def test_bad_missing_items_leaves_order_untouched(app, fields, status):
    main = app.bot_main
    main.orders_db.create_order_record(101, 7, None, [1])
    assert post(app, "missing-items", **fields).status_code == status
    assert main.orders_db.get_user_orders(101)[0]["status"] == "pending"
    main.bot.send_message.assert_not_called()


def test_legacy_missing_items_concurrent_delivery(app):
    main = app.bot_main
    main.orders_db.create_order_record(101, 7, None, [1])
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: post(app, "missing-items", missing_items=["1"]), range(3)))
    assert all(r.status_code == 200 for r in results)
    main.bot.send_message.assert_called_once()
    assert post(app, "payment-success", order_id=7, total=100).status_code == 200
    assert main.orders_db.get_user_orders(101)[0]["status"] == "paid"


def test_cart_request_lifetime(app, monkeypatch):
    cart = app.bot_main.cart
    monkeypatch.setattr(cart, "_carts", {})
    cart.add_item(101, 1)
    first = cart.begin_checkout(101, "first")
    assert cart.begin_checkout(101, "parallel") is None
    cart.end_checkout(101)
    assert cart.begin_checkout(101, "retry") is first
    cart.end_checkout(101)
    cart.add_item(101, 2)
    assert cart.begin_checkout(101, "different") is not first
    cart.end_checkout(101)


@pytest.mark.parametrize("tier_id", [20001, 20002, 20003])
def test_site_discount_only_for_first_payment(app, tier_id):
    main = app.bot_main
    tier = main.subscription_tiers.get_tier(tier_id)
    main.referrals_db.register_referral(202, 101)
    data = dict(type="subscription", tier_id=tier_id, total=main.subscription_tiers.membership_price(tier, 20))
    for _ in range(2):
        assert post(app, "payment-success", order_id=1, **data).status_code == 200
    assert post(app, "payment-success", order_id=2, **data).status_code == 400
    main.order_access.grant_access.assert_called_once()


def test_old_invoice_after_freeze_rejected(app):
    main = app.bot_main
    tier = main.subscription_tiers.get_tier(20001)
    main.payments.send_membership_invoice(main.bot, 101, 101, tier)
    payload = main.bot.send_invoice.call_args.kwargs["invoice_payload"]
    main.subscriptions_db.activate_subscription(101, tier_id=20001)
    main.subscriptions_db.freeze_subscription(101, 5)
    main.handle_pre_checkout_query(SimpleNamespace(
        id="pay", from_user=SimpleNamespace(id=101), invoice_payload=payload,
        total_amount=1188000, currency="RUB",
    ))
    assert main.bot.answer_pre_checkout_query.call_args.kwargs["ok"] is False


def test_restart_after_checkout_timeout_keeps_quantity_and_key(app, monkeypatch):
    main = app.bot_main
    main.consent_db.give_consent(101)
    monkeypatch.setattr(main.cart, "_carts", {101: {105: 2, 107: 1}})
    monkeypatch.setattr(main, "safe_answer_callback_query", Mock())
    monkeypatch.setattr(main, "show_content", Mock())
    create = Mock(return_value={"status": "error"})
    monkeypatch.setattr(main, "create_order", create)
    for click in ("a", "b"):
        main.handle_checkout(SimpleNamespace(
            id=click, from_user=SimpleNamespace(id=101, username="test"),
            message=SimpleNamespace(chat=SimpleNamespace(id=101, type="private"), message_id=1),
        ))
        main.cart._carts.clear()
        main.cart._checkouts.clear()
        main.orders_db._init_db()
    assert [c.kwargs["items"] for c in create.call_args_list] == [[105, 105, 107]] * 2
    assert {c.kwargs["request_id"] for c in create.call_args_list} == {"order-tg-a"}


def test_site_replay_with_changed_fields_is_a_conflict(app):
    fields = dict(order_id=8, total="11880.00", type="subscription", tier_id=20001)
    assert post(app, "payment-success", **fields).status_code == 200
    app.bot_main.subscriptions_db._init_db()
    for change in ({"telegram_id": 202}, {"total": 1}, {"tier_id": 20003}):
        assert post(app, "payment-success", **(fields | change)).status_code == 409
    assert post(app, "payment-success", **fields).status_code == 200
    app.bot_main.order_access.grant_access.assert_called_once()


def test_discount_only_once_before_referral_handoff(app):
    main = app.bot_main
    main.referrals_db.register_referral(202, 101)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda order: main.subscriptions_db.apply_site_subscription_payment(
            order, 101, 20001, 950400), [41, 42]))
    assert sorted(results) == ["applied", "wrong_amount"]


def test_duplicate_legacy_order_rows_cannot_both_be_paid(app):
    db = app.bot_main.orders_db
    db.create_order_record(101, 7, None, [1])
    with db._connect() as conn:
        conn.execute("INSERT INTO orders(telegram_id,site_order_id,created_at) VALUES(101,7,'old')")
    assert post(app, "payment-success", order_id=7, total=100).status_code == 409
    assert db.get_stats()["paid"] == 0


def test_legacy_paid_order_decimal_equivalence(app):
    db = app.bot_main.orders_db
    db.create_order_record(101, 7, None, [1])
    with db._connect() as conn:
        conn.execute("UPDATE orders SET status='paid',total='2500.00'")
    assert post(app, "payment-success", order_id=7, total="2500.00").status_code == 200
    app.bot_main.bot.send_message.assert_not_called()


def test_test_provider_is_redacted(monkeypatch):
    from redaction import redact_secrets
    monkeypatch.setenv("YOOKASSA_TEST_PROVIDER_TOKEN", "dummy:TEST:fixture")
    assert redact_secrets("error dummy:TEST:fixture") == "error [REDACTED]"


def test_old_missing_event_cannot_mark_newer_cart(app):
    db = app.bot_main.orders_db
    db.create_order_record(101, 1, None, [105, 107])
    assert post(app, "missing-items", missing_items=[105]).status_code == 200
    assert post(app, "payment-success", order_id=1, total=100).status_code == 200
    db.create_order_record(101, 2, None, [105, 108])
    assert post(app, "missing-items", missing_items=[105]).status_code == 409
    assert db.get_stats()["pending"] == 1


def test_non_ascii_secret_fails_closed(app):
    with app.app.test_client() as client:
        response = client.post("/webhook/payment-success", headers={"X-WP-Secret": "\xe9"}, json={})
    assert response.status_code == 401


def test_test_checkout_and_replay_stay_isolated(app, monkeypatch):
    sandbox = app.bot_main.payment_test
    monkeypatch.setattr(sandbox, "USER_ID", 101)
    monkeypatch.setattr(sandbox, "TOKEN", "123:TEST:dummy")
    headers = {"X-Telegram-Bot-Api-Secret-Token": "test-telegram-secret"}
    bot = app.bot_main.bot

    def send(uid, who, **fields):
        author = {"id": who, "is_bot": False, "first_name": "Test"}
        if "pre_checkout_query" in fields:
            fields["pre_checkout_query"]["from"] = author
        else:
            fields = {"message": {"from": author, "chat": {"id": who, "type": "private"},
                                  "message_id": uid, "date": 1700000000, **fields}}
        with app.app.test_client() as client:
            response = client.post("/telegram-webhook", headers=headers, json={"update_id": uid, **fields})
            assert response.status_code == 200
            return response.get_json()

    send(1, 202, text="/testpay")
    bot.send_invoice.assert_not_called()
    send(2, 101, text="/testpay")
    bot.send_invoice.assert_called_once()
    payment = dict(invoice_payload=bot.send_invoice.call_args.kwargs["invoice_payload"],
                   currency="RUB", total_amount=10000)
    query = dict(id="q", **payment)
    assert not send(3, 202, pre_checkout_query=query)["ok"]
    assert send(4, 101, pre_checkout_query=query)["ok"]
    monkeypatch.setattr(sandbox, "TOKEN", "")
    assert not send(5, 101, pre_checkout_query=query)["ok"]
    for uid in [6, 6, 7]:
        send(uid, 101, successful_payment=dict(**payment, telegram_payment_charge_id="c",
                                               provider_payment_charge_id="p"))
    bot.send_message.assert_called_once()
    assert app.bot_main.subscriptions_db.get_subscription(101) is None
    assert not app.bot_main.subscriptions_db.get_payment_oath_events()
    app.bot_main.order_access.grant_access.assert_not_called()
    with app.bot_main.subscriptions_db._connect() as conn:
        assert not conn.execute("SELECT 1 FROM legacy_telegram_payments").fetchone()


def test_recovery_in_new_processes(tmp_path):
    import os
    import subprocess
    import sys

    env = dict(os.environ, MUSCULATA_DATA_DIR=str(tmp_path), PYTHONUTF8="1")
    bootstrap = "import cart, orders_db as orders, subscriptions_db as db\n"

    def run(code):
        subprocess.run([sys.executable, "-B", "-c", bootstrap + code], check=True, env=env, timeout=15)

    run("""
cart.add_item(101, 105, 2)
assert cart.begin_checkout(101, "first").request_id == "order-tg-first"
assert db.claim_telegram_update(71, "first") == "claimed"
assert db.apply_site_subscription_payment(11, 101, 20001, 1188000) == "applied"
assert db.freeze_subscription(101, 5)["ok"]
assert db.claim_telegram_update(72, "first") == "claimed"
assert db.finish_telegram_update(72, "first", processed=True)
import os
os._exit(0)
""")
    run("""
assert cart.get_cart(101) == {105: 2}
assert cart.begin_checkout(101, "next").request_id == "order-tg-first"
cart.clear_cart(101)
assert db.claim_telegram_update(71, "next") == "busy"
assert db.claim_telegram_update(72, "next") == "processed"
before = db.get_subscription(101)
assert db.is_frozen(101)
assert db.apply_site_subscription_payment(11, 101, 20001, 1188000) == "duplicate"
assert db.get_subscription(101) == before
""")
    run("""
assert cart.get_cart(101) == {}
for module in (db, orders):
    with module._connect() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
""")


@pytest.mark.parametrize("code, description, expected", [
    (400, "Bad Request: query is too old and response timeout expired or query ID is invalid", 200),
    (429, "Too Many Requests", 500),
    (400, "Bad Request: different error", 500),
])
def test_precheckout_after_receiver_restart(app, code, description, expected):
    from telebot.apihelper import ApiTelegramException

    answer = app.bot_main.bot.answer_pre_checkout_query
    answer.side_effect = ApiTelegramException("answerPreCheckoutQuery", None, {
        "error_code": code, "description": description,
    })
    update = {"update_id": 41, "pre_checkout_query": {
        "id": "stale", "from": {"id": 101, "first_name": "Test", "is_bot": False},
        "currency": "RUB", "total_amount": 1000, "invoice_payload": "unknown",
    }}
    headers = {"X-Telegram-Bot-Api-Secret-Token": "test-telegram-secret"}
    with app.app.test_client() as client:
        for _ in range(2):
            assert client.post("/telegram-webhook", headers=headers, json=update).status_code == expected
    assert answer.call_count == (1 if expected == 200 else 2)
    assert app.bot_main.subscriptions_db.get_subscription(101) is None
