"""Ghép funding rate và metrics (OI, Long/Short) vào bảng nến mà không nhìn trước.

Nến mở lúc t đóng lúc ``close_time``. Bot ra quyết định khi nến đóng, nên chỉ
được dùng bản ghi có thời điểm <= close_time của nến đó (merge_asof backward).
"""

from __future__ import annotations

import pandas as pd


def _asof(candles: pd.DataFrame, other: pd.DataFrame, columns: dict[str, str]) -> pd.DataFrame:
    if other is None or other.empty:
        return candles
    cols = {src: dst for src, dst in columns.items() if src in other}
    if not cols:
        return candles
    right = other[list(cols)].rename(columns=cols).sort_index()
    right = right.reset_index(names="_ts")
    right["_ts"] = pd.to_datetime(right["_ts"], utc=True).astype("datetime64[ns, UTC]")
    left = candles.reset_index()
    key = "close_time" if "close_time" in left else left.columns[0]
    left["_key"] = pd.to_datetime(left[key], utc=True).astype("datetime64[ns, UTC]")
    merged = pd.merge_asof(
        left.sort_values("_key"), right, left_on="_key", right_on="_ts", direction="backward"
    )
    merged = merged.drop(columns=["_key", "_ts"]).set_index(candles.index.name or "open_time")
    merged.index = candles.index
    return merged


def attach_funding(candles: pd.DataFrame, funding: pd.DataFrame) -> pd.DataFrame:
    """Thêm cột ``funding_rate``: funding gần nhất đã chốt tính tới lúc nến đóng."""
    return _asof(candles, funding, {"funding_rate": "funding_rate"})


def attach_metrics(candles: pd.DataFrame, metrics: pd.DataFrame) -> pd.DataFrame:
    """Thêm ``open_interest`` và ``top_long_short_ratio`` từ file metrics."""
    return _asof(
        candles,
        metrics,
        {
            "sum_open_interest": "open_interest",
            "sum_toptrader_long_short_ratio": "top_long_short_ratio",
        },
    )
