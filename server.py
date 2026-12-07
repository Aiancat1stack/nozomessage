#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
НОЗО — локальный мессенджер-сервер
==================================
Двойной клик по этому файлу (или run-server.bat) поднимает на твоём
компьютере мини-сервер. Люди заходят по твоему адресу, регистрируются,
общаются и звонят. Твой компьютер служит сервером.

   Зависимости: НЕТ. Только стандартный Python (http.server + sqlite3).
   Порт по умолчанию: 8000.  Админ: "@nozo_offical" (пароль панели 7680).

Запуск:
   python server.py            -> сервер на 0.0.0.0:8000
   python server.py --port 9000
"""
import os
import sys
import json
import sqlite3
import hashlib
import random
import string
import time
import socketserver
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------- конфиг ----------------
ROOT_ADMIN_USERNAME = "nozo_offical"   # единственный админ
ADMIN_PASSWORD      = "7680"           # пароль скрытой админ-панели
PORT                = 8000
DB_FILE             = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nozo.db")
WEB_DIR             = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR          = os.path.join(WEB_DIR, "uploads")

# ---------------- база данных ----------------
def db():
    con = sqlite3.connect(DB_FILE)
    con.row_factory = sqlite3.Row
    init_db(con)
    return con

_db_inited = False
def init_db(con):
    global _db_inited
    if _db_inited: return
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE,
        name TEXT NOT NULL,
        pass_hash TEXT NOT NULL,
        bio TEXT DEFAULT '',
        is_admin INTEGER DEFAULT 0,
        is_verified INTEGER DEFAULT 0,
        custom_title TEXT,
        role TEXT DEFAULT 'user',
        banned INTEGER DEFAULT 0,
        warnings INTEGER DEFAULT 0,
        stars INTEGER DEFAULT 0,
        stars_forever INTEGER DEFAULT 0,
        phone TEXT DEFAULT '',
        twofa_enabled INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS verify_codes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        code TEXT NOT NULL,
        phone TEXT NOT NULL,
        purpose TEXT DEFAULT 'phone',
        used INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS gifts (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        emoji TEXT NOT NULL,
        price INTEGER NOT NULL,
        collection TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS sent_gifts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        gift_id TEXT NOT NULL,
        from_id INTEGER NOT NULL,
        to_id INTEGER NOT NULL,
        note TEXT DEFAULT '',
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat TEXT NOT NULL,
        sender_id INTEGER NOT NULL,
        text TEXT NOT NULL,
        author_username TEXT,
        author_name TEXT,
        author_verified INTEGER DEFAULT 0,
        is_system INTEGER DEFAULT 0,
        file_id INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS uploads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fname TEXT NOT NULL,
        stored TEXT NOT NULL,
        size INTEGER NOT NULL,
        mime TEXT DEFAULT '',
        sender_id INTEGER NOT NULL,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS tokens (
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS calls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room TEXT NOT NULL,
        from_id INTEGER NOT NULL,
        to_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        sdp TEXT,
        state TEXT DEFAULT 'ringing',
        created_at TEXT DEFAULT (datetime('now'))
    );
    """)
    con.commit()
    # миграции: добавить колонки, которых может не быть в старой базе
    cols = [r["name"] for r in con.execute("PRAGMA table_info(users)").fetchall()]
    if "stars" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN stars INTEGER DEFAULT 0")
    if "stars_forever" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN stars_forever INTEGER DEFAULT 0")
    if "phone" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN phone TEXT DEFAULT ''")
    if "twofa_enabled" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN twofa_enabled INTEGER DEFAULT 0")
    # миграция file_id в messages
    mcols = [r["name"] for r in con.execute("PRAGMA table_info(messages)").fetchall()]
    if "file_id" not in mcols:
        con.execute("ALTER TABLE messages ADD COLUMN file_id INTEGER DEFAULT 0")
    # главный администратор всегда имеет бесконечные звёзды
    con.execute("UPDATE users SET stars_forever=1 WHERE username=?", (ROOT_ADMIN_USERNAME,))
    # наполнить каталог подарков
    _seed_gifts(con)
    con.commit()
    # одноразовая акция: всем зарегистрированным по 50 звёзд (появляется системное сообщение)
    if not con.execute("SELECT value FROM meta WHERE key='gta6_drop'").fetchone():
        con.execute("UPDATE users SET stars = stars + 50 WHERE 1=1")
        con.execute("INSERT OR IGNORE INTO meta (key,value) VALUES ('gta6_drop','1')")
        try:
            sys_msg(con, "🎮 Вышел подарок GTA 6 — всем игрокам начислено по 50 ⭐!")
        except Exception:
            pass
    con.commit()
    _db_inited = True

def now_ts():
    return datetime.now().astimezone().isoformat()

# ---------------- хелперы ----------------
def hsh(pw, salt=None):
    if salt is None:
        salt = "".join(random.choices(string.ascii_letters + string.digits, k=16))
    h = hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 200000).hex()
    return f"{salt}${h}"

