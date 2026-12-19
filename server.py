import io
import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from flask import Flask, Response, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import psycopg2
    import psycopg2.extras
    HAS_PG = True
except ImportError:
    HAS_PG = False

HAITI_TZ = ZoneInfo("America/Port-au-Prince")
APP_NAME = "SHADOW PASS"
TELEGRAM_TOKEN = (os.environ.get("TELEGRAM_TOKEN") or os.environ.get("BOT_TOKEN") or "").strip()
ADMIN_CHAT_ID = str(
    os.environ.get("ADMIN_CHAT_ID")
    or os.environ.get("ALLOWED_ADMIN_IDS")
    or os.environ.get("ALLOWED_ADMIN_ID")
    or ""
).split(",")[0].strip()
TELEGRAM_CONTACT = os.environ.get("TELEGRAM_CONTACT", "@Kaizen_sensi").strip()
NATCASH_NUMBER = os.environ.get("NATCASH_NUMBER", "56466804").strip()
NATCASH_ACCOUNT_HOLDER = os.environ.get("NATCASH_ACCOUNT_HOLDER", "Inconnu").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()

DEFAULT_CATALOG = {
    "Pass Android Panel": {
        "2 jours": {"price": 701, "cost": 451, "category": "android", "is_panel": 1, "kind": "panel"},
        "7 jours": {"price": 1178, "cost": 678, "category": "android", "is_panel": 1, "kind": "panel"},
        "30 jours": {"price": 2244, "cost": 1244, "category": "android", "is_panel": 1, "kind": "panel"},
        "Permanent": {"price": 14331, "cost": 11331, "category": "android", "is_panel": 1, "kind": "panel"},
    },
    "Pass iPhone Panel": {
        "1 jour": {"price": 701, "cost": 451, "category": "iphone", "is_panel": 1, "kind": "panel"},
        "7 jours": {"price": 1178, "cost": 678, "category": "iphone", "is_panel": 1, "kind": "panel"},
        "Permanent": {"price": 14310, "cost": 11310, "category": "iphone", "is_panel": 1, "kind": "panel"},
    },
    "Pass Émulateur Panel": {
        "1 jour": {"price": 701, "cost": 451, "category": "emulateur", "is_panel": 1, "kind": "panel"},
        "15 jours": {"price": 1404, "cost": 904, "category": "emulateur", "is_panel": 1, "kind": "panel"},
        "30 jours": {"price": 2584, "cost": 1584, "category": "emulateur", "is_panel": 1, "kind": "panel"},
        "Permanent": {"price": 14331, "cost": 11331, "category": "emulateur", "is_panel": 1, "kind": "panel"},
    },
    "VPN Standard Android": {
        "30 jours": {"price": 405, "cost": None, "category": "vpn_android", "is_panel": 0, "kind": "vpn"},
    },
    "VPN VIP Pro Android": {
        "45 jours": {"price": 600, "cost": None, "category": "vpn_android", "is_panel": 0, "kind": "vpn"},
    },
    "VPN Standard iPhone": {
        "30 jours": {"price": 450, "cost": None, "category": "vpn_iphone", "is_panel": 0, "kind": "vpn"},
    },
    "VPN VIP Pro iPhone": {
        "45 jours": {"price": 650, "cost": None, "category": "vpn_iphone", "is_panel": 0, "kind": "vpn"},
    },
    "Bot WhatsApp": {
        "30 jours": {"price": 500, "cost": None, "category": "whatsapp_bot", "is_panel": 0, "kind": "whatsapp_bot"},
    },
}

DEFAULT_ANNOUNCEMENT_TITLE = "Nouveautés SHADOW PASS"
DEFAULT_ANNOUNCEMENT = (
    "Les personnes qui achètent les VPN VIP Pro seront invitées dans notre canal privé "
    "pour recevoir les nouvelles fonctionnalités et les nouveaux bonus !"
)

def is_no(val: str) -> bool:
    return (val or "").strip().lower() in {"non", "nn", "no", "aucun", "aucune", "-"}

def now_haiti() -> datetime:
    return datetime.now(timezone.utc).astimezone(HAITI_TZ)

def now_haiti_str() -> str:
    return now_haiti().strftime("%d/%m/%Y %H:%M")

def today_haiti_str() -> str:
    return now_haiti().strftime("%Y-%m-%d")

