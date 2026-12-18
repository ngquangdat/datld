"""Chỉ số hiệu quả từ danh sách lệnh và đường vốn."""

from __future__ import annotations

import numpy as np
import pandas as pd


def trade_stats(trades: pd.DataFrame) -> dict:
    if trades is None or trades.empty:
        return {"trades": 0, "win_rate": np.nan, "avg_r": np.nan, "profit_factor": np.nan,
                "net_pnl": 0.0, "fees": 0.0, "funding": 0.0, "avg_hold_h": np.nan}
    wins = trades.loc[trades["pnl"] > 0, "pnl"].sum()
    losses = -trades.loc[trades["pnl"] < 0, "pnl"].sum()
    hold = (pd.to_datetime(trades["exit_time"]) - pd.to_datetime(trades["entry_time"])).dt.total_seconds() / 3600
    return {
        "trades": int(len(trades)),
        "win_rate": float((trades["pnl"] > 0).mean()),
        "avg_r": float(trades["r_multiple"].mean()),
        "profit_factor": float(wins / losses) if losses > 0 else (np.inf if wins > 0 else np.nan),
        "net_pnl": float(trades["pnl"].sum()),
        "fees": float(trades["fees"].sum()),
        "funding": float(trades["funding"].sum()),
        "avg_hold_h": float(hold.mean()),
    }


def equity_stats(equity: pd.Series, initial: float) -> dict:
    if equity is None or equity.empty:
        return {"return": 0.0, "max_drawdown": 0.0, "sharpe": np.nan}
    peak = equity.cummax()
    dd = (equity / peak - 1).min()
    daily = equity.resample("1D").last().pct_change().dropna()
    sharpe = float(daily.mean() / daily.std() * np.sqrt(365)) if daily.std() > 0 else np.nan
    return {"return": float(equity.iloc[-1] / initial - 1), "max_drawdown": float(-dd), "sharpe": sharpe}


def summarize(result) -> dict:
    """Chỉ số toàn kỳ, in-sample (70% đầu) và out-of-sample (30% cuối)."""
    t = result.trades
    out = {"symbol": result.symbol, **trade_stats(t), **equity_stats(result.equity, result.initial_equity)}
    if result.split_time is not None and not t.empty:
        et = pd.to_datetime(t["entry_time"])
        is_t, oos_t = t[et < result.split_time], t[et >= result.split_time]
        out["trades_is"], out["trades_oos"] = len(is_t), len(oos_t)
        out["pf_is"] = trade_stats(is_t)["profit_factor"]
        out["pf_oos"] = trade_stats(oos_t)["profit_factor"]
        out["avg_r_oos"] = trade_stats(oos_t)["avg_r"]
        eq_oos = result.equity[result.equity.index >= result.split_time]
        out["max_drawdown_oos"] = equity_stats(eq_oos, eq_oos.iloc[0] if len(eq_oos) else 1)["max_drawdown"]
    days = (result.equity.index[-1] - result.equity.index[0]).days if len(result.equity) > 1 else 0
    out["trades_per_day"] = out["trades"] / days if days else np.nan
    out["pauses"] = result.pauses
    return out


def monthly_pnl(trades: pd.DataFrame) -> pd.Series:
    if trades.empty:
        return pd.Series(dtype=float)
    t = trades.copy()
    t["month"] = pd.to_datetime(t["exit_time"]).dt.strftime("%Y-%m")
    return t.groupby("month")["pnl"].sum()


def blocker_counts(signals: pd.DataFrame) -> pd.Series:
    if signals is None or signals.empty:
        return pd.Series(dtype=int)
    b = signals.loc[signals["blocked_by"] != "", "blocked_by"].str.split("; ").explode()
    return b.str.split(" ").str[0].value_counts()
