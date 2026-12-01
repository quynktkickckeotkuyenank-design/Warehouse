"""Mở rộng WMS: nhập/xuất theo lô (FIFO), giữ hàng, gom đơn (Batch), Picker,
lộ trình, gợi ý, báo cáo, Zalo bot, AppSheet và khu tích hợp mở rộng."""
import os, re, json, math, uuid, hmac, urllib.request
from datetime import datetime, timedelta
from urllib.parse import quote
from flask import render_template, request, redirect, url_for, session, flash, abort, jsonify
from sqlalchemy import func, inspect, text
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash
from app import (app, db, Product, Order, OrderItem, OrderLog, User, need_role, current_user, log,
                 norm, parse_message, pos, reserve, STATUSES, num)

now = datetime.now

# ======================= BẢNG MỚI (tiền tố wms_) =======================
class Setting(db.Model):
    __tablename__ = "wms_setting"
    key = db.Column(db.String(60), primary_key=True); value = db.Column(db.Text)

class Lot(db.Model):
    __tablename__ = "wms_lot"
    id = db.Column(db.Integer, primary_key=True)
    sku = db.Column(db.String(50), index=True, nullable=False)
    lot_code = db.Column(db.String(60)); qty_in = db.Column(db.Integer, nullable=False); qty_left = db.Column(db.Integer, nullable=False)
    cost = db.Column(db.Float, default=0); supplier = db.Column(db.String(150))
    received_at = db.Column(db.DateTime, default=now); receipt_id = db.Column(db.Integer)

class Receipt(db.Model):
    __tablename__ = "wms_receipt"
    id = db.Column(db.Integer, primary_key=True); code = db.Column(db.String(30), unique=True)
    token = db.Column(db.String(60), unique=True)  # chống ghi nhận trùng khi bấm nhiều lần
    supplier = db.Column(db.String(150)); note = db.Column(db.String(300))
    status = db.Column(db.String(20), default="cho_nhap")  # cho_nhap | da_nhap
    received_at = db.Column(db.DateTime, default=now)
    created_by = db.Column(db.String(50)); created_at = db.Column(db.DateTime, default=now)
    confirmed_by = db.Column(db.String(50)); confirmed_at = db.Column(db.DateTime)
    lines = db.relationship("ReceiptLine", backref="receipt", cascade="all, delete-orphan")

class ReceiptLine(db.Model):
    __tablename__ = "wms_receipt_line"
    id = db.Column(db.Integer, primary_key=True); receipt_id = db.Column(db.Integer, db.ForeignKey("wms_receipt.id"), nullable=False)
    sku = db.Column(db.String(50), nullable=False); qty = db.Column(db.Integer, nullable=False); cost = db.Column(db.Float, default=0)
    lot_code = db.Column(db.String(60)); color = db.Column(db.String(40)); size = db.Column(db.String(40))
    shelf = db.Column(db.String(20)); level = db.Column(db.String(10)); bin = db.Column(db.String(20))

class Issue(db.Model):
    __tablename__ = "wms_issue"
    id = db.Column(db.Integer, primary_key=True); code = db.Column(db.String(30), unique=True)
    token = db.Column(db.String(60), unique=True); order_id = db.Column(db.Integer); reason = db.Column(db.String(20))
    note = db.Column(db.String(300)); by = db.Column(db.String(50)); at = db.Column(db.DateTime, default=now)
    lines = db.relationship("IssueLine", backref="issue", cascade="all, delete-orphan")

class IssueLine(db.Model):
    __tablename__ = "wms_issue_line"
    id = db.Column(db.Integer, primary_key=True); issue_id = db.Column(db.Integer, db.ForeignKey("wms_issue.id"), nullable=False)
    sku = db.Column(db.String(50), index=True); lot_id = db.Column(db.Integer); lot_code = db.Column(db.String(60)); qty = db.Column(db.Integer)

class StockMove(db.Model):  # lịch sử mọi giao dịch kho
    __tablename__ = "wms_move"
    id = db.Column(db.Integer, primary_key=True); at = db.Column(db.DateTime, default=now, index=True)
    kind = db.Column(db.String(20)); sku = db.Column(db.String(50), index=True); qty = db.Column(db.Integer)
    ref = db.Column(db.String(40)); by = db.Column(db.String(50))

class Picker(db.Model):
    __tablename__ = "wms_picker"
    id = db.Column(db.Integer, primary_key=True); code = db.Column(db.String(20)); name = db.Column(db.String(100), nullable=False)
    username = db.Column(db.String(50)); status = db.Column(db.String(20), default="ranh")  # ranh | dang_picking | tam_nghi

class Batch(db.Model):
    __tablename__ = "wms_batch"
    id = db.Column(db.Integer, primary_key=True); code = db.Column(db.String(30), unique=True)
    status = db.Column(db.String(20), default="moi")  # moi | dang_lay | hoan_thanh_lay | huy
    created_at = db.Column(db.DateTime, default=now); created_by = db.Column(db.String(50))
    started_at = db.Column(db.DateTime); finished_at = db.Column(db.DateTime)

class BatchPicker(db.Model):
    __tablename__ = "wms_batch_picker"
    id = db.Column(db.Integer, primary_key=True); batch_id = db.Column(db.Integer, index=True); picker_id = db.Column(db.Integer)
    distance = db.Column(db.Float, default=0); est_sec = db.Column(db.Float, default=0); status = db.Column(db.String(20), default="cho")
    started_at = db.Column(db.DateTime); finished_at = db.Column(db.DateTime)

class PickLine(db.Model):
    __tablename__ = "wms_pick_line"
    id = db.Column(db.Integer, primary_key=True); batch_id = db.Column(db.Integer, index=True); picker_id = db.Column(db.Integer)
    sku = db.Column(db.String(50)); name = db.Column(db.String(200)); qty_need = db.Column(db.Integer); qty_picked = db.Column(db.Integer)
    status = db.Column(db.String(20), default="cho")  # cho | da_lay | thieu | sai_vi_tri
    note = db.Column(db.String(300)); seq = db.Column(db.Integer); done_at = db.Column(db.DateTime)

class Integration(db.Model):
    __tablename__ = "wms_integration"
    id = db.Column(db.Integer, primary_key=True); name = db.Column(db.String(60), unique=True); kind = db.Column(db.String(40))
    note = db.Column(db.String(300)); enabled = db.Column(db.Boolean, default=True)

class IntegrationLog(db.Model):
    __tablename__ = "wms_integration_log"
    id = db.Column(db.Integer, primary_key=True); at = db.Column(db.DateTime, default=now); kind = db.Column(db.String(30))
    ok = db.Column(db.Boolean); detail = db.Column(db.Text)

def ensure_columns():
    insp = inspect(db.engine)
    want = {"wms_product": [("cost", "FLOAT DEFAULT 0"), ("color", "VARCHAR(40)"), ("size", "VARCHAR(40)")],
            "wms_order": [("batch_id", "INTEGER"), ("zalo_chat_id", "VARCHAR(60)"), ("zstage", "VARCHAR(20)"),
                          ("reserved", "BOOLEAN DEFAULT 0"), ("ext_id", "VARCHAR(120)")]}
    with db.engine.begin() as c:
        for t, cols in want.items():
            if t not in insp.get_table_names(): continue
            have = {x["name"] for x in insp.get_columns(t)}
            for n, ddl in cols:
                if n not in have: c.execute(text(f"ALTER TABLE {t} ADD COLUMN {n} {ddl}"))

