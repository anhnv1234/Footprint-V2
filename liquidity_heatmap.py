# -*- coding: utf-8 -*-
# FILE: liquidity_heatmap.py
# Indicator: Heatmap Thanh Khoản (Binance)
# Tác giả: Em Gemini (theo lệnh Đại ca)

from PySide6.QtGui import QColor, QFont, QPen
from PySide6.QtCore import Qt, QRectF
from datetime import datetime, timezone

# --- Constants nội bộ (để file này hoạt động độc lập) ---
HEATMAP_FADE_DURATION_MS = 15 * 60 * 1000 # 15 phút
TIMEFRAME_MS = {
    '1M': 60 * 1000,
    '5M': 5 * 60 * 1000,
    '15M': 15 * 60 * 1000,
    '1H': 60 * 60 * 1000,
    '4H': 4 * 60 * 60 * 1000,
    '1D': 24 * 60 * 60 * 1000
}

# --- Base Class Giả Lập (Để file này load được mà không cần import ngược frontend) ---
class BaseIndicator:
    def __init__(self, settings, name="Indicator", period=20): 
        self.name = name; self.period = period; self.settings = settings; self.data = []; self.is_background = False
    def calculate(self, chart_data): pass
    def paint(self, painter, price_y_map, start_x_map, eff_candle_width, eff_pl_height, context=None): pass

