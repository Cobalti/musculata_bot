"""Reply-клавиатура через telebot и inline-клавиатуры в формате Bot API."""

from telebot import types
from products import get_page, total_pages, PRODUCTS_BY_ID, CATEGORIES, category_by_index
from cart import get_cart
import emoji_ids
import emoji_ui
import packs
import subscription_tiers

# ---------- Тексты кнопок нижней панели (ReplyKeyboard) ----------

BTN_CATALOG           = "📜 Каталог"
BTN_INVITE            = "⚔️ Пригласить"
BTN_ORDERS            = "🗡️ История"
BTN_ORDER_SUBSCRIPTION = "🛡️ Сообщество"
BTN_CART              = "🛒 Корзина"
BTN_SETTINGS          = "⚙️ Настройки"

ALL_CATEGORIES = -1


def main_menu() -> types.ReplyKeyboardMarkup:
    """Нижнее меню из двух строк по три кнопки."""
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row(
        types.KeyboardButton(BTN_CATALOG),
        types.KeyboardButton(BTN_ORDER_SUBSCRIPTION),
        types.KeyboardButton(BTN_CART),
    )
    markup.row(
        types.KeyboardButton(BTN_INVITE),
        types.KeyboardButton(BTN_ORDERS),
        types.KeyboardButton(BTN_SETTINGS),
    )
    return markup


# ---------- Категории → страница каталога → карточка товара ----------

_CATEGORY_EMOJI = {
    "Протеин (сывороточный)": emoji_ids.SWORD,
    "Протеин(казеиновый)": emoji_ids.SWORD,
    "Гейнеры": emoji_ids.SHIELD,
    "Креатин": emoji_ids.DIAMOND,
    "Цинк": emoji_ids.DROP,
    "L-карнитин": emoji_ids.DROP,
    "Витамины и минералы": emoji_ids.DIAMOND,
    "Жирные кислоты (Омега-3)": emoji_ids.DROP,
    "Предтренировочные комплексы": emoji_ids.POTION_RED,
    "Углеводы": emoji_ids.SHIELD,
    "Аргинин (AAKG)": emoji_ids.POTION_BLUE,
    "Бета-Аланин": emoji_ids.POTION_ORANGE,
    "Глутамин": emoji_ids.POTION_GREEN,
    "Цитруллин": emoji_ids.POTION_PURPLE,
}


def categories_keyboard_dict() -> dict:
    """Клавиатура разделов каталога с эмодзи."""
    rows = []
    for idx, cat in enumerate(CATEGORIES):
        icon = _CATEGORY_EMOJI.get(cat, emoji_ids.SCROLL)
        rows.append([emoji_ui.build_emoji_button(
            cat, callback_data=f"cat:{idx}:0",
            icon_custom_emoji_id=icon,
        )])
    rows.append([emoji_ui.build_emoji_button(
        "Все товары", callback_data=f"cat:{ALL_CATEGORIES}:0",
        icon_custom_emoji_id=emoji_ids.SCROLL,
    )])
    # Сундуки доступны из списка категорий.
    rows.append([emoji_ui.build_emoji_button(
        "Военные Сундуки", callback_data="packs_list",
        icon_custom_emoji_id=emoji_ids.SHIELD,
    )])
    return emoji_ui.build_emoji_keyboard(rows)