def getset(k, d=""):
    s = db.session.get(Setting, k); return s.value if s and s.value is not None else d
def setset(k, v):
    s = db.session.get(Setting, k)
    if s: s.value = v
    else: db.session.add(Setting(key=k, value=v))
def ilog(kind, ok, detail): db.session.add(IntegrationLog(kind=kind, ok=ok, detail=str(detail)[:1500]))

# ======================= HÌNH HỌC KHO + THUẬT TOÁN LỘ TRÌNH =======================
class Geo:
    """Sơ đồ kho: lối đi x=(hàng-1)*4, ô theo z=2+(vị trí-1)*1.4+0.6. Cửa vào góc dưới trái, cửa ra góc trên phải."""
    def __init__(s, positions):
        s.nr = max([x[0] for x in positions] or [1]); s.nt = max([x[1] for x in positions] or [2]); s.nb = max([x[2] for x in positions] or [1])
        s.YT = .8; s.YB = 2 + s.nb * 1.4 + .8; s.SI = (0.0, s.YB + 1.2); s.SO = ((s.nr - 1) * 4.0, s.YT - 1.2)
    def cell(s, x): return ((x[0] - 1) * 4.0, 2 + (x[2] - 1) * 1.4 + .6)
    def seg(s, a, b):
        if a[0] == b[0]: return [a, b]
        t = abs(a[1] - s.YT) + abs(b[1] - s.YT); u = abs(a[1] - s.YB) + abs(b[1] - s.YB)
        zc = s.YT if t < u else s.YB
        return [a, (a[0], zc), (b[0], zc), b]
    def d(s, a, b):
        p = s.seg(a, b); return sum(abs(p[i][0] - p[i - 1][0]) + abs(p[i][1] - p[i - 1][1]) for i in range(1, len(p)))
    def tour_len(s, order, pts):
        cur = s.SI; L = 0
        for i in order: L += s.d(cur, pts[i]); cur = pts[i]
        return L + s.d(cur, s.SO)
    def plan(s, idx, pts):  # láng giềng gần nhất rồi cải tiến 2-opt
        left = list(idx); cur = s.SI; o = []
        while left:
            j = min(left, key=lambda i: s.d(cur, pts[i])); o.append(j); left.remove(j); cur = pts[j]
        best = o; imp = True
        while imp:
            imp = False
            for i in range(len(best) - 1):
                for j in range(i + 1, len(best)):
                    c = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                    if s.tour_len(c, pts) < s.tour_len(best, pts) - 1e-9: best = c; imp = True
        return best

def work(l): return 15 + (10 if l["tier"] > 1 else 0) + 2 * l["qty"]  # giây: tới ô + tầng 2 + từng món
def evalg(g, ls):
    pts = [l["pt"] for l in ls]; o = g.plan(range(len(ls)), pts); dist = g.tour_len(o, pts)
    return o, dist, dist / 1.2 + sum(work(l) for l in ls)

def split_lines(g, lines, k):
    """Chia các điểm lấy cho k picker theo vùng kệ, cân bằng thời gian (đi + lấy), rồi chỉnh biên."""
    srt = sorted(lines, key=lambda l: (l["row"], l["bin"], l["tier"])); k = max(1, min(k, len(srt)))
    w = [work(l) for l in srt]; tot = sum(w); gs = [[] for _ in range(k)]; acc = 0
    for l, x in zip(srt, w): gs[min(k - 1, int((acc + x / 2) / (tot / k)))].append(l); acc += x
    gs = [x for x in gs if x]
    cost = lambda G: max(evalg(g, x)[2] for x in G)
    for _ in range(30):
        base = cost(gs); moved = False
        for j in range(len(gs) - 1):
            for src, dst, first in ((j, j + 1, False), (j + 1, j, True)):
                if len(gs[src]) <= 1: continue
                G = [list(x) for x in gs]
                if first: G[dst].append(G[src].pop(0))
                else: G[dst].insert(0, G[src].pop())
                c = cost(G)
                if c < base - 1e-9: gs = G; base = c; moved = True
        if not moved: break
    return gs

def geo(): return Geo([x for x in (pos(p) for p in Product.query.all()) if x])
def free_slots():
    g = geo(); used = {x for x in (pos(p) for p in Product.query.all()) if x}
    return g, [(r, t, b) for r in range(1, g.nr + 1) for t in range(1, g.nt + 1) for b in range(1, g.nb + 1) if (r, t, b) not in used]
def fmtpos(s): return f"Hàng {s[0]} / Tầng {s[1]} / Vị trí {s[2]}"
def suggest_slot(group):
    g, fs = free_slots()
    if not fs: return ""
    rows = {pos(p)[0] for p in Product.query.filter_by(group=group) if pos(p)} if group else set()
    pref = [s for s in fs if s[0] in rows] or fs
    return fmtpos(min(pref, key=lambda s: g.d(g.SI, g.cell(s))))

# ======================= NHẬP KHO =======================
def avail(p): return (p.stock or 0) - (p.reserved or 0)
def new_code(prefix, o): o.code = f"{prefix}{now():%Y%m%d}{o.id:04d}"
def uname(): return session.get("username")

def confirm_receipt(r):
    if r.status != "cho_nhap": return False
    for l in r.lines:
        p = Product.query.filter_by(sku=l.sku).first()
        for a in ("shelf", "level", "bin", "color", "size"):
            if getattr(l, a): setattr(p, a, getattr(l, a))
        if l.cost: p.cost = l.cost
        p.stock = (p.stock or 0) + l.qty
        db.session.add(Lot(sku=l.sku, lot_code=l.lot_code or r.code, qty_in=l.qty, qty_left=l.qty, cost=l.cost, supplier=r.supplier,
                           received_at=r.received_at or now(), receipt_id=r.id))
        db.session.add(StockMove(kind="nhap", sku=l.sku, qty=l.qty, ref=r.code, by=uname()))
    r.status = "da_nhap"; r.confirmed_by = uname(); r.confirmed_at = now(); return True

@app.route("/nhap-kho")
@need_role("kho")
def receipt_form():
    info = {p.sku: dict(name=p.name, shelf=p.shelf or "", level=p.level or "", bin=p.bin or "", cost=p.cost or 0,
                        color=p.color or "", size=p.size or "", sug="" if pos(p) else suggest_slot(p.group)) for p in Product.query.all()}
    return render_template("nhap_form.html", token=uuid.uuid4().hex, info=info, sku=request.args.get("sku", ""), qty=request.args.get("qty", ""))

