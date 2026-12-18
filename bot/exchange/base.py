"""Interface chung của sàn: bản Binance thật (live/testnet) và bản giả lập (paper)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import pandas as pd

from ..risk import SymbolRules


class ExchangeError(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message if code is None else f"[{code}] {message}")
        self.code = code


@dataclass
class PositionInfo:
    symbol: str
    qty: float            # dương = Long, âm = Short
    entry_price: float
    unrealized: float = 0.0
    mark_price: float = 0.0

    @property
    def side(self) -> str:
        return "long" if self.qty > 0 else "short"


@dataclass
class Fill:
    order_id: str
    client_id: str
    avg_price: float
    qty: float
    status: str


@dataclass
class AlgoOrder:
    algo_id: str
    client_id: str
    symbol: str
    side: str            # BUY | SELL
    type: str            # STOP_MARKET | TAKE_PROFIT_MARKET
    trigger_price: float


class Exchange(Protocol):
    name: str

    def preflight_info(self) -> dict: ...
    def symbol_rules(self, symbol: str) -> SymbolRules: ...
    def klines(self, symbol: str, interval: str, limit: int) -> pd.DataFrame: ...
    def equity(self) -> float: ...
    def positions(self) -> dict[str, PositionInfo]: ...
    def set_isolated_and_leverage(self, symbol: str, leverage: int) -> None: ...
    def market_order(self, symbol: str, side: str, qty: float, client_id: str, reduce_only: bool = False) -> Fill: ...
    def stop_order(self, symbol: str, side: str, kind: str, trigger: float, client_id: str) -> AlgoOrder: ...
    def open_stops(self, symbol: str) -> list[AlgoOrder]: ...
    def cancel_stop(self, symbol: str, algo_id: str) -> None: ...
    def cancel_all_stops(self, symbol: str) -> None: ...
    def realized_since(self, symbol: str, start_ms: int) -> tuple[float, float, float]: ...