def catalog_page_keyboard_dict(page: int, user_id: int, cat_idx: int) -> dict:
    """Кнопки товаров и пагинации. Позиции из корзины помечены."""
    category = category_by_index(cat_idx) if cat_idx != ALL_CATEGORIES else None
    cart_ids = get_cart(user_id)
    rows = []
    for product in get_page(page, category):
        in_cart = product["id"] in cart_ids
        # Цену показываем в карточке. Здесь отмечаем позиции из корзины.
        prefix = "✓ " if in_cart else ""
        rows.append([emoji_ui.build_emoji_button(
            f"{prefix}{product['name']}",
            callback_data=f"view:{product['id']}:{page}:{cat_idx}",
            icon_custom_emoji_id=emoji_ids.SWORD,
        )])

    nav_row = []
    if page > 0:
        nav_row.append(emoji_ui.build_emoji_button(
            "Назад", callback_data=f"cat:{cat_idx}:{page - 1}",
            icon_custom_emoji_id=emoji_ids.SCROLL,
        ))
    if page < total_pages(category) - 1:
        nav_row.append(emoji_ui.build_emoji_button(
            "Далее", callback_data=f"cat:{cat_idx}:{page + 1}",
            icon_custom_emoji_id=emoji_ids.SCROLL,
        ))
    if nav_row:
        rows.append(nav_row)

    rows.append([emoji_ui.build_emoji_button(
        "К категориям", callback_data="catlist",
        icon_custom_emoji_id=emoji_ids.SCROLL,
    )])
    return emoji_ui.build_emoji_keyboard(rows)


def product_card_keyboard_dict(product_id: int, page: int, cat_idx: int, user_id: int) -> dict:
    """Кнопки карточки товара. Кнопка добавления показывает количество в корзине."""
    qty = get_cart(user_id).get(product_id, 0)

    if qty > 0:
        label = f"В корзине: {qty} шт. (нажми, чтобы добавить ещё)"
        icon = emoji_ids.DIAMOND
    else:
        label = "Взять в оружейную"
        icon = emoji_ids.SWORD

    rows = [
        [emoji_ui.build_emoji_button(
            label, callback_data=f"add:{product_id}:{page}:{cat_idx}",
            icon_custom_emoji_id=icon,
        )],
        [emoji_ui.build_emoji_button(
            "К каталогу", callback_data=f"cat:{cat_idx}:{page}",
            icon_custom_emoji_id=emoji_ids.SCROLL,
        )],
    ]
    return emoji_ui.build_emoji_keyboard(rows)


# ---------- Настройки ----------

def settings_keyboard_dict() -> dict:
    """Кнопки согласия, поддержки и выхода из настроек."""
    return emoji_ui.build_emoji_keyboard([
        [emoji_ui.build_emoji_button(
            "Согласие на обработку ПД", callback_data="settings:consent",
            icon_custom_emoji_id=emoji_ids.NEWS,
        )],
        [emoji_ui.build_emoji_button(
            "Поддержка", callback_data="settings:support",
            icon_custom_emoji_id=emoji_ids.PENCIL,
        )],
        [emoji_ui.build_emoji_button(
            "Выход", callback_data="settings:exit",
            icon_custom_emoji_id=emoji_ids.SCROLL,
        )],
    ])


def settings_consent_back_keyboard_dict() -> dict:
    """Кнопки под текстом согласия."""
    return emoji_ui.build_emoji_keyboard([
        [emoji_ui.build_emoji_button(
            "Отозвать согласие", callback_data="settings:revoke_confirm",
            icon_custom_emoji_id=emoji_ids.SHIELD,
        )],
        [emoji_ui.build_emoji_button(
            "Назад", callback_data="settings:back",
            icon_custom_emoji_id=emoji_ids.SCROLL,
        )],
    ])


def settings_revoke_confirm_keyboard_dict() -> dict:
    """Подтверждение или отмена отзыва согласия."""
    return emoji_ui.build_emoji_keyboard([
        [emoji_ui.build_emoji_button(
            "Да, отозвать", callback_data="settings:revoke_do",
            icon_custom_emoji_id=emoji_ids.SHIELD,
        )],
        [emoji_ui.build_emoji_button(
            "Отмена", callback_data="settings:consent",
            icon_custom_emoji_id=emoji_ids.SCROLL,
        )],
    ])


# ---------- Корзина ----------

