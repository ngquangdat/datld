"""Lưu và cập nhật dữ liệu lịch sử dạng CSV nén (data/<SYMBOL>/<tên>.csv.gz).

Dùng CSV nén để không phụ thuộc thư viện ngoài; khi dữ liệu lớn có thể đổi sang
Parquet mà không ảnh hưởng phần còn lại vì mọi truy cập đi qua module này.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pandas as pd

from .binance_public import INTERVAL_MS, BinancePublic, to_ms, utc_today


class CandleStore:
    def __init__(self, root: str | Path = "data") -> None:
        self.root = Path(root)

    def path(self, symbol: str, name: str) -> Path:
        return self.root / symbol / f"{name}.csv.gz"

    def load(self, symbol: str, name: str) -> pd.DataFrame:
        p = self.path(symbol, name)
        if not p.exists():
            return pd.DataFrame()
        df = pd.read_csv(p, index_col=0, parse_dates=[0])
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        for col in ("close_time",):
            if col in df:
                df[col] = pd.to_datetime(df[col], utc=True)
        return df

    def save(self, symbol: str, name: str, df: pd.DataFrame) -> Path:
        p = self.path(symbol, name)
        p.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(p, compression="gzip")
        return p

    def merge_save(self, symbol: str, name: str, new: pd.DataFrame) -> pd.DataFrame:
        old = self.load(symbol, name)
        df = pd.concat([old, new]) if not old.empty else new
        df = df[~df.index.duplicated(keep="last")].sort_index()
        self.save(symbol, name, df)
        return df

    # ------------------------------------------------------- Cập nhật dần
    def update_klines(self, api: BinancePublic, symbol: str, interval: str, start: str) -> pd.DataFrame:
        name = f"klines_{interval}"
        old = self.load(symbol, name)
        since = to_ms(start)
        if not old.empty:
            since = max(since, int(old.index[-1].timestamp() * 1000) + INTERVAL_MS[interval])
        new = api.klines(symbol, interval, since)
        df = self.merge_save(symbol, name, new) if not new.empty else old
        check_gaps(df, interval)
        return df

    def update_funding(self, api: BinancePublic, symbol: str, start: str) -> pd.DataFrame:
        old = self.load(symbol, "funding")
        since = to_ms(start)
        if not old.empty:
            since = max(since, int(old.index[-1].timestamp() * 1000) + 1)
        new = api.funding_rates(symbol, since)
        return self.merge_save(symbol, "funding", new) if not new.empty else old

    def update_metrics(self, api: BinancePublic, symbol: str, start: str) -> pd.DataFrame:
        old = self.load(symbol, "metrics")
        first = pd.Timestamp(start).date()
        if not old.empty:
            first = max(first, old.index[-1].date() + timedelta(days=1))
        last = utc_today() - timedelta(days=1)  # file của hôm nay chưa có
        if first > last:
            return old
        new = api.metrics(symbol, first, last)
        return self.merge_save(symbol, "metrics", new) if not new.empty else old


def check_gaps(df: pd.DataFrame, interval: str) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Trả về các khoảng trống trong chuỗi nến (thường do sàn bảo trì)."""
    if len(df) < 2:
        return []
    step = pd.Timedelta(milliseconds=INTERVAL_MS[interval])
    diffs = df.index.to_series().diff()
    gaps = diffs[diffs > step]
    return [(ts - d, ts) for ts, d in gaps.items()]
