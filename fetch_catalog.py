"""
Выгружает каталог mashinabodystore.ru. Для запуска нужен доступ к сайту и X_BOT_TOKEN в .env.

    cd /opt/musculata_bot
    source venv/bin/activate
    python3 fetch_catalog.py

real_products.json содержит товары, real_packs.json содержит сундуки,
real_tiers.json содержит уровни членства. API не передаёт категории.
Обычные товары попадают в раздел «Все товары».
"""

import json
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv()

X_BOT_TOKEN = os.environ.get("X_BOT_TOKEN", "")
PRODUCTS_ENDPOINT = os.environ.get(
    "SITE_PRODUCTS_ENDPOINT",
    "https://mashinabodystore.ru/wp-json/v2/integrations/musculata/products",
)

if not X_BOT_TOKEN:
    print("❌ В .env не задан X_BOT_TOKEN. Выгрузка остановлена.")
    sys.exit(1)


def fetch_all_pages() -> list[dict]:
    """Скачивает все страницы каталога, возвращает плоский список товаров-строк API как есть."""
    all_items = []
    page = 1
    while True:
        resp = requests.get(
            PRODUCTS_ENDPOINT,
            params={"page": page},
            headers={"X-Bot-Token": X_BOT_TOKEN},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        all_items.extend(data["items"])
        total_pages = data.get("total_pages", 1)
        print(f"  Страница {page}/{total_pages}: получено {len(data['items'])} позиций")
        if page >= total_pages:
            break
        page += 1
    return all_items


def expand_product(item: dict) -> list[dict]:
    """Разворачивает варианты товара в отдельные позиции каталога."""
    if item.get("variations"):
        return [
            {"id": v["id"], "name": v["name"], "price": v["price"], "stock_status": v["stock_status"],
             "orderable": v["orderable"]}
            for v in item["variations"]
        ]
    return [{
        "id": item["id"], "name": item["name"], "price": item["price"],
        "stock_status": item["stock_status"], "orderable": item["orderable"],
    }]


def main():
    print(f"Скачиваю каталог с {PRODUCTS_ENDPOINT} ...")
    raw_items = fetch_all_pages()
    print(f"\nВсего товаров (верхнего уровня, до разворота вариантов): {len(raw_items)}")

    products, packs, tiers = [], [], []

    for item in raw_items:
        role = item.get("role")
        if role == "pack":
            packs.append(item)
        elif role == "tier":
            tiers.append(item)
        else:
            for expanded in expand_product(item):
                if not expanded["orderable"] or expanded["stock_status"] == "outofstock":
                    continue  # не показываем в боте то, что нельзя купить
                products.append({
                    "id": expanded["id"],
                    "name": expanded["name"],
                    "price": int(float(expanded["price"])),
                    # API не передаёт категории.
                    "category": "Все товары",
                })

    with open("real_products.json", "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False, indent=2)

    with open("real_packs.json", "w", encoding="utf-8") as f:
        json.dump(packs, f, ensure_ascii=False, indent=2)

    with open("real_tiers.json", "w", encoding="utf-8") as f:
        json.dump(tiers, f, ensure_ascii=False, indent=2)

    print("\n✅ Готово:")
    print(f"   real_products.json: товаров в наличии {len(products)}")
    print(f"   real_packs.json: сундуков {len(packs)}")
    print(f"   real_tiers.json: уровней членства {len(tiers)}")
    print("\nПаки, которые нашлись:")
    for p in packs:
        print(f"   id={p['id']} | {p['name']} | {p['price']} ₽")
    print("\nУровни членства, которые нашлись:")
    for t in tiers:
        print(f"   id={t['id']} | {t['name']} | {t['price']} ₽")


if __name__ == "__main__":
    main()
