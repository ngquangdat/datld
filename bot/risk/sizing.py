"""Tính khối lượng lệnh từ số tiền chấp nhận mất, không từ đòn bẩy.

    khối lượng = vốn × % rủi ro / |giá vào − giá SL|

Rồi làm tròn theo luật của cặp (stepSize, tickSize, minQty, minNotional) và
giảm khối lượng nếu vượt đòn bẩy tối đa. Có trần cứng trong code: rủi ro mỗi
lệnh không quá 2%, đòn bẩy không quá 10x, dù cấu hình ghi cao hơn.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..strategy.base import Side

HARD_MAX_RISK = 0.02
HARD_MAX_LEVERAGE = 10.0


@dataclass(frozen=True)
class SymbolRules:
    """Luật giao dịch của một cặp, lấy từ /fapi/v1/exchangeInfo (mốc 4)."""

    step_size: float = 0.001
    tick_size: float = 0.1
    min_qty: float = 0.001
    min_notional: float = 5.0


@dataclass
class OrderPlan:
    side: Side
    qty: float
    entry: float
    sl: float
    tp: float
    risk_usd: float       # số tiền mất nếu chạm SL (chưa tính phí, trượt giá)
    notional: float
    leverage: float       # đòn bẩy thực tế = notional / vốn
    capped_by_leverage: bool = False


@dataclass
class Reject:
    reason: str


def _floor_step(x: float, step: float) -> float:
    return math.floor(x / step + 1e-9) * step


def _round_tick(x: float, tick: float) -> float:
    return round(round(x / tick) * tick, 10)


def size_order(
    side: Side,
    entry: float,
    atr: float,
    equity: float,
    risk_cfg: dict,
    rules: SymbolRules = SymbolRules(),
    fraction: float = 1.0,
) -> OrderPlan | Reject:
    if not (entry > 0 and atr > 0 and equity > 0):
        return Reject("giá vào, ATR và vốn phải dương")
    risk_pct = min(float(risk_cfg.get("risk_per_trade", 0.01)), HARD_MAX_RISK) * fraction
    max_lev = min(float(risk_cfg.get("max_leverage", 5)), HARD_MAX_LEVERAGE)
    s = side.sign
    sl = _round_tick(entry - s * risk_cfg.get("sl_atr", 1.5) * atr, rules.tick_size)
    tp = _round_tick(entry + s * risk_cfg.get("tp_atr", 3.0) * atr, rules.tick_size)
    dist = abs(entry - sl)
    if dist <= 0:
        return Reject("khoảng SL bằng 0 sau khi làm tròn")
    qty = _floor_step(equity * risk_pct / dist, rules.step_size)
    capped = False
    if qty * entry > max_lev * equity:
        qty = _floor_step(max_lev * equity / entry, rules.step_size)
        capped = True
    qty = round(qty, 10)
    if qty < rules.min_qty:
        return Reject(f"khối lượng {qty} nhỏ hơn tối thiểu {rules.min_qty}")
    notional = qty * entry
    if notional < rules.min_notional:
        return Reject(f"giá trị lệnh {notional:.2f} nhỏ hơn tối thiểu {rules.min_notional}")
    return OrderPlan(
        side=side,
        qty=qty,
        entry=entry,
        sl=sl,
        tp=tp,
        risk_usd=qty * dist,
        notional=notional,
        leverage=notional / equity,
        capped_by_leverage=capped,
    )