def parse_duration_seconds(raw_dur: str) -> int:
    s = (raw_dur or "").strip().lower()
    if not s:
        return 3600
    digits = "".join(ch for ch in s if ch.isdigit())
    num = int(digits) if digits else 1
    if "min" in s:
        return max(60, num * 60)
    if "jour" in s or "day" in s or s.endswith("j") or s.endswith("d"):
        return max(86400, num * 86400)
    return max(3600, num * 3600)

def is_pg() -> bool:
    return bool(DATABASE_URL and HAS_PG)

def get_conn():
    if is_pg():
        return psycopg2.connect(DATABASE_URL, sslmode="require")
    conn = sqlite3.connect("shadow_pass.db", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def q(sql: str) -> str:
    return sql.replace("?", "%s") if is_pg() else sql

db_lock = threading.Lock()

def exec_sql(sql: str, params=(), fetchone=False, fetchall=False, returning_id=False):
    with db_lock:
        conn = get_conn()
        try:
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) if is_pg() else conn.cursor()
            stmt = q(sql)
            if returning_id and is_pg() and "returning" not in stmt.lower():
                stmt = stmt.rstrip().rstrip(";") + " RETURNING id"
            cur.execute(stmt, params)
            result = None
            if fetchone:
                row = cur.fetchone()
                result = dict(row) if row else None
            elif fetchall:
                rows = cur.fetchall()
                result = [dict(r) for r in rows]
            elif returning_id:
                result = cur.fetchone()["id"] if is_pg() else cur.lastrowid
            conn.commit()
            return result
        finally:
            cur.close()
            conn.close()

def init_db():
    id_col = "SERIAL PRIMARY KEY" if is_pg() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    exec_sql(f"CREATE TABLE IF NOT EXISTS users (id {id_col}, username TEXT NOT NULL, email TEXT UNIQUE, password_hash TEXT, google_sub TEXT UNIQUE, avatar_url TEXT DEFAULT '', balance_htg INTEGER DEFAULT 0, tg_chat_id TEXT DEFAULT '', created_at TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, device_fp TEXT DEFAULT '', last_seen TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS catalog_items (id {id_col}, product_name TEXT NOT NULL, duration TEXT NOT NULL, price_htg INTEGER NOT NULL, cost_htg INTEGER, category TEXT NOT NULL, product_kind TEXT DEFAULT 'panel', description TEXT DEFAULT '', delivery_link TEXT DEFAULT '', delivery_video TEXT DEFAULT '', delivery_instructions TEXT DEFAULT '', is_panel INTEGER DEFAULT 0, active INTEGER DEFAULT 1, UNIQUE(product_name, duration))")
    exec_sql(f"CREATE TABLE IF NOT EXISTS orders (id {id_col}, order_code TEXT UNIQUE NOT NULL, user_id INTEGER NOT NULL, customer_name TEXT NOT NULL, customer_email TEXT DEFAULT '', natcash_phone TEXT NOT NULL, transcode TEXT NOT NULL, proof_filename TEXT DEFAULT '', items_json TEXT NOT NULL, total_htg INTEGER NOT NULL, status TEXT DEFAULT 'pending', reject_reason TEXT DEFAULT '', delivery_link TEXT DEFAULT '', delivery_key TEXT DEFAULT '', delivery_duration TEXT DEFAULT '', delivery_video TEXT DEFAULT '', delivery_instructions TEXT DEFAULT '', delivered_flag INTEGER DEFAULT 0, created_at TEXT NOT NULL, order_date TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS notifications (id {id_col}, user_id INTEGER NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, link_url TEXT DEFAULT '', link_label TEXT DEFAULT '', video_url TEXT DEFAULT '', key_code TEXT DEFAULT '', key_duration TEXT DEFAULT '', instructions TEXT DEFAULT '', is_read INTEGER DEFAULT 0, created_at TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS gifts (id {id_col}, title TEXT DEFAULT '', code TEXT DEFAULT '', key_code TEXT DEFAULT '', link_url TEXT DEFAULT '', video_url TEXT DEFAULT '', validity TEXT NOT NULL, expires_at_ts REAL DEFAULT 0, expires_at_label TEXT DEFAULT '', active INTEGER DEFAULT 1, created_at TEXT NOT NULL)")
    exec_sql(f"CREATE TABLE IF NOT EXISTS announcements (id {id_col}, title TEXT NOT NULL, message TEXT NOT NULL, link_url TEXT DEFAULT '', active INTEGER DEFAULT 1, created_at TEXT NOT NULL)")

    for k, v in {
        "brand_name": APP_NAME,
        "shop_subtitle": "Boutique numérique — Panels, VPN & Bot WhatsApp en HTG",
        "whatsapp_bot_desc": "Bot WhatsApp avec réponses/réactions automatiques aux statuts et fonctions incluses dans la version vendue.",
        "natcash_number": NATCASH_NUMBER,
        "natcash_holder": NATCASH_ACCOUNT_HOLDER,
        "telegram_contact": TELEGRAM_CONTACT,
        "announcement_title": DEFAULT_ANNOUNCEMENT_TITLE,
        "announcement": DEFAULT_ANNOUNCEMENT,
        "announcement_link": "",
        "instructions": "Suivez les instructions d'installation et activez votre accès avec attention.",
    }.items():
        if not exec_sql("SELECT key FROM settings WHERE key = ?", (k,), fetchone=True):
            exec_sql("INSERT INTO settings (key, value) VALUES (?, ?)", (k, v))

    if not exec_sql("SELECT id FROM announcements LIMIT 1", fetchone=True):
        exec_sql("INSERT INTO announcements (title, message, link_url, active, created_at) VALUES (?, ?, '', 1, ?)", (DEFAULT_ANNOUNCEMENT_TITLE, DEFAULT_ANNOUNCEMENT, now_haiti_str()))

    for prod, durations in DEFAULT_CATALOG.items():
        for dur, meta in durations.items():
            if not exec_sql("SELECT id FROM catalog_items WHERE product_name = ? AND duration = ?", (prod, dur), fetchone=True):
                exec_sql(
                    "INSERT INTO catalog_items (product_name, duration, price_htg, cost_htg, category, product_kind, is_panel, active) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                    (prod, dur, meta["price"], meta["cost"], meta["category"], meta["kind"], meta["is_panel"]),
                )

