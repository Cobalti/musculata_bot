from datetime import datetime, timedelta
from itertools import count
from unittest.mock import Mock

import pytest
import requests


@pytest.fixture
def journey(app, monkeypatch):
    main = app.bot_main
    client = app.app.test_client()
    ids = count(500)
    monkeypatch.setattr(main.state, "_menu_message", {})
    monkeypatch.setattr(main.state, "_content_message", {})
    monkeypatch.setattr(main.bot, "answer_callback_query", Mock())
    main.bot.send_message.return_value.message_id = 42
    for action in ("send_message_with_emoji", "edit_message_with_emoji", "send_photo_with_emoji"):
        monkeypatch.setattr(main.emoji_ui, action, Mock(return_value={"ok": True, "result": {"message_id": 7}}))

    def telegram(text=None, *, click=None, payment=None, query=None, user=202, repeat=False):
        uid = next(ids)
        sender = {"id": user, "is_bot": False, "first_name": "Test", "username": "buyer"}
        msg = {"chat": {"id": user, "type": "private"}, "from": sender, "date": 1700000000, "message_id": uid}
        if click:
            msg["text"] = "Menu"
            body = {"callback_query": {"id": str(uid), "from": sender, "data": click,
                                       "message": msg, "chat_instance": "123"}}
        elif query:
            body = {"pre_checkout_query": {"id": str(uid), "from": sender, **query}}
        else:
            msg.update({"successful_payment": payment} if payment else {"text": text})
            body = {"message": msg}
        for _ in range(2 if repeat else 1):
            res = client.post("/telegram-webhook", json={"update_id": uid, **body},
                              headers={"X-Telegram-Bot-Api-Secret-Token": "test-telegram-secret"})
            assert res.status_code == 200

    def paid(**data):
        return client.post("/webhook/payment-success", json={"telegram_id": 202, **data},
                           headers={"X-WP-Secret": "test-site-secret"}).status_code

    return main, telegram, paid


def test_consent_revoke_and_return(journey):
    main, tg, _ = journey
    tg("/start")
    prompt = main.emoji_ui.send_message_with_emoji.call_args
    assert prompt.args[1] == main.CONSENT_TEXT
    action = prompt.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    tg(click="wc_add:105:0:-1")
    assert not main.cart.get_cart(202)
    tg(click=action, repeat=True)
    assert main.consent_db.has_consent(202) and main.state.get_menu(202)
    tg(click="settings:revoke_do")
    assert not main.consent_db.has_consent(202)
    tg("/start")
    tg(click=action)
    assert main.consent_db.count_users() == 1
    tg(main.keyboards.BTN_CATALOG)
    assert "wc_cat:" in str(main.emoji_ui.send_message_with_emoji.call_args.kwargs)


def test_cart_quantity_after_telegram_timeout(journey, monkeypatch):
    main, tg, _ = journey
    tg("/start")
    tg(click="consent_accept")
    monkeypatch.setattr(requests, "post", Mock(side_effect=requests.Timeout))
    tg(click="wc_add:105:0:-1", repeat=True)
    assert main.cart.get_cart(202) == {105: 1}


def test_catalog_outage_and_checkout_recovery(journey, monkeypatch):
    import integrations
    import products
    main, tg, _ = journey
    monkeypatch.setattr(integrations, "X_BOT_TOKEN", "fixture")
    post = Mock(return_value=Mock(is_redirect=False, json=Mock(return_value={
        "order_id": 88, "checkout_url": "https://shop.invalid/88",
    })))
    monkeypatch.setattr(requests, "post", post)
    tg("/start")
    tg(click="consent_accept")
    tg(click="wc_add:105:0:-1")
    action = main.keyboards.cart_keyboard_dict(202)["inline_keyboard"][-1][0]["callback_data"]
    post.reset_mock()
    version = products.current().version
    with monkeypatch.context() as offline:
        offline.setattr(requests.Session, "get", Mock(side_effect=requests.Timeout))
        tg(click=action)
        post.assert_not_called()
        key, items = main.orders_db.pending_checkout(202)
        main.cart._carts.clear()
        main.cart._checkouts.clear()
        monkeypatch.setattr(products, "_cached", None)
        assert products.current().version == version
        assert main.cart.get_cart(202) == items == {105: 1}
    tg(click=action)
    post.assert_called_once()
    assert post.call_args.kwargs["json"]["request_id"] == key
    assert main.orders_db.pending_checkout(202) is None


