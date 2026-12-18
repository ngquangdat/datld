"""Chỉ báo động lượng / dao động: RSI, Stochastic RSI, CCI."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .core import highest, lowest, rma, sma


def rsi(df: pd.DataFrame, period: int = 14, column: str = "close") -> pd.Series:
    delta = df[column].diff()
    gain = rma(delta.clip(lower=0), period)
    loss = rma((-delta).clip(lower=0), period)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = gain / loss
        out = 100 - 100 / (1 + rs)
    # loss = 0 (chỉ tăng) -> 100; gain = loss = 0 (đi ngang tuyệt đối) -> 50
    out = out.where(loss != 0, 100.0)
    out = out.where(~((gain == 0) & (loss == 0)), 50.0)
    out[gain.isna()] = np.nan
    return out.rename("rsi")


def stoch_rsi(df: pd.DataFrame, rsi_period: int = 14, stoch: int = 14, k: int = 3, d: int = 3) -> pd.DataFrame:
    r = rsi(df, rsi_period)
    lo, hi = lowest(r, stoch), highest(r, stoch)
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = 100 * (r - lo) / (hi - lo)
    raw = raw.where(hi != lo, 50.0).where(~lo.isna()).clip(0.0, 100.0)
    k_line = sma(raw, k)
    return pd.DataFrame({"stoch_rsi_k": k_line, "stoch_rsi_d": sma(k_line, d)}, index=df.index)


def cci(df: pd.DataFrame, period: int = 20) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    mean = sma(tp, period)
    mad = tp.rolling(period, min_periods=period).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = (tp - mean) / (0.015 * mad)
    return out.where(mad != 0, 0.0).where(~mad.isna()).rename("cci")
