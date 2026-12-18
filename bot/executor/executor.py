"""Vòng đời lệnh trên sàn: vào lệnh, đặt SL/TP, dời SL, đóng lệnh, đồng bộ.

Nguyên tắc: không vị thế nào của bot được tồn tại mà không có SL trên sàn.
Đặt SL thất bại 3 lần thì đóng vị thế ngay bằng lệnh market reduceOnly.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from ..exchange import Exchange, ExchangeError
from ..risk import OrderPlan
from ..risk.sizing import _round_tick
from ..store import Store, now_ms
from ..strategy import Side

log = logging.getLogger(__name__)

PREFIX = "fb"


class PreflightError(RuntimeError):
    pass


@dataclass
class Event:
    level: str      # info | warning | critical
    text: str


def _exit_side(side: str) -> str:
    return "SELL" if side == "long" else "BUY"


class Executor:
    def __init__(self, exchange: Exchange, store: Store, notify: Callable[[Event], None] | None = None,
                 sl_retries: int = 3, retry_wait: float = 1.0):
        self.ex = exchange
        self.store = store
        self.notify = notify or (lambda e: log.log(logging.WARNING if e.level != "info" else logging.INFO, e.text))
        self.sl_retries = sl_retries
        self.retry_wait = retry_wait

    # ------------------------------------------------------------ khởi động
    def preflight(self, symbols: list[str], leverage: int) -> None:
        info = self.ex.preflight_info()
        problems = []
        if info.get("hedge_mode"):
            problems.append("tài khoản đang ở Hedge mode; cần chuyển sang One-way mode")
        if info.get("multi_assets"):
            problems.append("tài khoản đang ở Multi-Assets mode; cần chuyển sang Single-Asset mode")
        if problems:
            raise PreflightError("; ".join(problems))
        for s in symbols:
            self.ex.symbol_rules(s)
            self.ex.set_isolated_and_leverage(s, leverage)

    # ------------------------------------------------------------ SL / TP
    def _place_stop(self, symbol: str, side: str, kind: str, price: float, trade_id: int, tag: str) -> str | None:
        exit_side = _exit_side(side)
        for attempt in range(1, self.sl_retries + 1):
            cid = f"{PREFIX}-{trade_id}-{tag}-{now_ms() % 10_000_000}"
            try:
                o = self.ex.stop_order(symbol, exit_side, kind, price, cid)
                self.store.save_order(cid, o.algo_id, trade_id, kind, exit_side, price, 0.0, "NEW")
                return o.algo_id
            except ExchangeError as exc:
                log.warning("Đặt %s %s lần %s lỗi: %s", kind, symbol, attempt, exc)
                if attempt < self.sl_retries:
                    time.sleep(self.retry_wait)
        return None

    # ------------------------------------------------------------ vào lệnh
    def open_position(self, symbol: str, plan: OrderPlan, trigger: str = "", score: int = 0,
                      breakout_ms: int | None = None) -> int | None:
        rules = self.ex.symbol_rules(symbol)
        side = plan.side.value
        trade_id = self.store.open_trade(symbol=symbol, side=side, trigger=trigger, score=score,
                                         entry_time=now_ms(), qty=plan.qty, sl=plan.sl, tp=plan.tp,
                                         risk_usd=plan.risk_usd, breakout_ms=breakout_ms, status="opening")
        cid = f"{PREFIX}-{trade_id}-in"
        try:
            fill = self.ex.market_order(symbol, "BUY" if plan.side is Side.LONG else "SELL", plan.qty, cid)
        except ExchangeError as exc:
            self.store.update_trade(trade_id, status="failed", exit_reason=str(exc))
            self.notify(Event("warning", f"{symbol}: vào lệnh thất bại: {exc}"))
            return None
        self.store.save_order(cid, fill.order_id, trade_id, "ENTRY", side, fill.avg_price, fill.qty, fill.status)
        qty = fill.qty or plan.qty
        px = fill.avg_price or plan.entry
        # giữ khoảng SL/TP theo ATR quanh giá khớp thật
        sl = _round_tick(px - (plan.entry - plan.sl), rules.tick_size)
        tp = _round_tick(px - (plan.entry - plan.tp), rules.tick_size)
        risk = qty * abs(px - sl)
        self.store.update_trade(trade_id, entry_price=px, qty=qty, sl=sl, tp=tp, risk_usd=risk, status="open")

        if self._place_stop(symbol, side, "STOP_MARKET", sl, trade_id, "sl") is None:
            self.notify(Event("critical", f"{symbol}: KHÔNG đặt được SL sau {self.sl_retries} lần, đóng vị thế ngay"))
            self.close_position(symbol, "không đặt được SL")
            return None
        if self._place_stop(symbol, side, "TAKE_PROFIT_MARKET", tp, trade_id, "tp") is None:
            self.notify(Event("warning", f"{symbol}: không đặt được TP; vị thế vẫn có SL"))
        self.notify(Event("info",
                          f"VÀO {side.upper()} {symbol} {qty} @ {px:g}\nSL {sl:g} · TP {tp:g} · rủi ro {risk:.2f} USDT\n"
                          f"Lý do: {trigger}, điểm {score}"))
        return trade_id

    def add_to_position(self, symbol: str, qty: float, trade: dict) -> bool:
        """Phần thứ hai của cách vào chia hai lần. Giữ nguyên SL/TP (closePosition áp cho cả vị thế)."""
        cid = f"{PREFIX}-{trade['id']}-add"
        try:
            fill = self.ex.market_order(symbol, "BUY" if trade["side"] == "long" else "SELL", qty, cid)
        except ExchangeError as exc:
            self.notify(Event("warning", f"{symbol}: vào phần thứ hai thất bại: {exc}"))
            return False
        self.store.save_order(cid, fill.order_id, trade["id"], "ADD", trade["side"], fill.avg_price, fill.qty, fill.status)
        new_qty = trade["qty"] + fill.qty
        avg = (trade["entry_price"] * trade["qty"] + fill.avg_price * fill.qty) / new_qty
        self.store.update_trade(trade["id"], qty=new_qty, entry_price=avg, parts=trade.get("parts", 1) + 1,
                                breakout_ms=None, risk_usd=new_qty * abs(avg - trade["sl"]))
        self.notify(Event("info", f"{symbol}: thêm {fill.qty} @ {fill.avg_price:g} (đã xác nhận bùng nổ)"))
        return True

    # ------------------------------------------------------------ SL hoà vốn
    def move_sl(self, symbol: str, trade: dict, new_sl: float) -> bool:
        """Đặt SL mới trước rồi mới huỷ SL cũ, để không có khoảnh khắc nào thiếu SL."""
        rules = self.ex.symbol_rules(symbol)
        new_sl = _round_tick(new_sl, rules.tick_size)
        old = [o for o in self.ex.open_stops(symbol) if o.type == "STOP_MARKET"]
        if self._place_stop(symbol, trade["side"], "STOP_MARKET", new_sl, trade["id"], "be") is None:
            self.notify(Event("warning", f"{symbol}: không dời được SL, giữ SL cũ"))
            return False
        for o in old:
            try:
                self.ex.cancel_stop(symbol, o.algo_id)
            except ExchangeError as exc:
                log.warning("Huỷ SL cũ %s lỗi: %s", o.algo_id, exc)
        self.store.update_trade(trade["id"], sl=new_sl)
        self.notify(Event("info", f"{symbol}: dời SL về {new_sl:g}"))
        return True

    # ------------------------------------------------------------ đóng lệnh
    def close_position(self, symbol: str, reason: str) -> bool:
        pos = self.ex.positions().get(symbol)
        trade = self.store.open_trades().get(symbol)
        ok = True
        if pos is not None:
            cid = f"{PREFIX}-{trade['id'] if trade else 0}-out-{now_ms() % 10_000_000}"
            try:
                self.ex.market_order(symbol, "SELL" if pos.qty > 0 else "BUY", abs(pos.qty), cid, reduce_only=True)
            except ExchangeError as exc:
                ok = False
                self.notify(Event("critical", f"{symbol}: ĐÓNG VỊ THẾ THẤT BẠI ({reason}): {exc}"))
        if ok:
            try:
                self.ex.cancel_all_stops(symbol)
            except ExchangeError as exc:
                log.warning("Huỷ lệnh điều kiện %s lỗi: %s", symbol, exc)
            if trade:
                self._finalize(symbol, trade, reason)
        return ok

    def _finalize(self, symbol: str, trade: dict, reason: str) -> dict:
        pnl, fee, last = self.ex.realized_since(symbol, trade["entry_time"])
        net = pnl - fee
        self.store.close_trade(trade["id"], last, reason, net, fee)
        r = net / trade["risk_usd"] if trade.get("risk_usd") else 0.0
        self.notify(Event("info", f"ĐÓNG {trade['side'].upper()} {symbol} @ {last:g} ({reason})\n"
                                  f"Lãi/lỗ {net:+.2f} USDT ({r:+.2f}R)"))
        trade = dict(trade, pnl=net, exit_reason=reason)
        return trade

    # ------------------------------------------------------------ đồng bộ
    def reconcile(self, symbols: list[str]) -> dict:
        """So vị thế trên sàn với database. Trả về {'closed': [...], 'foreign': [...], 'fixed_sl': [...]}."""
        out = {"closed": [], "foreign": [], "fixed_sl": []}
        positions = self.ex.positions()
        trades = self.store.open_trades()
        for symbol, trade in trades.items():
            if symbol not in positions:
                # sàn đã đóng (SL/TP khớp, hoặc đóng tay)
                reason = "sl/tp trên sàn"
                stops = {o.type for o in self.ex.open_stops(symbol)}
                if stops:
                    self.ex.cancel_all_stops(symbol)  # dọn lệnh điều kiện còn sót
                out["closed"].append(self._finalize(symbol, trade, reason))
        for symbol, pos in positions.items():
            if symbol not in symbols:
                continue
            trade = trades.get(symbol)
            if trade is None:
                out["foreign"].append(symbol)
                continue
            has_sl = any(o.type == "STOP_MARKET" for o in self.ex.open_stops(symbol))
            if not has_sl:
                if self._place_stop(symbol, trade["side"], "STOP_MARKET", trade["sl"], trade["id"], "sl") is None:
                    self.notify(Event("critical", f"{symbol}: vị thế thiếu SL và đặt lại thất bại, đóng ngay"))
                    self.close_position(symbol, "thiếu SL")
                else:
                    out["fixed_sl"].append(symbol)
                    self.notify(Event("warning", f"{symbol}: vị thế thiếu SL, đã đặt lại SL {trade['sl']:g}"))
        return out
