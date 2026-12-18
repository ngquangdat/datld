import json
import threading
import urllib.request

import pytest

from bot.dashboard import _nice_ticks, collect, render, serve
from bot.store import Store
from bot.strategy import Check, Decision, Side

DAY = 86_400_000
NOW = 1_766_000_000_000


def seed(store):
    store.upsert_day("2025-12-01", start_equity=3000)
    for i, pnl in enumerate([30.0, -15.0, 45.0, -15.0]):
        tid = store.open_trade(symbol="BTCUSDT", side="long", trigger="macd_cross_up", score=2,
                               entry_time=NOW - (5 - i) * DAY, entry_price=40000, qty=0.01, sl=39700,
                               tp=40600, risk_usd=15.0)
        store.update_trade(tid, exit_time=NOW - (5 - i) * DAY + 3600_000, exit_price=40100, exit_reason="tp",
                           pnl=pnl, fee=0.4, status="closed")
    store.set("snapshot", {"time": NOW - 30_000, "equity": 3045.0, "mode": "live", "exchange": "binance-testnet",
                           "symbols": ["BTCUSDT"], "timeframe": "1h", "paused": False, "signal_only": False,
                           "realized_today": 0.0, "day_start_equity": 3045.0, "consecutive_losses": 1,
                           "positions": [{"symbol": "ETHUSDT", "side": "short", "qty": 0.5, "entry": 2200.123456,
                                          "mark": 2190.0, "unrealized": 5.06, "bot": True, "sl": 2230.0,
                                          "tp": 2140.0, "risk": 15.0, "trigger": "breakout_confirmed"}]})
    d = Decision(time=None, side=None, trigger="macd_cross_down", score=1, min_score=2,
                 blocked_by=["adx (ADX 15.0 < 20)", "điểm 1 < 2"],
                 checks=[Check("adx", "gate", "regime", False, "ADX 15")])
    store.log_decision(NOW - 3600_000, "BTCUSDT", d, "skip")


def test_collect_stats():
    s = Store(":memory:")
    seed(s)
    data = collect(s, now_ms=NOW)
    st = data["stats"]
    assert st["n"] == 4 and st["wins"] == 2 and st["win_rate"] == 0.5
    assert st["pnl"] == pytest.approx(45.0)
    assert st["profit_factor"] == pytest.approx(75 / 30)
    assert st["avg_r"] == pytest.approx(45 / 15 / 4)
    assert data["curve"][0][1] == 3000 and data["curve"][-1][1] == pytest.approx(3045)
    assert st["max_dd"] == pytest.approx(15 / 3030)
    assert len(data["daily"]) == 30 and sum(d["pnl"] for d in data["daily"]) == pytest.approx(45.0)
    assert dict(data["blockers"]) == {"adx": 1, "thiếu điểm": 1}
    assert not data["stale"]


def test_render_contains_key_parts():
    s = Store(":memory:")
    seed(s)
    page = render(collect(s, now_ms=NOW))
    assert "3,045.00" in page and "Đang chạy" in page
    assert "ETHUSDT" in page and "2,200.12" in page       # giá làm tròn theo độ lớn
    assert 'id="eq"' in page and "bar-pos" in page and "bar-neg" in page
    assert "<script>" in page


def test_stale_and_empty():
    s = Store(":memory:")
    page = render(collect(s, now_ms=NOW))
    assert "Chưa có dữ liệu" in page
    seed(s)
    data = collect(s, now_ms=NOW + 10 * 60_000)
    assert data["stale"] and "Mất kết nối" in render(data)


def test_log_decision_accepts_numpy_bool():
    import numpy as np
    s = Store(":memory:")
    d = Decision(time=None, side=Side.LONG, trigger="t", checks=[Check("x", "gate", "g", np.bool_(True))])
    s.log_decision(0, "BTCUSDT", d, "open")
    assert json.loads(s.conn.execute("SELECT checks FROM decisions").fetchone()[0])[0]["passed"] is True


def test_nice_ticks():
    assert _nice_ticks(2987, 3152) == [2950, 3000, 3050, 3100, 3150, 3200]


def test_server_token(tmp_path):
    db = tmp_path / "bot.db"
    s = Store(db)
    seed(s)
    s.conn.close()
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    threading.Thread(target=serve, args=(db,), kwargs={"port": port, "token": "abc"}, daemon=True).start()
    import time
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/?token=abc", timeout=1)
            break
        except Exception:
            time.sleep(0.05)
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
    assert e.value.code == 403
    body = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/summary?token=abc", timeout=2).read()
    assert json.loads(body)["stats"]["n"] == 4


def test_refuses_open_bind_without_token(tmp_path):
    db = tmp_path / "bot.db"
    Store(db)
    with pytest.raises(SystemExit):
        serve(db, host="0.0.0.0", token="")
