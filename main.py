import logging_setup  # noqa: F401  Настраивает логирование до других импортов.

import logging
import os
import telebot
from telebot import types
from datetime import datetime

from config import BOT_TOKEN, ADMIN_CHAT_ID, LOCAL_MODE
from html import escape
import catalog_photos
import catalog_sync
import products
from products import PRODUCTS_BY_ID
import keyboards
from keyboards import ALL_CATEGORIES
import cart
import state
import analytics
from legal import CONSENT_TEXT
from notifier import notify_admin
from errors import safe_handler
from integrations import create_order
import orders_db
import subscriptions_db
import subscription_tiers
import referrals_db
from referral_rewards import apply_referral_reward
import consent_db
import health_check
import pack4_db
import payments
import payment_test
from redaction import redact_secrets
import order_access
import oath_sync
import emoji_ui
import emoji_ids
import packs

logger = logging.getLogger("main")
# Вебхук ждёт обработку синхронно, прямой запуск использует polling.
bot = telebot.TeleBot(BOT_TOKEN, threaded=__name__ == "__main__", num_threads=16)

payment_test.register(bot)


def safe_answer_callback_query(call_id, text=None, show_alert=False):
    """Закрывает индикатор кнопки, не прерывая действие при ошибке Telegram."""
    try:
        bot.answer_callback_query(call_id, text, show_alert=show_alert)
    except Exception as e:
        logger.info("answer_callback_query не удался (не критично, продолжаем): %s", e)

# Общая фотография для карточек товаров.
PLACEHOLDER_IMAGE_PATH = os.path.join(os.path.dirname(__file__), "media", "placeholder.png")

# Кнопки меню прерывают ввод вопроса в поддержку.
MENU_BUTTON_TEXTS = {
    keyboards.BTN_CATALOG,
    keyboards.BTN_ORDER_SUBSCRIPTION,
    keyboards.BTN_CART,
    keyboards.BTN_INVITE,
    keyboards.BTN_ORDERS,
    keyboards.BTN_SETTINGS,
}


# ---------- Вспомогательные функции ----------

def delete_user_message(message):
    """Удаляет входящее сообщение, если Telegram это разрешает."""
    try:
        bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass


def show_content(chat_id, user_id, text, reply_markup=None, parse_mode=None):
    """Заменяет текущий экран, сохраняя нижнее меню."""
    old_id = state.get_content(user_id)
    if old_id:
        try:
            bot.delete_message(chat_id, old_id)
        except Exception:
            pass

    if isinstance(reply_markup, dict):
        # эмодзи-словарь → отправляем через прямой API
        result = emoji_ui.send_message_with_emoji(chat_id, text, reply_markup=reply_markup)
        if result.get("ok"):
            state.set_content(user_id, result["result"]["message_id"])
        return result

    msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
    state.set_content(user_id, msg.message_id)
    return msg


def edit_or_resend(chat_id, user_id, message_id, text, reply_markup=None):
    """Редактирует экран или отправляет его заново, например при переходе от фото к тексту."""
    result = emoji_ui.edit_message_with_emoji(chat_id, message_id, text, reply_markup=reply_markup)
    if result.get("ok"):
        return result

    try:
        bot.delete_message(chat_id, message_id)
    except Exception:
        pass
    sent = emoji_ui.send_message_with_emoji(chat_id, text, reply_markup=reply_markup)
    if sent.get("ok"):
        state.set_content(user_id, sent["result"]["message_id"])
    return sent


def _handle_referral_start_param(message):
    """Сохраняет приглашение, если новый пользователь пришёл по реферальной ссылке."""
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        return
    param = parts[1].strip()
    if not (1 <= len(param) <= 19 and param.isascii() and param.isdecimal()):
        return

    referrer_id = int(param)
    if not 0 < referrer_id < 2**63:
        return
    invitee_id = message.from_user.id

    if consent_db.has_consent(invitee_id):
        return

    success, reason = referrals_db.register_referral(referrer_id, invitee_id)
    if not success:
        logger.info(
            "Реферальная связь не создана (referrer=%s invitee=%s): %s",
            referrer_id, invitee_id, reason,
        )
        return

    analytics.log_event(invitee_id, message.from_user.username, "referral_registered", f"referrer={referrer_id}")

    _sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
    try:
        bot.send_message(
            referrer_id,
            f"{_sword} <b>По твоей ссылке пришёл новый соратник!</b>\n\n"
            f"Он получит скидку {referrals_db.INVITEE_DISCOUNT_PERCENT}% на первое вступление в Сообщество. "
            f"Приглашение засчитается после оплаты.",
            parse_mode="HTML",
        )
    except Exception:
        logger.warning("Не удалось уведомить пригласившего user_id=%s", referrer_id)


# ---------- Старт и согласие на обработку ПД ----------

def _send_welcome_menu(chat_id: int, user_id: int) -> None:
    menu_msg = bot.send_message(
        chat_id,
        f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji> <b>Приветствую, соратник!</b>\n\n'
        f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji> Здесь можно выбрать снаряжение и вступить в Сообщество.\n'
        f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji> Начни с меню внизу.',
        reply_markup=keyboards.main_menu(),
        parse_mode="HTML",
    )
    state.set_menu(user_id, menu_msg.message_id)


@bot.message_handler(commands=["start"])
@safe_handler(bot, require_consent=False)
def start_message(message):
    # Согласие и меню показываются только в личном чате.
    if getattr(message.chat, "type", "private") != "private":
        return

    user_id = message.from_user.id
    delete_user_message(message)
    state.clear_content(user_id)
    state.clear_awaiting_support(user_id)

    analytics.log_event(user_id, message.from_user.username, "start")

    _handle_referral_start_param(message)

    if not consent_db.has_consent(user_id):
        emoji_ui.send_message_with_emoji(
            message.chat.id, CONSENT_TEXT,
            reply_markup=keyboards.consent_keyboard_dict(),
        )
        return

    old_menu_id = state.get_menu(user_id)
    if old_menu_id:
        try:
            bot.delete_message(message.chat.id, old_menu_id)
        except Exception:
            pass

    _send_welcome_menu(message.chat.id, user_id)


@bot.callback_query_handler(func=lambda c: c.data == "consent_accept")
@safe_handler(bot, require_consent=False)
def handle_consent_accept(call):
    """Сохраняет согласие и при необходимости открывает меню."""
    user_id = call.from_user.id
    consent_db.give_consent(user_id)
    analytics.log_event(user_id, call.from_user.username, "consent_accepted")
    safe_answer_callback_query(call.id, "Принято ⚔")

    # Оставляем текст согласия в чате и убираем кнопку.
    _news = f'<tg-emoji emoji-id="{emoji_ids.NEWS}">🗞</tg-emoji>'
    emoji_ui.edit_message_with_emoji(
        call.message.chat.id, call.message.message_id,
        CONSENT_TEXT + f"\n\n{_news} <b>Согласие получено. Спасибо!</b>",
        reply_markup={"inline_keyboard": []},
    )

    if not state.get_menu(user_id):
        _send_welcome_menu(call.message.chat.id, user_id)


# ---------- Каталог: сначала выбор категории ----------

@bot.message_handler(func=lambda m: m.text == keyboards.BTN_CATALOG)
@safe_handler(bot)
def handle_catalog_button(message):
    delete_user_message(message)
    state.clear_awaiting_support(message.from_user.id)
    show_content(
        message.chat.id,
        message.from_user.id,
        f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji> Выбери категорию снаряжения:',
        reply_markup=keyboards.categories_keyboard_dict(),
        parse_mode="HTML",
    )


@bot.callback_query_handler(func=lambda c: c.data == "catlist")
@safe_handler(bot)
def handle_catlist(call):
    safe_answer_callback_query(call.id)
    emoji_ui.edit_message_with_emoji(
        call.message.chat.id,
        call.message.message_id,
        f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji> Выбери категорию снаряжения:',
        reply_markup=keyboards.categories_keyboard_dict(),
    )


# ---------- Военные Сундуки ----------


