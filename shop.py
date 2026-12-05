import base64
import json
import os
import re
import secrets
import sqlite3
from threading import Lock
from time import monotonic
from uuid import uuid4
from contextlib import contextmanager
from datetime import datetime, timezone
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
DB = os.getenv("SHOP_DB", str(ROOT / "shop.sqlite3"))
API = os.getenv("SWIFTDROP_API", "http://127.0.0.1:8080/api").rstrip("/")
CLIENT_ID = os.getenv("SWIFTDROP_CLIENT_ID")
CLIENT_SECRET = os.getenv("SWIFTDROP_CLIENT_SECRET")
WEBHOOK_KEY = os.getenv("SHOP_WEBHOOK_KEY")
LIVE = bool(CLIENT_ID and CLIENT_SECRET)
ADMIN_PASSWORD = os.getenv("SHOP_ADMIN_PASSWORD")
try:
    DELIVERY_FEE = int(os.getenv("SHOP_DELIVERY_FEE_LKR", "400"))
    if not 0 <= DELIVERY_FEE <= 1000000:
        raise ValueError()
except ValueError:
    raise SystemExit("SHOP_DELIVERY_FEE_LKR must be a whole number from 0 to 1000000.")
ORDER_REFRESH_SECONDS = 15
order_snapshot_lock = Lock()
order_snapshot = (0.0, "", {})

def products(db, active_only=False):
    rows = db.execute("""
        SELECT sku, name, category, price, grams, stock, art, active FROM products
        WHERE active = 1 OR ? = 0 ORDER BY rowid
    """, (active_only,))
    return {sku: {"name": name, "type": category, "price": price, "grams": grams,
                  "stock": stock, "art": art, "active": bool(active)}
            for sku, name, category, price, grams, stock, art, active in rows}

@contextmanager
def database():
    db = sqlite3.connect(DB)
    db.execute("PRAGMA foreign_keys = ON")
    try:
        with db:
            yield db
    finally:
        db.close()

def timestamp():
    return datetime.now(timezone.utc).isoformat()

def swift_request(path, payload=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(API + path, data=None if payload is None else json.dumps(payload).encode(), headers=headers)
    with urlopen(request, timeout=12) as response:
        return json.load(response)

def swift_order_snapshot():
    """Share one merchant order lookup across open customer tracking pages."""
    global order_snapshot
    deadline, fetched_at, statuses = order_snapshot
    if monotonic() < deadline or not order_snapshot_lock.acquire(blocking=False):
        return fetched_at, statuses
    try:
        fetched_at = timestamp()
        auth = swift_request("/v1/merchant/auth/token", {
            "clientId": CLIENT_ID, "clientSecret": CLIENT_SECRET,
        })
        orders = swift_request("/v1/merchant/orders", token=auth["accessToken"])
        if not isinstance(orders, list):
            raise ValueError("Expected an order list")
        statuses = {
            order["trackingNumber"]: order["status"]
            for order in orders
            if isinstance(order, dict) and isinstance(order.get("trackingNumber"), str)
            and isinstance(order.get("status"), str) and order["status"]
        }
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError, TypeError, OSError):
        # Keep the locally recorded status during a SwiftDrop outage.
        fetched_at, statuses = "", {}
    finally:
        order_snapshot = (monotonic() + ORDER_REFRESH_SECONDS, fetched_at, statuses)
        order_snapshot_lock.release()
    return fetched_at, statuses


def sync_order_status(lookup, tracking):
    if not LIVE or public_tracking(tracking) is None:
        return
    fetched_at, statuses = swift_order_snapshot()
    status = statuses.get(tracking)
    if not status:
        return
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("""
            UPDATE orders SET status = ? WHERE lookup = ? AND status != ?
            AND NOT EXISTS (
                SELECT 1 FROM updates WHERE tracking = ? AND received >= ?
            )
        """, (status, lookup, status, tracking, fetched_at)).rowcount
        if changed:
            db.execute("INSERT INTO updates VALUES (?, ?, ?, ?)",
                       (str(uuid4()), tracking, status, timestamp()))


def public_tracking(tracking):
    return None if tracking.startswith("pending:") else tracking