# ==============================================================================
# CLASS CHÍNH: LIQUIDITY HEATMAP
# ==============================================================================
class LiquidityHeatmapIndicator(BaseIndicator):
    def __init__(self, settings):
        super().__init__(settings, name="Liquidity Heatmap", period=0)
        self.is_background = True # Vẽ dưới nền (Background)
        self.historical_data = []
        self.live_data = {'bid': {}, 'ask': {}}
        self.max_liq = 1.0
        self.chart_data_ref = [] 
        
    def calculate(self, chart_data):
        # Lưu tham chiếu nến để tính toạ độ X khi vẽ
        self.chart_data_ref = chart_data

    def update_liquidity_data(self, live_data, historical_data, max_liq):
        """Hàm này sẽ được Frontend gọi tự động khi có data mới"""
        self.live_data = live_data
        self.historical_data = historical_data
        self.max_liq = max_liq if max_liq > 0 else 1.0

    def _draw_merged_block_helper(self, painter, block_data, price_y_map, current_time_ms, rect_x, rect_width, eff_pl_height):
        if not block_data: return
        start_price = block_data[0][0]; end_price = block_data[-1][0]
        if start_price not in price_y_map or end_price not in price_y_map: return
        
        y_start = price_y_map[start_price]
        height = (price_y_map[end_price] - y_start) + eff_pl_height
        
        total_qty = sum(item[1] for item in block_data)
        avg_qty = total_qty / len(block_data) 
        avg_timestamp = sum(item[2] for item in block_data) / len(block_data)
        
        # Hiệu ứng mờ dần theo thời gian
        time_elapsed = current_time_ms - avg_timestamp
        fade_alpha = 1.0 - (time_elapsed / HEATMAP_FADE_DURATION_MS)
        
        # Độ đậm theo số lượng (Volume)
        qty_alpha = min(avg_qty, self.max_liq) / self.max_liq 
        
        min_alpha = self.settings.LIQ_ALPHA_MIN; max_alpha = self.settings.LIQ_ALPHA_MAX
        base_alpha = min_alpha + qty_alpha * (max_alpha - min_alpha)
        final_alpha = int(base_alpha * fade_alpha * 255) 
        
        if final_alpha < 5: return
            
        start_color = self.settings.LIQ_COLOR_LOW; end_color = self.settings.LIQ_COLOR_HIGH
        r = start_color.red() + (end_color.red() - start_color.red()) * qty_alpha
        g = start_color.green() + (end_color.green() - start_color.green()) * qty_alpha
        b = start_color.blue() + (end_color.blue() - start_color.blue()) * qty_alpha
        
        color = QColor(int(r), int(g), int(b)); color.setAlpha(final_alpha)
        rect = QRectF(rect_x, y_start, rect_width, height)
        painter.fillRect(rect, color)
        
        if self.settings.SHOW_LIQ_TEXT:
            text = f"{total_qty:.1f}" 
            text_rect = QRectF(rect_x, y_start, rect_width - 5, height) 
            text_color = QColor(self.settings.LIQ_TEXT_COLOR); text_color.setAlpha(255) 
            painter.setPen(text_color)
            original_font = painter.font(); bold_font = QFont(original_font); bold_font.setBold(True)
            painter.setFont(bold_font); painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignRight, text)
            painter.setFont(original_font)

    def paint(self, painter, price_y_map, start_x_map, eff_candle_width, eff_pl_height, context=None):
        if not context: return
        current_tf = context.get('timeframe')
        
        # Chỉ vẽ ở khung 1M và 5M
        if current_tf not in ['1M', '5M'] or not self.chart_data_ref: return
            
        min_ts = self.chart_data_ref[0]['timestamp']
        eff_gap = context.get('candle_gap', 10)
        candle_plus_gap = eff_candle_width + eff_gap
        total_pixel_width = (len(self.chart_data_ref) * candle_plus_gap) - eff_gap 
        if total_pixel_width <= 0: return

        tf_duration_ms = TIMEFRAME_MS.get(current_tf, 300000) 
        max_ts = self.chart_data_ref[-1]['timestamp'] + tf_duration_ms
        total_duration_ms = max_ts - min_ts
        if total_duration_ms <= 0: return
            
        def time_to_x(ts):
            relative_pos = (ts - min_ts) / total_duration_ms
            return relative_pos * total_pixel_width
        
        current_time_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        is_auto_scroll_active = context.get('is_auto_scroll', False)
        widget_width = context.get('width', 0)
        
        if is_auto_scroll_active: live_heatmap_x = (len(self.chart_data_ref) * candle_plus_gap) - eff_gap
        else: live_heatmap_x = time_to_x(current_time_ms)
        
        live_heatmap_width = widget_width - live_heatmap_x
        if live_heatmap_width <= 0: return 

        group_by = self.settings.LIQ_PRICE_GROUPING
        if group_by <= 0: group_by = 1
            
        # Vẽ Live Bids
        sorted_bids = sorted(self.live_data.get('bid', {}).items(), key=lambda item: item[0], reverse=True)
        current_block = [] 
        for (price, (qty, timestamp)) in sorted_bids:
            if current_time_ms - timestamp > HEATMAP_FADE_DURATION_MS: continue
            if price not in price_y_map: continue
            if not current_block or price == current_block[-1][0] - group_by: current_block.append((price, qty, timestamp))
            else: self._draw_merged_block_helper(painter, current_block, price_y_map, current_time_ms, live_heatmap_x, live_heatmap_width, eff_pl_height); current_block = [(price, qty, timestamp)]
        if current_block: self._draw_merged_block_helper(painter, current_block, price_y_map, current_time_ms, live_heatmap_x, live_heatmap_width, eff_pl_height)

        # Vẽ Live Asks
        sorted_asks = sorted(self.live_data.get('ask', {}).items(), key=lambda item: item[0], reverse=True)
        current_block = [] 
        for (price, (qty, timestamp)) in sorted_asks:
            if current_time_ms - timestamp > HEATMAP_FADE_DURATION_MS: continue
            if price not in price_y_map: continue
            if not current_block or price == current_block[-1][0] - group_by: current_block.append((price, qty, timestamp))
            else: self._draw_merged_block_helper(painter, current_block, price_y_map, current_time_ms, live_heatmap_x, live_heatmap_width, eff_pl_height); current_block = [(price, qty, timestamp)]
        if current_block: self._draw_merged_block_helper(painter, current_block, price_y_map, current_time_ms, live_heatmap_x, live_heatmap_width, eff_pl_height)