def _pack_intro_text(tier_id) -> str:
    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    _sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'

    lines = [
        f"{_shield} <b>Военные Сундуки</b>\n",
        f"{_sword} Готовые наборы снаряжения для разных целей.",
        f"{_diamond} Цены сундуков уже учитывают скидку от розницы и наценку {packs.PRICE_SURCHARGE} ₽.",
    ]

    discount = subscription_tiers.pack_discount_for(tier_id)
    if discount:
        tier = subscription_tiers.get_tier(tier_id)
        lines.append(
            f"\n{_diamond} <b>Твоё членство «{tier['name']}» даёт ещё "
            f"−{int(discount * 100)}% от розничной суммы</b>. Эта скидка уже учтена в ценах."
        )
    else:
        lines.append(
            f"\n{_shield} <i>Участники сообщества получают на сундуки "
            f"дополнительную скидку до 15% от розничной суммы.</i>"
        )

    lines.append("\nВыбери свой:")
    return "\n".join(lines)


@bot.callback_query_handler(func=lambda c: c.data == "packs_list")
@safe_handler(bot)
def handle_packs_list(call):
    """Открывает список сундуков из каталога."""
    safe_answer_callback_query(call.id)
    user_id = call.from_user.id
    tier_id = subscriptions_db.get_active_tier_id(user_id)
    analytics.log_event(user_id, call.from_user.username, "view_packs")

    text = _pack_intro_text(tier_id)
    kb = keyboards.packs_list_keyboard_dict(tier_id)
    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id, text, reply_markup=kb,
    )


def _pack_detail_text(pack: dict, tier_id) -> str:
    """Карточка сундука: состав, розница, цена, экономия, скидка за членство в сообществе."""
    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    _sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
    _scroll = f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji>'

    final_price = packs.price_for(pack["id"], tier_id)
    discount = subscription_tiers.pack_discount_for(tier_id)
    total_pct = packs.total_discount_percent(pack["id"], tier_id)

    lines = [
        f"{_shield} <b>Сундук «{pack['name']}»</b>",
        f"<i>{pack['tagline']}</i>",
        "",
        f"{_scroll} <b>Что внутри:</b>",
    ]
    for item in pack["items"]:
        lines.append(f"{_sword} {item['name']} <i>({item['brand']})</i>: {item['price']} ₽")

    lines += [
        "",
        f"Поштучно в рознице: <s>{pack['retail_total']} ₽</s>",
    ]

    savings = f"Экономия: <b>{pack['retail_total'] - final_price} ₽</b> (−{total_pct}%)"
    if discount:
        tier = subscription_tiers.get_tier(tier_id)
        lines += [
            f"{_diamond} <b>Твоя цена: {final_price} ₽</b> <i>(членство «{tier['name']}»)</i>",
            savings,
        ]
    else:
        member_price = min(packs.price_for(pack["id"], tier["id"]) for tier in subscription_tiers.TIERS)
        lines += [
            f"{_diamond} <b>Цена сундука: {final_price} ₽</b>",
            savings,
            "",
            f"{_shield} <i>Вступив в сообщество, этот сундук стоил бы "
            f"от {member_price} ₽.</i>",
        ]

    if pack.get("gift"):
        lines.append(f"\n{_diamond} <b>Бонус:</b> {pack['gift']}")

    return "\n".join(lines)


@bot.callback_query_handler(func=lambda c: c.data.startswith("pack:"))
@safe_handler(bot)
def handle_pack_detail(call):
    pack_id = int(call.data.split(":")[1])
    pack = packs.get_pack(pack_id)
    if not pack:
        safe_answer_callback_query(call.id, "Такого сундука нет")
        return

    safe_answer_callback_query(call.id)
    user_id = call.from_user.id
    tier_id = subscriptions_db.get_active_tier_id(user_id)
    analytics.log_event(user_id, call.from_user.username, "view_pack", pack["name"])

    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id,
        _pack_detail_text(pack, tier_id),
        reply_markup=keyboards.pack_detail_keyboard_dict(pack_id, user_id),
    )


@bot.callback_query_handler(func=lambda c: c.data.startswith("pack_add:"))
@safe_handler(bot)
def handle_pack_add(call):
    """Кладёт сундук в корзину. Членство для покупки не требуется."""
    pack_id = int(call.data.split(":")[1])
    pack = packs.get_pack(pack_id)
    if not pack:
        safe_answer_callback_query(call.id, "Такого сундука нет")
        return

    user_id = call.from_user.id
    if pack_id not in products.current().packs:
        safe_answer_callback_query(call.id, "Сундук временно недоступен")
        return
    cart.add_item(user_id, pack_id, qty=1)
    analytics.log_event(user_id, call.from_user.username, "pack_added", pack["name"])
    safe_answer_callback_query(call.id, f"Сундук «{pack['name']}» в корзине ⚔")

    # обновляем клавиатуру, чтобы показать счётчик в корзине
    if os.environ.get("MUSCULATA_TRANSIT") == "1":
        import telegram_transport as _rq
    else:
        import requests as _rq
    _rq.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageReplyMarkup",
        json={
            "chat_id": call.message.chat.id,
            "message_id": call.message.message_id,
            "reply_markup": keyboards.pack_detail_keyboard_dict(pack_id, user_id),
        },
        timeout=10,
    )


@bot.callback_query_handler(func=lambda c: c.data.startswith(("cat:", "view:", "add:")))
@safe_handler(bot)
def handle_old_catalog(call):
    safe_answer_callback_query(call.id, "Каталог обновился. Открой его заново.")


@bot.callback_query_handler(func=lambda c: c.data.startswith("wc_cat:"))
@safe_handler(bot)
def handle_category_page(call):
    safe_answer_callback_query(call.id)
    _, cat_idx, page = call.data.split(":")
    cat_idx = int(cat_idx)
    page = int(page)

    category_name = products.current().categories.get(cat_idx)
    if page < 0 or (cat_idx != ALL_CATEGORIES and not category_name):
        show_content(call.message.chat.id, call.from_user.id, "Выбери категорию заново:",
                     reply_markup=keyboards.categories_keyboard_dict())
        return
    _sc = f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji>'
    header = f"{_sc} Категория: {escape(category_name)}" if category_name else f"{_sc} Все товары:"

    if page == 0:
        analytics.log_event(
            call.from_user.id, call.from_user.username, "view_category", category_name or "Все товары"
        )

    kb = keyboards.catalog_page_keyboard_dict(page, call.from_user.id, cat_idx)
    edit_or_resend(call.message.chat.id, call.from_user.id, call.message.message_id, header, reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("wc_view:"))
@safe_handler(bot)
def handle_view_product(call):
    _, pid, page, cat_idx = call.data.split(":")
    product = PRODUCTS_BY_ID.get(int(pid))
    if not product:
        safe_answer_callback_query(call.id, "Товар не найден")
        return

    safe_answer_callback_query(call.id)
    analytics.log_event(
        call.from_user.id,
        call.from_user.username,
        "view_product",
        f"{product['name']} ({product['price']} ₽)",
    )

    # Telegram не позволяет добавить фото при правке текстового сообщения.
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass

    lines = [
        f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji> <b>{escape(product["name"][:150])}</b>',
        f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji> Цена: <b>{product["price"]} ₽</b>',
    ]
    if product["brand"]:
        lines.append(f'Бренд: {escape(product["brand"][:80])}')
    lines.append("В наличии" if product["stock"] else "Нет в наличии")
    if product["description"]:
        lines.append("\n" + escape(product["description"][:420]))
    kb = keyboards.product_card_keyboard_dict(product["id"], int(page), int(cat_idx), call.from_user.id)

    def send(photo):
        return emoji_ui.send_photo_with_emoji(
            call.message.chat.id, photo, caption_html="\n".join(lines), reply_markup=kb,
        )

    result = catalog_photos.send(product, BOT_TOKEN.split(":", 1)[0], send, PLACEHOLDER_IMAGE_PATH)
    if result.get("ok"):
        state.set_content(call.from_user.id, result["result"]["message_id"])


