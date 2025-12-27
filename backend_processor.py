# -*- coding: utf-8 -*-
# FILE: backend_processor.py
# Chứa toàn bộ logic xử lý dữ liệu: Websocket, DuckDB, Load History (Time Travel).

# --- Imports cần thiết ---
import sys
import json
import os
from collections import deque, defaultdict
from datetime import datetime, timedelta, timezone 
import threading 
import time 
import queue 

import asyncio
import websockets
import pandas as pd
import aiohttp 

# <<<< MỚI: Import CSDL >>>>
try:
    import duckdb
except ImportError:
    print("LỖI: Chưa cài 'duckdb'. Đại ca vui lòng chạy: pip install duckdb")
    sys.exit()

# ==============================================================================
# CẤU HÌNH VÀ CONSTANTS
# ==============================================================================

DATA_COLLECTOR_URI = "ws://localhost:8765"
SERVER_HOST = "localhost"
SERVER_PORT = 8766
SYMBOL = 'BTCUSDT'
CANDLE_DISPLAY_LIMIT = 200 
TIMEFRAMES_PANDAS = { '1M': '1min', '5M': '5min', '15M': '15min', '1H': '1h', '4H': '4h', '1D': '1D' }
DEFAULT_PRICE_GROUPING = {'1M':5, '5M':15, '15M':25, '1H':35, '4H':100, '1D':250}

HEATMAP_FADE_DURATION_MS = 15 * 60 * 1000 
HEATMAP_REFRESH_RATE_MS = 50 

# ==============================================================================
# CƠ SỞ DỮ LIỆU (DUCKDB) - Dùng cho Heatmap
# ==============================================================================
DB_FILE = 'heatmap_history.duckdb'
DB_BATCH_SIZE = 2000 
db_queue = queue.Queue() 
db_thread = None 

def print_log(message):
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"[{timestamp}] [BACKEND] {message}")

def db_writer_thread():
    """Ghi dữ liệu Liquidity vào DuckDB."""
    print_log(f"Luồng Ghi CSDL đã khởi động.")
    db_conn = None
    try:
        db_conn = duckdb.connect(DB_FILE)
        db_conn.execute("""
            CREATE TABLE IF NOT EXISTS liquidity_updates (
                timestamp_ms BIGINT,
                price REAL,
                quantity REAL,
                side VARCHAR
            )
        """)
        db_conn.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON liquidity_updates (timestamp_ms)")
        
        local_buffer = []
        last_commit_time = time.time()
        
        while True:
            try:
                data = db_queue.get(timeout=0.1) 
                if data is None: break 
                local_buffer.append(data)
                
                if len(local_buffer) >= DB_BATCH_SIZE:
                    db_conn.executemany("INSERT INTO liquidity_updates VALUES (?, ?, ?, ?)", local_buffer)
                    db_conn.commit(); db_conn.execute("CHECKPOINT"); local_buffer.clear(); last_commit_time = time.time()
            except queue.Empty: pass 
            
            if local_buffer and (time.time() - last_commit_time > 5.0):
                db_conn.executemany("INSERT INTO liquidity_updates VALUES (?, ?, ?, ?)", local_buffer)
                db_conn.commit(); db_conn.execute("CHECKPOINT"); local_buffer.clear(); last_commit_time = time.time()

    except Exception as e: print_log(f"Lỗi DB: {e}")
    finally:
        if db_conn:
            if local_buffer: db_conn.executemany("INSERT INTO liquidity_updates VALUES (?, ?, ?, ?)", local_buffer); db_conn.commit()
            db_conn.close()

# ==============================================================================
# LOGIC BACKEND
# ==============================================================================

connected_clients = set()
recent_candles = {tf: deque(maxlen=CANDLE_DISPLAY_LIMIT) for tf in TIMEFRAMES_PANDAS.keys()}
current_candles = {}
last_candle_close_prices = {}
current_price_grouping = DEFAULT_PRICE_GROUPING.copy()

