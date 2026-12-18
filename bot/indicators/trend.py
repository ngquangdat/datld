"""Chỉ báo xu hướng: EMA, MACD, Ichimoku, VWAP."""

from __future__ import annotations

import pandas as pd

from .core import ema, highest, lowest


def ema_set(df: pd.DataFrame, fast: int = 20, slow: int = 50, trend: int = 200) -> pd.DataFrame:
    close = df["close"]
    return pd.DataFrame(
        {
            f"ema_{fast}": ema(close, fast),
            f"ema_{slow}": ema(close, slow),
            f"ema_{trend}": ema(close, trend),
        },
        index=df.index,
    )


def macd(df: pd.DataFrame, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(df["close"], fast) - ema(df["close"], slow)
    sig = ema(line, signal)
    return pd.DataFrame(
        {"macd": line, "macd_signal": sig, "macd_hist": line - sig},
        index=df.index,
    )


def ichimoku(
    df: pd.DataFrame,
    tenkan: int = 9,
    kijun: int = 26,
    senkou_b: int = 52,
    displacement: int = 26,
) -> pd.DataFrame:
    """Ichimoku không có look-ahead.

    ``senkou_a`` / ``senkou_b`` là mây tại chính nến t, tức giá trị đã tính từ
    ``displacement - 1`` nến trước rồi vẽ dời tới t (giống cách TradingView vẽ).
    Chikou span không được tính vì nó so với giá tương lai so với vị trí vẽ.
    """
    t = (highest(df["high"], tenkan) + lowest(df["low"], tenkan)) / 2
    k = (highest(df["high"], kijun) + lowest(df["low"], kijun)) / 2
    lead_a = (t + k) / 2
    lead_b = (highest(df["high"], senkou_b) + lowest(df["low"], senkou_b)) / 2
    shift = displacement - 1
    span_a = lead_a.shift(shift)
    span_b = lead_b.shift(shift)
    return pd.DataFrame(
        {
            "tenkan": t,
            "kijun": k,
            "senkou_a": span_a,
            "senkou_b": span_b,
            "cloud_top": pd.concat([span_a, span_b], axis=1).max(axis=1, skipna=False),
            "cloud_bottom": pd.concat([span_a, span_b], axis=1).min(axis=1, skipna=False),
        },
        index=df.index,
    )


def vwap(df: pd.DataFrame, anchor: str = "W") -> pd.Series:
    """VWAP neo theo chu kỳ (W = tuần bắt đầu thứ Hai UTC, D = ngày UTC).

    Cần index kiểu DatetimeIndex (thời điểm mở nến, UTC).
    """
    if not isinstance(df.index, pd.DatetimeIndex):
        raise TypeError("vwap cần DatetimeIndex")
    tp = (df["high"] + df["low"] + df["close"]) / 3
    period = df.index.tz_localize(None).to_period(anchor) if df.index.tz is not None else df.index.to_period(anchor)
    pv = (tp * df["volume"]).groupby(period).cumsum()
    vol = df["volume"].groupby(period).cumsum()
    return (pv / vol).rename("vwap")