@bot.callback_query_handler(func=lambda c: c.data.startswith("wc_add:"))
@safe_handler(bot)
def handle_add_to_cart(call):
    _, pid, page, cat_idx = call.data.split(":")
    user_id = call.from_user.id
    product = PRODUCTS_BY_ID.get(int(pid))
    if not product or not product["stock"]:
        safe_answer_callback_query(call.id, "Товар недоступен")
        return
    amount = products.increment(product, cart.get_cart(user_id).get(int(pid), 0))
    if not amount:
        safe_answer_callback_query(call.id, "Больше добавить нельзя. Проверь количество в корзине.")
        return
    cart.add_item(user_id, int(pid), qty=amount)
    analytics.log_event(user_id, call.from_user.username, "add_to_cart", product["name"])

    safe_answer_callback_query(call.id, "Добавлено ⚔")

    # Словарь клавиатуры с эмодзи передаём напрямую в Bot API.
    if os.environ.get("MUSCULATA_TRANSIT") == "1":
        import telegram_transport as _rq
    else:
        import requests as _rq
    try:
        _rq.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageReplyMarkup",
            json={
                "chat_id": call.message.chat.id,
                "message_id": call.message.message_id,
                "reply_markup": keyboards.product_card_keyboard_dict(int(pid), int(page), int(cat_idx), user_id),
            },
            timeout=10,
        )
    except _rq.exceptions.RequestException:
        logger.warning("Товар добавлен, не удалось обновить кнопку Telegram")


# ---------- Корзина ----------

@bot.message_handler(func=lambda m: m.text == keyboards.BTN_CART)
@safe_handler(bot)
def handle_cart_button(message):
    delete_user_message(message)
    state.clear_awaiting_support(message.from_user.id)
    user_id = message.from_user.id
    catalog = products.current()
    show_content(
        message.chat.id,
        user_id,
        cart.cart_text(user_id, catalog),
        reply_markup=keyboards.cart_keyboard_dict(user_id, catalog),
    )


@bot.callback_query_handler(func=lambda c: c.data.startswith("remove:"))
@safe_handler(bot)
def handle_remove_item(call):
    pid = int(call.data.split(":")[1])
    cart.remove_item(call.from_user.id, pid)
    catalog = products.current()
    safe_answer_callback_query(call.id, "Убрано из корзины")
    edit_or_resend(
        call.message.chat.id, call.from_user.id, call.message.message_id,
        cart.cart_text(call.from_user.id, catalog),
        reply_markup=keyboards.cart_keyboard_dict(call.from_user.id, catalog),
    )


@bot.callback_query_handler(func=lambda c: c.data == "checkout" or c.data.startswith("checkout:"))
@safe_handler(bot)
def handle_checkout(call):
    """Создаёт заказ в магазине и показывает ссылку на оплату."""
    user_id = call.from_user.id
    checkout = cart.begin_checkout(user_id, call.id)
    if checkout is None:
        safe_answer_callback_query(call.id)
        return
    try:
        _checkout(call, user_id, checkout)
    finally:
        cart.end_checkout(user_id)


def _checkout(call, user_id, checkout):
    user_cart = cart.get_cart(user_id).copy()

    if not user_cart:
        safe_answer_callback_query(call.id, "Корзина пуста")
        return

    safe_answer_callback_query(call.id)
    displayed = getattr(call, "data", None)
    try:
        catalog = catalog_sync.refresh(checkout=True)
        items_list = cart.order_items(user_cart, catalog)
    except Exception as exc:
        logger.warning("Проверка каталога не пройдена (%s)", type(exc).__name__)
        latest = products.current()
        show_content(call.message.chat.id, user_id,
                     "Не удалось подтвердить цену и наличие всех позиций. Проверь корзину или попробуй позже.\n\n"
                     + cart.cart_text(user_id, latest),
                     reply_markup=keyboards.cart_keyboard_dict(user_id, latest))
        return
    quote = cart.quote_id(user_cart, cart._tier_of(user_id), catalog)
    if (displayed and displayed != f"checkout:{quote}") or user_cart != cart.get_cart(user_id):
        show_content(call.message.chat.id, user_id,
                     "Состав или стоимость изменились. Проверь корзину и подтверди заказ.\n\n"
                     + cart.cart_text(user_id, catalog),
                     reply_markup=keyboards.cart_keyboard_dict(user_id, catalog))
        return

    # Магазин рассчитывает скидку на сундуки отдельно. Купон для корзины с сундуками не передаём.
    has_pack_in_cart = any(packs.is_pack_id(item_id) for item_id in user_cart)
    promo_code = None if has_pack_in_cart else "TELEGRAM10"

    response = checkout.receipt or create_order(
        telegram_id=user_id,
        items=items_list,
        promotions=promo_code,
        request_id=checkout.request_id,
    )

    if response.get("status") == "error" or not response.get("checkout_url"):
        analytics.log_event(user_id, call.from_user.username, "checkout_failed", "site error")
        _sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
        show_content(
            call.message.chat.id,
            user_id,
            f"{_sword} <b>Не удалось оформить заказ.</b>\n\n"
            "Сайт временно недоступен, либо интеграция ещё не настроена. "
            "Попробуй позже или напиши в поддержку "
            "(Настройки → Поддержка).",
            parse_mode="HTML",
        )
        return

    order_id = response.get("order_id")
    checkout_url = response.get("checkout_url")
    missing_reported = response.get("missing_items_reported")
    checkout.receipt = {
        "order_id": order_id, "checkout_url": checkout_url, "missing_items_reported": missing_reported,
    }

    # Локальная запись нужна для истории заказов и вебхука оплаты.
    orders_db.create_order_record(
        telegram_id=user_id,
        site_order_id=order_id,
        checkout_url=checkout_url,
        items=items_list,
        missing_reported=missing_reported if isinstance(missing_reported, bool) else None,
    )

    analytics.log_event(user_id, call.from_user.username, "checkout", f"Order #{order_id}")

    warning = (
        f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji> '
        "Некоторых товаров нет в наличии. В счёт вошли только доступные позиции.\n\n"
        if missing_reported else ""
    )
    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
    text = (
        f"{warning}{_diamond} <b>Заказ #{order_id} сформирован!</b>\n\n"
        "Нажми кнопку ниже, чтобы завершить оплату на сайте."
    )

    keyboard = emoji_ui.build_emoji_keyboard([[
        emoji_ui.build_emoji_button(
            "Перейти к оплате", url=checkout_url,
            icon_custom_emoji_id=emoji_ids.DIAMOND,
        )
    ]])
    result = emoji_ui.send_message_with_emoji(call.message.chat.id, text, reply_markup=keyboard)
    if result.get("ok"):
        state.set_content(user_id, result["result"]["message_id"])
    else:
        # Если кнопка с кастомным эмодзи не отправилась, используем обычную.
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("Перейти к оплате", url=checkout_url))
        show_content(call.message.chat.id, user_id, text, reply_markup=markup, parse_mode="HTML")


    if cart.get_cart(user_id) == user_cart:
        cart.clear_cart(user_id)


# ---------- Пригласить соратника ----------

REFERRAL_LINK_BASE = "https://t.me/" + (
    os.environ["MUSCULATA_LOCAL_BOT_USERNAME"] if LOCAL_MODE
    else os.environ.get("BOT_USERNAME", "").strip().lstrip("@") or "musculataclub_bot"
)


def referral_link(user_id: int) -> str:
    return f"{REFERRAL_LINK_BASE}?start={user_id}"