def group_price(price, timeframe):
    global current_price_grouping 
    group_val = current_price_grouping.get(timeframe, 10) or 1
    return int(price / group_val) * group_val

def format_candle(candle):
    if not candle: return None
    levels_list = sorted([[p, round(vols['b'], 4), round(vols['a'], 4)] for p, vols in candle['levels'].items()], key=lambda x: x[0], reverse=True)
    formatted = candle.copy(); formatted['timestamp'] = int(candle['timestamp'].timestamp() * 1000)
    formatted['levels'] = levels_list; formatted['totalVolume'] = round(candle['totalVolume'], 4)
    return formatted

async def broadcast_to_frontend(message):
    if connected_clients: await asyncio.gather(*[client.send(message) for client in connected_clients], return_exceptions=True)

async def process_trade(trade):
    """Xử lý trade realtime"""
    try:
        trade_time = pd.to_datetime(trade['T'], unit='ms', utc=True)
        trade_price = float(trade['p']); trade_qty = float(trade['q']); is_buyer_maker = trade['m']
        
        updated_tf = []
        for tf_key, tf_pandas in TIMEFRAMES_PANDAS.items():
            candle_timestamp = trade_time.floor(tf_pandas)
            
            if tf_key not in current_candles or current_candles[tf_key]['timestamp'] != candle_timestamp:
                if tf_key in current_candles and current_candles[tf_key]:
                    finished_candle = format_candle(current_candles[tf_key])
                    recent_candles[tf_key].append(finished_candle)
                
                last_close = last_candle_close_prices.get(tf_key, trade_price)
                current_candles[tf_key] = {
                    "timestamp": candle_timestamp, "time": candle_timestamp.strftime('%H:%M'), 
                    "open": last_close, "high": trade_price, "low": trade_price, 
                    "close": trade_price, "totalVolume": 0, "levels": {},
                }
            
            candle = current_candles[tf_key]
            candle.update(high=max(candle['high'], trade_price), low=min(candle['low'], trade_price), close=trade_price, totalVolume=candle['totalVolume'] + trade_qty)
            last_candle_close_prices[tf_key] = trade_price
            
            grouped_p = group_price(trade_price, tf_key)
            if grouped_p not in candle['levels']: candle['levels'][grouped_p] = {'b': 0, 'a': 0}
            if is_buyer_maker: candle['levels'][grouped_p]['b'] += trade_qty 
            else: candle['levels'][grouped_p]['a'] += trade_qty 
            updated_tf.append(tf_key)
            
        if updated_tf:
            await broadcast_to_frontend(json.dumps({"type": "update", "data": {tf: format_candle(current_candles[tf]) for tf in updated_tf if tf in current_candles}}))
    except Exception as e: print_log(f"Lỗi trade: {e}")