def verify(pw, stored):
    try:
        salt, h = stored.split('$', 1)
    except Exception:
        return False
    return hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 200000).hex() == h

def pub_user(r):
    return {
        "id": r["id"], "username": r["username"], "name": r["name"], "bio": r["bio"],
        "is_admin": bool(r["is_admin"]), "is_verified": bool(r["is_verified"]),
        "custom_title": r["custom_title"], "role": r["role"], "banned": bool(r["banned"]),
        "warnings": r["warnings"], "stars": r["stars"], "stars_forever": bool(r["stars_forever"]),
        "phone": r["phone"] or "", "twofa_enabled": bool(r["twofa_enabled"]),
        "created_at": r["created_at"]
    }

def json_resp(handler, data, code=200):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.end_headers()
    handler.wfile.write(body)

def read_body(handler):
    try:
        ln = int(handler.headers.get("Content-Length", 0))
    except ValueError:
        ln = 0
    raw = handler.rfile.read(ln) if ln else b""
    try:
        return json.loads(raw.decode("utf-8")) if raw else {}
    except Exception:
        return {}

def auth(handler):
    h = handler.headers.get("Authorization", "")
    if h.startswith("Bearer "):
        token = h[7:]
    else:
        token = handler.path_qs.get("token", "")
    if not token:
        return None
    con = db()
    row = con.execute(
        "SELECT u.* FROM users u JOIN tokens t ON t.token=? WHERE t.user_id=u.id",
        (token,)).fetchone()
    return row

def sys_msg(con, text):
    con.execute(
        "INSERT INTO messages (chat, sender_id, text, is_system) VALUES ('general',0,?,1)",
        (text,))
    con.commit()

# ---------------- SMS / верификация ----------------
# Настоящие SMS шлются через sms.ru. Два способа указать ключ:
#   1) файл config.json (рядом с сервером): {"sms_api_id": "ТВОЙ_КЛЮЧ"}
#   2) переменная окружения SMS_RU_API_ID
# Пока ключа нет — код печатается в консоль и возвращается в интерфейс (тест).
SMS_RU_API_ID = os.environ.get("SMS_RU_API_ID", "").strip()
if not SMS_RU_API_ID:
    try:
        _cfg = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
        with open(_cfg, "r", encoding="utf-8") as _f:
            _jcfg = json.load(_f)
        SMS_RU_API_ID = str(_jcfg.get("sms_api_id", "") or "").strip()
    except Exception:
        SMS_RU_API_ID = ""

def sms_active():
    return bool(SMS_RU_API_ID)

def send_sms(phone, code, purpose):
    """Отправить код по СМС через sms.ru; вернуть (ok, message)."""
    if SMS_RU_API_ID:
        try:
            import urllib.parse
            msg = ("Код Нозо: " + code if purpose == "phone"
                   else "Код входа в Нозо: " + code)
            qs = urllib.parse.urlencode({
                "api_id": SMS_RU_API_ID, "to": phone, "msg": msg,
                "json": "1", "from": "", "time": "0", "translit": "0"})
            with urllib.request.urlopen("https://sms.ru/sms/send?" + qs, timeout=15) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("status") == "OK":
                return True, "СМС отправлено"
            return False, "SMS-сервис: %s" % (data.get("status_text") or "ошибка")
        except Exception as e:
            return False, "SMS-ошибка: %s" % e
    # тестовый режим без sms.ru — печатаем код в консоль (окно сервера)
    reason = "привязка телефона" if purpose == "phone" else "вход в аккаунт"
    print("\n=============================================")
    print("   📲 КОД ПОДТВЕРЖДЕНИЯ (%s)" % reason)
    print("   Номер: %s" % phone)
    print("   >>> %s <<<" % code)
    print("=============================================\n")
    sys.stdout.flush()
    return False, "Код отправлен в окно сервера"

# ---------------- каталог подарков ----------------
def GIFT_CATALOG():
    return [
        {"id":"rose",          "name":"Роза",            "emoji":"🌹",  "price":5,   "collection":"Классика"},
        {"id":"chocolate",     "name":"Шоколадка",        "emoji":"🍫",  "price":15,  "collection":"Классика"},
        {"id":"heart",         "name":"Сердечко",         "emoji":"❤️",  "price":25,  "collection":"Классика"},
        {"id":"bear",          "name":"Мишка",            "emoji":"🧸",  "price":50,  "collection":"Классика"},
        {"id":"cake",          "name":"Тортик",           "emoji":"🎂",  "price":75,  "collection":"Классика"},
        {"id":"gem",           "name":"Драгоценный камень","emoji":"💎", "price":100, "collection":"Классика"},
        {"id":"crown",         "name":"Корона",           "emoji":"👑",  "price":150, "collection":"Королевская"},
        {"id":"ring",          "name":"Кольцо",           "emoji":"💍",  "price":250, "collection":"Королевская"},
        {"id":"rocket",        "name":"Ракета",           "emoji":"🚀",  "price":400, "collection":"Космос"},
        {"id":"star_special",  "name":"Золотая звезда",   "emoji":"⭐",  "price":500, "collection":"Космос"},
        {"id":"gta6",          "name":"GTA 6",            "emoji":"🎮",  "price":666, "collection":"Эксклюзив"},
        {"id":"dragon",        "name":"Дракон",           "emoji":"🐉",  "price":1000,"collection":"Эксклюзив"},
        {"id":"unicorn",       "name":"Единорог",         "emoji":"🦄",  "price":1500,"collection":"Эксклюзив"},
        {"id":"time_machine",  "name":"Машина времени",   "emoji":"⏳",  "price":2500,"collection":"Легендарная"},
        {"id":"black_hole",    "name":"Чёрная дыра",      "emoji":"🕳️",  "price":5000,"collection":"Легендарная"},
        {"id":"shark",         "name":"Акула",            "emoji":"🦈",  "price":1000000000000000, "collection":"Легендарная"},
    ]

