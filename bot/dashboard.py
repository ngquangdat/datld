"""Màn hình tổng hợp: một trang web đọc database của bot (chỉ đọc, không đặt lệnh).

    python -m bot dashboard                 # http://127.0.0.1:8080
    python -m bot dashboard --port 9000 --db data/bot-testnet.db

Mặc định chỉ nghe trên 127.0.0.1. Xem từ điện thoại/máy khác: dùng SSH tunnel
(``ssh -L 8080:127.0.0.1:8080 user@vps``) hoặc đặt ``DASHBOARD_TOKEN`` trong .env
rồi mở ``http://ip-vps:8080/?token=...``.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import math
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .store import Store

log = logging.getLogger(__name__)

STALE_MS = 5 * 60_000


def _tz(name: str):
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - máy không có dữ liệu múi giờ: dùng UTC+7
        return timezone(timedelta(hours=7))


# ---------------------------------------------------------------- số liệu
def collect(store: Store, now_ms: int | None = None, days: int = 30) -> dict:
    now_ms = now_ms or int(time.time() * 1000)
    snap = store.get("snapshot") or {}
    trades = store.trades()
    closed = [t for t in trades if t["status"] == "closed" and t["pnl"] is not None]
    closed.sort(key=lambda t: t["exit_time"] or 0)

    pnls = [float(t["pnl"]) for t in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    rs = [float(t["pnl"]) / t["risk_usd"] for t in closed if t.get("risk_usd")]
    gross_loss = -sum(losses)
    stats = {
        "n": len(closed),
        "wins": len(wins),
        "win_rate": len(wins) / len(closed) if closed else None,
        "pnl": sum(pnls),
        "fees": sum(float(t["fee"] or 0) for t in closed),
        "profit_factor": (sum(wins) / gross_loss) if gross_loss > 0 else (math.inf if wins else None),
        "avg_r": sum(rs) / len(rs) if rs else None,
        "best": max(pnls) if pnls else None,
        "worst": min(pnls) if pnls else None,
    }

    # đường vốn: ảnh chụp của bot; chưa có thì dựng từ lãi/lỗ đã chốt
    curve = store.equity_history()
    if len(curve) < 2 and closed:
        first_day = store.conn.execute("SELECT start_equity FROM daily_stats WHERE start_equity IS NOT NULL "
                                       "ORDER BY date LIMIT 1").fetchone()
        base = float(first_day[0]) if first_day else float(snap.get("equity", 0)) - stats["pnl"]
        curve = [(int(closed[0]["entry_time"]), base)]
        run = base
        for t in closed:
            run += float(t["pnl"])
            curve.append((int(t["exit_time"]), run))
    peak, mdd = -math.inf, 0.0
    for _, e in curve:
        peak = max(peak, e)
        if peak > 0:
            mdd = max(mdd, 1 - e / peak)
    stats["max_dd"] = mdd if curve else None
    start_equity = curve[0][1] if curve else None

    # lãi/lỗ theo ngày UTC (ngày đóng lệnh), đủ ``days`` ngày gần nhất kể cả ngày không có lệnh
    by_day: dict[str, list[float]] = defaultdict(list)
    for t in closed:
        d = datetime.fromtimestamp(t["exit_time"] / 1000, tz=timezone.utc).date().isoformat()
        by_day[d].append(float(t["pnl"]))
    today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date()
    daily = []
    for i in range(days - 1, -1, -1):
        d = (today - timedelta(days=i)).isoformat()
        daily.append({"date": d, "pnl": sum(by_day.get(d, [])), "trades": len(by_day.get(d, []))})

    rows = store.conn.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT 500").fetchall()
    decisions = [dict(r) for r in rows]
    blockers: Counter = Counter()
    for d in decisions:
        if d["action"] and d["action"].startswith("risk:"):
            blockers["giới hạn rủi ro"] += 1
            continue
        for b in filter(None, (d["blocked_by"] or "").split("; ")):
            name = b.split(" (")[0]
            blockers["thiếu điểm" if name.startswith("điểm ") else name] += 1

    return {
        "now": now_ms,
        "snapshot": snap,
        "stale": (now_ms - int(snap["time"])) > STALE_MS if snap.get("time") else True,
        "stats": stats,
        "start_equity": start_equity,
        "curve": curve,
        "daily": daily,
        "trades": list(reversed(closed))[:20],
        "decisions": decisions[:25],
        "blockers": blockers.most_common(8),
        "signals_total": len(decisions),
        "signals_entered": sum(1 for d in decisions if (d["action"] or "").startswith("open")),
    }


# ---------------------------------------------------------------- định dạng
def _money(x, sign=False) -> str:
    if x is None:
        return "–"
    return f"{x:+,.2f}" if sign else f"{x:,.2f}"


def _pct(x, sign=False) -> str:
    if x is None:
        return "–"
    return f"{x * 100:+.2f}%" if sign else f"{x * 100:.1f}%"


def _num(x: float) -> str:
    return f"{x:,.10f}".rstrip("0").rstrip(".") if x is not None else "–"


def _px(x) -> str:
    """Giá: số chữ số thập phân theo độ lớn, không in đuôi dài do giá trung bình."""
    if x is None:
        return "–"
    a = abs(x)
    d = 2 if a >= 100 else 4 if a >= 1 else 6
    return f"{x:,.{d}f}"


def _cls(x) -> str:
    if x is None or x == 0:
        return ""
    return "pos" if x > 0 else "neg"


def _nice_ticks(lo: float, hi: float, n: int = 4) -> list[float]:
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step) * step
    ticks, v = [], start
    while v <= hi + step * 0.001:
        ticks.append(round(v, 10))
        v += step
    if ticks[-1] < hi:
        ticks.append(round(ticks[-1] + step, 10))
    return ticks


def _tick_label(v: float) -> str:
    if abs(v) >= 10_000:
        return f"{v / 1000:,.0f}K" if v % 1000 == 0 else f"{v / 1000:,.1f}K"
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}"


# ---------------------------------------------------------------- biểu đồ
W, H = 640, 220
PAD_L, PAD_R, PAD_T, PAD_B = 52, 12, 12, 26


def _equity_svg(curve: list[tuple[int, float]], tz) -> str:
    if len(curve) < 2:
        return '<p class="empty">Chưa đủ dữ liệu. Đường vốn xuất hiện sau vài nến đầu tiên.</p>'
    xs = [c[0] for c in curve]
    ys = [c[1] for c in curve]
    ticks = _nice_ticks(min(ys), max(ys))
    y0, y1 = ticks[0], ticks[-1]
    x0, x1 = xs[0], xs[-1] if xs[-1] > xs[0] else xs[0] + 1

    def sx(x):
        return PAD_L + (x - x0) / (x1 - x0) * (W - PAD_L - PAD_R)

    def sy(y):
        return PAD_T + (1 - (y - y0) / (y1 - y0)) * (H - PAD_T - PAD_B)

    parts = [f'<svg viewBox="0 0 {W} {H}" class="chart" id="eq" role="img" aria-label="Đường vốn">']
    for t in ticks:
        parts.append(f'<line class="grid" x1="{PAD_L}" x2="{W - PAD_R}" y1="{sy(t):.1f}" y2="{sy(t):.1f}"/>'
                     f'<text class="tick" x="{PAD_L - 6}" y="{sy(t) + 4:.1f}" text-anchor="end">{_tick_label(t)}</text>')
    for i in range(4):
        x = x0 + (x1 - x0) * i / 3
        lbl = datetime.fromtimestamp(x / 1000, tz=tz).strftime("%d/%m")
        anchor = "start" if i == 0 else "end" if i == 3 else "middle"
        parts.append(f'<text class="tick" x="{sx(x):.1f}" y="{H - 8}" text-anchor="{anchor}">{lbl}</text>')
    pts = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in curve)
    parts.append(f'<polyline class="line" points="{pts}"/>')
    lx, ly = sx(xs[-1]), sy(ys[-1])
    parts.append(f'<circle class="dot" cx="{lx:.1f}" cy="{ly:.1f}" r="4"/>')
    parts.append('<line class="cross" id="eq-x" y1="{0}" y2="{1}" visibility="hidden"/>'.format(PAD_T, H - PAD_B))
    parts.append('<circle class="dot" id="eq-d" r="4" visibility="hidden"/>')
    parts.append(f'<rect class="hit" x="{PAD_L}" y="0" width="{W - PAD_L - PAD_R}" height="{H}"/>')
    parts.append("</svg>")
    data = [[round(sx(x), 1), round(sy(y), 1),
             datetime.fromtimestamp(x / 1000, tz=tz).strftime("%d/%m %H:%M"), f"{y:,.2f}"] for x, y in curve]
    parts.append(f'<script type="application/json" id="eq-data">{json.dumps(data)}</script>')
    return "".join(parts)


def _bar_path(x: float, w: float, y_base: float, y_end: float, r: float = 4.0) -> str:
    """Cột bo tròn 4px ở đầu dữ liệu, phẳng ở đường gốc."""
    h = abs(y_end - y_base)
    r = min(r, h, w / 2)
    if y_end < y_base:  # cột dương, đi lên
        return (f"M{x:.1f},{y_base:.1f}V{y_end + r:.1f}Q{x:.1f},{y_end:.1f} {x + r:.1f},{y_end:.1f}"
                f"H{x + w - r:.1f}Q{x + w:.1f},{y_end:.1f} {x + w:.1f},{y_end + r:.1f}V{y_base:.1f}Z")
    return (f"M{x:.1f},{y_base:.1f}V{y_end - r:.1f}Q{x:.1f},{y_end:.1f} {x + r:.1f},{y_end:.1f}"
            f"H{x + w - r:.1f}Q{x + w:.1f},{y_end:.1f} {x + w:.1f},{y_end - r:.1f}V{y_base:.1f}Z")


def _daily_svg(daily: list[dict]) -> str:
    vals = [d["pnl"] for d in daily]
    if not any(vals):
        return '<p class="empty">Chưa có lệnh nào đóng trong 30 ngày qua.</p>'
    ticks = _nice_ticks(min(0.0, min(vals)), max(0.0, max(vals)))
    y0, y1 = ticks[0], ticks[-1]

    def sy(y):
        return PAD_T + (1 - (y - y0) / (y1 - y0)) * (H - PAD_T - PAD_B)

    n = len(daily)
    slot = (W - PAD_L - PAD_R) / n
    bw = max(2.0, slot - 2)  # khe 2px giữa các cột
    parts = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="Lãi lỗ theo ngày">']
    for t in ticks:
        parts.append(f'<line class="grid" x1="{PAD_L}" x2="{W - PAD_R}" y1="{sy(t):.1f}" y2="{sy(t):.1f}"/>'
                     f'<text class="tick" x="{PAD_L - 6}" y="{sy(t) + 4:.1f}" text-anchor="end">{_tick_label(t)}</text>')
    base = sy(0)
    for i, d in enumerate(daily):
        x = PAD_L + i * slot + 1
        tip = f'{d["date"][8:10]}/{d["date"][5:7]}: {_money(d["pnl"], True)} USDT · {d["trades"]} lệnh'
        if d["pnl"]:
            cls = "bar-pos" if d["pnl"] > 0 else "bar-neg"
            parts.append(f'<path class="{cls}" d="{_bar_path(x, bw, base, sy(d["pnl"]))}"/>')
        parts.append(f'<rect class="hit" data-tip="{html.escape(tip)}" x="{PAD_L + i * slot:.1f}" y="{PAD_T}" '
                     f'width="{slot:.1f}" height="{H - PAD_T - PAD_B}"/>')
    parts.append(f'<line class="axis" x1="{PAD_L}" x2="{W - PAD_R}" y1="{base:.1f}" y2="{base:.1f}"/>')
    for i in (0, n // 2, n - 1):
        d = daily[i]["date"]
        anchor = "start" if i == 0 else "end" if i == n - 1 else "middle"
        parts.append(f'<text class="tick" x="{PAD_L + (i + 0.5) * slot:.1f}" y="{H - 8}" '
                     f'text-anchor="{anchor}">{d[8:10]}/{d[5:7]}</text>')
    parts.append("</svg>")
    return "".join(parts)


# ---------------------------------------------------------------- trang
CSS = """
.viz-root{color-scheme:light;--page:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;
--border:rgba(11,11,11,.10);--s1:#257de0;--neg:#ec4647;--up:#006c10;--down:#c62a2b;--good:#0aac23;--warn:#fbb315;--crit:#dc3c3d}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--s1:#338ced;--neg:#eb6263;--up:#53c556;--down:#eb6263}}
*{box-sizing:border-box}body{margin:0}
.viz-root{background:var(--page);color:var(--ink);font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;
min-height:100vh;padding:16px;max-width:1100px;margin:0 auto}
header{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:baseline;justify-content:space-between;margin-bottom:12px}
h1{font-size:20px;margin:0}h2{font-size:15px;margin:0 0 8px}.sub{color:var(--ink2);font-size:13px}
.status{display:inline-flex;gap:6px;align-items:center;font-weight:600}.status i{font-style:normal}
.st-good i{color:var(--good)}.st-warn i{color:var(--warn)}.st-crit i{color:var(--crit)}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;margin-bottom:12px}
.tile,.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:12px}
.tile .k{color:var(--ink2);font-size:12px}.tile .v{font-size:22px;font-weight:600;margin-top:2px}
.tile .d{font-size:12px;color:var(--ink2);margin-top:2px}
.pos{color:var(--up)}.neg{color:var(--down)}
.grid2{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;margin-bottom:12px}.grid2>*{min-width:0}
@media(min-width:820px){.grid2{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}}
.card{margin-bottom:12px;position:relative}.grid2 .card{margin-bottom:0}
.chart{width:100%;height:auto;display:block;touch-action:pan-y}
.grid{stroke:var(--grid);stroke-width:1}.axis{stroke:var(--axis);stroke-width:1}
.tick{fill:var(--ink2);font-size:13px;font-variant-numeric:tabular-nums}
.line{fill:none;stroke:var(--s1);stroke-width:2;stroke-linejoin:round}
.dot{fill:var(--s1);stroke:var(--surface);stroke-width:2}.cross{stroke:var(--axis);stroke-width:1}
.bar-pos{fill:var(--s1)}.bar-neg{fill:var(--neg)}.hit{fill:transparent}
.legend{display:flex;gap:14px;font-size:12px;color:var(--ink2);margin:-2px 0 6px}
.legend span::before{content:"";display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px;background:var(--c)}
.tip{position:fixed;pointer-events:none;background:var(--surface);color:var(--ink);border:1px solid var(--border);
border-radius:6px;padding:5px 8px;font-size:12px;box-shadow:0 2px 8px rgba(0,0,0,.15);display:none;z-index:9;white-space:nowrap}
.tbl{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:6px 8px;border-bottom:1px solid var(--grid);text-align:left;white-space:nowrap}
th{color:var(--ink2);font-weight:500;font-size:12px}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.empty{color:var(--ink2);margin:8px 0}.tag{font-size:11px;padding:1px 6px;border-radius:4px;border:1px solid var(--border)}
.bars{list-style:none;margin:0;padding:0}.bars li{display:grid;grid-template-columns:minmax(90px,1fr) 2fr 36px;gap:8px;align-items:center;margin:4px 0;font-size:13px}
.bars .b{height:10px;background:var(--s1);border-radius:0 4px 4px 0}.bars .c{text-align:right;color:var(--ink2);font-variant-numeric:tabular-nums}
footer{color:var(--ink2);font-size:12px;margin-top:8px}
"""

JS = """
(function(){var tip=document.getElementById('tip');
function show(e,t){tip.textContent=t;tip.style.display='block';var x=e.clientX+12,y=e.clientY-34;
if(x+tip.offsetWidth>innerWidth-8)x=e.clientX-tip.offsetWidth-12;tip.style.left=x+'px';tip.style.top=Math.max(4,y)+'px'}
function hide(){tip.style.display='none'}
document.querySelectorAll('[data-tip]').forEach(function(r){r.addEventListener('pointermove',function(e){show(e,r.dataset.tip)});
r.addEventListener('pointerleave',hide)});
var svg=document.getElementById('eq');if(!svg)return;var data=JSON.parse(document.getElementById('eq-data').textContent);
var cx=document.getElementById('eq-x'),dot=document.getElementById('eq-d');
svg.addEventListener('pointermove',function(e){var p=svg.createSVGPoint();p.x=e.clientX;p.y=e.clientY;
var q=p.matrixTransform(svg.getScreenCTM().inverse()),best=0;
for(var i=1;i<data.length;i++)if(Math.abs(data[i][0]-q.x)<Math.abs(data[best][0]-q.x))best=i;var d=data[best];
cx.setAttribute('x1',d[0]);cx.setAttribute('x2',d[0]);cx.setAttribute('visibility','visible');
dot.setAttribute('cx',d[0]);dot.setAttribute('cy',d[1]);dot.setAttribute('visibility','visible');show(e,d[2]+' · '+d[3]+' USDT')});
svg.addEventListener('pointerleave',function(){cx.setAttribute('visibility','hidden');dot.setAttribute('visibility','hidden');hide()});
})();
"""


def _status(data: dict, tz) -> str:
    snap = data["snapshot"]
    if not snap:
        return '<span class="status st-warn"><i>⚠</i>Chưa có dữ liệu: bot chưa chạy vòng nào</span>'
    if data["stale"]:
        mins = (data["now"] - int(snap["time"])) // 60_000
        return f'<span class="status st-crit"><i>⛔</i>Mất kết nối: không có cập nhật {mins} phút</span>'
    if snap.get("paused"):
        return '<span class="status st-warn"><i>⏸</i>Tạm dừng mở lệnh mới</span>'
    if snap.get("signal_only"):
        return '<span class="status st-good"><i>●</i>Đang chạy · chỉ báo tín hiệu</span>'
    return '<span class="status st-good"><i>●</i>Đang chạy</span>'


def render(data: dict, tz_name: str = "Asia/Ho_Chi_Minh") -> str:
    tz = _tz(tz_name)
    e = html.escape
    snap, st = data["snapshot"], data["stats"]
    equity = snap.get("equity")
    start = data["start_equity"]
    total_chg = (equity / start - 1) if equity and start else None
    today = snap.get("realized_today")
    day_start = snap.get("day_start_equity") or 0
    upd = datetime.fromtimestamp(int(snap["time"]) / 1000, tz=tz).strftime("%H:%M %d/%m") if snap.get("time") else "–"
    unreal = sum(p["unrealized"] for p in snap.get("positions", []))
    pf = st["profit_factor"]
    pf_txt = "∞" if pf == math.inf else ("–" if pf is None else f"{pf:.2f}")

    def tile(k, v, d="", cls=""):
        return f'<div class="tile"><div class="k">{k}</div><div class="v {cls}">{v}</div><div class="d">{d}</div></div>'

    tiles = "".join([
        tile("Vốn (USDT)", _money(equity), f"từ {_money(start)} · <span class='{_cls(total_chg)}'>{_pct(total_chg, True)}</span>"),
        tile("Lãi/lỗ hôm nay (UTC)", _money(today, True), _pct(today / day_start, True) if day_start and today is not None else "",
             _cls(today)),
        tile("Lãi tạm tính", _money(unreal, True), f"{len(snap.get('positions', []))} vị thế mở", _cls(unreal)),
        tile("Tổng lãi/lỗ đã chốt", _money(st["pnl"], True), f"phí {_money(st['fees'])}", _cls(st["pnl"])),
        tile("Tỷ lệ thắng", _pct(st["win_rate"]), f"{st['wins']}/{st['n']} lệnh"),
        tile("Profit factor", pf_txt, f"TB {st['avg_r']:+.2f}R / lệnh" if st["avg_r"] is not None else ""),
        tile("Sụt giảm lớn nhất", _pct(st["max_dd"]), "từ đỉnh vốn"),
        tile("Chuỗi thua hiện tại", str(snap.get("consecutive_losses", 0)), "dừng ở 5 lệnh"),
    ])

    pos_rows = "".join(
        f"<tr><td>{e(p['symbol'])}</td><td>{'Long' if p['side'] == 'long' else 'Short'}</td>"
        f"<td class='n {_cls(p['unrealized'])}'>{_money(p['unrealized'], True)}</td>"
        f"<td class='n'>{_num(p['qty'])}</td><td class='n'>{_px(p['entry'])}</td><td class='n'>{_px(p['mark'])}</td>"
        f"<td class='n'>{_px(p['sl']) if p['sl'] else '–'}</td><td class='n'>{_px(p['tp']) if p['tp'] else '–'}</td>"
        f"<td>{e(p.get('trigger') or '') if p['bot'] else '<span class=tag>đặt tay</span>'}</td></tr>"
        for p in snap.get("positions", []))
    positions = (f"<div class='tbl'><table><tr><th>Cặp</th><th>Chiều</th><th class='n'>Lãi tạm</th><th class='n'>KL</th>"
                 f"<th class='n'>Giá vào</th><th class='n'>Giá mark</th><th class='n'>SL</th><th class='n'>TP</th>"
                 f"<th>Lý do vào</th></tr>{pos_rows}</table></div>") if pos_rows else "<p class='empty'>Không có vị thế mở.</p>"

    def ts(ms):
        return datetime.fromtimestamp(int(ms) / 1000, tz=tz).strftime("%d/%m %H:%M") if ms else "–"

    tr_rows = "".join(
        f"<tr><td>{ts(t['exit_time'])}</td><td>{e(t['symbol'])}</td><td>{'Long' if t['side'] == 'long' else 'Short'}</td>"
        f"<td class='n {_cls(t['pnl'])}'>{_money(t['pnl'], True)}</td>"
        f"<td class='n {_cls(t['pnl'])}'>{(t['pnl'] / t['risk_usd']):+.2f}R</td>"
        f"<td class='n'>{_px(t['entry_price'])}</td><td class='n'>{_px(t['exit_price'])}</td>"
        f"<td>{e(t['exit_reason'] or '')}</td></tr>"
        if t.get("risk_usd") else "" for t in data["trades"])
    trades = (f"<div class='tbl'><table><tr><th>Đóng lúc</th><th>Cặp</th><th>Chiều</th><th class='n'>Lãi/lỗ</th>"
              f"<th class='n'>R</th><th class='n'>Vào</th><th class='n'>Ra</th><th>Lý do đóng</th></tr>{tr_rows}</table></div>"
              ) if tr_rows else "<p class='empty'>Chưa có lệnh nào đóng.</p>"

    dec_rows = "".join(
        f"<tr><td>{ts(d['candle_time'])}</td><td>{e(d['symbol'])}</td><td>{e(d['trigger'] or '')}</td>"
        f"<td class='n'>{d['score']}</td><td>{e(d['action'] or '')}</td>"
        f"<td style='white-space:normal;min-width:220px'>{e(d['blocked_by'] or '')}</td></tr>"
        for d in data["decisions"])
    decisions = (f"<div class='tbl'><table><tr><th>Nến</th><th>Cặp</th><th>Kích hoạt</th><th class='n'>Điểm</th>"
                 f"<th>Kết quả</th><th>Bị chặn bởi</th></tr>{dec_rows}</table></div>"
                 ) if dec_rows else "<p class='empty'>Chưa có tín hiệu nào.</p>"

    top = data["blockers"][0][1] if data["blockers"] else 1
    blockers = "".join(f"<li><span>{e(k)}</span><span class='b' style='width:{v / top * 100:.0f}%'></span>"
                       f"<span class='c'>{v}</span></li>" for k, v in data["blockers"])
    blockers = f"<ul class='bars'>{blockers}</ul>" if blockers else "<p class='empty'>Chưa có tín hiệu bị chặn.</p>"

    exch = snap.get("exchange", "?")
    mode = e(f"{snap.get('mode', '?')}{'' if exch == snap.get('mode') else ' · ' + exch} · "
             f"{', '.join(snap.get('symbols', []))} · {snap.get('timeframe', '')}") if snap else ""
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="60">
<title>Bot futures · tổng hợp</title><style>{CSS}</style></head><body><div class="viz-root">
<header><div><h1>Bot futures · tổng hợp</h1><div class="sub">{mode}</div></div>
<div>{_status(data, tz)}<div class="sub">Cập nhật {upd} · tự làm mới mỗi phút</div></div></header>
<section class="tiles">{tiles}</section>
<div class="grid2">
<div class="card"><h2>Đường vốn (USDT)</h2>{_equity_svg(data["curve"], tz)}</div>
<div class="card"><h2>Lãi/lỗ theo ngày, 30 ngày (USDT)</h2>
<div class="legend"><span style="--c:var(--s1)">Lãi</span><span style="--c:var(--neg)">Lỗ</span></div>{_daily_svg(data["daily"])}</div>
</div>
<div class="card"><h2>Vị thế đang mở</h2>{positions}</div>
<div class="grid2">
<div class="card"><h2>Lý do tín hiệu bị chặn</h2><div class="sub" style="margin-bottom:6px">
{data["signals_total"]} tín hiệu gần nhất, {data["signals_entered"]} lần vào lệnh</div>{blockers}</div>
<div class="card"><h2>Lệnh đã đóng gần đây</h2>{trades}</div>
</div>
<div class="card"><h2>Nhật ký quyết định</h2>{decisions}</div>
<footer>Chỉ đọc dữ liệu, không đặt lệnh. Giờ hiển thị theo {e(tz_name)}; ngày giao dịch tính theo UTC.</footer>
<div class="tip" id="tip"></div></div><script>{JS}</script></body></html>"""


