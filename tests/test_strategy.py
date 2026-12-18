import numpy as np
import pandas as pd
import pytest

from bot.config import load_config
from bot.indicators import compute
from bot.strategy import Action, FourGateStrategy, Hold, Position, Side, breakout_columns, evaluate_hold
from bot.strategy.vpa import vpa_columns


# ----------------------------------------------------------- dữ liệu dựng tay
def _base(n=40):
    rows = []
    for i in range(n):
        up = i % 2 == 0
        o, c = (99.8, 100.2) if up else (100.2, 99.8)
        rows.append(dict(open=o, high=100.5, low=99.5, close=c, volume=100.0, taker_buy_volume=50.0))
    return rows


def _frame(rows):
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="1h", tz="UTC", name="open_time")
    return pd.DataFrame(rows, index=idx)


BREAKOUT = dict(open=100.2, high=102.6, low=100.1, close=102.5, volume=300.0, taker_buy_volume=250.0)


def _prepare(rows, trap_cfg=None):
    cfg = load_config()
    df = compute(_frame(rows), cfg["features"])
    df = pd.concat([df, breakout_columns(df, cfg["breakout"])], axis=1)
    return df, cfg


def test_breakout_detected():
    df, _ = _prepare(_base() + [BREAKOUT])
    assert df["bo_dir"].iat[-1] == 1
    assert df["bo_level"].iat[-1] == pytest.approx(100.5)
    assert (df["bo_dir"].iloc[:-1] == 0).all()


def test_breakout_needs_volume():
    weak = dict(BREAKOUT, volume=120.0)
    df, _ = _prepare(_base() + [weak])
    assert df["bo_dir"].iat[-1] == 0


def test_hold_confirmed():
    hold = [
        dict(open=102.5, high=103.0, low=102.2, close=102.8, volume=150.0, taker_buy_volume=90.0),
        dict(open=102.8, high=103.2, low=102.5, close=103.0, volume=150.0, taker_buy_volume=90.0),
        dict(open=103.0, high=103.5, low=102.7, close=103.3, volume=150.0, taker_buy_volume=90.0),
    ]
    df, cfg = _prepare(_base() + [BREAKOUT] + hold)
    b = 40
    assert evaluate_hold(df, b, b + 1, cfg["trap_check"]).status is Hold.PENDING
    assert evaluate_hold(df, b, b + 3, cfg["trap_check"]).status is Hold.CONFIRMED


def test_hold_trap_close_back_inside():
    hold = [
        dict(open=102.5, high=102.7, low=101.5, close=101.8, volume=150.0, taker_buy_volume=60.0),
        dict(open=101.8, high=101.9, low=100.2, close=100.3, volume=180.0, taker_buy_volume=50.0),
    ]
    df, cfg = _prepare(_base() + [BREAKOUT] + hold)
    res = evaluate_hold(df, 40, 42, cfg["trap_check"])
    assert res.status is Hold.TRAP
    assert "vùng cũ" in res.reason


def test_hold_trap_heavy_selling():
    hold = [dict(open=102.5, high=102.6, low=101.0, close=101.2, volume=350.0, taker_buy_volume=100.0)]
    df, cfg = _prepare(_base() + [BREAKOUT] + hold)
    assert evaluate_hold(df, 40, 41, cfg["trap_check"]).status is Hold.TRAP


def test_hold_unclear_when_volume_dies():
    hold = [
        dict(open=102.5, high=102.9, low=102.3, close=102.7, volume=40.0, taker_buy_volume=25.0),
        dict(open=102.7, high=103.0, low=102.5, close=102.8, volume=40.0, taker_buy_volume=25.0),
        dict(open=102.8, high=103.1, low=102.6, close=102.9, volume=40.0, taker_buy_volume=25.0),
    ]
    df, cfg = _prepare(_base() + [BREAKOUT] + hold)
    res = evaluate_hold(df, 40, 43, cfg["trap_check"])
    assert res.status is Hold.UNCLEAR and "volume" in res.reason


