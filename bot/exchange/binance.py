"""Kết nối Binance USDⓈ-M Futures qua REST có ký HMAC-SHA256.

- Testnet: https://demo-fapi.binance.com, mainnet: https://fapi.binance.com
- SL/TP đặt bằng lệnh điều kiện ``POST /fapi/v1/algoOrder`` (algoType=CONDITIONAL),
  ``closePosition=true``, ``workingType=MARK_PRICE``.
- Mọi lệnh của bot có client id bắt đầu bằng ``fb-`` để phân biệt với lệnh đặt tay.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from urllib.parse import urlencode

import pandas as pd
import requests

from ..data.binance_public import klines_to_frame
from ..risk import SymbolRules
from .base import AlgoOrder, ExchangeError, Fill, PositionInfo

log = logging.getLogger(__name__)

BASE_URLS = {"mainnet": "https://fapi.binance.com", "testnet": "https://demo-fapi.binance.com"}


def _fmt(x: float) -> str:
    return f"{x:.10f}".rstrip("0").rstrip(".")


class BinanceFutures:
    def __init__(self, api_key: str, api_secret: str, env: str = "testnet",
                 session: requests.Session | None = None, recv_window: int = 5000, timeout: float = 10.0):
        if env not in BASE_URLS:
            raise ValueError(f"env phải là testnet hoặc mainnet, nhận {env!r}")
        if not api_key or not api_secret:
            raise ValueError("thiếu BINANCE_API_KEY / BINANCE_API_SECRET trong .env")
        self.name = f"binance-{env}"
        self.env = env
        self.base = BASE_URLS[env]
        self.key, self.secret = api_key, api_secret.encode()
        self.session = session or requests.Session()
        self.session.headers.update({"X-MBX-APIKEY": api_key})
        self.recv_window, self.timeout = recv_window, timeout
        self.time_offset = 0
        self._rules: dict[str, SymbolRules] = {}

    # ------------------------------------------------------------ HTTP
    def sync_time(self) -> None:
        server = self._request("GET", "/fapi/v1/time", signed=False)["serverTime"]
        self.time_offset = int(server) - int(time.time() * 1000)

    def _request(self, method: str, path: str, params: dict | None = None, signed: bool = True, _retry: bool = True):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        for k, v in list(params.items()):
            if isinstance(v, bool):
                params[k] = "true" if v else "false"
            elif isinstance(v, float):
                params[k] = _fmt(v)
        if signed:
            params["timestamp"] = int(time.time() * 1000) + self.time_offset
            params["recvWindow"] = self.recv_window
            query = urlencode(params)
            sig = hmac.new(self.secret, query.encode(), hashlib.sha256).hexdigest()
            query = f"{query}&signature={sig}"
        else:
            query = urlencode(params)
        url = f"{self.base}{path}" + (f"?{query}" if query else "")
        for attempt in range(4):
            try:
                resp = self.session.request(method, url, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt == 3:
                    raise ExchangeError(f"lỗi mạng {path}: {exc}") from exc
                time.sleep(2 ** attempt)
                continue
            if resp.status_code in (418, 429):
                wait = int(resp.headers.get("Retry-After", 30))
                log.warning("Binance giới hạn tần suất (%s), chờ %ss", resp.status_code, wait)
                time.sleep(wait)
                continue
            if resp.status_code >= 500 and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            break
        try:
            data = resp.json()
        except ValueError:
            raise ExchangeError(f"{path}: HTTP {resp.status_code} {resp.text[:200]}")
        if isinstance(data, dict) and "code" in data and int(data["code"]) < 0:
            code = int(data["code"])
            if code == -1021 and _retry:  # lệch giờ
                self.sync_time()
                return self._request(method, path, params={k: v for k, v in params.items()
                                                            if k not in ("timestamp", "recvWindow")},
                                     signed=signed, _retry=False)
            raise ExchangeError(data.get("msg", "lỗi không rõ"), code)
        if resp.status_code >= 400:
            raise ExchangeError(f"{path}: HTTP {resp.status_code} {resp.text[:200]}")
        return data

    # ------------------------------------------------------------ thông tin
    def preflight_info(self) -> dict:
        dual = self._request("GET", "/fapi/v1/positionSide/dual")["dualSidePosition"]
        multi = self._request("GET", "/fapi/v1/multiAssetsMargin")["multiAssetsMargin"]
        return {"hedge_mode": bool(dual), "multi_assets": bool(multi)}

    def symbol_rules(self, symbol: str) -> SymbolRules:
        if not self._rules:
            info = self._request("GET", "/fapi/v1/exchangeInfo", signed=False)
            for s in info["symbols"]:
                f = {x["filterType"]: x for x in s["filters"]}
                self._rules[s["symbol"]] = SymbolRules(
                    step_size=float(f.get("MARKET_LOT_SIZE", f["LOT_SIZE"])["stepSize"]),
                    tick_size=float(f["PRICE_FILTER"]["tickSize"]),
                    min_qty=float(f.get("MARKET_LOT_SIZE", f["LOT_SIZE"])["minQty"]),
                    min_notional=float(f.get("MIN_NOTIONAL", {}).get("notional", 5)),
                )
        if symbol not in self._rules:
            raise ExchangeError(f"không có cặp {symbol}")
        return self._rules[symbol]

    def klines(self, symbol: str, interval: str, limit: int = 400) -> pd.DataFrame:
        rows = self._request("GET", "/fapi/v1/klines",
                             {"symbol": symbol, "interval": interval, "limit": min(limit, 1500)}, signed=False)
        df = klines_to_frame(rows)
        now = pd.Timestamp(int(time.time() * 1000) + self.time_offset, unit="ms", tz="UTC")
        return df[df["close_time"] < now]  # chỉ nến đã đóng

    def equity(self) -> float:
        acc = self._request("GET", "/fapi/v3/account")
        return float(acc["totalMarginBalance"])

    def positions(self) -> dict[str, PositionInfo]:
        out = {}
        for p in self._request("GET", "/fapi/v3/positionRisk"):
            qty = float(p["positionAmt"])
            if qty != 0:
                out[p["symbol"]] = PositionInfo(p["symbol"], qty, float(p["entryPrice"]),
                                                float(p.get("unRealizedProfit", 0)), float(p.get("markPrice", 0)))
        return out

    def set_isolated_and_leverage(self, symbol: str, leverage: int) -> None:
        try:
            self._request("POST", "/fapi/v1/marginType", {"symbol": symbol, "marginType": "ISOLATED"})
        except ExchangeError as exc:
            if exc.code != -4046:  # "No need to change margin type"
                raise
        self._request("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": int(leverage)})

    # ------------------------------------------------------------ lệnh
    def market_order(self, symbol, side, qty, client_id, reduce_only=False) -> Fill:
        r = self._request("POST", "/fapi/v1/order", {
            "symbol": symbol, "side": side, "type": "MARKET", "quantity": float(qty),
            "newClientOrderId": client_id, "reduceOnly": True if reduce_only else None,
            "newOrderRespType": "RESULT",
        })
        return Fill(str(r["orderId"]), r.get("clientOrderId", client_id), float(r.get("avgPrice") or 0),
                    float(r.get("executedQty") or 0), r.get("status", ""))

    def stop_order(self, symbol, side, kind, trigger, client_id) -> AlgoOrder:
        if kind not in ("STOP_MARKET", "TAKE_PROFIT_MARKET"):
            raise ValueError(kind)
        r = self._request("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL", "symbol": symbol, "side": side, "type": kind,
            "triggerPrice": float(trigger), "closePosition": True, "workingType": "MARK_PRICE",
            "priceProtect": True, "clientAlgoId": client_id,
        })
        return AlgoOrder(str(r["algoId"]), r.get("clientAlgoId", client_id), symbol, side, kind,
                         float(r.get("triggerPrice", trigger)))

    def open_stops(self, symbol) -> list[AlgoOrder]:
        rows = self._request("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol})
        if isinstance(rows, dict):
            rows = rows.get("orders", [])
        return [AlgoOrder(str(r["algoId"]), r.get("clientAlgoId", ""), r["symbol"], r["side"],
                          r.get("orderType", r.get("type", "")), float(r.get("triggerPrice", 0))) for r in rows]

    def cancel_stop(self, symbol, algo_id) -> None:
        self._request("DELETE", "/fapi/v1/algoOrder", {"symbol": symbol, "algoId": algo_id})

    def cancel_all_stops(self, symbol) -> None:
        self._request("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": symbol})

    def realized_since(self, symbol, start_ms) -> tuple[float, float, float]:
        """(lãi/lỗ đã chốt, phí, giá khớp cuối) từ lịch sử khớp lệnh."""
        rows = self._request("GET", "/fapi/v1/userTrades", {"symbol": symbol, "startTime": int(start_ms), "limit": 1000})
        pnl = sum(float(r["realizedPnl"]) for r in rows)
        fee = sum(float(r["commission"]) for r in rows)
        last = float(rows[-1]["price"]) if rows else 0.0
        return pnl, fee, last