# ---------------------------------------------------------------- máy chủ
def serve(db: str | Path, host: str = "127.0.0.1", port: int = 8080, token: str = "",
          tz_name: str = "Asia/Ho_Chi_Minh", allow_open: bool = False) -> None:
    if not Path(db).exists():
        raise SystemExit(f"Không thấy database {db}. Chạy bot trước (python -m bot run) hoặc chỉ định --db.")
    if host not in ("127.0.0.1", "localhost") and not token and not allow_open:
        raise SystemExit("Mở dashboard ra ngoài máy cần đặt DASHBOARD_TOKEN trong .env")

    class Handler(BaseHTTPRequestHandler):
        def _authorized(self, q: dict) -> bool:
            if not token:
                return True
            got = (q.get("token") or [""])[0]
            cookie = self.headers.get("Cookie", "")
            for part in cookie.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "dash_token":
                    got = got or v
            return hmac.compare_digest(got, token)

        def do_GET(self):  # noqa: N802
            url = urlsplit(self.path)
            q = parse_qs(url.query)
            if not self._authorized(q):
                self._send(403, "text/plain; charset=utf-8", "Cần token: mở /?token=...".encode())
                return
            store = Store(db, readonly=True)
            try:
                data = collect(store)
            finally:
                store.conn.close()
            if url.path == "/api/summary":
                body = json.dumps(data, ensure_ascii=False, default=str).encode()
                self._send(200, "application/json; charset=utf-8", body)
            elif url.path == "/":
                self._send(200, "text/html; charset=utf-8", render(data, tz_name).encode(),
                           cookie=bool(token and q.get("token")))
            else:
                self._send(404, "text/plain", b"not found")

        def _send(self, code, ctype, body, cookie=False):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            if cookie:
                self.send_header("Set-Cookie", f"dash_token={token}; HttpOnly; SameSite=Strict; Path=/")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"Dashboard: http://{host}:{port}/" + ("?token=..." if token else ""))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