def get_setting(key: str, default: str = "") -> str:
    row = exec_sql("SELECT value FROM settings WHERE key = ?", (key,), fetchone=True)
    return row["value"] if row else default

def set_setting(key: str, value: str):
    if exec_sql("SELECT key FROM settings WHERE key = ?", (key,), fetchone=True):
        exec_sql("UPDATE settings SET value = ? WHERE key = ?", (value, key))
    else:
        exec_sql("INSERT INTO settings (key, value) VALUES (?, ?)", (key, value))
        app = Flask(__name__)
admin_wizards = {}
pending_deliveries = {}

def tg_api(method: str, payload: dict = None, files: dict = None):
    if not TELEGRAM_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    try:
        resp = requests.post(url, data=payload or {}, files=files, timeout=20) if files else requests.post(url, json=payload or {}, timeout=15)
        data = resp.json()
        if not data.get("ok"):
            print(f"[TG {method}] {data}")
        return data
    except Exception as exc:
        print(f"[TG ERR {method}] {exc}")
        return None

def admin_keyboard():
    return {
        "keyboard": [
            [{"text": "📦 Commandes"}, {"text": "📊 Finances"}],
            [{"text": "🎁 Cadeau Pass"}, {"text": "🎥 Vidéos"}],
            [{"text": "🔗 Liens"}, {"text": "📢 Annonces"}],
            [{"text": "⚙️ Gestion du site"}, {"text": "💾 Sauvegarde"}],
        ],
        "resize_keyboard": True,
    }

def is_admin_chat(chat_id: str) -> bool:
    return bool(ADMIN_CHAT_ID and str(chat_id) == str(ADMIN_CHAT_ID))

def send_tg_message(chat_id: str, text: str, reply_markup: dict = None):
    if not chat_id:
        return None
    body = {"chat_id": str(chat_id), "text": text, "parse_mode": "HTML"}
    if reply_markup:
        body["reply_markup"] = reply_markup
    return tg_api("sendMessage", body)

