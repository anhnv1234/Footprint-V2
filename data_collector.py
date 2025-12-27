# -*- coding: utf-8 -*-
# FILE: data_collector.py
# Cỗ máy hút-nén-bắn dữ liệu Binance (Real-time Engine)
# PHIÊN BẢN V26.1 (FULL): Fix lỗi thư viện mới, giữ nguyên logic lưu file lịch sử.

import asyncio
import websockets
import json
from binance import AsyncClient, BinanceSocketManager
import pandas as pd
from datetime import datetime, timedelta, timezone
import os
import sys
import aiohttp

# ==============================================================================
# CẤU HÌNH (CONFIG)
# ==============================================================================
CONFIG = {
    # --- Cài đặt chung ---
    'symbol': 'BTCUSDT',
    'days_of_history': 1,  # Số ngày lịch sử trade để tải về (cho file parquet khởi tạo)
    
    # --- Cài đặt lưu file (chỉ áp dụng cho trades) ---
    'parquet_file': 'btcusdt_aggtrades.parquet',
    'save_interval_seconds': 10, # Cứ 10 giây lưu buffer trade xuống file
    
    # --- Cài đặt máy chủ Websocket (để bắn data ra) ---
    'server_host': 'localhost',
    'server_port': 8765,
    
    # --- Cài đặt Depth (Sổ lệnh) ---
    'depth_level': BinanceSocketManager.WEBSOCKET_DEPTH_20, # Lấy Top 20 giá mỗi bên
    'depth_interval': 100 # Tốc độ cập nhật 100ms
}

# Biến toàn cục
trade_buffer = []
connected_clients = set()
last_100_trades = []

# ==============================================================================
# HÀM LOGGING
# ==============================================================================
def print_log(message):
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"[{timestamp}] [COLLECTOR] {message}")

# ==============================================================================
# QUẢN LÝ FILE LỊCH SỬ (PARQUET)
# ==============================================================================
async def manage_history():
    """Tải và quản lý file lịch sử trade (để khởi động nhanh nếu cần)."""
    if not os.path.exists(CONFIG['parquet_file']):
        print_log(f"Chưa có file {CONFIG['parquet_file']}, đang khởi tạo file rỗng...")
        # Tạo DataFrame rỗng có cấu trúc chuẩn
        df = pd.DataFrame(columns=['a', 'p', 'q', 'f', 'l', 'T', 'm', 'M'])
        # Lưu file parquet với engine pyarrow và nén snappy
        try:
            df.to_parquet(CONFIG['parquet_file'], engine='pyarrow', compression='snappy')
            print_log(f"Đã tạo file {CONFIG['parquet_file']} mới.")
        except Exception as e:
            print_log(f"Lỗi tạo file Parquet: {e}. Vui lòng cài: pip install pyarrow fastparquet")
    else:
        print_log(f"Đã tìm thấy file {CONFIG['parquet_file']}.")

async def save_buffer_periodically():
    """Lưu buffer trade xuống đĩa định kỳ (Logic đầy đủ)."""
    global trade_buffer
    while True:
        await asyncio.sleep(CONFIG['save_interval_seconds'])
        if trade_buffer:
            try:
                # Chuyển buffer thành DataFrame
                temp_df = pd.DataFrame(trade_buffer)
                
                if os.path.exists(CONFIG['parquet_file']):
                    try:
                        # Đọc file cũ lên
                        existing_df = pd.read_parquet(CONFIG['parquet_file'])
                        # Nối data mới vào
                        combined_df = pd.concat([existing_df, temp_df])
                        # Xóa trùng lặp dựa trên ID trade ('a')
                        combined_df = combined_df.drop_duplicates(subset=['a'])
                        
                        # Chỉ giữ lại data trong khoảng thời gian quy định (ví dụ 1 ngày)
                        cutoff_time = int((datetime.now() - timedelta(days=CONFIG['days_of_history'])).timestamp() * 1000)
                        combined_df = combined_df[combined_df['T'] > cutoff_time]
                        
                        # Ghi đè lại file
                        combined_df.to_parquet(CONFIG['parquet_file'], engine='pyarrow', compression='snappy')
                    except Exception as read_err:
                        print_log(f"File Parquet lỗi, ghi đè mới: {read_err}")
                        temp_df.to_parquet(CONFIG['parquet_file'], engine='pyarrow', compression='snappy')
                else:
                    temp_df.to_parquet(CONFIG['parquet_file'], engine='pyarrow', compression='snappy')
                
                # Xóa buffer sau khi lưu thành công
                trade_buffer = [] 
                # print_log("Đã lưu buffer xuống ổ cứng.") 
            except Exception as e:
                print_log(f"Lỗi quá trình lưu file: {e}")

# ==============================================================================
# WEBSOCKET SERVER (BẮN DATA CHO BACKEND)
# ==============================================================================
async def register_client(websocket):
    """Quản lý kết nối từ Backend."""
    connected_clients.add(websocket)
    print_log(f"Backend đã kết nối! (Tổng client: {len(connected_clients)})")
    try:
        # Gửi ngay 100 trade cuối để backend vẽ chart ngay lập tức
        if last_100_trades:
            # Gửi từng trade một để backend dễ xử lý
            for trade in last_100_trades:
                await websocket.send(json.dumps({'type': 'trade', 'data': trade}))
        
        # Giữ kết nối mở
        await websocket.wait_closed()
    finally:
        connected_clients.remove(websocket)
        print_log(f"Backend đã ngắt kết nối. (Tổng client: {len(connected_clients)})")

