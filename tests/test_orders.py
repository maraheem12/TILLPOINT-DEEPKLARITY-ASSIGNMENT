import os
import tempfile
import unittest
from datetime import datetime, timezone

from tillpoint import db, reports
from tillpoint.api import App
from tillpoint.catalog import OutOfStock


class OrderDeskTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect()
        self.app = App(self.conn)
        self.app.catalog.add_product("MUG", "Mug", 1200, stock=10)
        self.app.catalog.add_product("TEE", "T-shirt", 2500, stock=3)
        self.conn.execute("INSERT INTO coupons (code, kind, value) VALUES ('TEN', 'percent', 10)")

    def test_order_totals_with_tax(self):
        order = self.app.orders.create("ana", [("MUG", 2), ("TEE", 1)], region="CA")
        self.assertEqual(order["subtotal_cents"], 4900)
        self.assertEqual(order["tax_cents"], 355)
        self.assertEqual(order["total_cents"], 5255)
        self.assertEqual(self.app.catalog.get_product("MUG").stock, 8)

    def test_coupon_takes_ten_percent(self):
        order = self.app.orders.create("ana", [("MUG", 1)], coupon_code="TEN")
        self.assertEqual(order["discount_cents"], 120)
        self.assertEqual(order["total_cents"], 1080)

    def test_out_of_stock(self):
        with self.assertRaises(OutOfStock):
            self.app.orders.create("ana", [("TEE", 4)])
        self.assertEqual(self.app.catalog.get_product("TEE").stock, 3)

    def test_payment_marks_order_paid(self):
        order = self.app.orders.create("ana", [("MUG", 1)])
        status, payload = self.app.handle("POST", "/webhooks/payments", {
            "id": "evt_1", "type": "payment.succeeded", "order_id": order["id"], "amount_cents": 1200})
        self.assertEqual((status, payload["status"]), (200, "paid"))

    def test_cancel_paid_order_restocks(self):
        order = self.app.orders.create("ana", [("TEE", 2)])
        self.app.payments.handle_event(
            {"id": "evt_2", "type": "payment.succeeded", "order_id": order["id"], "amount_cents": 5000})
        self.app.orders.cancel(order["id"])
        self.assertEqual(self.app.catalog.get_product("TEE").stock, 3)

    def test_daily_sales(self):
        order = self.app.orders.create("ana", [("MUG", 1)])
        noon = datetime(2025, 3, 10, 12, 0, tzinfo=timezone.utc)
        self.app.payments.handle_event(
            {"id": "evt_3", "type": "payment.succeeded", "order_id": order["id"], "amount_cents": 1200}, now=noon)
        self.assertEqual(reports.daily_sales(self.conn, "2025-03-10"),
                         {"day": "2025-03-10", "revenue_cents": 1200, "orders": 1})

    def test_price_change(self):
        self.app.handle("PUT", "/products/MUG", {"price_cents": 1500})
        self.assertEqual(self.app.catalog.get_product("MUG").price_cents, 1500)

    def test_webhook_retry_is_idempotent(self):
        order = self.app.orders.create("ana", [("MUG", 1)])
        day = datetime(2025, 3, 10, 12, 0, tzinfo=timezone.utc)
        evt = {"id": "evt_retry_1", "type": "payment.succeeded", "order_id": order["id"], "amount_cents": 1200}
        self.assertEqual(self.app.payments.handle_event(evt, now=day), "paid")
        self.assertEqual(self.app.payments.handle_event(evt, now=day), "paid")
        self.assertEqual(self.app.payments.paid_cents(order["id"]), 1200)
        self.assertEqual(
            reports.daily_sales(self.conn, "2025-03-10"),
            {"day": "2025-03-10", "revenue_cents": 1200, "orders": 1},
        )

    def test_cancel_pending_order_restocks(self):
        order = self.app.orders.create("ana", [("TEE", 2)])
        self.assertEqual(self.app.catalog.get_product("TEE").stock, 1)
        self.app.orders.cancel(order["id"])
        self.assertEqual(self.app.catalog.get_product("TEE").stock, 3)
        # Cancelling an already-cancelled order is idempotent and does not double-restock.
        self.app.orders.cancel(order["id"])
        self.assertEqual(self.app.catalog.get_product("TEE").stock, 3)

    def test_tax_calculated_after_coupon_discount(self):
        order = self.app.orders.create("ana", [("MUG", 2)], region="CA", coupon_code="TEN")
        self.assertEqual(order["subtotal_cents"], 2400)
        self.assertEqual(order["discount_cents"], 240)
        self.assertEqual(order["tax_cents"], 157)
        self.assertEqual(order["total_cents"], 2317)

    def test_daily_sales_with_timezone_offset(self):
        order1 = self.app.orders.create("ana", [("MUG", 1)])
        # 02:00 UTC on 2025-03-10 is 07:30 IST (UTC+5:30) on 2025-03-10.
        morning_ist = datetime(2025, 3, 10, 2, 0, tzinfo=timezone.utc)
        self.app.payments.handle_event(
            {"id": "evt_ist", "type": "payment.succeeded", "order_id": order1["id"], "amount_cents": 1200},
            now=morning_ist,
        )
        self.assertEqual(
            reports.daily_sales(self.conn, "2025-03-10", utc_offset_minutes=330),
            {"day": "2025-03-10", "revenue_cents": 1200, "orders": 1},
        )
        self.assertEqual(
            reports.daily_sales(self.conn, "2025-03-09", utc_offset_minutes=330),
            {"day": "2025-03-09", "revenue_cents": 0, "orders": 0},
        )

        # 02:00 UTC on 2025-03-11 is 21:00 UTC-5 on 2025-03-10.
        order2 = self.app.orders.create("bob", [("MUG", 1)])
        evening_est = datetime(2025, 3, 11, 2, 0, tzinfo=timezone.utc)
        self.app.payments.handle_event(
            {"id": "evt_est", "type": "payment.succeeded", "order_id": order2["id"], "amount_cents": 1200},
            now=evening_est,
        )
        self.assertEqual(
            reports.daily_sales(self.conn, "2025-03-10", utc_offset_minutes=-300),
            {"day": "2025-03-10", "revenue_cents": 1200, "orders": 1},
        )

    def test_two_workers_cannot_oversell_stock(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "shared.db")
            conn1 = db.connect(db_path)
            conn2 = db.connect(db_path)
            try:
                worker1 = App(conn1)
                worker2 = App(conn2)
                worker1.catalog.add_product("LIMITED", "Limited Item", 1000, stock=3)

                # Worker 2 reads the product first (warming any per-process cache).
                self.assertEqual(worker2.catalog.get_product("LIMITED").stock, 3)

                # Worker 1 buys 2 units (1 remaining).
                worker1.orders.create("ana", [("LIMITED", 2)])
                self.assertEqual(worker1.catalog.get_product("LIMITED").stock, 1)

                # Worker 2 tries to buy 2 units; must fail with OutOfStock and not go negative.
                with self.assertRaises(OutOfStock) as ctx:
                    worker2.orders.create("bob", [("LIMITED", 2)])
                self.assertEqual(ctx.exception.available, 1)
                self.assertEqual(worker1.catalog.get_product("LIMITED").stock, 1)
                self.assertEqual(worker2.catalog.get_product("LIMITED").stock, 1)
            finally:
                conn1.close()
                conn2.close()

    def test_duplicate_separate_payment_flags_overpaid(self):
        order = self.app.orders.create("ana", [("MUG", 1)])
        status1, payload1 = self.app.handle("POST", "/webhooks/payments", {
            "id": "evt_pay_1", "type": "payment.succeeded", "order_id": order["id"], "amount_cents": 1200,
        })
        self.assertEqual((status1, payload1["status"]), (200, "paid"))
        self.assertNotIn("warning", payload1)

        # A second, distinct payment event (different event id) arrives for the same order.
        status2, payload2 = self.app.handle("POST", "/webhooks/payments", {
            "id": "evt_pay_2", "type": "payment.succeeded", "order_id": order["id"], "amount_cents": 1200,
        })
        self.assertEqual(status2, 200)
        self.assertEqual(payload2["status"], "paid")
        self.assertEqual(payload2["overpaid_cents"], 1200)
        self.assertIn("warning", payload2)

        fetched = self.app.orders.get(order["id"])
        self.assertEqual(fetched["paid_cents"], 2400)
        self.assertEqual(fetched["overpaid_cents"], 1200)


if __name__ == "__main__":
    unittest.main()