def add_user_notification(user_id: int, title: str, message: str, link_url="", link_label="Lien", video_url="", key_code="", key_duration="", instructions=""):
    ck = "" if is_no(key_code) else (key_code or "").strip()
    cl = "" if is_no(link_url) else (link_url or "").strip()
    cv = "" if is_no(video_url) else (video_url or "").strip()
    cd = "" if is_no(key_duration) else (key_duration or "").strip()
    ci = "" if is_no(instructions) else (instructions or "").strip()
    exec_sql(
        "INSERT INTO notifications (user_id, title, message, link_url, link_label, video_url, key_code, key_duration, instructions, is_read, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
        (user_id, title, message, cl, link_label, cv, ck, cd, ci, now_haiti_str()),
    )
    user = exec_sql("SELECT tg_chat_id FROM users WHERE id = ?", (user_id,), fetchone=True)
    if user and user.get("tg_chat_id"):
        lines = [f"🔔 <b>{title}</b>", f"🕒 <i>{now_haiti_str()}</i>", "", message]
        if ck:
            lines += ["", "🔑 <b>Clé :</b>", f"<code>{ck}</code>", f"⏳ <b>Durée :</b> {cd or 'N/A'}"]
        if cl:
            lines += ["", f"🔗 <b>{link_label} :</b> {cl}"]
        if cv:
            lines += ["", f"🎬 <b>Tutoriel / Vidéo :</b> {cv}"]
        if ci:
            lines += ["", f"📌 <b>Instructions :</b> {ci}"]
        send_tg_message(user["tg_chat_id"], "\n".join(lines))

def current_user():
    auth = request.headers.get("Authorization", "")
    token = auth.replace("Bearer ", "").strip() if auth.startswith("Bearer ") else ""
    if not token:
        return None
    sess = exec_sql("SELECT * FROM sessions WHERE token = ?", (token,), fetchone=True)
    if not sess:
        return None
    exec_sql("UPDATE sessions SET last_seen = ? WHERE token = ?", (now_haiti_str(), token))
    return exec_sql("SELECT * FROM users WHERE id = ?", (sess["user_id"],), fetchone=True)

def purge_expired_gifts():
    now_ts = time.time()
    for g in exec_sql("SELECT id, expires_at_ts FROM gifts WHERE active = 1", fetchall=True) or []:
        exp = float(g.get("expires_at_ts") or 0)
        if exp > 0 and now_ts >= exp:
            exec_sql("UPDATE gifts SET active = 0 WHERE id = ?", (g["id"],))

@app.route("/")
def index():
    return Response(HTML_PAGE, mimetype="text/html; charset=utf-8")

@app.route("/api/config")
def api_config():
    purge_expired_gifts()
    items = exec_sql("SELECT * FROM catalog_items WHERE active = 1 ORDER BY id ASC", fetchall=True) or []
    grouped = {}
    for it in items:
        prod = it["product_name"]
        grouped.setdefault(prod, {
            "name": prod,
            "category": it["category"],
            "product_kind": it.get("product_kind") or ("panel" if it["is_panel"] else "vpn"),
            "is_panel": bool(it["is_panel"]),
            "description": it.get("description") or "",
            "durations": [],
        })
        grouped[prod]["durations"].append({"id": it["id"], "duration": it["duration"], "price_htg": it["price_htg"]})
    ann = exec_sql("SELECT * FROM announcements WHERE active = 1 ORDER BY id DESC LIMIT 1", fetchone=True)
    return jsonify({
        "ok": True,
        "brand_name": get_setting("brand_name", APP_NAME),
        "shop_subtitle": get_setting("shop_subtitle"),
        "whatsapp_bot_desc": get_setting("whatsapp_bot_desc"),
        "natcash_number": get_setting("natcash_number", NATCASH_NUMBER),
        "natcash_holder": get_setting("natcash_holder", NATCASH_ACCOUNT_HOLDER),
        "telegram_contact": get_setting("telegram_contact", TELEGRAM_CONTACT),
        "announcement_title": ann["title"] if ann else get_setting("announcement_title"),
        "announcement": ann["message"] if ann else get_setting("announcement"),
        "announcement_link": ann["link_url"] if ann else get_setting("announcement_link"),
        "google_client_id": GOOGLE_CLIENT_ID,
        "now_haiti": now_haiti_str(),
        "catalog": list(grouped.values()),
    })

