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


def download(url, etag=None):
    if not url or catalog_sync.image_url(url) != url:
        raise ValueError("Invalid image URL")
    headers = {"If-None-Match": etag} if etag else {}
    with requests.get(url, headers=headers, stream=True, timeout=(4, 8), allow_redirects=False) as response:
        if etag and response.status_code == 304:
            return None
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
        image = ImageOps.exif_transpose(source)
        if "A" in image.getbands() or "transparency" in image.info:
            rgba = image.convert("RGBA")
            if not rgba.getbbox():
                raise ValueError("Empty image")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        jpeg = BytesIO()
        jpeg.name = "product.jpg"
        jpeg.etag = response.headers.get("ETag")
        image.convert("RGB").save(jpeg, "JPEG", quality=92, subsampling=0)
        jpeg.seek(0)
        return jpeg


def _photo(url, *, refresh=False):
    with closing(sqlite3.connect(products.DB_PATH, timeout=5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS image_cache (
            url TEXT PRIMARY KEY, jpeg BLOB NOT NULL, saved REAL NOT NULL, etag TEXT)""")
        if not any(row[1] == "etag" for row in db.execute("PRAGMA table_info(image_cache)")):
            db.execute("BEGIN IMMEDIATE")
            if not any(row[1] == "etag" for row in db.execute("PRAGMA table_info(image_cache)")):
                db.execute("ALTER TABLE image_cache ADD COLUMN etag TEXT")
                db.execute("UPDATE image_cache SET saved=0")
            db.commit()
        cached = db.execute("SELECT jpeg, saved, etag FROM image_cache WHERE url=?", (url,)).fetchone()
        if cached and not refresh and time.time() - cached[1] < 86400:
            return cached[0]
        started = time.time()
        try:
            photo = download(url, cached[2] if cached else None)
            if photo is None:
                db.execute("UPDATE image_cache SET saved=? WHERE url=? AND saved=?", (started, url, cached[1]))
                return cached[0]
            with photo:
                content = photo.getvalue()
        except (OSError, ValueError, requests.RequestException, Image.DecompressionBombError):
            return cached[0] if cached else None
        db.execute("""INSERT INTO image_cache(url, jpeg, saved, etag) VALUES (?, ?, ?, ?)
                      ON CONFLICT(url) DO UPDATE SET jpeg=excluded.jpeg, saved=excluded.saved, etag=excluded.etag
                      WHERE excluded.saved >= image_cache.saved""", (url, content, started, photo.etag))
        return content


def prefetch(catalog):
    urls = {p["photos"][0] for p in catalog.items.values() if p["photos"]}
    with ThreadPoolExecutor(max_workers=3) as pool:
        return sum(pool.map(lambda url: bool(_photo(url, refresh=True)), urls))


def send(product, bot_id, sender, placeholder):
    url = product["photos"][0] if product["photos"] else None
    data = _photo(url) if url else None
    if data:
        key = sha256(f"{bot_id}:{url}:".encode() + data).hexdigest()
        with closing(sqlite3.connect(products.DB_PATH)) as db:
            cached = db.execute("SELECT file_id FROM photos WHERE cache_key=? AND saved>?",
                                (key, time.time() - 86400)).fetchone()
        if cached:
            response = sender(cached[0])
            if response.get("ok") or response.get("error_code") != 400:
                return response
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
