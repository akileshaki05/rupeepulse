import json
import os
import secrets
import uuid
from functools import wraps
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS
import mysql.connector
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()

app = Flask(__name__)
CORS(app)


def get_db():
    kwargs = {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", 3306)),
        "user": os.getenv("DB_USER", "root"),
        "password": os.getenv("DB_PASSWORD", ""),
        "database": os.getenv("DB_NAME", "rupeepulse"),
    }
    if os.getenv("DB_SSL", "false").lower() == "true":
        kwargs["ssl_disabled"] = False
    return mysql.connector.connect(**kwargs)


def init_tables():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
          id VARCHAR(36) PRIMARY KEY,
          name VARCHAR(100) NOT NULL,
          email VARCHAR(191) UNIQUE NOT NULL,
          password_hash VARCHAR(255) NOT NULL,
          auth_token VARCHAR(64) NULL,
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
          id VARCHAR(36) PRIMARY KEY,
          user_id VARCHAR(36) NOT NULL,
          flow ENUM('in', 'out') NOT NULL,
          amount DECIMAL(12, 2) NOT NULL,
          category VARCHAR(64) NOT NULL,
          txn_date DATE NOT NULL,
          payment_mode ENUM('UPI', 'Cash', 'Card', 'Bank Transfer') NOT NULL,
          note VARCHAR(255) DEFAULT '',
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS budgets (
          user_id VARCHAR(36) NOT NULL,
          category VARCHAR(64) NOT NULL,
          monthly_limit DECIMAL(12, 2) NOT NULL DEFAULT 0,
          PRIMARY KEY (user_id, category),
          FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS savings_goals (
          id VARCHAR(36) PRIMARY KEY,
          user_id VARCHAR(36) NOT NULL,
          name VARCHAR(100) NOT NULL,
          target_amount DECIMAL(12, 2) NOT NULL,
          saved_amount DECIMAL(12, 2) NOT NULL DEFAULT 0,
          deposits_json JSON NULL,
          created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)
    conn.commit()
    cur.close()
    conn.close()


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        auth = request.headers.get("Authorization", "")
        token = auth.replace("Bearer ", "").strip()
        if not token:
            return jsonify({"error": "Missing token"}), 401
        conn = get_db()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT id, name, email FROM users WHERE auth_token = %s", (token,))
        user = cur.fetchone()
        cur.close()
        conn.close()
        if not user:
            return jsonify({"error": "Invalid or expired token"}), 401
        return fn(user, *args, **kwargs)
    return wrapper


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/api/health")
def health():
    conn = get_db()
    conn.close()
    return jsonify({"status": "ok", "database": "mysql"})


@app.route("/api/auth/register", methods=["POST"])
def register():
    d = request.get_json(force=True)
    name = (d.get("name") or "").strip()
    email = (d.get("email") or "").strip().lower()
    password = d.get("password") or ""
    if not email or len(password) < 4:
        return jsonify({"error": "Valid email and password (4+ chars) required"}), 400
    uid = f"u-{uuid.uuid4().hex[:10]}"
    token = secrets.token_hex(24)
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO users (id, name, email, password_hash, auth_token) VALUES (%s, %s, %s, %s, %s)",
            (uid, name or email.split("@")[0], email, generate_password_hash(password), token),
        )
        conn.commit()
    except mysql.connector.IntegrityError:
        cur.close()
        conn.close()
        return jsonify({"error": "Email already registered"}), 409
    cur.close()
    conn.close()
    return jsonify({"token": token, "user": {"id": uid, "name": name or email.split("@")[0], "email": email}}), 201


@app.route("/api/auth/login", methods=["POST"])
def login():
    d = request.get_json(force=True)
    email = (d.get("email") or "").strip().lower()
    password = d.get("password") or ""
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM users WHERE email = %s", (email,))
    user = cur.fetchone()
    if not user or not check_password_hash(user["password_hash"], password):
        cur.close()
        conn.close()
        return jsonify({"error": "Invalid email or password"}), 401
    token = secrets.token_hex(24)
    cur.execute("UPDATE users SET auth_token = %s WHERE id = %s", (token, user["id"]))
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"token": token, "user": {"id": user["id"], "name": user["name"], "email": user["email"]}})


