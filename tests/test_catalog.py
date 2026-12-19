from contextlib import closing
from decimal import Decimal
from io import BytesIO
import json
import os
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest
import requests

import catalog_photos
import catalog_sync
import products


def callback(data, user=101, click="abc"):
    return SimpleNamespace(
        id=click, data=data, from_user=SimpleNamespace(id=user, username="tester"),
        message=SimpleNamespace(chat=SimpleNamespace(id=user, type="private"), message_id=9),
    )


@pytest.fixture
def buyer(app, monkeypatch):
    main = app.bot_main
    main.consent_db.give_consent(101)
    monkeypatch.setattr(main, "safe_answer_callback_query", Mock())
    monkeypatch.setattr(main, "show_content", Mock())
    monkeypatch.setattr(main, "edit_or_resend", Mock())
    monkeypatch.setattr(main.state, "set_content", Mock())
    monkeypatch.setattr(main.emoji_ui, "send_message_with_emoji",
                        Mock(return_value={"ok": True, "result": {"message_id": 41}}))
    monkeypatch.setattr(main, "create_order", Mock(return_value={
        "order_id": 17, "checkout_url": "https://shop.invalid/checkout", "status": "success",
    }))
    return main


def checkout(main):
    return main.keyboards.cart_keyboard_dict(101)["inline_keyboard"][-1][0]["callback_data"]


@pytest.mark.parametrize("custom", ["0", "1"])
def test_catalog_to_checkout(buyer, shop, monkeypatch, custom):
    main = buyer
    monkeypatch.setenv("MUSCULATA_CUSTOM_EMOJI", custom)
    shop.public[1].update(name="A & B", short_description="<p>Info &amp; usage</p>",
                          brands=[{"name": "Brand"}], categories=[{"id": 13, "name": "Sport"}])
    shop.sync()
    photo = Mock(return_value={"ok": True, "result": {"message_id": 3}})
    monkeypatch.setattr(main.emoji_ui, "send_photo_with_emoji", photo)
    monkeypatch.setattr(requests, "post", Mock())
    main.handle_catalog_button(SimpleNamespace(
        from_user=callback("").from_user, chat=callback("").message.chat, message_id=4))
    categories = main.show_content.call_args.kwargs["reply_markup"]["inline_keyboard"]
    category = next(row[0] for row in categories if row[0]["text"] == "📜 Sport")
    main.handle_category_page(callback(category["callback_data"]))
    view = main.edit_or_resend.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
    assert view["text"] == "⚔️ A & B" and "icon_custom_emoji_id" not in view
    main.handle_view_product(callback(view["callback_data"]))
    caption = photo.call_args.kwargs["caption_html"]
    assert "A &amp; B" in caption and "Brand" in caption and "Info &amp; usage" in caption
    add = photo.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
    for _ in range(2):
        main.handle_add_to_cart(callback(add["callback_data"]))
    assert main.cart.cart_total(101) == 2400
    main.handle_cart_button(SimpleNamespace(from_user=callback("").from_user,
                                            chat=callback("").message.chat, message_id=5))
    assert "2400" in main.show_content.call_args.args[2]
    main.handle_checkout(callback(checkout(main)))
    main.create_order.assert_called_once_with(telegram_id=101, items=[105, 105],
                                              promotions="TELEGRAM10", request_id="order-tg-abc")
    assert not main.cart.get_cart(101)
    assert main.orders_db.get_user_orders(101)[0]["site_order_id"] == 17


