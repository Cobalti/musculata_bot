"""Корзины хранятся в памяти процесса. Скидка на сундуки зависит от уровня членства."""

from dataclasses import dataclass
from threading import Lock

from products import PRODUCTS_BY_ID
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


def lookup(item_id: int, tier_id: int | None = None) -> dict | None:
    """Единый поиск позиции: сначала обычные товары, потом паки."""
    if packs.is_pack_id(item_id):
        return packs.pack_as_cart_item(item_id, tier_id)
    return PRODUCTS_BY_ID.get(item_id)


def cart_total(user_id: int) -> int:
    tier_id = _tier_of(user_id)
    total = 0
    for item_id, qty in get_cart(user_id).items():
        item = lookup(item_id, tier_id)
        if item:
            total += item["price"] * qty
    return total


def cart_text(user_id: int) -> str:
    """HTML-текст корзины с кастомными эмодзи."""
    import emoji_ids as _e

    _sword = f'<tg-emoji emoji-id="{_e.SWORD}">⚔️</tg-emoji>'
    _shield = f'<tg-emoji emoji-id="{_e.SHIELD}">🛡</tg-emoji>'
    _diamond = f'<tg-emoji emoji-id="{_e.DIAMOND}">💎</tg-emoji>'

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
        item = lookup(item_id, tier_id)
        if not item:
            continue
        pack = packs.get_pack(item_id)
        icon = _shield if pack else _sword
        line_total = item["price"] * qty
        total += line_total
        lines.append(
            f"{icon} {item['name']}: {qty} шт. × {item['price']} ₽ = <b>{line_total} ₽</b>"
        )
        if pack:
            savings = pack["retail_total"] * qty - line_total
            percent = packs.total_discount_percent(item_id, tier_id)
            lines.append(f"    <i>Экономия: {savings} ₽ (−{percent}%)</i>")

    lines.append(f"\n{_diamond} <b>Итого: {total} ₽</b>")
    return "\n".join(lines)
