"""Фотографии из медиатеки магазина, с кэшем Telegram file_id."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import sqlite3
import time

from PIL import Image, ImageOps
import requests

import catalog_sync
import products

MAX_BYTES = 8 * 1024 * 1024


def download(url):
    if not url or catalog_sync.image_url(url) != url:
        raise ValueError("Invalid image URL")
    with requests.get(url, stream=True, timeout=(4, 8), allow_redirects=False) as response:
        if response.status_code != 200 or not response.headers.get("Content-Type", "").startswith("image/"):
            raise ValueError("Invalid image response")
        raw = BytesIO()
        for part in response.iter_content(65536):
            if raw.tell() + len(part) > MAX_BYTES:
                raise ValueError("Image too large")
            raw.write(part)
    with Image.open(raw, formats=["JPEG", "WEBP", "PNG"]) as source:
        if source.width * source.height > 20000000:
            raise ValueError("Image too large")
        source.thumbnail((1280, 1280))
        jpeg = BytesIO()
        jpeg.name = "product.jpg"
        ImageOps.exif_transpose(source).convert("RGB").save(jpeg, "JPEG", quality=88)
        jpeg.seek(0)
        return jpeg


def _photo(url):
    with closing(sqlite3.connect(products.DB_PATH, timeout=5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS image_cache (
            url TEXT PRIMARY KEY, jpeg BLOB NOT NULL, saved REAL NOT NULL)""")
        cached = db.execute("SELECT jpeg, saved FROM image_cache WHERE url=?", (url,)).fetchone()
        if cached and time.time() - cached[1] < 86400:
            return cached[0]
        try:
            with download(url) as photo:
                content = photo.getvalue()
        except (OSError, ValueError, requests.RequestException, Image.DecompressionBombError):
            return cached[0] if cached else None
        db.execute("INSERT OR REPLACE INTO image_cache VALUES (?, ?, ?)", (url, content, time.time()))
        return content


def prefetch(catalog):
    urls = {p["photos"][0] for p in catalog.items.values() if p["photos"]}
    with ThreadPoolExecutor(max_workers=3) as pool:
        return sum(pool.map(lambda url: bool(_photo(url)), urls))


def send(product, bot_id, sender, placeholder):
    if product["photos"]:
        url = product["photos"][0]
        key = sha256(f"{bot_id}:{url}".encode()).hexdigest()
        with closing(sqlite3.connect(products.DB_PATH)) as db:
            cached = db.execute("SELECT file_id FROM photos WHERE cache_key=? AND saved>?",
                                (key, time.time() - 86400)).fetchone()
        if cached:
            response = sender(cached[0])
            if response.get("ok") or response.get("error_code") != 400:
                return response
        data = _photo(url)
        if data:
            with BytesIO(data) as photo:
                photo.name = "product.jpg"
                response = sender(photo)
            if response.get("ok"):
                sizes = response["result"].get("photo")
                if sizes:
                    with closing(sqlite3.connect(products.DB_PATH)) as db, db:
                        db.execute("INSERT OR REPLACE INTO photos VALUES (?, ?, ?)",
                                   (key, sizes[-1]["file_id"], time.time()))
                return response
            if response.get("error_code") != 400:
                return response
    with open(placeholder, "rb") as photo:
        return sender(photo)