@pytest.mark.parametrize("custom", [False, True])
def test_emoji_payloads_and_catalog_refresh(buyer, shop, monkeypatch, custom):
    main = buyer
    monkeypatch.delenv("MUSCULATA_CUSTOM_EMOJI", raising=False)
    if custom:
        monkeypatch.setenv("MUSCULATA_CUSTOM_EMOJI", "1")
    shop.public[1]["categories"] = [{"id": 279, "name": "Цинк"}]
    shop.sync()
    post = Mock(return_value=Mock(json=Mock(return_value={"ok": True, "result": {"message_id": 1}})))
    monkeypatch.setattr(requests, "post", post)

    def check(button, action, icon, plain):
        assert button["callback_data"] == action
        if custom:
            assert button["icon_custom_emoji_id"] == icon
            assert not button["text"].startswith(plain)
        else:
            assert "icon_custom_emoji_id" not in button
            assert button["text"].startswith(plain + " ")

    categories = main.keyboards.categories_keyboard_dict()["inline_keyboard"]
    zinc = next(row[0] for row in categories if row[0]["callback_data"] == "wc_cat:279:0")
    check(zinc, "wc_cat:279:0", main.emoji_ids.DROP, "💧")
    main.handle_category_page(callback("wc_cat:279:0"))
    button = main.edit_or_resend.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
    check(button, "wc_view:105:0:279", main.emoji_ids.SWORD, "⚔️")
    main.handle_view_product(callback(button["callback_data"]))
    data = post.call_args.kwargs["data"]
    assert data["parse_mode"] == "HTML"
    assert ("<tg-emoji" in data["caption"]) == custom
    assert "⚔️" in data["caption"] and "💎" in data["caption"]
    add = json.loads(data["reply_markup"])["inline_keyboard"][0][0]
    check(add, "wc_add:105:0:279", main.emoji_ids.SWORD, "⚔️")
    main.handle_add_to_cart(callback(add["callback_data"]))
    updated = post.call_args.kwargs["json"]["reply_markup"]["inline_keyboard"][0][0]
    check(updated, "wc_add:105:0:279", main.emoji_ids.DIAMOND, "💎")
    assert ("<tg-emoji" in main.cart.cart_text(101)) == custom
    quote = checkout(main)
    shop.public[1]["categories"][0]["name"] = "Новое название"
    shop.sync()
    assert checkout(main) == quote
    assert main.emoji_ids.category_icon(279, "Новое название") == main.emoji_ids.DROP
    assert main.emoji_ids.category_icon(999, "  КРЕАТИН В ПОРОШКЕ  ") == main.emoji_ids.DIAMOND
    main.handle_remove_item(callback("remove:105"))
    assert not main.cart.get_cart(101)


def test_price_change_requires_confirmation(buyer, shop):
    buyer.cart.add_item(101, 105)
    old = checkout(buyer)
    shop.public[1]["prices"]["price"] = "79995"
    shop.private[1]["price"] = "799.95"
    buyer.handle_checkout(callback(old))
    buyer.create_order.assert_not_called()
    assert buyer.cart.cart_total(101) == Decimal("799.95")
    assert "799.95" in buyer.show_content.call_args.args[2]
    buyer.handle_checkout(callback(checkout(buyer), click="confirmed"))
    buyer.create_order.assert_called_once()


@pytest.mark.parametrize("reason", ["missing", "role", "sku", "price", "public", "private", "single", "timeout"])
def test_mismatch_and_unavailable_block_checkout(buyer, shop, reason, monkeypatch):
    buyer.cart.add_item(101, 105, 2)
    action = checkout(buyer)
    if reason == "missing":
        shop.private.pop(1)
    if reason == "role":
        shop.private[1]["role"] = "tier"
    if reason == "sku":
        shop.private[1]["sku"] = "changed"
    if reason == "price":
        shop.private[1]["price"] = "1201.00"
    if reason == "public":
        shop.public[1]["is_in_stock"] = False
    if reason == "private":
        shop.private[1]["orderable"] = False
    if reason == "single":
        shop.public[1]["sold_individually"] = True
    if reason == "timeout":
        monkeypatch.setattr(requests.Session, "get", Mock(side_effect=requests.Timeout))
    buyer.handle_checkout(callback(action))
    buyer.create_order.assert_not_called()
    assert buyer.cart.get_cart(101) == {105: 2}