def test_cart_to_paid_stats(journey, shop, monkeypatch):
    import integrations
    main, tg, paid = journey
    monkeypatch.setattr(integrations, "X_BOT_TOKEN", "fixture")
    post = Mock(return_value=Mock(is_redirect=False, json=Mock(return_value={
        "order_id": 71, "checkout_url": "https://shop.invalid/71",
    })))
    monkeypatch.setattr(requests, "post", post)
    tg("/start")
    tg(click="consent_accept")
    tg(main.keyboards.BTN_CATALOG)
    ui = main.emoji_ui

    def first(method):
        return method.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]

    tg(click=first(ui.send_message_with_emoji))
    tg(click=first(ui.edit_message_with_emoji))
    add = first(ui.send_photo_with_emoji)
    tg(click=add, repeat=True)
    tg(click=add)
    assert main.cart.get_cart(202) == {1: 2}
    tg(main.keyboards.BTN_CART)
    tg(click=first(ui.send_message_with_emoji))
    assert not main.cart.get_cart(202)
    tg(click="wc_add:105:0:-1")
    tg(main.keyboards.BTN_CART)

    def checkout():
        return ui.send_message_with_emoji.call_args.kwargs["reply_markup"]["inline_keyboard"][-1][0]["callback_data"]

    old = checkout()
    post.reset_mock()
    shop.public[1]["is_in_stock"] = False
    tg(click=old)
    assert main.cart.get_cart(202) == {105: 1}
    shop.public[1]["is_in_stock"] = True
    shop.public[1]["prices"]["price"] = "100000"
    shop.private[1]["price"] = "1000"
    tg(click=old)
    post.assert_not_called()
    assert checkout() != old
    tg(click=checkout(), repeat=True)
    post.assert_called_once()
    body = post.call_args.kwargs["json"]
    assert body["items"] == [105] and body["promotions"] == "TELEGRAM10"
    assert not main.cart.get_cart(202)
    for _ in range(2):
        assert paid(order_id=71, total="900.00") == 200
    assert paid(order_id=71, total=1000) == 409
    assert main.orders_db.get_stats()["revenue"] == 900
    main.bot.send_message.reset_mock()
    tg("/stats")
    main.bot.send_message.assert_not_called()
    tg("/stats", user=101)
    assert "Оплачено: 1" in main.bot.send_message.call_args.args[1]
    assert "900" in main.bot.send_message.call_args.args[1]


def test_invite_invoice_freeze_renew(journey, monkeypatch):
    main, tg, paid = journey
    db = main.subscriptions_db
    monkeypatch.setattr(main.oath_sync, "send_freeze_update", Mock())
    db.activate_subscription(101, tier_id=20001)

    def expiry(user):
        return datetime.fromisoformat(db.get_subscription(user)["expires_at"])

    before = expiry(101)
    tg("/start 101", repeat=True)
    tg(click="consent_accept")
    tg(click="tier_pay:20001")
    invoice = main.bot.send_invoice.call_args.kwargs
    fields = dict(invoice_payload=invoice["invoice_payload"], currency=invoice["currency"],
                  total_amount=invoice["prices"][0].amount)
    assert fields["total_amount"] == 950400
    tg(query=fields)
    assert main.bot.answer_pre_checkout_query.call_args.kwargs["ok"]
    payment = dict(**fields, telegram_payment_charge_id="charge", provider_payment_charge_id="provider")
    tg(payment=payment, repeat=True)
    tg(payment=payment)
    assert db.has_active_subscription(202)
    assert expiry(101) == before + timedelta(days=30)
    assert main.referrals_db.count_converted(101) == 1
    end = expiry(202)
    tg(click="freeze_do:7", repeat=True)
    assert db.is_frozen(202) and not db.has_active_subscription(202)
    assert expiry(202) == end + timedelta(days=7)
    monkeypatch.setattr(db, "_now", Mock(return_value=datetime.fromisoformat(db.get_subscription(202)["frozen_until"])))
    assert db.has_active_subscription(202)
    for _ in range(2):
        assert paid(order_id=78, type="subscription", tier_id=20001, total=11880) == 200
    assert expiry(202) == end + timedelta(days=372)
    assert expiry(101) == before + timedelta(days=30)
