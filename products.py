"""Снимок каталога для фонового процесса и обработчиков Telegram."""
from collections.abc import Mapping
from contextlib import closing
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from uuid import uuid4

PAGE_SIZE = 5
DB_PATH = Path(os.environ.get("MUSCULATA_DATA_DIR", Path(__file__).parent)) / "catalog.db"
_lock = threading.Lock()
_cached = None


def money(kopeks):
    return kopeks // 100 if kopeks % 100 == 0 else Decimal(kopeks).scaleb(-2)


def valid_quantity(item, qty):
    return (item["stock"] and item.get("maximum") is not None
            and item["minimum"] <= qty <= item["maximum"] and qty % item["step"] == 0)


def increment(item, qty):
    if not item or not item["stock"] or item.get("maximum") is None:
        return 0
    amount = item["step"] if qty else item["minimum"]
    return amount if valid_quantity(item, qty + amount) else 0


class Catalog:
    def __init__(self, rows, packs, timestamp, version):
        self.items = {row["id"]: dict(row, price=money(row["kopeks"])) for row in rows}
        self.packs = {p["local_id"]: p for p in packs}
        self.categories = {}
        for row in rows:
            for cid, name in row["categories"]:
                self.categories[cid] = name
        self.timestamp = timestamp
        self.version = version

    def page(self, category_id, page):
        rows = [p for p in self.items.values() if category_id == -1 or
                any(cid == category_id for cid, _ in p["categories"])]
        start = page * PAGE_SIZE
        return rows[start:start + PAGE_SIZE], start + PAGE_SIZE < len(rows)


_EMPTY = Catalog([], [], 0, "")


def publish(rows, packs, started):
    if not rows:
        raise ValueError("Empty catalog")
    snapshot = Catalog(rows, packs, started, uuid4().hex)
    payload = json.dumps([rows, packs], ensure_ascii=False)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH, timeout=5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS catalog (
            slot INTEGER PRIMARY KEY, version TEXT, started REAL, payload TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS photos (
            cache_key TEXT PRIMARY KEY, file_id TEXT, saved REAL)""")
        changed = db.execute("""
            INSERT INTO catalog VALUES (1, ?, ?, ?)
            ON CONFLICT(slot) DO UPDATE SET version=excluded.version,
                started=excluded.started, payload=excluded.payload
            WHERE excluded.started >= catalog.started
        """, (snapshot.version, started, payload))
        if not changed.rowcount:
            raise ValueError("Superseded catalog")
        db.execute("DELETE FROM photos WHERE saved < ?", (time.time() - 86400,))
    return snapshot


def current():
    global _cached
    if not DB_PATH.exists():
        return _EMPTY
    with _lock, closing(sqlite3.connect(DB_PATH, timeout=3)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='catalog'").fetchone():
            return _EMPTY
        db.execute("BEGIN")
        row = db.execute("SELECT version, started FROM catalog WHERE slot=1").fetchone()
        if not row:
            return _EMPTY
        if _cached is None or row[0] != _cached.version:
            payload = db.execute("SELECT payload FROM catalog WHERE slot=1").fetchone()[0]
            _cached = Catalog(*json.loads(payload), row[1], row[0])
        return _cached


class _ProductIndex(Mapping):
    def __getitem__(self, key):
        return current().items[key]

    def __iter__(self):
        return iter(current().items)

    def __len__(self):
        return len(current().items)

    def values(self):
        return current().items.values()


PRODUCTS_BY_ID = _ProductIndex()