class Shop(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        # Keep webhook credentials and private order lookup links out of logs.
        self.log_message("%s %s", self.command, code)

    def admin_allowed(self):
        if not ADMIN_PASSWORD:
            self.respond(503, {"error": "Set SHOP_ADMIN_PASSWORD to enable the merchant dashboard."})
            return False
        expected = "Basic " + base64.b64encode(f"merchant:{ADMIN_PASSWORD}".encode()).decode()
        if compare_digest(self.headers.get("Authorization", "").encode(), expected.encode()):
            return True
        self.respond(401, {"error": "Merchant sign-in required."}, headers={"WWW-Authenticate": 'Basic realm="Paperlane merchant"'})
        return False

    def respond(self, code, value=None, content_type="application/json", headers=None):
        body = b"" if value is None else value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for key, header in (headers or {}).items():
            self.send_header(key, header)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            return self.respond(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/catalog":
            with database() as db:
                return self.respond(200, {"products": products(db, active_only=True), "live": LIVE, "deliveryFee": DELIVERY_FEE})
        if self.path in ("/admin", "/api/admin"):
            if not self.admin_allowed():
                return
            if self.path == "/admin":
                return self.respond(200, (ROOT / "admin.html").read_bytes(), "text/html; charset=utf-8")
            with database() as db:
                db.row_factory = sqlite3.Row
                orders = db.execute("""
                    SELECT reference, tracking, status, items, total, name, email, phone, address, created
                    FROM orders LEFT JOIN order_details USING (lookup) ORDER BY orders.rowid DESC LIMIT 100
                """).fetchall()
                return self.respond(200, {"products": products(db), "orders": [
                    dict(order) | {"items": json.loads(order["items"]),
                                   "tracking": public_tracking(order["tracking"])} for order in orders
                ]})
        if re.fullmatch(r"/api/orders/[\w-]{20,60}", self.path):
            lookup = self.path.rsplit("/", 1)[-1]
            with database() as db:
                order = db.execute("SELECT reference, tracking, status, items, total, delivery_fee FROM orders WHERE lookup = ?", (lookup,)).fetchone()
            if order:
                sync_order_status(lookup, order[1])
                with database() as db:
                    status = db.execute("SELECT status FROM orders WHERE lookup = ?", (lookup,)).fetchone()[0]
                    events = db.execute("""
                        SELECT status, received FROM updates WHERE tracking = ? ORDER BY rowid DESC
                    """, (order[1],)).fetchall()
                return self.respond(200, {"reference": order[0], "tracking": public_tracking(order[1]),
                                          "status": status, "items": json.loads(order[3]),
                                          "total": order[4], "deliveryFee": order[5], "events": events})
        self.respond(404, {"error": "Page or order not found."})

    def do_POST(self):
        webhook = self.path.startswith("/webhooks/swiftdrop/")
        if webhook:
            supplied = self.path.removeprefix("/webhooks/swiftdrop/")
            if not WEBHOOK_KEY or not compare_digest(supplied.encode(), WEBHOOK_KEY.encode()):
                return self.respond(404, {"error": "Endpoint not found."})
        elif self.path in ("/api/admin/products", "/api/admin/reconcile"):
            if not self.admin_allowed():
                return
            if self.headers.get_content_type() != "application/json":
                return self.respond(415, {"error": "Expected JSON."})
        elif self.path != "/api/checkout":
            return self.respond(404, {"error": "Endpoint not found."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            return self.respond(400, {"error": "Invalid JSON request."})
        if webhook:
            return self.receive_update(data)
        if self.path == "/api/admin/products":
            return self.save_product(data)
        if self.path == "/api/admin/reconcile":
            return self.reconcile(data.get("reference"))
        self.checkout(data)

    def reconcile(self, reference):
        if not isinstance(reference, str):
            return self.respond(400, {"error": "Missing order reference."})
        with database() as db:
            order = db.execute("SELECT lookup FROM orders WHERE reference = ? AND status = 'Awaiting confirmation'",
                               (reference,)).fetchone()
        if not order or not LIVE:
            return self.respond(409, {"error": "This order cannot be reconciled right now."})
        try:
            auth = swift_request("/v1/merchant/auth/token", {"clientId": CLIENT_ID, "clientSecret": CLIENT_SECRET})
            orders = swift_request("/v1/merchant/orders", token=auth["accessToken"])
            match = next((entry for entry in orders if entry["externalReference"] == reference), None)
            if match is None:
                return self.respond(404, {"error": "SwiftDrop has no matching order. No new order was submitted."})
            self.confirm_order(order[0], match["trackingNumber"], match["status"])
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError, TypeError):
            return self.respond(502, {"error": "Could not verify the order with SwiftDrop."})
        self.respond(200, {"confirmed": True})

    def save_product(self, data):
        sku, name, category = (data.get(key) for key in ("sku", "name", "category"))
        price, grams, stock = (data.get(key) for key in ("price", "grams", "stock"))
        art, active = data.get("art"), data.get("active")
        if not (isinstance(sku, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,29}", sku)
                and isinstance(name, str) and 0 < len(name.strip()) <= 100
                and isinstance(category, str) and 0 < len(category.strip()) <= 50
                and type(price) is int and 0 < price <= 1000000
                and type(grams) is int and 0 < grams <= 30000
                and type(stock) is int and 0 <= stock <= 1000000
                and art in ("book", "pens", "planner") and type(active) is bool):
            return self.respond(400, {"error": "Check the product fields and enter valid price, weight and stock."})
        original_stock = data.get("originalStock")
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT stock FROM products WHERE sku = ?", (sku,)).fetchone()
            if (current and original_stock != current[0]) or (not current and original_stock is not None):
                return self.respond(409, {"error": "This SKU or its stock changed. Reload the product before saving."})
            db.execute("""
                INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sku) DO UPDATE SET name=excluded.name, category=excluded.category,
                    price=excluded.price, grams=excluded.grams, stock=excluded.stock, art=excluded.art,
                    active=excluded.active
            """, (sku, name.strip(), category.strip(), price, grams, stock, art, active))
        self.respond(200, {"saved": True})

    def checkout(self, data):
        fields = {key: data.get(key) for key in ("name", "email", "phone", "address")}
        if any(not isinstance(value, str) for value in fields.values()):
            return self.respond(400, {"error": "Enter valid delivery details."})
        name, email, phone, address = (value.strip() for value in fields.values())
        if not (0 < len(name) <= 120 and 0 < len(address) <= 500 and len(phone) <= 40
                and len(email) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email)):
            return self.respond(400, {"error": "Enter a name, valid email and delivery address."})
        cart, lookup = data.get("cart"), data.get("checkoutKey")
        if not isinstance(lookup, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{24,60}", lookup):
            return self.respond(400, {"error": "Missing checkout key. Refresh and try again."})
        if not isinstance(cart, dict) or not 1 <= len(cart) <= 25 or any(
                type(qty) is not int or not 1 <= qty <= 10 for qty in cart.values()):
            return self.respond(400, {"error": "Choose 1 to 10 units of each item, up to 25 different products."})
        if not LIVE:
            return self.respond(503, {"error": "Online ordering is temporarily unavailable."})
        if type(data.get("deliveryFee")) is not int or data["deliveryFee"] != DELIVERY_FEE:
            return self.respond(409, {"error": "Refresh the shop to review the current delivery fee before placing your order."})
        reference = "PL-" + secrets.token_hex(6).upper()
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT tracking FROM orders WHERE lookup = ?", (lookup,)).fetchone()
            if existing:
                return self.respond(200, {"lookup": lookup})
            available = products(db, active_only=True)
            if any(sku not in available or qty > available[sku]["stock"] for sku, qty in cart.items()):
                return self.respond(409, {"error": "An item is unavailable or has insufficient stock. Refresh the catalog and update your cart."})
            items = [{"sku": sku, "name": available[sku]["name"], "quantity": qty, "price": available[sku]["price"]}
                     for sku, qty in cart.items()]
            total = sum(line["price"] * line["quantity"] for line in items) + DELIVERY_FEE
            grams = sum(available[sku]["grams"] * qty for sku, qty in cart.items())
            db.execute("""INSERT INTO orders
                (lookup, reference, tracking, status, items, total, delivery_fee) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (lookup, reference, "pending:" + lookup, "Submitting order", json.dumps(items), total, DELIVERY_FEE))
            db.execute("INSERT INTO order_details VALUES (?, ?, ?, ?, ?, ?)",
                       (lookup, name, email, phone, address, timestamp()))
            for sku, qty in cart.items():
                db.execute("UPDATE products SET stock = stock - ? WHERE sku = ?", (qty, sku))

        try:
            auth = swift_request("/v1/merchant/auth/token", {"clientId": CLIENT_ID, "clientSecret": CLIENT_SECRET})
            token = auth["accessToken"]
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError, TypeError):
            self.release_reservation(lookup, cart)
            return self.respond(502, {"error": "The shop could not sign in to SwiftDrop. Please try again later."})
        try:
            order = swift_request("/v1/merchant/orders", {
                "externalReference": reference, "recipientName": name, "recipientEmail": email,
                "recipientPhone": phone or None, "dropoffAddress": address, "weightKg": grams / 1000,
                "codAmount": total,
            }, token)
            tracking, status = order["trackingNumber"], order["status"]
            if not isinstance(tracking, str) or not tracking or not isinstance(status, str):
                raise ValueError()
        except HTTPError as error:
            if error.code in (400, 401, 403, 422):
                self.release_reservation(lookup, cart)
                return self.respond(502, {"error": "SwiftDrop rejected the order. Check your delivery details or contact the shop."})
            return self.unconfirmed(lookup)
        except (URLError, TimeoutError, ValueError, KeyError, TypeError):
            return self.unconfirmed(lookup)
        self.confirm_order(lookup, tracking, status)
        self.respond(201, {"lookup": lookup})

    def confirm_order(self, lookup, tracking, status):
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute("SELECT status FROM updates WHERE tracking = ? ORDER BY rowid DESC LIMIT 1", (tracking,)).fetchone()
            db.execute("UPDATE orders SET tracking = ?, status = ? WHERE lookup = ?",
                       (tracking, latest[0] if latest else status, lookup))

    def release_reservation(self, lookup, cart):
        with database() as db:
            for sku, qty in cart.items():
                db.execute("UPDATE products SET stock = stock + ? WHERE sku = ?", (qty, sku))
            db.execute("DELETE FROM order_details WHERE lookup = ?", (lookup,))
            db.execute("DELETE FROM orders WHERE lookup = ?", (lookup,))

    def unconfirmed(self, lookup):
        with database() as db:
            db.execute("UPDATE orders SET status = 'Awaiting confirmation' WHERE lookup = ?", (lookup,))
        self.respond(202, {"lookup": lookup})

    def receive_update(self, data):
        delivery_id = self.headers.get("X-SwiftDrop-Delivery-Id", "")
        event = data.get("event")
        tracking, status = data.get("trackingNumber"), data.get("newStatus")
        if event == "webhook.test":
            tracking, status = None, "Connection test"
        elif event != "parcel.status.changed" or not all(isinstance(v, str) and 0 < len(v) <= 100 for v in (tracking, status)):
            return self.respond(400, {"error": "Unsupported webhook payload."})
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", delivery_id):
            return self.respond(400, {"error": "Missing or invalid delivery ID."})
        with database() as db:
            inserted = db.execute("INSERT OR IGNORE INTO updates VALUES (?, ?, ?, ?)", (delivery_id.lower(), tracking, status, timestamp()))
            if inserted.rowcount and tracking:
                db.execute("UPDATE orders SET status = ? WHERE tracking = ?", (status, tracking))
        self.respond(204)

if __name__ == "__main__":
    if bool(CLIENT_ID) != bool(CLIENT_SECRET):
        raise SystemExit("Set both SwiftDrop credentials or leave both unset to browse the catalog.")
    with database() as db:
        db.executescript((ROOT / "schema.sql").read_text())
        db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(orders)")}
        if "delivery_fee" not in columns:
            db.execute("ALTER TABLE orders ADD COLUMN delivery_fee INTEGER NOT NULL DEFAULT 0")
        db.execute("UPDATE orders SET status = 'Awaiting confirmation' WHERE status = 'Submitting order'")
    address = (os.getenv("SHOP_HOST", "127.0.0.1"), int(os.getenv("SHOP_PORT", "8090")))
    with ThreadingHTTPServer(address, Shop) as server:
        print(f"Paperlane running at http://{address[0]}:{server.server_port}", flush=True)
        server.serve_forever()
