"""Tính chỉ báo theo cấu hình ``features``.

``compute(df, features)`` trả về DataFrame gồm các cột nến gốc cộng cột chỉ báo
của mọi feature có ``role`` khác ``off`` (hoặc tất cả, nếu ``include_off=True``).
"""

from __future__ import annotations

from typing import Any, Callable

import pandas as pd

from .momentum import cci, rsi, stoch_rsi
from .trend import ema_set, ichimoku, macd, vwap
from .volatility import adx, atr, bollinger
from .volume import cvd, obv, volume_stats

REQUIRED_COLUMNS = ("open", "high", "low", "close", "volume")


def _frame(x: pd.Series | pd.DataFrame) -> pd.DataFrame:
    return x.to_frame() if isinstance(x, pd.Series) else x


_REGISTRY: dict[str, Callable[..., pd.Series | pd.DataFrame]] = {
    "ema": lambda df, p: ema_set(df, **p),
    "macd": lambda df, p: macd(df, **p),
    "ichimoku": lambda df, p: ichimoku(df, **p),
    "vwap": lambda df, p: vwap(df, **p),
    "rsi": lambda df, p: rsi(df, **p),
    "stoch_rsi": lambda df, p: stoch_rsi(
        df, rsi_period=p.get("rsi", 14), stoch=p.get("stoch", 14), k=p.get("k", 3), d=p.get("d", 3)
    ),
    "cci": lambda df, p: cci(df, **p),
    "atr": lambda df, p: atr(df, **p),
    "adx": lambda df, p: adx(df, **p),
    "bollinger": lambda df, p: bollinger(df, **p),
    "volume": lambda df, p: volume_stats(df, sma_period=p.get("sma", 20), updown_window=p.get("updown_window", 20)),
    "obv": lambda df, p: obv(df),
    "cvd": lambda df, p: cvd(df, **p),
}

AVAILABLE = tuple(sorted(_REGISTRY))


def compute(df: pd.DataFrame, features: dict[str, Any], include_off: bool = False) -> pd.DataFrame:
    missing = [c for c in REQUIRED_COLUMNS if c not in df]
    if missing:
        raise KeyError(f"thiếu cột nến: {missing}")
    parts = [df]
    for name, feat in features.items():
        if feat.get("role") == "off" and not include_off:
            continue
        if name not in _REGISTRY:
            raise KeyError(f"chưa có chỉ báo {name!r}; có sẵn: {', '.join(AVAILABLE)}")
        parts.append(_frame(_REGISTRY[name](df, dict(feat.get("params") or {}))))
    out = pd.concat(parts, axis=1)
    dup = out.columns[out.columns.duplicated()].tolist()
    if dup:
        raise ValueError(f"trùng tên cột chỉ báo: {dup}")
    return out


__all__ = [
    "AVAILABLE",
    "adx",
    "atr",
    "bollinger",
    "cci",
    "compute",
    "cvd",
    "ema_set",
    "ichimoku",
    "macd",
    "obv",
    "rsi",
    "stoch_rsi",
    "volume_stats",
    "vwap",
]