@bot.message_handler(func=lambda m: m.text == keyboards.BTN_INVITE)
@safe_handler(bot)
def handle_invite(message):
    delete_user_message(message)
    user_id = message.from_user.id
    state.clear_awaiting_support(user_id)

    _sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    _scroll = f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji>'

    converted = referrals_db.count_converted(user_id)
    pending = referrals_db.count_pending(user_id)
    link = referral_link(user_id)

    lines = [
        f"{_sword} <b>Пригласить соратника</b>\n",
        f"{_scroll} Отправь другу свою ссылку. Он получит "
        f"<b>скидку {referrals_db.INVITEE_DISCOUNT_PERCENT}%</b> на первую "
        f"годовое вступление в сообщество.",
        "",
        f"{_sword} <b>Твоя ссылка:</b>",
        f"<code>{link}</code>",
        "",
        f"{_diamond} <b>Твои соратники:</b>",
        f"{_shield} Вступили в сообщество: <b>{converted}</b>",
    ]
    if pending:
        lines.append(f"{_scroll} Перешли, но ещё не вступили: {pending}")

    # Прогресс до следующей ступени
    nxt = referrals_db.next_milestone(converted)
    if nxt:
        left = nxt - converted
        lines.append(f"\n{_diamond} До ступени <b>{nxt}</b> осталось: {left}")
    else:
        lines.append(f"\n{_diamond} <b>Все ступени пройдены!</b>")

    show_content(message.chat.id, user_id, "\n".join(lines), parse_mode="HTML")


STATUS_LABELS = {
    "pending":       f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji> Ожидает оплаты',
    "paid":          f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji> Оплачен',
    "missing_items": f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji> Часть товаров недоступна',
    "error":         f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji> Ошибка оформления',
}


@bot.message_handler(func=lambda m: m.text == keyboards.BTN_ORDERS)
@safe_handler(bot)
def handle_orders(message):
    """Показывает последние заказы из локальной базы."""
    delete_user_message(message)
    state.clear_awaiting_support(message.from_user.id)
    user_id = message.from_user.id

    orders = orders_db.get_user_orders(user_id, limit=10)

    _ghost = f'<tg-emoji emoji-id="{emoji_ids.GHOST}">👻</tg-emoji>'
    _scroll = f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji>'

    if not orders:
        show_content(
            message.chat.id,
            user_id,
            f"{_ghost} <b>Твоя летопись пока пуста.</b>\n"
            f"Загляни в {_scroll} <b>Каталог</b>, чтобы выбрать снаряжение.",
            parse_mode="HTML",
        )
        return

    lines = [f"{_ghost} <b>Хроники твоих походов:</b>\n"]
    for order in orders:
        status_label = STATUS_LABELS.get(order["status"], order["status"])
        order_id = order["site_order_id"] or "-"
        total = f"{order['total']} ₽" if order["total"] else "-"
        lines.append(f"<b>Заказ #{order_id}</b> · {status_label} · {total}")

    show_content(message.chat.id, user_id, "\n".join(lines), parse_mode="HTML")


# ---------- Сообщество: уровни членства ----------
# Сундуки доступны в каталоге. Бот выставляет счёт за членство в Telegram.


def _order_menu_text(sub: dict | None, has_sub: bool) -> str:
    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
    _sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
    _scroll = f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji>'

    lines = [f"{_shield} <b>Сообщество</b>\n"]

    if has_sub and sub:
        expires = _format_date(sub.get("expires_at"))
        lines.append(
            f"{_diamond} <b>Твой уровень в Сообществе: «{sub.get('tier_name')}»</b>"
            + (f", до {expires}" if expires else "")
        )
        lines.append("")

    lines += [
        f"{_sword} Годовое членство в сообществе. Что даёт любой уровень:",
        "",
    ]
    for perk in subscription_tiers.COMMON_PERKS:
        lines.append(f"{_scroll} {perk}")

    lines += [
        "",
        f"{_diamond} На старших рангах больше контента и поддержки. "
        f"Дополнительная скидка на Военные Сундуки достигает 15% от розничной суммы.",
        "",
        "<b>Выбери уровень, чтобы посмотреть подробности:</b>",
    ]
    return "\n".join(lines)


def _format_date(iso_str) -> str | None:
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(iso_str).strftime("%d.%m.%Y")
    except Exception:
        return None


def _show_order_menu(chat_id: int, user_id: int, message_id: int | None = None):
    """Открывает Сообщество: отправляет новый экран или обновляет текущий."""
    sub = subscriptions_db.get_subscription(user_id)
    has_sub = subscriptions_db.has_active_subscription(user_id)
    text = _order_menu_text(sub, has_sub)
    kb = keyboards.order_menu_keyboard_dict(has_sub, 0 if has_sub else _membership_discount(user_id))

    if message_id:
        edit_or_resend(chat_id, user_id, message_id, text, reply_markup=kb)
        return

    sent = emoji_ui.send_message_with_emoji(chat_id, text, reply_markup=kb)
    if sent.get("ok"):
        state.set_content(user_id, sent["result"]["message_id"])


@bot.message_handler(func=lambda m: m.text == keyboards.BTN_ORDER_SUBSCRIPTION)
@safe_handler(bot)
def handle_order_menu_button(message):
    delete_user_message(message)
    state.clear_awaiting_support(message.from_user.id)
    old_id = state.get_content(message.from_user.id)
    if old_id:
        try:
            bot.delete_message(message.chat.id, old_id)
        except Exception:
            pass
    _show_order_menu(message.chat.id, message.from_user.id)


@bot.callback_query_handler(func=lambda c: c.data == "order_menu")
@safe_handler(bot)
def handle_order_menu_callback(call):
    safe_answer_callback_query(call.id)
    _show_order_menu(call.message.chat.id, call.from_user.id, call.message.message_id)


def _membership_discount(user_id: int) -> int:
    if referrals_db.has_pending_invitee_discount(user_id):
        return referrals_db.INVITEE_DISCOUNT_PERCENT
    return 0


def _tier_detail_text(tier: dict, is_current: bool, discount_percent: int) -> str:
    """Показывает стоимость и привилегии уровня."""
    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
    _sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
    _scroll = f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji>'
    _news = f'<tg-emoji emoji-id="{emoji_ids.NEWS}">🗞</tg-emoji>'
    _ghost = f'<tg-emoji emoji-id="{emoji_ids.GHOST}">👻</tg-emoji>'

    annual_price = subscription_tiers.membership_price(tier, discount_percent)
    price = f"{annual_price:,}".replace(",", " ")
    per_month = f"{round(annual_price / 12):,}".replace(",", " ")

    lines = [
        f"{_shield} <b>{tier['name']}</b>",
        f"<i>{tier['tagline']}</i>",
        "",
        f"{_diamond} <b>{price} ₽ / год</b>  <i>(~{per_month} ₽ в месяц)</i>",
    ]

    if is_current:
        lines.append(f"\n{_diamond} <i>Это твой текущий уровень.</i>")

    lines += ["", f"{_scroll} <b>Что входит:</b>"]
    lines.append(f"{_news} {tier['channel']}")
    lines.append(f"{_scroll} {tier['content']}")
    if tier["trainer"]:
        lines.append(f"{_sword} {tier['trainer']}")
    lines.append(f"{_ghost} {tier['merch']}")
    if tier["stickers"]:
        lines.append(f"{_ghost} {tier['stickers']}")
    lines.append(
        f"{_shield} Дополнительная скидка на Военные Сундуки: "
        f"<b>{int(tier['pack_discount'] * 100)}% от розничной суммы</b>"
    )

    lines += ["", f"{_scroll} <b>Плюс для всех уровней:</b>"]
    for perk in subscription_tiers.COMMON_PERKS:
        lines.append(f"• {perk}")

    if discount_percent:
        lines += [
            "",
            f"{_diamond} <b>Тебя пригласил соратник. На первое вступление в сообщество "
            f"действует скидка {discount_percent}%!</b>",
        ]

    return "\n".join(lines)


@bot.callback_query_handler(func=lambda c: c.data.startswith("tier:"))
@safe_handler(bot)
def handle_tier_detail(call):
    tier_id = int(call.data.split(":")[1])
    tier = subscription_tiers.get_tier(tier_id)
    if not tier:
        safe_answer_callback_query(call.id, "Такого уровня нет")
        return

    safe_answer_callback_query(call.id)
    user_id = call.from_user.id
    has_sub = subscriptions_db.has_active_subscription(user_id)
    current_tier_id = subscriptions_db.get_active_tier_id(user_id)
    is_current = current_tier_id == tier_id
    discount_percent = 0 if has_sub else _membership_discount(user_id)

    analytics.log_event(user_id, call.from_user.username, "view_tier", tier["name"])
    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id,
        _tier_detail_text(tier, is_current, discount_percent),
        reply_markup=keyboards.tier_detail_keyboard_dict(tier_id, has_sub, is_current, discount_percent),
    )


