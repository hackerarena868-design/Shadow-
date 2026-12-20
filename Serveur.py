import json, os, secrets, sqlite3, threading, time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import requests
from flask import Flask, Response, jsonify, request, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import psycopg2, psycopg2.extras
    HAS_PG = True
except ImportError:
    HAS_PG = False

HAITI_TZ = ZoneInfo("America/Port-au-Prince")
APP_NAME = "SHADOW PASS"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEBAPP_DIR = os.path.join(BASE_DIR, "Webapp")
TELEGRAM_TOKEN = (os.environ.get("TELEGRAM_TOKEN") or os.environ.get("BOT_TOKEN") or "").strip()
ADMIN_CHAT_ID = str(os.environ.get("ADMIN_CHAT_ID") or os.environ.get("ALLOWED_ADMIN_IDS") or "").split(",")[0].strip()
WEBHOOK_SECRET = (os.environ.get("WEBHOOK_SECRET") or "sp_secret_2026").strip()
TELEGRAM_CONTACT = os.environ.get("TELEGRAM_CONTACT", "@Kaizen_sensi").strip()
NATCASH_NUMBER = os.environ.get("NATCASH_NUMBER", "56466804").strip()
NATCASH_ACCOUNT_HOLDER = os.environ.get("NATCASH_ACCOUNT_HOLDER", "Inconnu").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
DEFAULT_CATALOG = {
    "Pass Android Panel": {"2 jours": {"price": 701, "cost": 451, "category": "android", "is_panel": 1, "kind": "panel"}},
    "VPN Standard Android": {"30 jours": {"price": 405, "cost": None, "category": "vpn_android", "is_panel": 0, "kind": "vpn"}},
    "Bot WhatsApp": {"30 jours": {"price": 500, "cost": None, "category": "whatsapp_bot", "is_panel": 0, "kind": "whatsapp_bot"}},
}
DEFAULT_ANNOUNCEMENT_TITLE = "Nouveautés SHADOW PASS"
DEFAULT_ANNOUNCEMENT = "VPN VIP Pro : accès canal privé et bonus."

def now_haiti(): return datetime.now(timezone.utc).astimezone(HAITI_TZ)
def now_haiti_str(): return now_haiti().strftime("%d/%m/%Y %H:%M")
def is_no(v): return (v or "").strip().lower() in {"non", "nn", "no", "aucun", "-"}
def is_pg(): return bool(DATABASE_URL and HAS_PG)