def _seed_gifts(con):
    for g in GIFT_CATALOG():
        con.execute(
            "INSERT OR IGNORE INTO gifts (id,name,emoji,price,collection) VALUES (?,?,?,?,?)",
            (g["id"], g["name"], g["emoji"], g["price"], g["collection"]))

# ---------------- HTTP-сервер ----------------
class Handler(BaseHTTPRequestHandler):
    server_version = "Nozo/1.0"

    def log_message(self, fmt, *args):
        sys.stdout.write("[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), fmt % args))
        sys.stdout.flush()

    # разобрать query string
    def _parse_qs(self):
        path, _, qs = self.path.partition("?")
        from urllib.parse import parse_qs
        self.path2 = path
        self.qs = parse_qs(qs)
        self.path_qs = {k: v[0] for k, v in self.qs.items()}

    # ---------------- GET ----------------
    def do_GET(self):
        self._parse_qs()
        p = self.path2

        # раздача фронтенда
        if p in ("/", "/index.html"):
            self._serve_file("index.html", "text/html; charset=utf-8")
            return
        if p == "/api.php" or p.startswith("/api.php?"):
            self.handle_api(method="GET")
            return
        if os.path.isfile(os.path.join(WEB_DIR, p.lstrip("/"))):
            fname = p.lstrip("/")
            ctype = "application/octet-stream"
            if fname.endswith(".css"): ctype = "text/css"
            elif fname.endswith(".js"): ctype = "application/javascript"
            elif fname.endswith(".svg"): ctype = "image/svg+xml"
            elif fname.endswith(".png"): ctype = "image/png"
            elif fname.endswith(".jpg") or fname.endswith(".jpeg"): ctype = "image/jpeg"
            self._serve_file(fname, ctype)
            return

        json_resp(self, {"ok": False, "error": "Not found"}, 404)

    def do_POST(self):
        self._parse_qs()
        if self.path2 == "/api.php" or self.path2.startswith("/api.php"):
            self.handle_api(method="POST")
            return
        json_resp(self, {"ok": False, "error": "Not found"}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def _serve_file(self, name, ctype):
        fp = os.path.join(WEB_DIR, name)
        if not os.path.isfile(fp):
            json_resp(self, {"ok": False, "error": "Not found"}, 404)
            return
        with open(fp, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---------------- API ----------------
    def handle_api(self, method):
        act = self.path_qs.get("action", "")
        con = db()

        # --- CORS/underline ---
        if method == "GET" and act == "":
            json_resp(self, {"ok": True, "service": "nozo", "actions":
                ["register","login","me","users","send","messages","admin","call_new","call_pending","call_accept","call_answer","call_end","gift_send","gift_received","gift_catalog","delete_user","transfer","phone_send","phone_verify","login_step2","upload","file"]})
            return

        # ---------- РЕГИСТРАЦИЯ ----------
        if act == "register" and method == "POST":
            b = read_body(self)
            username = (b.get("username") or "").strip().lower()
            name = (b.get("name") or "").strip()
            password = str(b.get("password") or "")
            if not name: return json_resp(self, {"ok":False,"error":"Введи имя"}, 400)
            if len(password) < 4: return json_resp(self, {"ok":False,"error":"Пароль: минимум 4 символа"}, 400)

            is_root = (username == ROOT_ADMIN_USERNAME)

            if username:
                if con.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone():
                    return json_resp(self, {"ok":False,"error":"Этот юзернейм уже занят"}, 409)

            if is_root:
                # владелец админского юзернейма — единственный админ
                if con.execute("SELECT COUNT(*) c FROM users WHERE is_admin=1").fetchone()["c"] > 0:
                    return json_resp(self, {"ok":False,"error":"Главный администратор уже назначен"}, 403)
                password = ADMIN_PASSWORD

            cur = con.execute(
                "INSERT INTO users (username, name, pass_hash, role, is_admin, stars, stars_forever) VALUES (?,?,?,?,?,?,?)",
                (username or None, name, hsh(password), "admin" if is_root else "user",
                 1 if is_root else 0, 50, 1 if is_root else 0))
            uid = cur.lastrowid
            token = self._mk_token(con, uid)
            con.commit()
            if is_root:
                sys_msg(con, "Главный администратор встал за штурвал Нозо 🛡️")
            return json_resp(self, {"ok":True,"token":token,"user":pub_user(con.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone())})

        # ---------- ВХОД ----------
        if act == "login" and method == "POST":
            b = read_body(self)
            login = (b.get("username") or "").strip().lower()
            password = str(b.get("password") or "")
            row = con.execute("SELECT * FROM users WHERE username=? OR name=?", (login, login)).fetchone()
            if not row: return json_resp(self, {"ok":False,"error":"Пользователь не найден"}, 404)
            ok = (row["username"] == ROOT_ADMIN_USERNAME
                  and password == ADMIN_PASSWORD) or verify(password, row["pass_hash"])
            if not ok: return json_resp(self, {"ok":False,"error":"Неверный пароль"}, 401)
            if row["banned"]: return json_resp(self, {"ok":False,"error":"Аккаунт заблокирован"}, 403)
            # двухшаговый вход: если привязан телефон и включён twofa — отправляем код
            if row["twofa_enabled"] and row["phone"]:
                code = "".join(random.choices("0123456789", k=4))
                ok2, msg = send_sms(row["phone"], code, "login")
                con.execute("INSERT INTO verify_codes (user_id, code, phone, purpose) VALUES (?,?,?,?)",
                            (row["id"], code, row["phone"], "login"))
                con.commit()
                if ok2:
                    return json_resp(self, {"ok":True,"need_twofa":True,"login_id":row["id"],
                                            "phone": row["phone"],"delivered":True})
                # код уходит в окно сервера (или SMS), в ответ не кладём
                return json_resp(self, {"ok":True,"need_twofa":True,"login_id":row["id"],
                                        "phone": row["phone"],"delivered":False,"note":msg})
            token = self._mk_token(con, row["id"])
            con.commit()
            return json_resp(self, {"ok":True,"token":token,"user":pub_user(row)})

        # ---------- ВХОД: шаг 2 (ввод кода) ----------
        if act == "login_step2" and method == "POST":
            b = read_body(self)
            code = str(b.get("code") or "").strip()
            login_id = int(b.get("login_id") or 0)
            rw = con.execute(
                "SELECT * FROM verify_codes WHERE user_id=? AND code=? AND used=0 AND purpose='login' "
                "AND created_at > datetime('now','-10 minute') ORDER BY id DESC LIMIT 1",
                (login_id, code)).fetchone()
            if not rw:
                return json_resp(self, {"ok":False,"error":"Неверный или истёкший код"}, 400)
            con.execute("UPDATE verify_codes SET used=1 WHERE id=?", (rw["id"],))
            row = con.execute("SELECT * FROM users WHERE id=?", (login_id,)).fetchone()
            token = self._mk_token(con, row["id"])
            con.commit()
            return json_resp(self, {"ok":True,"token":token,"user":pub_user(row)})

        u = auth(self)
        if not u:
            return json_resp(self, {"ok":False,"error":"Не авторизован"}, 401)

        # ---------- МОЙ ПРОФИЛЬ ----------
        if act == "me":
            return json_resp(self, {"ok":True,"user":pub_user(u)})

        # ---------- СПИСОК ПОЛЬЗОВАТЕЛЕЙ ----------
        if act == "users":
            rows = con.execute("SELECT * FROM users ORDER BY name").fetchall()
            return json_resp(self, {"ok":True,"users":[pub_user(r) for r in rows]})

        # ---------- КАТАЛОГ ПОДАРКОВ ----------
        if act == "gift_catalog":
            rows = con.execute("SELECT * FROM gifts ORDER BY price ASC").fetchall()
            return json_resp(self, {"ok":True,"gifts":[dict(r) for r in rows]})

        # ---------- ПОЛУЧЕННЫЕ МНОЙ ПОДАРКИ ----------
        if act == "gift_received":
            rows = con.execute("""
                SELECT s.*, g.name AS gname, g.emoji AS gemoji, g.collection AS gcol,
                       fr.name AS from_name, fr.username AS from_username
                FROM sent_gifts s
                JOIN gifts g ON g.id = s.gift_id
                LEFT JOIN users fr ON fr.id = s.from_id
                WHERE s.to_id = ? ORDER BY s.id DESC
            """, (u["id"],)).fetchall()
            out = [{
                "gift": g["gift_id"], "name": g["gname"], "emoji": g["gemoji"],
                "collection": g["gcol"] or "", "note": g["note"],
                "from_id": g["from_id"], "fromName": g["from_name"], "fromUsername": g["from_username"],
                "time": g["created_at"]
            } for g in rows]
            return json_resp(self, {"ok":True,"gifts":out})

        # ---------- ОТПРАВИТЬ ПОДАРОК ----------
        if act == "gift_send" and method == "POST":
            if u["banned"]: return json_resp(self, {"ok":False,"error":"Вы заблокированы"}, 403)
            b = read_body(self)
            gid = (b.get("gift") or "").strip()
            to_ref = (b.get("to") or "").strip()
            note = (b.get("note") or "").strip()[:200]
            g = con.execute("SELECT * FROM gifts WHERE id=?", (gid,)).fetchone()
            if not g: return json_resp(self, {"ok":False,"error":"Такого подарка нет"}, 404)
            # определить получателя
            to = None
            if to_ref.isdigit():
                to = con.execute("SELECT * FROM users WHERE id=?", (int(to_ref),)).fetchone()
            else:
                to = con.execute("SELECT * FROM users WHERE username=? OR name=?",
                                 (to_ref.lower(), to_ref)).fetchone()
            if not to or to["id"] == u["id"]:
                return json_resp(self, {"ok":False,"error":"Пользователь не найден"}, 404)
            spen = g["price"]
            # бесконечные звёзды у админа — ничего не списываем
            if not u["stars_forever"]:
                if u["stars"] < spen:
                    return json_resp(self, {"ok":False,"error":"Не хватает звёзд"}, 402)
                con.execute("UPDATE users SET stars = stars - ? WHERE id=?", (spen, u["id"]))
            # получатель получает одноразовую "ценность" подарка не в звёздах — увеличим его счётчик подарков
            con.execute("INSERT INTO sent_gifts (gift_id, from_id, to_id, note) VALUES (?,?,?,?)",
                        (gid, u["id"], to["id"], note))
            con.commit()
            return json_resp(self, {"ok":True,"stars_left": -1 if u["stars_forever"] else u["stars"] - spen})

        # ---------- ПЕРЕВОД ЗВЁЗД ----------
        if act == "transfer" and method == "POST":
            if u["banned"]: return json_resp(self, {"ok":False,"error":"Вы заблокированы"}, 403)
            b = read_body(self)
            to_ref = str(b.get("to") or "").strip()
            amount = int(b.get("amount") or 0)
            if amount <= 0:
                return json_resp(self, {"ok":False,"error":"Сумма должна быть больше нуля"}, 400)
            to = None
            if to_ref.isdigit():
                to = con.execute("SELECT * FROM users WHERE id=?", (int(to_ref),)).fetchone()
            else:
                to = con.execute("SELECT * FROM users WHERE username=? OR name=?",
                                 (to_ref.lower(), to_ref)).fetchone()
            if not to or to["id"] == u["id"]:
                return json_resp(self, {"ok":False,"error":"Для перевода выбери другого пользователя"}, 404)
            # списание
            if not u["stars_forever"]:
                if u["stars"] < amount:
                    return json_resp(self, {"ok":False,"error":"Не хватает звёзд"}, 402)
                con.execute("UPDATE users SET stars = stars - ? WHERE id=?", (amount, u["id"]))
            # начисление (не бесконечному адресату — просто плюс; если адресат бесконечный — смысла нет, но пусть)
            con.execute("UPDATE users SET stars = stars + ? WHERE id=?", (amount, to["id"]))
            con.commit()
            sys_msg(con, "⭐ %s перевёл %d звёзд %s" % (u["name"], amount, to["name"]))
            # вернуть актуальный баланс
            me = con.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
            return json_resp(self, {"ok":True,
                                    "stars_forever": bool(me["stars_forever"]),
                                    "stars_left": -1 if me["stars_forever"] else me["stars"]})

        # ---------- ПРИВЯЗКА ТЕЛЕФОНА: отправить код ----------
        if act == "phone_send" and method == "POST":
            b = read_body(self)
            phone = str(b.get("phone") or "").strip()
            phone = phone.replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
            if not phone or len(phone) < 10:
                return json_resp(self, {"ok":False,"error":"Введи корректный номер телефона"}, 400)
            code = "".join(random.choices("0123456789", k=4))
            ok, msg = send_sms(phone, code, "phone")
            con.execute("INSERT INTO verify_codes (user_id, code, phone) VALUES (?,?,?)",
                        (u["id"], code, phone))
            con.commit()
            # код уходит в окно сервера (или SMS), в ответ не кладём
            return json_resp(self, {"ok":True,"delivered":ok,"note":msg,"phone":phone})

        # ---------- ПРИВЯЗКА ТЕЛЕФОНА: подтвердить код ----------
        if act == "phone_verify" and method == "POST":
            b = read_body(self)
            code = str(b.get("code") or "").strip()
            row = con.execute(
                "SELECT * FROM verify_codes WHERE user_id=? AND code=? AND used=0 "
                "AND created_at > datetime('now','-10 minute') ORDER BY id DESC LIMIT 1",
                (u["id"], code)).fetchone()
            if not row:
                return json_resp(self, {"ok":False,"error":"Неверный или истёкший код"}, 400)
            con.execute("UPDATE verify_codes SET used=1 WHERE id=?", (row["id"],))
            con.execute("UPDATE users SET phone=?, twofa_enabled=? WHERE id=?",
                        (row["phone"], u["twofa_enabled"] or 0, u["id"]))
            con.commit()
            return json_resp(self, {"ok":True,"phone":row["phone"]})

        # ---------- ВКЛ/ВЫКЛ ДВУХШАГОВОГО ВХОДА ----------
        if act == "twofa_toggle" and method == "POST":
            b = read_body(self)
            on = bool(b.get("enabled"))
            row = con.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
            if on and not row["phone"]:
                return json_resp(self, {"ok":False,"error":"Сначала привяжи номер телефона"}, 400)
            con.execute("UPDATE users SET twofa_enabled=? WHERE id=?", (1 if on else 0, u["id"]))
            con.commit()
            return json_resp(self, {"ok":True,"twofa_enabled":bool(on)})

        # ---------- УДАЛЕНИЕ ПОЛЬЗОВАТЕЛЯ (только админ) ----------
        if act == "delete_user" and method == "POST":
            if not u["is_admin"]:
                return json_resp(self, {"ok":False,"error":"Нет прав администратора"}, 403)
            b = read_body(self)
            target = (b.get("target") or "").strip().lower()
            tu = con.execute("SELECT * FROM users WHERE username=? OR name=?", (target,target)).fetchone()
            if not tu: return json_resp(self, {"ok":False,"error":"Пользователь не найден"}, 404)
            if tu["username"] == ROOT_ADMIN_USERNAME:
                return json_resp(self, {"ok":False,"error":"Нельзя удалить главного администратора"}, 403)
            uname = tu["name"]
            con.execute("DELETE FROM tokens WHERE user_id=?", (tu["id"],))
            con.execute("DELETE FROM messages WHERE sender_id=?", (tu["id"],))
            con.execute("DELETE FROM sent_gifts WHERE from_id=? OR to_id=?", (tu["id"], tu["id"]))
            con.execute("DELETE FROM calls WHERE from_id=? OR to_id=?", (tu["id"], tu["id"]))
            con.execute("DELETE FROM users WHERE id=?", (tu["id"],))
            con.commit()
            sys_msg(con, "🗑️ Пользователь «%s» был удалён" % uname)
            return json_resp(self, {"ok":True})

        # ---------- ОТПРАВКА ----------
        if act == "send" and method == "POST":
            if u["banned"]: return json_resp(self, {"ok":False,"error":"Вы заблокированы"}, 403)
            b = read_body(self)
            text = (b.get("text") or "").strip()
            chat = b.get("chat") or "general"
            file_id = int(b.get("file_id") or 0)
            if not text and not file_id: return json_resp(self, {"ok":False,"error":"Пустое сообщение"}, 400)
            if len(text) > 2000: return json_resp(self, {"ok":False,"error":"Сообщение слишком длинное"}, 400)
            if chat.startswith("dm:"):
                # нормализация ключа ДМ: оба собеседника используют dm:min:max
                tgt = chat[3:]
                tid = None
                if tgt.isdigit():
                    r0 = con.execute("SELECT id FROM users WHERE id=?", (int(tgt),)).fetchone()
                    if r0: tid = int(r0["id"])
                else:
                    r0 = con.execute("SELECT id FROM users WHERE username=? OR name=?", (tgt.lower(), tgt)).fetchone()
                    if r0: tid = int(r0["id"])
                if tid is None:
                    return json_resp(self, {"ok":False,"error":"Пользователь не найден"}, 404)
                a, b = min(u["id"], tid), max(u["id"], tid)
                chat = "dm:%d:%d" % (a, b)
            cur = con.execute(
                "INSERT INTO messages (chat, sender_id, text, author_username, author_name, author_verified, file_id) VALUES (?,?,?,?,?,?,?)",
                (chat, u["id"], text, u["username"], u["name"], u["is_verified"], file_id))
            con.commit()
            return json_resp(self, {"ok":True,"message_id":cur.lastrowid})

        # ---------- ЗАГРУЗКА ФАЙЛА ----------
        if act == "upload" and method == "POST":
            if u["banned"]: return json_resp(self, {"ok":False,"error":"Вы заблокированы"}, 403)
            fname = self.headers.get("X-File-Name", "")
            fname = os.path.basename(fname or "").strip() or "file"
            mime = self.headers.get("X-File-Type", "")
            try:
                ln = int(self.headers.get("Content-Length", 0))
            except ValueError:
                ln = 0
            if ln <= 0:
                return json_resp(self, {"ok":False,"error":"Пустой файл"}, 400)
            MAX_UPLOAD = 100 * 1024 * 1024  # 100 МБ
            if ln > MAX_UPLOAD:
                return json_resp(self, {"ok":False,"error":"Файл больше 100 МБ"}, 413)
            os.makedirs(UPLOAD_DIR, exist_ok=True)
            # хранилище: имя без пользовательских символов; уникальный префикс
            import re
            safe = re.sub(r"[^\w.\-]", "_", fname)
            stored = "%d_%s" % (int(time.time() * 1000), safe) if safe else str(int(time.time()*1000))
            fp = os.path.join(UPLOAD_DIR, stored)
            with open(fp, "wb") as f:
                remaining = ln
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk: break
                    f.write(chunk)
                    remaining -= len(chunk)
            cur = con.execute(
                "INSERT INTO uploads (fname, stored, size, mime, sender_id) VALUES (?,?,?,?,?)",
                (fname, stored, ln, mime, u["id"]))
            con.commit()
            return json_resp(self, {"ok":True,"file_id":cur.lastrowid,"name":fname,
                                    "size":ln,"mime":mime,"stored":stored})

        # ---------- СКАЧИВАНИЕ ФАЙЛА ----------
        if act == "file":
            fid = int(self.path_qs.get("id", "0") or 0)
            up = con.execute("SELECT * FROM uploads WHERE id=?", (fid,)).fetchone()
            if not up:
                return json_resp(self, {"ok":False,"error":"Файл не найден"}, 404)
            fp = os.path.join(UPLOAD_DIR, up["stored"])
            if not os.path.isfile(fp):
                return json_resp(self, {"ok":False,"error":"Файл удалён с диска"}, 404)
            try:
                with open(fp, "rb") as f:
                    body = f.read()
            except Exception:
                return json_resp(self, {"ok":False,"error":"Не удалось прочитать файл"}, 500)
            ctype = up["mime"] or "application/octet-stream"
            safe_name = up["fname"].replace('"', "")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", 'inline; filename="%s"' % safe_name)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass
            return

        # ---------- ЧТЕНИЕ ----------
        if act == "messages":
            chatx = self.path_qs.get("chat", "general")
            after = int(self.path_qs.get("after", "0") or 0)
            limit = int(self.path_qs.get("limit", "100") or 100)
            if limit > 500: limit = 500
            # нормализация ключа ДМ при чтении
            if chatx.startswith("dm:") and not chatx.startswith("dm:") is False:
                parts = chatx[3:].split(":")
                # если вид 'dm:ID' -> привести к 'dm:min:max' относительно текущего юзера
                if len(parts) == 1 and parts[0].isdigit():
                    tid = int(parts[0])
                    a, b = min(u["id"], tid), max(u["id"], tid)
                    chatx = "dm:%d:%d" % (a, b)
            rows = con.execute(
                "SELECT * FROM messages WHERE chat=? AND id>? ORDER BY id ASC LIMIT ?",
                (chatx, after, limit)).fetchall()
            out = []
            for r in rows:
                item = {
                    "id": r["id"], "chat": r["chat"], "sender_id": r["sender_id"],
                    "fromUsername": r["author_username"], "fromName": r["author_name"],
                    "fromVerified": bool(r["author_verified"]), "text": r["text"],
                    "is_system": bool(r["is_system"]), "time": r["created_at"]
                }
                if r["file_id"]:
                    up = con.execute("SELECT * FROM uploads WHERE id=?", (r["file_id"],)).fetchone()
                    if up:
                        item["file"] = {
                            "id": up["id"], "name": up["fname"], "size": up["size"],
                            "mime": up["mime"] or "", "stored": up["stored"]
                        }
                out.append(item)
            return json_resp(self, {"ok":True,"messages":out,"now":0})

        # ---------- АДМИН ----------
        if act == "admin" and method == "POST":
            if not u["is_admin"]: return json_resp(self, {"ok":False,"error":"Нет прав администратора"}, 403)
            b = read_body(self)
            sub = b.get("action")
            target = (b.get("target") or "").strip().lower()
            tu = con.execute("SELECT * FROM users WHERE username=? OR name=?", (target,target)).fetchone()
            if not tu: return json_resp(self, {"ok":False,"error":"Пользователь не найден"}, 404)
            if tu["username"] == ROOT_ADMIN_USERNAME and tu["id"] != u["id"]:
                return json_resp(self, {"ok":False,"error":"Нельзя трогать главного администратора"}, 403)

            if sub == "ban":
                newv = 0 if tu["banned"] else 1
                con.execute("UPDATE users SET banned=? WHERE id=?", (newv, tu["id"]))
                sys_msg(con, ("🚫 Пользователь %s заблокирован" if newv else "✅ Пользователь %s разблокирован") % tu["name"])
                return json_resp(self, {"ok":True,"banned":bool(newv)})
            if sub == "verify":
                newv = 0 if tu["is_verified"] else 1
                con.execute("UPDATE users SET is_verified=? WHERE id=?", (newv, tu["id"]))
                con.commit()
                return json_resp(self, {"ok":True,"verified":bool(newv)})
            if sub == "title":
                title = (b.get("title") or "").strip()
                con.execute("UPDATE users SET custom_title=? WHERE id=?", (title or None, tu["id"]))
                con.commit()
                return json_resp(self, {"ok":True,"title":title or None})
            if sub == "role":
                role = b.get("role") or "user"
                if role == "admin":
                    return json_resp(self, {"ok":False,"error":"Единственный администратор — владелец nozo_offical"}, 403)
                if role not in ("user","mod"): role = "user"
                con.execute("UPDATE users SET role=? WHERE id=?", (role, tu["id"]))
                con.commit()
                return json_resp(self, {"ok":True,"role":role})
            if sub == "warn":
                con.execute("UPDATE users SET warnings=warnings+1 WHERE id=?", (tu["id"],))
                sys_msg(con, "⚠️ %s получил предупреждение" % tu["name"])
                return json_resp(self, {"ok":True})

        # ---------- ЗВОНКИ ----------
        if act == "call_new" and method == "POST":
            b = read_body(self)
            to_ref = (b.get("to") or "").strip()
            kind = b.get("kind") or "audio"
            sdp = b.get("sdp") or ""
            # цель можно задать как id ("123") или имя/юзернейм
            to = None
            if to_ref.isdigit():
                to = con.execute("SELECT id,name,username FROM users WHERE id=?", (int(to_ref),)).fetchone()
            else:
                to = con.execute("SELECT id,name,username FROM users WHERE username=? OR name=?",
                                 (to_ref.lower(), to_ref)).fetchone()
            if not to: return json_resp(self, {"ok":False,"error":"Пользователь не найден"}, 404)
            room = "".join(random.choices(string.ascii_letters+string.digits, k=12))
            cur = con.execute("INSERT INTO calls (room,from_id,to_id,kind,sdp) VALUES (?,?,?,?,?)",
                              (room, u["id"], to["id"], kind, sdp))
            con.commit()
            return json_resp(self, {"ok":True,"room":room,"call_id":cur.lastrowid})

        if act == "call_pending":
            c = con.execute(
                "SELECT * FROM calls WHERE to_id=? AND state='ringing' AND created_at > datetime('now','-30 second') ORDER BY id DESC LIMIT 1",
                (u["id"],)).fetchone()
            if not c:
                return json_resp(self, {"ok":True,"call":None})
            fr = con.execute("SELECT id,name,username FROM users WHERE id=?", (c["from_id"],)).fetchone()
            if not fr:
                return json_resp(self, {"ok":True,"call":None})
            return json_resp(self, {"ok":True,"call":{
                "call_id": c["id"], "room": c["room"], "kind": c["kind"], "sdp": c["sdp"],
                "from": {"id": fr["id"], "name": fr["name"], "username": fr["username"]}}})

        if act == "call_accept" and method == "POST":
            b = read_body(self)
            cid = int(b.get("call_id") or 0)
            sdp = b.get("sdp") or ""
            cur = con.execute("UPDATE calls SET state='active', sdp=? WHERE id=? AND to_id=?", (sdp, cid, u["id"]))
            con.commit()
            return json_resp(self, {"ok":True,"accepted":cur.rowcount>0})

        if act == "call_answer":
            cid = int(self.path_qs.get("call_id", "0") or 0)
            c = con.execute("SELECT * FROM calls WHERE id=? AND from_id=? AND state='active'", (cid, u["id"])).fetchone()
            return json_resp(self, {"ok":True,"sdp": c["sdp"] if c else None})

        if act == "call_end" and method == "POST":
            b = read_body(self)
            cid = int(b.get("call_id") or 0)
            con.execute("UPDATE calls SET state='ended' WHERE id=? AND (from_id=? OR to_id=?)", (cid, u["id"], u["id"]))
            con.commit()
            return json_resp(self, {"ok":True,"ended":True})

        return json_resp(self, {"ok":False,"error":"Неизвестное действие"}, 400)

    def _mk_token(self, con, uid):
        token = hashlib.sha256((str(uid) + str(random.random()) + now_ts()).encode()).hexdigest()
        con.execute("INSERT INTO tokens (token, user_id) VALUES (?,?)", (token, uid))
        return token

# ---------------- локальный IP ----------------
def local_ips():
    ips = set()
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
        finally:
            s.close()
    except Exception:
        pass
    try:
        import subprocess
        out = subprocess.check_output(["ipconfig"], text=True, errors="ignore")
        import re
        for m in re.finditer(r"IPv4[^\n]*:\s*([\d.]+)", out):
            ips.add(m.group(1))
    except Exception:
        pass
    return sorted(ips)

# ---------------- main ----------------
def main():
    global PORT
    if "--port" in sys.argv:
        i = sys.argv.index("--port")
        if len(sys.argv) > i+1:
            PORT = int(sys.argv[i+1])

    os.makedirs(os.path.dirname(DB_FILE) or ".", exist_ok=True)
    # инициализация базы при старте
    con = db(); con.close()

    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    host, port = httpd.server_address[0], httpd.server_address[1]

    print("=" * 58)
    print("   🦈  НОЗО — мессенджер запущен!  🦈")
    print("=" * 58)
    print()
    print("  На этом компьютере (открой в браузере):")
    print("     http://localhost:%d" % port)
    print()
    ips = local_ips()
    if ips:
        print("  Для ДРУГИХ устройств/телефонов в той же сети:")
        for ip in ips:
            print("     http://%s:%d   <- отправь этот адрес друзьям" % (ip, port))
    print()
    print("  Из интернета: адрес даёт проброс порта/теннель (см. README).")
    print("  Админ: @%s  (пароль скрытой панели: %s)" % (ROOT_ADMIN_USERNAME, ADMIN_PASSWORD))
    print("  Ctrl+C — остановить сервер.")
    print()
    webbrowser.open("http://localhost:%d" % port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен. Пока! 🦈")
        sys.exit(0)

if __name__ == "__main__":
    main()