def test_public_only_can_browse_without_creating_orders(buyer, monkeypatch):
    monkeypatch.delenv("X_BOT_TOKEN")
    monkeypatch.setattr(products, "DB_PATH", products.DB_PATH.with_name("public.db"))
    result = catalog_sync.refresh()
    assert result.items[105]["stock"] and not result.items[105]["verified"]
    buyer.cart.add_item(101, 105)
    buyer.handle_checkout(callback(checkout(buyer)))
    buyer.create_order.assert_not_called()


def test_pack_mapping_and_discount_preserved(buyer, shop, monkeypatch):
    pack = buyer.packs.PACKS[0]["id"]
    buyer.cart.add_item(101, pack)
    buyer.cart.add_item(101, 105)
    buyer.handle_checkout(callback(checkout(buyer)))
    buyer.create_order.assert_not_called()
    monkeypatch.setenv("MUSCULATA_PACK_IDS", json.dumps({pack: 888}))
    shop.private.append(dict(id=888, role="pack", stock_status="instock", orderable=True,
                             price=str(buyer.packs.price_for(pack))))
    shop.sync()
    buyer.subscriptions_db.activate_subscription(101, tier_id=20001)
    assert buyer.cart.cart_total(101) == 1200 + buyer.packs.price_for(pack, 20001)
    buyer.handle_checkout(callback(checkout(buyer)))
    assert buyer.create_order.call_args.kwargs["items"] == [888, 105]
    assert buyer.create_order.call_args.kwargs["promotions"] is None


def test_untrusted_legacy_checkout_is_not_relabelled(buyer):
    db = buyer.orders_db
    with db._connect() as conn:
        conn.execute("DROP TABLE pending_checkouts")
        conn.execute("CREATE TABLE pending_checkouts(telegram_id INTEGER PRIMARY KEY, request_id TEXT, cart_json TEXT)")
        conn.execute("INSERT INTO pending_checkouts VALUES(101, 'old', '[[1,2]]')")
    db._init_db()
    db._init_db()
    assert buyer.cart.get_cart(101) == {-1: 2}
    buyer.handle_checkout(callback("checkout"))
    buyer.create_order.assert_not_called()
    assert db.pending_checkout(101) == ("old", {-1: 2})
    assert "№1" in buyer.cart.cart_text(101)
    buyer.cart.remove_item(101, -1)
    assert not buyer.cart.get_cart(101)


def test_added_and_removed_items_update_without_restart(app, shop):
    index = app.bot_main.PRODUCTS_BY_ID
    shop.public.append(dict(shop.public[1], id=777))
    shop.private.append(dict(shop.private[1], id=777))
    shop.sync()
    assert index[777]["verified"]
    shop.public.pop()
    shop.sync()
    assert 777 not in index


@pytest.mark.parametrize("fault", ["empty", "currency", "duplicate", "bad_price", "timeout"])
def test_failed_sync_keeps_valid_snapshot(app, shop, fault, monkeypatch):
    before = products.current()
    if fault == "empty":
        shop.public.clear()
    if fault == "currency":
        shop.public[0]["prices"]["currency_code"] = "USD"
    if fault == "duplicate":
        shop.public.append(shop.public[0])
    if fault == "bad_price":
        shop.public[0]["prices"]["price"] = "NaN"
    if fault == "timeout":
        monkeypatch.setattr(requests.Session, "get", Mock(side_effect=requests.Timeout))
    with pytest.raises((ValueError, requests.Timeout)):
        shop.sync()
    assert products.current().version == before.version


def test_new_process_reads_snapshot_without_json(app, tmp_path):
    env = dict(os.environ, MUSCULATA_DATA_DIR=str(tmp_path), PYTHONPATH=os.getcwd())
    script = "import products; assert products.current().items[105]['kopeks']==120000"
    subprocess.run([sys.executable, "-B", "-c", script], cwd=tmp_path, env=env, check=True, timeout=10)


