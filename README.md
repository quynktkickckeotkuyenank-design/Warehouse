# Warehouse (Squishy) - bản lõi v1
Chạy thử: `pip install -r requirements.txt` rồi `ADMIN_PASSWORD=matkhau123 SECRET_KEY=chuoi-ngau-nhien python app.py`
PythonAnywhere: đặt SECRET_KEY, ADMIN_PASSWORD trong file WSGI (os.environ[...] trước dòng import) rồi `from app import app as application`.
Đăng nhập lần đầu: admin / ADMIN_PASSWORD. Dữ liệu: warehouse.db (tự tạo, không đưa lên GitHub).