@app.route("/api/auth/google", methods=["POST"])
def api_auth_google():
    data = request.get_json(force=True) or {}
    id_token = (data.get("credential") or data.get("id_token") or "").strip()
    email = (data.get("email") or "").strip().lower()
    name = (data.get("name") or "").strip()
    google_sub = (data.get("sub") or "").strip()
    picture = (data.get("picture") or "").strip()
    if id_token:
        try:
            resp = requests.get(f"https://oauth2.googleapis.com/tokeninfo?id_token={id_token}", timeout=10)
            if resp.status_code == 200:
                info = resp.json()
                email = (info.get("email") or email).lower()
                name = info.get("name") or name or (email.split("@")[0] if email else "Client Google")
                google_sub = info.get("sub") or google_sub
                picture = info.get("picture") or picture
        except Exception as exc:
            print(f"[GOOGLE OAUTH] {exc}")
    if not email and not google_sub:
        return jsonify({"ok": False, "error": "Connexion Google incomplète."}), 400
    user = exec_sql("SELECT * FROM users WHERE google_sub = ?", (google_sub,), fetchone=True) if google_sub else None
    if not user and email:
        user = exec_sql("SELECT * FROM users WHERE email = ?", (email,), fetchone=True)
    is_new = False
    if not user:
        is_new = True
        base_name = name or (email.split("@")[0] if email else "Client Google")
        uid = exec_sql(
            "INSERT INTO users (username, email, google_sub, avatar_url, created_at) VALUES (?, ?, ?, ?, ?)",
            (base_name[:32], email, google_sub or None, picture, now_haiti_str()),
            returning_id=True,
        )
        user = exec_sql("SELECT * FROM users WHERE id = ?", (uid,), fetchone=True)
    else:
        exec_sql("UPDATE users SET google_sub = COALESCE(google_sub, ?), avatar_url = CASE WHEN ? != '' THEN ? ELSE avatar_url END WHERE id = ?", (google_sub or None, picture, picture, user["id"]))
        user = exec_sql("SELECT * FROM users WHERE id = ?", (user["id"],), fetchone=True)
    if is_new and ADMIN_CHAT_ID:
        send_tg_message(
            ADMIN_CHAT_ID,
            f"🆕 <b>Nouveau client inscrit</b>\n• <b>Nom du compte Google :</b> {user['username']}\n• <b>E-mail :</b> {user['email'] or 'Non fourni'}\n• <b>Date & heure :</b> {now_haiti_str()}",
        )
    token = secrets.token_hex(24)
    exec_sql("INSERT INTO sessions (token, user_id, device_fp, last_seen) VALUES (?, ?, ?, ?)", (token, user["id"], request.headers.get("X-Device-Id", ""), now_haiti_str()))
    return jsonify({"ok": True, "token": token, "user": {"id": user["id"], "username": user["username"], "email": user["email"], "avatar_url": user.get("avatar_url", ""), "balance_htg": user.get("balance_htg", 0)}})