@app.post("/nhap-kho")
@need_role("kho")
def receipt_save():
    f = request.form; old = Receipt.query.filter_by(token=f.get("token", "")).first()
    if old: flash("Phiếu này đã được ghi nhận trước đó, hệ thống không ghi trùng."); return redirect(url_for("receipt_view", rid=old.id))
    g = lambda k, i: (f.getlist(k)[i].strip() if i < len(f.getlist(k)) else "")
    lines = []
    for i, s in enumerate(f.getlist("sku")):
        if not s.strip(): continue
        q = g("qty", i)
        if not Product.query.filter_by(sku=s.strip()).first() or not q.isdigit() or int(q) <= 0:
            flash(f"Dòng {s}: SKU không tồn tại hoặc số lượng không hợp lệ."); return redirect(url_for("receipt_form"))
        lines.append(ReceiptLine(sku=s.strip(), qty=int(q), cost=num(g("cost", i)), lot_code=g("lot", i), color=g("color", i), size=g("size", i),
                                 shelf=g("shelf", i), level=g("level", i), bin=g("bin", i)))
    if not lines: flash("Phiếu chưa có sản phẩm nào."); return redirect(url_for("receipt_form"))
    try: rd = datetime.strptime(f.get("received", ""), "%Y-%m-%d")
    except ValueError: rd = now()
    r = Receipt(token=f.get("token"), supplier=f.get("supplier"), note=f.get("note"), created_by=uname(), received_at=rd, lines=lines)
    try:
        db.session.add(r); db.session.flush(); new_code("PN", r)
        if f.get("action") == "xac_nhan": confirm_receipt(r)
        db.session.commit()
    except IntegrityError:
        db.session.rollback(); flash("Phiếu đã được ghi nhận, không ghi trùng."); return redirect(url_for("receipt_list"))
    flash("Đã nhập kho, tồn kho đã được cộng." if r.status == "da_nhap" else "Đã lưu phiếu chờ nhập."); return redirect(url_for("receipt_view", rid=r.id))

@app.post("/nhap-kho/<int:rid>/xac-nhan")
@need_role("kho")
def receipt_confirm(rid):
    r = db.get_or_404(Receipt, rid)
    flash("Đã xác nhận nhập kho." if confirm_receipt(r) else "Phiếu này đã được xác nhận, không cộng lại."); db.session.commit()
    return redirect(url_for("receipt_view", rid=rid))

@app.route("/nhap-kho/danh-sach")
@need_role("kho")
def receipt_list():
    rows = [(url_for("receipt_view", rid=r.id), [r.code, r.created_at.strftime("%d/%m/%Y %H:%M"), r.supplier or "—", len(r.lines),
             "Đã nhập" if r.status == "da_nhap" else "Chờ nhập"]) for r in Receipt.query.order_by(Receipt.id.desc()).limit(200)]
    return render_template("ds_list.html", title="Phiếu nhập kho", heads=["Mã phiếu", "Tạo lúc", "Nhà cung cấp", "Số dòng", "Trạng thái"], rows=rows, new=("/nhap-kho", "+ Lập phiếu nhập"))

@app.route("/nhap-kho/<int:rid>")
@need_role("kho")
def receipt_view(rid):
    r = db.get_or_404(Receipt, rid)
    rows = [[l.sku, l.qty, f"{l.cost:,.0f}", l.lot_code or r.code, " / ".join(x for x in (l.shelf, l.level, l.bin) if x) or "—"] for l in r.lines]
    return render_template("phieu_detail.html", title="Phiếu nhập " + r.code, status="Đã nhập" if r.status == "da_nhap" else "Chờ nhập",
        meta=f"Nhà cung cấp: {r.supplier or '—'} · Ngày nhập: {r.received_at:%d/%m/%Y} · Người lập: {r.created_by} · {r.note or ''}",
        heads=["SKU", "Số lượng", "Đơn giá nhập", "Mã lô", "Vị trí"], rows=rows,
        action=(url_for("receipt_confirm", rid=rid), "Xác nhận nhập kho") if r.status == "cho_nhap" else None, back=("/nhap-kho/danh-sach", "Danh sách phiếu"))

# ======================= XUẤT KHO (FIFO theo lô) =======================
ELIG = ("da_xac_nhan", "cho_xuat_kho", "dang_dong_goi")
REASONS = {"ban_hang": "Bán hàng", "doi_tra": "Đổi trả", "huy": "Hủy hàng", "dieu_chinh": "Điều chỉnh kho"}

def legacy_lot(p):  # tồn cũ chưa có lô -> gom thành lô "TON-DAU", không làm mất dữ liệu cũ
    left = db.session.query(func.coalesce(func.sum(Lot.qty_left), 0)).filter(Lot.sku == p.sku).scalar()
    if (p.stock or 0) > left:
        d = p.stock - left
        db.session.add(Lot(sku=p.sku, lot_code="TON-DAU", qty_in=d, qty_left=d, cost=p.cost or 0, received_at=datetime(2000, 1, 1))); db.session.flush()

def allocate(p, qty):
    out = []; need = qty
    for l in Lot.query.filter(Lot.sku == p.sku, Lot.qty_left > 0).order_by(Lot.received_at, Lot.id):
        t = min(l.qty_left, need)
        if t > 0: out.append((l, t)); need -= t
        if need == 0: break
    return out if need == 0 else None

def alloc_preview(p, qty):
    lots = [(l.lot_code, l.qty_left) for l in Lot.query.filter(Lot.sku == p.sku, Lot.qty_left > 0).order_by(Lot.received_at, Lot.id)]
    s = sum(x[1] for x in lots)
    if (p.stock or 0) > s: lots.insert(0, ("TON-DAU", p.stock - s))
    out = []; need = qty
    for c, l in lots:
        t = min(l, need)
        if t > 0: out.append((c, t)); need -= t
    return out, need

@app.route("/xuat-kho")
@need_role("kho")
def issue_form():
    orders = Order.query.filter(Order.status.in_(ELIG)).order_by(Order.created_at).all()
    orders = [o for o in orders if not (o.status == "da_xac_nhan" and o.batch_id)]
    sel = db.session.get(Order, int(request.args["order"])) if request.args.get("order", "").isdigit() else None
    prev = []
    if sel:
        for it in sel.items:
            p = Product.query.filter_by(sku=it.sku).first(); a, miss = alloc_preview(p, it.qty) if p else ([], it.qty)
            prev.append((it.sku, it.name, it.qty, ", ".join(f"{c}: {q}" for c, q in a) or "—", miss))
    return render_template("xuat_form.html", token=uuid.uuid4().hex, orders=orders, sel=sel, prev=prev, REASONS=REASONS,
                           products=Product.query.order_by(Product.sku).all())

@app.post("/xuat-kho")
@need_role("kho")
def issue_save():
    f = request.form; old = Issue.query.filter_by(token=f.get("token", "")).first()
    if old: flash("Phiếu xuất này đã được ghi nhận, hệ thống không trừ kho lần nữa."); return redirect(url_for("issue_view", iid=old.id))
    reason = f.get("reason", "ban_hang"); o = None; wants = []
    if f.get("order_id", "").isdigit():
        o = db.session.get(Order, int(f["order_id"]))
        if not o or o.status not in ELIG or (o.status == "da_xac_nhan" and o.batch_id):
            flash("Đơn này chưa đủ điều kiện xuất kho."); return redirect(url_for("issue_form"))
        wants = [(i.sku, i.qty) for i in o.items]
    else:
        if reason == "ban_hang": flash("Xuất bán hàng phải chọn đơn hàng."); return redirect(url_for("issue_form"))
        for s, q in zip(f.getlist("sku"), f.getlist("qty")):
            if s.strip():
                if not q.isdigit() or int(q) <= 0: flash("Số lượng không hợp lệ."); return redirect(url_for("issue_form"))
                wants.append((s.strip(), int(q)))
    if not wants: flash("Chưa có sản phẩm để xuất."); return redirect(url_for("issue_form"))
    iss = Issue(token=f.get("token"), order_id=o.id if o else None, reason=reason, note=f.get("note"), by=uname())
    try:
        db.session.add(iss); db.session.flush(); new_code("PX", iss)
        for sku, qty in wants:
            p = Product.query.filter_by(sku=sku).first()
            if not p: raise ValueError(f"SKU {sku} không tồn tại")
            if not o and avail(p) < qty: raise ValueError(f"{sku}: tồn khả dụng {avail(p)} không đủ để xuất {qty}")
            legacy_lot(p); take = allocate(p, qty)
            if take is None: raise ValueError(f"{sku}: tồn kho thực tế không đủ để xuất {qty}")
            for l, t in take:
                l.qty_left -= t; db.session.add(IssueLine(issue_id=iss.id, sku=sku, lot_id=l.id, lot_code=l.lot_code, qty=t))
            p.stock -= qty
            if o and o.reserved: p.reserved = max(0, (p.reserved or 0) - qty)
            db.session.add(StockMove(kind="xuat", sku=sku, qty=-qty, ref=iss.code, by=uname()))
        if o: o.reserved = False; o.status = "da_xuat_kho"; log(o, f"Xuất kho {iss.code}")
        db.session.commit()
    except ValueError as e:
        db.session.rollback(); flash(str(e)); return redirect(url_for("issue_form"))
    except IntegrityError:
        db.session.rollback(); flash("Phiếu đã được ghi nhận, không trừ kho lần nữa."); return redirect(url_for("issue_list"))
    flash("Đã xuất kho và trừ tồn theo từng lô (FIFO)."); return redirect(url_for("issue_view", iid=iss.id))

