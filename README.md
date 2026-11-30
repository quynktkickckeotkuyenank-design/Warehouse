# Quản lý kho và đơn hàng - bản khởi đầu

## Chạy thử trên máy (KHÔNG đụng website đang chạy)
    pip install -r requirements.txt
    export WMS_SECRET_KEY="chuoi-bi-mat-dai-ngau-nhien"
    flask --app app create-admin
    flask --app app run

Dữ liệu nằm trong tệp riêng `instance/wms_test.db`. Bảng đều có tiền tố `wms_` nên không trùng bảng cũ.

## Trước khi đưa lên PythonAnywhere
1. Sao lưu mã nguồn (git commit/tag) và tải về toàn bộ tệp CSDL, thư mục ảnh.
2. Tạo web app thử nghiệm riêng (domain phụ), kiểm tra xong mới ghép vào site chính.
3. Đặt `WMS_SECRET_KEY` trong tệp WSGI hoặc biến môi trường, không ghi vào mã nguồn.
4. Khôi phục: quay lại tag git trước đó và chép lại tệp CSDL đã sao lưu.

## Chưa làm (cần dữ liệu của bạn)
Nối CSDL sản phẩm cũ, đồng bộ AppSheet, nhập/xuất kho theo lô FIFO/FEFO, giữ hàng cho đơn (xử lý khi hủy đơn),
lộ trình, 3D, giao diện picker, báo cáo Excel/CSV.

## Cập nhật: đã tích hợp lộ trình
- Mục "Lộ trình lấy hàng" (/lo-trinh) và nút "🧭 Lộ trình lấy hàng" trong chi tiết đơn (chỉ với đơn đã xác nhận).
- Kho hàng > "Nạp 18 mặt hàng mẫu" hoặc "Nhập CSV" từ Google Sheets. Vị trí lấy từ cột Hàng/Tầng/Vị trí của từng sản phẩm.
