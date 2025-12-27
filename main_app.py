# -*- coding: utf-8 -*-
# FILE: main_app.py
# Khối khởi động ứng dụng: Khởi chạy Backend và Frontend.
# Update: Tích hợp luồng Backend xử lý lịch sử & Database DuckDB

import sys
import threading
import time
import os

# Import từ các file đã tách
try:
    # Kiểm tra xem các file thành phần có tồn tại không
    required_files = ['frontend_ui.py', 'backend_processor.py']
    missing_files = [f for f in required_files if not os.path.exists(f)]
    
    if missing_files:
        print(f"LỖI: Thiếu các file sau: {', '.join(missing_files)}")
        print("Đại ca vui lòng đảm bảo tất cả các file nằm cùng một thư mục.")
        sys.exit()

    from frontend_ui import MainWindow
    from backend_processor import run_backend_in_thread, db_queue, db_thread
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QIcon

except ImportError as e:
    print(f"LỖI IMPORT: {e}")
    print("Đại ca kiểm tra lại xem đã cài đủ thư viện chưa (PySide6, websockets, pandas, duckdb, v.v.)")
    sys.exit()

def main():
    """Hàm main khởi động toàn bộ hệ thống."""
    
    # 1. Khởi động backend server (asyncio + CSDL) trong một luồng (thread) riêng
    # Backend sẽ chạy song song với giao diện, chịu trách nhiệm xử lý data nặng.
    print("----------------------------------------------------")
    print("   KHỞI ĐỘNG HỆ THỐNG FOOTPRINT CHART V26.0")
    print("   Time Travel Edition - Made for Đại Ca Đẹp Trai")
    print("----------------------------------------------------")
    
    print("[SYSTEM] Đang khởi tạo luồng Backend (Processor & Database)...")
    # daemon=True để khi tắt app chính, luồng này cũng tự tắt theo
    backend_thread = threading.Thread(target=run_backend_in_thread, daemon=True)
    backend_thread.start()
    
    # Cho backend một chút thời gian để khởi động server websocket 
    # (tránh trường hợp frontend connect vào khi server chưa lên kịp)
    print("[SYSTEM] Đợi Backend khởi động...")
    time.sleep(1.5) 
    
    # 2. Khởi động ứng dụng PySide6 (Frontend) trên luồng chính (Main Thread)
    # Giao diện bắt buộc phải chạy trên luồng chính của hệ điều hành.
    print("[SYSTEM] Đang khởi động giao diện đồ họa (GUI)...")
    app = QApplication(sys.argv)
    app.setApplicationName("Footprint Chart Pro")
    
    # Truyền tham chiếu db_queue và db_thread cho MainWindow 
    # Để khi tắt cửa sổ, nó có thể ra lệnh tắt database an toàn.
    window = MainWindow(db_queue, db_thread) 
    window.show()
    
    print("[SYSTEM] Hệ thống đã sẵn sàng chiến đấu!")
    
    # Bắt đầu vòng lặp sự kiện của giao diện
    sys.exit(app.exec())

if __name__ == "__main__":
    main()