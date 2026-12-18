"""Các phép trung bình nền tảng.

Mọi hàm ở đây chỉ dùng dữ liệu từ quá khứ tới nến hiện tại: giá trị tại nến t
không đổi khi có thêm nến sau t. ``tests/test_lookahead.py`` kiểm tra điều này.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    """EMA kiểu TradingView: hệ số 2/(n+1), giá trị đầu tiên là SMA của n nến đầu."""
    return _seeded_recursive(s, alpha=2.0 / (n + 1), n=n)


def rma(s: pd.Series, n: int) -> pd.Series:
    """Trung bình Wilder (RMA) dùng trong RSI, ATR, ADX: hệ số 1/n, khởi đầu bằng SMA."""
    return _seeded_recursive(s, alpha=1.0 / n, n=n)


def _seeded_recursive(s: pd.Series, alpha: float, n: int) -> pd.Series:
    values = s.to_numpy(dtype=float)
    out = np.full(values.shape, np.nan)
    valid = np.flatnonzero(~np.isnan(values))
    if len(valid) < n:
        return pd.Series(out, index=s.index)
    start = valid[0]
    seed_end = start + n  # n giá trị đầu tiên không NaN liên tiếp
    if np.isnan(values[start:seed_end]).any():
        raise ValueError("chuỗi đầu vào có NaN xen giữa, hãy làm sạch dữ liệu trước")
    prev = values[start:seed_end].mean()
    out[seed_end - 1] = prev
    for i in range(seed_end, len(values)):
        v = values[i]
        if np.isnan(v):
            out[i] = prev
            continue
        prev = alpha * v + (1.0 - alpha) * prev
        out[i] = prev
    return pd.Series(out, index=s.index)


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    ranges = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    )
    return ranges.max(axis=1, skipna=True)


def highest(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).max()


def lowest(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).min()
