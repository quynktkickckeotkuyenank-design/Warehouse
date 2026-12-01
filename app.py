"""Hệ thống quản lý kho và đơn hàng - bản khởi đầu (giai đoạn 1-2).
Dùng CSDL RIÊNG (wms_test.db) để không ảnh hưởng dữ liệu cũ.
Đặt biến môi trường WMS_SECRET_KEY trước khi chạy thật."""
import os, re, unicodedata
from datetime import datetime, date
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("WMS_SECRET_KEY") or os.urandom(24).hex()
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("WMS_DATABASE_URL", "sqlite:///wms_test.db")
db = SQLAlchemy(app)

STATUSES = {
    "cho_xac_nhan": "Chờ xác nhận", "da_xac_nhan": "Đã xác nhận", "cho_xuat_kho": "Chờ xuất kho",
    "dang_lay_hang": "Đang lấy hàng", "dang_dong_goi": "Đang đóng gói", "da_xuat_kho": "Đã xuất kho", "hoan_thanh": "Đã hoàn thành",
    "huy": "Đã hủy", "van_de": "Đang gặp vấn đề", "tam_dung": "Tạm dừng"}
ROLES = {"admin": "Quản trị viên", "tiep_nhan": "Nhân viên tiếp nhận đơn",
         "kho": "Nhân viên kho", "picker": "Nhân viên lấy hàng"}
SOURCES = ["Zalo (nhân viên dán tin nhắn)", "AppSheet", "Nhập trực tiếp"]

class User(db.Model):
    __tablename__ = "wms_user"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)

class Product(db.Model):
    __tablename__ = "wms_product"
    id = db.Column(db.Integer, primary_key=True)
    sku = db.Column(db.String(50), unique=True, nullable=False)
    name = db.Column(db.String(200), nullable=False)
    group = db.Column(db.String(100))
    unit = db.Column(db.String(30))
    barcode = db.Column(db.String(60))
    shelf = db.Column(db.String(20)); level = db.Column(db.String(10)); bin = db.Column(db.String(20))
    stock = db.Column(db.Integer, default=0, nullable=False)
    min_qty = db.Column(db.Integer, default=0)
    max_qty = db.Column(db.Integer, default=0)
    reserved = db.Column(db.Integer, default=0)
    cost = db.Column(db.Float, default=0)
    color = db.Column(db.String(40)); size = db.Column(db.String(40))

class Order(db.Model):
    __tablename__ = "wms_order"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(30), unique=True)
    customer = db.Column(db.String(150)); phone = db.Column(db.String(30))
    address = db.Column(db.String(300)); note = db.Column(db.String(300))
    source = db.Column(db.String(60), nullable=False)
    raw_text = db.Column(db.Text)
    status = db.Column(db.String(20), default="cho_xac_nhan", nullable=False)
    owner = db.Column(db.String(50))
    batch_id = db.Column(db.Integer); zalo_chat_id = db.Column(db.String(60)); zstage = db.Column(db.String(20))
    reserved = db.Column(db.Boolean, default=False); ext_id = db.Column(db.String(120))
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    items = db.relationship("OrderItem", backref="order", cascade="all, delete-orphan")
    logs = db.relationship("OrderLog", backref="order", order_by="OrderLog.at.desc()")
    @property
    def total_qty(self): return sum(i.qty for i in self.items)

class OrderItem(db.Model):
    __tablename__ = "wms_order_item"
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("wms_order.id"), nullable=False)
    sku = db.Column(db.String(50), nullable=False)
    name = db.Column(db.String(200)); qty = db.Column(db.Integer, nullable=False)

class OrderLog(db.Model):
    __tablename__ = "wms_order_log"
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("wms_order.id"), nullable=False)
    at = db.Column(db.DateTime, default=datetime.now)
    by = db.Column(db.String(50)); action = db.Column(db.String(300))

def log(order, action):
    db.session.add(OrderLog(order=order, by=session.get("username"), action=action))

def num(t):
    try: return float(re.sub(r"[^\d.]", "", (t or "").replace(",", "")) or 0)
    except ValueError: return 0.0

