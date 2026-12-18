# futures-bot

Bot giao dịch Binance USDS-M Futures theo chỉ báo kỹ thuật, tự viết bằng Python.
Thiết kế đầy đủ: tài liệu "Thiết kế kiến trúc bot trading futures".

**Trạng thái: mốc 1 (dữ liệu + chỉ báo).** Chưa có phần đặt lệnh; chưa cần API key.

## Cài đặt

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest            # 36 test, không cần mạng
```

## Tải dữ liệu

Dữ liệu công khai, không cần API key. Chạy trên máy kết nối được `fapi.binance.com` và `data.binance.vision`.

```bash
python -m bot download                         # theo config/default.yaml: BTCUSDT, ETHUSDT, 1h, từ 2023-01-01
python -m bot download --symbols SOLUSDT --start 2024-01-01
python -m bot download --skip-metrics          # bỏ OI/Long-Short (tải theo từng ngày nên lâu)
```

Chạy lại lệnh sẽ chỉ tải phần còn thiếu. Dữ liệu lưu ở `data/<SYMBOL>/`:

| File | Nội dung | Nguồn |
| --- | --- | --- |
| `klines_1h.csv.gz` | Nến đã đóng, gồm `taker_buy_volume` để tính CVD | `/fapi/v1/klines` |
| `funding.csv.gz` | Funding rate lịch sử | `/fapi/v1/fundingRate` |
| `metrics.csv.gz` | Open Interest, tỷ lệ Long/Short (API chỉ giữ 30 ngày nên lấy từ file ngày) | data.binance.vision |

## Xem chỉ báo

```bash
python -m bot indicators --symbol BTCUSDT --tail 3
python -m bot indicators --symbol BTCUSDT --all --save btc_1h_indicators.csv
```

`--all` tính cả chỉ báo đang để `role: "off"`. Bật/tắt chỉ báo trong `config/default.yaml`
mục `features`: `gate` (bắt buộc), `score` (điểm xác nhận), `"off"` (tắt; nhớ để trong ngoặc kép).

## Chỉ báo có sẵn

EMA, MACD, Ichimoku, VWAP, RSI, Stochastic RSI, CCI, ATR, ADX, Bollinger Bands (kèm độ rộng và thứ hạng
độ rộng), Volume/SMA, tỷ lệ volume nến tăng/giảm, OBV, CVD.

- EMA, RSI, ATR, ADX khởi đầu bằng SMA giống TradingView. Vài chục nến đầu có thể lệch nhẹ so với
  TradingView nếu hai bên bắt đầu từ mốc dữ liệu khác nhau; sau đó trùng khớp.
- Ichimoku: mây tại nến t là giá trị tính từ 25 nến trước (displacement 26), không dùng Chikou
  vì nó nhìn giá tương lai.
- `tests/test_lookahead.py` kiểm tra mọi chỉ báo: tính trên dữ liệu bị cắt tại nến t phải ra
  đúng giá trị như khi tính trên toàn bộ dữ liệu.

## Cấu trúc

```
bot/
  config.py            # đọc và kiểm tra YAML
  data/                # tải dữ liệu Binance, lưu CSV nén
  indicators/          # chỉ báo, hàm thuần, không gọi mạng
  __main__.py          # dòng lệnh
config/default.yaml
tests/
```
