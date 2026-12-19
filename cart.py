"""Корзины хранятся в памяти процесса. Скидка на сундуки зависит от уровня членства."""

from dataclasses import dataclass
from hashlib import sha256
from html import escape
from threading import Lock

import products
import packs
import orders_db

# {user_id: {item_id: qty}}
_carts: dict[int, dict[int, int]] = {}


@dataclass
class Checkout:
    request_id: str
    receipt: dict | None = None


_checkouts: dict[int, Checkout] = {}
_checkout_guard = Lock()
_checking_out: set[int] = set()


def begin_checkout(user_id: int, callback_id: str) -> Checkout | None:
    with _checkout_guard:
        if user_id in _checking_out:
            return None
        items = get_cart(user_id)
        checkout = _checkouts.get(user_id)
        if checkout is None:
            request_id = f"order-tg-{callback_id}"
            if items:
                request_id = orders_db.reserve_checkout(user_id, request_id, items)
            checkout = Checkout(request_id)
            _checkouts[user_id] = checkout
        _checking_out.add(user_id)
        return checkout


def end_checkout(user_id: int):
    with _checkout_guard:
        _checking_out.discard(user_id)


def get_cart(user_id: int) -> dict[int, int]:
    if user_id not in _carts:
        saved = orders_db.pending_checkout(user_id)
        if saved:
            request_id, items = saved
            _checkouts[user_id] = Checkout(request_id)
            _carts[user_id] = items
    return _carts.setdefault(user_id, {})


def _discard_checkout(user_id: int):
    checkout = _checkouts.get(user_id)
    if checkout:
        orders_db.discard_checkout(user_id, checkout.request_id)
        _checkouts.pop(user_id, None)


def add_item(user_id: int, item_id: int, qty: int = 1):
    cart = get_cart(user_id)
    _discard_checkout(user_id)
    cart[item_id] = cart.get(item_id, 0) + qty


def remove_item(user_id: int, item_id: int):
    cart = get_cart(user_id)
    if item_id in cart:
        _discard_checkout(user_id)
        cart.pop(item_id)


def clear_cart(user_id: int):
    _discard_checkout(user_id)
    _carts[user_id] = {}


def _tier_of(user_id: int) -> int | None:
    """Возвращает уровень, по которому рассчитывается скидка на сундуки."""
    import subscriptions_db
    return subscriptions_db.get_active_tier_id(user_id)


def lookup(item_id: int, tier_id: int | None = None, catalog=None) -> dict | None:
    """Единый поиск позиции: сначала обычные товары, потом паки."""
    if packs.is_pack_id(item_id):
        return packs.pack_as_cart_item(item_id, tier_id)
    return (catalog or products.current()).items.get(item_id)


def quote_id(items, tier, catalog):
    lines = []
    for pid, qty in sorted(items.items()):
        item = lookup(pid, tier, catalog)
        target = catalog.packs.get(pid, {}).get("id") if packs.is_pack_id(pid) else pid
        lines.append((pid, target, qty, str(item["price"]) if item else None))
    return sha256(repr(lines).encode()).hexdigest()[:16]


def order_items(items, catalog):
    result = []
    for pid, qty in items.items():
        if pid <= 0 or type(qty) is not int or qty <= 0:
            raise ValueError("Invalid or legacy cart")
        if packs.is_pack_id(pid):
            target = catalog.packs[pid]["id"]
        else:
            row = catalog.items[pid]
            if not row["verified"] or not products.valid_quantity(row, qty):
                raise ValueError("Product unavailable")
            target = pid
        result.extend([target] * qty)
    return result


def cart_total(user_id: int) -> int:
    tier_id = _tier_of(user_id)
    catalog = products.current()
    total = 0
    for item_id, qty in get_cart(user_id).items():
        item = lookup(item_id, tier_id, catalog)
        if item and (packs.is_pack_id(item_id) or products.valid_quantity(item, qty)):
            total += item["price"] * qty
    return total


def cart_text(user_id: int, catalog=None) -> str:
    """HTML-текст корзины с кастомными эмодзи."""
    import emoji_ids as _e

    _sword = f'<tg-emoji emoji-id="{_e.SWORD}">⚔️</tg-emoji>'
    _shield = f'<tg-emoji emoji-id="{_e.SHIELD}">🛡</tg-emoji>'
    _diamond = f'<tg-emoji emoji-id="{_e.DIAMOND}">💎</tg-emoji>'

    catalog = catalog or products.current()
    cart = get_cart(user_id)
    if not cart:
        return (
            f"{_shield} <b>Оружейная пуста, соратник.</b>\n"
            "Загляни в каталог, чтобы собрать снаряжение."
        )

    tier_id = _tier_of(user_id)
    lines = [f"{_shield} <b>Твоя оружейная:</b>\n"]
    total = 0
    for item_id, qty in cart.items():
        item = lookup(item_id, tier_id, catalog)
        if not item:
            lines.append(f"{_shield} Позиция №{abs(item_id)} · {qty} шт. Выбери товар заново в каталоге.")
            continue
        pack = packs.get_pack(item_id)
        icon = _shield if pack else _sword
        if not pack and not item["stock"]:
            lines.append(f"{icon} {escape(item['name'])} · нет в наличии")
            continue
        if not pack and not products.valid_quantity(item, qty):
            lines.append(f"{icon} {escape(item['name'])} · {qty} шт. недоступно. Убери и добавь заново.")
            continue
        line_total = item["price"] * qty
        total += line_total
        lines.append(
            f"{icon} {escape(item['name'])}: {qty} шт. × {item['price']} ₽ = <b>{line_total} ₽</b>"
        )
        if pack:
            savings = pack["retail_total"] * qty - line_total
            percent = packs.total_discount_percent(item_id, tier_id)
            lines.append(f"    <i>Экономия: {savings} ₽ (−{percent}%)</i>")

    lines.append(f"\n{_diamond} <b>Итого: {total} ₽</b>")
    if any(not packs.is_pack_id(pid) for pid in cart) and not any(packs.is_pack_id(pid) for pid in cart):
        lines.append("<i>Магазин проверит промокод TELEGRAM10 при оформлении.</i>")
    return "\n".join(lines)