@bot.callback_query_handler(func=lambda c: c.data.startswith("tier_pay:"))
@safe_handler(bot)
def handle_tier_subscribe(call):
    """Выставляет в Telegram счёт за годовое членство."""
    tier_id = int(call.data.split(":")[1])
    tier = subscription_tiers.get_tier(tier_id)
    if not tier:
        safe_answer_callback_query(call.id, "Такого уровня нет")
        return

    user_id = call.from_user.id
    if subscriptions_db.has_active_subscription(user_id) or subscriptions_db.is_frozen(user_id):
        safe_answer_callback_query(call.id, "Ты уже в сообществе")
        return

    if not payments.is_configured():
        safe_answer_callback_query(call.id, "Пока недоступно")
        _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
        show_content(
            call.message.chat.id, user_id,
            f"{_shield} <b>Вступление в сообщество временно недоступно.</b>\n\n"
            "Приём платежей ещё настраивается. "
            "Загляни позже или напиши в поддержку.",
            parse_mode="HTML",
        )
        return

    safe_answer_callback_query(call.id)

    # Сохраняем выбранный тариф перед выставлением счёта.
    subscriptions_db.record_pending_subscription(user_id, tier_id)

    # Скидка 20% приглашённому на первое годовое членство (из Excel).
    discount = _membership_discount(user_id)

    sent = payments.send_membership_invoice(
        bot, call.message.chat.id, user_id, tier, discount_percent=discount,
    )
    if not sent:
        analytics.log_event(user_id, call.from_user.username, "membership_invoice_failed", tier["name"])
        _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
        show_content(
            call.message.chat.id, user_id,
            f"{_shield} <b>Не получилось выставить счёт.</b>\n\n"
            "Попробуй ещё раз чуть позже или напиши в поддержку.",
            parse_mode="HTML",
        )
        return

    analytics.log_event(user_id, call.from_user.username, "membership_invoice_sent", tier["name"])


@bot.pre_checkout_query_handler(func=lambda query: True)
def handle_pre_checkout_query(pre_checkout_query):
    telegram_id = pre_checkout_query.from_user.id
    invoice = payments.validate_invoice(pre_checkout_query, telegram_id)
    if invoice and not invoice["is_upgrade"] and (
        subscriptions_db.has_active_subscription(telegram_id) or subscriptions_db.is_frozen(telegram_id)
    ):
        invoice = None
    if invoice and invoice["is_upgrade"]:
        current_tier = subscriptions_db.get_active_tier_id(telegram_id)
        if current_tier is None or (
            subscription_tiers.tier_rank(invoice["tier_id"]) <= subscription_tiers.tier_rank(current_tier)
        ):
            invoice = None

    ok = bool(invoice and not invoice["telegram_charge_id"])
    try:
        if ok:
            bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)
        else:
            bot.answer_pre_checkout_query(
                pre_checkout_query.id, ok=False,
                error_message="Счёт недействителен. Вернись в меню и запроси новый счёт.",
            )
    except telebot.apihelper.ApiTelegramException as exc:
        if exc.error_code != 400 or "query is too old" not in exc.description.lower():
            raise
        logger.info("Время подтверждения счёта истекло")


@bot.message_handler(content_types=["successful_payment"])
@safe_handler(bot, require_consent=False, rate_limit=False)
def handle_successful_payment(message):
    """Применяет подтверждённую оплату ранее выставленного счёта."""
    payment = message.successful_payment
    telegram_id = message.from_user.id
    payment_id = payment.telegram_payment_charge_id
    provider_id = payment.provider_payment_charge_id
    if not payment_id:
        logger.error("Подтверждённый платёж Telegram без идентификатора списания")
        return
    invoice = payments.validate_invoice(payment, telegram_id)
    if invoice is None or not provider_id or not subscriptions_db.apply_telegram_payment(invoice, payment_id, provider_id):
        if subscriptions_db.record_telegram_payment_for_review(
            payment_id, provider_id or "", payment.invoice_payload, telegram_id,
            payment.total_amount, payment.currency,
        ):
            logger.warning("Подтверждённый платёж Telegram сохранён для ручной сверки: charge_id=%s", payment_id)
        return

    tier_id = invoice["tier_id"]
    tier_name = subscription_tiers.get_tier(tier_id)["name"]
    if invoice["is_upgrade"]:
        analytics.log_event(telegram_id, message.from_user.username, "tier_switch_paid", tier_name)

        _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
        bot.send_message(
            message.chat.id,
            f"{_diamond} <b>Тариф изменён на «{tier_name}»!</b>\n\n"
            f"Срок членства прежний. Новые привилегии уже действуют.",
            parse_mode="HTML",
        )
        return

    analytics.log_event(telegram_id, message.from_user.username, "membership_paid", str(tier_id))

    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
    try:
        bot.send_message(
            message.chat.id,
            f"{_diamond} <b>Добро пожаловать в сообщество!</b>\n\n"
            f"Твой уровень: «{tier_name}». Подробности в разделе «Сообщество».",
            parse_mode="HTML",
        )
    except Exception:
        logger.warning("Не удалось отправить подтверждение членства")

    # Выдаём доступ сразу. Фоновая сверка служит запасным путём.
    order_access.grant_access(bot, telegram_id)

    apply_referral_reward(telegram_id, bot.send_message)


@bot.callback_query_handler(func=lambda c: c.data.startswith("tier_switch:"))
@safe_handler(bot)
def handle_tier_switch(call):
    """Повышает тариф с доплатой за оставшийся срок. Понижение обрабатывает поддержка."""
    new_tier_id = int(call.data.split(":")[1])
    new_tier = subscription_tiers.get_tier(new_tier_id)
    if not new_tier:
        safe_answer_callback_query(call.id, "Такого уровня нет")
        return

    user_id = call.from_user.id
    sub = subscriptions_db.get_subscription(user_id)
    if not sub or not subscriptions_db.has_active_subscription(user_id):
        safe_answer_callback_query(call.id, "Активного членства нет")
        return

    current_tier_id = sub.get("tier_id")
    current_rank = subscription_tiers.tier_rank(current_tier_id)
    new_rank = subscription_tiers.tier_rank(new_tier_id)

    if new_rank <= current_rank:
        safe_answer_callback_query(
            call.id,
            "Понижение тарифа пока недоступно в боте. Напиши в поддержку, поможем.",
            show_alert=True,
        )
        return

    if not payments.is_configured():
        safe_answer_callback_query(call.id, "Пока недоступно")
        _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
        show_content(
            call.message.chat.id, user_id,
            f"{_shield} <b>Смена тарифа временно недоступна.</b>\n\n"
            "Приём платежей ещё настраивается. "
            "Загляни позже или напиши в поддержку.",
            parse_mode="HTML",
        )
        return

    current_tier = subscription_tiers.get_tier(current_tier_id)
    expires_at = datetime.fromisoformat(sub["expires_at"])
    remaining_days = max(0, (expires_at - datetime.now(expires_at.tzinfo)).days)

    # Доплата пропорциональна оставшемуся сроку и округляется до рублей.
    price_diff_per_year = new_tier["price_year"] - current_tier["price_year"]
    prorated_price = round(price_diff_per_year * remaining_days / 365)

    safe_answer_callback_query(call.id)

    if prorated_price <= 0:
        # При нулевой доплате меняем тариф без счёта.
        subscriptions_db.change_tier(user_id, new_tier_id, new_tier["name"])
        analytics.log_event(user_id, call.from_user.username, "tier_switched_free", new_tier["name"])
        _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
        show_content(
            call.message.chat.id, user_id,
            f"{_diamond} <b>Тариф изменён на «{new_tier['name']}»</b>. "
            f"До конца членства осталось мало дней, поэтому доплаты нет.",
            parse_mode="HTML",
        )
        return

    sent = payments.send_tier_switch_invoice(bot, call.message.chat.id, user_id, new_tier, prorated_price)
    if not sent:
        analytics.log_event(user_id, call.from_user.username, "tier_switch_invoice_failed", new_tier["name"])
        _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
        show_content(
            call.message.chat.id, user_id,
            f"{_shield} <b>Не получилось выставить счёт.</b>\n\n"
            "Попробуй ещё раз чуть позже или напиши в поддержку.",
            parse_mode="HTML",
        )
        return

    analytics.log_event(user_id, call.from_user.username, "tier_switch_invoice_sent", new_tier["name"])


