# -*- coding: utf-8 -*-
"""SMART WAREHOUSE - Flask + SQLite
Chạy trên PythonAnywhere (WSGI) hoặc máy cá nhân: python app.py
"""
import os, re, json, hmac, sqlite3, itertools, difflib, unicodedata
from datetime import datetime, timedelta
from functools import wraps
import requests
from flask import Flask, request, jsonify, session, send_from_directory

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("WMS_DB", os.path.join(BASE, "smart_warehouse.db"))
app = Flask(__name__, static_folder="static", static_url_path="/static")
app.secret_key = os.environ.get("WMS_SECRET", "hay-doi-khoa-bi-mat-nay")
MANAGER_PASSWORD = os.environ.get("WMS_PASSWORD", "admin123")          # quản lý
STAFF_PASSWORD = os.environ.get("WMS_STAFF_PASSWORD", "nhanvien123")   # nhân viên / picker
ZALO_API = "https://bot-api.zaloplatforms.com"
SECRETS = ("zalo_token", "zalo_secret", "as_key")

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS products(sku TEXT PRIMARY KEY, name TEXT NOT NULL, alias TEXT DEFAULT '', unit TEXT DEFAULT '',
  stock INTEGER DEFAULT 0, reserved INTEGER DEFAULT 0, hang INTEGER DEFAULT 1, tang INTEGER DEFAULT 1, vitri INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY, name TEXT, last_ts TEXT, unread INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, direction TEXT, text TEXT, ts TEXT,
  status TEXT, ext_id TEXT, sender TEXT, analysis TEXT, order_id INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS ux_msg ON messages(chat_id, ext_id) WHERE ext_id IS NOT NULL AND ext_id<>'';
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, ext_code TEXT, source TEXT, customer TEXT,
  phone TEXT, address TEXT, note TEXT, status TEXT, assignee TEXT, created_by TEXT, chat_id TEXT, raw_text TEXT,
  ai_status TEXT, ai_json TEXT, reasons TEXT, manual_done INTEGER DEFAULT 0, manual_by TEXT, manual_at TEXT,
  created_at TEXT, claimed_at TEXT, confirmed_at TEXT, exported_at TEXT, reserved_flag INTEGER DEFAULT 0, exported_flag INTEGER DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ord_ext ON orders(ext_code) WHERE ext_code IS NOT NULL AND ext_code<>'';
CREATE TABLE IF NOT EXISTS items(id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER, sku TEXT, raw_name TEXT, qty INTEGER,
  picked INTEGER DEFAULT 0, exported INTEGER DEFAULT 0, pick_state TEXT DEFAULT '', pick_reason TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER, who TEXT, action TEXT, detail TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS lots(id INTEGER PRIMARY KEY AUTOINCREMENT, sku TEXT, lot_code TEXT, qty INTEGER, remaining INTEGER,
  received_at TEXT, expiry TEXT, note TEXT, created_by TEXT);
CREATE INDEX IF NOT EXISTS ix_lots_sku ON lots(sku);
CREATE TABLE IF NOT EXISTS stock_moves(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, type TEXT, sku TEXT, lot_id INTEGER, lot_code TEXT,
  qty INTEGER, order_id INTEGER, by TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS sync_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, ref TEXT, result TEXT, detail TEXT);
"""

# ---------------------------------------------------------------- tiện ích DB
def conn():
    c = sqlite3.connect(DB, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c

def init_db():
    c = conn(); c.executescript(SCHEMA); c.commit(); c.close()

def rows(sql, a=()):
    c = conn()
    try: return [dict(r) for r in c.execute(sql, a).fetchall()]
    finally: c.close()

def one(sql, a=()):
    r = rows(sql, a); return r[0] if r else None

def run(sql, a=()):
    c = conn()
    try:
        cur = c.execute(sql, a); c.commit(); return cur.lastrowid
    finally: c.close()

def now(): return (datetime.utcnow() + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S")

def get_setting(k, d=""):
    r = one("SELECT v FROM settings WHERE k=?", (k,)); return r["v"] if r and r["v"] is not None else d

def set_setting(k, v): run("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

def log(order_id, who, action, detail=""):
    run("INSERT INTO logs(order_id,who,action,detail,ts) VALUES(?,?,?,?,?)", (order_id, who, action, detail, now()))

def sync_log(kind, ref, result, detail=""):
    run("INSERT INTO sync_logs(ts,kind,ref,result,detail) VALUES(?,?,?,?,?)", (now(), kind, ref, result, detail))

# ---------------------------------------------------------------- đăng nhập
def login_required(manager=False):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if "role" not in session: return jsonify(error="Chưa đăng nhập"), 401
            if manager and session["role"] != "manager": return jsonify(error="Chỉ quản lý được thực hiện"), 403
            return f(*a, **k)
        return w
    return deco

def who(): return session.get("name", "?")

@app.post("/api/login")
def api_login():
    d = request.json or {}
    name = (d.get("name") or "").strip() or "Nhân viên"
    pw = d.get("password") or ""
    if hmac.compare_digest(pw, MANAGER_PASSWORD): role = "manager"
    elif hmac.compare_digest(pw, STAFF_PASSWORD): role = "staff"
    else: return jsonify(error="Sai mật khẩu"), 401
    session.update(role=role, name=name)
    return jsonify(ok=True, role=role, name=name)

@app.post("/api/logout")
def api_logout(): session.clear(); return jsonify(ok=True)

@app.get("/api/me")
def api_me(): return jsonify(role=session.get("role"), name=session.get("name"))

@app.get("/")
def index(): return send_from_directory(os.path.join(BASE, "static"), "index.html")

# ---------------------------------------------------------------- cài đặt tích hợp
@app.get("/api/settings")
@login_required()
def settings_get():
    out = {}
    for r in rows("SELECT k,v FROM settings"):
        out[r["k"]] = ("" if r["k"] in SECRETS else r["v"])
        if r["k"] in SECRETS: out[r["k"] + "_set"] = bool(r["v"])
    return jsonify(out)

@app.post("/api/settings")
@login_required(manager=True)
def settings_set():
    for k, v in (request.json or {}).items():
        if k in SECRETS and not v: continue     # để trống = giữ nguyên khóa cũ
        set_setting(k, str(v))
    return jsonify(ok=True)

# ---------------------------------------------------------------- Zalo Bot API
def zalo_call(method, payload=None, timeout=15):
    token = get_setting("zalo_token")
    if not token: raise RuntimeError("Chưa nhập Bot Token Zalo")
    r = requests.post(f"{ZALO_API}/bot{token}/{method}", json=payload or {}, timeout=timeout)
    try: data = r.json()
    except Exception: raise RuntimeError(f"Zalo trả về HTTP {r.status_code}")
    if data.get("ok") is False or (not r.ok and "result" not in data):
        raise RuntimeError(data.get("description") or data.get("message") or json.dumps(data, ensure_ascii=False))
    return data.get("result", data)

def _ts(v):
    try:
        v = float(v); v = v / 1000 if v > 1e11 else v
        return (datetime.utcfromtimestamp(v) + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception: return now()

def ingest_update(u):
    """Nhận 1 update (hoặc danh sách) từ Zalo -> lưu tin nhắn -> AI phân tích. Trả về số tin mới."""
    if isinstance(u, list): return sum(ingest_update(x) for x in u)
    if not isinstance(u, dict): return 0
    if "message" not in u and isinstance(u.get("result"), (dict, list)): return ingest_update(u["result"])
    ev = u.get("event_name") or ""
    msg = u.get("message")
    if not msg or (ev and not ev.startswith("message.")): return 0
    frm, chat = msg.get("from") or {}, msg.get("chat") or {}
    if frm.get("is_bot"): return 0
    chat_id = str(chat.get("id") or frm.get("id") or "")
    if not chat_id: return 0
    ext = str(msg.get("message_id") or "")
    if ext and one("SELECT id FROM messages WHERE chat_id=? AND ext_id=?", (chat_id, ext)): return 0
    name = frm.get("display_name") or frm.get("name") or chat.get("name") or chat_id
    text = msg.get("text")
    non_text = not text
    if non_text: text = "[Khách gửi ảnh/tệp/nhãn dán - hệ thống chưa đọc được nội dung]"
    ts = _ts(msg.get("date")) if msg.get("date") else now()
    mid = run("INSERT INTO messages(chat_id,direction,text,ts,status,ext_id,sender) VALUES(?,?,?,?,?,?,?)",
              (chat_id, "in", text, ts, "received", ext, name))
    if one("SELECT id FROM chats WHERE id=?", (chat_id,)):
        run("UPDATE chats SET name=?, last_ts=?, unread=unread+1 WHERE id=?", (name, ts, chat_id))
    else:
        run("INSERT INTO chats(id,name,last_ts,unread) VALUES(?,?,?,1)", (chat_id, name, ts))
    analyze_message(mid, chat_id, name, text, non_text)
    return 1

def analyze_message(mid, chat_id, name, text, non_text=False):
    res = parse_order(text)
    if non_text:
        res = dict(intent=True, items=[], reasons=["Khách gửi ảnh/tệp, AI chưa đọc được nội dung"], status="can_xu_ly", phone="")
    if not res["intent"]:
        run("UPDATE messages SET analysis=? WHERE id=?", (json.dumps(res, ensure_ascii=False), mid)); return
    status = "nhap" if res["status"] == "ok" else "can_xu_ly"      # KHÔNG tự thành đơn chính thức
    oid = create_order(customer=name, phone=res.get("phone", ""), address="", source="zalo", items=res["items"],
                       status=status, chat_id=chat_id, raw=text, ai=res, by="AI")
    run("UPDATE messages SET analysis=?, order_id=? WHERE id=?", (json.dumps(res, ensure_ascii=False), oid, mid))

@app.post("/api/zalo/webhook")
def zalo_webhook():
    secret = get_setting("zalo_secret")
    if secret and not hmac.compare_digest(request.headers.get("X-Bot-Api-Secret-Token", ""), secret):
        return jsonify(error="forbidden"), 403
    try: n = ingest_update(request.get_json(force=True, silent=True) or {})
    except Exception as e:
        sync_log("zalo", "webhook", "fail", str(e)); n = 0
    return jsonify(ok=True, new=n)       # luôn trả 200 để Zalo không gửi lại liên tục

def zalo_poll_once():
    r = zalo_call("getUpdates", {"timeout": 2}, timeout=10)
    return ingest_update(r) if r else 0

@app.post("/api/zalo/test")
@login_required(manager=True)
def zalo_test():
    try: return jsonify(ok=True, bot=zalo_call("getMe"))
    except Exception as e: return jsonify(ok=False, error=str(e)), 400

@app.post("/api/zalo/webhook/register")
@login_required(manager=True)
def zalo_hook_reg():
    d = request.json or {}
    url = d.get("url") or (request.host_url.rstrip("/").replace("http://", "https://") + "/api/zalo/webhook")
    sec = get_setting("zalo_secret")
    if len(sec) < 8: return jsonify(ok=False, error="Secret Token cần từ 8 đến 256 ký tự (nhập ở mục Zalo)"), 400
    try:
        r = zalo_call("setWebhook", {"url": url, "secret_token": sec}); set_setting("zalo_mode", "webhook")
        return jsonify(ok=True, result=r, url=url)
    except Exception as e: return jsonify(ok=False, error=str(e)), 400

@app.post("/api/zalo/webhook/delete")
@login_required(manager=True)
def zalo_hook_del():
    try: zalo_call("deleteWebhook"); set_setting("zalo_mode", "polling"); return jsonify(ok=True)
    except Exception as e: return jsonify(ok=False, error=str(e)), 400

@app.post("/api/zalo/send-test")
@login_required(manager=True)
def zalo_send_test():
    d = request.json or {}
    return _send(d.get("chat_id", ""), d.get("text") or "Tin nhắn thử từ Smart Warehouse ✅")

def _send(chat_id, text):
    if not chat_id or not text: return jsonify(ok=False, error="Thiếu chat_id hoặc nội dung"), 400
    mid = run("INSERT INTO messages(chat_id,direction,text,ts,status,sender) VALUES(?,?,?,?,?,?)",
              (chat_id, "out", text, now(), "sending", who()))
    try:
        r = zalo_call("sendMessage", {"chat_id": chat_id, "text": text})
        ext = str((r or {}).get("message_id") or "") if isinstance(r, dict) else ""
        run("UPDATE messages SET status='sent', ext_id=? WHERE id=?", (ext or None, mid))
        run("UPDATE chats SET last_ts=? WHERE id=?", (now(), chat_id))
        return jsonify(ok=True, id=mid)
    except Exception as e:
        run("UPDATE messages SET status='failed', analysis=? WHERE id=?", (json.dumps({"error": str(e)}), mid))
        return jsonify(ok=False, error=str(e), id=mid), 502

# ---------------------------------------------------------------- hội thoại
@app.get("/api/chats")
@login_required()
def chats_list():
    cs = rows("SELECT * FROM chats ORDER BY last_ts DESC")
    for c in cs:
        m = one("SELECT text,direction FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 1", (c["id"],))
        c["last"] = (m or {}).get("text", ""); c["last_dir"] = (m or {}).get("direction", "")
    return jsonify(cs)

@app.get("/api/chats/<cid>/messages")
@login_required()
def chat_msgs(cid):
    after = int(request.args.get("after", 0))
    ms = rows("SELECT * FROM messages WHERE chat_id=? AND id>? ORDER BY id", (cid, after))
    for m in ms:
        m["analysis"] = json.loads(m["analysis"]) if m["analysis"] and m["analysis"].startswith("{") else None
        if m["order_id"]:
            m["order"] = one("SELECT id,code,status,ai_status FROM orders WHERE id=?", (m["order_id"],))
    run("UPDATE chats SET unread=0 WHERE id=?", (cid,))
    return jsonify(ms)

@app.post("/api/chats/<cid>/send")
@login_required()
def chat_send(cid): return _send(cid, ((request.json or {}).get("text") or "").strip())

@app.post("/api/chats/<cid>/to-order")
@login_required()
def chat_to_order(cid):
    """Tạo đơn nháp thủ công từ nội dung hội thoại (nhân viên tự bổ sung SKU)."""
    ch = one("SELECT * FROM chats WHERE id=?", (cid,))
    last = one("SELECT text FROM messages WHERE chat_id=? AND direction='in' ORDER BY id DESC LIMIT 1", (cid,))
    oid = create_order(customer=(ch or {}).get("name", ""), phone="", address="", source="zalo", items=[],
                       status="can_xu_ly", chat_id=cid, raw=(last or {}).get("text", ""),
                       ai={"reasons": ["Nhân viên tạo đơn từ hội thoại"]}, by=who(),
                       reasons=["Nhân viên tạo đơn từ hội thoại - cần chọn sản phẩm"])
    return jsonify(ok=True, id=oid)

@app.get("/api/events")
@login_required()
def events():
    """Frontend gọi mỗi vài giây: (1) nếu chế độ polling thì kéo tin mới từ Zalo, (2) trả tin mới để hiện thông báo."""
    since = int(request.args.get("since", 0))
    err = None
    if get_setting("zalo_token") and get_setting("zalo_mode", "polling") == "polling":
        last = float(get_setting("zalo_last_poll", "0") or 0)
        import time
        if time.time() - last >= 3:
            set_setting("zalo_last_poll", str(time.time()))
            try: zalo_poll_once(); set_setting("zalo_poll_err", "")
            except Exception as e: err = str(e); set_setting("zalo_poll_err", err)
    new = rows("SELECT id,chat_id,direction,sender,text,ts FROM messages WHERE id>? ORDER BY id", (since,))
    mx = one("SELECT COALESCE(MAX(id),0) m FROM messages")["m"]
    need = one("SELECT COUNT(*) n FROM orders WHERE status='can_xu_ly'")["n"]
    unread = one("SELECT COALESCE(SUM(unread),0) n FROM chats")["n"]
    return jsonify(messages=new, max_id=mx, need_staff=need, unread=unread,
                   zalo_error=err or get_setting("zalo_poll_err"), mode=get_setting("zalo_mode", "polling"))

# ---------------------------------------------------------------- sản phẩm
@app.get("/api/products")
@login_required()
def products():
    return jsonify(rows("SELECT *, stock-reserved AS available FROM products ORDER BY hang,vitri,tang,sku"))

@app.post("/api/products")
@login_required(manager=True)
def product_save():
    d = request.json or {}
    sku = (d.get("sku") or "").strip().upper()
    if not sku or not d.get("name"): return jsonify(error="Cần SKU và tên sản phẩm"), 400
    run("""INSERT INTO products(sku,name,alias,unit,stock,hang,tang,vitri) VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(sku) DO UPDATE SET name=excluded.name, alias=excluded.alias, unit=excluded.unit,
           stock=excluded.stock, hang=excluded.hang, tang=excluded.tang, vitri=excluded.vitri""",
        (sku, d["name"], d.get("alias", ""), d.get("unit", ""), int(d.get("stock") or 0),
         int(d.get("hang") or 1), int(d.get("tang") or 1), int(d.get("vitri") or 1)))
    return jsonify(ok=True)

@app.delete("/api/products/<sku>")
@login_required(manager=True)
def product_del(sku):
    if one("SELECT 1 x FROM items WHERE sku=? LIMIT 1", (sku,)): return jsonify(error="SKU đã có trong đơn hàng, không xóa được"), 409
    run("DELETE FROM products WHERE sku=?", (sku,)); return jsonify(ok=True)

@app.post("/api/products/demo")
@login_required(manager=True)
def product_demo():
    """Nạp dữ liệu MẪU khi nhân viên bấm nút (không tự chạy). Thay bằng dữ liệu thật của Squishy sau."""
    if one("SELECT 1 x FROM products LIMIT 1"): return jsonify(error="Đã có sản phẩm, không nạp mẫu để tránh lẫn dữ liệu"), 409
    n = 0
    for h in range(1, 4):
        for t in range(1, 3):
            for v in range(1, 4):
                n += 1; sku = f"MAU{n:03d}"
                run("INSERT INTO products(sku,name,alias,unit,stock,hang,tang,vitri) VALUES(?,?,?,?,?,?,?,?)",
                    (sku, f"Sản phẩm mẫu {n}", f"mau {n}", "cái", 50, h, t, v))
    return jsonify(ok=True, added=n)

# ---------------------------------------------------------------- AI đọc đơn (luật + so khớp gần đúng)
UNITS = r"hop|cai|chiec|bich|goi|thung|chai|lon|cuon|bo|cap|kg|g|tui|vi|con|qua|tam|mieng|lo|set|cay|que|tep"
def strip_acc(s):
    s = unicodedata.normalize("NFD", (s or "").lower().replace("đ", "d").replace("Đ", "d"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn")
def norm(s): return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", strip_acc(s))).strip()

def parse_order(text):
    t0 = strip_acc(text)
    phone = (re.findall(r"(?<!\d)(0\d{9,10})(?!\d)", t0) or [""])[0]
    t0 = t0.replace(phone, " ") if phone else t0
    prods = rows("SELECT sku,name,alias FROM products")
    for p in prods:
        p["keys"] = {k for k in [norm(p["sku"]), norm(p["name"])] + [norm(a) for a in (p["alias"] or "").split(",")] if k}
    segs = [s for s in re.split(r"[,;\n+]|\bva\b|\bvoi\b|\bcung\b|\bthem\b|\bnua\b", t0) if s and s.strip()]
    items, reasons = [], []
    for seg in segs:
        s = norm(seg)
        if not s: continue
        hits = []   # (độ dài khóa, sản phẩm, khóa)
        for p in prods:
            for k in p["keys"]:
                if len(k) < 3:
                    pat = rf"\d+\s*(?:(?:{UNITS})\s+)?{re.escape(k)}\b|\b{re.escape(k)}\s*(?:x|)\s*\d+"
                    ok = re.search(pat, s)
                else: ok = re.search(rf"\b{re.escape(k)}\b", s)
                if ok: hits.append((len(k), p, k))
        nums_all = re.findall(r"\d+", s)
        if hits:
            ml = max(h[0] for h in hits)
            top = {h[1]["sku"]: h for h in hits if h[0] == ml}
            if len(top) > 1:
                names = ", ".join(sorted(top)); reasons.append(f"Nhiều sản phẩm có tên gần giống nhau ({names}) trong: \"{seg.strip()}\"")
                items.append(dict(sku=None, raw=seg.strip(), qty=None, candidates=sorted(top))); continue
            p, key = list(top.values())[0][1], list(top.values())[0][2]
            rest = re.sub(rf"\b{re.escape(key)}\b", " ", s)
            nums = [n for n in re.findall(r"\d+", rest) if len(n) < 7]
            if len(nums) == 1 and int(nums[0]) > 0: items.append(dict(sku=p["sku"], raw=seg.strip(), qty=int(nums[0])))
            else:
                reasons.append(f"Chưa rõ số lượng cho {p['name']}" if not nums else f"Có nhiều con số, chưa rõ số lượng cho {p['name']}")
                items.append(dict(sku=p["sku"], raw=seg.strip(), qty=None))
        elif nums_all:
            # có số lượng nhưng không thấy sản phẩm: thử so khớp gần đúng
            best = (0, None); words = s.split()
            for p in prods:
                for k in p["keys"]:
                    n = len(k.split())
                    for i in range(0, max(1, len(words) - n + 1)):
                        r = difflib.SequenceMatcher(None, " ".join(words[i:i + n]), k).ratio()
                        if r > best[0]: best = (r, p)
            if best[1] and best[0] >= 0.8:
                reasons.append(f"Không chắc chắn sản phẩm \"{seg.strip()}\" - có phải {best[1]['name']}?")
                items.append(dict(sku=None, raw=seg.strip(), qty=None, candidates=[best[1]["sku"]]))
            else:
                reasons.append(f"Không xác định được sản phẩm trong: \"{seg.strip()}\"")
                items.append(dict(sku=None, raw=seg.strip(), qty=None))
    kw = re.search(r"\b(dat|mua|lay|order|cho minh|cho em|cho toi|can|giao|ship|gui)\b", t0)
    intent = bool(items) or (bool(kw) and bool(re.search(r"\d", t0)))
    if intent and not items:
        reasons.append("Không xác định được sản phẩm"); items.append(dict(sku=None, raw=text.strip(), qty=None))
    if intent and not prods: reasons.append("Danh mục sản phẩm đang trống - hãy thêm sản phẩm trước")
    ok = intent and not reasons and all(i["sku"] and i["qty"] for i in items)
    return dict(intent=intent, items=items, reasons=reasons, phone=phone, status="ok" if ok else "can_xu_ly")

# ---------------------------------------------------------------- đơn hàng
STATUS_VI = dict(nhap="Đơn nháp (chờ xác nhận)", can_xu_ly="CẦN NHÂN VIÊN XỬ LÝ", moi="Mới", da_nhan="Đã có người tiếp nhận",
                 da_duyet="Đã duyệt - giữ hàng", dang_lay="Đang lấy hàng", cho_xuat="Chờ xuất kho",
                 thieu_hang="Chờ xử lý thiếu hàng", da_xuat="Đã xuất kho", huy="Đã hủy")

def create_order(customer, phone, address, source, items, status, chat_id=None, raw="", ai=None, by="", ext_code=None,
                 note="", reasons=None):
    reasons = reasons if reasons is not None else (ai or {}).get("reasons", [])
    ai_status = None
    if source == "zalo": ai_status = "ok" if status == "nhap" else "can_xu_ly"
    oid = run("""INSERT INTO orders(source,customer,phone,address,note,status,created_by,chat_id,raw_text,ai_status,ai_json,reasons,
                 ext_code,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (source, customer, phone, address, note, status, by, chat_id, raw, ai_status,
               json.dumps(ai, ensure_ascii=False) if ai else None, json.dumps(reasons, ensure_ascii=False), ext_code, now()))
    run("UPDATE orders SET code=? WHERE id=?", (f"DH{oid:05d}", oid))
    for it in items:
        run("INSERT INTO items(order_id,sku,raw_name,qty) VALUES(?,?,?,?)", (oid, it.get("sku"), it.get("raw") or it.get("name") or "", it.get("qty") or 0))
    log(oid, by, "tao_don", f"Nguồn: {source}")
    return oid

def order_full(o):
    o["items"] = rows("""SELECT i.*, p.name, p.stock, p.reserved, p.hang, p.tang, p.vitri, p.unit FROM items i
                         LEFT JOIN products p ON p.sku=i.sku WHERE i.order_id=? ORDER BY i.id""", (o["id"],))
    o["reasons"] = json.loads(o["reasons"]) if o.get("reasons") else []
    o["ai_json"] = json.loads(o["ai_json"]) if o.get("ai_json") else None
    o["status_vi"] = STATUS_VI.get(o["status"], o["status"])
    return o

@app.get("/api/orders")
@login_required()
def orders_list():
    q, a = "SELECT * FROM orders WHERE 1=1", []
    for f in ("status", "source", "assignee"):
        if request.args.get(f): q += f" AND {f}=?"; a.append(request.args[f])
    if session["role"] == "staff" and request.args.get("mine"):
        q += " AND assignee=?"; a.append(who())
    q += " ORDER BY id DESC LIMIT 300"
    out = [order_full(o) for o in rows(q, a)]
    mine = {}
    for o in rows("SELECT assignee, COUNT(*) n FROM orders WHERE assignee IS NOT NULL AND status NOT IN ('da_xuat','huy') GROUP BY assignee"): mine[o["assignee"]] = o["n"]
    return jsonify(orders=out, load=mine)

@app.get("/api/orders/<int:oid>")
@login_required()
def order_get(oid):
    o = one("SELECT * FROM orders WHERE id=?", (oid,))
    if not o: return jsonify(error="Không thấy đơn"), 404
    o = order_full(o); o["logs"] = rows("SELECT * FROM logs WHERE order_id=? ORDER BY id DESC", (oid,)); return jsonify(o)

@app.post("/api/orders")
@login_required()
def order_create():
    d = request.json or {}
    items = []
    for it in d.get("items", []):
        p = one("SELECT sku FROM products WHERE sku=?", ((it.get("sku") or "").upper(),))
        if not p: return jsonify(error=f"SKU không tồn tại: {it.get('sku')}"), 400
        if int(it.get("qty") or 0) <= 0: return jsonify(error="Số lượng phải lớn hơn 0"), 400
        items.append(dict(sku=p["sku"], qty=int(it["qty"])))
    if not items: return jsonify(error="Đơn cần ít nhất 1 sản phẩm"), 400
    st = "nhap" if d.get("draft") else "moi"
    oid = create_order(d.get("customer", ""), d.get("phone", ""), d.get("address", ""), "manual", items, st,
                       by=who(), note=d.get("note", ""), reasons=[])
    return jsonify(ok=True, id=oid)

def reserve(oid):
    """Giữ hàng khi duyệt đơn. Không trừ kho."""
    o = one("SELECT reserved_flag FROM orders WHERE id=?", (oid,))
    if o["reserved_flag"]: return
    for i in rows("SELECT sku,qty FROM items WHERE order_id=? AND sku IS NOT NULL", (oid,)):
        run("UPDATE products SET reserved=reserved+? WHERE sku=?", (i["qty"], i["sku"]))
    run("UPDATE orders SET reserved_flag=1 WHERE id=?", (oid,))

def unreserve(oid):
    o = one("SELECT reserved_flag FROM orders WHERE id=?", (oid,))
    if not o["reserved_flag"]: return
    for i in rows("SELECT sku,qty FROM items WHERE order_id=? AND sku IS NOT NULL", (oid,)):
        run("UPDATE products SET reserved=MAX(0,reserved-?) WHERE sku=?", (i["qty"], i["sku"]))
    run("UPDATE orders SET reserved_flag=0 WHERE id=?", (oid,))


# ---------------------------------------------------------------- NHẬP / XUẤT KHO THEO LÔ (FIFO / FEFO)
def lot_sort_key():
    if get_setting("fifo_mode", "fifo") == "fefo":     # hết hạn trước xuất trước
        return lambda l: (l["expiry"] is None, l["expiry"] or "", l["received_at"], l["id"])
    return lambda l: (l["received_at"], l["id"])       # nhập trước xuất trước

def fifo_plan(sku, qty, rem=None):
    """Chia số lượng cần xuất vào các lô theo thứ tự ưu tiên. Bỏ qua lô đã hết hạn.
    Trả về (danh sách lô, phần không có lô). rem: dict lot_id->còn lại (để chia liên tiếp nhiều dòng cùng SKU)."""
    today = now()[:10]
    lots = [l for l in rows("SELECT * FROM lots WHERE sku=? AND remaining>0", (sku,)) if not (l["expiry"] and l["expiry"] < today)]
    lots.sort(key=lot_sort_key())
    out, need = [], qty
    for l in lots:
        if rem is not None: rem.setdefault(l["id"], l["remaining"])
        r = rem[l["id"]] if rem is not None else l["remaining"]
        if need <= 0: break
        t = min(r, need)
        if t > 0:
            out.append(dict(lot_id=l["id"], lot_code=l["lot_code"], expiry=l["expiry"], take=t)); need -= t
            if rem is not None: rem[l["id"]] = r - t
    return out, need

def commit_out(sku, qty, order_id, by, note):
    """Trừ kho thật: trừ từng lô theo FIFO/FEFO, trừ tổng tồn, ghi lịch sử."""
    plan, rest = fifo_plan(sku, qty)
    for p in plan:
        run("UPDATE lots SET remaining=remaining-? WHERE id=?", (p["take"], p["lot_id"]))
        run("INSERT INTO stock_moves(ts,type,sku,lot_id,lot_code,qty,order_id,by,note) VALUES(?,?,?,?,?,?,?,?,?)",
            (now(), "out", sku, p["lot_id"], p["lot_code"], p["take"], order_id, by, note))
    if rest > 0:
        run("INSERT INTO stock_moves(ts,type,sku,lot_id,lot_code,qty,order_id,by,note) VALUES(?,?,?,?,?,?,?,?,?)",
            (now(), "out", sku, None, "(không theo lô)", rest, order_id, by, note))
    run("UPDATE products SET stock=MAX(0,stock-?) WHERE sku=?", (qty, sku))
    return plan, rest

@app.post("/api/stock/in")
@login_required()
def stock_in():
    d = request.json or {}
    sku = (d.get("sku") or "").strip().upper()
    p = one("SELECT sku FROM products WHERE sku=?", (sku,))
    if not p: return jsonify(error="SKU không tồn tại, hãy thêm sản phẩm trước"), 400
    try: qty = int(d.get("qty"))
    except Exception: qty = 0
    if qty <= 0: return jsonify(error="Số lượng nhập phải lớn hơn 0"), 400
    exp = (d.get("expiry") or "").strip() or None
    rec = (d.get("received_at") or "").strip() or now()[:10]
    for v in (exp, rec):
        if v:
            try: datetime.strptime(v[:10], "%Y-%m-%d")
            except Exception: return jsonify(error="Ngày không hợp lệ (định dạng YYYY-MM-DD)"), 400
    code = (d.get("lot_code") or "").strip().upper()
    if not code:
        n = one("SELECT COUNT(*) n FROM lots WHERE sku=?", (sku,))["n"] + 1
        code = f"L{now()[2:10].replace('-', '')}-{n:02d}"
    if one("SELECT 1 x FROM lots WHERE sku=? AND lot_code=?", (sku, code)):
        return jsonify(error=f"Mã lô {code} của {sku} đã tồn tại"), 409
    ts = (rec[:10] + " " + now()[11:]) if len(rec) <= 10 else rec
    lid = run("INSERT INTO lots(sku,lot_code,qty,remaining,received_at,expiry,note,created_by) VALUES(?,?,?,?,?,?,?,?)",
              (sku, code, qty, qty, ts, exp, d.get("note", ""), who()))
    run("UPDATE products SET stock=stock+? WHERE sku=?", (qty, sku))
    run("INSERT INTO stock_moves(ts,type,sku,lot_id,lot_code,qty,by,note) VALUES(?,?,?,?,?,?,?,?)",
        (now(), "in", sku, lid, code, qty, who(), d.get("note", "")))
    return jsonify(ok=True, lot=code)

@app.get("/api/stock/preview")
@login_required()
def stock_preview():
    sku = (request.args.get("sku") or "").strip().upper()
    try: qty = int(request.args.get("qty") or 0)
    except Exception: qty = 0
    p = one("SELECT sku,name,stock,reserved FROM products WHERE sku=?", (sku,))
    if not p: return jsonify(error="SKU không tồn tại"), 404
    plan, rest = fifo_plan(sku, qty)
    return jsonify(product=p, available=p["stock"] - p["reserved"], plan=plan, no_lot=rest, mode=get_setting("fifo_mode", "fifo"))

@app.post("/api/stock/out")
@login_required()
def stock_out():
    """Xuất kho thủ công (không theo đơn): hao hụt, hàng hỏng, xuất nội bộ..."""
    d = request.json or {}
    sku = (d.get("sku") or "").strip().upper()
    p = one("SELECT * FROM products WHERE sku=?", (sku,))
    if not p: return jsonify(error="SKU không tồn tại"), 400
    try: qty = int(d.get("qty"))
    except Exception: qty = 0
    if qty <= 0: return jsonify(error="Số lượng xuất phải lớn hơn 0"), 400
    if not (d.get("note") or "").strip(): return jsonify(error="Hãy nhập lý do xuất kho"), 400
    if d.get("lot_id"):      # xuất hủy / xuất chỉ định đúng một lô (VD lô đã hết hạn)
        l = one("SELECT * FROM lots WHERE id=? AND sku=?", (int(d["lot_id"]), sku))
        if not l or qty > l["remaining"]: return jsonify(error="Lô không tồn tại hoặc số lượng vượt phần còn lại của lô"), 400
        run("UPDATE lots SET remaining=remaining-? WHERE id=?", (qty, l["id"]))
        run("UPDATE products SET stock=MAX(0,stock-?) WHERE sku=?", (qty, sku))
        run("INSERT INTO stock_moves(ts,type,sku,lot_id,lot_code,qty,by,note) VALUES(?,?,?,?,?,?,?,?)",
            (now(), "out", sku, l["id"], l["lot_code"], qty, who(), d["note"].strip()))
        return jsonify(ok=True, plan=[dict(lot_code=l["lot_code"], take=qty)], no_lot=0)
    if qty > p["stock"] - p["reserved"]: return jsonify(error=f"Tồn khả dụng chỉ còn {p['stock'] - p['reserved']} (phần còn lại đang giữ cho đơn hàng)"), 409
    plan, rest = commit_out(sku, qty, None, who(), d["note"].strip())
    return jsonify(ok=True, plan=plan, no_lot=rest)

@app.get("/api/lots")
@login_required()
def lots_list():
    today = now()[:10]; warn = int(get_setting("expiry_warn_days", "30") or 30)
    ls = rows("SELECT l.*, p.name FROM lots l JOIN products p ON p.sku=l.sku ORDER BY l.sku, l.received_at, l.id")
    key = lot_sort_key(); by = {}
    for l in ls:
        if l["remaining"] > 0: by.setdefault(l["sku"], []).append(l)
        l["days_left"] = (datetime.strptime(l["expiry"], "%Y-%m-%d") - datetime.strptime(today, "%Y-%m-%d")).days if l["expiry"] else None
        l["state"] = "het" if l["remaining"] <= 0 else "hethan" if (l["days_left"] is not None and l["days_left"] < 0) else \
                     "sap" if (l["days_left"] is not None and l["days_left"] <= warn) else "ok"
        l["rank"] = None
    for sku, g in by.items():
        for r, l in enumerate(sorted([x for x in g if x["state"] != "hethan"], key=key), 1): l["rank"] = r
    prods = rows("SELECT sku,name,stock,reserved FROM products")
    for p in prods:
        p["tracked"] = sum(l["remaining"] for l in ls if l["sku"] == p["sku"])
        p["untracked"] = max(0, p["stock"] - p["tracked"])
    return jsonify(lots=ls, mode=get_setting("fifo_mode", "fifo"), warn_days=warn,
                   low=[p for p in prods if p["stock"] - p["reserved"] <= 0], untracked=[p for p in prods if p["untracked"] > 0])

@app.get("/api/stock/moves")
@login_required()
def stock_moves():
    return jsonify(rows("SELECT m.*, p.name FROM stock_moves m LEFT JOIN products p ON p.sku=m.sku ORDER BY m.id DESC LIMIT 300"))

def do_export(oid, by):
    """Trừ kho đúng 1 lần, theo số lượng thực tế đã lấy."""
    o = one("SELECT exported_flag FROM orders WHERE id=?", (oid,))
    if o["exported_flag"]: return False
    unreserve(oid)
    for i in rows("SELECT id,sku,picked FROM items WHERE order_id=? AND sku IS NOT NULL", (oid,)):
        if i["picked"] > 0: commit_out(i["sku"], i["picked"], oid, by, "Xuất theo đơn " + (one("SELECT code FROM orders WHERE id=?", (oid,))["code"] or ""))
        run("UPDATE items SET exported=? WHERE id=?", (i["picked"], i["id"]))
    run("UPDATE orders SET exported_flag=1, exported_at=?, status='da_xuat' WHERE id=?", (now(), oid))
    log(oid, by, "xuat_kho", "Trừ kho theo số lượng thực tế đã lấy")
    return True

@app.post("/api/orders/<int:oid>/action")
@login_required()
def order_action(oid):
    d = request.json or {}; a = d.get("action"); me = who(); mgr = session["role"] == "manager"
    o = one("SELECT * FROM orders WHERE id=?", (oid,))
    if not o: return jsonify(error="Không thấy đơn"), 404
    st = o["status"]
    def bad(msg, code=400): return jsonify(error=msg), code
    if a == "claim":
        if st in ("da_xuat", "huy"): return bad("Đơn đã đóng")
        c = conn()
        cur = c.execute("UPDATE orders SET assignee=?, claimed_at=?, status=CASE WHEN status='moi' THEN 'da_nhan' ELSE status END WHERE id=? AND (assignee IS NULL OR assignee='')", (me, now(), oid))
        c.commit(); c.close()
        if cur.rowcount == 0: return bad(f"Đơn đã có người tiếp nhận: {o['assignee']}", 409)
        log(oid, me, "nhan_don", me)
        n = one("SELECT COUNT(*) n FROM orders WHERE assignee=? AND status NOT IN ('da_xuat','huy')", (me,))["n"]
        return jsonify(ok=True, warning=f"Bạn đang phụ trách {n} đơn - cân nhắc nhờ đồng nghiệp" if n >= 8 else None)
    if a in ("assign", "release") and not mgr: return bad("Chỉ quản lý được phân công/thu hồi", 403)
    if a == "assign":
        run("UPDATE orders SET assignee=?, claimed_at=? WHERE id=?", (d.get("to"), now(), oid)); log(oid, me, "phan_cong", d.get("to")); return jsonify(ok=True)
    if a == "release":
        run("UPDATE orders SET assignee=NULL, claimed_at=NULL WHERE id=?", (oid,)); log(oid, me, "thu_hoi", o["assignee"]); return jsonify(ok=True)
    if a == "transfer":
        if o["assignee"] != me and not mgr: return bad("Chỉ người phụ trách mới chuyển được", 403)
        run("UPDATE orders SET assignee=? WHERE id=?", (d.get("to"), oid)); log(oid, me, "chuyen_don", f"{o['assignee']} -> {d.get('to')}"); return jsonify(ok=True)
    if a == "confirm":           # xác nhận đơn nháp / đơn đã sửa -> đơn chính thức
        its = rows("SELECT * FROM items WHERE order_id=?", (oid,))
        if not its or any(not i["sku"] or i["qty"] <= 0 for i in its): return bad("Còn dòng chưa có SKU hoặc số lượng")
        manual = 1 if st == "can_xu_ly" else o["manual_done"]
        run("UPDATE orders SET status=?, confirmed_at=?, manual_done=?, manual_by=?, manual_at=? WHERE id=?",
            ("da_nhan" if o["assignee"] else "moi", now(), manual, me if manual else None, now() if manual else None, oid))
        log(oid, me, "xac_nhan", "ĐÃ XỬ LÝ THỦ CÔNG" if manual else "Xác nhận đơn"); return jsonify(ok=True)
    if a == "approve":           # duyệt -> giữ hàng
        if st not in ("moi", "da_nhan"): return bad("Chỉ duyệt được đơn Mới/Đã tiếp nhận")
        short = [f"{i['sku']}: cần {i['qty']}, còn khả dụng {i['stock'] - i['reserved']}" for i in rows(
            "SELECT i.sku,i.qty,p.stock,p.reserved FROM items i JOIN products p ON p.sku=i.sku WHERE i.order_id=?", (oid,))
            if i["stock"] - i["reserved"] < i["qty"]]
        if short and not d.get("force"): return jsonify(error="Tồn kho khả dụng không đủ", detail=short, need_force=True), 409
        reserve(oid); run("UPDATE orders SET status='da_duyet' WHERE id=?", (oid,)); log(oid, me, "duyet", "Giữ hàng" + (" (ép duyệt thiếu tồn)" if short else ""))
        return jsonify(ok=True)
    if a == "start_pick":
        if st not in ("da_duyet", "dang_lay"): return bad("Đơn chưa được duyệt")
        run("UPDATE orders SET status='dang_lay' WHERE id=?", (oid,)); log(oid, me, "bat_dau_lay"); return jsonify(ok=True)
    if a == "finish_pick":
        its = rows("SELECT * FROM items WHERE order_id=?", (oid,))
        if any(i["pick_state"] == "" for i in its): return bad("Còn sản phẩm chưa xác nhận số lượng thực tế")
        full = all(i["picked"] >= i["qty"] for i in its)
        run("UPDATE orders SET status=? WHERE id=?", ("cho_xuat" if full else "thieu_hang", oid))
        log(oid, me, "xong_lay", "Đủ hàng" if full else "LẤY THIẾU"); return jsonify(ok=True, status="cho_xuat" if full else "thieu_hang")
    if a == "confirm_export":
        if st != "cho_xuat": return bad("Chỉ xuất kho đơn ở trạng thái Chờ xuất kho")
        do_export(oid, me); return jsonify(ok=True)
    if a == "short_decision":
        if not mgr: return bad("Chỉ quản lý quyết định đơn thiếu hàng", 403)
        dec = d.get("decision")
        if st != "thieu_hang": return bad("Đơn không ở trạng thái thiếu hàng")
        if dec == "partial": do_export(oid, me); log(oid, me, "giao_mot_phan", "Giao phần đã lấy")
        elif dec == "wait":
            run("UPDATE orders SET status='dang_lay' WHERE id=?", (oid,)); log(oid, me, "cho_bo_sung", "Chờ bổ sung hàng")
            run("UPDATE items SET pick_state='' WHERE order_id=? AND picked<qty", (oid,))
        elif dec == "cancel_short":
            run("UPDATE items SET qty=picked WHERE order_id=? AND picked<qty", (oid,)); unreserve(oid)
            for i in rows("SELECT sku,qty FROM items WHERE order_id=? AND sku IS NOT NULL", (oid,)):
                run("UPDATE products SET reserved=reserved+? WHERE sku=?", (i["qty"], i["sku"]))
            run("UPDATE orders SET reserved_flag=1, status='cho_xuat' WHERE id=?", (oid,)); log(oid, me, "huy_phan_thieu", "Hủy phần thiếu")
        else: return bad("Quyết định không hợp lệ")
        return jsonify(ok=True)
    if a == "cancel":
        if st == "da_xuat": return bad("Đơn đã xuất kho")
        unreserve(oid); run("UPDATE orders SET status='huy' WHERE id=?", (oid,)); log(oid, me, "huy", d.get("reason", "")); return jsonify(ok=True)
    return bad("Thao tác không hợp lệ")

@app.post("/api/orders/<int:oid>/items")
@login_required()
def order_items_edit(oid):
    """Nhân viên chỉnh dòng hàng của đơn nháp / cần xử lý."""
    o = one("SELECT status FROM orders WHERE id=?", (oid,))
    if not o or o["status"] not in ("nhap", "can_xu_ly", "moi", "da_nhan"): return jsonify(error="Không sửa được ở trạng thái này"), 400
    its = (request.json or {}).get("items", [])
    for it in its:
        if it.get("sku") and not one("SELECT 1 x FROM products WHERE sku=?", (it["sku"].upper(),)): return jsonify(error=f"SKU không tồn tại: {it['sku']}"), 400
    run("DELETE FROM items WHERE order_id=?", (oid,))
    for it in its:
        run("INSERT INTO items(order_id,sku,raw_name,qty) VALUES(?,?,?,?)", (oid, (it.get("sku") or "").upper() or None, it.get("raw", ""), int(it.get("qty") or 0)))
    log(oid, who(), "sua_don", json.dumps(its, ensure_ascii=False)); return jsonify(ok=True)

@app.post("/api/items/<int:iid>/pick")
@login_required()
def item_pick(iid):
    d = request.json or {}
    it = one("SELECT i.*, o.status ost FROM items i JOIN orders o ON o.id=i.order_id WHERE i.id=?", (iid,))
    if not it: return jsonify(error="Không thấy dòng hàng"), 404
    if it["ost"] not in ("dang_lay", "da_duyet", "thieu_hang"): return jsonify(error="Đơn không ở bước lấy hàng"), 400
    try: n = int(d.get("picked"))
    except Exception: return jsonify(error="Số lượng thực tế không hợp lệ"), 400
    if n < 0: return jsonify(error="Số lượng không âm"), 400
    if n > it["qty"] and session["role"] != "manager":
        return jsonify(error=f"Lấy vượt số lượng đặt ({it['qty']}). Cần quản lý phê duyệt"), 403
    state, reason = ("du" if n == it["qty"] else "vuot" if n > it["qty"] else "thieu"), d.get("reason", "")
    if state == "thieu" and not reason: return jsonify(error="Lấy thiếu: hãy chọn/nhập lý do (hết hàng, sai vị trí, hàng hỏng...)"), 400
    run("UPDATE items SET picked=?, pick_state=?, pick_reason=? WHERE id=?", (n, state, reason, iid))
    if it["ost"] == "da_duyet": run("UPDATE orders SET status='dang_lay' WHERE id=?", (it["order_id"],))
    log(it["order_id"], who(), "lay_hang", f"{it['sku']}: đặt {it['qty']}, thực lấy {n} {reason}")
    return jsonify(ok=True, state=state, missing=max(0, it["qty"] - n))

# ---------------------------------------------------------------- TỐI ƯU LỘ TRÌNH PICKER
def geometry():
    ps = rows("SELECT MAX(hang) h, MAX(vitri) v FROM products")[0]
    aisle, pos = float(get_setting("aisle_m", "2.5") or 2.5), float(get_setting("pos_m", "1.2") or 1.2)
    return int(ps["h"] or 1), int(ps["v"] or 1), aisle, pos

def solve_route(stops, R, P, aisle, pos):
    """stops: danh sách điểm kệ {hang,vitri}. Cửa vào ở lối ngang đầu (y=0), cửa ra ở lối ngang cuối (y=(P+1)*pos).
    Quãng đường giữa 2 hàng khác nhau = đi dọc lối ra đầu/cuối hàng rồi băng ngang, chọn đầu gần hơn."""
    top, bot = 0.0, (P + 1) * pos
    def xy(s): return ((s["hang"] - 1) * aisle, s["vitri"] * pos)
    def d(a, b):
        if a == "IN" and b == "OUT": return (R - 1) * aisle + bot
        if a == "IN": x, y = xy(b); return x + y
        if b == "OUT": x, y = xy(a); return abs(x - (R - 1) * aisle) + (bot - y)
        (xa, ya), (xb, yb) = xy(a), xy(b)
        if xa == xb: return abs(ya - yb)
        return abs(xa - xb) + min(ya + yb, (bot - ya) + (bot - yb))
    def total(seq):
        pts = ["IN"] + list(seq) + ["OUT"]; return sum(d(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
    naive = total(stops)
    n = len(stops)
    if n <= 8:
        best = min(itertools.permutations(stops), key=total) if n else []
    else:
        left, cur, best = list(stops), "IN", []
        while left:
            nx = min(left, key=lambda s: d(cur, s)); best.append(nx); left.remove(nx); cur = nx
        improved = True
        while improved:       # 2-opt
            improved = False
            for i in range(n - 1):
                for j in range(i + 1, n):
                    cand = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                    if total(cand) + 1e-9 < total(best): best, improved = cand, True
    best = list(best)
    # dựng đường đi để vẽ
    path, cur = [(0.0, top)], "IN"
    seq = best + ["OUT"]
    for nx in seq:
        if nx == "OUT": tx, ty = (R - 1) * aisle, bot
        else: tx, ty = xy(nx)
        if cur == "IN": path += [(tx, top), (tx, ty)]
        else:
            cx, cy = (cur if isinstance(cur, tuple) else xy(cur))
            if nx == "OUT": path += [(tx, cy), (tx, ty)] if cx != tx else [(tx, ty)]
            elif cx == tx: path.append((tx, ty))
            else:
                yy = top if (cy + ty) <= (bot - cy) + (bot - ty) else bot
                path += [(cx, yy), (tx, yy), (tx, ty)]
        cur = (tx, ty) if nx == "OUT" else nx
    return best, total(best), naive, path

@app.post("/api/route")
@login_required()
def api_route():
    ids = [int(x) for x in (request.json or {}).get("order_ids", [])]
    if not ids: return jsonify(error="Hãy chọn ít nhất 1 đơn"), 400
    R, P, aisle, pos = geometry()
    q = ",".join("?" * len(ids))
    lines = rows(f"""SELECT i.id item_id, i.order_id, o.code, o.customer, i.sku, i.qty, i.picked, i.pick_state, i.pick_reason, o.status ost,
                     p.name, p.hang, p.tang, p.vitri, p.unit FROM items i JOIN orders o ON o.id=i.order_id
                     LEFT JOIN products p ON p.sku=i.sku WHERE i.order_id IN ({q})""", ids)
    rem = {}
    for l in sorted(lines, key=lambda x: x["item_id"]):
        l["lots"] = fifo_plan(l["sku"], l["qty"], rem)[0] if l["sku"] else []
    warn = [f"Đơn {l['code']}: dòng \"{l['sku'] or '?'}\" chưa có vị trí kệ" for l in lines if not l["hang"]]
    lines = [l for l in lines if l["hang"]]
    stops = {}
    for l in lines: stops.setdefault((l["hang"], l["vitri"]), []).append(l)
    pts = [dict(hang=h, vitri=v) for (h, v) in stops]
    order, dist, naive, path = solve_route(pts, R, P, aisle, pos)
    out = []
    for k, s in enumerate(order, 1):
        ls = sorted(stops[(s["hang"], s["vitri"])], key=lambda x: x["tang"])
        out.append(dict(step=k, hang=s["hang"], vitri=s["vitri"], x=(s["hang"] - 1) * aisle, y=s["vitri"] * pos, lines=ls))
    est = dist / 1.3 + sum(6 + 3 * (max(l["tang"] for l in st["lines"]) - 1) for st in out)   # đi bộ 1.3 m/s + 6s/điểm + 3s mỗi tầng cao hơn
    return jsonify(stops=out, est_min=round(est / 60, 1), distance_m=round(dist, 1), naive_m=round(naive, 1),
                   saved_pct=round((1 - dist / naive) * 100, 1) if naive > 0 and dist < naive else 0,
                   path=path, R=R, P=P, aisle=aisle, pos=pos, warnings=warn)

# ---------------------------------------------------------------- APPSHEET
def as_cfg():
    return dict(app=get_setting("as_app_id"), key=get_setting("as_key"), table=get_setting("as_orders_table", "Orders"),
                c_code=get_setting("as_col_code", "MaDon"), c_cus=get_setting("as_col_customer", "KhachHang"),
                c_phone=get_setting("as_col_phone", "SDT"), c_addr=get_setting("as_col_address", "DiaChi"),
                c_sku=get_setting("as_col_sku", "SKU"), c_qty=get_setting("as_col_qty", "SoLuong"))

def as_call(table, body=None):
    c = as_cfg()
    if not c["app"] or not c["key"]: raise RuntimeError("Chưa nhập App ID và Access Key của AppSheet")
    r = requests.post(f"https://api.appsheet.com/api/v2/apps/{c['app']}/tables/{table}/Action",
                      headers={"ApplicationAccessKey": c["key"], "Content-Type": "application/json"},
                      json=body or {"Action": "Find", "Properties": {"Locale": "vi-VN"}, "Rows": []}, timeout=30)
    if r.status_code != 200: raise RuntimeError(f"AppSheet HTTP {r.status_code}: {r.text[:200]}")
    try: data = r.json()
    except Exception: return []
    return data if isinstance(data, list) else data.get("Rows", [])

@app.post("/api/appsheet/test")
@login_required(manager=True)
def as_test():
    try: rs = as_call(as_cfg()["table"]); return jsonify(ok=True, rows=len(rs))
    except Exception as e: return jsonify(ok=False, error=str(e)), 400

@app.post("/api/appsheet/sync")
@login_required()
def as_sync():
    c = as_cfg()
    try: rs = as_call(c["table"])
    except Exception as e:
        sync_log("appsheet", "sync", "fail", str(e)); return jsonify(ok=False, error=str(e)), 400
    groups, new = {}, dict(new=0, updated=0, dup=0, fail=0)
    for r in rs:
        code = str(r.get(c["c_code"]) or "").strip()
        if not code: new["fail"] += 1; sync_log("appsheet", "?", "fail", "Dòng không có mã đơn"); continue
        groups.setdefault(code, []).append(r)
    for code, rr in groups.items():
        ex = one("SELECT id,status FROM orders WHERE ext_code=?", (code,))
        if ex:
            new["dup"] += 1; sync_log("appsheet", code, "dup", "Đã có đơn này, bỏ qua (không cộng trùng)"); continue
        items, unk = [], []
        for r in rr:
            sku = str(r.get(c["c_sku"]) or "").strip().upper()
            try: q = int(float(r.get(c["c_qty"]) or 0))
            except Exception: q = 0
            if sku and one("SELECT 1 x FROM products WHERE sku=?", (sku,)) and q > 0: items.append(dict(sku=sku, qty=q))
            else: unk.append(f"SKU \"{sku}\" / SL {r.get(c['c_qty'])} không hợp lệ"); items.append(dict(sku=None, raw=sku, qty=q))
        r0 = rr[0]
        st = "moi" if not unk else "can_xu_ly"
        oid = create_order(str(r0.get(c["c_cus"]) or ""), str(r0.get(c["c_phone"]) or ""), str(r0.get(c["c_addr"]) or ""),
                           "appsheet", items, st, by="AppSheet", ext_code=code, reasons=unk)
        new["new"] += 1; sync_log("appsheet", code, "new", f"Đơn {oid}")
    sync_log("appsheet", "batch", "ok", json.dumps(new))
    return jsonify(ok=True, **new, total_rows=len(rs))

@app.get("/api/appsheet/logs")
@login_required()
def as_logs(): return jsonify(rows("SELECT * FROM sync_logs WHERE kind='appsheet' ORDER BY id DESC LIMIT 100"))

# ---------------------------------------------------------------- KPI (Zalo và AppSheet tách riêng, không cộng trùng)
def day_range(a, b):
    d0, d1 = datetime.strptime(a, "%Y-%m-%d"), datetime.strptime(b, "%Y-%m-%d")
    return [(d0 + timedelta(days=i)).strftime("%Y-%m-%d") for i in range((d1 - d0).days + 1)]

@app.get("/api/kpi")
@login_required()
def kpi():
    t = now()[:10]
    b = request.args.get("to") or t
    a = request.args.get("from") or (datetime.strptime(b, "%Y-%m-%d") - timedelta(days=6)).strftime("%Y-%m-%d")
    A, B = a + " 00:00:00", b + " 23:59:59"
    days = day_range(a, b)
    def cnt(sql, *x): return one(sql, x)["n"]
    def series(sql, *x):
        m = {r["d"]: r["n"] for r in rows(sql, x)}; return [m.get(d, 0) for d in days]
    # tổng quan
    st = {r["status"]: r["n"] for r in rows("SELECT status, COUNT(*) n FROM orders WHERE created_at BETWEEN ? AND ? GROUP BY status", (A, B))}
    src = {r["source"]: r["n"] for r in rows("SELECT source, COUNT(*) n FROM orders WHERE created_at BETWEEN ? AND ? GROUP BY source", (A, B))}
    done = rows("SELECT created_at, exported_at FROM orders WHERE exported_at IS NOT NULL AND created_at BETWEEN ? AND ?", (A, B))
    def mins(rs, f, g):
        v = [(datetime.strptime(r[g], "%Y-%m-%d %H:%M:%S") - datetime.strptime(r[f], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60 for r in rs if r[g] and r[f]]
        return round(sum(v) / len(v), 1) if v else 0
    total = sum(st.values())
    general = dict(total=total, status=st, source=src, handle_avg_min=mins(done, "created_at", "exported_at"),
                   completion=round(st.get("da_xuat", 0) / total * 100, 1) if total else 0,
                   stock_issue=cnt("SELECT COUNT(*) n FROM products WHERE stock-reserved<=0"),
                   trend_orders=series("SELECT substr(created_at,1,10) d, COUNT(*) n FROM orders WHERE created_at BETWEEN ? AND ? GROUP BY d", A, B),
                   trend_done=series("SELECT substr(exported_at,1,10) d, COUNT(*) n FROM orders WHERE exported_at BETWEEN ? AND ? GROUP BY d", A, B))
    # Zalo
    zo = "FROM orders WHERE source='zalo' AND created_at BETWEEN ? AND ?"
    ok, flag = cnt(f"SELECT COUNT(*) n {zo} AND ai_status='ok'", A, B), cnt(f"SELECT COUNT(*) n {zo} AND ai_status='can_xu_ly'", A, B)
    manual = rows(f"SELECT created_at, manual_at {zo} AND manual_done=1", (A, B))
    zalo = dict(msg_in=cnt("SELECT COUNT(*) n FROM messages WHERE direction='in' AND ts BETWEEN ? AND ?", A, B),
                msg_out=cnt("SELECT COUNT(*) n FROM messages WHERE direction='out' AND ts BETWEEN ? AND ?", A, B),
                chats=cnt("SELECT COUNT(DISTINCT chat_id) n FROM messages WHERE ts BETWEEN ? AND ?", A, B),
                orders=ok + flag, ai_ok=ok, need_staff=flag, manual_done=len(manual),
                waiting=cnt(f"SELECT COUNT(*) n {zo} AND status='nhap'", A, B),
                created=cnt(f"SELECT COUNT(*) n {zo} AND confirmed_at IS NOT NULL", A, B),
                failed=cnt("SELECT COUNT(*) n FROM messages WHERE status='failed' AND ts BETWEEN ? AND ?", A, B),
                ai_rate=round(ok / (ok + flag) * 100, 1) if ok + flag else 0, handle_avg_min=mins(manual, "created_at", "manual_at"),
                s_in=series("SELECT substr(ts,1,10) d, COUNT(*) n FROM messages WHERE direction='in' AND ts BETWEEN ? AND ? GROUP BY d", A, B),
                s_out=series("SELECT substr(ts,1,10) d, COUNT(*) n FROM messages WHERE direction='out' AND ts BETWEEN ? AND ? GROUP BY d", A, B),
                s_orders=series(f"SELECT substr(created_at,1,10) d, COUNT(*) n {zo} GROUP BY d", A, B),
                s_flag=series(f"SELECT substr(created_at,1,10) d, COUNT(*) n {zo} AND ai_status='can_xu_ly' GROUP BY d", A, B))
    # AppSheet
    sl = "FROM sync_logs WHERE kind='appsheet' AND ts BETWEEN ? AND ?"
    n_new, n_dup, n_fail = (cnt(f"SELECT COUNT(*) n {sl} AND result=?", A, B, r) for r in ("new", "dup", "fail"))
    syncs_ok = cnt(f"SELECT COUNT(*) n {sl} AND ref='batch' AND result='ok'", A, B)
    syncs_fail = cnt(f"SELECT COUNT(*) n {sl} AND ref='sync' AND result='fail'", A, B)
    last = one("SELECT ts FROM sync_logs WHERE kind='appsheet' AND ref='batch' AND result='ok' ORDER BY id DESC LIMIT 1")
    ao = "FROM orders WHERE source='appsheet' AND created_at BETWEEN ? AND ?"
    appsheet = dict(records=n_new + n_dup + n_fail, orders=cnt(f"SELECT COUNT(*) n {ao}", A, B),
                    products=cnt("SELECT COUNT(*) n FROM products"), new=n_new, dup=n_dup, failed_records=n_fail,
                    syncs_ok=syncs_ok, syncs_fail=syncs_fail,
                    success_rate=round(syncs_ok / (syncs_ok + syncs_fail) * 100, 1) if syncs_ok + syncs_fail else 0,
                    last_sync=(last or {}).get("ts"),
                    s_records=series("SELECT substr(ts,1,10) d, COUNT(*) n FROM sync_logs WHERE kind='appsheet' AND result IN ('new','dup','fail') AND ts BETWEEN ? AND ? GROUP BY d", A, B),
                    s_orders=series(f"SELECT substr(created_at,1,10) d, COUNT(*) n {ao} GROUP BY d", A, B))
    # nhân viên
    staff = []
    for r in rows("SELECT DISTINCT assignee FROM orders WHERE assignee IS NOT NULL AND assignee<>''"):
        nme = r["assignee"]
        if session["role"] == "staff" and nme != who(): continue
        ords = rows("SELECT * FROM orders WHERE assignee=?", (nme,))
        today_n = sum(1 for o in ords if (o["claimed_at"] or "")[:10] == t)
        its = rows("SELECT i.* FROM items i JOIN orders o ON o.id=i.order_id WHERE o.assignee=?", (nme,))
        need = sum(i["qty"] for i in its if i["pick_state"] != "")
        got = sum(min(i["picked"], i["qty"]) for i in its if i["pick_state"] != "")
        staff.append(dict(name=nme, active=sum(1 for o in ords if o["status"] not in ("da_xuat", "huy")),
                          today=today_n, done=sum(1 for o in ords if o["status"] == "da_xuat"),
                          need_manual=sum(1 for o in ords if o["status"] == "can_xu_ly"),
                          picking=sum(1 for o in ords if o["status"] == "dang_lay"),
                          items_need=need, items_got=got, items_short=sum(1 for i in its if i["pick_state"] == "thieu"),
                          accuracy=round(got / need * 100, 1) if need else 0,
                          avg_min=mins([o for o in ords if o["exported_at"] and o["claimed_at"]], "claimed_at", "exported_at")))
    return jsonify(range=[a, b], days=days, general=general, zalo=zalo, appsheet=appsheet, staff=staff)

init_db()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