def reserve(o):
    """Giữ hàng cho đơn. Trả về danh sách thiếu hàng (rỗng nếu giữ được)."""
    short = []
    for it in o.items:
        p = Product.query.filter_by(sku=it.sku).first()
        have = (p.stock or 0) - (p.reserved or 0) if p else 0
        if have < it.qty: short.append(f"{it.sku} (khả dụng {have}, cần {it.qty})")
    if short: return short
    for it in o.items:
        p = Product.query.filter_by(sku=it.sku).first(); p.reserved = (p.reserved or 0) + it.qty
    o.reserved = True
    return []

def release(o):
    if not o.reserved: return
    for it in o.items:
        p = Product.query.filter_by(sku=it.sku).first()
        if p: p.reserved = max(0, (p.reserved or 0) - it.qty)
    o.reserved = False

# ---------- đăng nhập & phân quyền ----------
def current_user():
    return db.session.get(User, session["uid"]) if "uid" in session else None

def need_role(*roles):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            u = current_user()
            if not u: return redirect(url_for("login"))
            if roles and u.role not in roles and u.role != "admin":
                flash("Bạn không có quyền dùng chức năng này."); return redirect(url_for("dashboard"))
            return f(*a, **k)
        return w
    return deco

@app.context_processor
def inject():
    return dict(user=current_user(), STATUSES=STATUSES, ROLES=ROLES, SOURCES=SOURCES)

