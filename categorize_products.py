"""
categorize_products.py — черновая (примерная) разбивка каталога по
категориям на основе ключевых слов в названии товара.

ЗАЧЕМ: пока Фёдор не даёт категории через API, а на сервере все товары
свалены в одну "Все товары" — с таким количеством позиций каталог в
боте невозможно нормально листать. Это временное решение — раскладывает
по смыслу настолько хорошо, насколько это можно сделать по одним только
названиям, БЕЗ претензии на 100% точность. Часть позиций (особенно
батончики/напитки/аксессуары со смешанными названиями) может лечь не
туда — это ожидаемо, лучше грубая структура, чем вообще без неё.

ЗАПУСКАТЬ НА СЕРВЕРЕ (там лежит настоящий актуальный products.json):
    cd /opt/musculata_bot
    source venv/bin/activate
    python3 categorize_products.py

Создаёт products_categorized.json — НЕ перезаписывает products.json
автоматически, чтобы можно было сначала посмотреть глазами, что
получилось, прежде чем заменять боевой файл.
"""

import json
import re

# Порядок ВАЖЕН — проверяем сверху вниз, первое совпадение побеждает.
# Более специфичные правила должны идти РАНЬШЕ общих (например,
# "казеин" раньше общего "протеин", "изолят" тоже раньше общего whey).
RULES: list[tuple[str, list[str]]] = [
    ("Протеин (казеиновый)", [r"casein", r"казеин"]),
    ("Гейнеры", [r"gainer", r"mass\s*xxl", r"serious mass", r"mega gainer",
                 r"critical mass", r"slow carb", r"masse?\s*\d", r"solid mass"]),
    ("Креатин", [r"creatine", r"креатин", r"crea\s*x", r"creapure"]),
    ("Протеин (сывороточный)", [r"whey", r"isolate", r"изолят", r"prostar",
                                  r"hydro\s*beef", r"protein powder", r"matrix\s*907",
                                  r"trophix"]),
    ("BCAA / EAA / Аминокислоты", [r"\bbcaa\b", r"\beaa\b", r"amino", r"аминокисл"]),
    ("Л-карнитин", [r"l-?carnitine", r"карнитин", r"carnimax"]),
    ("Предтренировочные комплексы", [
        r"pre-?work", r"предтрен", r"psychotic", r"jack\s*3d", r"мезоморф",
        r"mesomorph", r"stimul\s*8", r"\bpump\b", r"booster(?!\s*\(li)", r"nitro bolon",
        r"c5\s*(extreme|supercharge)", r"spartan fury", r"n\.?o\.?-?xplode",
    ]),
    ("Жиросжигатели", [r"fat\s*burn", r"жиросжигат", r"\blipo[\s-]?6\b", r"thermo\s*shape",
                        r"термо", r"black spider", r"oxyelite", r"black mamba", r"lipo system"]),
    ("Цитруллин", [r"citrulline", r"цитрулин", r"citruline"]),
    ("Глутамин", [r"glutamine", r"глютамин", r"глутамин"]),
    ("Бета-Аланин", [r"beta[\s-]?alanine", r"бета[\s-]?аланин"]),
    ("Аргинин (AAKG)", [r"\baakg\b", r"arginine", r"аргинин"]),
    ("Коллаген", [r"collagen", r"коллаген"]),
    ("Суставы и связки", [r"glucosamine", r"chondroitin", r"глюкозамин", r"хондроитин",
                            r"joint", r"сустав", r"hyaluronic", r"гиалурон"]),
    # ГАМК/5-HTP — раньше "Витаминов": в таких товарах часто в скобках
    # упоминается "with Vitamin B-6" как второстепенный ингредиент,
    # но сам товар назван по основному действующему веществу (GABA).
    ("ГАМК / сон / нервная система", [r"\bgaba\b", r"5-?htp", r"мелатонин", r"melatonin"]),
    ("Витамины и минералы", [
        r"vitamin", r"витамин", r"multivit", r"мульти\s*(вит|вум|мен|pak|pack)",
        r"multi\s*(wom[ae]n|men)\b", r"zinc", r"цинк", r"magnesium", r"магни",
        r"calcium", r"кальций", r"iron\b", r"железо", r"selenium", r"селен",
        r"zma", r"omega", r"омега", r"фолиев", r"folic", r"йод\b", r"iodine",
        r"хром\b", r"chromium", r"daily max", r"opti\s*(men|women)",
        r"animal (flex|pak)", r"\beve\b",
    ]),
    ("Тестобустеры и либидо", [r"yohimbe", r"tribulus", r"тестобустер", r"libido",
                                 r"testo", r"potency", r"aphrodisiac"]),
    ("Изотоники и энергетики", [
        r"isotonic", r"изотоник", r"energy drink", r"энерджи", r"напиток",
        r"guarana", r"гуарана", r"aqua protein", r"invoke", r"wow energy",
    ]),
    ("Батончики и сладости", [
        r"батончик", r"\bbar\b", r"печенье", r"cookie", r"пирожное",
        r"вафельн", r"suffle", r"суфле", r"шоколад(?!ная\s*кислота)", r"пироженн",
        r"тортик", r"чипсы", r"chips", r"мюсли", r"конфет",
    ]),
    ("Аксессуары", [
        r"shaker", r"шейкер", r"bottle", r"бутылка", r"лямки", r"носки",
        r"мерная ложка",
    ]),
]

DEFAULT_CATEGORY = "Другое"


def categorize(name: str) -> str:
    lowered = name.lower()
    for category, patterns in RULES:
        for pattern in patterns:
            if re.search(pattern, lowered):
                return category
    return DEFAULT_CATEGORY


def main():
    with open("products.json", encoding="utf-8") as f:
        products = json.load(f)

    for p in products:
        p["category"] = categorize(p["name"])

    with open("products_categorized.json", "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False, indent=2)

    # Сводка — сколько товаров попало в каждую категорию, чтобы можно
    # было быстро прикинуть глазами, разумно ли распределилось.
    counts: dict[str, int] = {}
    for p in products:
        counts[p["category"]] = counts.get(p["category"], 0) + 1

    print(f"Всего товаров: {len(products)}\n")
    print("Распределение по категориям:")
    for cat, count in sorted(counts.items(), key=lambda x: -x[1]):
        marker = "  ⚠️" if cat == DEFAULT_CATEGORY else ""
        print(f"  {cat}: {count}{marker}")

    default_count = counts.get(DEFAULT_CATEGORY, 0)
    if default_count:
        print(f"\n⚠️ {default_count} товаров не удалось классифицировать (ушли в «{DEFAULT_CATEGORY}») —")
        print("   стоит просмотреть их отдельно и либо добавить правило, либо разложить руками.")
        print("   Примеры таких товаров:")
        shown = 0
        for p in products:
            if p["category"] == DEFAULT_CATEGORY and shown < 15:
                print(f"     - {p['name']}")
                shown += 1

    print(f"\n✅ Результат сохранён в products_categorized.json")
    print("   Файл products.json НЕ тронут — сначала глянь результат,")
    print("   и если устраивает, сам замени: cp products_categorized.json products.json")


if __name__ == "__main__":
    main()