def test_multiple_pages_and_private_header():
    responses = []
    for page in [1, 2]:
        body = {"items": [{"id": page}], "total": 2, "total_pages": 2, "page": page}
        responses.append(SimpleNamespace(status_code=200, json=Mock(return_value=body)))
    session = Mock()
    session.get.side_effect = responses
    result = catalog_sync._pages(session, catalog_sync.PRIVATE, "test", time.monotonic() + 10)
    assert result == [{"id": 1}, {"id": 2}]
    assert all(not c.kwargs["allow_redirects"] for c in session.get.call_args_list)
    assert [c.kwargs["params"]["page"] for c in session.get.call_args_list] == [1, 2]


def _image_response(color, tag):
    buf = BytesIO()
    image = Image.new("RGBA", (40, 40))
    image.paste(color, (12, 12, 28, 28))
    image.save(buf, "PNG")
    response = Mock(status_code=200, headers={"Content-Type": "image/png", "ETag": tag})
    response.iter_content.return_value = [buf.getvalue()]
    return closing(response)


def test_refresh_same_url_replaces_telegram_photo(app, monkeypatch):
    get = Mock(side_effect=[_image_response("red", '"one"'), closing(Mock(status_code=304)),
                            _image_response("blue", '"two"'), requests.Timeout])
    monkeypatch.setattr(catalog_photos.requests, "get", get)
    product = {"photos": [catalog_sync.SITE + "/wp-content/uploads/item.png"]}
    catalog = SimpleNamespace(items={1: product, 2: product})
    sent = []

    def sender(photo):
        if isinstance(photo, str):
            sent.append(photo)
            return {"ok": True}
        with Image.open(photo) as image:
            assert min(image.getpixel((0, 0))) > 245
            sent.append(image.getpixel((20, 20)))
        return {"ok": True, "result": {"photo": [{"file_id": str(len(sent))}]}}

    for _ in range(4):
        assert catalog_photos.prefetch(catalog) == 1
        catalog_photos.send(product, "123", sender, None)
    assert get.call_args_list[1].kwargs["headers"] == {"If-None-Match": '"one"'}
    assert sent[0][0] > 240 and sent[1] == "1"
    assert sent[2][2] > 240 and sent[3] == "3"
    assert get.call_count == 4


def test_image_cache_upgrade_preserves_last_good_photo(app, monkeypatch):
    url = catalog_sync.SITE + "/wp-content/uploads/item.png"
    with closing(sqlite3.connect(products.DB_PATH)) as db, db:
        db.execute("CREATE TABLE image_cache(url TEXT PRIMARY KEY, jpeg BLOB, saved REAL)")
        db.execute("INSERT INTO image_cache VALUES (?, ?, ?)", (url, b"old", time.time()))
    get = Mock(side_effect=[requests.Timeout, _image_response((0, 0, 0, 0), "bad"),
                            _image_response("green", "new")])
    monkeypatch.setattr(catalog_photos.requests, "get", get)
    assert catalog_photos._photo(url) == b"old"
    assert catalog_photos._photo(url) == b"old"
    assert catalog_photos._photo(url).startswith(b"\xff\xd8")


def test_images_convert_and_cache_by_bot(app, monkeypatch):
    buf = BytesIO()
    Image.new("RGB", (20, 20)).save(buf, "WEBP")
    response = Mock(status_code=200, headers={"Content-Type": "image/webp"})
    response.iter_content.return_value = [buf.getvalue()]
    get = Mock(return_value=closing(response))
    monkeypatch.setattr(catalog_photos.requests, "get", get)
    sender = Mock(return_value={"ok": True, "result": {"photo": [{"file_id": "cached"}]}})
    product = {"photos": [catalog_sync.SITE + "/wp-content/uploads/photo.webp"]}
    catalog_photos.send(product, "123", sender, None)
    assert sender.call_args.args[0].name == "product.jpg"
    catalog_photos.send(product, "123", sender, None)
    sender.assert_called_with("cached")
    get.assert_called_once()
    with pytest.raises(ValueError):
        catalog_photos.download("https://outside.invalid/picture")


