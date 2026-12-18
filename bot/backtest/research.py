"""Nghiên cứu: so sánh bật/tắt quy luật và đo tỷ lệ trap sau nến bùng nổ."""

from __future__ import annotations

import copy
from typing import Iterable

import numpy as np
import pandas as pd

from ..strategy import FourGateStrategy
from ..strategy.vpa import evaluate_hold
from .metrics import summarize
from .runner import Backtester

COMPARE_COLUMNS = ["trades", "trades_oos", "win_rate", "avg_r", "pf_is", "pf_oos", "avg_r_oos",
                   "max_drawdown", "return", "trades_per_day"]


def variants(cfg: dict) -> Iterable[tuple[str, dict]]:
    """Baseline, rồi mỗi quy luật đổi một lần: đang bật thì tắt; đang tắt thì thử gate và score.

    Thêm biến thể cách kích hoạt: MACD và breakout với 3 cách vào lệnh.
    """
    yield "baseline", cfg
    for name, rule in cfg["rules"].items():
        if rule["role"] == "off":
            for role in ("gate", "score"):
                v = copy.deepcopy(cfg)
                v["rules"][name]["role"] = role
                yield f"+{name} ({role})", v
        else:
            v = copy.deepcopy(cfg)
            v["rules"][name]["role"] = "off"
            yield f"-{name}", v
    for ms in (1, 3):
        if ms != cfg["strategy"].get("min_score"):
            v = copy.deepcopy(cfg)
            v["strategy"]["min_score"] = ms
            yield f"min_score={ms}", v
    for trig, mode in (("macd", None), ("breakout", "early"), ("breakout", "wait"), ("breakout", "split")):
        if trig == cfg["strategy"]["trigger"] and (mode is None or mode == cfg["trap_check"]["entry_mode"]):
            continue
        v = copy.deepcopy(cfg)
        v["strategy"]["trigger"] = trig
        if mode:
            v["trap_check"]["entry_mode"] = mode
        yield f"trigger={trig}" + (f"/{mode}" if mode else ""), v


def compare(cfg: dict, data: dict[str, tuple[pd.DataFrame, pd.DataFrame | None]]) -> pd.DataFrame:
    """Chạy mọi biến thể trên mọi cặp, cộng gộp số lệnh, trung bình các tỷ lệ."""
    rows = []
    for label, v in variants(cfg):
        per = []
        for sym, (df, funding) in data.items():
            per.append(summarize(Backtester(v, sym).run(df, funding)))
        s = pd.DataFrame(per)
        row = {"variant": label}
        for col in COMPARE_COLUMNS:
            if col not in s:
                row[col] = np.nan
            elif col in ("trades", "trades_oos", "trades_per_day"):
                row[col] = s[col].sum()
            else:
                row[col] = s[col].replace([np.inf, -np.inf], np.nan).mean()
        rows.append(row)
    out = pd.DataFrame(rows).set_index("variant")
    base = out.loc["baseline"]
    out["keep?"] = ""
    for label in out.index[1:]:
        r = out.loc[label]
        better = (r["pf_oos"] - base["pf_oos"] >= 0.1) and (r["max_drawdown"] <= base["max_drawdown"] + 1e-9) \
            and (r["trades"] >= 0.7 * base["trades"])
        out.loc[label, "keep?"] = "tốt hơn" if better else ""
    return out


def trap_study(cfg: dict, df: pd.DataFrame, horizons=(6, 12, 24), holds=(1, 2, 3, 5)) -> dict[str, pd.DataFrame]:
    """Nghiên cứu sự kiện: mọi nến bùng nổ, trạng thái sau N nến và lợi nhuận về sau (đơn vị ATR)."""
    strat = FourGateStrategy(cfg)
    data = strat.populate(df)
    pos = np.flatnonzero(data["bo_dir"].to_numpy() != 0)
    c, atr = data["close"].to_numpy(float), data["atr"].to_numpy(float)
    rows = []
    max_h = max(horizons)
    for b in pos:
        if b + max(holds) + max_h >= len(data) or np.isnan(atr[b]):
            continue
        s = int(data["bo_dir"].iat[b])
        row = {
            "time": data.index[b],
            "dir": s,
            "vol_ratio": data["vol_ratio"].iat[b],
            "adx": data["adx"].iat[b] if "adx" in data else np.nan,
            "hour": data.index[b].hour,
        }
        if "open_interest" in data and b >= 6:
            oi0, oi1 = data["open_interest"].iat[b - 6], data["open_interest"].iat[b]
            row["oi_up"] = (oi1 > oi0) if not (np.isnan(oi0) or np.isnan(oi1)) else np.nan
        for hz in horizons:
            row[f"ret_{hz}"] = s * (c[b + hz] - c[b]) / atr[b]
        for n in holds:
            p = dict(cfg["trap_check"], hold_candles=n)
            res = evaluate_hold(data, b, b + n, p)
            row[f"status_{n}"] = res.status.value
            # nếu chờ xác nhận rồi mới vào: lợi nhuận từ nến b+n, và giá đã chạy bao nhiêu khi chờ
            row[f"wait_cost_{n}"] = s * (c[b + n] - c[b]) / atr[b]
            for hz in horizons:
                row[f"ret_{hz}_after_{n}"] = s * (c[b + n + hz] - c[b + n]) / atr[b]
        rows.append(row)
    ev = pd.DataFrame(rows)
    if ev.empty:
        return {"events": ev}
    out = {"events": ev}
    n_main = int(cfg["trap_check"].get("hold_candles", 3))
    st = f"status_{n_main}"
    out["by_status"] = ev.groupby(st).agg(
        events=("dir", "size"),
        ret_12=("ret_12", "mean"),
        ret_24=("ret_24", "mean"),
        ret_12_after_wait=(f"ret_12_after_{n_main}", "mean"),
        wait_cost=(f"wait_cost_{n_main}", "mean"),
    )
    out["trap_rate_by_n"] = pd.DataFrame(
        {f"N={n}": ev[f"status_{n}"].value_counts(normalize=True) for n in holds}
    ).fillna(0.0)
    ev["vol_bucket"] = pd.cut(ev["vol_ratio"], [0, 3, 5, np.inf], labels=["2–3×", "3–5×", ">5×"], right=False)
    ev["regime"] = np.where(ev["adx"] >= 20, "ADX ≥ 20", "ADX < 20")
    ev["is_trap"] = ev[st] == "trap"
    out["trap_rate_by_volume"] = ev.groupby("vol_bucket", observed=True)["is_trap"].agg(["size", "mean"])
    out["trap_rate_by_regime"] = ev.groupby("regime")["is_trap"].agg(["size", "mean"])
    out["trap_rate_by_hour"] = ev.groupby(ev["hour"] // 4 * 4)["is_trap"].agg(["size", "mean"])
    if "oi_up" in ev:
        out["trap_rate_by_oi"] = ev.dropna(subset=["oi_up"]).groupby("oi_up")["is_trap"].agg(["size", "mean"])
    all_ret = ev["ret_12"].mean()
    conf = ev.loc[ev[st] == "confirmed", f"ret_12_after_{n_main}"].mean()
    out["verdict"] = pd.DataFrame(
        {"value": [len(ev), ev["is_trap"].mean(), all_ret, conf]},
        index=["số sự kiện", f"tỷ lệ trap (N={n_main})", "lãi TB 12 nến, mọi bùng nổ (ATR)",
               "lãi TB 12 nến sau khi xác nhận (ATR)"],
    )
    return out
