"""Biến động và độ mạnh xu hướng: ATR, ADX, Bollinger Bands."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .core import rma, sma, true_range


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    return rma(true_range(df), period).rename("atr")


def adx(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    # Nến đầu tiên không có nến trước: bỏ để khởi đầu RMA đúng như TradingView
    plus_dm.iloc[0] = np.nan
    minus_dm.iloc[0] = np.nan
    tr = true_range(df)
    tr.iloc[0] = np.nan
    tr_s = rma(tr, period)
    with np.errstate(divide="ignore", invalid="ignore"):
        plus_di = 100 * rma(plus_dm, period) / tr_s
        minus_di = 100 * rma(minus_dm, period) / tr_s
        di_sum = plus_di + minus_di
        dx = 100 * (plus_di - minus_di).abs() / di_sum
    dx = dx.where(di_sum != 0, 0.0).where(~di_sum.isna())
    return pd.DataFrame(
        {"plus_di": plus_di, "minus_di": minus_di, "adx": rma(dx, period)},
        index=df.index,
    )


def bollinger(df: pd.DataFrame, period: int = 20, std: float = 2.0, rank_window: int = 100) -> pd.DataFrame:
    """Bollinger Bands, độ rộng dải và thứ hạng độ rộng trong ``rank_window`` nến (0 = hẹp nhất)."""
    mid = sma(df["close"], period)
    dev = df["close"].rolling(period, min_periods=period).std(ddof=0)
    upper, lower = mid + std * dev, mid - std * dev
    width = (upper - lower) / mid
    rank = width.rolling(rank_window, min_periods=rank_window).rank(pct=True)
    return pd.DataFrame(
        {"bb_mid": mid, "bb_upper": upper, "bb_lower": lower, "bb_width": width, "bb_width_rank": rank},
        index=df.index,
    )
