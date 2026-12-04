"""Состав и расчёт цен «Военных Сундуков» в каталоге."""

PACK_ID_OFFSET = 10000

BASE_DISCOUNT = 0.15
# Наценка добавляется после расчёта скидок от розничной суммы.
PRICE_SURCHARGE = 400


def _pack(pack_id: int, name: str, tagline: str, items: list[tuple[str, str, int]],
          gift: str | None = None) -> dict:
    retail_total = sum(price for _, _, price in items)
    return {
        "id": pack_id,
        "name": name,
        "tagline": tagline,
        "items": [{"name": n, "brand": b, "price": p} for n, b, p in items],
        "retail_total": retail_total,
        "gift": gift,
    }


PACKS = [
    _pack(
        pack_id=PACK_ID_OFFSET + 1,
        name="Здоровье",
        tagline="Забота о теле для долгой службы",
        items=[
            ("NOW Foods Omega 3", "NOW Foods", 2703),
            ("Maxler Magnesium Glycinate Liquid 25 ml х14", "Maxler", 2552),
            ("Maxler Daily Max/Women", "Maxler", 2100),
            ("Nature Foods GABA 500mg 90 caps", "Nature Foods", 2200),
            ("Nature Foods Zinc Picolinate 60 caps", "Nature Foods", 2200),
            ("Bounty Protein Powder", "Mars Inc.", 4199),
        ],
        gift="Таблетница в подарок (~500 ₽)",
    ),
    _pack(
        pack_id=PACK_ID_OFFSET + 2,
        name="Качалка",
        tagline="Снаряжение для взятия зала штурмом",
        items=[
            ("Applied Nutrition Whey 2200g", "Applied Nutrition", 11000),
            ("Nature Foods Creatine 500g", "Nature Foods", 3590),
            ("Optimum Nutrition Opti-Women/Opti-Men 60 caps", "Optimum Nutrition", 3690),
            ("Trec Nutrition Citrulline 240 порошок (арбуз)", "Trec Nutrition", 2278),
            ("Nature Foods Multi PM", "Nature Foods", 2890),
            ("NOW Foods Super Omega 3/3D", "NOW Foods", 3590),
        ],
        gift="Шейкер в подарок",
    ),
    _pack(
        pack_id=PACK_ID_OFFSET + 3,
        name="Эксклюзив",
        tagline="Редкие трофеи, которых нет в обычной оружейной",
        items=[
            ("Maxler/NOW Krealkalin", "Maxler", 5500),
            ("Mutant ZM8+ 90 caps", "Mutant", 3200),
            ("Maxler Marine Collagen Hyaluronic Acid Complex 60 softgels", "Maxler", 3200),
            ("Applied Nutrition ISO-XP 850 Gr", "Applied Nutrition", 6752),
            ("Trec Nutrition L-Carnitine 3000 1000 ml", "Trec Nutrition", 3600),
            ("Trec Nutrition Vitargo Electro Energy 1050g", "Trec Nutrition", 5500),
            ("Nature Foods Libidobooster Men's Formula 60 caps", "Nature Foods", 2400),
        ],
    ),
]

PACKS_BY_ID = {p["id"]: p for p in PACKS}


def is_pack_id(item_id: int) -> bool:
    return item_id in PACKS_BY_ID


def get_pack(pack_id: int) -> dict | None:
    return PACKS_BY_ID.get(pack_id)


def pack_as_cart_item(pack_id: int, tier_id: int | None = None) -> dict:
    """Складывает скидки от розницы и добавляет наценку после округления."""
    import subscription_tiers

    p = PACKS_BY_ID.get(pack_id)
    if not p:
        return {"id": pack_id, "name": "Неизвестный сундук", "price": 0}

    tier_discount = subscription_tiers.pack_discount_for(tier_id)
    total_discount = BASE_DISCOUNT + tier_discount
    price = round(p["retail_total"] * (1 - total_discount)) + PRICE_SURCHARGE
    return {"id": pack_id, "name": f"Сундук «{p['name']}»", "price": price}


def price_for(pack_id: int, tier_id: int | None = None) -> int:
    """Итоговая цена пака с учётом скидки членства (складываются, см. pack_as_cart_item)."""
    return pack_as_cart_item(pack_id, tier_id)["price"]


def total_discount_percent(pack_id: int, tier_id: int | None = None) -> int:
    """Экономия относительно розницы после округления цены и наценки."""
    retail_total = PACKS_BY_ID[pack_id]["retail_total"]
    return round(100 * (retail_total - price_for(pack_id, tier_id)) / retail_total)
