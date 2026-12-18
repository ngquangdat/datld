"""Chỉ báo khối lượng: Volume/SMA, tỷ lệ volume nến tăng/giảm, OBV, CVD."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .core import sma


def volume_stats(df: pd.DataFrame, sma_period: int = 20, updown_window: int = 20) -> pd.DataFrame:
    vol = df["volume"]
    vol_sma = sma(vol, sma_period)
    up_vol = vol.where(df["close"] > df["open"], 0.0)
    down_vol = vol.where(df["close"] < df["open"], 0.0)
    up_sum = up_vol.rolling(updown_window, min_periods=updown_window).sum()
    down_sum = down_vol.rolling(updown_window, min_periods=updown_window).sum()
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = vol / vol_sma
        updown = up_sum / down_sum
    return pd.DataFrame(
        {
            "vol_sma": vol_sma,
            "vol_ratio": ratio,
            "updown_vol_ratio": updown.replace([np.inf], np.nan),
        },
        index=df.index,
    )


def obv(df: pd.DataFrame) -> pd.Series:
    direction = np.sign(df["close"].diff()).fillna(0.0)
    return (direction * df["volume"]).cumsum().rename("obv")


def cvd(df: pd.DataFrame, window: int = 24) -> pd.DataFrame:
    """CVD xấp xỉ từ nến: delta = mua chủ động - bán chủ động = 2 * taker_buy_volume - volume.

    Cần cột ``taker_buy_volume`` (có sẵn trong dữ liệu nến Binance Futures).
    ``cvd`` là tổng tích luỹ từ đầu dữ liệu nên chỉ nên so sánh độ thay đổi;
    ``cvd_window`` là tổng delta trong ``window`` nến gần nhất.
    """
    if "taker_buy_volume" not in df:
        raise KeyError("cvd cần cột taker_buy_volume")
    delta = 2 * df["taker_buy_volume"] - df["volume"]
    return pd.DataFrame(
        {
            "delta": delta,
            "cvd": delta.cumsum(),
            "cvd_window": delta.rolling(window, min_periods=window).sum(),
        },
        index=df.index,
    )
