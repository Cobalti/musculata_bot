"""Титулы, стоимость и условия членства в Сообществе. Скидка на сундуки зависит от уровня."""

TIER_ID_OFFSET = 20000

TIERS = [
    {
        "id": TIER_ID_OFFSET + 1,
        "name": "Оруженосец",
        "tagline": "Первый шаг в сообщество",
        "price_year": 11880,
        "pack_discount": 0.05,
        "channel": "Канал + общий чат",
        "content": "Общие материалы: 3-4 публикации в неделю",
        "trainer": None,
        "merch": "Мерч в подарок",
        "stickers": None,
        "free_pack": True,
    },
    {
        "id": TIER_ID_OFFSET + 2,
        "name": "Рыцарь",
        "tagline": "Активный участник сообщества",
        "price_year": 23880,
        "pack_discount": 0.10,
        "channel": "Канал + общий чат",
        "content": "Расширенный контент (доп. видео, чек-листы, разборы)",
        "trainer": "Общий чат с тренером (групповые консультации, ответы на вопросы)",
        "merch": "Скидка 20% на весь мерч",
        "stickers": "Новые наборы стикеров каждый месяц",
        "free_pack": True,
    },
    {
        "id": TIER_ID_OFFSET + 3,
        "name": "Военачальник",
        "tagline": "Высший статус в сообществе",
        "price_year": 46800,
        "pack_discount": 0.15,
        "channel": "Канал + общий чат",
        "content": "Полный архив + эксклюзивные материалы (новые каждую неделю)",
        "trainer": "Личный тренер (персональное ведение, индивидуальные планы, еженедельные созвоны)",
        "merch": "Бесплатные новинки мерча (автоматическая отправка)",
        "stickers": "Все наборы стикеров",
        "free_pack": True,
    },
]

TIERS_BY_ID = {t["id"]: t for t in TIERS}

# Условия для всех уровней.
COMMON_PERKS = [
    "Бесплатная доставка всех заказов на весь период членства",
    "Бесплатный пак №4 с новым составом каждый месяц. Отдельно не продаётся",
    "Смена тарифа в любой момент с пропорциональным перерасчётом",
    "Членство можно приостановить на срок до 30 дней (например, из-за травмы или отпуска). Контент сохраняется",
]

SUBSCRIPTION_DAYS = 365


def get_tier(tier_id: int) -> dict | None:
    return TIERS_BY_ID.get(tier_id)


def membership_price(tier: dict, discount_percent: int = 0) -> int:
    price = tier["price_year"]
    return round(price * (1 - discount_percent / 100)) if discount_percent else price


def pack_discount_for(tier_id: int | None) -> float:
    """Возвращает скидку на сундуки для уровня. Без членства скидка равна нулю."""
    tier = TIERS_BY_ID.get(tier_id) if tier_id else None
    return tier["pack_discount"] if tier else 0.0


def tier_rank(tier_id: int) -> int:
    """Возвращает положение уровня в списке TIERS."""
    for i, t in enumerate(TIERS):
        if t["id"] == tier_id:
            return i
    return -1