@app.route("/api/transactions", methods=["GET", "POST"])
@require_auth
def transactions(user):
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    if request.method == "GET":
        cur.execute(
            "SELECT id, flow, amount, category, txn_date AS date, payment_mode AS mode, note "
            "FROM transactions WHERE user_id = %s ORDER BY txn_date DESC",
            (user["id"],),
        )
        rows = cur.fetchall()
        cur.close()
        conn.close()
        for r in rows:
            r["amount"] = float(r["amount"])
            r["date"] = str(r["date"])
        return jsonify(rows)

    d = request.get_json(force=True)
    tid = d.get("id") or f"t-{uuid.uuid4().hex[:10]}"
    cur.execute(
        "INSERT INTO transactions (id, user_id, flow, amount, category, txn_date, payment_mode, note) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tid, user["id"], d["flow"], float(d["amount"]), d["category"], d["date"], d["mode"], d.get("note", "")),
    )
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"id": tid, "status": "created"}), 201


@app.route("/api/transactions/<tid>", methods=["DELETE"])
@require_auth
def delete_txn(user, tid):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM transactions WHERE id = %s AND user_id = %s", (tid, user["id"]))
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"status": "deleted"})


@app.route("/api/budgets", methods=["GET", "PUT"])
@require_auth
def budgets(user):
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    if request.method == "GET":
        cur.execute("SELECT category, monthly_limit FROM budgets WHERE user_id = %s", (user["id"],))
        rows = cur.fetchall()
        cur.close()
        conn.close()
        return jsonify({r["category"]: float(r["monthly_limit"]) for r in rows})

    d = request.get_json(force=True)
    cur.execute(
        "INSERT INTO budgets (user_id, category, monthly_limit) VALUES (%s, %s, %s) "
        "ON DUPLICATE KEY UPDATE monthly_limit = VALUES(monthly_limit)",
        (user["id"], d["category"], float(d["monthly_limit"])),
    )
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"status": "updated"})


@app.route("/api/goals", methods=["GET", "POST"])
@require_auth
def goals(user):
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    if request.method == "GET":
        cur.execute("SELECT id, name, target_amount AS target, saved_amount AS saved, deposits_json FROM savings_goals WHERE user_id = %s", (user["id"],))
        rows = cur.fetchall()
        cur.close()
        conn.close()
        for r in rows:
            r["target"] = float(r["target"])
            r["saved"] = float(r["saved"])
            r["deposits"] = json.loads(r["deposits_json"]) if r.get("deposits_json") else []
            r.pop("deposits_json", None)
        return jsonify(rows)

    d = request.get_json(force=True)
    gid = d.get("id") or f"g-{uuid.uuid4().hex[:10]}"
    cur.execute(
        "INSERT INTO savings_goals (id, user_id, name, target_amount, saved_amount, deposits_json) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (gid, user["id"], d["name"], float(d["target"]), float(d.get("saved", 0)), json.dumps(d.get("deposits", []))),
    )
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"id": gid, "status": "created"}), 201


@app.route("/api/goals/<gid>/deposit", methods=["POST"])
@require_auth
def deposit_goal(user, gid):
    d = request.get_json(force=True)
    amt = float(d["amount"])
    date = d.get("date", "")
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT saved_amount, deposits_json FROM savings_goals WHERE id = %s AND user_id = %s", (gid, user["id"]))
    g = cur.fetchone()
    if not g:
        cur.close()
        conn.close()
        return jsonify({"error": "Goal not found"}), 404
    deposits = json.loads(g["deposits_json"]) if g.get("deposits_json") else []
    deposits.insert(0, {"date": date, "amount": amt})
    new_saved = float(g["saved_amount"]) + amt
    cur.execute("UPDATE savings_goals SET saved_amount = %s, deposits_json = %s WHERE id = %s AND user_id = %s", (new_saved, json.dumps(deposits), gid, user["id"]))
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"saved": new_saved, "deposits": deposits})


@app.route("/api/goals/<gid>", methods=["DELETE"])
@require_auth
def delete_goal(user, gid):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM savings_goals WHERE id = %s AND user_id = %s", (gid, user["id"]))
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"status": "deleted"})


if __name__ == "__main__":
    try:
        init_tables()
    except Exception as e:
        print("Warning: could not auto-init MySQL tables yet:", e)
    app.run(debug=True, port=int(os.getenv("PORT", 5000)))
