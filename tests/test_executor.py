import pytest

from bot.exchange import PaperExchange
from bot.executor import Executor, PreflightError
from bot.risk import SymbolRules, size_order
from bot.store import Store
from bot.strategy import Side

RISK = {"risk_per_trade": 0.01, "sl_atr": 1.5, "tp_atr": 3.0, "max_leverage": 5}


@pytest.fixture
def env():
    ex = PaperExchange(equity=3000, slippage=0.0, rules=SymbolRules(step_size=0.001, tick_size=0.1))
    ex.set_mark("BTCUSDT", 40000)
    store = Store(":memory:")
    events = []
    exe = Executor(ex, store, notify=events.append, retry_wait=0)
    return ex, store, exe, events


def plan(side=Side.LONG, entry=40000.0, atr=200.0):
    p = size_order(side, entry, atr, 3000, RISK)
    assert not hasattr(p, "reason")
    return p


def test_open_places_sl_and_tp(env):
    ex, store, exe, events = env
    tid = exe.open_position("BTCUSDT", plan(), trigger="macd", score=2)
    assert tid is not None
    types = sorted(o.type for o in ex.open_stops("BTCUSDT"))
    assert types == ["STOP_MARKET", "TAKE_PROFIT_MARKET"]
    t = store.open_trades()["BTCUSDT"]
    assert t["status"] == "open" and t["sl"] == 39700 and t["tp"] == 40600
    assert any("VÀO LONG" in e.text for e in events)


def test_sl_failure_closes_position(env):
    ex, store, exe, events = env
    ex.fail_next_stop = 3
    assert exe.open_position("BTCUSDT", plan()) is None
    assert ex.positions() == {}
    assert store.open_trades() == {}
    assert any(e.level == "critical" for e in events)


def test_sl_retry_then_success(env):
    ex, store, exe, _ = env
    ex.fail_next_stop = 2
    assert exe.open_position("BTCUSDT", plan()) is not None
    assert any(o.type == "STOP_MARKET" for o in ex.open_stops("BTCUSDT"))


def test_move_sl_keeps_one_stop(env):
    ex, store, exe, _ = env
    exe.open_position("BTCUSDT", plan())
    t = store.open_trades()["BTCUSDT"]
    assert exe.move_sl("BTCUSDT", t, 40000.04)
    sls = [o for o in ex.open_stops("BTCUSDT") if o.type == "STOP_MARKET"]
    assert len(sls) == 1 and sls[0].trigger_price == 40000.0
    assert store.open_trades()["BTCUSDT"]["sl"] == 40000.0


def test_move_sl_failure_keeps_old(env):
    ex, store, exe, _ = env
    exe.open_position("BTCUSDT", plan())
    ex.fail_next_stop = 3
    assert not exe.move_sl("BTCUSDT", store.open_trades()["BTCUSDT"], 40000)
    sls = [o for o in ex.open_stops("BTCUSDT") if o.type == "STOP_MARKET"]
    assert len(sls) == 1 and sls[0].trigger_price == 39700


def test_close_position_records_pnl(env):
    ex, store, exe, _ = env
    exe.open_position("BTCUSDT", plan())
    ex.set_mark("BTCUSDT", 40300)
    assert exe.close_position("BTCUSDT", "tay")
    assert ex.positions() == {} and ex.open_stops("BTCUSDT") == []
    t = store.trades()[0]
    assert t["status"] == "closed" and t["exit_reason"] == "tay" and t["pnl"] > 0


def test_reconcile_detects_exchange_close(env):
    ex, store, exe, _ = env
    exe.open_position("BTCUSDT", plan())
    ex.on_candle("BTCUSDT", high=40100, low=39600, close=39650)  # chạm SL 39700
    out = exe.reconcile(["BTCUSDT"])
    assert [t["symbol"] for t in out["closed"]] == ["BTCUSDT"]
    t = store.trades()[0]
    assert t["status"] == "closed" and t["pnl"] < 0


def test_reconcile_replaces_missing_sl(env):
    ex, store, exe, events = env
    exe.open_position("BTCUSDT", plan())
    ex.cancel_all_stops("BTCUSDT")  # ai đó huỷ tay
    out = exe.reconcile(["BTCUSDT"])
    assert out["fixed_sl"] == ["BTCUSDT"]
    assert any(o.type == "STOP_MARKET" for o in ex.open_stops("BTCUSDT"))


def test_reconcile_flags_foreign_position(env):
    ex, store, exe, _ = env
    ex.market_order("BTCUSDT", "BUY", 0.01, "manual-1")
    out = exe.reconcile(["BTCUSDT"])
    assert out["foreign"] == ["BTCUSDT"]
    assert ex.positions()["BTCUSDT"].qty == 0.01  # không đụng vào lệnh tay


def test_preflight_rejects_hedge_mode(env):
    ex, store, exe, _ = env
    ex.preflight_info = lambda: {"hedge_mode": True, "multi_assets": False}
    with pytest.raises(PreflightError):
        exe.preflight(["BTCUSDT"], 5)


def test_short_side_levels(env):
    ex, store, exe, _ = env
    exe.open_position("BTCUSDT", plan(Side.SHORT))
    t = store.open_trades()["BTCUSDT"]
    assert t["side"] == "short" and t["sl"] == 40300 and t["tp"] == 39400
    sl = [o for o in ex.open_stops("BTCUSDT") if o.type == "STOP_MARKET"][0]
    assert sl.side == "BUY"
