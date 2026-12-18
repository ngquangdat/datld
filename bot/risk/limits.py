"""Giới hạn cứng trước khi mở lệnh mới: lỗ trong ngày, chuỗi thua, số vị thế."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd


@dataclass
class RiskState:
    day: date | None = None
    day_start_equity: float = 0.0
    realized_today: float = 0.0
    consecutive_losses: int = 0
    open_symbols: set[str] = field(default_factory=set)
    paused: bool = False          # dừng sau chuỗi thua, chờ lệnh /resume
    halted_day: date | None = None

    def roll_day(self, now: pd.Timestamp, equity: float) -> None:
        d = pd.Timestamp(now).tz_convert("UTC").date() if pd.Timestamp(now).tzinfo else pd.Timestamp(now).date()
        if d != self.day:
            self.day, self.day_start_equity, self.realized_today = d, equity, 0.0

    def record_close(self, pnl: float) -> None:
        self.realized_today += pnl
        self.consecutive_losses = self.consecutive_losses + 1 if pnl < 0 else 0

    def resume(self) -> None:
        self.paused = False
        self.consecutive_losses = 0


def check_new_trade(state: RiskState, symbol: str, risk_cfg: dict) -> str | None:
    """Trả về lý do chặn, hoặc None nếu được mở lệnh."""
    if state.paused:
        return "bot đang tạm dừng, chờ /resume"
    if symbol in state.open_symbols:
        return f"đã có vị thế {symbol}"
    if len(state.open_symbols) >= int(risk_cfg.get("max_positions", 3)):
        return "đã đủ số vị thế tối đa"
    limit = float(risk_cfg.get("daily_loss_limit", 0.03))
    if state.day_start_equity > 0 and -state.realized_today >= limit * state.day_start_equity:
        state.halted_day = state.day
        return f"lỗ trong ngày đã chạm {limit:.0%}"
    if state.consecutive_losses >= int(risk_cfg.get("max_consecutive_losses", 5)):
        state.paused = True
        return f"thua {state.consecutive_losses} lệnh liên tiếp, tạm dừng"
    return None