def test_variation_inherits_metadata_and_needs_matching_parent(shop):
    parent = dict(shop.public[1], type="variable", categories=[{"id": 8, "name": "Sport"}],
                  brands=[{"name": "Test"}], short_description="Parent")
    variation = dict(shop.public[2], type="variation", parent=105, categories=[])
    special = dict(shop.private[1], variations=[dict(shop.private[2], parent_id=105)])
    rows, _ = catalog_sync.normalize([parent, variation], [special])
    row, = rows
    assert row["verified"] and row["id"] == 107 and row["categories"] == [[8, "Sport"]]
    assert row["brand"] == "Test" and row["description"] == "Parent"
    special["variations"][0]["parent_id"] = 1
    with pytest.raises(ValueError):
        catalog_sync.normalize([parent, variation], [special])


def test_button_never_adds_removed_or_out_of_stock_item(buyer, shop):
    shop.public[1]["is_in_stock"] = False
    shop.sync()
    for pid in (105, 999):
        buyer.handle_add_to_cart(callback(f"wc_add:{pid}:0:-1"))
    assert not buyer.cart.get_cart(101)
    kb = buyer.keyboards.product_card_keyboard_dict(105, 0, -1, 101)
    assert kb["inline_keyboard"][0][0]["callback_data"] == "noop"


def test_failed_second_page_preserves_previous_snapshot(app, monkeypatch):
    snapshot = products.current()
    session = Mock()
    first = SimpleNamespace(status_code=200, json=lambda: [{"id": 5}],
                            headers={"X-WP-Total": "2", "X-WP-TotalPages": "2"})
    session.get.side_effect = [first, requests.Timeout]
    monkeypatch.setattr(requests, "Session", Mock(return_value=closing(session)))
    with pytest.raises(requests.Timeout):
        catalog_sync.refresh()
    assert products.current().version == snapshot.version


def test_slow_old_refresh_cannot_overwrite_new_snapshot(app, shop):
    old_started = time.time() - 10
    rows, links = catalog_sync.normalize(shop.public, shop.private)
    shop.public[0]["name"] = "New name"
    shop.sync()
    with pytest.raises(ValueError, match="Superseded"):
        products.publish(rows, links, old_started)
    assert products.current().items[1]["name"] == "New name"


def test_no_cart_mutation_on_unknown_pack(buyer):
    pack = buyer.packs.PACKS[0]["id"]
    buyer.handle_pack_add(callback(f"pack_add:{pack}"))
    assert buyer.cart.get_cart(101) == {}


def test_image_timeout_uses_placeholder(app, monkeypatch):
    monkeypatch.setattr(catalog_photos, "download", Mock(side_effect=requests.Timeout))
    product = {"photos": [catalog_sync.SITE + "/wp-content/uploads/item.webp"]}
    sender = Mock(return_value={"ok": True})
    catalog_photos.send(product, "123", sender, app.bot_main.PLACEHOLDER_IMAGE_PATH)
    assert str(sender.call_args.args[0].name).endswith("placeholder.png")


def test_ten_minute_worker_interval(monkeypatch, app):
    launch = Mock()
    monkeypatch.setattr(catalog_sync.threading, "Thread", launch)
    monkeypatch.setattr(catalog_photos, "prefetch", Mock())
    wait = Mock(side_effect=InterruptedError)
    monkeypatch.setattr(catalog_sync.time, "sleep", wait)
    catalog_sync.start()
    launch.return_value.start.assert_called_once()
    with pytest.raises(InterruptedError):
        launch.call_args.kwargs["target"]()
    assert 597 <= wait.call_args.args[0] <= 600


