"""Quy luật giá–khối lượng (VPA) và bộ kiểm tra "trap" sau nến bùng nổ.

Mọi cột tính ở đây chỉ dùng nến <= t. Riêng ``evaluate_hold`` nhìn từ nến bùng
nổ b tới nến u (u <= nến hiện tại), nên cũng không nhìn trước.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np
import pandas as pd

LONG, SHORT = 1, -1


# ---------------------------------------------------------------- nến bùng nổ
def breakout_columns(df: pd.DataFrame, p: dict) -> pd.DataFrame:
    """``bo_dir`` = 1 (bùng nổ lên), -1 (xuống), 0; ``bo_level`` = mức vừa bị phá (L)."""
    n = int(p.get("lookback_level", 20))
    prev_high = df["high"].rolling(n, min_periods=n).max().shift(1)
    prev_low = df["low"].rolling(n, min_periods=n).min().shift(1)
    rng = df["high"] - df["low"]
    body = (df["close"] - df["open"]).abs()
    with np.errstate(divide="ignore", invalid="ignore"):
        body_pct = (body / rng).where(rng > 0, 0.0)
    common = (
        (df["vol_ratio"] >= p.get("min_vol_ratio", 2.0))
        & (body_pct >= p.get("min_body_pct", 0.6))
        & (rng >= p.get("min_range_atr", 1.2) * df["atr"])
    )
    up = common & (df["close"] > df["open"]) & (df["close"] > prev_high)
    down = common & (df["close"] < df["open"]) & (df["close"] < prev_low)
    bo_dir = pd.Series(np.where(up, LONG, np.where(down, SHORT, 0)), index=df.index)
    level = pd.Series(np.where(up, prev_high, np.where(down, prev_low, np.nan)), index=df.index)
    return pd.DataFrame({"bo_dir": bo_dir, "bo_level": level}, index=df.index)


class Hold(str, Enum):
    PENDING = "pending"      # chưa đủ N nến, chưa trap
    CONFIRMED = "confirmed"  # giữ được trạng thái đủ N nến
    TRAP = "trap"            # thất bại: quay lại vùng cũ / bị bán đè
    UNCLEAR = "unclear"      # không trap nhưng thiếu điều kiện xác nhận (vd volume sụp)


@dataclass
class HoldResult:
    status: Hold
    reason: str = ""


def evaluate_hold(df: pd.DataFrame, b: int, u: int, p: dict) -> HoldResult:
    """Chấm các nến b+1..u sau nến bùng nổ ở vị trí b (vị trí nguyên, iloc).

    ``p`` là mục ``trap_check`` trong cấu hình.
    """
    side = int(df["bo_dir"].iat[b])
    if side == 0:
        raise ValueError(f"nến {b} không phải nến bùng nổ")
    n = int(p.get("hold_candles", 3))
    if u <= b:
        return HoldResult(Hold.PENDING)
    u = min(u, b + n)
    seg = df.iloc[b + 1 : u + 1]
    o_b, c_b = df["open"].iat[b], df["close"].iat[b]
    vol_b, atr_b = df["volume"].iat[b], df["atr"].iat[b]
    level = df["bo_level"].iat[b]
    s = side  # 1 hoặc -1: nhân vào để viết một lần cho cả hai chiều

    # ----- trap: kiểm tra từng nến, dừng ở nến trap đầu tiên
    against = seg["close"] < seg["open"] if s == LONG else seg["close"] > seg["open"]
    if (s * (seg["close"] - level) < 0).any():
        return HoldResult(Hold.TRAP, "đóng cửa quay lại trong vùng cũ")
    extreme = seg["low"] if s == LONG else seg["high"]
    if (s * (extreme - (level - s * p.get("fail_below_level_atr", 0.25) * atr_b)) < 0).any():
        return HoldResult(Hold.TRAP, "giá xuyên sâu qua mức phá")
    if (seg["volume"][against] >= vol_b).any():
        return HoldResult(Hold.TRAP, "nến ngược chiều có volume lớn hơn nến bùng nổ")
    has_delta = "delta" in df
    if has_delta:
        d_b = abs(df["delta"].iat[b])
        follow = s * seg["delta"].sum()
        if follow < -d_b:
            return HoldResult(Hold.TRAP, "CVD đảo chiều mạnh")
    oi_ok = None
    if "open_interest" in df and not np.isnan(df["open_interest"].iat[b]) and not seg["open_interest"].isna().any():
        oi_chg = seg["open_interest"].iat[-1] / df["open_interest"].iat[b] - 1
        if oi_chg < -p.get("oi_trap_drop", 0.03) and s * (seg["close"].iat[-1] - c_b) <= 0:
            return HoldResult(Hold.TRAP, "OI giảm mạnh, giá không đi tiếp")
        oi_ok = oi_chg >= -p.get("oi_max_drop", 0.01)

    if u - b < n:
        return HoldResult(Hold.PENDING)

    # ----- đủ N nến, không trap: có đủ điều kiện xác nhận không
    mid_body = o_b + p.get("max_pullback_body_pct", 0.5) * (c_b - o_b)
    if (s * (seg["close"] - mid_body) < 0).any():
        return HoldResult(Hold.UNCLEAR, "hồi quá nửa thân nến bùng nổ")
    if seg["volume"].mean() < p.get("min_follow_vol_ratio", 1.0) * df["vol_sma"].iat[b]:
        return HoldResult(Hold.UNCLEAR, "volume sụp sau bùng nổ")
    if (seg["volume"][against] >= 0.5 * vol_b).any():
        return HoldResult(Hold.UNCLEAR, "nến ngược chiều volume khá lớn")
    if has_delta and s * seg["delta"].sum() < -p.get("max_cvd_reversal", 0.5) * abs(df["delta"].iat[b]):
        return HoldResult(Hold.UNCLEAR, "CVD yếu đi")
    if oi_ok is False:
        return HoldResult(Hold.UNCLEAR, "OI giảm")
    return HoldResult(Hold.CONFIRMED)


# ----------------------------------------------------------- các quy luật VPA
def _cooldown(flag: pd.Series, n: int) -> pd.Series:
    """True tại nến có sự kiện và ``n`` nến sau đó."""
    return flag.astype(float).rolling(n + 1, min_periods=1).max().astype(bool)


def vpa_columns(df: pd.DataFrame, rules: dict, ema_slow_col: str) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    rng = df["high"] - df["low"]
    body = (df["close"] - df["open"]).abs()

    p = (rules.get("vol_divergence") or {}).get("params", {})
    w = int(p.get("window", 20))
    prev_high = df["high"].rolling(w, min_periods=w).max().shift(1)
    prev_low = df["low"].rolling(w, min_periods=w).min().shift(1)
    # volume tại đỉnh/đáy trước đó trong cửa sổ
    hi_pos = df["high"].rolling(w, min_periods=w).apply(np.argmax, raw=True).shift(1)
    lo_pos = df["low"].rolling(w, min_periods=w).apply(np.argmin, raw=True).shift(1)
    idx = np.arange(len(df))
    vol = df["volume"].to_numpy()

    def vol_at(pos: pd.Series) -> np.ndarray:
        res = np.full(len(df), np.nan)
        ok = ~pos.isna().to_numpy()
        src = idx[ok] - w + pos.to_numpy()[ok].astype(int)  # vị trí tuyệt đối của đỉnh/đáy trước
        res[ok] = vol[src]
        return res

    ratio = p.get("max_ratio", 0.7)
    out["vpa_div_long"] = (df["high"] > prev_high) & (df["volume"] < ratio * vol_at(hi_pos))
    out["vpa_div_short"] = (df["low"] < prev_low) & (df["volume"] < ratio * vol_at(lo_pos))

    p = (rules.get("climax") or {}).get("params", {})
    tl, cd = int(p.get("trend_len", 20)), int(p.get("cooldown", 5))
    big = (df["vol_ratio"] >= p.get("vol_ratio", 3.0)) & (rng >= p.get("range_atr", 2.0) * df["atr"])
    above = (df["close"] > df[ema_slow_col]).astype(float).rolling(tl, min_periods=tl).min() == 1
    below = (df["close"] < df[ema_slow_col]).astype(float).rolling(tl, min_periods=tl).min() == 1
    out["vpa_climax_long"] = _cooldown(big & above, cd)   # climax trong uptrend: chặn Long
    out["vpa_climax_short"] = _cooldown(big & below, cd)

    p = (rules.get("absorption") or {}).get("params", {})
    w, cd, zone = int(p.get("window", 20)), int(p.get("cooldown", 5)), p.get("zone", 0.2)
    with np.errstate(divide="ignore", invalid="ignore"):
        small_body = (body / rng).where(rng > 0, 0.0) < p.get("max_body_pct", 0.3)
    absorb = (df["vol_ratio"] >= p.get("vol_ratio", 2.5)) & small_body
    hh = df["high"].rolling(w, min_periods=w).max()
    ll = df["low"].rolling(w, min_periods=w).min()
    with np.errstate(divide="ignore", invalid="ignore"):
        pos_in_range = (df["close"] - ll) / (hh - ll)
    out["vpa_absorb_long"] = _cooldown(absorb & (pos_in_range >= 1 - zone), cd)   # phân phối ở đỉnh
    out["vpa_absorb_short"] = _cooldown(absorb & (pos_in_range <= zone), cd)      # gom hàng ở đáy
    return out
