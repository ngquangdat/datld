# futures-bot

Bot giao dịch Binance USDS-M Futures theo chỉ báo kỹ thuật, tự viết bằng Python.
Thiết kế đầy đủ: tài liệu "Thiết kế kiến trúc bot trading futures".

**Trạng thái: mốc 3 (backtest + nghiên cứu).** Chưa có phần đặt lệnh; chưa cần API key.

## Cài đặt

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest            # 77 test, không cần mạng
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

## Xem tín hiệu chiến lược

```bash
python -m bot signals --symbol BTCUSDT                    # 2.000 nến gần nhất, kích hoạt MACD
python -m bot signals --symbol BTCUSDT --trigger breakout  # kích hoạt bằng nến bùng nổ + kiểm tra trap
python -m bot signals --symbol BTCUSDT --explain           # chấm từng quy luật ở nến cuối cho cả Long và Short
```

Lệnh in số lần kích hoạt, số lần đủ điều kiện vào lệnh, các điều kiện chặn nhiều nhất và lý do của từng tín hiệu.
Funding và OI được ghép vào nến nếu đã tải; thiếu dữ liệu thì quy luật đó được bỏ qua (ghi "bỏ qua").

### Cấu hình quyết định (`config/default.yaml`)

- `rules`: từng quy luật với `role` (`gate` bắt buộc, `score` cộng điểm, `"off"`) và `group`.
  Mỗi group tối đa 1 điểm; vào lệnh khi qua mọi `gate` và điểm >= `strategy.min_score`.
- `strategy.trigger`: `macd` (histogram đổi dấu) hoặc `breakout` (nến bùng nổ).
- `trap_check.entry_mode`: `early` (vào ngay nến bùng nổ), `wait` (chờ N nến xác nhận), `split` (50% + 50%).
- `risk`: 1% vốn mỗi lệnh, SL 1,5×ATR, TP 3×ATR, đòn bẩy tối đa 5x, lỗ ngày 3%, 5 lệnh thua liên tiếp.
  Trần cứng trong code: rủi ro ≤ 2%, đòn bẩy ≤ 10x.

## Backtest và nghiên cứu (mốc 3)

```bash
python -m bot backtest                       # BTCUSDT, ETHUSDT -> reports/backtest.html
python -m bot backtest --symbols BTCUSDT --since 2024-01-01 --trades-csv reports
python -m bot compare                        # bật/tắt từng quy luật, đổi cách kích hoạt -> reports/compare.csv
python -m bot trapstudy                      # tỷ lệ trap sau nến bùng nổ -> reports/trap_events.csv
```

- Khớp lệnh ở giá mở cửa nến sau, cộng trượt giá 0,03%; phí 0,05% mỗi lần khớp; funding lịch sử.
- Một nến chạm cả SL và TP thì coi như SL khớp trước; giá mở cửa vượt qua SL thì khớp ở giá mở cửa.
- Báo cáo HTML: tổng quan (cả in-sample 70% đầu và out-of-sample 30% cuối), đường vốn, drawdown,
  lãi/lỗ theo tháng, điều kiện chặn tín hiệu nhiều nhất, lý do thoát lệnh, 30 lệnh gần nhất.
- `compare` đánh dấu "tốt hơn" khi biến thể có profit factor out-of-sample cao hơn baseline ≥ 0,1,
  drawdown không tệ hơn và số lệnh không giảm quá 30%.
- `trapstudy`: tỷ lệ xác nhận / trap / chưa rõ với N = 1, 2, 3, 5 nến; chia theo mức volume, ADX, giờ, OI;
  lãi trung bình sau 12 và 24 nến (đơn vị ATR) và "chi phí chờ" xác nhận.

## Kết nối Binance testnet (mốc 4)

1. Tạo API key trên testnet: đăng nhập https://demo.binance.com (tài khoản Binance), vào phần API
   Management của Futures demo và tạo key. Testnet có tiền ảo, không ảnh hưởng tài khoản thật.
2. `cp config/.env.example .env`, điền `BINANCE_API_KEY` và `BINANCE_API_SECRET`. **Không commit `.env`.**
3. Kiểm tra:

```bash
python -m bot preflight                  # chỉ đọc: giờ sàn, vốn, vị thế, chế độ tài khoản, luật cặp
python -m bot preflight --set-leverage   # đặt ISOLATED và đòn bẩy = risk.max_leverage
```

Tài khoản phải ở **One-way mode** và **Single-Asset mode**; nếu không, preflight báo lỗi và bot không chạy.

An toàn:
- Mặc định `exchange.env: testnet`. Mainnet chỉ chạy khi có đủ `mode: live` trong config **và**
  `CONFIRM_LIVE=yes` trong `.env`. Thiếu một trong hai, bot từ chối kết nối.
- Khi tạo key thật sau này: chỉ bật Futures, **tắt rút tiền**, giới hạn IP của VPS.
- Mọi lệnh của bot có client id bắt đầu bằng `fb-`. Vị thế đặt tay không bị bot đụng vào, chỉ báo cảnh báo.
- SL/TP đặt bằng lệnh điều kiện trên sàn (`/fapi/v1/algoOrder`, `closePosition`, giá Mark), nên vẫn
  hoạt động khi bot hoặc VPS tắt. Đặt SL thất bại 3 lần thì bot đóng vị thế ngay.
- Dời SL: đặt SL mới trước rồi mới huỷ SL cũ, không có lúc nào vị thế thiếu SL.
- Mỗi lần chạy, bot đồng bộ với sàn: lệnh đã đóng trên sàn được ghi lãi/lỗ; vị thế thiếu SL được đặt lại.

## Chạy bot (mốc 5)

