import numpy as np
import pandas as pd
import pytest

from bot.backtest import Backtester, compare, summarize, trap_study, variants, write_report
from bot.config import load_config
from bot.strategy import Action, Decision, Side


def _flat(n=360, price=100.0):
    idx = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC", name="open_time")
    rng = np.random.default_rng(1)
    close = price + rng.normal(0, 0.05, n)
    df = pd.DataFrame({"open": close, "high": close + 0.3, "low": close - 0.3, "close": close,
                       "volume": 100.0, "taker_buy_volume": 50.0}, index=idx)
    return df


class Scripted:
    """Thay chiến lược bằng kịch bản: vào LONG ở nến ``at``, không thoát chủ động."""

    def __init__(self, bt, at, side=Side.LONG):
        self.real = bt.strategy
        self.at, self.side = at, side

    def populate(self, df):
        return self.real.populate(df)

    def evaluate(self, df, t, force_side=None):
        if t == self.at:
            return Decision(time=df.index[t], side=self.side, trigger="test", score=9, min_score=0)
        return Decision(time=df.index[t], side=None)

    def exit_actions(self, df, t, pos):
        return [(Action.HOLD, "")]


def _run(df, at, cfg=None, funding=None, side=Side.LONG):
    cfg = cfg or load_config()
    bt = Backtester(cfg, "TEST", initial_equity=3000)
    bt.strategy = Scripted(bt, at, side)
    return bt, bt.run(df, funding)


def test_tp_fill_fees_and_pnl():
    df = _flat()
    at = 320
    df.iloc[at + 1, df.columns.get_loc("open")] = 100.0
    df.iloc[at + 3, df.columns.get_loc("high")] = 150.0  # chạm TP
    bt, res = _run(df, at)
    tr = res.trades.iloc[0]
    assert tr.exit_reason == "tp"
    entry = 100.0 * (1 + bt.slip)
    assert tr.entry_price == pytest.approx(entry)
    assert tr.entry_time == df.index[at + 1]
    exit_px = (entry + (tr.tp - entry)) * (1 - bt.slip)
    gross = (exit_px - entry) * tr.qty
    fees = bt.fee * tr.qty * (entry + exit_px)
    assert tr.pnl == pytest.approx(gross - fees)
    assert res.equity.iloc[-1] == pytest.approx(3000 + tr.pnl)
    assert 1.5 < tr.r_multiple < 2.0  # 2R trước phí và trượt giá


def test_sl_first_when_both_hit():
    df = _flat()
    at = 320
    df.iloc[at + 2, df.columns.get_loc("high")] = 150.0
    df.iloc[at + 2, df.columns.get_loc("low")] = 50.0
    _, res = _run(df, at)
    assert res.trades.iloc[0].exit_reason == "sl"
    assert res.trades.iloc[0].r_multiple < -1.0  # thêm phí, trượt giá


def test_gap_through_sl_fills_at_open():
    df = _flat()
    at = 320
    df.iloc[at + 2, df.columns.get_loc("open")] = 90.0
    df.iloc[at + 2, df.columns.get_loc("low")] = 89.0
    df.iloc[at + 2, df.columns.get_loc("high")] = 91.0
    bt, res = _run(df, at)
    assert res.trades.iloc[0].exit_price == pytest.approx(90.0 * (1 - bt.slip))


def test_funding_long_pays_positive_rate():
    df = _flat()
    at = 320
    f = pd.DataFrame({"funding_rate": [0.001]}, index=pd.DatetimeIndex([df.index[at + 5] + pd.Timedelta(minutes=1)], tz="UTC"))
    _, res = _run(df, at, funding=f)
    tr = res.trades.iloc[0]
    assert tr.funding < 0
    assert tr.funding == pytest.approx(-0.001 * tr.qty * df["close"].iat[at + 5])
    _, res_s = _run(df, at, funding=f, side=Side.SHORT)
    assert res_s.trades.iloc[0].funding > 0


def test_no_trade_before_warmup_and_end_close():
    df = _flat()
    _, res = _run(df, at=10)
    assert res.trades.empty
    _, res = _run(df, at=340)
    assert res.trades.iloc[0].exit_reason == "end_of_data"


def test_backtest_no_lookahead(candles):
    cfg = load_config()
    full = Backtester(cfg, "X").run(candles)
    cut = 520
    part = Backtester(cfg, "X").run(candles.iloc[:cut])
    done = full.trades[pd.to_datetime(full.trades["exit_time"]) < candles.index[cut - 2]]
    got = part.trades[part.trades["exit_reason"] != "end_of_data"]
    got = got[pd.to_datetime(got["exit_time"]) < candles.index[cut - 2]]
    pd.testing.assert_frame_equal(done.reset_index(drop=True), got.reset_index(drop=True))


@pytest.mark.parametrize("trigger,mode", [("macd", "wait"), ("breakout", "early"), ("breakout", "split")])
def test_full_backtest_runs(candles, trigger, mode, tmp_path):
    cfg = load_config()
    cfg["strategy"]["trigger"] = trigger
    cfg["trap_check"]["entry_mode"] = mode
    res = Backtester(cfg, "BTCUSDT").run(candles)
    s = summarize(res)
    assert s["trades"] == len(res.trades)
    assert 0 <= s["max_drawdown"] < 1
    if not res.trades.empty:
        assert (res.trades["risk_usd"] <= 0.02 * 3000 * 1.5).all()
    out = write_report([res], tmp_path / "r.html")
    assert "<svg" in out.read_text() or res.trades.empty


def test_variants_cover_every_rule():
    cfg = load_config()
    names = [n for n, _ in variants(cfg)]
    assert names[0] == "baseline"
    for rule, r in cfg["rules"].items():
        if r["role"] == "off":
            assert f"+{rule} (gate)" in names
        else:
            assert f"-{rule}" in names
    assert "trigger=breakout/split" in names


def test_compare_small(candles):
    cfg = load_config()
    cfg["rules"] = {k: v for k, v in cfg["rules"].items() if k in ("trend_ema", "rsi", "volume")}
    table = compare(cfg, {"A": (candles, None)})
    assert "baseline" in table.index and "-rsi" in table.index
    assert {"pf_oos", "trades", "keep?"} <= set(table.columns)


def test_trap_study_structure():
    from conftest import make_candles

    out = trap_study(load_config(), make_candles(3000, seed=3))
    ev = out["events"]
    if not ev.empty:
        assert {"status_1", "status_3", "ret_12", "wait_cost_3"} <= set(ev.columns)
        assert set(ev["status_3"]) <= {"confirmed", "trap", "unclear"}
        assert "verdict" in out