@app.route("/api/auth/register", methods=["POST"])
def api_register():
    data = request.get_json(force=True) or {}
    username = (data.get("username") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    if len(username) < 2 or "@" not in email or len(password) < 4:
        return jsonify({"ok": False, "error": "Champs invalides."}), 400
    if exec_sql("SELECT id FROM users WHERE email = ?", (email,), fetchone=True):
        return jsonify({"ok": False, "error": "E-mail déjà utilisé."}), 400
    uid = exec_sql("INSERT INTO users (username, email, password_hash, created_at) VALUES (?, ?, ?, ?)", (username[:32], email, generate_password_hash(password), now_haiti_str()), returning_id=True)
    token = secrets.token_hex(24)
    exec_sql("INSERT INTO sessions (token, user_id, device_fp, last_seen) VALUES (?, ?, ?, ?)", (token, uid, "", now_haiti_str()))
    return jsonify({"ok": True, "token": token, "user": {"id": uid, "username": username[:32], "email": email, "balance_htg": 0}})

@app.route("/api/auth/login", methods=["POST"])
def api_login():
    data = request.get_json(force=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    user = exec_sql("SELECT * FROM users WHERE email = ?", (email,), fetchone=True)
    if not user or not user.get("password_hash") or not check_password_hash(user["password_hash"], password):
        return jsonify({"ok": False, "error": "Identifiants invalides."}), 401
    token = secrets.token_hex(24)
    exec_sql("INSERT INTO sessions (token, user_id, device_fp, last_seen) VALUES (?, ?, ?, ?)", (token, user["id"], "", now_haiti_str()))
    return jsonify({"ok": True, "token": token, "user": {"id": user["id"], "username": user["username"], "email": user["email"], "avatar_url": user.get("avatar_url", ""), "balance_htg": user.get("balance_htg", 0)}})

@app.route("/api/auth/me", methods=["GET", "POST"])
def api_me():
    user = current_user()
    if not user:
        return jsonify({"ok": False, "error": "Non connecté."}), 401
    if request.method == "POST":
        data = request.get_json(force=True) or {}
        if data.get("avatar_url"):
            exec_sql("UPDATE users SET avatar_url = ? WHERE id = ?", (str(data["avatar_url"])[:500], user["id"]))
        user = exec_sql("SELECT * FROM users WHERE id = ?", (user["id"],), fetchone=True)
    return jsonify({"ok": True, "user": {"id": user["id"], "username": user["username"], "email": user["email"], "avatar_url": user.get("avatar_url", ""), "balance_htg": user.get("balance_htg", 0)}})

@app.route("/api/orders", methods=["GET", "POST"])
def api_orders():
    user = current_user()
    if not user:
        return jsonify({"ok": False, "error": "Connexion requise."}), 401
    if request.method == "GET":
        orders = exec_sql("SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC", (user["id"],), fetchall=True) or []
        for o in orders:
            try:
                o["items"] = json.loads(o["items_json"])
            except Exception:
                o["items"] = []
        notifs = exec_sql("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC", (user["id"],), fetchall=True) or []
        unread = sum(1 for n in notifs if not n.get("is_read"))
        return jsonify({"ok": True, "orders": orders, "notifications": notifs, "unread_count": unread})

    form = request.form if (request.content_type and "multipart/form-data" in request.content_type) else (request.get_json(force=True) or {})
    proof_file = request.files.get("proof") if request.files else None
    customer_name = (form.get("customer_name") or user["username"]).strip()
    natcash_phone = (form.get("natcash_phone") or "").strip()
    transcode = "".join(ch for ch in (form.get("transcode") or "") if ch.isdigit())
    items_raw = form.get("items") or "[]"
    items = json.loads(items_raw) if isinstance(items_raw, str) else items_raw
    if len(transcode) < 6:
        return jsonify({"ok": False, "error": "Code de transaction NatCash invalide."}), 400
    if not items:
        return jsonify({"ok": False, "error": "Panier vide."}), 400

    dup = exec_sql("SELECT order_code, status FROM orders WHERE transcode = ?", (transcode,), fetchone=True)
    duplicate_warning = ""
    if dup:
        duplicate_warning = f"⚠️ <b>DOUBLON DÉTECTÉ :</b> Code déjà utilisé sur <code>{dup['order_code']}</code> ({dup['status']})."

    total_htg = 0
    for it in items:
        prod_name = it.get("product_name") or it.get("category") or ""
        dur_name = it.get("duration") or ""
        row = exec_sql("SELECT price_htg FROM catalog_items WHERE product_name = ? AND duration = ?", (prod_name, dur_name), fetchone=True)
        unit_price = int(row["price_htg"]) if row else int(it.get("price_htg", 0))
        total_htg += unit_price * max(1, int(it.get("qty", 1)))

    order_code = f"SP-{now_haiti().strftime('%m%d%H%M')}-{secrets.token_hex(2).upper()}"
    proof_name = proof_file.filename if proof_file and proof_file.filename else "capture.jpg"
    order_id = exec_sql(
        "INSERT INTO orders (order_code, user_id, customer_name, customer_email, natcash_phone, transcode, proof_filename, items_json, total_htg, status, created_at, order_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
        (order_code, user["id"], customer_name, user.get("email") or "", natcash_phone, transcode, proof_name, json.dumps(items, ensure_ascii=False), total_htg, now_haiti_str(), today_haiti_str()),
        returning_id=True,
    )
    items_txt = "\n".join(f"• <b>{i.get('product_name')}</b> — {i.get('duration')} (x{i.get('qty', 1)})" for i in items)
    tg_text = (
        f"🆕 <b>COMMANDE SHADOW PASS</b>\n"
        f"{duplicate_warning + chr(10) if duplicate_warning else ''}"
        f"• <b>Numéro :</b> <code>{order_code}</code>\n"
        f"• <b>Client :</b> {customer_name}\n"
        f"• <b>E-mail :</b> {user.get('email') or 'N/A'}\n"
        f"• <b>NatCash :</b> <code>{natcash_phone}</code>\n"
        f"• <b>Transaction :</b> <code>{transcode}</code>\n"
        f"• <b>Montant :</b> <b>{total_htg} HTG</b>\n"
        f"• <b>Date/Heure :</b> {now_haiti_str()}\n"
        f"• <b>Produits :</b>\n{items_txt}"
    )
    markup = {"inline_keyboard": [[{"text": "✅ APPROUVER", "callback_data": f"approve:{order_id}"}, {"text": "❌ REFUSER", "callback_data": f"reject:{order_id}"}]]}
    if ADMIN_CHAT_ID:
        if proof_file:
            proof_file.stream.seek(0)
            res = tg_api("sendPhoto", {"chat_id": ADMIN_CHAT_ID, "caption": tg_text, "parse_mode": "HTML", "reply_markup": json.dumps(markup)}, files={"photo": (proof_name, proof_file.stream.read())})
            if not (res and res.get("ok")):
                send_tg_message(ADMIN_CHAT_ID, tg_text, reply_markup=markup)
        else:
            send_tg_message(ADMIN_CHAT_ID, tg_text, reply_markup=markup)
    return jsonify({"ok": True, "id": order_id, "order_code": order_code, "total_htg": total_htg, "duplicate": bool(dup)})

@app.route("/api/notifications/read", methods=["POST"])
def api_mark_read():
    user = current_user()
    if not user:
        return jsonify({"ok": False}), 401
    exec_sql("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
    return jsonify({"ok": True})

@app.route("/api/gifts")
def api_gifts():
    purge_expired_gifts()
    gifts = exec_sql("SELECT * FROM gifts WHERE active = 1 ORDER BY id DESC", fetchall=True) or []
    return jsonify({"ok": True, "gifts": gifts})
    def compute_finances_report() -> str:
    orders = exec_sql("SELECT * FROM orders WHERE status = 'approved'", fetchall=True) or []
    today = today_haiti_str()
    today_orders = [o for o in orders if o.get("order_date") == today]
    revenue = sum(int(o.get("total_htg") or 0) for o in orders)
    today_rev = sum(int(o.get("total_htg") or 0) for o in today_orders)
    cost_known = 0
    missing_cost_lines = 0
    by_cat = {}
    by_day = {}
    for o in orders:
        d = o.get("order_date") or "?"
        by_day[d] = by_day.get(d, 0) + int(o.get("total_htg") or 0)
        for it in json.loads(o.get("items_json") or "[]"):
            prod = it.get("product_name") or it.get("category") or ""
            dur = it.get("duration") or ""
            qty = max(1, int(it.get("qty", 1)))
            amt = int(it.get("price_htg", 0)) * qty
            row = exec_sql("SELECT cost_htg, category FROM catalog_items WHERE product_name = ? AND duration = ?", (prod, dur), fetchone=True)
            cat = (row["category"] if row else prod) or "autre"
            by_cat[cat] = by_cat.get(cat, 0) + amt
            if row and row.get("cost_htg") is not None:
                cost_known += int(row["cost_htg"]) * qty
            else:
                missing_cost_lines += qty
    net = revenue - cost_known
    cat_txt = "\n".join(f"• {k} : <b>{v} HTG</b>" for k, v in by_cat.items()) or "• Aucune"
    day_txt = "\n".join(f"• {k} : <b>{v} HTG</b>" for k, v in sorted(by_day.items(), reverse=True)[:7]) or "• Aucune"
    return (
        f"📊 <b>FINANCES SHADOW PASS</b> ({now_haiti_str()})\n"
        f"• Ventes du jour : <b>{today_rev} HTG</b> ({len(today_orders)} commandes)\n"
        f"• Total encaissé : <b>{revenue} HTG</b>\n"
        f"• Coûts fournisseurs connus : <b>{cost_known} HTG</b>\n"
        f"• Bénéfice net (sur coûts connus) : <b>{net} HTG</b>\n"
        f"• Lignes sans coût configuré : <b>{missing_cost_lines}</b>\n\n"
        f"<b>Par catégorie :</b>\n{cat_txt}\n\n<b>Historique quotidien :</b>\n{day_txt}"
    )

def restore_backup_json(raw_bytes: bytes) -> str:
    data = json.loads(raw_bytes.decode("utf-8"))
    for s in data.get("settings", []):
        set_setting(s["key"], s["value"])
    for c in data.get("catalog_items", []):
        existing = exec_sql("SELECT id FROM catalog_items WHERE product_name = ? AND duration = ?", (c["product_name"], c["duration"]), fetchone=True)
        if existing:
            exec_sql("UPDATE catalog_items SET price_htg=?, cost_htg=?, category=?, product_kind=?, is_panel=?, active=? WHERE id=?", (c["price_htg"], c.get("cost_htg"), c.get("category","panel"), c.get("product_kind","panel"), c.get("is_panel",0), c.get("active",1), existing["id"]))
    for g in data.get("gifts", []):
        if not exec_sql("SELECT id FROM gifts WHERE created_at = ? AND title = ?", (g.get("created_at",""), g.get("title","")), fetchone=True):
            exec_sql("INSERT INTO gifts (title, code, key_code, link_url, video_url, validity, expires_at_ts, expires_at_label, active, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)", (g.get("title",""), g.get("code",""), g.get("key_code",""), g.get("link_url",""), g.get("video_url",""), g.get("validity","24h"), g.get("expires_at_ts",0), g.get("expires_at_label",""), g.get("active",0), g.get("created_at",now_haiti_str())))
    return f"✅ Restauration terminée ({len(data.get('catalog_items',[]))} tarifs, {len(data.get('gifts',[]))} cadeaux)."

def finalize_delivery(chat_id: str, draft: dict):
    order = exec_sql("SELECT * FROM orders WHERE id = ?", (draft["order_id"],), fetchone=True)
    if not order or order.get("delivered_flag"):
        send_tg_message(chat_id, "⚠️ <b>Commande introuvable ou déjà livrée.</b>", reply_markup=admin_keyboard())
        return
    keep = set(draft.get("keep_fields", ["link", "key", "video", "instructions"]))
    link = "" if ("link" not in keep or is_no(draft.get("link",""))) else draft["link"].strip()
    key = "" if ("key" not in keep or is_no(draft.get("key",""))) else draft["key"].strip()
    video = "" if ("video" not in keep or is_no(draft.get("video",""))) else draft["video"].strip()
    instr = "" if ("instructions" not in keep or is_no(draft.get("instructions",""))) else draft["instructions"].strip()
    exec_sql("UPDATE orders SET status='approved', delivered_flag=1, delivery_link=?, delivery_key=?, delivery_duration=?, delivery_video=?, delivery_instructions=? WHERE id=?", (link, key, draft.get("duration",""), video, instr, order["id"]))
    add_user_notification(order["user_id"], f"Livraison — {order['order_code']}", f"Votre commande est prête ({now_haiti_str()}).", link_url=link, video_url=video, key_code=key, key_duration=draft.get("duration",""), instructions=instr)
    pending_deliveries.pop(chat_id, None)
    send_tg_message(chat_id, f"✅ <b>Livraison confirmée</b> pour <code>{order['order_code']}</code>.", reply_markup=admin_keyboard())

def publish_gift_draft(chat_id: str, d: dict):
    exp_dt = now_haiti() + timedelta(seconds=d["seconds"])
    exec_sql("INSERT INTO gifts (title, code, key_code, link_url, video_url, validity, expires_at_ts, expires_at_label, active, created_at) VALUES (?,?,?,?,?,?,?,?,1,?)", ("" if is_no(d.get("title","")) else d.get("title",""), "" if is_no(d.get("code","")) else d.get("code",""), "" if is_no(d.get("key","")) else d.get("key",""), "" if is_no(d.get("link","")) else d.get("link",""), "" if is_no(d.get("video","")) else d.get("video",""), d["duration_label"], time.time()+d["seconds"], f"{d['duration_label']} (jusqu'au {exp_dt.strftime('%d/%m/%Y %H:%M')})", now_haiti_str()))
    pending_deliveries.pop(chat_id, None)
    send_tg_message(chat_id, f"🎁 <b>Cadeau publié</b> ({d['duration_label']}).", reply_markup=admin_keyboard())

def send_delivery_preview(chat_id: str, d: dict):
    keep = d["keep_fields"]
    lines = ["📋 <b>Aperçu livraison</b> (cliquez pour retirer/garder) :"]
    if d.get("link"): lines.append(f"• Lien {'✅' if 'link' in keep else '❌'} : {d['link']}")
    if d.get("key"): lines.append(f"• Clé {'✅' if 'key' in keep else '❌'} : <code>{d['key']}</code>")
    if d.get("video"): lines.append(f"• Vidéo {'✅' if 'video' in keep else '❌'} : {d['video']}")
    if d.get("instructions"): lines.append(f"• Instructions {'✅' if 'instructions' in keep else '❌'} : {d['instructions']}")
    kb = {"inline_keyboard": [
        [{"text": "Toggle Lien", "callback_data": "tog:link"}, {"text": "Toggle Clé", "callback_data": "tog:key"}],
        [{"text": "Toggle Vidéo", "callback_data": "tog:video"}, {"text": "Toggle Instructions", "callback_data": "tog:instructions"}],
        [{"text": "✅ CONFIRMER LA LIVRAISON", "callback_data": "confirm_deliv"}, {"text": "❌ ANNULER", "callback_data": "cancel_deliv"}],
    ]}
    send_tg_message(chat_id, "\n".join(lines), reply_markup=kb)
    
