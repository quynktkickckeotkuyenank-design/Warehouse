# Smart Warehouse

Flask + SQLite. Giao diện tiếng Việt, thanh tác vụ bên trái: Đơn hàng, Lộ trình, Hội thoại Zalo, KPI, Sản phẩm & kệ, Tích hợp.

## Chạy thử trên máy
    pip install -r requirements.txt
    set WMS_PASSWORD=matkhauquanly   (Windows)  |  export WMS_PASSWORD=...
    set WMS_STAFF_PASSWORD=matkhaunhanvien
    python app.py          -> mở http://localhost:5000

Mặc định (nếu chưa đặt biến môi trường): quản lý `admin123`, nhân viên `nhanvien123`. ĐỔI NGAY khi chạy thật.

## Đưa lên PythonAnywhere (gei021107)
1. Upload code (git pull từ repo Warehouse) vào ~/Warehouse (giữ nguyên thư mục static/).
2. Tab Web -> sửa file WSGI:
       import sys, os
       sys.path.insert(0, '/home/gei021107/Warehouse')
       os.environ['WMS_PASSWORD'] = 'matkhauquanly'
       os.environ['WMS_STAFF_PASSWORD'] = 'matkhaunhanvien'
       os.environ['WMS_SECRET'] = 'chuoi-ngau-nhien-dai'
       from app import app as application
3. Bấm Reload. Vào Tích hợp -> nhập Bot Token Zalo -> Kiểm tra kết nối.
4. Webhook: nhập Secret Token (8-256 ký tự) -> chọn "Webhook" -> Đăng ký webhook.
   URL: https://gei021107.pythonanywhere.com/api/zalo/webhook
   Lưu ý: gửi tin ra Zalo và gọi AppSheet là kết nối đi ra; tài khoản PythonAnywhere miễn phí chỉ cho
   các domain trong danh sách cho phép, nên có thể cần nâng cấp gói hoặc kiểm tra domain
   bot-api.zaloplatforms.com và api.appsheet.com.

## Hai tính năng mới
- **Lộ trình → Kho 3D:** bấm "Tối ưu lộ trình", picker 3D đi bộ từ cửa VÀO qua từng điểm lấy tới cửa RA (dừng ở mỗi điểm, ô hàng sáng lên, tầng cao dừng lâu hơn). Có phát/tạm dừng, tốc độ 1×/2×/4×, 3 góc camera, chuyển sang bản đồ 2D. Cần mạng để tải thư viện three.js từ cdnjs.
- **Nhập / Xuất kho (FIFO · FEFO):** nhập kho tạo lô (mã lô, hạn sử dụng, ngày nhập); xuất theo đơn và xuất thủ công tự chọn lô theo FIFO hoặc FEFO (đổi ngay trên trang); lô hết hạn không bị xuất, có nút Xuất hủy; có cảnh báo sắp hết hạn, tồn theo lô và lịch sử nhập/xuất.

## Dữ liệu
Toàn bộ nằm trong smart_warehouse.db. Không có dữ liệu giả; nút "Nạp 18 SP mẫu" chỉ chạy khi bạn bấm và kho đang trống.