@pytest.mark.parametrize("with_snapshot", [False, True])
def test_auth_rejected_fails_closed(app, shop, with_snapshot, monkeypatch):
    prior = products.current()
    if not with_snapshot:
        monkeypatch.setattr(products, "DB_PATH", products.DB_PATH.with_name("fresh.db"))
    original = requests.Session.get

    def reject(session, url, **kwargs):
        if url == catalog_sync.PRIVATE:
            return SimpleNamespace(status_code=401)
        return original(session, url, **kwargs)

    monkeypatch.setattr(requests.Session, "get", reject)
    if with_snapshot:
        with pytest.raises(catalog_sync.CatalogAuthError):
            catalog_sync.refresh()
        assert products.current().version == prior.version
    else:
        snapshot = catalog_sync.refresh()
        assert snapshot.items and not any(p["verified"] for p in snapshot.items.values())
    with pytest.raises(catalog_sync.CatalogAuthError):
        catalog_sync.refresh(checkout=True)


def test_remaining_stock_checked_on_click_and_checkout(buyer, shop, monkeypatch):
    monkeypatch.setattr(requests, "post", Mock())
    shop.public[1]["add_to_cart"]["maximum"] = 2
    shop.sync()
    for _ in range(3):
        buyer.handle_add_to_cart(callback("wc_add:105:0:-1"))
    assert buyer.cart.get_cart(101) == {105: 2}
    action = checkout(buyer)
    shop.public[1]["add_to_cart"]["maximum"] = 1
    buyer.handle_checkout(callback(action))
    buyer.create_order.assert_not_called()
    assert buyer.cart.get_cart(101) == {105: 2}
    assert "недоступно" in buyer.cart.cart_text(101)
    assert buyer.cart.cart_total(101) == 0


def test_quantity_step_and_minimum(buyer, shop, monkeypatch):
    monkeypatch.setattr(requests, "post", Mock())
    shop.public[1]["add_to_cart"] = dict(minimum=4, maximum=7, multiple_of=2)
    shop.sync()
    for expected in [4, 6, 6]:
        buyer.handle_add_to_cart(callback("wc_add:105:0:-1"))
        assert buyer.cart.get_cart(101) == {105: expected}
    buyer.handle_checkout(callback(checkout(buyer)))
    assert buyer.create_order.call_args.kwargs["items"] == [105] * 6


def test_order_does_not_forward_token_on_redirect(app, monkeypatch):
    import integrations
    post = Mock(return_value=SimpleNamespace(is_redirect=True))
    monkeypatch.setattr(integrations, "X_BOT_TOKEN", "fixture")
    monkeypatch.setattr(requests, "post", post)
    assert integrations.create_order(101, [105])["status"] == "error"
    assert post.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("ids", [[105], [], [107], [105, 107]])
def test_formatted_sku_requires_unique_site_match(app, shop, monkeypatch, ids):
    shop.public[1]["sku"] = "code&#8212;123"
    shop.private[1]["sku"] = "code--123"
    original = requests.Session.get
    queries = []

    def get(session, url, **kwargs):
        if "sku" not in kwargs["params"]:
            return original(session, url, **kwargs)
        assert url == catalog_sync.PUBLIC and not kwargs["headers"]
        queries.append(kwargs["params"]["sku"])
        rows = [dict(shop.public[1], id=pid) for pid in ids]
        return SimpleNamespace(status_code=200, json=lambda: rows,
                               headers={"X-WP-Total": str(len(rows)), "X-WP-TotalPages": "1"})

    monkeypatch.setattr(requests.Session, "get", get)
    item = catalog_sync.refresh(checkout=True).items[105]
    assert queries == ["code--123"]
    assert item["verified"] == (ids == [105])
    assert item["sku"] == ("code--123" if ids == [105] else "code&#8212;123")
