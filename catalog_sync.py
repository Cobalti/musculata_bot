"""Чтение WooCommerce и проверка товарных ID через API MUSCULATA."""
from decimal import Decimal
from html import unescape
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit

import requests

import packs
import products

SITE = "https://mashinabodystore.ru"
PUBLIC = SITE + "/wp-json/wc/store/v1/products"
PRIVATE = SITE + "/wp-json/v2/integrations/musculata/products"
INTERVAL = 600
logger = logging.getLogger("catalog")


class CatalogAuthError(ValueError):
    pass


def clean(value):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", value or "")).split())


def valid_id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("Invalid WooCommerce ID")
    return value


def image_url(value):
    if not isinstance(value, str):
        return ""
    parsed = urlsplit(value)
    if (parsed.scheme == "https" and parsed.netloc == "mashinabodystore.ru"
            and parsed.path.startswith("/wp-content/") and not parsed.query and not parsed.fragment):
        return value
    return ""


def amount(value, scale):
    if type(scale) is not int or not 0 <= scale <= 6:
        raise ValueError("Invalid price precision")
    price = Decimal(str(value)) * (Decimal(10) ** (2 - scale))
    if not price.is_finite() or not 0 <= price < 2**63 or price != price.to_integral_value():
        raise ValueError("Invalid price")
    return int(price)


def _pages(session, url, token, deadline, **params):
    rows = []
    expected = None
    ids = set()
    for page in range(1, 1001):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Catalog deadline")
        response = session.get(url, params=dict(params, page=page),
                               headers={"X-Bot-Token": token} if token else {},
                               allow_redirects=False, timeout=(min(4, left), min(10, left)))
        if token and response.status_code in (401, 403):
            raise CatalogAuthError(f"Catalog HTTP {response.status_code}")
        if response.status_code != 200:
            raise ValueError(f"Catalog HTTP {response.status_code}")
        data = response.json()
        if token:
            if data["page"] != page:
                raise ValueError("Unexpected page")
            info = int(data["total"]), int(data["total_pages"])
            batch = data["items"]
        else:
            info = int(response.headers["X-WP-Total"]), int(response.headers["X-WP-TotalPages"])
            batch = data
            if "sku" in params and page == 1 and info[0] == 0 and batch == []:
                return []
        if not isinstance(batch, list) or not batch or info[1] < page or expected not in (None, info):
            raise ValueError("Incomplete catalog")
        expected = info
        for row in batch:
            pid = valid_id(row["id"])
            if pid in ids:
                raise ValueError("Duplicate WooCommerce ID")
            ids.add(pid)
            rows.append(row)
        if page == info[1]:
            if len(rows) != info[0]:
                raise ValueError("Product count changed")
            return rows
    raise ValueError("Too many pages")


def _special_index(rows):
    index = {}
    for parent in rows:
        role = parent["role"]
        for item in parent.get("variations") or [parent]:
            pid = valid_id(item["id"])
            if pid in index or (item is not parent and item["parent_id"] != parent["id"]):
                raise ValueError("Invalid variation mapping")
            index[pid] = dict(item, role=role)
    return index


def _stock(row):
    return row["orderable"] is True and row["stock_status"] == "instock"


def _pack_links(index):
    mapping = json.loads(os.getenv("MUSCULATA_PACK_IDS") or "{}")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("Duplicate pack mapping")
    links = []
    for local_id, pid in mapping.items():
        local_id = int(local_id)
        item = index.get(valid_id(pid))
        if not packs.is_pack_id(local_id):
            raise ValueError("Unknown pack")
        if (item and item["role"] == "pack" and _stock(item)
                and amount(item["price"], 0) == packs.price_for(local_id) * 100):
            links.append({"local_id": local_id, "id": pid})
    return links


def _match_sku(item, private, lookup):
    sku = item.get("sku")
    other = private.get("sku") if private else None
    if not sku or not other or sku == other:
        return sku, True
    # Store API форматирует двойной дефис в артикуле как HTML-код тире.
    if lookup and "," not in other and other.replace("--", "&#8212;") == sku:
        matches = lookup(other)
        if len(matches) == 1 and matches[0]["id"] == item["id"] and matches[0].get("sku") == sku:
            return other, True
    return sku, False


