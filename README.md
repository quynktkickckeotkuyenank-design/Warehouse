# Squishy · Quản lý kho và đơn hàng (WMS)

## Cập nhật lên PythonAnywhere (không mất dữ liệu)
1. Sao lưu: tải về tệp CSDL `instance/wms_test.db` (hoặc tệp CSDL đang dùng) và tệp WSGI.
2. Chép đè các tệp mới vào thư mục code (giữ nguyên thư mục `instance`).
3. Tab Web bấm **Reload**. Lần chạy đầu tự thêm bảng và cột mới, dữ liệu cũ giữ nguyên.

## Biến môi trường (đặt trong tệp WSGI, KHÔNG đưa lên GitHub)
    os.environ['WMS_SECRET_KEY']       = '...chuỗi dài ngẫu nhiên...'
    os.environ['ZALO_BOT_TOKEN']       = '...mã bot Zalo...'
    os.environ['ZALO_WEBHOOK_SECRET']  = '...chuỗi bí mật tự đặt, 8-256 ký tự...'
    os.environ['APPSHEET_ACCESS_KEY']  = '...khóa AppSheet...'

## Luồng hoạt động
Đơn chờ xác nhận → khách xác nhận (giữ hàng) → gom Batch → Picker lấy hàng → đóng gói → phiếu xuất kho (trừ tồn theo lô FIFO) → hoàn thành.
