"""Everything that touches SQLite (the permanent copy of the data)."""
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime

SAMPLE_PRODUCTS = [
    (1, "Wireless Mouse", "Electronics", 850.0, 40),
    (2, "Mechanical Keyboard", "Electronics", 3200.0, 25),
    (3, "USB-C Cable", "Accessories", 250.0, 150),
    (4, "Notebook (A4)", "Stationery", 90.0, 300),
    (5, "Desk Lamp", "Home", 1200.0, 30),
    (6, "Water Bottle", "Home", 450.0, 75),
    (7, "Backpack", "Accessories", 1800.0, 20),
    (8, "Gel Pen Pack", "Stationery", 120.0, 200),
]


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Database:
    def __init__(self, path, delay_ms=0):
        self.path = path
        self.delay_ms = delay_ms
        self.init()

    @contextmanager
    def _connect(self):
        """Open a connection, save on success, undo on error, always close."""
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _delay(self):
        if self.delay_ms > 0:
            time.sleep(self.delay_ms / 1000)

    def init(self):
        with self._connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS products (
                       id         INTEGER PRIMARY KEY AUTOINCREMENT,
                       name       TEXT    NOT NULL,
                       category   TEXT    NOT NULL DEFAULT '',
                       price      REAL    NOT NULL CHECK (price >= 0),
                       stock      INTEGER NOT NULL CHECK (stock >= 0),
                       updated_at TEXT    NOT NULL
                   )"""
            )
            if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
                self._insert_samples(conn)

    def _insert_samples(self, conn):
        conn.executemany(
            "INSERT INTO products (id, name, category, price, stock, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [row + (now(),) for row in SAMPLE_PRODUCTS],
        )

    def reset(self):
        with self._connect() as conn:
            conn.execute("DELETE FROM products")
            self._insert_samples(conn)

    # "slow=False" is used only for display screens, so they are not counted or delayed.
    def list_products(self):
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM products ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def get_product(self, product_id, slow=True):
        if slow:
            self._delay()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        return dict(row) if row else None

    def insert_product(self, data):
        self._delay()
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO products (name, category, price, stock, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (data["name"], data["category"], data["price"], data["stock"], now()),
            )
            new_id = cursor.lastrowid
        return self.get_product(new_id, slow=False)

    def update_product(self, product):
        """Save a full product. Returns False if it does not exist."""
        self._delay()
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE products SET name = ?, category = ?, price = ?, stock = ?, "
                "updated_at = ? WHERE id = ?",
                (product["name"], product["category"], product["price"],
                 product["stock"], product["updated_at"], product["id"]),
            )
        return cursor.rowcount > 0

    def delete_product(self, product_id):
        self._delay()
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        return cursor.rowcount > 0
