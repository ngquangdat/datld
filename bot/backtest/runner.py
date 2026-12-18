"""Backtest từng nến, dùng đúng chiến lược và quản lý rủi ro của bot chạy thật.

Mô hình khớp lệnh (bi quan có chủ đích):
- Quyết định ở nến t (đã đóng) được khớp ở giá MỞ CỬA nến t+1, cộng trượt giá.
- SL/TP kiểm bằng high/low của nến. Nếu một nến chạm cả hai, coi như SL khớp trước.
- SL và TP đều là lệnh market khi kích hoạt nên cũng chịu trượt giá.
- Phí taker cho mọi lần khớp; funding tính vào vị thế đang mở tại thời điểm funding.
- Mỗi cặp một vị thế; giới hạn lỗ ngày, chuỗi thua như khi chạy thật. Khi bị tạm dừng
  vì chuỗi thua, backtest tự chạy lại vào ngày UTC kế tiếp (chạy thật thì chờ /resume).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from ..risk import Reject, RiskState, SymbolRules, check_new_trade, size_order
from ..strategy import Action, FourGateStrategy, Position, Side


@dataclass
class Trade:
    symbol: str
    side: str
    trigger: str
    score: int
    entry_time: pd.Timestamp
    entry_price: float
    qty: float
    sl: float
    tp: float
    risk_usd: float
    exit_time: pd.Timestamp | None = None
    exit_price: float = float("nan")
    exit_reason: str = ""
    fees: float = 0.0
    funding: float = 0.0
    pnl: float = 0.0          # sau phí và funding
    r_multiple: float = 0.0
    parts: int = 1


@dataclass
class _Open:
    trade: Trade
    pos: Position


@dataclass
class BacktestResult:
    symbol: str
    trades: pd.DataFrame
    equity: pd.Series
    signals: pd.DataFrame
    initial_equity: float
    split_time: pd.Timestamp | None
    pauses: int = 0
    meta: dict = field(default_factory=dict)


class Backtester:
    def __init__(
        self,
        cfg: dict,
        symbol: str,
        rules: SymbolRules = SymbolRules(),
        initial_equity: float | None = None,
    ):
        self.cfg = cfg
        self.symbol = symbol
        self.rules = rules
        bt = cfg.get("backtest", {})
        self.fee = float(bt.get("fee_taker", 0.0005))
        self.slip = float(bt.get("slippage", 0.0003))
        self.include_funding = bool(bt.get("include_funding", True))
        self.warmup = int(bt.get("warmup", 300))
        self.oos_fraction = float(bt.get("oos_fraction", 0.3))
        self.initial_equity = float(initial_equity or bt.get("initial_equity", 3000))
        self.strategy = FourGateStrategy(cfg)

    # ------------------------------------------------------------------
    def _fill(self, price: float, side_sign: int, opening: bool) -> float:
        """Giá khớp sau trượt giá: mua cao hơn, bán thấp hơn."""
        buy = side_sign > 0 if opening else side_sign < 0
        return price * (1 + self.slip) if buy else price * (1 - self.slip)

    def run(self, df: pd.DataFrame, funding: pd.DataFrame | None = None) -> BacktestResult:
        data = self.strategy.populate(df)
        n = len(data)
        o, h, l, c = (data[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        atr = data["atr"].to_numpy(float)
        idx = data.index

        fund_at = np.zeros(n)
        if self.include_funding and funding is not None and not funding.empty:
            pos = idx.searchsorted(funding.index, side="right") - 1
            for p, rate in zip(pos, funding["funding_rate"].to_numpy(float)):
                if 0 <= p < n:
                    fund_at[p] += rate

        equity = self.initial_equity
        curve = np.full(n, np.nan)
        state = RiskState()
        trades: list[Trade] = []
        open_: _Open | None = None
        pending: tuple | None = None       # ("enter", decision) | ("exit", reason) | ("add", decision)
        pauses = 0
        sig_rows = []

        def close_position(t: int, raw_price: float, reason: str, slipped: bool = True) -> None:
            nonlocal open_, equity
            tr, s = open_.trade, open_.pos.side.sign
            px = self._fill(raw_price, s, opening=False) if slipped else raw_price
            fee = self.fee * tr.qty * px
            gross = s * (px - tr.entry_price) * tr.qty
            tr.exit_time, tr.exit_price, tr.exit_reason = idx[t], px, reason
            tr.fees += fee
            tr.pnl = gross - tr.fees + tr.funding
            tr.r_multiple = tr.pnl / tr.risk_usd if tr.risk_usd else 0.0
            equity += gross - fee  # phí vào lệnh và funding đã trừ lúc phát sinh
            state.record_close(tr.pnl)
            state.open_symbols.discard(self.symbol)
            trades.append(tr)
            open_ = None

        for t in range(n):
            state.roll_day(idx[t], equity)
            if state.paused and state.day != getattr(state, "_paused_day", None):
                state.resume()

            # ---------- 1. khớp lệnh chờ ở giá mở cửa
            if pending is not None:
                kind, payload = pending
                pending = None
                if kind == "exit" and open_ is not None:
                    close_position(t, o[t], payload)
                elif kind in ("enter", "add") and not np.isnan(atr[t - 1]):
                    d = payload
                    if kind == "enter" and open_ is None:
                        plan = size_order(d.side, o[t], atr[t - 1], equity, self.cfg["risk"], self.rules, d.size_fraction)
                        if not isinstance(plan, Reject):
                            px = self._fill(o[t], d.side.sign, opening=True)
                            # giữ nguyên khoảng SL/TP theo ATR quanh giá khớp thật
                            sl = px - (plan.entry - plan.sl)
                            tp = px - (plan.entry - plan.tp)
                            fee = self.fee * plan.qty * px
                            equity -= fee
                            tr = Trade(self.symbol, d.side.value, d.trigger, d.score, idx[t], px, plan.qty,
                                       sl, tp, plan.qty * abs(px - sl), fees=fee)
                            bpos = (t - 1) if d.trigger == "breakout_early" else None
                            open_ = _Open(tr, Position(d.side, px, t, sl, breakout_pos=bpos))
                            state.open_symbols.add(self.symbol)
                    elif kind == "add" and open_ is not None and open_.pos.side is d.side:
                        tr, pos = open_.trade, open_.pos
                        px = self._fill(o[t], d.side.sign, opening=True)
                        risk_budget = min(self.cfg["risk"]["risk_per_trade"], 0.02) * d.size_fraction * equity
                        dist = abs(px - pos.sl)
                        add_qty = np.floor(risk_budget / dist / self.rules.step_size) * self.rules.step_size if dist > 0 else 0
                        if add_qty >= self.rules.min_qty and d.side.sign * (pos.sl - px) < 0:
                            fee = self.fee * add_qty * px
                            equity -= fee
                            new_qty = tr.qty + add_qty
                            tr.entry_price = (tr.entry_price * tr.qty + px * add_qty) / new_qty
                            tr.qty, tr.fees, tr.parts = new_qty, tr.fees + fee, tr.parts + 1
                            tr.risk_usd += add_qty * dist
                            pos.entry_price = tr.entry_price
                            pos.breakout_pos = None  # đã xác nhận, không còn thoát vì trap

            # ---------- 2. SL / TP trong nến
            if open_ is not None:
                s, pos, tr = open_.pos.side.sign, open_.pos, open_.trade
                hit_sl = (l[t] <= pos.sl) if s > 0 else (h[t] >= pos.sl)
                hit_tp = (h[t] >= tr.tp) if s > 0 else (l[t] <= tr.tp)
                if hit_sl:
                    # mở cửa đã vượt SL (gap) thì khớp ở giá mở cửa
                    raw = min(o[t], pos.sl) if s > 0 else max(o[t], pos.sl)
                    close_position(t, raw, "sl_breakeven" if pos.sl != tr.sl else "sl")
                elif hit_tp:
                    raw = max(o[t], tr.tp) if s > 0 else min(o[t], tr.tp)
                    close_position(t, raw, "tp")

            # ---------- 3. funding trong nến
            if open_ is not None and fund_at[t] != 0.0:
                tr = open_.trade
                pay = -open_.pos.side.sign * fund_at[t] * tr.qty * c[t]
                tr.funding += pay
                equity += pay

            # ---------- 4. quyết định ở giá đóng cửa
            if t >= self.warmup and t < n - 1:
                if open_ is not None:
                    acts = self.strategy.exit_actions(data, t, open_.pos)
                    for act, why in acts:
                        if act is Action.EXIT:
                            pending = ("exit", why)
                        elif act is Action.MOVE_SL_BREAKEVEN:
                            open_.pos.sl = open_.pos.entry_price
                    if pending is None and open_.trade.parts == 1 and self.cfg["trap_check"].get("entry_mode") == "split":
                        d = self.strategy.evaluate(data, t)
                        n_hold = int(self.cfg["trap_check"].get("hold_candles", 3))
                        same_bo = open_.pos.breakout_pos == t - n_hold
                        if d.enter and d.trigger == "breakout_confirmed" and d.side is open_.pos.side and same_bo:
                            pending = ("add", d)
                else:
                    d = self.strategy.evaluate(data, t)
                    if d.trigger:
                        blocked = "; ".join(d.blocked_by)
                        if d.enter:
                            why = check_new_trade(state, self.symbol, self.cfg["risk"])
                            if why:
                                blocked = f"risk: {why}"
                                if state.paused:
                                    pauses += 1
                                    state._paused_day = state.day
                            else:
                                pending = ("enter", d)
                        sig_rows.append({"time": idx[t], "trigger": d.trigger,
                                         "side": d.side.value if d.side else "", "score": d.score,
                                         "blocked_by": "" if pending else blocked})

            # ---------- 5. vốn theo giá đóng cửa
            unreal = 0.0
            if open_ is not None:
                tr = open_.trade
                unreal = open_.pos.side.sign * (c[t] - tr.entry_price) * tr.qty
            curve[t] = equity + unreal

        if open_ is not None:
            close_position(n - 1, c[n - 1], "end_of_data")
            curve[n - 1] = equity

        tdf = pd.DataFrame([asdict(x) for x in trades])
        start = min(self.warmup, n - 1)
        split_pos = start + int((n - start) * (1 - self.oos_fraction))
        split_time = idx[split_pos] if n > start else None
        sigs = pd.DataFrame(sig_rows).set_index("time") if sig_rows else pd.DataFrame()
        eq = pd.Series(curve, index=idx).iloc[start:].ffill()
        return BacktestResult(self.symbol, tdf, eq, sigs, self.initial_equity, split_time, pauses,
                              meta={"fee": self.fee, "slippage": self.slip, "candles": n - start})