@bot.callback_query_handler(func=lambda c: c.data == "my_subscription")
@safe_handler(bot)
def handle_my_subscription(call):
    """Показывает срок, статус и условия текущего членства."""
    user_id = call.from_user.id
    sub = subscriptions_db.get_subscription(user_id)

    # Экран членства доступен и во время заморозки.
    expires_at = None
    if sub and sub.get("expires_at"):
        try:
            expires_at = datetime.fromisoformat(sub["expires_at"])
        except Exception:
            expires_at = None

    if not sub or not expires_at or expires_at <= datetime.now(expires_at.tzinfo):
        safe_answer_callback_query(call.id, "Ты пока не в сообществе")
        return

    safe_answer_callback_query(call.id)
    tier = subscription_tiers.get_tier(sub.get("tier_id"))
    is_frozen = subscriptions_db.is_frozen(user_id)
    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    _scroll = f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji>'
    _drop = f'<tg-emoji emoji-id="{emoji_ids.DROP}">💧</tg-emoji>'

    started = _format_date(sub.get("started_at"))
    expires = _format_date(sub.get("expires_at"))

    lines = [
        f"{_diamond} <b>Твоё членство в сообществе</b>\n",
        f"{_shield} Уровень: <b>{sub.get('tier_name')}</b>",
    ]

    if is_frozen:
        frozen_until = _format_date(sub.get("frozen_until"))
        lines.append(
            f"\n{_drop} <b>Присяга на паузе до {frozen_until}.</b>\n"
            f"Доступ на паузе. Срок членства продлён на время паузы."
        )

    if started:
        lines.append(f"{_scroll} Вступил: {started}")
    if expires:
        lines.append(f"{_scroll} Действует до: <b>{expires}</b>")

    if tier:
        lines += [
            "",
            f"{_diamond} Дополнительная скидка на Военные Сундуки: "
            f"<b>{int(tier['pack_discount'] * 100)}% от розничной суммы</b>",
            f"{_scroll} {tier['content']}",
        ]
        if tier["trainer"]:
            lines.append(f"{_scroll} {tier['trainer']}")

    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id,
        "\n".join(lines),
        reply_markup=keyboards.my_subscription_keyboard_dict(is_frozen),
    )


@bot.callback_query_handler(func=lambda c: c.data == "freeze_prompt")
@safe_handler(bot)
def handle_freeze_prompt(call):
    """Показывает варианты срока заморозки (7/14/30 дней)."""
    user_id = call.from_user.id
    if not subscriptions_db.has_active_subscription(user_id):
        safe_answer_callback_query(call.id, "Ты пока не в сообществе")
        return
    if subscriptions_db.is_frozen(user_id):
        safe_answer_callback_query(call.id, "Присяга уже на паузе")
        return

    safe_answer_callback_query(call.id)
    _drop = f'<tg-emoji emoji-id="{emoji_ids.DROP}">💧</tg-emoji>'
    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id,
        f"{_drop} <b>На сколько дней приостановить участие в сообществе?</b>\n\n"
        "Доступ будет приостановлен на выбранный срок, а дата окончания "
        "членства сдвинется на столько же дней вперёд. Оплаченное время "
        "не потеряется. Максимум 30 дней.",
        reply_markup=keyboards.freeze_options_keyboard_dict(),
    )


@bot.callback_query_handler(func=lambda c: c.data.startswith("freeze_do:"))
@safe_handler(bot)
def handle_freeze_do(call):
    """Замораживает членство на выбранный срок."""
    days = int(call.data.split(":")[1])
    user_id = call.from_user.id

    result = subscriptions_db.freeze_subscription(user_id, days)

    if not result.get("ok"):
        reason = result.get("reason")
        messages = {
            "invalid_days": "Некорректный срок",
            "no_subscription": "Ты пока не в сообществе",
            "already_frozen": "Присяга уже на паузе",
        }
        safe_answer_callback_query(call.id, messages.get(reason, "Не получилось"))
        return

    safe_answer_callback_query(call.id, "Присяга заморожена ❄")
    analytics.log_event(user_id, call.from_user.username, "subscription_frozen", f"{days} дней")

    # Сайт использует даты заморозки при расчёте скидки и доставки.
    sub = subscriptions_db.get_subscription(user_id)
    oath_sync.send_freeze_update(
        telegram_id=user_id,
        tier_id=sub["tier_id"],
        subscription_id=sub["subscription_id"],
        revision=subscriptions_db.bump_revision(user_id),
        starts_at=sub["started_at"],
        expires_at=sub["expires_at"],
        frozen_from=sub["frozen_from"],
        frozen_until=sub["frozen_until"],
    )

    _drop = f'<tg-emoji emoji-id="{emoji_ids.DROP}">💧</tg-emoji>'
    frozen_until = _format_date(result["frozen_until"])
    new_expires = _format_date(result["new_expires_at"])
    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id,
        f"{_drop} <b>Присяга заморожена на {days} дней.</b>\n\n"
        f"Доступ приостановлен до {frozen_until}, дата окончания членства "
        f"сдвинута на {new_expires}.",
        reply_markup=keyboards.my_subscription_keyboard_dict(is_frozen=True),
    )


# ---------- Пак №4 ----------


def _pack4_text(comp: dict | None, already_claimed: bool) -> str:
    _diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    _sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
    _scroll = f'<tg-emoji emoji-id="{emoji_ids.SCROLL}">📜</tg-emoji>'

    if not comp:
        return (
            f"{_shield} <b>Пак №4: бесплатный подарок участникам сообщества</b>\n\n"
            f"{_scroll} Состав на этот месяц ещё не объявлен. Загляни позже."
        )

    lines = [
        f"{_shield} <b>Пак №4: бесплатный подарок участникам сообщества</b>\n",
        f"{_scroll} <b>Состав этого месяца:</b>",
    ]
    for item in comp["items"]:
        lines.append(f"{_sword} {item['name']} <i>({item['brand']})</i>: {item['price']} ₽")

    if comp.get("gift"):
        lines.append(f"\n{_diamond} <b>Плюс:</b> {comp['gift']}")

    if already_claimed:
        lines.append(f"\n{_diamond} <i>Ты уже забрал пак. Следующий будет в новом месяце.</i>")

    return "\n".join(lines)


@bot.callback_query_handler(func=lambda c: c.data == "pack4")
@safe_handler(bot)
def handle_pack4(call):
    """Показывает пак №4 участникам с действующим доступом."""
    user_id = call.from_user.id
    if not subscriptions_db.has_active_subscription(user_id):
        safe_answer_callback_query(call.id, "Нужно вступить в сообщество")
        return

    safe_answer_callback_query(call.id)
    comp = pack4_db.get_current_composition()
    already_claimed = pack4_db.has_claimed(user_id)

    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id,
        _pack4_text(comp, already_claimed),
        reply_markup=keyboards.pack4_keyboard_dict(has_composition=bool(comp), already_claimed=already_claimed),
    )