def cart_keyboard_dict(user_id: int) -> dict:
    """Кнопки удаления позиций и оформления заказа."""
    cart = get_cart(user_id)
    rows = []
    for pid, qty in cart.items():
        if packs.is_pack_id(pid):
            pack = packs.get_pack(pid)
            if not pack:
                continue
            label, icon = f"Убрать сундук «{pack['name']}» ({qty} шт.)", emoji_ids.SHIELD
        else:
            product = PRODUCTS_BY_ID.get(pid)
            if not product:
                continue
            label, icon = f"Убрать {product['name']} ({qty} шт.)", emoji_ids.SWORD
        rows.append([emoji_ui.build_emoji_button(
            label, callback_data=f"remove:{pid}",
            icon_custom_emoji_id=icon,
        )])
    if cart:
        rows.append([emoji_ui.build_emoji_button(
            "Оформить заказ", callback_data="checkout",
            icon_custom_emoji_id=emoji_ids.DIAMOND,
        )])
    return emoji_ui.build_emoji_keyboard(rows)


# ---------- Consent (согласие при первом /start) ----------

def consent_keyboard_dict() -> dict:
    """Единственная кнопка 'Принимаю' в первом сообщении с оферой."""
    return emoji_ui.build_emoji_keyboard([[
        emoji_ui.build_emoji_button(
            "Принимаю", callback_data="consent_accept",
            icon_custom_emoji_id=emoji_ids.NEWS,
        )
    ]])


# ---------- Сообщество: уровни членства ----------

def order_menu_keyboard_dict(has_subscription: bool, discount_percent: int = 0) -> dict:
    """Кнопки уровней Сообщества и текущего членства."""
    # Порядок иконок совпадает с порядком уровней в TIERS.
    tier_icons = [emoji_ids.BOX_BASIC, emoji_ids.BOX_MEDIUM, emoji_ids.BOX_PREMIUM]

    rows = []
    for idx, tier in enumerate(subscription_tiers.TIERS):
        price = subscription_tiers.membership_price(tier, discount_percent)
        rows.append([emoji_ui.build_emoji_button(
            f"{tier['name']}: {price:,} ₽/год".replace(",", " "),
            callback_data=f"tier:{tier['id']}",
            icon_custom_emoji_id=tier_icons[idx] if idx < len(tier_icons) else emoji_ids.SHIELD,
        )])
    if has_subscription:
        rows.append([emoji_ui.build_emoji_button(
            "Моё членство", callback_data="my_subscription",
            icon_custom_emoji_id=emoji_ids.DIAMOND,
        )])
    return emoji_ui.build_emoji_keyboard(rows)


def tier_detail_keyboard_dict(tier_id: int, has_subscription: bool, is_current: bool,
                             discount_percent: int = 0) -> dict:
    """Кнопки выбора тарифа, вступления и смены уровня."""
    tier = subscription_tiers.get_tier(tier_id)
    price = f"{subscription_tiers.membership_price(tier, discount_percent):,}".replace(",", " ") if tier else "?"

    if is_current:
        action = emoji_ui.build_emoji_button(
            "Твой текущий уровень", callback_data="noop",
            icon_custom_emoji_id=emoji_ids.DIAMOND,
        )
    elif has_subscription:
        action = emoji_ui.build_emoji_button(
            "Сменить тариф", callback_data=f"tier_switch:{tier_id}",
            icon_custom_emoji_id=emoji_ids.SWORD,
        )
    else:
        action = emoji_ui.build_emoji_button(
            f"Вступить в сообщество: {price} ₽/год", callback_data=f"tier_pay:{tier_id}",
            icon_custom_emoji_id=emoji_ids.DIAMOND,
        )

    return emoji_ui.build_emoji_keyboard([
        [action],
        [emoji_ui.build_emoji_button(
            "К уровням", callback_data="order_menu",
            icon_custom_emoji_id=emoji_ids.SCROLL,
        )],
    ])


