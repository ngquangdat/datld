"""Chiến lược 4 cửa lọc, theo thiết kế.

Mỗi quy luật có ``role``: ``gate`` (bắt buộc), ``score`` (cộng điểm), ``off``.
Điểm tính theo nhóm thông tin: mỗi nhóm tối đa 1 điểm, để các chỉ báo cùng
nguồn (EMA, MACD, Ichimoku...) không được đếm nhiều lần.

Quy trình ở nến t (đã đóng):
1. Có kích hoạt không (MACD histogram đổi dấu, hoặc nến bùng nổ / bùng nổ đã xác nhận).
2. Mọi quy luật ``gate`` phải qua theo chiều đó.
3. Số nhóm có ít nhất một quy luật ``score`` qua phải >= ``min_score``.
"""

from __future__ import annotations

from typing import Any, Callable

import numpy as np
import pandas as pd

from ..indicators import compute
from .base import Action, Check, Decision, Position, Side
from .vpa import Hold, breakout_columns, evaluate_hold, vpa_columns

RuleFn = Callable[[pd.DataFrame, int, Side, dict], tuple[bool | None, str]]


def _v(df: pd.DataFrame, col: str, t: int) -> float:
    return float(df[col].iat[t]) if col in df else float("nan")


class FourGateStrategy:
    name = "four_gate"

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.features = cfg["features"]
        self.rules = {k: v for k, v in (cfg.get("rules") or {}).items() if v.get("role") != "off"}
        self.scfg = cfg.get("strategy", {})
        self.bo_cfg = cfg.get("breakout", {})
        self.trap_cfg = cfg.get("trap_check", {})
        ep = self.features["ema"]["params"]
        self.ema_fast, self.ema_slow, self.ema_trend = (f"ema_{ep[k]}" for k in ("fast", "slow", "trend"))
        unknown = set(self.rules) - set(self._rule_fns())
        if unknown:
            raise KeyError(f"quy luật chưa hỗ trợ: {sorted(unknown)}")

    # ------------------------------------------------------------ chỉ báo
    def populate(self, df: pd.DataFrame) -> pd.DataFrame:
        """Tính mọi cột cần cho quyết định. Không có cột nào nhìn trước."""
        out = compute(df, self.features)
        for need in ("atr", "vol_ratio", "vol_sma"):
            if need not in out:
                raise KeyError(f"cần bật chỉ báo tạo cột {need!r} (atr, volume)")
        out = pd.concat([out, breakout_columns(out, self.bo_cfg)], axis=1)
        out = pd.concat([out, vpa_columns(out, self.cfg.get("rules") or {}, self.ema_slow)], axis=1)
        return out

    # ------------------------------------------------------------ kích hoạt
    def _trigger(self, df: pd.DataFrame, t: int) -> tuple[Side | None, str, float, int | None]:
        """(chiều, tên kích hoạt, tỷ lệ khối lượng, vị trí nến bùng nổ)."""
        kind = self.scfg.get("trigger", "macd")
        if kind == "macd":
            if t < 1:
                return None, "", 1.0, None
            h0, h1 = _v(df, "macd_hist", t - 1), _v(df, "macd_hist", t)
            if h0 <= 0 < h1:
                return Side.LONG, "macd_cross_up", 1.0, None
            if h0 >= 0 > h1:
                return Side.SHORT, "macd_cross_down", 1.0, None
            return None, "", 1.0, None
        if kind != "breakout":
            raise ValueError(f"strategy.trigger không hợp lệ: {kind}")
        mode = self.trap_cfg.get("entry_mode", "wait")
        n = int(self.trap_cfg.get("hold_candles", 3))
        here = int(df["bo_dir"].iat[t])
        if mode in ("early", "split") and here != 0:
            side = Side.LONG if here > 0 else Side.SHORT
            return side, "breakout_early", 0.5 if mode == "split" else 1.0, t
        if mode in ("wait", "split") and t - n >= 0 and int(df["bo_dir"].iat[t - n]) != 0:
            res = evaluate_hold(df, t - n, t, self.trap_cfg)
            side = Side.LONG if df["bo_dir"].iat[t - n] > 0 else Side.SHORT
            if res.status is Hold.CONFIRMED:
                return side, "breakout_confirmed", 0.5 if mode == "split" else 1.0, t - n
            return None, f"breakout_{res.status.value}", 1.0, None
        return None, "", 1.0, None

    # ------------------------------------------------------------ quy luật
    def _rule_fns(self) -> dict[str, RuleFn]:
        return {
            "trend_ema": self._r_trend_ema,
            "trend_cloud": self._r_trend_cloud,
            "ema_stack": self._r_ema_stack,
            "tk_cross": self._r_tk_cross,
            "adx": self._r_adx,
            "rsi": self._r_rsi,
            "funding": self._r_funding,
            "volume": self._r_volume,
            "updown_vol": self._r_updown,
            "cvd": self._r_cvd,
            "oi": self._r_oi,
            "bb_squeeze": self._r_bb_squeeze,
            "vol_divergence": self._r_flag("vpa_div", "phân kỳ volume"),
            "climax": self._r_flag("vpa_climax", "vừa có climax volume"),
            "absorption": self._r_flag("vpa_absorb", "hấp thụ (Wyckoff)"),
        }

    def _r_trend_ema(self, df, t, s, p):
        c, e = _v(df, "close", t), _v(df, self.ema_trend, t)
        if np.isnan(e):
            return False, "chưa đủ dữ liệu EMA"
        return s.sign * (c - e) > 0, f"giá {c:.2f} / {self.ema_trend} {e:.2f}"

    def _r_trend_cloud(self, df, t, s, p):
        c = _v(df, "close", t)
        top, bot = _v(df, "cloud_top", t), _v(df, "cloud_bottom", t)
        if np.isnan(top):
            return False, "chưa đủ dữ liệu mây"
        ok = c > top if s is Side.LONG else c < bot
        return ok, f"giá {c:.2f} / mây {bot:.2f}–{top:.2f}"

    def _r_ema_stack(self, df, t, s, p):
        f, sl = _v(df, self.ema_fast, t), _v(df, self.ema_slow, t)
        return s.sign * (f - sl) > 0, f"{self.ema_fast} {f:.2f} / {self.ema_slow} {sl:.2f}"

    def _r_tk_cross(self, df, t, s, p):
        a, b = _v(df, "tenkan", t), _v(df, "kijun", t)
        return s.sign * (a - b) > 0, f"tenkan {a:.2f} / kijun {b:.2f}"

    def _r_adx(self, df, t, s, p):
        a = _v(df, "adx", t)
        return a >= p.get("min", 20), f"ADX {a:.1f}"

    def _r_rsi(self, df, t, s, p):
        r = _v(df, "rsi", t)
        lo, hi = p.get("long", [45, 70]) if s is Side.LONG else p.get("short", [30, 55])
        return lo <= r <= hi, f"RSI {r:.1f} (cần {lo}–{hi})"

    def _r_funding(self, df, t, s, p):
        f = _v(df, "funding_rate", t)
        if np.isnan(f):
            return None, "không có dữ liệu funding"
        ok = f <= p.get("long_max", 0.0005) if s is Side.LONG else f >= p.get("short_min", -0.0005)
        return ok, f"funding {f * 100:.4f}%"

    def _r_volume(self, df, t, s, p):
        r = _v(df, "vol_ratio", t)
        return r >= p.get("min_ratio", 1.5), f"volume {r:.2f}× TB"

    def _r_updown(self, df, t, s, p):
        r = _v(df, "updown_vol_ratio", t)
        if np.isnan(r):
            return None, "không đủ dữ liệu"
        lim = p.get("long_min", 1.2)
        ok = r >= lim if s is Side.LONG else r <= 1 / lim
        return ok, f"volume tăng/giảm {r:.2f}"

    def _r_cvd(self, df, t, s, p):
        w = _v(df, "cvd_window", t)
        if np.isnan(w):
            return None, "không có CVD"
        return s.sign * w > 0, f"CVD cửa sổ {w:.0f}"

    def _r_oi(self, df, t, s, p):
        n = int(p.get("lookback", 6))
        if "open_interest" not in df or t < n:
            return None, "không có dữ liệu OI"
        oi0, oi1 = _v(df, "open_interest", t - n), _v(df, "open_interest", t)
        if np.isnan(oi0) or np.isnan(oi1):
            return None, "không có dữ liệu OI"
        oi_chg = oi1 / oi0 - 1
        px_chg = _v(df, "close", t) / _v(df, "close", t - n) - 1
        ok = oi_chg > p.get("min_change", 0.0) and s.sign * px_chg > 0
        return ok, f"giá {px_chg * 100:+.2f}%, OI {oi_chg * 100:+.2f}%"

    def _r_bb_squeeze(self, df, t, s, p):
        n = int(p.get("lookback", 10))
        if "bb_width_rank" not in df:
            return None, "chưa bật bollinger"
        recent = df["bb_width_rank"].iloc[max(0, t - n) : t + 1]
        lo = recent.min()
        if np.isnan(lo):
            return None, "chưa đủ dữ liệu"
        return lo <= p.get("max_rank", 0.2), f"độ rộng dải thấp nhất {lo:.2f}"

    def _r_flag(self, prefix: str, label: str) -> RuleFn:
        def fn(df, t, s, p):
            col = f"{prefix}_{s.value}"
            hit = bool(df[col].iat[t])
            return not hit, label if hit else "không"
        return fn

    # ------------------------------------------------------------ quyết định
    def evaluate(self, df: pd.DataFrame, t: int, force_side: Side | None = None) -> Decision:
        """Quyết định ở nến t. ``force_side`` bỏ qua kích hoạt, chỉ chấm các quy luật (để giải thích)."""
        if force_side is not None:
            side, trig, frac = force_side, "kiểm tra thủ công", 1.0
        else:
            side, trig, frac, _ = self._trigger(df, t)
        d = Decision(time=df.index[t], side=None, trigger=trig, min_score=int(self.scfg.get("min_score", 2)))
        if side is None:
            if trig:
                d.blocked_by.append(trig)
            return d
        fns = self._rule_fns()
        groups_scored: set[str] = set()
        for name, rule in self.rules.items():
            ok, detail = fns[name](df, t, side, rule.get("params") or {})
            d.checks.append(Check(name, rule["role"], rule["group"], ok, detail))
            if rule["role"] == "gate" and ok is False:
                d.blocked_by.append(f"{name} ({detail})")
            if rule["role"] == "score" and ok:
                groups_scored.add(rule["group"])
        if self.scfg.get("one_vote_per_group", True):
            d.score = len(groups_scored)
        else:
            d.score = sum(1 for c in d.checks if c.role == "score" and c.passed)
        if d.score < d.min_score:
            d.blocked_by.append(f"điểm {d.score} < {d.min_score}")
        if not d.blocked_by:
            d.side = side
            d.size_fraction = frac
        return d

    def signals(self, df: pd.DataFrame, start: int = 0) -> pd.DataFrame:
        """Đánh giá mọi nến từ ``start``; dùng cho lệnh xem tín hiệu và backtest."""
        rows = []
        for t in range(start, len(df)):
            d = self.evaluate(df, t)
            if not d.trigger:
                continue
            rows.append(
                {
                    "time": d.time,
                    "trigger": d.trigger,
                    "side": d.side.value if d.side else "",
                    "score": d.score,
                    "blocked_by": "; ".join(d.blocked_by),
                    "size_fraction": d.size_fraction if d.side else 0.0,
                }
            )
        return pd.DataFrame(rows).set_index("time") if rows else pd.DataFrame(
            columns=["trigger", "side", "score", "blocked_by", "size_fraction"]
        )

    # ------------------------------------------------------------ thoát lệnh
    def exit_actions(self, df: pd.DataFrame, t: int, pos: Position) -> list[tuple[Action, str]]:
        acts: list[tuple[Action, str]] = []
        s = pos.side.sign
        c = _v(df, "close", t)
        if pos.breakout_pos is not None and self.trap_cfg.get("exit_on_trap", True):
            res = evaluate_hold(df, pos.breakout_pos, t, self.trap_cfg)
            if res.status is Hold.TRAP:
                return [(Action.EXIT, f"trap: {res.reason}")]
        if self.scfg.get("exit_on_cloud", True):
            top, bot = _v(df, "cloud_top", t), _v(df, "cloud_bottom", t)
            inside_or_against = (c < top) if s > 0 else (c > bot)
            if not np.isnan(top) and inside_or_against:
                return [(Action.EXIT, "giá đóng cửa vào mây ngược chiều vị thế")]
        be = self.scfg.get("breakeven_atr", 1.0)
        if be and s * (pos.sl - pos.entry_price) < 0 and s * (c - pos.entry_price) >= be * _v(df, "atr", t):
            acts.append((Action.MOVE_SL_BREAKEVEN, f"lãi ≥ {be}×ATR"))
        return acts or [(Action.HOLD, "")]
