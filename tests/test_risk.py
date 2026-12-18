import pandas as pd
import pytest

from bot.risk import Reject, RiskState, SymbolRules, check_new_trade, size_order
from bot.strategy import Side

RISK = {"risk_per_trade": 0.01, "sl_atr": 1.5, "tp_atr": 3.0, "max_leverage": 5,
        "max_positions": 3, "daily_loss_limit": 0.03, "max_consecutive_losses": 5}


def test_sizing_matches_design_example():
    # Ví dụ trong thiết kế: vốn 1.000, rủi ro 1%, giá 100.000, ATR 600
    plan = size_order(Side.LONG, 100_000, 600, 1_000, RISK)
    assert plan.sl == pytest.approx(99_100)
    assert plan.tp == pytest.approx(101_800)
    assert plan.qty == pytest.approx(0.011)  # 0,0111 làm tròn xuống theo bước 0,001
    assert plan.risk_usd == pytest.approx(9.9)
    assert plan.risk_usd <= 10
    assert plan.leverage == pytest.approx(1.1)


def test_short_sl_above_entry():
    plan = size_order(Side.SHORT, 100.0, 1.0, 3_000, RISK, SymbolRules(step_size=0.1, tick_size=0.01, min_qty=0.1, min_notional=5))
    assert plan.sl == pytest.approx(101.5) and plan.tp == pytest.approx(97.0)
    assert plan.qty == pytest.approx(20.0)


def test_leverage_cap():
    plan = size_order(Side.LONG, 100.0, 0.01, 1_000, RISK, SymbolRules(step_size=0.1, tick_size=0.001, min_qty=0.1))
    assert plan.capped_by_leverage
    assert plan.notional <= 5 * 1_000 + 1e-9


def test_hard_caps_override_config():
    cfg = dict(RISK, risk_per_trade=0.5, max_leverage=100)
    plan = size_order(Side.LONG, 100_000, 600, 1_000, cfg)
    assert plan.risk_usd <= 20 + 1e-9  # trần 2%


def test_split_fraction_halves_risk():
    full = size_order(Side.LONG, 100.0, 1.0, 3_000, RISK, SymbolRules(step_size=0.01, tick_size=0.01, min_qty=0.01))
    half = size_order(Side.LONG, 100.0, 1.0, 3_000, RISK, SymbolRules(step_size=0.01, tick_size=0.01, min_qty=0.01), fraction=0.5)
    assert half.risk_usd == pytest.approx(full.risk_usd / 2, rel=0.01)


def test_reject_below_min_notional():
    res = size_order(Side.LONG, 100_000, 600, 100, RISK, SymbolRules(step_size=0.001, min_qty=0.001, min_notional=150))
    assert isinstance(res, Reject)
    tiny = size_order(Side.LONG, 100_000, 600, 10, RISK)
    assert isinstance(tiny, Reject)


def test_limits_daily_loss_and_streak():
    st = RiskState()
    st.roll_day(pd.Timestamp("2024-01-01 05:00", tz="UTC"), 3_000)
    assert check_new_trade(st, "BTCUSDT", RISK) is None
    st.record_close(-50)
    st.record_close(-45)
    assert check_new_trade(st, "BTCUSDT", RISK) is not None  # lỗ 95 >= 3% × 3.000 = 90
    st.roll_day(pd.Timestamp("2024-01-02 00:00", tz="UTC"), 2_905)
    assert check_new_trade(st, "BTCUSDT", RISK) is None
    for _ in range(3):
        st.record_close(-1)
    assert "liên tiếp" in check_new_trade(st, "BTCUSDT", RISK)
    assert st.paused
    st.resume()
    assert check_new_trade(st, "BTCUSDT", RISK) is None


def test_limits_positions():
    st = RiskState(open_symbols={"BTCUSDT", "ETHUSDT", "SOLUSDT"})
    assert "vị thế" in check_new_trade(st, "BTCUSDT", RISK)
    assert "tối đa" in check_new_trade(st, "BNBUSDT", RISK)
