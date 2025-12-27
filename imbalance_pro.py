# -*- coding: utf-8 -*-
# FILE: imbalance_pro.py
# Tác giả: Đệ tử của Đại ca đẹp trai
# Chức năng: Soi dấu chân cá mập (Imbalance) - Xanh (Bull) / Cam (Bear)

from PySide6.QtGui import QColor, QPen, QBrush
from PySide6.QtCore import QRectF, Qt

# Import class cha từ frontend_ui (đảm bảo file frontend_ui.py nằm cùng thư mục hoặc trong path)
try:
    from frontend_ui import BaseIndicator
except ImportError:
    # Fallback nếu đại ca đổi tên file gốc, cái này để tránh crash thôi
    class BaseIndicator:
        def __init__(self, settings, name="Indicator", period=20): pass
        def calculate(self, chart_data): pass
        def paint(self, painter, price_y_map, start_x_map, eff_candle_width, eff_pl_height): pass

class ImbalanceBlockIndicator(BaseIndicator):
    def __init__(self, settings):
        super().__init__(settings, name="Imbalance Blocks (Pro)", period=0)
        
        # --- CẤU HÌNH BỘ LỌC CỦA ĐẠI CA Ở ĐÂY ---
        # 1. Tỷ lệ mất cân bằng (Gấp bao nhiêu lần thì bắt).
        # Ví dụ: 3.0 nghĩa là Ask gấp 3 lần Bid (hoặc ngược lại) thì mới hiện.
        self.imbalance_ratio = 3.0 
        
        # 2. Tổng volume tối thiểu tại mức giá đó mới tính.
        # Lọc bớt mấy cái lệnh "tép riu" 1-2 contract đi cho đỡ rác mắt.
        self.min_total_volume = 10.0 
        
        # --- MÀU SẮC CHUẨN DÂN CHƠI ---
        # Xanh nước biển (Cyan/DeepSkyBlue) cho phe Mua (Aggressive Buy)
        self.buy_color = QColor("#00BFFF") 
        self.buy_color.setAlpha(200) # Độ trong suốt một chút cho sexy
        
        # Màu Cam cho phe Bán (Aggressive Sell)
        self.sell_color = QColor("#FFA500")
        self.sell_color.setAlpha(200)

        # Biến lưu dữ liệu đã tính toán
        self.imbalance_data = {} 

    def calculate(self, chart_data):
        """
        Hàm này soi từng nến, từng mức giá để tìm dấu vết cá mập.
        """
        self.imbalance_data = {} # Reset dữ liệu cũ
        
        for i, candle in enumerate(chart_data):
            levels = candle.get('levels', [])
            found_imbalances = []
            
            for price, bid_vol, ask_vol in levels:
                total_vol = bid_vol + ask_vol
                
                # Bộ lọc 1: Tổng volume phải đủ lớn
                if total_vol < self.min_total_volume:
                    continue
                
                # Bộ lọc 2: Tính tỷ lệ Imbalance
                # Case 1: Phe Mua áp đảo (Ask > Bid * Ratio)
                # Xử lý trường hợp chia cho 0 (bid_vol = 0)
                if bid_vol == 0:
                    # Nếu bid=0 mà ask có volume to => Imbalance tuyệt đối
                    if ask_vol >= self.min_total_volume:
                         found_imbalances.append({'price': price, 'type': 'buy', 'vol': ask_vol})
                else:
                    if ask_vol >= (bid_vol * self.imbalance_ratio):
                        found_imbalances.append({'price': price, 'type': 'buy', 'vol': ask_vol})
                        
                # Case 2: Phe Bán áp đảo (Bid > Ask * Ratio)
                if ask_vol == 0:
                    if bid_vol >= self.min_total_volume:
                        found_imbalances.append({'price': price, 'type': 'sell', 'vol': bid_vol})
                else:
                    if bid_vol >= (ask_vol * self.imbalance_ratio):
                        found_imbalances.append({'price': price, 'type': 'sell', 'vol': bid_vol})
            
            if found_imbalances:
                self.imbalance_data[i] = found_imbalances

    def paint(self, painter, price_y_map, start_x_map, eff_candle_width, eff_pl_height):
        """
        Vẽ mấy cái cục gạch màu mè lên chart.
        """
        if not self.imbalance_data:
            return

        # Độ rộng của khối màu (Đại ca thích to nhỏ thì chỉnh số này)
        block_width = 6 * self.settings.x_zoom 
        
        # Khoảng cách từ thân nến (Open/Close) ra cái khối màu này
        offset_from_body = 2 * self.settings.x_zoom

        for idx, imbalances in self.imbalance_data.items():
            if idx not in start_x_map:
                continue
                
            start_x = start_x_map[idx]
            
            # Tính toán vị trí X: Nằm ngay sau cái thân nến (Body)
            # Trong code gốc: Body Width -> Gap -> Profile
            # Ta sẽ chèn nó vào khoảng giữa Body và Profile hoặc đè lên đầu Profile một chút
            eff_body_width = self.settings.SHOW_CANDLE_BODY and (6 * self.settings.x_zoom) or 0
            
            # Vị trí vẽ: Bắt đầu từ mép phải của thân nến + một chút khoảng cách
            draw_x = start_x + eff_body_width + offset_from_body
            
            for item in imbalances:
                price = item['price']
                if price not in price_y_map:
                    continue
                    
                y_pos = price_y_map[price]
                imbalance_type = item['type']
                
                # Chọn màu theo phe
                color = self.buy_color if imbalance_type == 'buy' else self.sell_color
                
                # Vẽ hình chữ nhật (Block)
                rect = QRectF(draw_x, y_pos, block_width, eff_pl_height)
                
                # Tô màu
                painter.fillRect(rect, color)
                
                # (Optional) Vẽ thêm cái viền mỏng cho nó sắc nét nếu đại ca thích
                # painter.setPen(QPen(color.lighter(130), 1))
                # painter.drawRect(rect)
                # painter.setPen(Qt.NoPen) # Reset bút