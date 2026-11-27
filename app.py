import csv
import datetime
import hashlib
import io
import os
import sqlite3
from functools import wraps

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-key-in-production-98765")

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SQLITE_PATH = "printshop_cloud_local.db"

LOCATIONS = {
    "LOC1": "Location 1 — Main Branch",
    "LOC2": "Location 2 — Second Branch",
}


def hash_pw(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# Default users (Change passwords via environment variables in production)
USERS = {
    "admin": {
        "password_hash": hash_pw(os.environ.get("ADMIN_PASS", "admin123")),
        "role": "ADMIN",
        "location": "ALL",
        "label": "Administrator (All Branches)",
    },
    "loc1": {
        "password_hash": hash_pw(os.environ.get("LOC1_PASS", "loc1123")),
        "role": "CASHIER",
        "location": "LOC1",
        "label": "Location 1 Cashier",
    },
    "loc2": {
        "password_hash": hash_pw(os.environ.get("LOC2_PASS", "loc2123")),
        "role": "CASHIER",
        "location": "LOC2",
        "label": "Location 2 Cashier",
    },
}


class DBAdapter:
    """Supports PostgreSQL (via DATABASE_URL) and SQLite fallback seamlessly."""

    def __init__(self):
        self.is_pg = bool(DATABASE_URL and psycopg is not None)
        if self.is_pg:
            pg_url = DATABASE_URL.replace("postgres://", "postgresql://", 1)
            self.conn = psycopg.connect(pg_url, row_factory=dict_row)
        else:
            self.conn = sqlite3.connect(SQLITE_PATH)
            self.conn.row_factory = sqlite3.Row

    def _adapt_sql(self, sql: str) -> str:
        if self.is_pg:
            return sql.replace("?", "%s")
        return sql

    def execute(self, sql: str, params=()):
        cur = self.conn.cursor()
        cur.execute(self._adapt_sql(sql), params)
        return cur

    def fetchall(self, sql: str, params=()):
        cur = self.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    def fetchone(self, sql: str, params=()):
        cur = self.execute(sql, params)
        row = cur.fetchone()
        return dict(row) if row else None

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


def init_db():
    db = DBAdapter()
    try:
        if db.is_pg:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id SERIAL PRIMARY KEY,
                    code TEXT UNIQUE NOT NULL,
                    name TEXT UNIQUE NOT NULL,
                    price DOUBLE PRECISION NOT NULL CHECK(price >= 0)
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS location_stock (
                    location_code TEXT NOT NULL,
                    product_id INTEGER NOT NULL REFERENCES products(id),
                    stock INTEGER NOT NULL CHECK(stock >= 0),
                    PRIMARY KEY (location_code, product_id)
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS bills (
                    id SERIAL PRIMARY KEY,
                    location_code TEXT NOT NULL,
                    cashier_user TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    subtotal DOUBLE PRECISION NOT NULL,
                    discount_pct DOUBLE PRECISION NOT NULL,
                    net_total DOUBLE PRECISION NOT NULL,
                    cash_paid DOUBLE PRECISION NOT NULL,
                    balance DOUBLE PRECISION NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS bill_items (
                    id SERIAL PRIMARY KEY,
                    bill_id INTEGER NOT NULL REFERENCES bills(id),
                    product_id INTEGER NOT NULL,
                    item_name TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    price DOUBLE PRECISION NOT NULL,
                    line_total DOUBLE PRECISION NOT NULL
                )
                """
            )
        else:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE NOT NULL,
                    name TEXT UNIQUE NOT NULL,
                    price REAL NOT NULL CHECK(price >= 0)
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS location_stock (
                    location_code TEXT NOT NULL,
                    product_id INTEGER NOT NULL,
                    stock INTEGER NOT NULL CHECK(stock >= 0),
                    PRIMARY KEY (location_code, product_id),
                    FOREIGN KEY (product_id) REFERENCES products(id)
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS bills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    location_code TEXT NOT NULL,
                    cashier_user TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    subtotal REAL NOT NULL,
                    discount_pct REAL NOT NULL,
                    net_total REAL NOT NULL,
                    cash_paid REAL NOT NULL,
                    balance REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS bill_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bill_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL,
                    item_name TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    price REAL NOT NULL,
                    line_total REAL NOT NULL,
                    FOREIGN KEY (bill_id) REFERENCES bills(id)
                )
                """
            )

        count_row = db.fetchone("SELECT COUNT(*) AS cnt FROM products")
        if count_row["cnt"] == 0:
            starters = [
                ("1001", "A4 Photocopy (B/W)", 15.0, 1500, 1000),
                ("1002", "A4 Color Print", 60.0, 600, 400),
                ("1003", "Laminating (A4)", 120.0, 150, 100),
                ("1004", "Spiral Binding", 180.0, 80, 60),
            ]
            for code, name, price, s1, s2 in starters:
                if db.is_pg:
                    row = db.fetchone(
                        "INSERT INTO products (code, name, price) VALUES (?, ?, ?) RETURNING id",
                        (code, name, price),
                    )
                    pid = row["id"]
                else:
                    db.execute(
                        "INSERT INTO products (code, name, price) VALUES (?, ?, ?)",
                        (code, name, price),
                    )
                    pid = db.fetchone("SELECT last_insert_rowid() AS id")["id"]

                db.execute(
                    "INSERT INTO location_stock (location_code, product_id, stock) VALUES (?, ?, ?)",
                    ("LOC1", pid, s1),
                )
                db.execute(
                    "INSERT INTO location_stock (location_code, product_id, stock) VALUES (?, ?, ?)",
                    ("LOC2", pid, s2),
                )
        db.commit()
    finally:
        db.close()


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "username" not in session:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Unauthorized"}), 401
            return redirect(url_for("login"))
        return fn(*args, **kwargs)

    return wrapper


def allowed_location(requested_loc: str) -> str:
    user_loc = session.get("location", "LOC1")
    if user_loc == "ALL":
        return requested_loc if requested_loc in LOCATIONS else "LOC1"
    return user_loc


LOGIN_HTML = """
<!DOCTYPE html>
<html lang="si">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Login — Global Tech Cloud POS</title>
  <style>
    * { box-sizing: border-box; font-family: "Segoe UI", Arial, sans-serif; }
    body {
      margin: 0; background: #0f172a; display: flex; align-items: center;
      justify-content: center; min-height: 100vh; padding: 16px;
    }
    .card {
      background: #fff; width: 100%; max-width: 380px; padding: 28px;
      border-radius: 12px; box-shadow: 0 10px 25px rgba(0,0,0,0.25);
    }
    h1 { margin: 0 0 6px; font-size: 20px; color: #1e3a8a; text-align: center; }
    p { margin: 0 0 18px; font-size: 13px; color: #64748b; text-align: center; }
    label { display: block; font-size: 13px; font-weight: 600; margin-bottom: 5px; color: #334155; }
    input {
      width: 100%; padding: 10px; margin-bottom: 14px; border: 1px solid #cbd5e1;
      border-radius: 6px; font-size: 14px;
    }
    button {
      width: 100%; padding: 11px; background: #1d4ed8; color: #fff;
      border: none; border-radius: 6px; font-size: 15px; font-weight: 700; cursor: pointer;
    }
    .err {
      background: #fef2f2; color: #b91c1c; padding: 8px 10px;
      border-radius: 6px; font-size: 13px; margin-bottom: 12px;
    }
    .hint { margin-top: 14px; font-size: 12px; color: #64748b; line-height: 1.5; }
  </style>
</head>
<body>
  <div class="card">
    <h1>🖨️ GLOBAL TECH POS</h1>
    <p>Multi-Location Cloud Billing System</p>
    {% if error %}<div class="err">{{ error }}</div>{% endif %}
    <form method="POST">
      <label>Username</label>
      <input type="text" name="username" required autofocus />
      <label>Password</label>
      <input type="password" name="password" required />
      <button type="submit">LOGIN</button>
    </form>
    <div class="hint">
      <strong>Default Logins:</strong><br/>
      Admin: <code>admin</code> / <code>admin123</code><br/>
      Branch 1: <code>loc1</code> / <code>loc1123</code><br/>
      Branch 2: <code>loc2</code> / <code>loc2123</code>
    </div>
  </div>
</body>
</html>
"""


POS_HTML = """
<!DOCTYPE html>
<html lang="si">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Global Tech — Cloud POS</title>
  <style>
    * { box-sizing: border-box; font-family: "Segoe UI", Arial, sans-serif; }
    body { margin: 0; background: #f1f5f9; color: #0f172a; }
    header {
      background: #1e3a8a; color: #fff; padding: 12px 20px;
      display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
    }
    .hdr-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    select, input, button {
      padding: 8px 10px; border-radius: 6px; border: 1px solid #cbd5e1; font-size: 14px;
    }
    button { cursor: pointer; font-weight: 600; border: none; }
    .btn-primary { background: #2563eb; color: #fff; }
    .btn-success { background: #16a34a; color: #fff; }
    .btn-danger { background: #dc2626; color: #fff; }
    .btn-dark { background: #334155; color: #fff; }
    .btn-info { background: #0284c7; color: #fff; }
    .container {
      max-width: 1320px; margin: 16px auto; padding: 0 14px;
      display: grid; grid-template-columns: 1.15fr 0.85fr; gap: 16px;
    }
    @media (max-width: 920px) { .container { grid-template-columns: 1fr; } }
    .card {
      background: #fff; border-radius: 10px; padding: 15px;
      box-shadow: 0 1px 3px rgba(0,0,0,0.08); margin-bottom: 14px;
    }
    h2 { margin: 0 0 10px; font-size: 16px; color: #1e3a8a; }
    table { width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 14px; }
    th, td { padding: 8px 6px; border-bottom: 1px solid #e2e8f0; text-align: left; }
    th { background: #f8fafc; color: #334155; }
    .num { text-align: right; }
    .center { text-align: center; }
    .row-flex { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
    .summary-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin: 10px 0; }
    .summary-box { background: #f8fafc; padding: 10px; border-radius: 8px; }
    .summary-box strong { display: block; font-size: 11px; color: #64748b; }
    .summary-box span { font-size: 16px; font-weight: 700; }
    .receipt-box {
      white-space: pre-wrap; background: #0f172a; color: #f8fafc;
      padding: 12px; border-radius: 8px; font-family: monospace; font-size: 13px; margin-top: 10px;
    }
    @media print {
      body * { visibility: hidden; }
      #receiptOutput, #receiptOutput * { visibility: visible; }
      #receiptOutput {
        position: absolute; left: 0; top: 0; width: 100%;
        background: #fff !important; color: #000 !important;
      }
    }
  </style>
</head>
<body>
  <header>
    <div>
      <strong>🖨️ GLOBAL TECH CLOUD POS</strong>
      <span style="font-size:12px; opacity:0.85; margin-left:8px;">({{ user_label }})</span>
    </div>
    <div class="hdr-right">
      <select id="locationSelect" onchange="onLocationChange()" {% if user_location != 'ALL' %}disabled{% endif %}>
        <option value="LOC1" {% if default_loc == 'LOC1' %}selected{% endif %}>Location 1 — Main Branch</option>
        <option value="LOC2" {% if default_loc == 'LOC2' %}selected{% endif %}>Location 2 — Second Branch</option>
      </select>
      <a href="/export-csv" style="text-decoration:none;">
        <button type="button" class="btn-info">📊 Export CSV</button>
      </a>
      <a href="/logout" style="text-decoration:none;">
        <button type="button" class="btn-danger">Logout</button>
      </a>
    </div>
  </header>

  <div class="container">
    <div>
      <div class="card">
        <h2>📦 Stock & Services (<span id="activeLocLabel"></span>)</h2>
        <div class="row-flex">
          <input id="scanInput" type="text" placeholder="Barcode / ID + Enter" onkeydown="if(event.key==='Enter') scanAdd()" />
          <input id="qtyInput" type="number" min="1" value="1" style="width:75px;" />
          <button class="btn-dark" onclick="loadProducts()">↻ Refresh</button>
        </div>
        <table>
          <thead>
            <tr>
              <th>Code</th>
              <th>Item / Service</th>
              <th class="num">Price</th>
              <th class="center">Stock</th>
              <th class="center">Add</th>
            </tr>
          </thead>
          <tbody id="productTableBody"></tbody>
        </table>
      </div>

      <div class="card">
        <h2>➕ Add / Restock Item</h2>
        <div class="row-flex">
          <input id="newCode" type="text" placeholder="Code" style="width:105px;" />
          <input id="newName" type="text" placeholder="Item Name" style="flex:1; min-width:150px;" />
          <input id="newPrice" type="number" step="0.01" placeholder="Price" style="width:95px;" />
          <input id="newStock" type="number" placeholder="Add Stock" style="width:95px;" />
          <button class="btn-dark" onclick="saveProduct()">Save</button>
        </div>
      </div>

      {% if user_location == 'ALL' %}
      <div class="card">
        <h2>🔄 Stock Transfer (Location 1 ↔ Location 2)</h2>
        <div class="row-flex">
          <select id="transferFrom">
            <option value="LOC1">From: Location 1</option>
            <option value="LOC2">From: Location 2</option>
          </select>
          <select id="transferTo">
            <option value="LOC2">To: Location 2</option>
            <option value="LOC1">To: Location 1</option>
          </select>
          <input id="transferCode" type="text" placeholder="Product Code" style="width:120px;" />
          <input id="transferQty" type="number" min="1" placeholder="Qty" style="width:85px;" />
          <button class="btn-info" onclick="transferStock()">Transfer</button>
        </div>
      </div>
      {% endif %}
    </div>

    <div>
      <div class="card">
        <h2>🛒 Current Bill</h2>
        <table>
          <thead>
            <tr>
              <th>Item</th>
              <th class="center">Qty</th>
              <th class="num">Total</th>
              <th class="center">Action</th>
            </tr>
          </thead>
          <tbody id="cartTableBody"></tbody>
        </table>

        <div class="summary-grid">
          <div class="summary-box">
            <strong>SUBTOTAL (LKR)</strong>
            <span id="subtotalVal">0.00</span>
          </div>
          <div class="summary-box">
            <strong>NET TOTAL (LKR)</strong>
            <span id="netTotalVal" style="color:#1d4ed8;">0.00</span>
          </div>
        </div>

        <div class="row-flex" style="margin-bottom:10px;">
          <label>Discount %:</label>
          <input id="discountInput" type="number" min="0" max="100" value="0" style="width:75px;" oninput="recalcTotals()" />
          <label>Cash:</label>
          <input id="cashInput" type="number" step="0.01" placeholder="0.00" style="width:120px;" oninput="recalcTotals()" />
          <span>Balance: <strong id="balanceVal">0.00</strong></span>
        </div>

        <div class="row-flex">
          <button class="btn-primary" onclick="checkoutBill()">🖨️ Checkout & Save</button>
          <button class="btn-danger" onclick="clearCart()">Clear</button>
          <button class="btn-dark" onclick="window.print()">Print Receipt</button>
        </div>

        <div id="receiptOutput" class="receipt-box" style="display:none;"></div>
      </div>

      <div class="card">
        <h2>📊 Live Sales Summary</h2>
        <div id="salesSummary"></div>
      </div>
    </div>
  </div>

<script>
  let products = [];
  let cart = [];

  function getLoc() {
    return document.getElementById("locationSelect").value;
  }

  function onLocationChange() {
    cart = [];
    document.getElementById("receiptOutput").style.display = "none";
    document.getElementById("activeLocLabel").innerText =
      document.getElementById("locationSelect").selectedOptions[0].text;
    loadProducts();
    renderCart();
    loadSalesSummary();
  }

  async function loadProducts() {
    const res = await fetch(`/api/products?location=${encodeURIComponent(getLoc())}`);
    if (res.status === 401) return (window.location.href = "/login");
    products = await res.json();
    const tbody = document.getElementById("productTableBody");
    tbody.innerHTML = "";
    products.forEach((p, idx) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${p.code}</td>
        <td>${p.name}</td>
        <td class="num">${Number(p.price).toFixed(2)}</td>
        <td class="center">${p.stock}</td>
        <td class="center">
          <button class="btn-success" onclick="addByIndex(${idx})">+ Add</button>
        </td>
      `;
      tbody.appendChild(tr);
    });
  }

  function addByIndex(idx, forcedQty = null) {
    const qty = forcedQty ?? parseInt(document.getElementById("qtyInput").value || "1", 10);
    if (isNaN(qty) || qty <= 0) return alert("නිවැරදි Qty එකක් ඇතුළත් කරන්න.");
    const prod = products[idx];
    if (!prod) return;

    const existing = cart.find(c => c.id === prod.id);
    const currentQty = existing ? existing.qty : 0;
    if (currentQty + qty > prod.stock) {
      return alert(`තොගය ප්‍රමාණවත් නොවේ (Available: ${prod.stock}).`);
    }
    if (existing) existing.qty += qty;
    else cart.push({ ...prod, qty });
    renderCart();
  }

  function scanAdd() {
    const code = document.getElementById("scanInput").value.trim();
    document.getElementById("scanInput").value = "";
    if (!code) return;
    const idx = products.findIndex(p => p.code === code || String(p.id) === code);
    if (idx === -1) return alert("භාණ්ඩය හමු නොවීය.");
    addByIndex(idx, 1);
  }

  function removeCartItem(id) {
    cart = cart.filter(c => c.id !== id);
    renderCart();
  }

  function clearCart() {
    cart = [];
    document.getElementById("cashInput").value = "";
    document.getElementById("discountInput").value = "0";
    renderCart();
  }

  function renderCart() {
    const tbody = document.getElementById("cartTableBody");
    tbody.innerHTML = "";
    let subtotal = 0;
    cart.forEach(item => {
      const lineTotal = item.qty * item.price;
      subtotal += lineTotal;
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${item.name}</td>
        <td class="center">${item.qty}</td>
        <td class="num">${lineTotal.toFixed(2)}</td>
        <td class="center"><button class="btn-danger" onclick="removeCartItem(${item.id})">X</button></td>
      `;
      tbody.appendChild(tr);
    });
    document.getElementById("subtotalVal").innerText = subtotal.toFixed(2);
    recalcTotals();
  }

  function recalcTotals() {
    const subtotal = parseFloat(document.getElementById("subtotalVal").innerText || "0");
    let disc = parseFloat(document.getElementById("discountInput").value || "0");
    if (isNaN(disc) || disc < 0 || disc > 100) disc = 0;
    const net = subtotal * (1 - disc / 100);
    document.getElementById("netTotalVal").innerText = net.toFixed(2);

    const cash = parseFloat(document.getElementById("cashInput").value || "0");
    const bal = isNaN(cash) ? 0 : cash - net;
    document.getElementById("balanceVal").innerText = bal.toFixed(2);
  }

  async function checkoutBill() {
    if (cart.length === 0) return alert("බිල හිස්ව පවතී.");
    const disc = parseFloat(document.getElementById("discountInput").value || "0");
    const cash = parseFloat(document.getElementById("cashInput").value || "0");

    const res = await fetch("/api/checkout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        location: getLoc(),
        discount_pct: disc,
        cash_paid: cash,
        items: cart.map(c => ({ product_id: c.id, qty: c.qty }))
      })
    });
    const data = await res.json();
    if (!res.ok) return alert(data.error || "Checkout error");

    const recEl = document.getElementById("receiptOutput");
    recEl.style.display = "block";
    recEl.innerText = data.receipt;

    clearCart();
    await loadProducts();
    await loadSalesSummary();
  }

  async function saveProduct() {
    const code = document.getElementById("newCode").value.trim();
    const name = document.getElementById("newName").value.trim();
    const price = parseFloat(document.getElementById("newPrice").value);
    const addStock = parseInt(document.getElementById("newStock").value || "0", 10);

    if (!code || !name || isNaN(price) || price < 0 || isNaN(addStock) || addStock < 0) {
      return alert("සියලු විස්තර නිවැරදිව පුරවන්න.");
    }

    const res = await fetch("/api/products", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ location: getLoc(), code, name, price, add_stock: addStock })
    });
    const data = await res.json();
    if (!res.ok) return alert(data.error || "Error");
    alert(data.message);
    document.getElementById("newCode").value = "";
    document.getElementById("newName").value = "";
    document.getElementById("newPrice").value = "";
    document.getElementById("newStock").value = "";
    await loadProducts();
  }

  async function transferStock() {
    const fromLoc = document.getElementById("transferFrom").value;
    const toLoc = document.getElementById("transferTo").value;
    const code = document.getElementById("transferCode").value.trim();
    const qty = parseInt(document.getElementById("transferQty").value || "0", 10);
    if (fromLoc === toLoc) return alert("Locations දෙක වෙනස් විය යුතුය.");
    if (!code || isNaN(qty) || qty <= 0) return alert("Code සහ Qty නිවැරදිව දෙන්න.");

    const res = await fetch("/api/transfer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ from_loc: fromLoc, to_loc: toLoc, code, qty })
    });
    const data = await res.json();
    if (!res.ok) return alert(data.error || "Transfer failed");
    alert(data.message);
    document.getElementById("transferCode").value = "";
    document.getElementById("transferQty").value = "";
    await loadProducts();
  }

  async function loadSalesSummary() {
    const res = await fetch("/api/sales-summary");
    const data = await res.json();
    document.getElementById("salesSummary").innerHTML = `
      <p><strong>Location 1 Total:</strong> LKR ${Number(data.LOC1 || 0).toFixed(2)}</p>
      <p><strong>Location 2 Total:</strong> LKR ${Number(data.LOC2 || 0).toFixed(2)}</p>
      <p><strong>Combined Total:</strong> LKR ${Number(data.ALL || 0).toFixed(2)}</p>
    `;
  }

  onLocationChange();
</script>
</body>
</html>
"""


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        user = USERS.get(username)
        if user and user["password_hash"] == hash_pw(password):
            session["username"] = username
            session["role"] = user["role"]
            session["location"] = user["location"]
            session["label"] = user["label"]
            return redirect(url_for("home"))
        error = "Username හෝ Password වැරදියි."
    return render_template_string(LOGIN_HTML, error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def home():
    user_loc = session.get("location", "LOC1")
    default_loc = "LOC1" if user_loc == "ALL" else user_loc
    return render_template_string(
        POS_HTML,
        user_label=session.get("label", ""),
        user_location=user_loc,
        default_loc=default_loc,
    )


@app.get("/api/products")
@login_required
def api_products():
    loc = allowed_location(request.args.get("location", "LOC1"))
    db = DBAdapter()
    try:
        rows = db.fetchall(
            """
            SELECT p.id, p.code, p.name, p.price, COALESCE(ls.stock, 0) AS stock
            FROM products p
            LEFT JOIN location_stock ls
              ON p.id = ls.product_id AND ls.location_code = ?
            ORDER BY p.id ASC
            """,
            (loc,),
        )
        return jsonify(rows)
    finally:
        db.close()


@app.post("/api/products")
@login_required
def api_save_product():
    data = request.get_json(force=True)
    loc = allowed_location(data.get("location", "LOC1"))
    code = str(data.get("code", "")).strip()
    name = str(data.get("name", "")).strip()
    price = float(data.get("price", 0))
    add_stock = int(data.get("add_stock", 0))

    if not code or not name or price < 0 or add_stock < 0:
        return jsonify({"error": "Invalid input"}), 400

    db = DBAdapter()
    try:
        existing = db.fetchone("SELECT id FROM products WHERE code = ? OR name = ?", (code, name))
        if existing:
            pid = existing["id"]
            db.execute(
                "UPDATE products SET code = ?, name = ?, price = ? WHERE id = ?",
                (code, name, price, pid),
            )
        else:
            if db.is_pg:
                row = db.fetchone(
                    "INSERT INTO products (code, name, price) VALUES (?, ?, ?) RETURNING id",
                    (code, name, price),
                )
                pid = row["id"]
            else:
                db.execute(
                    "INSERT INTO products (code, name, price) VALUES (?, ?, ?)",
                    (code, name, price),
                )
                pid = db.fetchone("SELECT last_insert_rowid() AS id")["id"]

        db.execute(
            """
            INSERT INTO location_stock (location_code, product_id, stock)
            VALUES (?, ?, ?)
            ON CONFLICT(location_code, product_id)
            DO UPDATE SET stock = location_stock.stock + EXCLUDED.stock
            """,
            (loc, pid, add_stock),
        )
        db.commit()
        return jsonify({"message": f"Saved for {LOCATIONS[loc]}"})
    finally:
        db.close()


@app.post("/api/transfer")
@login_required
def api_transfer():
    if session.get("location") != "ALL":
        return jsonify({"error": "Admin only"}), 403

    data = request.get_json(force=True)
    from_loc = data.get("from_loc")
    to_loc = data.get("to_loc")
    code = str(data.get("code", "")).strip()
    qty = int(data.get("qty", 0))

    if from_loc not in LOCATIONS or to_loc not in LOCATIONS or from_loc == to_loc or qty <= 0:
        return jsonify({"error": "Invalid transfer request"}), 400

    db = DBAdapter()
    try:
        prod = db.fetchone("SELECT id, name FROM products WHERE code = ?", (code,))
        if not prod:
            return jsonify({"error": "Product code not found"}), 404

        pid = prod["id"]
        src = db.fetchone(
            "SELECT stock FROM location_stock WHERE location_code = ? AND product_id = ?",
            (from_loc, pid),
        )
        if not src or src["stock"] < qty:
            return jsonify({"error": f"Insufficient stock in {from_loc}"}), 400

        db.execute(
            "UPDATE location_stock SET stock = stock - ? WHERE location_code = ? AND product_id = ?",
            (qty, from_loc, pid),
        )
        db.execute(
            """
            INSERT INTO location_stock (location_code, product_id, stock)
            VALUES (?, ?, ?)
            ON CONFLICT(location_code, product_id)
            DO UPDATE SET stock = location_stock.stock + EXCLUDED.stock
            """,
            (to_loc, pid, qty),
        )
        db.commit()
        return jsonify({"message": f"Transferred {qty} of '{prod['name']}' from {from_loc} to {to_loc}."})
    finally:
        db.close()


@app.post("/api/checkout")
@login_required
def api_checkout():
    data = request.get_json(force=True)
    loc = allowed_location(data.get("location", "LOC1"))
    items = data.get("items", [])
    discount_pct = float(data.get("discount_pct", 0))
    cash_paid = float(data.get("cash_paid", 0))

    if not items or not (0 <= discount_pct <= 100) or cash_paid < 0:
        return jsonify({"error": "Invalid checkout data"}), 400

    db = DBAdapter()
    try:
        subtotal = 0.0
        resolved = []
        for entry in items:
            pid = int(entry["product_id"])
            qty = int(entry["qty"])
            if qty <= 0:
                db.rollback()
                return jsonify({"error": "Invalid qty"}), 400

            prod = db.fetchone(
                """
                SELECT p.id, p.name, p.price, COALESCE(ls.stock, 0) AS stock
                FROM products p
                LEFT JOIN location_stock ls
                  ON p.id = ls.product_id AND ls.location_code = ?
                WHERE p.id = ?
                """,
                (loc, pid),
            )
            if not prod or prod["stock"] < qty:
                db.rollback()
                return jsonify({"error": f"Insufficient stock in {loc}"}), 400

            db.execute(
                "UPDATE location_stock SET stock = stock - ? WHERE location_code = ? AND product_id = ?",
                (qty, loc, pid),
            )
            line_total = qty * float(prod["price"])
            subtotal += line_total
            resolved.append((pid, prod["name"], qty, float(prod["price"]), line_total))

        disc_amt = subtotal * (discount_pct / 100.0)
        net_total = subtotal - disc_amt
        if cash_paid + 1e-9 < net_total:
            db.rollback()
            return jsonify({"error": "Cash paid is less than net total"}), 400

        balance = cash_paid - net_total
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cashier = session.get("username", "unknown")

        if db.is_pg:
            bill_row = db.fetchone(
                """
                INSERT INTO bills (
                    location_code, cashier_user, created_at, subtotal, discount_pct, net_total, cash_paid, balance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
                """,
                (loc, cashier, now_str, subtotal, discount_pct, net_total, cash_paid, balance),
            )
            bill_id = bill_row["id"]
        else:
            db.execute(
                """
                INSERT INTO bills (
                    location_code, cashier_user, created_at, subtotal, discount_pct, net_total, cash_paid, balance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (loc, cashier, now_str, subtotal, discount_pct, net_total, cash_paid, balance),
            )
            bill_id = db.fetchone("SELECT last_insert_rowid() AS id")["id"]

        lines = []
        for pid, name, qty, price, line_total in resolved:
            db.execute(
                """
                INSERT INTO bill_items (bill_id, product_id, item_name, qty, price, line_total)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (bill_id, pid, name, qty, price, line_total),
            )
            lines.append(f"{name[:18]:<18} {qty:<3} {line_total:>8.2f}")

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    receipt = (
        "=================================\n"
        "          GLOBAL TECH            \n"
        f"     {LOCATIONS[loc]:<29}\n"
        f" Bill #: {bill_id} | {now_str}\n"
        "=================================\n"
        + "\n".join(lines)
        + "\n---------------------------------\n"
        f"SUBTOTAL:                {subtotal:>8.2f}\n"
        f"DISCOUNT ({discount_pct:.1f}%):          {disc_amt:>8.2f}\n"
        f"NET TOTAL:               {net_total:>8.2f}\n"
        f"CASH PAID:               {cash_paid:>8.2f}\n"
        f"BALANCE:                 {balance:>8.2f}\n"
        "================================="
    )
    return jsonify({"bill_id": bill_id, "receipt": receipt})


@app.get("/api/sales-summary")
@login_required
def api_sales_summary():
    db = DBAdapter()
    try:
        rows = db.fetchall(
            "SELECT location_code, COALESCE(SUM(net_total), 0.0) AS total FROM bills GROUP BY location_code"
        )
        summary = {"LOC1": 0.0, "LOC2": 0.0, "ALL": 0.0}
        for r in rows:
            code = r["location_code"]
            val = float(r["total"])
            summary[code] = val
            summary["ALL"] += val
        return jsonify(summary)
    finally:
        db.close()


@app.get("/export-csv")
@login_required
def export_csv():
    db = DBAdapter()
    try:
        rows = db.fetchall(
            """
            SELECT b.id AS bill_no, b.location_code, b.cashier_user, b.created_at,
                   bi.item_name, bi.qty, bi.price, bi.line_total
            FROM bill_items bi
            JOIN bills b ON bi.bill_id = b.id
            ORDER BY bi.id DESC
            """
        )
    finally:
        db.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Bill No", "Location", "Cashier", "Date Time", "Item", "Qty", "Price", "Total"])
    for r in rows:
        writer.writerow(
            [
                r["bill_no"],
                r["location_code"],
                r["cashier_user"],
                r["created_at"],
                r["item_name"],
                r["qty"],
                r["price"],
                r["line_total"],
            ]
        )

    output = "\ufeff" + buf.getvalue()
    return Response(
        output,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=printshop_sales.csv"},
    )


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)