def normalize(public, special, *, lookup=None):
    index = _special_index(special)
    parents = {item["id"]: item for item in public if item["type"] == "variable"}
    result = []
    seen = set()
    for item in public:
        if item["type"] == "variable":
            continue
        pid = valid_id(item["id"])
        if pid in seen:
            raise ValueError("Duplicate product")
        seen.add(pid)
        private = index.get(pid)
        if private and private["role"] in ("pack", "tier"):
            continue
        if packs.is_pack_id(pid):
            raise ValueError("Product ID overlaps a local pack")
        parent = parents.get(item.get("parent"), {})
        name = clean(item["name"])
        if not name:
            raise ValueError("Empty name")
        prices = item["prices"]
        if prices["currency_code"] != "RUB":
            raise ValueError("Unexpected currency")
        kopeks = amount(prices["price"], prices["currency_minor_unit"])
        cats = item.get("categories") or parent.get("categories") or []
        categories = [[valid_id(c["id"]), clean(c["name"])] for c in cats if c.get("name")]
        brands = item.get("brands") or parent.get("brands") or []
        images = item.get("images") or parent.get("images") or []
        photos = [image_url(x["src"]) for x in images if image_url(x.get("src"))]
        sku, sku_matches = _match_sku(item, private, lookup)
        verified = bool(private and private["role"] is None
                        and (private.get("parent_id") or 0) == (item.get("parent") or 0)
                        and sku_matches
                        and private.get("price") not in (None, "")
                        and amount(private["price"], 0) == kopeks)
        available = (item["is_in_stock"] is True and item["is_purchasable"] is True
                     and not item.get("is_on_backorder") and kopeks > 0
                     and item["type"] in ("simple", "variation")
                     and (not private or _stock(private)))
        limits = item.get("add_to_cart") or {}
        minimum = limits.get("minimum", 1)
        step = limits.get("multiple_of", 1)
        maximum = limits.get("maximum")
        if available:
            if (type(minimum) is not int or minimum <= 0 or type(step) is not int or step <= 0
                    or type(maximum) is not int or maximum < 0):
                raise ValueError("Invalid quantity limits")
            if item.get("sold_individually"):
                maximum = min(maximum, 1)
            minimum = ((minimum + step - 1) // step) * step
            available = minimum <= maximum
        result.append(dict(
            id=pid, name=name, sku=sku, kopeks=kopeks, verified=verified,
            stock=available, minimum=minimum, maximum=maximum, step=step,
            photos=photos, categories=categories or [[-2, "Без категории"]],
            brand=", ".join(clean(x["name"]) for x in brands),
            description=clean(item.get("short_description") or item.get("description")
                              or parent.get("short_description") or parent.get("description")),
        ))
    return result, _pack_links(index)


def refresh(*, checkout=False):
    started = time.time()
    deadline = time.monotonic() + (14 if checkout else 120)
    token = os.environ.get("X_BOT_TOKEN", "").strip()
    if checkout and not token:
        raise ValueError("MUSCULATA token unavailable")
    with requests.Session() as session:
        session.trust_env = False
        public = _pages(session, PUBLIC, None, deadline, per_page=100)
        parents = [x for x in public if x["type"] == "variable"]
        if parents:
            variants = _pages(session, PUBLIC, None, deadline, per_page=100, type="variation")
            actual = {(v["parent"], v["id"]) for v in variants}
            if any((p["id"], v["id"]) not in actual for p in parents for v in p["variations"]):
                raise ValueError("Incomplete variations")
            public.extend(variants)
        try:
            special = _pages(session, PRIVATE, token, deadline) if token else []
        except CatalogAuthError as exc:
            if checkout:
                raise
            logger.warning("MUSCULATA API: %s. Только просмотр витрины.", exc)
            special = []
        if not special and any(p["verified"] for p in products.current().items.values()):
            raise CatalogAuthError("Cannot replace a verified catalog with a public snapshot")

        def lookup(sku):
            return _pages(session, PUBLIC, None, deadline, sku=sku)

        rows, links = normalize(public, special, lookup=lookup)
    if time.monotonic() > deadline:
        raise TimeoutError("Catalog deadline")
    if special and not any(row["verified"] for row in rows):
        raise ValueError("No matching WooCommerce IDs")
    return products.publish(rows, links, started)


def start():
    def loop():
        while True:
            started = time.monotonic()
            try:
                catalog = refresh()
                logger.info("Каталог обновлён, товаров %d, подтверждено %d",
                            len(catalog.items), sum(p["verified"] for p in catalog.items.values()))
                from catalog_photos import prefetch
                prefetch(catalog)
                delay = INTERVAL
            except Exception as exc:
                logger.warning("Обновление каталога не выполнено (%s)", type(exc).__name__)
                delay = 60
            time.sleep(max(1, delay - (time.monotonic() - started)))

    threading.Thread(target=loop, name="catalog-sync", daemon=True).start()