@bot.callback_query_handler(func=lambda c: c.data == "pack4_claim")
@safe_handler(bot)
def handle_pack4_claim(call):
    """Регистрирует получение пака №4 один раз за месяц."""
    user_id = call.from_user.id
    if not subscriptions_db.has_active_subscription(user_id):
        safe_answer_callback_query(call.id, "Нужно вступить в сообщество")
        return

    comp = pack4_db.get_current_composition()
    if not comp:
        safe_answer_callback_query(call.id, "Состав ещё не объявлен")
        return

    claimed_now = pack4_db.claim(user_id, comp["month_key"])
    if not claimed_now:
        safe_answer_callback_query(call.id, "Уже забрал в этом месяце")
        return

    safe_answer_callback_query(call.id, "Пак забран ⚔")
    analytics.log_event(user_id, call.from_user.username, "pack4_claimed", comp["month_key"])

    # Заявка уходит администратору, который отправляет пак.
    if ADMIN_CHAT_ID:
        user = call.from_user
        full_name = " ".join(filter(None, [user.first_name, user.last_name])) or "-"
        username_part = f"@{user.username}" if user.username else "(без username)"
        try:
            bot.send_message(
                ADMIN_CHAT_ID,
                f"🎁 Пак №4 забран: {full_name} {username_part} (user_id: {user_id})\n"
                f"Месяц: {comp['month_key']}",
            )
        except Exception:
            logger.warning("Не удалось уведомить админа о заборе пака №4")

    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id,
        _pack4_text(comp, already_claimed=True),
        reply_markup=keyboards.pack4_keyboard_dict(has_composition=True, already_claimed=True),
    )


def _is_private_admin(message) -> bool:
    return bool(
        ADMIN_CHAT_ID
        and message.chat.type == "private"
        and message.from_user is not None
        and message.chat.id == message.from_user.id == int(ADMIN_CHAT_ID)
    )


@bot.message_handler(commands=["stats"])
@safe_handler(bot, require_consent=False)
def handle_stats(message):
    """Показывает статистику в личном чате администратора."""
    if not _is_private_admin(message):
        return
    delete_user_message(message)

    total_users = consent_db.count_users()
    order_stats = orders_db.get_stats()
    active_members = subscriptions_db.count_active_members()
    ref_stats = referrals_db.count_stats()

    text = (
        f"📊 <b>Статистика бота</b>\n\n"
        f"👥 Всего пользователей (дали согласие): <b>{total_users}</b>\n\n"
        f"🛒 <b>Заказы:</b>\n"
        f"  Всего: {order_stats['total']}\n"
        f"  Оплачено: {order_stats['paid']} (выручка: {order_stats['revenue']} ₽)\n"
        f"  Ожидает оплаты: {order_stats['pending']}\n"
        f"  Товар недоступен: {order_stats['missing_items']}\n\n"
        f"🛡 Активных участников сообщества: <b>{active_members}</b>\n\n"
        f"⚔️ Реферальных связей: {ref_stats['total']} (из них оплатили членство: {ref_stats['converted']})"
    )
    bot.send_message(message.chat.id, text, parse_mode="HTML")


@bot.message_handler(commands=["setpack4"])
@safe_handler(bot, require_consent=False)
def handle_setpack4_command(message):
    """Просит администратора прислать состав пака №4 на текущий месяц."""
    if not _is_private_admin(message):
        return
    delete_user_message(message)

    state.set_awaiting_pack4_setup(message.from_user.id)
    bot.send_message(
        message.chat.id,
        "🛡 Пришли состав пака №4 на этот месяц. По одной позиции на строку:\n\n"
        "<code>Название | Бренд | Цена</code>\n\n"
        "Последней строкой (не обязательно) можно добавить:\n"
        "<code>Подарок: текст бонуса</code>\n\n"
        "Пример:\n"
        "<code>NOW Foods Vitamin C 1000mg | NOW Foods | 890\n"
        "Trec Nutrition BCAA | Trec | 1200\n"
        "Подарок: стикер набора этого месяца</code>\n\n"
        "Отмена: /cancel_tech.",
        parse_mode="HTML",
    )


