# NOTES

Fill in every field below before you submit. We read this file first: a submission with an empty field is not graded.
Write in your own words. If you did not fix something, set Status to `not fixed` and say what you found and tried; that still counts.
Status is one of: `fixed`, `partly fixed`, `not fixed`. Commits: the short hashes of the commits for this item, or `none`.

## 1. Report

> Finance says that on some days the revenue in the daily report is higher than what the payment provider paid out, and a few orders show more money received than their total.

**Status:** fixed

**What I saw:** Calling `Payments.handle_event()` twice with the exact same `event["id"]` (simulating a webhook retry) inserted two rows into `payments`, causing `paid_cents(order_id)` and `reports.daily_sales()` to report 2400 cents instead of 1200 cents for a 1200-cent order.

**Root cause:** `payments.event_id` had no `UNIQUE` constraint in `tillpoint/db.py`, and `Payments.handle_event()` in `tillpoint/payments.py` inserted a new payment row unconditionally without checking whether `event["id"]` had already been processed or wrapping the read/insert/update in a transaction.

**Fix and why:** Added `UNIQUE` on `payments.event_id` (plus `CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_event ON payments(event_id)`) in `tillpoint/db.py`, and wrapped `Payments.handle_event()` in `BEGIN IMMEDIATE` / `COMMIT` with an idempotent check (and `sqlite3.IntegrityError` fallback) so repeated deliveries of the same `event_id` return `order["status"]` with `200 OK` without inserting a duplicate row.

**How I verified it:** Added `test_webhook_retry_is_idempotent` in `tests/test_orders.py`, confirmed it failed on the original code (`AssertionError: 2400 != 1200`), and verified it passes after the fix alongside the full `unittest` suite.

**Commits:** 7f793ae

## 2. Report

> Products show as sold out, or nearly, while the shelf is full. Staff say it gets worse on days when many customers abandon checkout.

**Status:** fixed

**What I saw:** Creating a `pending` order immediately decremented product stock, but cancelling that `pending` order left stock decremented (`1` instead of `3` in `test_cancel_pending_order_restocks`).

**Root cause:** `Orders.create()` reserves stock at order creation time, whereas `Orders.cancel()` in `tillpoint/orders.py` only called `self.catalog.release()` when `order["status"] == "paid"`. In addition, `Orders.cancel()` read `order` before starting `BEGIN IMMEDIATE`, creating a race window if cancelled concurrently.

**Fix and why:** Updated `Orders.cancel()` in `tillpoint/orders.py` to read the order inside `BEGIN IMMEDIATE` and release reserved stock for both `'pending'` and `'paid'` orders (while remaining idempotent on `'cancelled'` orders and rejecting `'shipped'` orders).

**How I verified it:** Added `test_cancel_pending_order_restocks` in `tests/test_orders.py` (covering pending cancellation and idempotent double-cancellation), confirmed it failed before the fix (`AssertionError: 1 != 3`), and verified it passes after the fix.

**Commits:** 25fbca9

## 3. Report

> Customers in taxed regions who used a coupon say the tax on their receipt is too high. Receipts without a coupon are right.

**Status:** fixed

**What I saw:** An order for 2400 cents with a 10% coupon (`240` cents off, discounted subtotal `2160` cents) in `CA` (7.25%) was charged `174` cents tax instead of `157` cents.

**Root cause:** `price_order()` in `tillpoint/pricing.py` called `tax_for(sub, region)` on the pre-discount subtotal `sub` before computing `discount = discount_for(coupon, sub)`.

**Fix and why:** Reordered `price_order()` in `tillpoint/pricing.py` to compute `discount = discount_for(coupon, sub)` first and then `tax = tax_for(sub - discount, region)` so sales tax is applied to the post-discount taxable amount.

**How I verified it:** Added `test_tax_calculated_after_coupon_discount` in `tests/test_orders.py`, confirmed it failed before the fix (`AssertionError: 174 != 157`), and verified it passes after the fix.

**Commits:** 814a14c

## 4. Report

> Our shop in India (UTC+5:30) says sales taken in the morning do not appear in that day's report and turn up under the day before.

**Status:** fixed

**What I saw:** A payment recorded at `2025-03-10T02:00:00Z` (07:30 IST on `2025-03-10`) did not appear in `daily_sales(..., "2025-03-10", utc_offset_minutes=330)` (`revenue_cents: 0`) and instead appeared under `2025-03-09`.

**Root cause:** `day_bounds_utc()` in `tillpoint/reports.py` added `timedelta(minutes=utc_offset_minutes)` to local midnight instead of subtracting it. Because `local = UTC + offset`, converting a local calendar boundary to UTC requires `UTC = local - offset`. Adding `+330` shifted `2025-03-10 00:00` forward to `2025-03-10T05:30:00Z` instead of `2025-03-09T18:30:00Z`.

