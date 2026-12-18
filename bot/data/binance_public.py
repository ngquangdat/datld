"""Tải dữ liệu thị trường công khai của Binance USDS-M Futures (không cần API key).

- Nến: ``GET /fapi/v1/klines`` (tối đa 1500 nến mỗi lần gọi).
- Funding rate lịch sử: ``GET /fapi/v1/fundingRate`` (tối đa 1000 bản ghi mỗi lần).
- Open Interest và tỷ lệ Long/Short: API chỉ giữ 30 ngày, nên lấy từ file
  ``metrics`` hằng ngày trên https://data.binance.vision.

Dữ liệu thị trường luôn lấy từ mainnet, kể cả khi bot giao dịch trên testnet,
vì nến testnet không phản ánh thị trường thật.
"""

from __future__ import annotations

import io
import logging
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from typing import Iterator

import pandas as pd
import requests

log = logging.getLogger(__name__)

FAPI = "https://fapi.binance.com"
VISION = "https://data.binance.vision"

KLINE_LIMIT = 1500
FUNDING_LIMIT = 1000

INTERVAL_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
}

KLINE_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "trades",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
]


def to_ms(value: str | datetime | date | int) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        value = pd.Timestamp(value)
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return int(ts.timestamp() * 1000)


class BinancePublic:
    def __init__(
        self,
        base_url: str = FAPI,
        vision_url: str = VISION,
        session: requests.Session | None = None,
        timeout: float = 15.0,
        max_retries: int = 5,
        pause: float = 0.25,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.vision_url = vision_url.rstrip("/")
        self.session = session or requests.Session()
        self.timeout = timeout
        self.max_retries = max_retries
        self.pause = pause

    # ------------------------------------------------------------------ HTTP
    def _get(self, url: str, params: dict | None = None) -> requests.Response:
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt == self.max_retries:
                    raise
                wait = min(2**attempt, 30)
                log.warning("Lỗi mạng %s, thử lại sau %ss (%s/%s)", exc, wait, attempt, self.max_retries)
                time.sleep(wait)
                continue
            if resp.status_code in (418, 429):
                # Vượt giới hạn tần suất: chờ đúng thời gian Binance yêu cầu, không dồn dập
                wait = int(resp.headers.get("Retry-After", 60))
                log.warning("Binance báo HTTP %s, chờ %ss", resp.status_code, wait)
                time.sleep(wait)
                continue
            if resp.status_code >= 500 and attempt < self.max_retries:
                time.sleep(min(2**attempt, 30))
                continue
            return resp
        raise RuntimeError(f"Không lấy được {url} sau {self.max_retries} lần")

    def _get_json(self, path: str, params: dict) -> list:
        resp = self._get(f"{self.base_url}{path}", params)
        if resp.status_code != 200:
            raise RuntimeError(f"{path} trả về HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    # ----------------------------------------------------------------- Nến
    def klines(
        self,
        symbol: str,
        interval: str,
        start: str | datetime | int,
        end: str | datetime | int | None = None,
        now_ms: int | None = None,
    ) -> pd.DataFrame:
        """Tải nến từ ``start`` (gồm) tới ``end`` (không gồm). Chỉ trả về nến ĐÃ ĐÓNG."""
        if interval not in INTERVAL_MS:
            raise ValueError(f"interval không hỗ trợ: {interval}")
        step = INTERVAL_MS[interval]
        now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        start_ms = to_ms(start)
        end_ms = to_ms(end) if end is not None else now_ms
        rows: list[list] = []
        cursor = start_ms
        while cursor < end_ms:
            batch = self._get_json(
                "/fapi/v1/klines",
                {
                    "symbol": symbol,
                    "interval": interval,
                    "startTime": cursor,
                    "endTime": end_ms - 1,
                    "limit": KLINE_LIMIT,
                },
            )
            if not batch:
                break
            rows.extend(batch)
            last_open = int(batch[-1][0])
            if len(batch) < KLINE_LIMIT:
                break
            cursor = last_open + step
            time.sleep(self.pause)
        df = klines_to_frame(rows)
        if df.empty:
            return df
        # Bỏ nến chưa đóng: close_time của nến đang chạy nằm sau thời điểm hiện tại
        closed = df["close_time"] < pd.Timestamp(now_ms, unit="ms", tz="UTC")
        return df[closed & (df.index < pd.Timestamp(end_ms, unit="ms", tz="UTC"))]

    # -------------------------------------------------------------- Funding
    def funding_rates(
        self, symbol: str, start: str | datetime | int, end: str | datetime | int | None = None
    ) -> pd.DataFrame:
        start_ms = to_ms(start)
        end_ms = to_ms(end) if end is not None else int(time.time() * 1000)
        rows: list[dict] = []
        cursor = start_ms
        while cursor < end_ms:
            batch = self._get_json(
                "/fapi/v1/fundingRate",
                {"symbol": symbol, "startTime": cursor, "endTime": end_ms - 1, "limit": FUNDING_LIMIT},
            )
            if not batch:
                break
            rows.extend(batch)
            if len(batch) < FUNDING_LIMIT:
                break
            cursor = int(batch[-1]["fundingTime"]) + 1
            time.sleep(self.pause)
        if not rows:
            return pd.DataFrame(columns=["funding_rate", "mark_price"]).rename_axis("funding_time")
        df = pd.DataFrame(rows)
        df["funding_time"] = pd.to_datetime(df["fundingTime"].astype("int64"), unit="ms", utc=True)
        df["funding_rate"] = df["fundingRate"].astype(float)
        df["mark_price"] = pd.to_numeric(df.get("markPrice"), errors="coerce")
        out = df.set_index("funding_time")[["funding_rate", "mark_price"]]
        return out[~out.index.duplicated(keep="last")].sort_index()

    # -------------------------------------------------------------- Metrics
    def metrics_day(self, symbol: str, day: date) -> pd.DataFrame | None:
        """File metrics một ngày (OI, tỷ lệ Long/Short). Trả về None nếu ngày đó chưa có file."""
        d = day.isoformat()
        url = f"{self.vision_url}/data/futures/um/daily/metrics/{symbol}/{symbol}-metrics-{d}.zip"
        resp = self._get(url)
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise RuntimeError(f"metrics {symbol} {d}: HTTP {resp.status_code}")
        return parse_metrics_zip(resp.content)

    def metrics(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        frames = []
        missing = 0
        for day in _days(start, end):
            part = self.metrics_day(symbol, day)
            if part is None:
                missing += 1
                continue
            frames.append(part)
            time.sleep(self.pause)
        if missing:
            log.info("metrics %s: %s ngày không có file", symbol, missing)
        if not frames:
            return pd.DataFrame()
        out = pd.concat(frames).sort_index()
        return out[~out.index.duplicated(keep="last")]

    # ------------------------------------------------- Dữ liệu gần đây (bot chạy)
    def symbol_rules(self) -> dict:
        """Luật giao dịch mọi cặp từ /fapi/v1/exchangeInfo (dùng cho paper trading)."""
        from ..risk import SymbolRules

        out = {}
        for s in self._get_json("/fapi/v1/exchangeInfo", {})["symbols"]:
            f = {x["filterType"]: x for x in s["filters"]}
            lot = f.get("MARKET_LOT_SIZE", f.get("LOT_SIZE"))
            if not lot or "PRICE_FILTER" not in f:
                continue
            out[s["symbol"]] = SymbolRules(step_size=float(lot["stepSize"]), tick_size=float(f["PRICE_FILTER"]["tickSize"]),
                                           min_qty=float(lot["minQty"]),
                                           min_notional=float(f.get("MIN_NOTIONAL", {}).get("notional", 5)))
        return out

    def recent_klines(self, symbol: str, interval: str, limit: int) -> pd.DataFrame:
        """``limit`` nến đã đóng gần nhất."""
        now = int(time.time() * 1000)
        return self.klines(symbol, interval, now - (limit + 1) * INTERVAL_MS[interval], now_ms=now)

    def open_interest_recent(self, symbol: str, period: str, limit: int = 500) -> pd.DataFrame:
        """OI gần đây từ /futures/data/openInterestHist (Binance chỉ giữ 30 ngày).

        Trả về cùng tên cột với file metrics (``sum_open_interest``) để dùng chung ``attach_metrics``.
        """
        rows = self._get_json("/futures/data/openInterestHist",
                              {"symbol": symbol, "period": period, "limit": min(limit, 500)})
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        df["create_time"] = pd.to_datetime(df["timestamp"].astype("int64"), unit="ms", utc=True)
        df["sum_open_interest"] = df["sumOpenInterest"].astype(float)
        return df.set_index("create_time")[["sum_open_interest"]].sort_index()


def klines_to_frame(rows: list[list]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=KLINE_COLUMNS[1:-1]).rename_axis("open_time")
    df = pd.DataFrame(rows, columns=KLINE_COLUMNS).drop(columns="ignore")
    df["open_time"] = pd.to_datetime(df["open_time"].astype("int64"), unit="ms", utc=True)
    df["close_time"] = pd.to_datetime(df["close_time"].astype("int64"), unit="ms", utc=True)
    for col in ("open", "high", "low", "close", "volume", "quote_volume", "taker_buy_volume", "taker_buy_quote_volume"):
        df[col] = df[col].astype(float)
    df["trades"] = df["trades"].astype("int64")
    df = df.set_index("open_time").sort_index()
    return df[~df.index.duplicated(keep="last")]


def parse_metrics_zip(content: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = zf.namelist()[0]
        with zf.open(name) as fh:
            df = pd.read_csv(fh)
    df["create_time"] = pd.to_datetime(df["create_time"], utc=True)
    df = df.drop(columns=[c for c in ("symbol",) if c in df]).set_index("create_time")
    return df.apply(pd.to_numeric, errors="coerce")


def _days(start: date, end: date) -> Iterator[date]:
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def utc_today() -> date:
    return datetime.now(timezone.utc).date()