async def broadcast(message):
    """Gửi tin nhắn tới tất cả client (Backend)."""
    if connected_clients:
        # Tạo danh sách các coroutine gửi tin nhắn
        tasks = [client.send(message) for client in connected_clients]
        # Chạy đồng thời và bỏ qua lỗi nếu có client bị ngắt đột ngột
        await asyncio.gather(*tasks, return_exceptions=True)

# ==============================================================================
# BINANCE STREAMS (CẬP NHẬT MỚI NHẤT)
# ==============================================================================
async def start_trade_stream(client):
    """Lắng nghe luồng Aggregated Trades."""
    bm = BinanceSocketManager(client)
    ts = bm.aggtrade_socket(CONFIG['symbol'])
    
    # Sử dụng context manager (async with) - Cách mới
    async with ts as tscm:
        while True:
            res = await tscm.recv()
            if res:
                # Format data chuẩn
                trade_data = {
                    'e': res['e'], 'E': res['E'], 's': res['s'], 'a': res['a'],
                    'p': res['p'], 'q': res['q'], 'f': res['f'], 'l': res['l'],
                    'T': res['T'], 'm': res['m'], 'M': res['M']
                }
                
                # 1. Thêm vào buffer lưu file
                trade_buffer.append(trade_data)
                
                # 2. Cập nhật list trade khởi tạo nhanh
                global last_100_trades
                last_100_trades.append(trade_data)
                if len(last_100_trades) > 200: 
                    last_100_trades.pop(0)

                # 3. Bắn ngay cho Backend
                msg = json.dumps({'type': 'trade', 'data': trade_data})
                await broadcast(msg)

async def start_depth_stream(client):
    """Lắng nghe luồng Depth (Order Book)."""
    bm = BinanceSocketManager(client)
    
    # CÁCH FIX LỖI: Dùng bm.depth_socket() và async with
    # depth=20, interval mặc định 100ms hoặc 1000ms tùy sàn
    ds = bm.depth_socket(CONFIG['symbol'], depth=CONFIG['depth_level'])

    async with ds as dscm:
        while True:
            res = await dscm.recv()
            if res:
                await process_depth_message(res)

async def process_depth_message(msg):
    """Xử lý tin nhắn Depth và chuẩn hóa format."""
    # Kiểm tra format msg (đôi khi binance trả về khóa tắt 'b', 'a' hoặc đầy đủ 'bids', 'asks')
    bids = []
    asks = []
    
    if 'bids' in msg: bids = msg['bids']
    elif 'b' in msg: bids = msg['b']
        
    if 'asks' in msg: asks = msg['asks']
    elif 'a' in msg: asks = msg['a']
        
    if bids and asks:
        payload = {
            'type': 'liquidity_raw',
            'timestamp': int(datetime.now().timestamp() * 1000),
            'bids': bids,
            'asks': asks
        }
        await broadcast(json.dumps(payload))

# ==============================================================================
# MAIN ENTRY
# ==============================================================================
async def main():
    print_log(f"Khởi động Data Collector (FULL VERSION) cho {CONFIG['symbol']}...")
    
    # BƯỚC 1: Xử lý file lịch sử
    await manage_history()
    
    # Tải lại 100 trade cuối từ file parquet để có data khởi động (Warm-up)
    try:
        if os.path.exists(CONFIG['parquet_file']):
            df = pd.read_parquet(CONFIG['parquet_file'])
            if not df.empty:
                df = df.sort_values(by='T', ascending=False).head(100)
                global last_100_trades
                last_100_trades = df.to_dict('records')
                last_100_trades.reverse() # Đảo lại để trade cũ nhất lên đầu
                print_log(f"Đã tải {len(last_100_trades)} giao dịch cuối cùng từ file để warm-up.")
    except Exception as e: 
        print_log(f"Warning: Không đọc được file lịch sử ({e}), sẽ bắt đầu mới.")

    # BƯỚC 2: Khởi động Binance Client
    binance_client = await AsyncClient.create()
    
    try:
        # BƯỚC 3: Khởi động Server bắn tin (Websocket Server)
        server = await websockets.serve(register_client, CONFIG['server_host'], CONFIG['server_port'])
        print_log(f"WEBSOCKET SERVER ONLINE tại ws://{CONFIG['server_host']}:{CONFIG['server_port']}")
        
        # BƯỚC 4: Chạy song song các tác vụ
        # - Stream Trade
        # - Stream Depth
        # - Save File định kỳ
        # - Server Keep-alive
        await asyncio.gather(
            start_trade_stream(binance_client),
            start_depth_stream(binance_client),
            save_buffer_periodically(),
            server.wait_closed() # Giữ server chạy mãi mãi
        )
        
    except Exception as e:
        print_log(f"LỖI FATAL: {e}")
        # Chờ 5s rồi thử lại (Cơ chế auto-restart đơn giản)
        await asyncio.sleep(5)
    finally:
        await binance_client.close_connection()
        print_log("Đã đóng kết nối Binance.")

if __name__ == "__main__":
    try:
        # Fix lỗi Event Loop trên Windows nếu có
        if sys.platform == 'win32':
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(main())
    except KeyboardInterrupt:
        print_log("Đại ca đã bấm Ctrl+C. Dừng chương trình.")