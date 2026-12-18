"""Sàn giả lập trong bộ nhớ cho chế độ paper và cho test.

Khớp market ở giá ``mark`` hiện tại (cộng trượt giá), SL/TP kích hoạt khi gọi
``on_candle(symbol, high, low, close)``. Cùng interface với BinanceFutures.
"""

from __future__ import annotations

import itertools
import time

import pandas as pd

from ..risk import SymbolRules
from .base import AlgoOrder, ExchangeError, Fill, PositionInfo


class PaperExchange:
    def __init__(self, equity: float = 3000.0, fee: float = 0.0005, slippage: float = 0.0003,
                 rules: SymbolRules = SymbolRules(), candles_source=None):
        self.name = "paper"
        self.cash = equity
        self.fee, self.slip, self.rules = fee, slippage, rules
        self.marks: dict[str, float] = {}
        self.pos: dict[str, PositionInfo] = {}
        self.stops: dict[str, list[AlgoOrder]] = {}
        self.fills: list[dict] = []
        self.leverage: dict[str, int] = {}
        self._ids = itertools.count(1)
        self.candles_source = candles_source   # hàm (symbol, interval, limit) -> DataFrame
        self.fail_next_stop = 0                # để test: số lần đặt SL tiếp theo sẽ lỗi
        self.rules_map: dict[str, SymbolRules] = {}  # luật riêng từng cặp (lấy từ exchangeInfo mainnet)

    # thông tin
    def preflight_info(self):
        return {"hedge_mode": False, "multi_assets": False}

    def symbol_rules(self, symbol):
        return self.rules_map.get(symbol, self.rules)

    def klines(self, symbol, interval, limit=400):
        if self.candles_source is None:
            raise ExchangeError("paper: chưa có nguồn nến")
        return self.candles_source(symbol, interval, limit)

    def equity(self):
        unreal = sum(p.qty * (self.marks.get(s, p.entry_price) - p.entry_price) for s, p in self.pos.items())
        return self.cash + unreal

    def positions(self):
        return {s: PositionInfo(s, p.qty, p.entry_price, p.qty * (self.marks.get(s, p.entry_price) - p.entry_price),
                                self.marks.get(s, p.entry_price)) for s, p in self.pos.items()}

    def set_isolated_and_leverage(self, symbol, leverage):
        self.leverage[symbol] = leverage

    # lệnh
    def _fill(self, symbol, signed_qty, price, client_id, reduce_only=False):
        p = self.pos.get(symbol)
        if reduce_only and (p is None or p.qty * signed_qty >= 0):
            raise ExchangeError("ReduceOnly Order is rejected", -2022)
        fee = abs(signed_qty) * price * self.fee
        realized = 0.0
        if p and p.qty * signed_qty < 0:  # đóng (một phần)
            close_qty = min(abs(signed_qty), abs(p.qty))
            realized = close_qty * (price - p.entry_price) * (1 if p.qty > 0 else -1)
            new_qty = p.qty + signed_qty
            if abs(new_qty) < 1e-12:
                del self.pos[symbol]
                self.stops.pop(symbol, None)
            else:
                p.qty = new_qty
        elif p:
            new_qty = p.qty + signed_qty
            p.entry_price = (p.entry_price * p.qty + price * signed_qty) / new_qty
            p.qty = new_qty
        else:
            self.pos[symbol] = PositionInfo(symbol, signed_qty, price)
        self.cash += realized - fee
        self.fills.append({"symbol": symbol, "time": int(time.time() * 1000), "price": price,
                           "qty": signed_qty, "realized": realized, "fee": fee, "client_id": client_id})
        return Fill(str(next(self._ids)), client_id, price, abs(signed_qty), "FILLED")

    def market_order(self, symbol, side, qty, client_id, reduce_only=False):
        mark = self.marks.get(symbol)
        if mark is None:
            raise ExchangeError(f"paper: chưa có giá {symbol}")
        sign = 1 if side == "BUY" else -1
        price = mark * (1 + sign * self.slip)
        return self._fill(symbol, sign * qty, price, client_id, reduce_only)

    def stop_order(self, symbol, side, kind, trigger, client_id):
        if self.fail_next_stop > 0:
            self.fail_next_stop -= 1
            raise ExchangeError("paper: lỗi giả lập khi đặt lệnh điều kiện", -1000)
        o = AlgoOrder(str(next(self._ids)), client_id, symbol, side, kind, trigger)
        self.stops.setdefault(symbol, []).append(o)
        return o

    def open_stops(self, symbol):
        return list(self.stops.get(symbol, []))

    def cancel_stop(self, symbol, algo_id):
        self.stops[symbol] = [o for o in self.stops.get(symbol, []) if o.algo_id != algo_id]

    def cancel_all_stops(self, symbol):
        self.stops.pop(symbol, None)

    def realized_since(self, symbol, start_ms):
        rows = [f for f in self.fills if f["symbol"] == symbol and f["time"] >= start_ms]
        return (sum(f["realized"] for f in rows), sum(f["fee"] for f in rows), rows[-1]["price"] if rows else 0.0)

    # lưu / khôi phục (để paper trading chạy tiếp sau khi khởi động lại)
    def dump(self) -> dict:
        return {
            "cash": self.cash,
            "marks": self.marks,
            "pos": {s: [p.qty, p.entry_price] for s, p in self.pos.items()},
            "stops": {s: [[o.algo_id, o.client_id, o.side, o.type, o.trigger_price] for o in v]
                      for s, v in self.stops.items()},
            "fills": self.fills[-500:],
            "next_id": next(self._ids),
        }

    def load(self, d: dict) -> None:
        self.cash = float(d["cash"])
        self.marks = {k: float(v) for k, v in d.get("marks", {}).items()}
        self.pos = {s: PositionInfo(s, q, e) for s, (q, e) in d.get("pos", {}).items()}
        self.stops = {s: [AlgoOrder(a, c, s, side, typ, tp) for a, c, side, typ, tp in v]
                      for s, v in d.get("stops", {}).items()}
        self.fills = list(d.get("fills", []))
        self._ids = itertools.count(int(d.get("next_id", 1)))

    # mô phỏng thị trường
    def set_mark(self, symbol, price):
        self.marks[symbol] = price

    def on_candle(self, symbol, high, low, close):
        """Kích hoạt SL/TP theo high/low (SL trước), rồi cập nhật giá mark = close."""
        p = self.pos.get(symbol)
        if p is not None:
            orders = sorted(self.stops.get(symbol, []), key=lambda o: o.type != "STOP_MARKET")
            for o in orders:
                long = p.qty > 0
                if o.type == "STOP_MARKET":
                    hit = low <= o.trigger_price if long else high >= o.trigger_price
                else:
                    hit = high >= o.trigger_price if long else low <= o.trigger_price
                if hit:
                    self.marks[symbol] = o.trigger_price
                    self.market_order(symbol, o.side, abs(p.qty), o.client_id, reduce_only=True)
                    break
        self.marks[symbol] = close