# ==============================================================================
# HÀM TẢI LỊCH SỬ (TIME TRAVEL)
# ==============================================================================
async def fetch_historical_footprint(start_ms, end_ms, timeframe):
    """
    Hút dữ liệu AggTrades từ Binance REST API, sau đó tự chế biến thành nến Footprint.
    """
    print_log(f"Đang tải lịch sử từ {datetime.fromtimestamp(start_ms/1000)} đến {datetime.fromtimestamp(end_ms/1000)}...")
    
    url = "https://api.binance.com/api/v3/aggTrades"
    all_trades = []
    
    # 1. Hút dữ liệu thô (AggTrades)
    async with aiohttp.ClientSession() as session:
        current_start = start_ms
        while current_start < end_ms:
            # Tính % tiến trình
            progress = int(((current_start - start_ms) / (end_ms - start_ms)) * 50) # 50% đầu là tải
            await broadcast_to_frontend(json.dumps({"type": "progress", "percent": progress}))

            # AggTrades chỉ cho phép lấy max 1 giờ mỗi lần request nếu dùng startTime/endTime
            # Hoặc limit 1000. Dùng Time window an toàn hơn.
            next_end = min(current_start + (60 * 60 * 1000), end_ms) # Chunk 1 tiếng
            
            params = {
                'symbol': SYMBOL,
                'startTime': int(current_start),
                'endTime': int(next_end),
                'limit': 10000 
            }
            
            async with session.get(url, params=params) as resp:
                if resp.status == 200:
                    trades = await resp.json()
                    if not trades:
                        current_start = next_end
                        continue
                        
                    all_trades.extend(trades)
                    # Di chuyển con trỏ thời gian
                    current_start = trades[-1]['T'] + 1
                    await asyncio.sleep(0.05) # Tránh bị ban IP
                else:
                    print_log(f"Lỗi API Binance: {resp.status}")
                    await asyncio.sleep(1)
            
    print_log(f"Đã tải {len(all_trades)} trades. Bắt đầu chế biến...")
    await broadcast_to_frontend(json.dumps({"type": "progress", "percent": 60}))

    # 2. Chế biến thành nến (Replay Engine)
    # Xóa dữ liệu cũ của timeframe này
    recent_candles[timeframe].clear()
    if timeframe in current_candles: del current_candles[timeframe]
    
    # Reset biến temp
    temp_candles = {} # Dùng local dict để xử lý nhanh
    last_prices = {}
    
    total_trades = len(all_trades)
    processed_count = 0
    
    for trade in all_trades:
        processed_count += 1
        if processed_count % 5000 == 0:
             progress = 60 + int((processed_count / total_trades) * 40) # 40% sau là chế biến
             await broadcast_to_frontend(json.dumps({"type": "progress", "percent": progress}))

        ts = pd.to_datetime(trade['T'], unit='ms', utc=True)
        price = float(trade['p'])
        qty = float(trade['q'])
        is_sell = trade['m'] # Buyer maker = Sell active
        
        # Chỉ xử lý timeframe đang yêu cầu để tối ưu tốc độ
        tf_pandas = TIMEFRAMES_PANDAS[timeframe]
        candle_ts = ts.floor(tf_pandas)
        
        if timeframe not in temp_candles or temp_candles[timeframe]['timestamp'] != candle_ts:
            # Đóng nến cũ
            if timeframe in temp_candles:
                formatted = format_candle(temp_candles[timeframe])
                recent_candles[timeframe].append(formatted)
            
            # Mở nến mới
            last_close = last_prices.get(timeframe, price)
            temp_candles[timeframe] = {
                "timestamp": candle_ts, "time": candle_ts.strftime('%H:%M'),
                "open": last_close, "high": price, "low": price, "close": price,
                "totalVolume": 0, "levels": {}
            }
        
        c = temp_candles[timeframe]
        c['high'] = max(c['high'], price)
        c['low'] = min(c['low'], price)
        c['close'] = price
        c['totalVolume'] += qty
        last_prices[timeframe] = price
        
        gp = group_price(price, timeframe)
        if gp not in c['levels']: c['levels'][gp] = {'b': 0, 'a': 0}
        
        if is_sell: c['levels'][gp]['b'] += qty # Active Sell -> Bid side
        else: c['levels'][gp]['a'] += qty # Active Buy -> Ask side

    # Đóng nến cuối cùng
    if timeframe in temp_candles:
        formatted = format_candle(temp_candles[timeframe])
        recent_candles[timeframe].append(formatted)
        # Cập nhật vào current_candles để tiếp tục chạy realtime nếu thời gian khớp
        current_candles[timeframe] = temp_candles[timeframe]
        last_candle_close_prices[timeframe] = last_prices.get(timeframe, 0)
        
    print_log(f"Chế biến xong. Tổng {len(recent_candles[timeframe])} nến.")
    await broadcast_to_frontend(json.dumps({"type": "progress", "percent": 100}))

    # 3. Gửi dữ liệu về frontend
    full_data = list(recent_candles[timeframe])
    await broadcast_to_frontend(json.dumps({
        "type": "full_data",
        "timeframe": timeframe,
        "data": full_data
    }))