def get_conn():
    if is_pg():
        url = DATABASE_URL + ("&sslmode=require" if "?" in DATABASE_URL and "sslmode=" not in DATABASE_URL else ("?sslmode=require" if "sslmode=" not in DATABASE_URL else ""))
        return psycopg2.connect(url)
    conn = sqlite3.connect("shadow_pass.db", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

db_lock = threading.Lock()
def exec_sql(sql, params=(), fetchone=False, fetchall=False, returning_id=False):
    stmt = sql.replace("?", "%s") if is_pg() else sql
    with db_lock:
        conn = get_conn()
        try:
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) if is_pg() else conn.cursor()
            if returning_id and is_pg() and "returning" not in stmt.lower():
                stmt = stmt.rstrip().rstrip(";") + " RETURNING id"
            cur.execute(stmt, params)
            res = None
            if fetchone:
                r = cur.fetchone(); res = dict(r) if r else None
            elif fetchall:
                res = [dict(r) for r in cur.fetchall()]
            elif returning_id:
                res = cur.fetchone()["id"] if is_pg() else cur.lastrowid
            conn.commit()
            return res
        finally:
            cur.close(); conn.close()
            def init_db():
    id_col = "SERIAL PRIMARY KEY" if is_pg() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    exec_sql(f"CREATE TABLE IF NOT EXISTS users (id {id_col}, username TEXT NOT NULL, email TEXT UNIQUE, password_hash TEXT, google_sub TEXT UNIQUE, avatar_url TEXT DEFAULT '', balance_htg INTEGER DEFAULT 0, tg_chat_id TEXT DEFAULT '', created_at TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, device_fp TEXT DEFAULT '', last_seen TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS catalog_items (id {id_col}, product_name TEXT NOT NULL, duration TEXT NOT NULL, price_htg INTEGER NOT NULL, cost_htg INTEGER, category TEXT NOT NULL, product_kind TEXT DEFAULT 'panel', is_panel INTEGER DEFAULT 0, active INTEGER DEFAULT 1, UNIQUE(product_name, duration))")
    exec_sql(f"CREATE TABLE IF NOT EXISTS orders (id {id_col}, order_code TEXT UNIQUE NOT NULL, user_id INTEGER NOT NULL, customer_name TEXT NOT NULL, natcash_phone TEXT NOT NULL, transcode TEXT NOT NULL, items_json TEXT NOT NULL, total_htg INTEGER NOT NULL, status TEXT DEFAULT 'pending', created_at TEXT NOT NULL, order_date TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS notifications (id {id_col}, user_id INTEGER NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, is_read INTEGER DEFAULT 0, created_at TEXT NOT NULL)")
    for k, v in {"brand_name": APP_NAME, "natcash_number": NATCASH_NUMBER, "natcash_holder": NATCASH_ACCOUNT_HOLDER, "telegram_contact": TELEGRAM_CONTACT, "announcement_title": DEFAULT_ANNOUNCEMENT_TITLE, "announcement": DEFAULT_ANNOUNCEMENT}.items():
        if not exec_sql("SELECT key FROM settings WHERE key = ?", (k,), fetchone=True):
            exec_sql("INSERT INTO settings (key, value) VALUES (?, ?)", (k, v))
    for prod, durs in DEFAULT_CATALOG.items():
        for dur, m in durs.items():
            if not exec_sql("SELECT id FROM catalog_items WHERE product_name = ? AND duration = ?", (prod, dur), fetchone=True):
                exec_sql("INSERT INTO catalog_items (product_name, duration, price_htg, cost_htg, category, product_kind, is_panel, active) VALUES (?, ?, ?, ?, ?, ?, ?, 1)", (prod, dur, m["price"], m["cost"], m["category"], m["kind"], m["is_panel"]))

def get_setting(k, d=""):
    r = exec_sql("SELECT value FROM settings WHERE key = ?", (k,), fetchone=True)
    return r["value"] if r else d
    app = Flask(__name__, static_folder=WEBAPP_DIR, static_url_path="/webapp")

def tg_api(method, payload=None):
    if not TELEGRAM_TOKEN: return {"ok": False, "error": "TELEGRAM_TOKEN manquant"}
    try:
        return requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}", json=payload or {}, timeout=15).json()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

def send_tg_message(chat_id, text):
    if not chat_id: return None
    return tg_api("sendMessage", {"chat_id": str(chat_id), "text": text, "parse_mode": "HTML"})

def current_user():
    auth = request.headers.get("Authorization", "")
    token = auth.replace("Bearer ", "").strip() if auth.startswith("Bearer ") else ""
    if not token: return None
    sess = exec_sql("SELECT * FROM sessions WHERE token = ?", (token,), fetchone=True)
    if not sess: return None
    return exec_sql("SELECT * FROM users WHERE id = ?", (sess["user_id"],), fetchone=True)
    @app.route("/")
def index():
    for candidate in ("index.html", "webapp.html"):
        p = os.path.join(WEBAPP_DIR, candidate)
        if os.path.exists(p):
            return send_from_directory(WEBAPP_DIR, candidate)
    return jsonify({"ok": True, "service": APP_NAME})

@app.route("/api/health")
def health():
    try:
        init_db()
        row = exec_sql("SELECT 1 AS ok", fetchone=True)
        return jsonify({"ok": True, "db": row["ok"]})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

@app.route("/api/config")
def api_config():
    init_db()
    items = exec_sql("SELECT * FROM catalog_items WHERE active = 1 ORDER BY id ASC", fetchall=True) or []
    return jsonify({"ok": True, "brand_name": get_setting("brand_name", APP_NAME), "natcash_number": get_setting("natcash_number", NATCASH_NUMBER), "telegram_contact": get_setting("telegram_contact", TELEGRAM_CONTACT), "catalog": items})
    
