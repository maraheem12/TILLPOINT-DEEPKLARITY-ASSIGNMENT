"""Product catalog backed directly by SQLite."""
from dataclasses import dataclass


class OutOfStock(Exception):
    def __init__(self, sku, wanted, available):
        super().__init__(f"{sku}: wanted {wanted}, {available} available")
        self.sku, self.wanted, self.available = sku, wanted, available


class UnknownProduct(Exception):
    pass


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    price_cents: int
    stock: int


class Catalog:
    def __init__(self, conn):
        self.conn = conn

    def add_product(self, sku, name, price_cents, stock=0):
        self.conn.execute(
            "INSERT INTO products (sku, name, price_cents, stock) VALUES (?, ?, ?, ?)",
            (sku, name, price_cents, stock),
        )

    def get_product(self, sku):
        row = self.conn.execute("SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
        if row is None:
            raise UnknownProduct(sku)
        return Product(row["sku"], row["name"], row["price_cents"], row["stock"])

    def update_price(self, sku, price_cents):
        if price_cents < 0:
            raise ValueError("price must not be negative")
        cur = self.conn.execute("UPDATE products SET price_cents = ? WHERE sku = ?", (price_cents, sku))
        if cur.rowcount == 0:
            raise UnknownProduct(sku)

    def reserve(self, sku, qty):
        """Atomically take qty units out of stock, or raise OutOfStock."""
        if qty <= 0:
            raise ValueError("quantity must be positive")
        cur = self.conn.execute(
            "UPDATE products SET stock = stock - ? WHERE sku = ? AND stock >= ?",
            (qty, sku, qty),
        )
        if cur.rowcount == 0:
            product = self.get_product(sku)
            raise OutOfStock(sku, qty, product.stock)

    def release(self, sku, qty):
        """Put qty units back into stock."""
        cur = self.conn.execute("UPDATE products SET stock = stock + ? WHERE sku = ?", (qty, sku))
        if cur.rowcount == 0:
            raise UnknownProduct(sku)