Thứ tự nên đi: **paper → testnet → (chỉ khi bạn quyết định) tiền thật**.

```bash
cp config/local.example.yaml config/local.yaml     # chỉnh mode, cặp, rủi ro
python -m bot --config config/local.yaml run --once   # chạy thử một vòng rồi thoát
python -m bot --config config/local.yaml run          # chạy liên tục
```

- `mode: paper`: giá thật từ Binance, lệnh khớp giả lập trong máy, vốn ảo 3.000 USDT. Không cần API key.
  Trạng thái lưu ở `data/bot-paper.db`, khởi động lại vẫn giữ vị thế giả lập.
- `mode: live` + `exchange.env: testnet`: đặt lệnh thật trên testnet (tiền ảo). Cần API key testnet trong `.env`,
  chạy `python -m bot preflight` trước.
- `signal_only: true`: chỉ gửi tín hiệu, không đặt lệnh.
- Mỗi phút bot đồng bộ với sàn; khi nến đóng thì ra quyết định. Mọi quyết định (kể cả bị chặn và lý do)
  lưu trong bảng `decisions` của SQLite.
- Giới hạn: lỗ 3% trong ngày thì ngừng mở lệnh tới ngày UTC sau; thua 5 lệnh liên tiếp thì tạm dừng tới khi gửi `/resume`.

### Telegram

1. Nhắn @BotFather, tạo bot, lấy token → `TELEGRAM_BOT_TOKEN` trong `.env`.
2. Nhắn một tin bất kỳ cho bot vừa tạo, mở `https://api.telegram.org/bot<TOKEN>/getUpdates`, lấy `chat.id`
   → `TELEGRAM_CHAT_ID`.
3. Bot chỉ nhận lệnh từ đúng chat ID này: `/status`, `/pause`, `/resume`, `/closeall`, `/help`.

Bot gửi: vào/đóng lệnh (giá, SL, TP, rủi ro, lý do), cảnh báo (thiếu SL, vị thế lạ, lỗi), báo cáo cuối ngày UTC,
nhịp tim mỗi 6 giờ.

### Màn hình tổng hợp (dashboard)

```bash
python -m bot --config config/local.yaml dashboard      # mở http://127.0.0.1:8080
```

Trang web chỉ đọc database của bot, không đặt lệnh, và tự làm mới mỗi phút. Trang gồm:
- Trạng thái bot (đang chạy, tạm dừng, hay mất kết nối khi quá 5 phút không có cập nhật).
- Các ô số liệu: vốn, lãi/lỗ hôm nay, lãi tạm tính, tổng lãi/lỗ, tỷ lệ thắng, profit factor, R trung bình,
  sụt giảm lớn nhất, chuỗi thua.
- Đường vốn và lãi/lỗ 30 ngày, rê chuột hoặc chạm để xem giá trị.
- Vị thế đang mở (SL, TP, lãi tạm tính), lệnh đã đóng gần đây.
- Lý do tín hiệu bị chặn và nhật ký quyết định.

Xem từ điện thoại hoặc máy khác:
- **SSH tunnel (khuyên dùng)**: chạy `ssh -L 8080:127.0.0.1:8080 user@ip-vps`, rồi mở `http://127.0.0.1:8080`.
  Trên Android có thể dùng app Termux hoặc JuiceSSH.
- **Hoặc token**: đặt `DASHBOARD_TOKEN=<chuỗi dài ngẫu nhiên>` trong `.env`, chạy với `--host 0.0.0.0`,
  rồi mở `http://ip-vps:8080/?token=<chuỗi>`. Kết nối là HTTP thường (không mã hoá), nên chỉ dùng khi chấp nhận
  rủi ro đó. Nếu dùng, nên đặt sau HTTPS (ví dụ Caddy).

Với Docker, `docker compose up -d` chạy cả bot lẫn dashboard. Cổng 8080 chỉ mở cho chính VPS (`127.0.0.1`),
nên xem bằng SSH tunnel như trên.

### Chạy trên VPS bằng Docker

```bash
git clone https://github.com/ngquangdat/datld.git && cd datld
cp config/.env.example .env && nano .env              # API key testnet, Telegram
cp config/local.example.yaml config/local.yaml
docker compose up -d --build
docker compose logs -f bot
```

`restart: unless-stopped` tự chạy lại khi VPS khởi động lại. Thư mục `data/` giữ database giữa các lần cập nhật.
Cập nhật code: `git pull && docker compose up -d --build`.

### Tiền thật (mốc 6, chưa bật)

Cần đủ ba điều: `mode: live`, `exchange.env: mainnet` trong `config/local.yaml`, và `CONFIRM_LIVE=yes` trong `.env`.
Chỉ làm sau khi backtest out-of-sample và ít nhất 2–4 tuần testnet cho kết quả chấp nhận được.
API key thật: chỉ bật Futures, **tắt rút tiền**, giới hạn IP của VPS.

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
  strategy/            # 4 cửa lọc, quy luật VPA, kiểm tra trap
  risk/                # khối lượng lệnh, giới hạn ngày / chuỗi thua
  backtest/            # mô phỏng, chỉ số, báo cáo HTML, so sánh biến thể
  exchange/            # Binance REST có ký (testnet/mainnet) và sàn giả lập paper
  executor/            # vào/đóng lệnh, SL/TP, dời SL, đồng bộ với sàn
  store/               # SQLite: lệnh, quyết định, thống kê ngày
  notifier/            # Telegram: thông báo và lệnh điều khiển
  engine.py            # vòng chạy: nến đóng → quyết định → rủi ro → đặt lệnh
  dashboard.py         # màn hình tổng hợp (web, chỉ đọc)
  __main__.py          # dòng lệnh
config/default.yaml
tests/
```
