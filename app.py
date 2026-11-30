import os, re, sqlite3, secrets, unicodedata
from datetime import datetime
from functools import wraps
from flask import Flask, g, session, request, redirect, url_for, flash, render_template, abort
from jinja2 import DictLoader
from markupsafe import Markup, escape
from werkzeug.security import generate_password_hash, check_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("DB_PATH", os.path.join(BASE, "warehouse.db"))
MIN_BATCH = int(os.environ.get("MIN_BATCH", "3"))
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)  # đặt SECRET_KEY thật khi chạy production
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

ROLES = {"admin": "Quản trị viên", "order": "Xử lý đơn", "warehouse": "Quản lý kho", "picker": "Picker"}
STATUS = {"draft": "Nháp", "confirmed": "Đã xác nhận", "picking": "Đang lấy hàng", "packing": "Chờ đóng gói", "cancelled": "Đã hủy"}

# Dữ liệu kho ban đầu: (sku, tên, nhóm, hàng, tầng, vị trí, tồn). Chỉ chèn nếu SKU chưa có.
SEED = [
 ("HK001","Gạo ST25 túi 5 kg","Gạo, ngũ cốc",1,1,1,12),("HK002","Gạo thơm Jasmine túi 5 kg","Gạo, ngũ cốc",1,1,2,15),
 ("HK003","Nếp cái hoa vàng túi 2 kg","Gạo, ngũ cốc",1,1,3,8),("HK006","Đậu đen 500 g","Đậu, hạt khô",1,2,1,8),
 ("HK007","Đậu phộng rang 200 g","Đậu, hạt khô",1,2,2,12),("HK008","Mè trắng 200 g","Đậu, hạt khô",1,2,3,8),
 ("HK011","Miến dong 200 g","Mì, bún, miến",2,1,1,12),("HK012","Bún khô 500 g","Mì, bún, miến",2,1,2,10),
 ("HK013","Phở khô 400 g","Mì, bún, miến",2,1,3,10),("HK016","Mì ăn liền vị gà","Mì, bún, miến",2,2,1,24),
 ("HK017","Mì ăn liền vị bò","Mì, bún, miến",2,2,2,24),("HK018","Mì Ý ăn liền","Mì, bún, miến",2,2,3,18),
 ("HK021","Cá mòi sốt cà hộp","Đồ hộp",3,1,1,12),("HK022","Cá ngừ ngâm dầu hộp","Đồ hộp",3,1,2,10),
 ("HK023","Thịt hộp","Đồ hộp",3,1,3,8),("HK026","Nấm rơm đóng hộp","Đồ hộp",3,2,1,8),
 ("HK027","Sữa đặc lon","Đồ hộp",3,2,2,12),("HK028","Nước cốt dừa lon","Đồ hộp",3,2,3,10)]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY, pw TEXT, role TEXT, name TEXT, active INT DEFAULT 1);
