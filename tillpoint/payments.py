"""Payment provider webhooks. The provider retries a delivery until it gets a 2xx, so events can repeat."""
import sqlite3

from . import db


class PaymentError(Exception):
    pass


class Payments:
    def __init__(self, conn):
        self.conn = conn

    def handle_event(self, event, now=None):
        """event: dict(id, type, order_id, amount_cents). Returns the order's status after the event."""
        if event.get("type") != "payment.succeeded":
            return None
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            order = self.conn.execute("SELECT * FROM orders WHERE id = ?", (event["order_id"],)).fetchone()
            if order is None:
                raise PaymentError(f"payment for unknown order {event['order_id']}")
            existing = self.conn.execute("SELECT 1 FROM payments WHERE event_id = ?", (event["id"],)).fetchone()
            if existing is not None:
                self.conn.execute("COMMIT")
                return order["status"]
            if order["status"] == "cancelled":
                raise PaymentError(f"order {order['id']} is cancelled")
            try:
                self.conn.execute(
                    "INSERT INTO payments (order_id, event_id, amount_cents, received_at) VALUES (?, ?, ?, ?)",
                    (order["id"], event["id"], event["amount_cents"], db.to_iso(now or db.utcnow())),
                )
            except sqlite3.IntegrityError:
                self.conn.execute("COMMIT")
                return order["status"]
            if order["status"] == "pending" and self.paid_cents(order["id"]) >= order["total_cents"]:
                self.conn.execute("UPDATE orders SET status = 'paid' WHERE id = ?", (order["id"],))
                self.conn.execute("COMMIT")
                return "paid"
            self.conn.execute("COMMIT")
            return order["status"]
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def paid_cents(self, order_id):
        row = self.conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) AS paid FROM payments WHERE order_id = ?", (order_id,)
        ).fetchone()
        return row["paid"]