def my_subscription_keyboard_dict(is_frozen: bool = False) -> dict:
    rows = []
    if not is_frozen:
        rows.append([emoji_ui.build_emoji_button(
            "Приостановить участие", callback_data="freeze_prompt",
            icon_custom_emoji_id=emoji_ids.DROP,
        )])
        rows.append([emoji_ui.build_emoji_button(
            "Бесплатный пак №4", callback_data="pack4",
            icon_custom_emoji_id=emoji_ids.SHIELD,
        )])
    rows.append([emoji_ui.build_emoji_button(
        "К уровням", callback_data="order_menu",
        icon_custom_emoji_id=emoji_ids.SCROLL,
    )])
    return emoji_ui.build_emoji_keyboard(rows)


def pack4_keyboard_dict(has_composition: bool, already_claimed: bool) -> dict:
    """Клавиатура экрана Пака №4: 'Забрать' только если состав задан и ещё не забирал."""
    rows = []
    if has_composition and not already_claimed:
        rows.append([emoji_ui.build_emoji_button(
            "Забрать пак", callback_data="pack4_claim",
            icon_custom_emoji_id=emoji_ids.DIAMOND,
        )])
    rows.append([emoji_ui.build_emoji_button(
        "К членству", callback_data="my_subscription",
        icon_custom_emoji_id=emoji_ids.SCROLL,
    )])
    return emoji_ui.build_emoji_keyboard(rows)


def freeze_options_keyboard_dict() -> dict:
    """Кнопки выбора срока заморозки."""
    options = [7, 14, 30]
    rows = [
        [emoji_ui.build_emoji_button(
            f"{days} дней", callback_data=f"freeze_do:{days}",
            icon_custom_emoji_id=emoji_ids.DROP,
        )]
        for days in options
    ]
    rows.append([emoji_ui.build_emoji_button(
        "Отмена", callback_data="my_subscription",
        icon_custom_emoji_id=emoji_ids.SCROLL,
    )])
    return emoji_ui.build_emoji_keyboard(rows)


# ---------- Военные Сундуки в каталоге ----------

def packs_list_keyboard_dict(tier_id: int | None = None) -> dict:
    """Три сундука (Здоровье/Качалка/Эксклюзив) + возврат к категориям."""
    # Капля (здоровье/добавки), кинжал (тренировки), редкий изумруд-акцент
    # (эксклюзив). Специально не те же иконки, что у уровней Сообщества (BOX_*),
    # чтобы паки и членство не путать визуально.
    pack_icons = [emoji_ids.DROP, emoji_ids.DAGGER, emoji_ids.EMERALD]

    rows = []
    for idx, pack in enumerate(packs.PACKS):
        price = packs.price_for(pack["id"], tier_id)
        rows.append([emoji_ui.build_emoji_button(
            f"{pack['name']}: {price:,} ₽".replace(",", " "),
            callback_data=f"pack:{pack['id']}",
            icon_custom_emoji_id=pack_icons[idx] if idx < len(pack_icons) else emoji_ids.SHIELD,
        )])
    rows.append([emoji_ui.build_emoji_button(
        "К категориям", callback_data="catlist",
        icon_custom_emoji_id=emoji_ids.SCROLL,
    )])
    return emoji_ui.build_emoji_keyboard(rows)


def pack_detail_keyboard_dict(pack_id: int, user_id: int) -> dict:
    """Под карточкой сундука: добавить в корзину (доступно всем) и назад."""
    qty = get_cart(user_id).get(pack_id, 0)
    if qty > 0:
        label = f"В корзине: {qty} шт. (нажми, чтобы добавить ещё)"
        icon = emoji_ids.DIAMOND
    else:
        label = "Взять сундук в поход"
        icon = emoji_ids.SHIELD

    return emoji_ui.build_emoji_keyboard([
        [emoji_ui.build_emoji_button(
            label, callback_data=f"pack_add:{pack_id}",
            icon_custom_emoji_id=icon,
        )],
        [emoji_ui.build_emoji_button(
            "К сундукам", callback_data="packs_list",
            icon_custom_emoji_id=emoji_ids.SCROLL,
        )],
    ])