**Fix and why:** Changed `start += timedelta(minutes=utc_offset_minutes)` to `start -= timedelta(minutes=utc_offset_minutes)` in `day_bounds_utc()` in `tillpoint/reports.py`.

**How I verified it:** Added `test_daily_sales_with_timezone_offset` in `tests/test_orders.py` testing both positive (`+330`, IST) and negative (`-300`, EST) offsets, confirmed it failed before the fix, and verified it passes after the fix.

**Commits:** 46a69cc

## 5. Report

> Ever since we started running two server workers, we have sold more units of an item than we had, and its stock went negative.

**Status:** fixed

**What I saw:** With two `App` instances connected to the same SQLite database, Worker 2 could read a product (stock `3`), Worker 1 could buy `2` units (leaving `1`), and Worker 2 could still buy `2` units, driving stock to `-1` instead of raising `OutOfStock`.

**Root cause:** Two compounding bugs in `tillpoint/catalog.py`: (1) `Catalog` maintained a per-process `self._cache` dict, so Worker 2 served stale stock/price values after Worker 1 updated SQLite; (2) `Catalog.reserve()` used a non-atomic read-then-`UPDATE products SET stock = stock - ? WHERE sku = ?` without checking `AND stock >= ?` in SQL.

**Fix and why:** Removed the per-process `_cache` in `tillpoint/catalog.py` so reads come directly from SQLite, made `Catalog.reserve()` execute an atomic conditional `UPDATE products SET stock = stock - ? WHERE sku = ? AND stock >= ?` (checking `cur.rowcount == 0`), and added `CHECK (stock >= 0)` plus `PRAGMA busy_timeout = 5000` in `tillpoint/db.py`.

**How I verified it:** Added `test_two_workers_cannot_oversell_stock` in `tests/test_orders.py` using two separate SQLite connections to a shared temporary database, confirmed it failed before the fix (`AssertionError: OutOfStock not raised`), and verified it passes after the fix.

**Commits:** 68f850a

## 6. Open question

> Open question from support, no single right answer: sometimes a customer really does pay twice for one order (two separate payments, not a retry of the same one). Today the system records both and says nothing. Decide what should happen, build the smallest version of your decision, and explain what it costs in `NOTES.md`.

**My decision:** Record the second distinct payment in `payments`, keep the order status as `'paid'` (or `'shipped'`), return `200 OK` to stop webhook retries, and explicitly surface `paid_cents`, `overpaid_cents`, and a `warning` on the webhook response and `GET /orders/<id>`.

**Why:** A `payment.succeeded` webhook is an after-the-fact notification that the payment provider already charged the customer. Returning `409 Conflict` and dropping the row would not refund the customer; it would cause the provider to retry and leave our `payments` ledger out of sync with the provider's payout. Recording the payment while surfacing `overpaid_cents` keeps the ledger accurate and gives support/finance an immediate signal to issue a refund.

**What it costs:**
1. Daily revenue (`daily_sales`) includes the overpaid amount until a refund is issued outside this system (since there is no refund endpoint or payment-provider refund integration yet).
2. Support/finance still has to process the actual refund manually or via a future refund workflow.
3. Adds `paid_cents` and `overpaid_cents` fields to `Orders.get()` payloads and `overpaid_cents` / `warning` to overpaid webhook responses.

**What I built:** Updated `Orders.get()` in `tillpoint/orders.py` to compute and include `paid_cents` and `overpaid_cents`, and updated `App.handle()` in `tillpoint/api.py` for `POST /webhooks/payments` to include `overpaid_cents` and `"warning": "duplicate payment: order is overpaid"` when `order["overpaid_cents"] > 0`.

**How I verified it:** Added `test_duplicate_separate_payment_flags_overpaid` in `tests/test_orders.py`, confirmed it failed before the implementation (`KeyError: 'overpaid_cents'`), and verified it passes after.

**Commits:** 5b0271f

## Other things I noticed

1. `server.py` reads a JSON request body on `GET /reports/daily/<YYYY-MM-DD>` for `utc_offset_minutes`; many HTTP clients and proxies drop bodies on `GET` requests. Left as-is to preserve the documented API contract in `README.md`.
2. `server.py` uses single-threaded `HTTPServer` rather than `ThreadingHTTPServer`. Left as-is since multi-worker deployments run separate processes.
3. `Catalog.add_product()` does not validate `price_cents >= 0` in Python (unlike `update_price()`), and `Payments.handle_event()` does not reject non-positive `amount_cents`. Documented here without changing behavior outside the report scope.

## Session logs

Which AI tools you used, and one line per file in `session_logs/`.

- Tool used: Antigravity (Gemini 4 Hydrogen Medium). Note: `CANDIDATE_BRIEF.md` states Antigravity's built-in export is unsupported; the genuine raw conversation transcript from `.system_generated/logs/transcript.jsonl` is included unedited below.
- `session_logs/antigravity_transcript.jsonl`: Complete raw session transcript for this assignment.