@app.route("/xuat-kho/danh-sach")
@need_role("kho")
def issue_list():
    rows = [(url_for("issue_view", iid=i.id), [i.code, i.at.strftime("%d/%m/%Y %H:%M"), REASONS.get(i.reason, i.reason), i.by or "—"])
            for i in Issue.query.order_by(Issue.id.desc()).limit(200)]
    return render_template("ds_list.html", title="Phiếu xuất kho", heads=["Mã phiếu", "Thời gian", "Lý do", "Người thực hiện"], rows=rows, new=("/xuat-kho", "+ Lập phiếu xuất"))

@app.route("/xuat-kho/<int:iid>")
@need_role("kho")
def issue_view(iid):
    i = db.get_or_404(Issue, iid); o = db.session.get(Order, i.order_id) if i.order_id else None
    return render_template("phieu_detail.html", title="Phiếu xuất " + i.code, status=REASONS.get(i.reason, i.reason),
        meta=f"Đơn: {o.code if o else '—'} · Người thực hiện: {i.by} · {i.at:%d/%m/%Y %H:%M} · {i.note or ''}",
        heads=["SKU", "Mã lô", "Số lượng lấy từ lô"], rows=[[l.sku, l.lot_code, l.qty] for l in i.lines], action=None, back=("/xuat-kho/danh-sach", "Danh sách phiếu"))

# ======================= TỒN KHO =======================
@app.route("/kho")
@need_role("kho", "tiep_nhan")
def warehouse():
    a = request.args; q = Product.query
    if a.get("q"): q = q.filter((Product.sku.contains(a["q"])) | (Product.name.contains(a["q"])))
    for k, col in (("mau", Product.color), ("size", Product.size), ("ke", Product.shelf), ("tang", Product.level)):
        if a.get(k): q = q.filter(col.contains(a[k]))
    tt = a.get("tt") or a.get("loc") or ""
    if tt == "het": q = q.filter(Product.stock <= 0)
    if tt == "sap_het": q = q.filter(Product.stock > 0, Product.stock <= Product.min_qty)
    if tt == "con": q = q.filter(Product.stock > 0)
    allp = Product.query.all()
    pend = db.session.query(func.coalesce(func.sum(ReceiptLine.qty), 0)).join(Receipt, Receipt.id == ReceiptLine.receipt_id).filter(Receipt.status == "cho_nhap").scalar()
    kpi = [("Tổng số SKU", len(allp), "lav"), ("Tổng số lượng tồn", sum(p.stock or 0 for p in allp), "mint"),
           ("Giá trị tồn (theo giá nhập)", f"{sum((p.stock or 0) * (p.cost or 0) for p in allp):,.0f}", "yellow"),
           ("Còn hàng", sum(1 for p in allp if (p.stock or 0) > 0), "mint"),
           ("Sắp hết hàng", sum(1 for p in allp if 0 < (p.stock or 0) <= (p.min_qty or 0)), "yellow"),
           ("Hết hàng", sum(1 for p in allp if (p.stock or 0) <= 0), "pink"),
           ("Đang chờ nhập (số lượng)", pend, "peach"), ("Đang giữ cho đơn", sum(p.reserved or 0 for p in allp), "lav")]
    return render_template("warehouse.html", rows=q.order_by(Product.sku).all(), kpi=kpi, a=a, avail=avail)

# ======================= PICKER + BATCH =======================
def picker_load(pid):
    return PickLine.query.join(Batch, Batch.id == PickLine.batch_id).filter(PickLine.picker_id == pid, PickLine.status == "cho", Batch.status.in_(("moi", "dang_lay"))).count()
def eligible_orders(): return Order.query.filter_by(status="da_xac_nhan", batch_id=None).order_by(Order.created_at).all()
def agg_items(orders):
    ag = {}
    for o in orders:
        for it in o.items: ag[it.sku] = ag.get(it.sku, 0) + it.qty
    return ag

@app.route("/picker")
@need_role("kho")
def picker_list():
    ps = Picker.query.order_by(Picker.id).all()
    return render_template("pickers.html", ps=ps, load={p.id: picker_load(p.id) for p in ps})

@app.post("/picker/them")
@need_role("admin")
def picker_add():
    f = request.form; u = f.get("username", "").strip(); n = f.get("name", "").strip()
    if not (u and n and f.get("password")) or User.query.filter_by(username=u).first(): flash("Thiếu thông tin hoặc tên đăng nhập đã tồn tại."); return redirect(url_for("picker_list"))
    db.session.add(User(username=u, password_hash=generate_password_hash(f["password"]), role="picker"))
    pk = Picker(name=n, username=u); db.session.add(pk); db.session.flush(); pk.code = f"PK{pk.id:02d}"; db.session.commit()
    flash("Đã thêm Picker " + pk.code); return redirect(url_for("picker_list"))

@app.post("/picker/<int:pid>/trang-thai")
@need_role("kho")
def picker_status(pid):
    pk = db.get_or_404(Picker, pid); st = request.form.get("status")
    if st in ("ranh", "tam_nghi") and pk.status != "dang_picking": pk.status = st; db.session.commit()
    else: flash("Không đổi được trạng thái khi Picker đang lấy hàng.")
    return redirect(url_for("picker_list"))

@app.route("/batch")
@need_role("kho")
def batch_list():
    el = eligible_orders(); minn = int(getset("batch_min", "3") or 3)
    free = sorted(Picker.query.filter_by(status="ranh").all(), key=lambda p: picker_load(p.id))
    nsku = len(agg_items(el)); k = min(len(free), max(1, math.ceil(nsku / 8))) if free else 0
    bs = [(b, Order.query.filter_by(batch_id=b.id).count()) for b in Batch.query.order_by(Batch.id.desc()).limit(30)]
    return render_template("batch_list.html", el=el, minn=minn, free=free, sug=[p.id for p in free[:k]], bs=bs, ready=len(el) >= minn)

@app.post("/batch/cau-hinh")
@need_role("admin")
def batch_cfg():
    v = request.form.get("min", "3")
    if v.isdigit() and int(v) >= 1: setset("batch_min", v); db.session.commit()
    return redirect(url_for("batch_list"))