CREATE TABLE IF NOT EXISTS products(sku TEXT PRIMARY KEY, name TEXT, grp TEXT, aisle INT, level INT, slot INT, min_qty INT DEFAULT 5, cost REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS stock(sku TEXT PRIMARY KEY REFERENCES products(sku), qty INT NOT NULL CHECK(qty>=0), reserved INT NOT NULL DEFAULT 0 CHECK(reserved>=0));
CREATE TABLE IF NOT EXISTS tx(id INTEGER PRIMARY KEY, ts TEXT, sku TEXT, qty INT, kind TEXT, ref TEXT, user TEXT, note TEXT, UNIQUE(sku,kind,ref));
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, code TEXT UNIQUE, source TEXT, customer TEXT, status TEXT, created TEXT, handler TEXT, batch_id INT);
CREATE TABLE IF NOT EXISTS order_items(order_id INT REFERENCES orders(id), sku TEXT, qty INT CHECK(qty>0));
CREATE TABLE IF NOT EXISTS batches(id INTEGER PRIMARY KEY, code TEXT UNIQUE, created TEXT, status TEXT, picker TEXT);
CREATE TABLE IF NOT EXISTS picks(batch_id INT, sku TEXT, need INT, actual INT, PRIMARY KEY(batch_id,sku));
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, action TEXT);
"""

def init():
    c = sqlite3.connect(DB)
    c.executescript(SCHEMA)
    for s in SEED:
        c.execute("INSERT OR IGNORE INTO products(sku,name,grp,aisle,level,slot) VALUES(?,?,?,?,?,?)", s[:6])
        c.execute("INSERT OR IGNORE INTO stock(sku,qty) VALUES(?,?)", (s[0], s[6]))
    pw = os.environ.get("ADMIN_PASSWORD")
    if pw:
        c.execute("INSERT OR IGNORE INTO users VALUES(?,?,?,?,1)", ("admin", generate_password_hash(pw), "admin", "Quản trị viên"))
    c.commit(); c.close()

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB); g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def _close(e):
    d = g.pop("db", None)
    if d: d.close()

def now(): return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
def toint(v):
    try: return int(v)
    except (TypeError, ValueError): return 0
def log(action):
    with db() as c: c.execute("INSERT INTO audit(ts,user,action) VALUES(?,?,?)", (now(), session.get("u"), action))

def need(*roles):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if not session.get("u"): return redirect(url_for("login"))
            if roles and session["role"] != "admin" and session["role"] not in roles: abort(403)
            return f(*a, **k)
        return w
    return deco

@app.before_request
def csrf():
    if request.method == "POST" and (not session.get("t") or request.form.get("_t") != session["t"]):
        abort(400)

@app.context_processor
def ctx():
    session.setdefault("t", secrets.token_hex(16))
    return dict(t=session["t"], ROLES=ROLES, ST=STATUS, nonce=secrets.token_hex(8))

# ---------- Đọc đơn bằng quy tắc (không cần AI trả phí) ----------
STOP = {"cho","minh","toi","em","shop","lay","mua","dat","goi","hop","chai","lon","tui","san","pham","va","cai","thung","sp","phan","a","anh","chi","nhe","nha"}
UNIT = r"(?:goi|hop|chai|lon|tui|cai|thung|sp|san pham|phan)"
def norm(s):
    s = unicodedata.normalize("NFD", s.lower().replace("đ", "d"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9 ]", " ", s)

def prods():
    return db().execute("SELECT p.sku,p.name,s.qty-s.reserved av FROM products p JOIN stock s USING(sku) ORDER BY p.sku").fetchall()

def parse(text):
    P = [(p["sku"], p["name"], set(norm(p["name"]).split())) for p in prods()]
    names = {s: n for s, n, _ in P}
    out = []
    for seg in re.split(r"[,;\n+]|\s+và\s+|\s+va\s+", text, flags=re.I):
        if not seg.strip(): continue
        n, qty = norm(seg), None
        m = re.search(rf"\b(\d+)\s*{UNIT}\b", n) or re.search(r"\bx\s*(\d+)\b", n) or re.match(r"\s*(\d+)\b(?!\s*(?:kg|g)\b)", n)
        if m: qty = int(m.group(1)); n = n[:m.start()] + " " + n[m.end():]
        q = set(n.split()) - STOP
        sku, note, hit = "", "", re.search(r"hk\d{3}", n)
        if hit and hit.group().upper() in names: sku = hit.group().upper()
        else:
            ov = {s: len(q & t) for s, _, t in P}
            best = max(ov.values()) if ov else 0
            tops = [s for s, v in ov.items() if v == best]
            if best == 0: note = "Không tìm thấy sản phẩm"
            elif len(tops) == 1: sku = tops[0]
            else: note = "Nhiều sản phẩm giống nhau, hãy chọn: " + ", ".join(tops[:4])
        if qty is None: note = (note + "; " if note else "") + "Thiếu số lượng"
        out.append(dict(text=seg.strip(), sku=sku, qty=qty or "", note=note))
    return out

# ---------- Lộ trình lấy hàng ----------
def dist(a, b):  # a,b = (hàng, vị trí). Hàng đi dọc lối giữa các dãy; muốn sang hàng khác phải ra lối ngang phía trước.
    return abs(a[1] - b[1]) if a[0] == b[0] else a[1] + b[1] + 3 * abs(a[0] - b[0])

def route(rows):  # Nearest Neighbor: heuristic, không đảm bảo tối ưu toàn cục
    left, cur, out, total = [dict(r) for r in rows], (1, 0), [], 0
    while left:
        n = min(left, key=lambda r: dist(cur, (r["aisle"], r["slot"])))
        total += dist(cur, (n["aisle"], n["slot"])); cur = (n["aisle"], n["slot"]); out.append(n); left.remove(n)
    return out, total + dist(cur, (1, 0))

def map_html(step=None):
    step = step or {}
    loc = {(r["aisle"], r["level"], r["slot"]): r for r in db().execute("SELECT p.*,s.qty FROM products p JOIN stock s USING(sku)")}
    h = '<div class="map">'
    for a in (1, 2, 3):
        h += f"<div><h4>Hàng {a}</h4>"
        for sl in (1, 2, 3):
            h += '<div class="bay">'
            for lv in (1, 2):
                r = loc.get((a, lv, sl))
                if r:
                    badge = f"<i>{step[r['sku']]}</i>" if r["sku"] in step else ""
                    h += f'<div class="slot {"hit" if badge else ""}">{badge}<b>{escape(r["sku"])}</b><br>{escape(r["name"])}<br>Tồn: {r["qty"]}<br><span class="mute">Tầng {lv}, vị trí {sl}</span></div>'
                else: h += f'<div class="slot mute">Trống<br>Tầng {lv}, vị trí {sl}</div>'
            h += "</div>"
        h += "</div>"
    return Markup(h + "</div>")

# ---------- Đăng nhập ----------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = db().execute("SELECT * FROM users WHERE username=? AND active=1", (request.form["u"].strip(),)).fetchone()
        if u and check_password_hash(u["pw"], request.form["p"]):
            session.clear(); session.update(u=u["username"], role=u["role"], name=u["name"], t=secrets.token_hex(16))
            log("đăng nhập"); return redirect(url_for("home"))
        flash("Sai tên đăng nhập hoặc mật khẩu.")
    return render_template("login")

@app.route("/logout", methods=["POST"])
def logout():
    session.clear(); return redirect(url_for("login"))

@app.route("/")
@need()
def home():
    if session["role"] == "picker": return redirect(url_for("picking"))
    c = db()
    d = dict(sku=c.execute("SELECT COUNT(*) FROM products").fetchone()[0])
    d["qty"], d["res"] = c.execute("SELECT COALESCE(SUM(qty),0),COALESCE(SUM(reserved),0) FROM stock").fetchone()
    d["val"] = c.execute("SELECT COALESCE(SUM(s.qty*p.cost),0) FROM stock s JOIN products p USING(sku)").fetchone()[0]
    d["low"] = c.execute("SELECT COUNT(*) FROM stock s JOIN products p USING(sku) WHERE s.qty>0 AND s.qty-s.reserved<=p.min_qty").fetchone()[0]
    d["zero"] = c.execute("SELECT COUNT(*) FROM stock WHERE qty=0").fetchone()[0]
    d["orders"] = {r[0]: r[1] for r in c.execute("SELECT status,COUNT(*) FROM orders GROUP BY status")}
    return render_template("home", d=d)

# ---------- Kho ----------
@app.route("/inventory")
@need("warehouse", "order")
def inventory():
    q = request.args.get("q", "").strip()
    rows = db().execute("SELECT p.*,s.qty,s.reserved,s.qty-s.reserved av FROM products p JOIN stock s USING(sku) WHERE p.sku LIKE ? OR p.name LIKE ? OR p.grp LIKE ? ORDER BY p.sku", (f"%{q}%",) * 3).fetchall()
    return render_template("inv", rows=rows, q=q)

@app.route("/receive", methods=["GET", "POST"])
@need("warehouse")
def receive():
    if request.method == "POST":
        f = request.form; qty = toint(f.get("qty")); sku = f.get("sku", ""); ref = "PN-" + f.get("n", "")
        if qty <= 0 or not f.get("n"): flash("Số lượng phải lớn hơn 0.")
        else:
            try:
                with db() as c:
                    c.execute("INSERT INTO tx(ts,sku,qty,kind,ref,user,note) VALUES(?,?,?,?,?,?,?)", (now(), sku, qty, "in", ref, session["u"], f.get("note", "")))
                    c.execute("UPDATE stock SET qty=qty+? WHERE sku=?", (qty, sku))
                    try: cost = float(f.get("cost") or 0)
                    except ValueError: cost = 0
                    if cost > 0: c.execute("UPDATE products SET cost=? WHERE sku=?", (cost, sku))
                log(f"nhập kho {qty} x {sku}"); flash(f"Đã nhập {qty} × {sku}.")
            except sqlite3.IntegrityError: flash("Phiếu nhập này đã được ghi nhận, không nhập lại.")
        return redirect(url_for("receive"))
    hist = db().execute("SELECT * FROM tx ORDER BY id DESC LIMIT 20").fetchall()
    return render_template("recv", prods=prods(), hist=hist)

# ---------- Đơn hàng ----------
@app.route("/orders")
@need("order")
def orders():
    rows = db().execute("SELECT o.*,(SELECT group_concat(sku||' ×'||qty,', ') FROM order_items WHERE order_id=o.id) items FROM orders o ORDER BY id DESC LIMIT 100").fetchall()
    return render_template("orders", rows=rows)

@app.route("/orders/new", methods=["GET", "POST"])
@need("order")
def order_new():
    text = request.form.get("text", "")
    return render_template("onew", rows=parse(text) if text.strip() else None, prods=prods(), text=text)

@app.route("/orders/create", methods=["POST"])
@need("order")
def order_create():
    items = {}
    for s, q in zip(request.form.getlist("sku"), request.form.getlist("qty")):
        if s and toint(q) > 0: items[s] = items.get(s, 0) + toint(q)
    if not items: flash("Chưa có dòng hợp lệ nào (cần chọn sản phẩm và số lượng)."); return redirect(url_for("order_new"))
    code = "DH" + datetime.now().strftime("%y%m%d-%H%M%S") + secrets.token_hex(1).upper()
    try:
        with db() as c:
            oid = c.execute("INSERT INTO orders(code,source,customer,status,created,handler) VALUES(?,?,?,?,?,?)", (code, "Website", request.form.get("customer", "").strip(), "draft", now(), session["u"])).lastrowid
            c.executemany("INSERT INTO order_items VALUES(?,?,?)", [(oid, s, q) for s, q in items.items()])
    except sqlite3.IntegrityError: flash("Không lưu được đơn, hãy thử lại."); return redirect(url_for("order_new"))
    log(f"tạo đơn nháp {code}"); flash(f"Đã tạo đơn nháp {code}."); return redirect(url_for("orders"))

@app.route("/orders/<int:oid>/<act>", methods=["POST"])
@need("order")
def order_act(oid, act):
    c = db(); o = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone() or abort(404)
    its = c.execute("SELECT sku,qty FROM order_items WHERE order_id=?", (oid,)).fetchall()
    if act == "confirm" and o["status"] == "draft":
        bad = [i["sku"] for i in its if (c.execute("SELECT qty-reserved FROM stock WHERE sku=?", (i["sku"],)).fetchone() or [0])[0] < i["qty"]]
        if bad: flash("Không đủ tồn khả dụng: " + ", ".join(bad)); return redirect(url_for("orders"))
        with c:
            for i in its: c.execute("UPDATE stock SET reserved=reserved+? WHERE sku=?", (i["qty"], i["sku"]))
            c.execute("UPDATE orders SET status='confirmed' WHERE id=?", (oid,))
        log(f"xác nhận {o['code']}"); flash(f"Đã xác nhận {o['code']} và giữ hàng.")
    elif act == "cancel" and o["status"] in ("draft", "confirmed"):
        with c:
            if o["status"] == "confirmed":
                for i in its: c.execute("UPDATE stock SET reserved=MAX(reserved-?,0) WHERE sku=?", (i["qty"], i["sku"]))
            c.execute("UPDATE orders SET status='cancelled' WHERE id=?", (oid,))
        log(f"hủy {o['code']}"); flash(f"Đã hủy {o['code']}.")
    else: flash("Thao tác không áp dụng với trạng thái hiện tại.")
    return redirect(url_for("orders"))

# ---------- Picking ----------
@app.route("/picking")
@need("picker", "warehouse", "order")
def picking():
    c = db(); mine = session["role"] == "picker"
    rows = c.execute("SELECT b.*,(SELECT COUNT(*) FROM orders WHERE batch_id=b.id) n,(SELECT COUNT(*) FROM picks WHERE batch_id=b.id AND actual IS NULL) todo FROM batches b " + ("WHERE picker=? " if mine else "WHERE ?=? ") + "ORDER BY id DESC", (session["u"],) if mine else (1, 1)).fetchall()
    elig = c.execute("SELECT COUNT(*) FROM orders WHERE status='confirmed' AND batch_id IS NULL").fetchone()[0]
    pk = c.execute("SELECT username,name FROM users WHERE role='picker' AND active=1").fetchall()
    return render_template("pick", rows=rows, elig=elig, MIN=MIN_BATCH, pk=pk)

@app.route("/picking/new", methods=["POST"])
@need("warehouse", "order")
def batch_new():
    c = db(); ids = [r[0] for r in c.execute("SELECT id FROM orders WHERE status='confirmed' AND batch_id IS NULL")]
    if len(ids) < MIN_BATCH: flash(f"Cần ít nhất {MIN_BATCH} đơn đã xác nhận để gom đợt."); return redirect(url_for("picking"))
    pk = c.execute("SELECT u.username FROM users u WHERE role='picker' AND active=1 ORDER BY (SELECT COUNT(*) FROM batches WHERE picker=u.username AND status='open'),username LIMIT 1").fetchone()
    code = "LH" + datetime.now().strftime("%y%m%d-%H%M%S"); ph = ",".join("?" * len(ids))
    with c:
        bid = c.execute("INSERT INTO batches(code,created,status,picker) VALUES(?,?,?,?)", (code, now(), "open", pk[0] if pk else None)).lastrowid
        c.execute(f"INSERT INTO picks(batch_id,sku,need) SELECT ?,sku,SUM(qty) FROM order_items WHERE order_id IN ({ph}) GROUP BY sku", (bid, *ids))
        c.execute(f"UPDATE orders SET status='picking',batch_id=? WHERE id IN ({ph})", (bid, *ids))
    log(f"tạo đợt {code}"); flash(f"Đã tạo đợt {code} từ {len(ids)} đơn." + ("" if pk else " Chưa có Picker, hãy tạo tài khoản Picker rồi phân công."))
    return redirect(url_for("batch_view", bid=bid))

@app.route("/picking/<int:bid>")
@need("picker", "warehouse", "order")
def batch_view(bid):
    c = db(); b = c.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone() or abort(404)
    if session["role"] == "picker" and b["picker"] != session["u"]: abort(403)
    rows = c.execute("SELECT k.*,p.name,p.aisle,p.level,p.slot,s.qty FROM picks k JOIN products p USING(sku) JOIN stock s USING(sku) WHERE batch_id=?", (bid,)).fetchall()
    stops, total = route(rows)
    pk = c.execute("SELECT username,name FROM users WHERE role='picker' AND active=1").fetchall()
    return render_template("batch", b=b, stops=stops, total=total, pk=pk, map=map_html({s["sku"]: i + 1 for i, s in enumerate(stops)}))

@app.route("/picking/<int:bid>/assign", methods=["POST"])
@need("warehouse")
def assign(bid):
    with db() as c: c.execute("UPDATE batches SET picker=? WHERE id=? AND status='open'", (request.form["picker"], bid))
    log(f"phân công đợt {bid} cho {request.form['picker']}"); return redirect(url_for("batch_view", bid=bid))

@app.route("/picking/<int:bid>/pick", methods=["POST"])
@need("picker")
def pick(bid):
    c = db(); b = c.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone() or abort(404)
    if session["role"] != "admin" and b["picker"] != session["u"]: abort(403)
    sku, actual = request.form["sku"], toint(request.form.get("actual"))
    p = c.execute("SELECT * FROM picks WHERE batch_id=? AND sku=?", (bid, sku)).fetchone()
    if not p or p["actual"] is not None or actual < 0 or actual > p["need"]:
        flash("Số lượng không hợp lệ hoặc dòng này đã được xác nhận."); return redirect(url_for("batch_view", bid=bid))
    try:
        with c:
            c.execute("INSERT INTO tx(ts,sku,qty,kind,ref,user,note) VALUES(?,?,?,?,?,?,?)", (now(), sku, actual, "out", b["code"], session["u"], "lấy hàng"))
            c.execute("UPDATE stock SET qty=qty-?,reserved=MAX(reserved-?,0) WHERE sku=?", (actual, p["need"], sku))
            c.execute("UPDATE picks SET actual=? WHERE batch_id=? AND sku=?", (actual, bid, sku))
            if not c.execute("SELECT 1 FROM picks WHERE batch_id=? AND actual IS NULL", (bid,)).fetchone():
                c.execute("UPDATE batches SET status='done' WHERE id=?", (bid,))
                c.execute("UPDATE orders SET status='packing' WHERE batch_id=?", (bid,))
        flash("Đã xác nhận." + (f" Thiếu {p['need'] - actual} sản phẩm, cần kiểm tra lại." if actual < p["need"] else ""))
    except sqlite3.IntegrityError: flash("Giao dịch bị từ chối (đã ghi nhận hoặc tồn thực tế không đủ).")
    return redirect(url_for("batch_view", bid=bid))

@app.route("/map")
@need("picker", "warehouse", "order")
def wmap(): return render_template("map", map=map_html())

# ---------- Nhân viên ----------
@app.route("/users", methods=["GET", "POST"])
@need()
def users():
    if session["role"] != "admin": abort(403)
    if request.method == "POST":
        f = request.form
        if f["role"] not in ROLES or len(f["pw"]) < 8 or not f["u"].strip(): flash("Cần tên đăng nhập, vai trò hợp lệ và mật khẩu từ 8 ký tự.")
        else:
            try:
                with db() as c: c.execute("INSERT INTO users VALUES(?,?,?,?,1)", (f["u"].strip(), generate_password_hash(f["pw"]), f["role"], f["name"].strip() or f["u"].strip()))
                log(f"tạo tài khoản {f['u']}"); flash("Đã tạo tài khoản.")
            except sqlite3.IntegrityError: flash("Tên đăng nhập đã tồn tại.")
        return redirect(url_for("users"))
    return render_template("users", rows=db().execute("SELECT username,name,role FROM users").fetchall())

# ---------- Giao diện ----------
CSS = """:root{--bg:#f6efe4;--card:#fffbf5;--ink:#4a3b2e;--mute:#8c7a68;--line:#e7dccb;--acc:#e0795a;--acc2:#fbe3d6}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 "Be Vietnam Pro",system-ui,sans-serif}
nav{display:flex;gap:4px;flex-wrap:wrap;align-items:center;padding:10px 16px;background:var(--card);border-bottom:1px solid var(--line)}
nav a{color:var(--ink);text-decoration:none;padding:6px 12px;border-radius:999px}nav a:hover{background:var(--acc2)}nav form{margin-left:auto}
main{max-width:1000px;margin:0 auto;padding:20px 16px}h1{font-size:24px;margin:0 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:16px;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}.num{font-size:28px;font-weight:600}.mute{color:var(--mute);font-size:14px}
.tw{overflow-x:auto}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:8px;border-bottom:1px solid var(--line)}
input,select,textarea{font:inherit;padding:8px 10px;border:1px solid var(--line);border-radius:10px;background:#fff;color:var(--ink);max-width:100%}textarea{width:100%}
button,.btn{font:inherit;background:var(--acc);color:#fff;border:0;cursor:pointer;border-radius:999px;padding:8px 16px;text-decoration:none;display:inline-block}
button.alt{background:var(--acc2);color:var(--ink)}button:focus-visible,a:focus-visible,input:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.flash{background:var(--acc2);border-radius:12px;padding:10px 14px;margin-bottom:12px}label{display:block;margin:10px 0 2px}.tag{border-radius:999px;padding:2px 10px;background:var(--acc2);font-size:13px}
.map{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}.bay{display:grid;grid-template-columns:1fr 1fr;gap:4px;margin-bottom:6px}
.slot{border:1px solid var(--line);border-radius:10px;padding:6px;font-size:12px;background:#fff}.slot.hit{background:var(--acc2);border-color:var(--acc)}
.slot i{background:var(--acc);color:#fff;border-radius:50%;padding:0 6px;font-style:normal;margin-right:4px}
@media(max-width:600px){.map{gap:4px}.bay{grid-template-columns:1fr}}"""

T = {
"base": """<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Squishy Warehouse</title>
<link href="https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;600&display=swap" rel="stylesheet"><style>""" + CSS + """</style>
{% if session.u %}<nav>{% set r=session.role %}
{% if r!='picker' %}<a href="/">Tổng quan</a>{% endif %}
{% if r in ('admin','order') %}<a href="/orders">Đơn hàng</a><a href="/orders/new">Tiếp nhận đơn</a>{% endif %}
{% if r in ('admin','warehouse','order') %}<a href="/inventory">Tồn kho</a>{% endif %}
{% if r in ('admin','warehouse') %}<a href="/receive">Nhập kho</a>{% endif %}
<a href="/picking">Lấy hàng</a><a href="/map">Sơ đồ kho</a>
{% if r=='admin' %}<a href="/users">Nhân viên</a>{% endif %}
<form method="post" action="/logout"><input type="hidden" name="_t" value="{{t}}"><span class="mute">{{session.name}} ({{ROLES[r]}})</span> <button class="alt">Đăng xuất</button></form></nav>{% endif %}
<main>{% for m in get_flashed_messages() %}<div class="flash">{{m}}</div>{% endfor %}{% block c %}{% endblock %}</main></html>""",
"login": """{% extends 'base' %}{% block c %}<div class="card" style="max-width:380px;margin:40px auto"><h1>Đăng nhập kho Squishy</h1><form method="post"><input type="hidden" name="_t" value="{{t}}">
<label>Tên đăng nhập</label><input name="u" required autofocus><label>Mật khẩu</label><input type="password" name="p" required><p><button>Đăng nhập</button></p></form></div>{% endblock %}""",
"home": """{% extends 'base' %}{% block c %}<h1>Tổng quan</h1>
<div class="grid"><div class="card"><div class="num">{{d.sku}}</div>Mã sản phẩm</div><div class="card"><div class="num">{{d.qty}}</div>Tồn thực tế</div><div class="card"><div class="num">{{d.res}}</div>Đang giữ cho đơn</div>
<div class="card"><div class="num">{{d.low}}</div>Sắp hết</div><div class="card"><div class="num">{{d.zero}}</div>Hết hàng</div><div class="card"><div class="num">{{'{:,.0f}'.format(d.val)}}</div>Giá trị tồn (giá nhập)</div></div>
<h1>Đơn hàng</h1><div class="grid">{% for k,v in ST.items() %}<div class="card"><div class="num">{{d.orders.get(k,0)}}</div>{{v}}</div>{% endfor %}</div>{% endblock %}""",
"inv": """{% extends 'base' %}{% block c %}<h1>Tồn kho</h1><form><input name="q" value="{{q}}" placeholder="SKU, tên hoặc nhóm hàng"> <button>Lọc</button></form><div class="card tw"><table>
<tr><th>SKU<th>Sản phẩm<th>Vị trí<th>Thực tế<th>Đang giữ<th>Khả dụng<th></tr>{% for r in rows %}<tr><td>{{r.sku}}<td>{{r.name}}<td>Hàng {{r.aisle}}, tầng {{r.level}}, vị trí {{r.slot}}<td>{{r.qty}}<td>{{r.reserved}}<td>{{r.av}}
<td>{% if r.qty==0 %}<span class="tag">Hết</span>{% elif r.av<=r.min_qty %}<span class="tag">Sắp hết</span>{% endif %}</tr>{% endfor %}</table></div>{% endblock %}""",
"recv": """{% extends 'base' %}{% block c %}<h1>Nhập kho</h1><div class="card"><form method="post"><input type="hidden" name="_t" value="{{t}}"><input type="hidden" name="n" value="{{nonce}}">
<label>Sản phẩm</label><select name="sku">{% for p in prods %}<option value="{{p.sku}}">{{p.sku}} - {{p.name}}</option>{% endfor %}</select>
<label>Số lượng</label><input type="number" name="qty" min="1" required><label>Đơn giá nhập (không bắt buộc)</label><input type="number" name="cost" min="0" step="any">
<label>Ghi chú (nhà cung cấp, mã lô)</label><input name="note"><p><button>Xác nhận nhập kho</button></p></form></div>
<div class="card tw"><table><tr><th>Thời gian<th>SKU<th>SL<th>Loại<th>Mã<th>Người làm</tr>{% for h in hist %}<tr><td>{{h.ts}}<td>{{h.sku}}<td>{{h.qty}}<td>{{'Nhập' if h.kind=='in' else 'Xuất'}}<td>{{h.ref}}<td>{{h.user}}</tr>{% endfor %}</table></div>{% endblock %}""",
"orders": """{% extends 'base' %}{% block c %}<h1>Quản lý đơn hàng</h1><p><a class="btn" href="/orders/new">Tiếp nhận đơn mới</a></p><div class="card tw"><table><tr><th>Mã đơn<th>Nguồn<th>Khách<th>Sản phẩm<th>Trạng thái<th></tr>
{% for o in rows %}<tr><td>{{o.code}}<td>{{o.source}}<td>{{o.customer}}<td>{{o["items"]}}<td><span class="tag">{{ST[o.status]}}</span><td>
{% if o.status in ('draft','confirmed') %}<form method="post" style="display:inline" action="/orders/{{o.id}}/{{'confirm' if o.status=='draft' else 'cancel'}}"><input type="hidden" name="_t" value="{{t}}"><button>{{'Xác nhận' if o.status=='draft' else 'Hủy đơn'}}</button></form>
{% if o.status=='draft' %}<form method="post" style="display:inline" action="/orders/{{o.id}}/cancel"><input type="hidden" name="_t" value="{{t}}"><button class="alt">Hủy</button></form>{% endif %}{% endif %}</tr>{% endfor %}</table></div>{% endblock %}""",
"onew": """{% extends 'base' %}{% block c %}<h1>Tiếp nhận đơn hàng</h1><div class="card"><form method="post"><input type="hidden" name="_t" value="{{t}}"><label>Dán nội dung tin nhắn của khách</label>
<textarea name="text" rows="3" placeholder="VD: cho mình 2 gói mì gà, 3 lon sữa đặc và 1 gạo ST25">{{text}}</textarea><p><button>Phân tích tin nhắn</button></p></form></div>
{% if rows is not none %}<div class="card"><form method="post" action="/orders/create"><input type="hidden" name="_t" value="{{t}}"><h3>Kiểm tra và chỉnh sửa trước khi lưu</h3>{% if not rows %}<p class="mute">Không đọc được dòng nào.</p>{% endif %}
<div class="tw"><table><tr><th>Khách viết<th>Sản phẩm (SKU)<th>SL<th>Ghi chú</tr>{% for r in rows %}<tr><td>{{r.text}}<td><select name="sku"><option value="">-- chọn --</option>{% for p in prods %}<option value="{{p.sku}}" {{'selected' if p.sku==r.sku}}>{{p.sku}} - {{p.name}} (còn {{p.av}})</option>{% endfor %}</select>
<td><input type="number" name="qty" min="0" value="{{r.qty}}" style="width:70px"><td class="mute">{{r.note}}</tr>{% endfor %}</table></div>
<label>Tên khách / liên hệ</label><input name="customer"><p><button>Lưu đơn nháp</button></p></form></div>{% endif %}{% endblock %}""",
"pick": """{% extends 'base' %}{% block c %}<h1>Đợt lấy hàng</h1>{% if session.role!='picker' %}<div class="card">Có <b>{{elig}}</b> đơn đã xác nhận chờ gom (cần tối thiểu {{MIN}}).
<form method="post" action="/picking/new" style="margin-top:8px"><input type="hidden" name="_t" value="{{t}}"><button {{'disabled' if elig<MIN}}>Tạo đợt lấy hàng</button></form></div>{% endif %}
<div class="card tw"><table><tr><th>Mã đợt<th>Số đơn<th>Còn lại<th>Picker<th>Trạng thái<th></tr>{% for b in rows %}<tr><td>{{b.code}}<td>{{b.n}}<td>{{b.todo}}<td>{{b.picker or 'Chưa phân công'}}<td>{{'Hoàn thành' if b.status=='done' else 'Đang lấy'}}<td><a href="/picking/{{b.id}}">Mở</a></tr>{% endfor %}</table></div>{% endblock %}""",
"batch": """{% extends 'base' %}{% block c %}<h1>Đợt {{b.code}}</h1>
{% if session.role in ('admin','warehouse') and b.status=='open' %}<form method="post" action="/picking/{{b.id}}/assign" class="card"><input type="hidden" name="_t" value="{{t}}">Picker: <select name="picker">{% for p in pk %}<option value="{{p.username}}" {{'selected' if p.username==b.picker}}>{{p.name}}</option>{% endfor %}</select> <button>Phân công</button></form>{% endif %}
<div class="card"><p class="mute">Thứ tự gợi ý bằng Nearest Neighbor (heuristic, chưa chắc tối ưu tuyệt đối). Tổng quãng đường: {{total}} bước (1 bước = 1 vị trí kệ), tính cả quay về điểm xuất phát (đầu hàng 1).</p>
<div class="tw"><table><tr><th>Bước<th>Vị trí<th>SKU<th>Sản phẩm<th>Cần lấy<th></tr>{% for s in stops %}<tr><td>{{loop.index}}<td>Hàng {{s.aisle}}, tầng {{s.level}}, vị trí {{s.slot}}<td>{{s.sku}}<td>{{s.name}}<td>{{s.need}}
<td>{% if s.actual is none and b.picker==session.u %}<form method="post" action="/picking/{{b.id}}/pick"><input type="hidden" name="_t" value="{{t}}"><input type="hidden" name="sku" value="{{s.sku}}"><input type="number" name="actual" min="0" max="{{s.need}}" value="{{s.need}}" style="width:70px"> <button>Đã lấy</button></form>
{% elif s.actual is none %}Chờ lấy{% else %}Đã lấy {{s.actual}}{% endif %}</tr>{% endfor %}</table></div></div>{{map}}{% endblock %}""",
"map": """{% extends 'base' %}{% block c %}<h1>Sơ đồ kho</h1>{{map}}{% endblock %}""",
"users": """{% extends 'base' %}{% block c %}<h1>Nhân viên</h1><div class="card"><form method="post"><input type="hidden" name="_t" value="{{t}}"><label>Tên đăng nhập</label><input name="u" required><label>Họ tên</label><input name="name">
<label>Vai trò</label><select name="role">{% for k,v in ROLES.items() %}<option value="{{k}}">{{v}}</option>{% endfor %}</select><label>Mật khẩu (từ 8 ký tự)</label><input type="password" name="pw" minlength="8" required><p><button>Tạo tài khoản</button></p></form></div>
<div class="card tw"><table><tr><th>Tài khoản<th>Họ tên<th>Vai trò</tr>{% for r in rows %}<tr><td>{{r.username}}<td>{{r.name}}<td>{{ROLES[r.role]}}</tr>{% endfor %}</table></div>{% endblock %}"""}
app.jinja_loader = DictLoader(T)
init()

if __name__ == "__main__":
    app.run(debug=False)