def test_climax_blocks_same_direction_for_cooldown():
    rows = []
    price = 100.0
    for i in range(80):  # uptrend đều
        rows.append(dict(open=price, high=price + 0.6, low=price - 0.2, close=price + 0.4, volume=100.0, taker_buy_volume=55.0))
        price += 0.4
    rows.append(dict(open=price, high=price + 4, low=price - 0.1, close=price + 3.8, volume=500.0, taker_buy_volume=300.0))
    cfg = load_config()
    df = compute(_frame(rows), cfg["features"])
    v = vpa_columns(df, cfg["rules"], "ema_50")
    assert v["vpa_climax_long"].iat[-1]
    assert not v["vpa_climax_short"].iat[-1]
    assert not v["vpa_climax_long"].iat[-2]


# --------------------------------------------------------- chiến lược đầy đủ
@pytest.mark.parametrize("trigger,mode", [("macd", "wait"), ("breakout", "wait"), ("breakout", "early"), ("breakout", "split")])
def test_signals_run_and_explain(candles, trigger, mode):
    cfg = load_config()
    cfg["strategy"]["trigger"] = trigger
    cfg["trap_check"]["entry_mode"] = mode
    strat = FourGateStrategy(cfg)
    df = strat.populate(candles)
    sig = strat.signals(df)
    assert set(sig.columns) == {"trigger", "side", "score", "blocked_by", "size_fraction"}
    # mọi lệnh bị bỏ qua phải có lý do
    assert (sig.loc[sig["side"] == "", "blocked_by"] != "").all()
    d = strat.evaluate(df, len(df) - 1, force_side=Side.LONG)
    assert {c.rule for c in d.checks} >= {"trend_ema", "rsi", "volume"}


def test_gate_blocks_and_scores_by_group(candles):
    cfg = load_config()
    strat = FourGateStrategy(cfg)
    df = strat.populate(candles)
    t = len(df) - 1
    d = strat.evaluate(df, t, force_side=Side.LONG)
    gate_fail = [c.rule for c in d.checks if c.role == "gate" and c.passed is False]
    assert all(any(b.startswith(r) for b in d.blocked_by) for r in gate_fail)
    groups = {c.group for c in d.checks if c.role == "score" and c.passed}
    assert d.score == len(groups)


def test_missing_data_rules_are_skipped(candles):
    strat = FourGateStrategy(load_config())
    df = strat.populate(candles)  # không có funding, OI
    d = strat.evaluate(df, len(df) - 1, force_side=Side.SHORT)
    by_rule = {c.rule: c for c in d.checks}
    assert by_rule["funding"].passed is None and by_rule["oi"].passed is None
    assert not any(b.startswith("funding") for b in d.blocked_by)


def test_off_rules_not_evaluated(candles):
    cfg = load_config()
    cfg["rules"]["rsi"]["role"] = "off"
    strat = FourGateStrategy(cfg)
    d = strat.evaluate(strat.populate(candles), 500, force_side=Side.LONG)
    assert "rsi" not in {c.rule for c in d.checks}


def test_unknown_rule_rejected():
    cfg = load_config()
    cfg["rules"]["magic"] = {"role": "gate", "group": "x"}
    with pytest.raises(KeyError):
        FourGateStrategy(cfg)


def test_strategy_no_lookahead(candles):
    cfg = load_config()
    cfg["strategy"]["trigger"] = "breakout"
    cfg["trap_check"]["entry_mode"] = "split"
    strat = FourGateStrategy(cfg)
    full = strat.populate(candles)
    for cut in (250, 401, 599):
        part = strat.populate(candles.iloc[: cut + 1])
        a, b = full.iloc[cut], part.iloc[-1]
        bad = [c for c in full.columns if not (a[c] == b[c] or (pd.isna(a[c]) and pd.isna(b[c])) or np.isclose(float(a[c]), float(b[c])))]
        assert not bad, bad
        assert strat.evaluate(full, cut).summary() == strat.evaluate(part, cut).summary()


def test_exit_on_cloud_and_breakeven(candles):
    strat = FourGateStrategy(load_config())
    df = strat.populate(candles)
    t = 400
    c, atr = df["close"].iat[t], df["atr"].iat[t]
    top = df["cloud_top"].iat[t]
    pos = Position(Side.LONG, entry_price=c - 2 * atr, entry_pos=t - 5, sl=c - 4 * atr)
    acts = strat.exit_actions(df, t, pos)
    if c < top:
        assert acts[0][0] is Action.EXIT
    else:
        assert acts[0][0] is Action.MOVE_SL_BREAKEVEN
