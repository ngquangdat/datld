"""Kiểu dữ liệu chung của chiến lược."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Side(str, Enum):
    LONG = "long"
    SHORT = "short"

    @property
    def sign(self) -> int:
        return 1 if self is Side.LONG else -1


@dataclass
class Check:
    """Kết quả một quy luật cho một chiều."""

    rule: str
    role: str          # gate | score
    group: str
    passed: bool | None  # None = không có dữ liệu, bỏ qua
    detail: str = ""


@dataclass
class Decision:
    time: object
    side: Side | None             # None = đứng ngoài
    trigger: str = ""             # điều kiện kích hoạt (vd macd_cross, breakout_confirmed)
    blocked_by: list[str] = field(default_factory=list)
    score: int = 0
    min_score: int = 0
    size_fraction: float = 1.0    # chia hai lần: 0.5 ở nến bùng nổ
    checks: list[Check] = field(default_factory=list)

    @property
    def enter(self) -> bool:
        return self.side is not None

    def summary(self) -> str:
        if self.enter:
            return f"VÀO {self.side.value.upper()} ({self.trigger}, điểm {self.score}/{self.min_score})"
        if not self.trigger:
            return "không có kích hoạt"
        return f"bỏ qua {self.trigger}: " + ", ".join(self.blocked_by)


class Action(str, Enum):
    HOLD = "hold"
    EXIT = "exit"
    MOVE_SL_BREAKEVEN = "move_sl_breakeven"


@dataclass
class Position:
    side: Side
    entry_price: float
    entry_pos: int                # vị trí nến vào (iloc)
    sl: float
    breakout_pos: int | None = None  # nến bùng nổ gốc (nếu vào sớm / chia hai lần)