@app.post("/batch/tao")
@need_role("kho")
def batch_create():
    f = request.form
    oids = [int(x) for x in f.getlist("orders") if x.isdigit()]; pids = [int(x) for x in f.getlist("pickers") if x.isdigit()]
    orders = Order.query.filter(Order.id.in_(oids), Order.status == "da_xac_nhan", Order.batch_id == None).all() if oids else []  # noqa: E711
    pks = Picker.query.filter(Picker.id.in_(pids), Picker.status == "ranh").all() if pids else []
    if not orders: flash("Hãy chọn ít nhất một đơn đủ điều kiện."); return redirect(url_for("batch_list"))
    if not pks: flash("Hãy chọn ít nhất một Picker đang rảnh."); return redirect(url_for("batch_list"))
    g = geo(); lines = []; missing = []
    for sku, qty in agg_items(orders).items():
        p = Product.query.filter_by(sku=sku).first(); ps = pos(p) if p else None
        if not ps: missing.append(sku); continue
        lines.append(dict(sku=sku, name=p.name, qty=qty, pt=g.cell(ps), tier=ps[1], row=ps[0], bin=ps[2]))
    if missing: flash("Chưa thể tạo lộ trình vì thiếu vị trí kệ của: " + ", ".join(missing) + ". Hãy cập nhật Hàng/Tầng/Vị trí ở mục Kho hàng."); return redirect(url_for("batch_list"))
    groups = split_lines(g, lines, len(pks))
    groups.sort(key=lambda x: -evalg(g, x)[2]); pks.sort(key=lambda p: picker_load(p.id))
    b = Batch(created_by=uname()); db.session.add(b); db.session.flush(); new_code("BT", b)
    for grp, pk in zip(groups, pks):
        o, dist, tm = evalg(g, grp)
        db.session.add(BatchPicker(batch_id=b.id, picker_id=pk.id, distance=dist, est_sec=tm))
        for seq, i in enumerate(o, 1):
            l = grp[i]; db.session.add(PickLine(batch_id=b.id, picker_id=pk.id, sku=l["sku"], name=l["name"], qty_need=l["qty"], seq=seq))
    for o in orders: o.batch_id = b.id; log(o, f"Gom vào {b.code}")
    db.session.commit(); flash(f"Đã tạo {b.code}: {len(orders)} đơn, {len(lines)} SKU, {len(groups)} Picker."); return redirect(url_for("batch_view", bid=b.id))

def batch_table(b):
    rows = []
    for bp in BatchPicker.query.filter_by(batch_id=b.id).order_by(BatchPicker.id):
        pk = db.session.get(Picker, bp.picker_id); ls = PickLine.query.filter_by(batch_id=b.id, picker_id=bp.picker_id).order_by(PickLine.seq).all()
        skus = {l.sku for l in ls}
        codes = sorted({o.code for o in Order.query.filter_by(batch_id=b.id) if any(i.sku in skus for i in o.items)})
        rows.append(dict(bp=bp, pk=pk, ls=ls, codes=codes, done=sum(1 for l in ls if l.status != "cho"), qty=sum(l.qty_need for l in ls)))
    return rows

@app.route("/batch/<int:bid>")
@need_role("kho")
def batch_view(bid):
    b = db.get_or_404(Batch, bid); rows = batch_table(b); orders = Order.query.filter_by(batch_id=bid).all()
    free = Picker.query.filter(Picker.status != "tam_nghi").all()
    return render_template("batch_detail.html", b=b, rows=rows, orders=orders, free=free, nsku=sum(len(r["ls"]) for r in rows), nqty=sum(r["qty"] for r in rows))

@app.post("/batch/<int:bid>/<act>")
@need_role("kho")
def batch_act(bid, act):
    b = db.get_or_404(Batch, bid)
    if act == "bat-dau" and b.status == "moi":
        b.status = "dang_lay"; b.started_at = now()
        for o in Order.query.filter_by(batch_id=bid): o.status = "dang_lay_hang"; log(o, f"Bắt đầu lấy hàng ({b.code})")
        for bp in BatchPicker.query.filter_by(batch_id=bid):
            bp.status = "dang_lay"; bp.started_at = now(); db.session.get(Picker, bp.picker_id).status = "dang_picking"
    elif act == "huy" and b.status == "moi":
        for o in Order.query.filter_by(batch_id=bid): o.batch_id = None; log(o, f"Hủy {b.code}, đơn quay lại hàng chờ gom")
        PickLine.query.filter_by(batch_id=bid).delete(); BatchPicker.query.filter_by(batch_id=bid).delete(); b.status = "huy"
    elif act == "doi-picker" and b.status == "moi":
        a, c = request.form.get("from", ""), request.form.get("to", "")
        if a.isdigit() and c.isdigit() and not BatchPicker.query.filter_by(batch_id=bid, picker_id=int(c)).first():
            BatchPicker.query.filter_by(batch_id=bid, picker_id=int(a)).update({"picker_id": int(c)}); PickLine.query.filter_by(batch_id=bid, picker_id=int(a)).update({"picker_id": int(c)})
        else: flash("Picker mới đã có trong Batch hoặc không hợp lệ.")
    else: flash("Thao tác không hợp lệ với trạng thái hiện tại.")
    db.session.commit(); return redirect(url_for("batch_view", bid=bid))

@app.route("/batch/<int:bid>/lo-trinh")
@need_role("kho", "picker")
def batch_route(bid):
    b = db.get_or_404(Batch, bid); fixed = []; q = {}
    for j, bp in enumerate(BatchPicker.query.filter_by(batch_id=bid).order_by(BatchPicker.id)):
        ls = PickLine.query.filter_by(batch_id=bid, picker_id=bp.picker_id).order_by(PickLine.seq).all()
        fixed.append(dict(j=j, name=db.session.get(Picker, bp.picker_id).name, order=[l.sku for l in ls]))
        for l in ls: q[l.sku] = l.qty_need
    return render_template("route.html", items=route_items(), qtys=q, pre=list(q), missing=[], fixed=fixed, title="Lộ trình Batch " + b.code)

def route_items():
    return [dict(sku=p.sku, name=p.name, grp=p.group or "", unit=p.unit or "", row=ps[0], tier=ps[1], bin=ps[2]) for p in Product.query.all() for ps in [pos(p)] if ps]

# ---------- giao diện Picker ----------
def my_picker():
    u = current_user(); pk = Picker.query.filter_by(username=u.username).first()
    if u.role == "admin" and request.args.get("picker", "").isdigit(): pk = db.session.get(Picker, int(request.args["picker"]))
    return pk

@app.route("/lay-hang")
@need_role("picker")
def pick_home():
    pk = my_picker(); items = []
    if pk:
        for bp in BatchPicker.query.filter(BatchPicker.picker_id == pk.id, BatchPicker.status != "xong").all():
            b = db.session.get(Batch, bp.batch_id)
            if b.status in ("moi", "dang_lay"):
                items.append((b, bp, PickLine.query.filter_by(batch_id=b.id, picker_id=pk.id).order_by(PickLine.seq).all()))
    pks = Picker.query.all() if current_user().role == "admin" else []
    return render_template("lay_hang.html", pk=pk, items=items, pks=pks, posof={p.sku: " / ".join(x for x in (p.shelf, p.level, p.bin) if x) for p in Product.query.all()})

