"""Báo cáo HTML một file, không cần thư viện vẽ: đường vốn, drawdown, lãi/lỗ theo tháng."""

from __future__ import annotations

import html
from pathlib import Path

import numpy as np
import pandas as pd

from .metrics import blocker_counts, monthly_pnl, summarize

LABELS = {
    "trades": "Số lệnh", "win_rate": "Tỷ lệ thắng", "avg_r": "R trung bình", "profit_factor": "Profit factor",
    "net_pnl": "Lãi ròng (USDT)", "fees": "Phí (USDT)", "funding": "Funding (USDT)", "avg_hold_h": "Giữ lệnh TB (giờ)",
    "return": "Lợi nhuận", "max_drawdown": "Drawdown tối đa", "sharpe": "Sharpe (năm)", "trades_is": "Số lệnh in-sample",
    "trades_oos": "Số lệnh out-of-sample", "pf_is": "Profit factor in-sample", "pf_oos": "Profit factor out-of-sample",
    "avg_r_oos": "R TB out-of-sample", "max_drawdown_oos": "Drawdown out-of-sample", "trades_per_day": "Lệnh mỗi ngày",
    "pauses": "Số lần tạm dừng (chuỗi thua)",
}
PCT = {"win_rate", "return", "max_drawdown", "max_drawdown_oos"}


def _fmt(k, v):
    if isinstance(v, str):
        return html.escape(v)
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "–"
    if isinstance(v, float) and np.isinf(v):
        return "∞"
    if k in PCT:
        return f"{v * 100:.1f}%"
    return f"{v:,.2f}" if isinstance(v, float) else f"{v:,}"


def _svg_line(series: pd.Series, height=220, width=900, color="#2563eb", fill=False, title="") -> str:
    s = series.dropna()
    if len(s) < 2:
        return ""
    step = max(1, len(s) // 1500)
    s = s.iloc[::step]
    lo, hi = float(s.min()), float(s.max())
    if hi == lo:
        hi = lo + 1
    pad = 36
    xs = np.linspace(pad, width - 8, len(s))
    ys = 8 + (hi - s.to_numpy(float)) / (hi - lo) * (height - 30)
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    area = f'<polygon points="{pad},{8 + (hi - min(max(0, lo), hi)) / (hi - lo) * (height - 30):.1f} {pts} {width - 8},{8 + (hi - min(max(0, lo), hi)) / (hi - lo) * (height - 30):.1f}" fill="{color}" fill-opacity="0.15"/>' if fill else ""
    ticks = "".join(
        f'<text x="{pad - 4}" y="{8 + (hi - v) / (hi - lo) * (height - 30) + 4:.1f}" text-anchor="end" font-size="10" fill="#666">{v:,.0f}</text>'
        for v in (lo, (lo + hi) / 2, hi)
    )
    first, last = s.index[0].strftime("%Y-%m-%d"), s.index[-1].strftime("%Y-%m-%d")
    return (
        f'<h3>{html.escape(title)}</h3><svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{html.escape(title)}">'
        f'{area}<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="1.4"/>{ticks}'
        f'<text x="{pad}" y="{height - 4}" font-size="10" fill="#666">{first}</text>'
        f'<text x="{width - 8}" y="{height - 4}" font-size="10" fill="#666" text-anchor="end">{last}</text></svg>'
    )


def _table(df: pd.DataFrame | pd.Series, pct_cols=()) -> str:
    if isinstance(df, pd.Series):
        df = df.to_frame()
    if df.empty:
        return "<p>Không có dữ liệu.</p>"
    head = "".join(f"<th>{html.escape(str(c))}</th>" for c in [df.index.name or ""] + list(df.columns))
    body = []
    for i, row in df.iterrows():
        cells = "".join(f"<td>{_fmt(c if c in pct_cols else '', v)}</td>" for c, v in row.items())
        body.append(f"<tr><th>{html.escape(str(i))}</th>{cells}</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


CSS = """body{font-family:system-ui,sans-serif;max-width:960px;margin:24px auto;padding:0 16px;color:#111}
table{border-collapse:collapse;margin:8px 0 24px;font-size:13px}td,th{border-bottom:1px solid #e5e7eb;padding:4px 10px;text-align:right}
th:first-child{text-align:left}h1{font-size:22px}h2{font-size:17px;margin-top:28px}h3{font-size:14px;color:#444}
.note{color:#555;font-size:13px}"""


def write_report(results: list, path: str | Path, title: str = "Backtest") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    parts = [f"<!doctype html><meta charset='utf-8'><title>{html.escape(title)}</title><style>{CSS}</style>",
             f"<h1>{html.escape(title)}</h1>"]
    summ = pd.DataFrame([summarize(r) for r in results]).set_index("symbol").T
    summ.index = [LABELS.get(i, i) for i in summ.index]
    rev = {v: k for k, v in LABELS.items()}
    rows = "".join(
        f"<tr><th>{html.escape(str(i))}</th>" + "".join(f"<td>{_fmt(rev.get(i, ''), v)}</td>" for v in row) + "</tr>"
        for i, row in summ.iterrows()
    )
    parts.append("<h2>Tổng quan</h2><table><thead><tr><th></th>"
                 + "".join(f"<th>{html.escape(c)}</th>" for c in summ.columns) + f"</tr></thead><tbody>{rows}</tbody></table>")
    r0 = results[0]
    if r0.split_time is not None:
        parts.append(f"<p class='note'>In-sample: trước {r0.split_time:%Y-%m-%d}; out-of-sample: từ {r0.split_time:%Y-%m-%d}. "
                     f"Phí {r0.meta['fee'] * 100:.3f}%/lần khớp, trượt giá {r0.meta['slippage'] * 100:.3f}%; SL khớp trước nếu một nến chạm cả SL và TP.</p>")
    for r in results:
        parts.append(f"<h2>{html.escape(r.symbol)}</h2>")
        parts.append(_svg_line(r.equity, title="Đường vốn (USDT)", fill=False))
        dd = (r.equity / r.equity.cummax() - 1) * 100
        parts.append(_svg_line(dd, height=140, color="#dc2626", fill=True, title="Drawdown (%)"))
        m = monthly_pnl(r.trades)
        if len(m):
            parts.append("<h3>Lãi/lỗ theo tháng (USDT)</h3>" + _table(m.rename("pnl")))
        b = blocker_counts(r.signals)
        if len(b):
            parts.append("<h3>Điều kiện chặn tín hiệu nhiều nhất</h3>" + _table(b.head(12).rename("số lần")))
        if not r.trades.empty:
            if "exit_reason" in r.trades:
                parts.append("<h3>Lý do thoát lệnh</h3>" + _table(r.trades["exit_reason"].value_counts().rename("số lệnh")))
            cols = ["entry_time", "side", "trigger", "entry_price", "exit_time", "exit_price", "exit_reason", "pnl", "r_multiple"]
            last = r.trades[cols].tail(30).copy()
            last["entry_time"] = pd.to_datetime(last["entry_time"]).dt.strftime("%Y-%m-%d %H:%M")
            last["exit_time"] = pd.to_datetime(last["exit_time"]).dt.strftime("%Y-%m-%d %H:%M")
            parts.append("<h3>30 lệnh gần nhất</h3>" + _table(last.reset_index(drop=True)))
    path.write_text("\n".join(parts), encoding="utf-8")
    return path