@app.route("/dang-nhap", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = User.query.filter_by(username=request.form["username"].strip()).first()
        if u and check_password_hash(u.password_hash, request.form["password"]):
            session["uid"], session["username"] = u.id, u.username
            return redirect(url_for("dashboard"))
        flash("Sai tên đăng nhập hoặc mật khẩu.")
    return render_template("login.html")

@app.route("/dang-xuat")
def logout():
    session.clear(); return redirect(url_for("login"))

# ---------- bảng điều khiển ----------
@app.route("/")
@need_role()
def dashboard():
    if current_user().role == "picker": return redirect("/lay-hang")
    start = datetime.combine(date.today(), datetime.min.time())
    O = Order.query
    cnt = lambda st: O.filter_by(status=st).count()
    orders = [
        ("Tổng số đơn hôm nay", O.filter(Order.created_at >= start).count(), url_for("orders", ngay="homnay"), "peach"),
        *[(STATUSES[s], cnt(s), url_for("orders", st=s), t) for s, t in
          [("cho_xac_nhan", "yellow"), ("da_xac_nhan", "mint"), ("cho_xuat_kho", "lav"), ("dang_lay_hang", "peach"),
           ("dang_dong_goi", "pink"), ("hoan_thanh", "mint"), ("huy", "pink"), ("van_de", "pink")]]]
    P = Product.query
    kho = [("Tổng số mã sản phẩm", P.count(), url_for("warehouse"), "lav"),
           ("Tổng lượng hàng tồn", db.session.query(db.func.coalesce(db.func.sum(Product.stock), 0)).scalar(), url_for("warehouse"), "mint"),
           ("Sản phẩm sắp hết hàng", P.filter(Product.stock > 0, Product.stock <= Product.min_qty).count(), url_for("warehouse", loc="sap_het"), "yellow"),
           ("Sản phẩm hết hàng", P.filter(Product.stock <= 0).count(), url_for("warehouse", loc="het"), "pink")]
    dist = {STATUSES[s]: cnt(s) for s in STATUSES}
    mx = max(dist.values()) or 1
    return render_template("dashboard.html", orders=orders, kho=kho, dist=dist, mx=mx)

# ---------- trợ lý phân tích tin nhắn (quy tắc, KHÔNG đoán SKU) ----------
def norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower().replace("đ", "d"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()

def parse_message(text):
    prods = [(p, norm(p.name), norm(p.sku)) for p in Product.query.all()]
    rows = []
    for seg in re.split(r"[,;\n+]|\bvà\b", text.lower()):
        n = norm(seg)
        if not n: continue
        hits = []
        for p, pn, ps in prods:
            if ps and ps in n.split(): hits.append((p, ps))
            elif pn and f" {pn} " in f" {n} ": hits.append((p, pn))
        # nếu tên ngắn nằm trong tên dài đã khớp thì bỏ tên ngắn (khớp dài nhất)
        hits = [h for h in hits if not any(h[1] != o[1] and h[1] in o[1] for o in hits)]
        rest = n
        for _, k in hits: rest = rest.replace(k, " ")
        nums = re.findall(r"\d+", rest)
        rows.append(dict(text=seg.strip(), cands=[h[0] for h in hits], qty=int(nums[0]) if nums else None,
                         state="ok" if len(hits) == 1 else ("trung" if len(hits) > 1 else "khong_thay")))
    return rows

@app.route("/don-hang/moi", methods=["GET", "POST"])
@need_role("tiep_nhan")
def order_new():
    rows = None; text = source = ""
    if request.method == "POST":
        text, source = request.form["text"], request.form.get("source", SOURCES[0])
        rows = parse_message(text)
    return render_template("order_new.html", rows=rows, text=text, source=source,
                           products=Product.query.order_by(Product.name).all())

@app.post("/don-hang/tao")
@need_role("tiep_nhan")
def order_create():
    items = {}
    for s, q in zip(request.form.getlist("sku"), request.form.getlist("qty")):
        if not s: continue
        if not q.isdigit() or int(q) <= 0:
            flash("Số lượng phải là số nguyên lớn hơn 0."); return redirect(url_for("order_new"))
        items[s] = items.get(s, 0) + int(q)
    if not items:
        flash("Đơn chưa có sản phẩm nào."); return redirect(url_for("order_new"))
    prods = {p.sku: p for p in Product.query.filter(Product.sku.in_(items)).all()}
    if len(prods) != len(items):
        flash("Có mã SKU không tồn tại."); return redirect(url_for("order_new"))
    f = request.form
    o = Order(customer=f.get("customer"), phone=f.get("phone"), address=f.get("address"), note=f.get("note"),
              source=f.get("source", SOURCES[0]), raw_text=f.get("raw_text"), owner=session["username"])
    o.items = [OrderItem(sku=s, name=prods[s].name, qty=q) for s, q in items.items()]
    db.session.add(o); db.session.flush()
    o.code = f"DH{datetime.now():%Y%m%d}{o.id:04d}"
    log(o, "Tạo đơn (chờ khách xác nhận)")
    db.session.commit()
    return redirect(url_for("order_detail", oid=o.id))

# ---------- quản lý đơn ----------
@app.route("/don-hang")
@need_role("tiep_nhan")
def orders():
    q = Order.query
    st = request.args.get("st")
    if st: q = q.filter_by(status=st)
    if request.args.get("ngay") == "homnay":
        q = q.filter(Order.created_at >= datetime.combine(date.today(), datetime.min.time()))
    return render_template("orders.html", rows=q.order_by(Order.created_at.desc()).limit(300).all(), st=st)

@app.route("/don-hang/<int:oid>")
@need_role("tiep_nhan")
def order_detail(oid):
    return render_template("order_detail.html", o=db.get_or_404(Order, oid))

@app.post("/don-hang/<int:oid>/<act>")
@need_role("tiep_nhan")
def order_action(oid, act):
    o = db.get_or_404(Order, oid); f = request.form
    if act == "cap-nhat":
        o.customer, o.phone, o.address, o.note = f["customer"], f["phone"], f["address"], f["note"]
        log(o, "Cập nhật thông tin giao hàng")
    elif act == "xac-nhan":
        if o.status != "cho_xac_nhan": abort(400)
        if not (o.customer and o.phone and o.address):
            flash("Cần đủ tên người nhận, số điện thoại và địa chỉ trước khi xác nhận.")
            return redirect(url_for("order_detail", oid=oid))
        short = reserve(o)
        if short:
            flash("Không đủ tồn khả dụng để giữ hàng: " + "; ".join(short)); return redirect(url_for("order_detail", oid=oid))
        o.status = "da_xac_nhan"; log(o, "Khách đã xác nhận - đơn chính thức, đã giữ hàng")
    elif act == "tam-dung" and o.status not in ("hoan_thanh", "huy"):
        o.status = "tam_dung"; log(o, "Tạm dừng đơn")
    elif act == "huy" and o.status not in ("hoan_thanh", "huy"):
        reason = f.get("reason", "").strip()
        if not reason:
            flash("Vui lòng nhập lý do hủy."); return redirect(url_for("order_detail", oid=oid))
        if o.batch_id:
            flash("Đơn đang thuộc một Batch lấy hàng, hãy xử lý Batch trước khi hủy."); return redirect(url_for("order_detail", oid=oid))
        release(o); o.status = "huy"; log(o, f"Hủy đơn (đã trả lại hàng giữ). Lý do: {reason}")  # đơn không bị xóa, chỉ đổi trạng thái
    elif act == "hoan-thanh":
        if o.status != "da_xuat_kho":
            flash("Chỉ hoàn thành đơn sau khi đã xuất kho."); return redirect(url_for("order_detail", oid=oid))
        o.status = "hoan_thanh"; log(o, "Hoàn thành đơn (đã giao)")
    else: abort(400)
    db.session.commit()
    return redirect(url_for("order_detail", oid=oid))

# (trang /kho nằm trong extra.py)
@app.post("/kho/them")
@need_role("kho")
def product_add():
    f = request.form; sku = f["sku"].strip()
    if Product.query.filter_by(sku=sku).first():
        flash("Mã SKU này đã tồn tại.")
    else:
        i = lambda k: int(f.get(k) or 0)
        db.session.add(Product(sku=sku, name=f["name"].strip(), group=f.get("group"), unit=f.get("unit"),
                               shelf=f.get("shelf"), level=f.get("level"), bin=f.get("bin"),
                               stock=i("stock"), min_qty=i("min_qty"), max_qty=i("max_qty"),
                               cost=num(f.get("cost")), color=f.get("color"), size=f.get("size")))
        db.session.commit()
    return redirect(url_for("warehouse"))

# ---------- lộ trình lấy hàng (tích hợp) ----------
import csv, io
SEED18 = [("HK001","Gạo ST25 túi 5 kg","Gạo, ngũ cốc","túi"),("HK002","Gạo thơm Jasmine túi 5 kg","Gạo, ngũ cốc","túi"),
 ("HK006","Đậu đen 500 g","Gạo, ngũ cốc","sản phẩm"),("HK008","Mè trắng 200 g","Gạo, ngũ cốc","sản phẩm"),
 ("HK011","Miến dong 200 g","Mì, bún, miến","gói"),("HK013","Phở khô 400 g","Mì, bún, miến","gói"),
 ("HK016","Mì ăn liền vị gà","Mì, bún, miến","gói"),("HK019","Nui xoắn 400 g","Mì, bún, miến","gói"),
 ("HK021","Cá mòi sốt cà hộp","Đồ hộp","sản phẩm"),("HK023","Thịt hộp","Đồ hộp","sản phẩm"),
 ("HK027","Sữa đặc lon","Đồ hộp","sản phẩm"),("HK030","Trái cây đóng hộp","Đồ hộp","sản phẩm"),
 ("HK031","Đường tinh luyện 400g","Gia vị","sản phẩm"),("HK036","Nước mắm chai 500 ml","Gia vị","sản phẩm"),
 ("HK039","Tương ớt chai","Gia vị","sản phẩm"),("HK041","Bánh cracker gói","Bánh kẹo","gói"),
 ("HK044","Khoai tây lát snack","Bánh kẹo","gói"),("HK047","Socola thanh","Bánh kẹo","sản phẩm")]

def pos(p):
    g = lambda t: (int(m.group()) if (m := re.search(r"\d+", t or "")) else None)
    r, t, b = g(p.shelf), g(p.level), g(p.bin)
    return (r, t, b) if None not in (r, t, b) else None

def route_items():
    out = []
    for p in Product.query.all():
        ps = pos(p)
        if ps: out.append(dict(sku=p.sku, name=p.name, grp=p.group or "", unit=p.unit or "", row=ps[0], tier=ps[1], bin=ps[2]))
    return out

@app.route("/lo-trinh")
@need_role("tiep_nhan", "kho", "picker")
def route_free():
    return render_template("route.html", items=route_items(), qtys={}, pre=[], missing=[], title="Lộ trình lấy hàng")

@app.route("/don-hang/<int:oid>/lo-trinh")
@need_role("tiep_nhan", "kho", "picker")
def order_route(oid):
    o = db.get_or_404(Order, oid)
    if o.status in ("cho_xac_nhan", "huy"):  # quy tắc: đơn chưa duyệt không được giao nhiệm vụ lấy hàng
        flash("Đơn chưa được xác nhận (hoặc đã hủy) nên chưa tạo lộ trình lấy hàng.")
        return redirect(url_for("order_detail", oid=oid) if current_user().role in ("admin", "tiep_nhan") else url_for("dashboard"))
    items = route_items(); have = {i["sku"] for i in items}
    q = {i.sku: i.qty for i in o.items}
    return render_template("route.html", items=items, qtys=q, pre=[s for s in q if s in have],
                           missing=[s for s in q if s not in have], title="Lộ trình lấy hàng · đơn " + o.code)

@app.post("/kho/nap-mau")
@need_role("admin")
def seed_sample():
    n = 0
    for i, (sku, name, grp, unit) in enumerate(SEED18):
        if Product.query.filter_by(sku=sku).first(): continue
        r, k = divmod(i, 6)
        db.session.add(Product(sku=sku, name=name, group=grp, unit=unit, shelf=f"Hàng {r+1}",
                               level=f"Tầng {1 if k < 3 else 2}", bin=f"Vị trí {k % 3 + 1}", stock=0)); n += 1
    db.session.commit(); flash(f"Đã nạp {n} mặt hàng mẫu (tồn kho = 0, hãy nhập kho thật sau).")
    return redirect(url_for("warehouse"))

@app.post("/kho/nhap-csv")
@need_role("kho")
def import_csv():
    f = request.files.get("file")
    if not f: flash("Chưa chọn tệp CSV."); return redirect(url_for("warehouse"))
    rd = csv.reader(io.StringIO(f.read().decode("utf-8-sig")))
    hdr = [norm(h) for h in next(rd, [])]
    def col(*keys):
        for k, h in enumerate(hdr):
            if h in keys: return k
    c = dict(sku=col("ma hang", "sku", "ma sku"), name=col("ten mat hang", "ten san pham"), grp=col("nhom hang"),
             row=col("hang ke", "hang", "ke"), tier=col("tang"), bin=col("vi tri tren tang", "vi tri", "ngan"),
             unit=col("don vi", "don vi tinh"), cost=col("gia nhap", "don gia nhap", "gia von"),
             color=col("mau sac", "mau"), size=col("size", "kich thuoc"))
    if c["sku"] is None or c["name"] is None:
        flash("Không tìm thấy cột Mã hàng hoặc Tên mặt hàng."); return redirect(url_for("warehouse"))
    add = skip = 0
    for r in rd:
        g = lambda k: (r[c[k]].strip() if c[k] is not None and c[k] < len(r) else "")
        if not g("sku"): continue
        if Product.query.filter_by(sku=g("sku")).first(): skip += 1; continue  # không ghi đè dữ liệu cũ
        db.session.add(Product(sku=g("sku"), name=g("name"), group=g("grp"), unit=g("unit"),
                               shelf=g("row"), level=g("tier"), bin=g("bin"),
                               cost=num(g("cost")), color=g("color"), size=g("size"))); add += 1
    db.session.commit(); flash(f"Đã thêm {add} sản phẩm, bỏ qua {skip} mã đã có.")
    return redirect(url_for("warehouse"))

@app.cli.command("create-admin")
def create_admin():
    import getpass
    name = input("Tên đăng nhập: ").strip(); pw = getpass.getpass("Mật khẩu: ")
    db.session.add(User(username=name, password_hash=generate_password_hash(pw), role="admin"))
    db.session.commit(); print("Đã tạo tài khoản quản trị.")

import extra  # noqa: E402  (thêm route và bảng mới)
with app.app_context():
    db.create_all()  # chỉ tạo bảng còn thiếu, không xóa dữ liệu
    extra.ensure_columns()  # thêm cột mới vào bảng cũ, giữ nguyên dữ liệu