# ==============================================================================
# SUB & SERVER
# ==============================================================================
async def collector_subscriber():
    global db_queue
    while True:
        try:
            async with websockets.connect(DATA_COLLECTOR_URI) as websocket:
                print_log(f"Đã kết nối data_collector.")
                async for message in websocket:
                    try:
                        data = json.loads(message)
                        msg_type = data.get('type')
                        if msg_type == 'liquidity_raw':
                            event_time = data.get('timestamp')
                            for p, q in data.get('bids', []): db_queue.put((event_time, float(p), float(q), 'bid'))
                            for p, q in data.get('asks', []): db_queue.put((event_time, float(p), float(q), 'ask'))
                            await broadcast_to_frontend(message) 
                        elif msg_type == 'trade': await process_trade(data.get('data')) 
                    except: pass
        except: await asyncio.sleep(5) 

# Truy vấn DB Heatmap (Giữ nguyên)
def _blocking_db_query(start_time_ms, price_grouping, min_liquidity):
    try:
        with duckdb.connect(DB_FILE) as conn:
            query = f"""
                SELECT (timestamp_ms / 1000) * 1000 AS time_bucket,
                CAST(price / {price_grouping} AS INTEGER) * {price_grouping} AS price_bucket,
                side, SUM(quantity) AS total_quantity
                FROM liquidity_updates
                WHERE timestamp_ms >= {start_time_ms} AND quantity >= {min_liquidity}
                GROUP BY time_bucket, price_bucket, side
                ORDER BY time_bucket, price_bucket
            """
            return conn.execute(query).df()
    except: return pd.DataFrame()

async def query_historical_heatmap(start_ms, grouping, min_liq):
    loop = asyncio.get_event_loop()
    try:
        df = await loop.run_in_executor(None, _blocking_db_query, start_ms, grouping, min_liq)
        return df.to_dict('records')
    except: return []

async def serve_frontend_client(websocket, *args):
    global current_price_grouping 
    connected_clients.add(websocket)
    try:
        async for message in websocket:
            try:
                data = json.loads(message)
                msg_type = data.get('type')

                if msg_type == 'request_timeframe':
                    tf = data.get('timeframe')
                    if tf in TIMEFRAMES_PANDAS:
                        full_data_list = list(recent_candles[tf])
                        if tf in current_candles and current_candles[tf]: full_data_list.append(format_candle(current_candles[tf]))
                        await websocket.send(json.dumps({ "type": "full_data", "timeframe": tf, "data": full_data_list }))
                        
                        # Chỉ gửi heatmap nếu không phải mode load lịch sử (hoặc kiểm tra thời gian)
                        # Ở đây ta mặc định gửi heatmap gần nhất
                        if tf in ['1M', '5M']: 
                            end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
                            start_ms = end_ms - (data.get('max_candles', 200) * 300000) # ướm chừng
                            heatmap_data = await query_historical_heatmap(start_ms, current_price_grouping.get(tf,10), data.get('min_liquidity', 0.1))
                            await websocket.send(json.dumps({"type": "full_heatmap", "timeframe": tf, "data": heatmap_data}))
                
                elif msg_type == 'update_settings': 
                    current_price_grouping.update(data.get('price_grouping', {}))

                # --- XỬ LÝ LOAD LỊCH SỬ ---
                elif msg_type == 'load_history':
                    tf = data.get('timeframe')
                    start = data.get('start_time')
                    end = data.get('end_time')
                    if tf and start and end:
                        # Chạy task riêng để không block websocket loop
                        asyncio.create_task(fetch_historical_footprint(start, end, tf))

            except: pass
    finally: connected_clients.remove(websocket)

async def start_backend_server(): 
    server = await websockets.serve(serve_frontend_client, SERVER_HOST, SERVER_PORT)
    print_log(f"Backend Server running on {SERVER_PORT}")
    await asyncio.gather(asyncio.create_task(collector_subscriber()), server.wait_closed())

def run_backend_in_thread():
    global db_thread
    db_thread = threading.Thread(target=db_writer_thread, daemon=True); db_thread.start()
    loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
    try: loop.run_until_complete(start_backend_server())
    except: pass
    finally: loop.close()