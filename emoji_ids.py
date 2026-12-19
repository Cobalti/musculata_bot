"""ID кастомных эмодзи из набора MUSCULATA_Emoji_v2."""

SWORD = "5388630020132480466"
SHIELD = "5388675649865036560"
SCROLL = "5389084693960368867"
DIAMOND = "5388679897587686761"
DROP = "5388729796517734456"
GHOST = "5388618226152283026"
NEWS = "5388736230378742714"
PENCIL = "5388619875419725995"
DAGGER = "5391067538627008604"
BOX_BASIC = "5389057274889152058"
BOX_MEDIUM = "5388917379214382852"
BOX_PREMIUM = "5390840768648749125"
EMERALD = "5388584768357049596"
POTION_RED = "5388964121343467263"
POTION_ORANGE = "5389108054287491997"
POTION_GREEN = "5389030066271330857"
POTION_BLUE = "5388578493409829655"
POTION_PURPLE = "5389106014178025612"


_CATEGORIES = {
    SWORD: ("Протеин (сывороточный)", "Протеин(казеиновый)", "Протеины",
            "Сывороточный протеин", "Изолят сывороточного протеина", "Казеиновый протеин"),
    SHIELD: ("Гейнеры", "Углеводы"),
    DIAMOND: ("Креатин", "Витамины и минералы", "Креатин в капсулах", "Креатин в порошке"),
    DROP: ("Цинк", "ZMA", "L-карнитин", "Л-карнитин в ампулах", "Жирные кислоты (Омега-3)"),
    POTION_RED: ("Предтренировочные комплексы",),
    POTION_BLUE: ("Аргинин (AAKG)", "Аргинин"),
    POTION_ORANGE: ("Бета-Аланин",),
    POTION_GREEN: ("Глутамин",),
    POTION_PURPLE: ("Цитруллин",),
}
_BY_NAME = {name.casefold(): icon for icon, names in _CATEGORIES.items() for name in names}
_BY_ID = {
    251: SWORD, 294: SWORD, 271: SWORD, 305: SWORD, 334: SHIELD,
    289: DIAMOND, 286: DIAMOND, 279: DROP, 273: DROP, 376: DROP,
    263: POTION_RED, 252: POTION_BLUE, 275: POTION_ORANGE,
}


def category_icon(category_id, name):
    return _BY_ID.get(category_id) or _BY_NAME.get(name.strip().casefold())


def product_icon(product):
    if product and any(category_icon(cid, name) for cid, name in product["categories"]):
        return SWORD
    return None