@app.post("/lay-hang/<int:lid>/<act>")
@need_role("picker")
def pick_act(lid, act):
    l = db.get_or_404(PickLine, lid); pk = db.session.get(Picker, l.picker_id); b = db.session.get(Batch, l.batch_id)
    if current_user().role != "admin" and pk.username != session.get("username"): abort(403)
    if b.status != "dang_lay": flash("Batch chưa bắt đầu hoặc đã kết thúc."); return redirect(url_for("pick_home"))
    if l.status != "cho": flash("Dòng này đã được xác nhận trước đó."); return redirect(url_for("pick_home"))
    f = request.form; note = f.get("note", "").strip(); q = f.get("qty", "").strip()
    if act == "da-lay": qty = int(q) if q.isdigit() else l.qty_need
    elif act == "thieu": qty = int(q) if q.isdigit() else 0
    elif act == "sai-vi-tri": qty = 0
    else: abort(400)
    if qty < 0 or qty > l.qty_need: flash("Số lượng thực tế không hợp lệ."); return redirect(url_for("pick_home"))
    if (qty < l.qty_need or act == "sai-vi-tri") and not note: flash("Lấy thiếu hoặc báo sai vị trí phải ghi lý do."); return redirect(url_for("pick_home"))
    l.qty_picked = qty; l.note = note; l.done_at = now()
    l.status = "sai_vi_tri" if act == "sai-vi-tri" else ("da_lay" if qty == l.qty_need else "thieu")
    db.session.flush(); after_pick(b, l.picker_id); db.session.commit(); return redirect(url_for("pick_home"))

def after_pick(b, pid):
    bp = BatchPicker.query.filter_by(batch_id=b.id, picker_id=pid).first()
    if PickLine.query.filter_by(batch_id=b.id, picker_id=pid, status="cho").count() == 0:
        bp.status = "xong"; bp.finished_at = now()
        other = BatchPicker.query.join(Batch, Batch.id == BatchPicker.batch_id).filter(BatchPicker.picker_id == pid, BatchPicker.status == "dang_lay", Batch.status == "dang_lay", BatchPicker.id != bp.id).count()
        if not other: db.session.get(Picker, pid).status = "ranh"
    if BatchPicker.query.filter(BatchPicker.batch_id == b.id, BatchPicker.status != "xong").count() == 0:
        b.status = "hoan_thanh_lay"; b.finished_at = now()
        bad = {l.sku for l in PickLine.query.filter_by(batch_id=b.id) if l.status != "da_lay"}
        for o in Order.query.filter_by(batch_id=b.id):
            if {i.sku for i in o.items} & bad: o.status = "van_de"; log(o, f"Picking {b.code} thiếu hàng/sai vị trí, cần xử lý")
            else: o.status = "dang_dong_goi"; log(o, f"Hoàn thành Picking {b.code}, chuyển sang đóng gói")

@app.context_processor
def pick_cards():
    if request.endpoint != "dashboard" or not current_user(): return {}
    el = len(eligible_orders()); minn = int(getset("batch_min", "3") or 3)
    return dict(pick_cards=[("Đơn chờ gom Batch" + (" (đủ để gom)" if el >= minn else f" (cần ≥ {minn})"), el, "/batch", "yellow" if el >= minn else "lav"),
        ("Batch đang lấy hàng", Batch.query.filter_by(status="dang_lay").count(), "/batch", "peach"),
        ("Picker đang rảnh", Picker.query.filter_by(status="ranh").count(), "/picker", "mint")])

# ======================= GỢI Ý TỰ ĐỘNG =======================
def velocity(days):
    rows = db.session.query(IssueLine.sku, func.sum(IssueLine.qty)).join(Issue, Issue.id == IssueLine.issue_id).filter(Issue.reason == "ban_hang", Issue.at >= now() - timedelta(days=days)).group_by(IssueLine.sku).all()
    return {s: q / days for s, q in rows}

@app.route("/goi-y")
@need_role("kho")
def suggestions():
    cover = int(getset("cover_days", "14") or 14); v30 = velocity(30); v60 = velocity(60); out = []; ps = Product.query.all()
    for p in ps:
        v = v30.get(p.sku, 0); a = avail(p); mn = p.min_qty or 0
        low = mn > 0 and (p.stock or 0) <= mn
        if low or (v > 0 and a / v < cover):
            if v > 0: n = max(1, math.ceil(v * cover + mn - a)); why = f"Bán trung bình {v:.2f}/ngày (30 ngày qua), khả dụng {a}, tối thiểu {mn}. Nhập đủ bán {cover} ngày."
            else: n = max(1, (p.max_qty or mn * 2) - (p.stock or 0)); why = f"Tồn {p.stock or 0} thấp hơn mức tối thiểu {mn}; chưa có dữ liệu bán nên dùng mức tối đa/gấp đôi tối thiểu."
            if p.max_qty: n = max(1, min(n, p.max_qty - (p.stock or 0))) if p.max_qty > (p.stock or 0) else n
            out.append(dict(t="Nên nhập thêm", sku=p.sku, title=f"{p.sku} · {p.name}: nhập khoảng {n}", why=why, link=f"/nhap-kho?sku={p.sku}&qty={n}"))
        if v > 0 and a / v < 7: out.append(dict(t="Bán nhanh, tồn thấp", sku=p.sku, title=f"{p.sku} · {p.name} chỉ đủ bán {a / v:.1f} ngày", why=f"Bán {v:.2f}/ngày, khả dụng {a}.", link=""))
    for sku in {l.sku for l in Lot.query.filter(Lot.qty_left > 0, Lot.received_at > datetime(2001, 1, 1))}:
        old = db.session.query(func.min(Lot.received_at)).filter(Lot.sku == sku, Lot.qty_left > 0, Lot.received_at > datetime(2001, 1, 1)).scalar()
        if old and (now() - old).days > 60 and v60.get(sku, 0) == 0:
            out.append(dict(t="Tồn lâu, ít bán", sku=sku, title=f"{sku}: lô cũ nhất nhập {old:%d/%m/%Y} ({(now() - old).days} ngày)", why="Không có đơn bán nào trong 60 ngày qua. Cân nhắc khuyến mãi hoặc ngừng nhập.", link=""))
    for p in ps:
        lots = Lot.query.filter(Lot.sku == p.sku, Lot.qty_left > 0).order_by(Lot.received_at, Lot.id).all()
        if len(lots) >= 2: out.append(dict(t="Ưu tiên xuất FIFO", sku=p.sku, title=f"{p.sku}: xuất lô {lots[0].lot_code} trước", why=f"Có {len(lots)} lô; lô {lots[0].lot_code} nhập sớm nhất ({lots[0].received_at:%d/%m/%Y}), còn {lots[0].qty_left}.", link=""))
    g, fs = free_slots()
    for sku, vv in sorted(v30.items(), key=lambda x: -x[1])[:5]:
        p = Product.query.filter_by(sku=sku).first(); cur = pos(p) if p else None
        if not cur or not fs: continue
        best = min(fs, key=lambda s: g.d(g.SI, g.cell(s))); dc = g.d(g.SI, g.cell(cur)); db_ = g.d(g.SI, g.cell(best))
        if db_ < dc - 3: out.append(dict(t="Chuyển vị trí", sku=sku, title=f"{sku} · {p.name}: chuyển tới {fmtpos(best)}", why=f"Bán {vv:.2f}/ngày nhưng đang cách cửa vào {dc:.1f} m; ô trống gần cửa chỉ cách {db_:.1f} m.", link=""))
    return render_template("goi_y.html", out=out, cover=cover)