def _parse_pack4_input(text: str) -> tuple[list[dict], str | None, list[str]]:
    """Разбирает строки состава и подарка. Возвращает позиции, подарок и ошибки."""
    items = []
    gift = None
    errors = []

    for line_no, raw_line in enumerate(text.strip().split("\n"), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith("подарок:"):
            gift = line.split(":", 1)[1].strip()
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3:
            errors.append(f"Строка {line_no}: ожидал 'Название | Бренд | Цена', получил «{line}»")
            continue
        name, brand, price_str = parts
        try:
            price = int(price_str)
        except ValueError:
            errors.append(f"Строка {line_no}: цена «{price_str}» не похожа на число")
            continue
        if price < 0:
            errors.append(f"Строка {line_no}: цена не может быть отрицательной")
            continue
        if not name or not brand:
            errors.append(f"Строка {line_no}: пустое название или бренд")
            continue
        items.append({"name": name, "brand": brand, "price": price})

    if not items and not errors:
        errors.append("В списке нет ни одной позиции.")

    return items, gift, errors


@bot.message_handler(
    func=lambda m: _is_private_admin(m) and state.is_awaiting_pack4_setup(m.from_user.id)
    and m.text not in MENU_BUTTON_TEXTS,
    content_types=["text"],
)
@safe_handler(bot, require_consent=False)
def handle_pack4_setup_input(message):
    """Парсит и сохраняет присланный админом состав пака №4."""
    user_id = message.from_user.id
    delete_user_message(message)

    items, gift, errors = _parse_pack4_input(message.text)

    if errors:
        error_text = "\n".join(f"• {e}" for e in errors)
        bot.send_message(
            message.chat.id,
            f"⚠️ Не смог разобрать состав:\n\n{error_text}\n\n"
            f"Попробуй ещё раз командой /setpack4.",
        )
        state.clear_awaiting_pack4_setup(user_id)
        return

    pack4_db.set_composition(items, gift=gift)
    state.clear_awaiting_pack4_setup(user_id)
    analytics.log_event(user_id, message.from_user.username, "pack4_composition_set", f"{len(items)} позиций")

    lines_preview = "\n".join(f"• {i['name']} ({i['brand']}): {i['price']} ₽" for i in items)
    gift_line = f"\nПодарок: {gift}" if gift else ""
    bot.send_message(
        message.chat.id,
        f"✅ Состав пака №4 на {pack4_db.current_month_key()} сохранён:\n\n{lines_preview}{gift_line}",
    )


@bot.callback_query_handler(func=lambda c: c.data == "noop")
@safe_handler(bot)
def handle_noop(call):
    """Кнопка-статус без действия."""
    safe_answer_callback_query(call.id)


# ---------- Настройки (пока тестовый раздел: согласие на ПД + поддержка) ----------

@bot.message_handler(func=lambda m: m.text == keyboards.BTN_SETTINGS)
@safe_handler(bot)
def handle_settings_button(message):
    delete_user_message(message)
    state.clear_awaiting_support(message.from_user.id)
    show_content(
        message.chat.id,
        message.from_user.id,
        f'<tg-emoji emoji-id="{emoji_ids.NEWS}">🗞</tg-emoji> <b>Настройки:</b>',
        reply_markup=keyboards.settings_keyboard_dict(),
    )


@bot.callback_query_handler(func=lambda c: c.data == "settings:consent")
@safe_handler(bot)
def handle_settings_consent(call):
    """Показывает текст согласия на обработку персональных данных."""
    safe_answer_callback_query(call.id)
    edit_or_resend(
        call.message.chat.id, call.from_user.id, call.message.message_id, CONSENT_TEXT,
        reply_markup=keyboards.settings_consent_back_keyboard_dict(),
    )


@bot.callback_query_handler(func=lambda c: c.data == "settings:revoke_confirm")
@safe_handler(bot)
def handle_settings_revoke_confirm(call):
    """Запрашивает подтверждение перед отзывом согласия."""
    safe_answer_callback_query(call.id)
    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    edit_or_resend(
        call.message.chat.id, call.from_user.id, call.message.message_id,
        f"{_shield} <b>Точно отозвать согласие?</b>\n\n"
        "После этого бот перестанет отвечать на любые действия, пока ты "
        "не примешь условия заново через /start.",
        reply_markup=keyboards.settings_revoke_confirm_keyboard_dict(),
    )


@bot.callback_query_handler(func=lambda c: c.data == "settings:revoke_do")
@safe_handler(bot)
def handle_settings_revoke_do(call):
    """Отзывает согласие. Повторно принять условия можно через /start."""
    user_id = call.from_user.id
    consent_db.revoke_consent(user_id)
    analytics.log_event(user_id, call.from_user.username, "consent_revoked")
    safe_answer_callback_query(call.id, "Согласие отозвано")

    _shield = f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji>'
    edit_or_resend(
        call.message.chat.id, user_id, call.message.message_id,
        f"{_shield} <b>Согласие отозвано.</b>\n\n"
        "Бот больше не будет отвечать на действия. Чтобы продолжить "
        "пользоваться сервисом — напиши /start и прими условия заново.",
        reply_markup={"inline_keyboard": []},
    )


@bot.callback_query_handler(func=lambda c: c.data == "settings:back")
@safe_handler(bot)
def handle_settings_back(call):
    safe_answer_callback_query(call.id)
    edit_or_resend(
        call.message.chat.id, call.from_user.id, call.message.message_id,
        f'<tg-emoji emoji-id="{emoji_ids.NEWS}">🗞</tg-emoji> <b>Настройки:</b>',
        reply_markup=keyboards.settings_keyboard_dict(),
    )


@bot.callback_query_handler(func=lambda c: c.data == "settings:support")
@safe_handler(bot)
def handle_settings_support(call):
    safe_answer_callback_query(call.id)
    state.set_awaiting_support(call.from_user.id)
    _pencil = f'<tg-emoji emoji-id="{emoji_ids.PENCIL}">📝</tg-emoji>'
    edit_or_resend(
        call.message.chat.id, call.from_user.id, call.message.message_id,
        f"{_pencil} Напиши вопрос одним сообщением. Передам его администратору вместе с твоим именем пользователя в Telegram.\n\n"
        f"Отмена: /cancel_tech.",
    )


@bot.message_handler(commands=["cancel_tech"])
@safe_handler(bot)
def handle_cancel_tech(message):
    """Отменяет ввод вопроса в поддержку или состава пака №4."""
    user_id = message.from_user.id
    delete_user_message(message)

    if state.is_awaiting_support(user_id):
        state.clear_awaiting_support(user_id)
        show_content(
            message.chat.id,
            user_id,
            "❎ Отправка вопроса в поддержку отменена.",
        )
    elif state.is_awaiting_pack4_setup(user_id):
        state.clear_awaiting_pack4_setup(user_id)
        bot.send_message(message.chat.id, "❎ Ввод состава пака №4 отменён.")
    else:
        show_content(
            message.chat.id,
            user_id,
            "Сейчас нет вопроса, который можно отменить.",
        )


@bot.callback_query_handler(func=lambda c: c.data == "settings:exit")
@safe_handler(bot)
def handle_settings_exit(call):
    """Закрывает экран настроек, сохраняя нижнее меню."""
    safe_answer_callback_query(call.id)
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    state.clear_content(call.from_user.id)


# ---------- Поддержка: полноценная двусторонняя связь с администратором ----------
# Поддержка вызывается ТОЛЬКО из раздела Настройки (см. handle_settings_support ниже),
# чтобы не дублировать одну и ту же кнопку в двух местах интерфейса.


@bot.message_handler(
    func=lambda m: state.is_awaiting_support(m.from_user.id) and m.text not in MENU_BUTTON_TEXTS,
    content_types=["text"],
)
@safe_handler(bot)
def handle_support_message(message):
    """Передаёт вопрос администратору и сохраняет связь для ответа."""
    user_id = message.from_user.id
    state.clear_awaiting_support(user_id)
    delete_user_message(message)

    user = message.from_user
    full_name = " ".join(filter(None, [user.first_name, user.last_name])) or "-"
    username_part = f"@{user.username}" if user.username else "(без username)"

    admin_text = (
        f"🆘 Новый вопрос в поддержку\n\n"
        f"От: {full_name} {username_part}\n"
        f"user_id: {user_id}\n\n"
        f"Сообщение:\n{message.text}\n\n"
        f"Ответь на это сообщение в Telegram. Бот передаст ответ пользователю."
    )

    sent_ok = False
    if ADMIN_CHAT_ID:
        try:
            admin_msg = bot.send_message(ADMIN_CHAT_ID, admin_text)
            state.set_support_thread(admin_msg.message_id, user_id)
            sent_ok = True
        except Exception:
            logger.exception("Не удалось переслать вопрос в поддержку администратору")

    analytics.log_event(user_id, user.username, "support_question")

    if sent_ok:
        show_content(
            message.chat.id,
            user_id,
            f'<tg-emoji emoji-id="{emoji_ids.PENCIL}">📝</tg-emoji> <b>Вопрос отправлен глашатаю.</b>\n'
            "Ответ придёт в этот чат.",
            parse_mode="HTML",
        )
    else:
        show_content(
            message.chat.id,
            user_id,
            f'<tg-emoji emoji-id="{emoji_ids.SHIELD}">🛡</tg-emoji> Не удалось передать вопрос глашатаю. '
            "Попробуй позже через раздел «Поддержка».",
            parse_mode="HTML",
        )


@bot.message_handler(
    func=lambda m: ADMIN_CHAT_ID is not None and str(m.chat.id) == str(ADMIN_CHAT_ID) and m.reply_to_message is not None,
    content_types=["text"],
)
@safe_handler(bot, require_consent=False)
def handle_admin_reply(message):
    """Доставляет ответ администратора на вопрос поддержки."""
    target_user_id = state.get_support_thread(message.reply_to_message.message_id)
    if not target_user_id:
        return  # Ответ не связан с вопросом поддержки.

    try:
        bot.send_message(
            target_user_id,
            f'<tg-emoji emoji-id="{emoji_ids.PENCIL}">📝</tg-emoji> <b>Весть от глашатая:</b>\n\n{message.text}',
            parse_mode="HTML",
        )
        bot.reply_to(message, "✅ Ответ отправлен пользователю.")
        analytics.log_event(target_user_id, None, "support_reply_sent")
    except Exception as e:
        bot.reply_to(message, redact_secrets(f"⚠️ Не удалось отправить ответ пользователю: {e}"))
        logger.exception("Не удалось доставить ответ поддержки пользователю %s", target_user_id)


@bot.message_handler(content_types=["text"])
@safe_handler(bot)
def handle_free_text(message):
    """Ловит произвольный текст, не попавший в другие обработчики."""
    user_id = message.from_user.id
    analytics.log_event(user_id, message.from_user.username, "free_text")
    delete_user_message(message)
    show_content(
        message.chat.id,
        user_id,
        "Не понял команду 🤔 Воспользуйся меню внизу.",
    )


def run_startup_healthcheck():
    """Запускает диагностику при старте."""
    health_check.check_and_log(BOT_TOKEN)


if __name__ == "__main__":
    # Ошибка регистрации /start в меню Telegram не мешает запуску polling.
    try:
        bot.set_my_commands([types.BotCommand("start", "Запустить бота / открыть меню")])
    except Exception as e:
        logger.warning("Не удалось зарегистрировать /start в Telegram: %s", e)
        print(redact_secrets(f"⚠️ Не удалось зарегистрировать /start: {e}"))
        print("   Бот всё равно запустится, просто команда не будет видна в '/' меню.")

    catalog_sync.start()
    run_startup_healthcheck()
    health_check.start_periodic_check(BOT_TOKEN)

    if not ADMIN_CHAT_ID:
        print(
            "ℹ️ В .env не задан ADMIN_CHAT_ID. Уведомления об ошибках и пересылка "
            "вопросов из поддержки работать не будут (это не связано с проверкой "
            "состояния сервера выше)."
        )

    print("Бот запущен... (для остановки нажми Ctrl+C)")
    logger.info("Бот запущен")

    try:
        bot.infinity_polling()
    except KeyboardInterrupt:
        print("Бот остановлен вручную.")
        logger.info("Бот остановлен вручную (Ctrl+C)")
    except Exception as e:
        logger.exception("Бот упал с необработанным исключением")
        notify_admin(bot, f"🔥 Бот полностью упал и остановился:\n{type(e).__name__}: {e}")
        raise SystemExit(1) from None
