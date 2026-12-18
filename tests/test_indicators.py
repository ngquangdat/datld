import numpy as np
import pandas as pd
import pytest

from bot.indicators import (
    adx,
    atr,
    bollinger,
    cci,
    compute,
    cvd,
    ichimoku,
    macd,
    obv,
    rsi,
    stoch_rsi,
    volume_stats,
    vwap,
)
from bot.config import load_config


def _frame(close):
    close = np.asarray(close, dtype=float)
    return pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1.0})


def test_rsi_only_up_is_100():
    assert rsi(_frame(np.arange(1, 40))).iloc[-1] == pytest.approx(100)


def test_rsi_only_down_is_0():
    assert rsi(_frame(np.arange(40, 1, -1))).iloc[-1] == pytest.approx(0)


def test_rsi_flat_is_50():
    assert rsi(_frame([5.0] * 30)).iloc[-1] == pytest.approx(50)


def test_rsi_matches_wilder_loop(candles):
    c = candles["close"].to_numpy()
    d = np.diff(c)
    g, l = np.clip(d, 0, None), np.clip(-d, 0, None)
    ag, al = g[:14].mean(), l[:14].mean()
    for i in range(14, len(d)):
        ag = (ag * 13 + g[i]) / 14
        al = (al * 13 + l[i]) / 14
    expected = 100 - 100 / (1 + ag / al)
    assert rsi(candles).iloc[-1] == pytest.approx(expected)


def test_rsi_range(candles):
    r = rsi(candles).dropna()
    assert r.between(0, 100).all()
    assert rsi(candles).iloc[:14].isna().all()


def test_atr_matches_wilder_loop(candles):
    h, l, c = (candles[k].to_numpy() for k in ("high", "low", "close"))
    tr = np.r_[h[0] - l[0], np.maximum.reduce([h[1:] - l[1:], abs(h[1:] - c[:-1]), abs(l[1:] - c[:-1])])]
    a = tr[:14].mean()
    for i in range(14, len(tr)):
        a = (a * 13 + tr[i]) / 14
    assert atr(candles).iloc[-1] == pytest.approx(a)


def test_macd_hist_is_line_minus_signal(candles):
    m = macd(candles)
    np.testing.assert_allclose(m["macd_hist"], m["macd"] - m["macd_signal"], equal_nan=True)
    assert m["macd_signal"].first_valid_index() == candles.index[26 - 1 + 9 - 1]


def test_ichimoku_lines_and_shift(candles):
    ich = ichimoku(candles)
    t = 300
    hi9, lo9 = candles["high"].iloc[t - 8 : t + 1].max(), candles["low"].iloc[t - 8 : t + 1].min()
    assert ich["tenkan"].iloc[t] == pytest.approx((hi9 + lo9) / 2)
    # Mây tại t = giá trị tính ở t - 25 (displacement 26)
    src = t - 25
    expected_a = (ich["tenkan"].iloc[src] + ich["kijun"].iloc[src]) / 2
    assert ich["senkou_a"].iloc[t] == pytest.approx(expected_a)
    hi52 = candles["high"].iloc[src - 51 : src + 1].max()
    lo52 = candles["low"].iloc[src - 51 : src + 1].min()
    assert ich["senkou_b"].iloc[t] == pytest.approx((hi52 + lo52) / 2)
    assert (ich["cloud_top"].dropna() >= ich["cloud_bottom"].dropna()).all()
    assert "chikou" not in ich


def test_adx_range_and_strong_trend():
    up = np.linspace(100, 200, 120)
    df = pd.DataFrame({"open": up, "high": up + 0.5, "low": up - 0.5, "close": up, "volume": 1.0})
    a = adx(df)
    assert a["adx"].iloc[-1] > 50
    assert a["plus_di"].iloc[-1] > a["minus_di"].iloc[-1]


def test_adx_bounds(candles):
    a = adx(candles).dropna()
    assert a["adx"].between(0, 100).all()


def test_bollinger(candles):
    b = bollinger(candles)
    t = 200
    window = candles["close"].iloc[t - 19 : t + 1]
    assert b["bb_mid"].iloc[t] == pytest.approx(window.mean())
    assert b["bb_upper"].iloc[t] == pytest.approx(window.mean() + 2 * window.std(ddof=0))
    assert b["bb_width_rank"].dropna().between(0, 1).all()


def test_volume_stats(candles):
    v = volume_stats(candles)
    t = 100
    assert v["vol_ratio"].iloc[t] == pytest.approx(candles["volume"].iloc[t] / candles["volume"].iloc[t - 19 : t + 1].mean())
    w = candles.iloc[t - 19 : t + 1]
    up = w.loc[w["close"] > w["open"], "volume"].sum()
    down = w.loc[w["close"] < w["open"], "volume"].sum()
    assert v["updown_vol_ratio"].iloc[t] == pytest.approx(up / down)


def test_obv():
    df = pd.DataFrame({"close": [1.0, 2.0, 1.5, 1.5, 3.0], "volume": [10.0, 20.0, 5.0, 7.0, 1.0]})
    assert obv(df).tolist() == [0.0, 20.0, 15.0, 15.0, 16.0]


def test_cvd():
    df = pd.DataFrame({"volume": [10.0, 10.0], "taker_buy_volume": [7.0, 2.0]})
    out = cvd(df, window=2)
    assert out["delta"].tolist() == [4.0, -6.0]
    assert out["cvd"].tolist() == [4.0, -2.0]
    assert out["cvd_window"].iloc[-1] == -2.0


def test_vwap_resets_weekly(candles):
    v = vwap(candles, "W")
    monday = candles.index[candles.index.dayofweek == 0][0]
    monday = candles.index[(candles.index >= monday.normalize())][0]
    row = candles.loc[monday]
    assert v.loc[monday] == pytest.approx((row["high"] + row["low"] + row["close"]) / 3)


def test_stoch_rsi_and_cci_bounds(candles):
    s = stoch_rsi(candles).dropna()
    assert s.stack().between(0, 100).all()
    c = cci(candles)
    t = 150
    tp = ((candles["high"] + candles["low"] + candles["close"]) / 3).iloc[t - 19 : t + 1]
    expected = (tp.iloc[-1] - tp.mean()) / (0.015 * (tp - tp.mean()).abs().mean())
    assert c.iloc[t] == pytest.approx(expected)


def test_compute_respects_roles(candles):
    cfg = load_config()
    out = compute(candles, cfg["features"])
    assert {"ema_200", "macd_hist", "rsi", "adx", "atr", "cloud_top", "vol_ratio", "cvd_window"} <= set(out.columns)
    assert "obv" not in out and "cci" not in out  # role: off
    everything = compute(candles, cfg["features"], include_off=True)
    assert {"obv", "cci", "vwap", "stoch_rsi_k"} <= set(everything.columns)


def test_compute_unknown_feature(candles):
    with pytest.raises(KeyError):
        compute(candles, {"magic": {"role": "gate", "group": "x"}})