@app.post("/goi-y/cau-hinh")
@need_role("admin")
def sug_cfg():
    v = request.form.get("cover", "14")
    if v.isdigit() and int(v) >= 1: setset("cover_days", v); db.session.commit()
    return redirect(url_for("suggestions"))

# ======================= BÁO CÁO =======================
def pdate(s, d):
    try: return datetime.strptime(s, "%Y-%m-%d")
    except (ValueError, TypeError): return d

@app.route("/bao-cao")
@need_role("kho")
def report():
    a = request.args; d1 = pdate(a.get("tu"), now() - timedelta(days=30)).replace(hour=0, minute=0, second=0); d2 = pdate(a.get("den"), now()).replace(hour=0, minute=0, second=0) + timedelta(days=1)
    sku = a.get("sku", "").strip(); pid = a.get("picker", "")
    mv = StockMove.query.filter(StockMove.at >= d1, StockMove.at < d2)
    if sku: mv = mv.filter(StockMove.sku == sku)
    days = {}
    for m in mv:
        x = days.setdefault(m.at.strftime("%Y-%m-%d"), [0, 0])
        if m.qty > 0: x[0] += m.qty
        else: x[1] += -m.qty
    sold = db.session.query(IssueLine.sku, func.sum(IssueLine.qty)).join(Issue, Issue.id == IssueLine.issue_id).filter(Issue.reason == "ban_hang", Issue.at >= d1, Issue.at < d2)
    if sku: sold = sold.filter(IssueLine.sku == sku)
    sold = sold.group_by(IssueLine.sku).order_by(func.sum(IssueLine.qty).desc()).limit(10).all()
    old = db.session.query(Lot.sku, func.min(Lot.received_at), func.sum(Lot.qty_left)).filter(Lot.qty_left > 0, Lot.received_at > datetime(2001, 1, 1)).group_by(Lot.sku).order_by(func.min(Lot.received_at)).limit(10).all()
    perf = []
    for pk in Picker.query:
        if pid and str(pk.id) != pid: continue
        bps = BatchPicker.query.filter(BatchPicker.picker_id == pk.id, BatchPicker.status == "xong", BatchPicker.finished_at >= d1, BatchPicker.finished_at < d2).all()
        ls = PickLine.query.filter(PickLine.picker_id == pk.id, PickLine.done_at >= d1, PickLine.done_at < d2).all()
        if sku: ls = [l for l in ls if l.sku == sku]
        tm = [(x.finished_at - x.started_at).total_seconds() for x in bps if x.started_at and x.finished_at]; bad = sum(1 for l in ls if l.status != "da_lay")
        perf.append(dict(name=f"{pk.code} · {pk.name}", batches=len(bps), lines=len(ls), qty=sum(l.qty_picked or 0 for l in ls),
                         avg=(sum(tm) / len(tm) / 60) if tm else None, dist=(sum(x.distance for x in bps) / len(bps)) if bps else None, rate=(bad / len(ls) * 100) if ls else None))
    bs = []
    for b in Batch.query.filter(Batch.created_at >= d1, Batch.created_at < d2).order_by(Batch.id.desc()).limit(30):
        os_ = Order.query.filter_by(batch_id=b.id).all(); bs.append((b.code, b.status, len(os_), sum(1 for o in os_ if o.status in ("da_xuat_kho", "hoan_thanh"))))
    return render_template("bao_cao.html", a=a, d1=d1, d2=d2 - timedelta(days=1), daily=sorted(days.items(), reverse=True), sold=sold, old=old, perf=perf, bs=bs, pickers=Picker.query.all(), now=now())

