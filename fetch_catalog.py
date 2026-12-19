"""Однократная синхронизация. Выполняет только GET к каталогу сайта."""
import argparse
import getpass
import os
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ask-token", action="store_true", help="Скрытый ввод X_BOT_TOKEN для этой проверки")
    args = parser.parse_args()
    load_dotenv()
    if args.ask_token:
        if not sys.stdin.isatty():
            raise SystemExit("Нужен интерактивный терминал")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("X_BOT_TOKEN: ").strip()
        if not token:
            raise SystemExit("Отменено")
        os.environ["X_BOT_TOKEN"] = token
    os.environ.setdefault("MUSCULATA_DATA_DIR", str(Path(__file__).parent / ".local-data"))
    import catalog_sync
    try:
        catalog = catalog_sync.refresh()
    except Exception as exc:
        detail = str(exc) if type(exc) is ValueError and str(exc).startswith(("Catalog HTTP ", "No matching WooCommerce", "Incomplete catalog", "Product ID overlaps", "Superseded catalog")) else type(exc).__name__
        raise SystemExit(f"Синхронизация не выполнена: {detail}") from None
    print(f"Товаров: {len(catalog.items)}, категорий в меню: {len(catalog.categories)}")
    print("Подтверждено MUSCULATA:", sum(p["verified"] for p in catalog.items.values()))


if __name__ == "__main__":
    main()