# ======================= ZALO BOT + APPSHEET + TÍCH HỢP KHÁC =======================
def zalo_call(method, payload):
    tok = os.environ.get("ZALO_BOT_TOKEN")
    if not tok: return False, "Chưa đặt biến môi trường ZALO_BOT_TOKEN"
    req = urllib.request.Request(f"https://bot-api.zaloplatforms.com/bot{tok}/{method}", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return True, r.read().decode()[:500]
    except Exception as e: return False, str(e).replace(tok, "***")[:300]

def bot_order(chat, name, rows, text, o=None):
    ag = {}
    for r in rows: ag[r["cands"][0]] = ag.get(r["cands"][0], 0) + r["qty"]
    items = [OrderItem(sku=p.sku, name=p.name, qty=q) for p, q in ag.items()]
    if o: o.items = items; db.session.flush(); OrderLog_add(o, "Khách sửa đơn qua Zalo, bot cập nhật lại")
    else:
        o = Order(customer=name, source="Zalo (bot tự động)", raw_text=text, zalo_chat_id=chat, zstage="confirm", owner="bot", items=items)
        db.session.add(o); db.session.flush(); o.code = f"DH{now():%Y%m%d}{o.id:04d}"; OrderLog_add(o, "Bot Zalo tạo đơn nháp, chờ khách xác nhận")
    return o
def OrderLog_add(o, t): db.session.add(OrderLog(order=o, by="bot", action=t))

def zalo_handle(chat, text, name):
    t = norm(text)
    o = Order.query.filter(Order.zalo_chat_id == chat, Order.zstage.in_(("confirm", "info"))).order_by(Order.id.desc()).first()
    if o and o.zstage == "confirm" and t in ("ok", "dung", "dung roi", "xac nhan", "dong y", "oke"):
        o.zstage = "info"; OrderLog_add(o, "Khách xác nhận nội dung đơn qua Zalo"); db.session.commit()
        return "Cảm ơn bạn! Vui lòng gửi thông tin giao hàng theo mẫu:\nTên người nhận - Số điện thoại - Địa chỉ - Ghi chú (nếu có)"
    if o and o.zstage == "info":
        ph = re.search(r"(?:\+?84|0)\d{9}", re.sub(r"[ .]", "", text)); parts = [x.strip() for x in re.split(r"\s*(?:-|\n)\s*", text) if x.strip()]
        if not ph or len(parts) < 3: return "Mình chưa đọc đủ thông tin. Bạn gửi lại theo mẫu: Tên người nhận - Số điện thoại - Địa chỉ - Ghi chú."
        o.customer, o.phone, o.address = parts[0], ph.group(), parts[2]; o.note = parts[3] if len(parts) > 3 else None
        short = reserve(o); o.zstage = "done"
        if short: OrderLog_add(o, "Đủ thông tin nhưng thiếu hàng: " + "; ".join(short)); db.session.commit(); return f"Đã ghi nhận đơn {o.code}. Hiện có sản phẩm tạm hết hàng, shop sẽ liên hệ bạn sớm."
        o.status = "da_xac_nhan"; OrderLog_add(o, "Khách gửi đủ thông tin qua Zalo, đơn chính thức, đã giữ hàng"); db.session.commit()
        return f"Shop đã tạo đơn {o.code} cho bạn. Cảm ơn bạn đã đặt hàng!"
    rows = parse_message(text)
    bad = [r for r in rows if r["state"] != "ok" or r["qty"] is None]
    if not rows: return "Bạn gửi giúp mình tên sản phẩm và số lượng, ví dụ: 2 gói Gạo ST25 túi 5 kg, 1 Mè trắng 200 g."
    if bad:
        return "Mình chưa chắc các dòng sau, bạn nói rõ giúp mình nhé:\n" + "\n".join(f"- {r['text']}: " + ("không tìm thấy sản phẩm" if r["state"] == "khong_thay" else ("có nhiều sản phẩm giống nhau, bạn gửi tên đầy đủ" if r["state"] == "trung" else "thiếu số lượng")) for r in bad)
    o = bot_order(chat, name, rows, text, o if o and o.zstage == "confirm" else None); db.session.commit()
    return "Shop đã ghi nhận đơn hàng của bạn:\n" + "\n".join(f"- {i.name}: {i.qty}" for i in o.items) + "\n\nBạn vui lòng kiểm tra lại. Nếu thông tin chính xác, vui lòng trả lời ĐÚNG hoặc OK. Nếu cần thay đổi, hãy gửi nội dung cần chỉnh sửa."

@app.post("/zalo/webhook")
def zalo_webhook():
    sec = os.environ.get("ZALO_WEBHOOK_SECRET")
    if not sec or not hmac.compare_digest(request.headers.get("X-Bot-Api-Secret-Token", ""), sec): abort(403)
    data = request.get_json(silent=True) or {}; msg = (data.get("result") or data).get("message") or {}
    chat = (msg.get("chat") or {}).get("id"); txt = (msg.get("text") or "").strip()
    if not chat or not txt: return jsonify(ok=True)
    try: reply = zalo_handle(str(chat), txt, (msg.get("from") or {}).get("display_name"))
    except Exception as e: db.session.rollback(); ilog("zalo", False, f"Lỗi xử lý: {e}"); db.session.commit(); return jsonify(ok=True)
    ok, det = zalo_call("sendMessage", {"chat_id": chat, "text": reply}); ilog("zalo", ok, ("Đã trả lời khách" if ok else "Không gửi được tin trả lời: " + det)); db.session.commit()
    return jsonify(ok=True)

AS_COLS = dict(as_c_code="Mã đơn", as_c_cust="Khách hàng", as_c_phone="SĐT", as_c_addr="Địa chỉ", as_c_sku="SKU", as_c_qty="Số lượng")

@app.route("/tich-hop")
@need_role("admin")
def integrations():
    s = {k: getset(k, d) for k, d in AS_COLS.items()}; s["as_app_id"] = getset("as_app_id", os.environ.get("APPSHEET_APP_ID", "")); s["as_table"] = getset("as_table", "")
    return render_template("tich_hop.html", s=s, zalo_tok=bool(os.environ.get("ZALO_BOT_TOKEN")), zalo_sec=bool(os.environ.get("ZALO_WEBHOOK_SECRET")), as_key=bool(os.environ.get("APPSHEET_ACCESS_KEY")),
                           hook=url_for("zalo_webhook", _external=True), ints=Integration.query.all(), logs=IntegrationLog.query.order_by(IntegrationLog.id.desc()).limit(30).all())

@app.post("/tich-hop/zalo/<act>")
@need_role("admin")
def zalo_admin(act):
    if act == "kiem-tra": ok, d = zalo_call("getMe", {})
    elif act == "dang-ky": ok, d = zalo_call("setWebhook", {"url": url_for("zalo_webhook", _external=True, _scheme="https"), "secret_token": os.environ.get("ZALO_WEBHOOK_SECRET", "")})
    else: abort(404)
    ilog("zalo", ok, d); db.session.commit(); flash(("Thành công: " if ok else "Lỗi: ") + d[:200]); return redirect(url_for("integrations"))

@app.post("/tich-hop/appsheet/luu")
@need_role("admin")
def as_save():
    for k in list(AS_COLS) + ["as_app_id", "as_table"]: setset(k, request.form.get(k, "").strip())
    db.session.commit(); flash("Đã lưu cấu hình AppSheet (khóa truy cập chỉ đặt qua biến môi trường)."); return redirect(url_for("integrations"))

@app.post("/tich-hop/appsheet/dong-bo")
@need_role("admin")
def as_sync():
    app_id = getset("as_app_id"); key = os.environ.get("APPSHEET_ACCESS_KEY"); table = getset("as_table")
    if not (app_id and key and table): flash("Cần nhập App ID, tên bảng và đặt APPSHEET_ACCESS_KEY."); return redirect(url_for("integrations"))
    req = urllib.request.Request(f"https://api.appsheet.com/api/v2/apps/{app_id}/tables/{quote(table)}/Action", data=json.dumps({"Action": "Find", "Properties": {"Locale": "vi-VN"}, "Rows": []}).encode(),
                                 headers={"Content-Type": "application/json", "ApplicationAccessKey": key})
    try:
        with urllib.request.urlopen(req, timeout=20) as r: rows = json.loads(r.read().decode() or "[]")
    except Exception as e: ilog("appsheet", False, str(e).replace(key, "***")); db.session.commit(); flash("Không kết nối được AppSheet: " + str(e).replace(key, "***")[:150]); return redirect(url_for("integrations"))
    c = {k: getset(k, d) for k, d in AS_COLS.items()}; by = {}
    for r in rows: by.setdefault(str(r.get(c["as_c_code"], "")).strip(), []).append(r)
    made = skipped = bad = 0
    for code, rs in by.items():
        if not code: continue
        if Order.query.filter_by(ext_id="AS:" + code).first(): skipped += 1; continue
        items = []; ok = True
        for r in rs:
            p = Product.query.filter_by(sku=str(r.get(c["as_c_sku"], "")).strip()).first(); q = num(str(r.get(c["as_c_qty"], "")))
            if not p or q <= 0: ok = False; break
            items.append(OrderItem(sku=p.sku, name=p.name, qty=int(q)))
        if not ok: bad += 1; ilog("appsheet", False, f"Đơn {code}: SKU không tồn tại hoặc số lượng sai"); continue
        r0 = rs[0]; o = Order(customer=r0.get(c["as_c_cust"]), phone=str(r0.get(c["as_c_phone"], "")), address=r0.get(c["as_c_addr"]), source="AppSheet", ext_id="AS:" + code, owner=uname(), items=items)
        db.session.add(o); db.session.flush(); o.code = f"DH{now():%Y%m%d}{o.id:04d}"; log(o, f"Nhập từ AppSheet (mã gốc {code})"); made += 1
    ilog("appsheet", True, f"Đồng bộ: tạo {made}, bỏ qua trùng {skipped}, lỗi {bad}"); db.session.commit()
    flash(f"AppSheet: tạo {made} đơn mới, bỏ qua {skipped} đơn trùng, {bad} đơn lỗi."); return redirect(url_for("integrations"))

@app.post("/tich-hop/them")
@need_role("admin")
def int_add():
    n = request.form.get("name", "").strip().lower()
    if n and re.fullmatch(r"[a-z0-9_]+", n) and not Integration.query.filter_by(name=n).first():
        db.session.add(Integration(name=n, kind=request.form.get("kind"), note=request.form.get("note"))); db.session.commit()
    else: flash("Tên chỉ gồm chữ thường không dấu, số, gạch dưới, và chưa được dùng.")
    return redirect(url_for("integrations"))

@app.post("/hook/<name>")
def generic_hook(name):
    i = Integration.query.filter_by(name=name, enabled=True).first(); sec = os.environ.get("HOOK_" + name.upper() + "_SECRET")
    if not i or not sec or not hmac.compare_digest(request.headers.get("X-Hook-Secret", ""), sec): abort(403)
    ilog("hook:" + name, True, request.get_data(as_text=True)); db.session.commit(); return jsonify(ok=True)
