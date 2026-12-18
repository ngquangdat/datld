"""Vòng chạy của bot (mốc 5): mỗi phút đồng bộ với sàn, mỗi khi nến đóng thì ra quyết định.

Thứ tự trong một vòng (``step``):
1. Nhận lệnh Telegram (/status /pause /resume /closeall).
2. Lấy nến mới đã đóng cho từng cặp (paper: cho SL/TP chạy trên nến đó).
3. Đồng bộ với sàn: ghi nhận lệnh SL/TP đã khớp, đặt lại SL bị thiếu.
4. Với nến mới: có vị thế thì xét thoát / dời SL / vào phần hai; không có thì xét vào lệnh.
5. Đổi ngày UTC thì gửi báo cáo ngày; mỗi 6 giờ gửi nhịp tim.

Trạng thái rủi ro (lỗ trong ngày, chuỗi thua, tạm dừng) lưu trong SQLite nên khởi động lại không mất.
"""

from __future__ import annotations

import logging
import math
import signal
import time
from datetime import date
from typing import Callable

import pandas as pd

from .data.binance_public import INTERVAL_MS
from .data.merge import attach_funding, attach_metrics
from .executor import Event, Executor
from .notifier import Notifier
from .risk import Reject, RiskState, check_new_trade, size_order
from .strategy import Action, FourGateStrategy, Position, Side

log = logging.getLogger(__name__)

HEARTBEAT_MS = 6 * 3600 * 1000


def _now_ms() -> int:
    return int(time.time() * 1000)


class Engine:
    def __init__(self, cfg: dict, exchange, store, notifier: Notifier | None = None, public=None,
                 clock: Callable[[], int] = _now_ms):
        self.cfg = cfg
        self.ex = exchange
        self.store = store
        self.notifier = notifier or Notifier()
        self.public = public                     # BinancePublic (mainnet) cho funding/OI; None = bỏ qua
        self.clock = clock
        self.symbols: list[str] = list(cfg["symbols"])
        self.tf: str = cfg["timeframe"]
        self.iv = INTERVAL_MS[self.tf]
        eng = cfg.get("engine") or {}
        self.history = int(eng.get("history", 1000))
        self.warmup = int(eng.get("min_candles", cfg.get("backtest", {}).get("warmup", 300)))
        self.risk_cfg = cfg["risk"]
        self.signal_only = bool(cfg.get("signal_only", False))
        self.strategy = FourGateStrategy(cfg)
        self.executor = Executor(exchange, store, notify=self._on_event,
                                 sl_retries=int(cfg.get("exchange", {}).get("sl_retries", 3)))
        self.state = self._load_state()
        self.stopped = False
        self._extra_cache: dict[str, tuple[int, pd.DataFrame, pd.DataFrame]] = {}

    # ------------------------------------------------------------ trạng thái
    def _load_state(self) -> RiskState:
        d = self.store.get("risk_state") or {}
        st = RiskState()
        if d.get("day"):
            st.day = date.fromisoformat(d["day"])
        st.day_start_equity = float(d.get("day_start_equity", 0.0))
        st.realized_today = float(d.get("realized_today", 0.0))
        st.consecutive_losses = int(d.get("consecutive_losses", 0))
        st.paused = bool(d.get("paused", False))
        return st

    def _save_state(self) -> None:
        s = self.state
        self.store.set("risk_state", {"day": s.day.isoformat() if s.day else None,
                                      "day_start_equity": s.day_start_equity, "realized_today": s.realized_today,
                                      "consecutive_losses": s.consecutive_losses, "paused": s.paused})
        if hasattr(self.ex, "dump"):
            self.store.set("paper_exchange", self.ex.dump())

    def _on_event(self, e: Event) -> None:
        prefix = {"critical": "🚨 ", "warning": "⚠️ "}.get(e.level, "")
        self.notifier.send(prefix + e.text)

    # ------------------------------------------------------------ dữ liệu
    def _extras(self, symbol: str, start: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Funding và OI gần đây từ mainnet, cache 1 giờ."""
        now = self.clock()
        hit = self._extra_cache.get(symbol)
        if hit and now - hit[0] < 3600_000:
            return hit[1], hit[2]
        funding, oi = pd.DataFrame(), pd.DataFrame()
        if self.public is not None:
            try:
                funding = self.public.funding_rates(symbol, int(start.timestamp() * 1000))
            except Exception as exc:  # noqa: BLE001 - thiếu funding thì quy luật funding tự bỏ qua
                log.warning("Không lấy được funding %s: %s", symbol, exc)
            if (self.cfg.get("rules", {}).get("oi") or {}).get("role", "off") != "off":
                try:
                    oi = self.public.open_interest_recent(symbol, self.tf if self.tf != "1m" else "5m")
                except Exception as exc:  # noqa: BLE001
                    log.warning("Không lấy được OI %s: %s", symbol, exc)
        self._extra_cache[symbol] = (now, funding, oi)
        return funding, oi

    def _market(self, symbol: str) -> pd.DataFrame | None:
        df = self.ex.klines(symbol, self.tf, self.history)
        if df is None or len(df) < self.warmup:
            log.warning("%s: mới có %s nến, cần ít nhất %s", symbol, 0 if df is None else len(df), self.warmup)
            return None
        funding, oi = self._extras(symbol, df.index[0])
        df = attach_funding(df, funding)
        return attach_metrics(df, oi)

    def _last_key(self, symbol: str) -> str:
        return f"last_candle:{symbol}:{self.tf}"

    def _due(self, symbol: str, now: int) -> bool:
        last = self.store.get(self._last_key(symbol))
        return last is None or now >= int(last) + 2 * self.iv

    # ------------------------------------------------------------ một vòng
    def step(self) -> None:
        now = self.clock()
        for cmd in self.notifier.poll_commands():
            self.handle_command(cmd)

        fresh: dict[str, pd.DataFrame] = {}
        for sym in self.symbols:
            if not self._due(sym, now):
                continue
            df = self._market(sym)
            if df is None:
                continue
            last_ms = int(df.index[-1].timestamp() * 1000)
            prev = self.store.get(self._last_key(sym))
            if prev is not None and last_ms <= int(prev):
                continue  # sàn chưa trả nến mới, thử lại vòng sau
            if prev is None and "close_time" in df and now - df["close_time"].iat[-1].timestamp() * 1000 > 300_000:
                # lần chạy đầu và nến cuối đã đóng quá 5 phút: không vào lệnh theo tín hiệu cũ
                self.store.set(self._last_key(sym), last_ms)
                if hasattr(self.ex, "set_mark"):
                    self.ex.set_mark(sym, float(df["close"].iat[-1]))
                continue
            fresh[sym] = df
            if hasattr(self.ex, "on_candle"):
                if prev is None:
                    self.ex.set_mark(sym, float(df["close"].iat[-1]))
                else:
                    for _, row in df[df.index > pd.Timestamp(int(prev), unit="ms", tz="UTC")].iterrows():
                        self.ex.on_candle(sym, float(row["high"]), float(row["low"]), float(row["close"]))

        equity = self.ex.equity()
        self._roll_day(now, equity)
        out = self.executor.reconcile(self.symbols)
        for tr in out["closed"]:
            self._record_close(tr)
        for sym in out["foreign"]:
            if not self.store.get(f"foreign_warned:{sym}"):
                self.notifier.send(f"⚠️ {sym}: có vị thế không do bot mở. Bot không đụng vào và không mở thêm lệnh cặp này.")
                self.store.set(f"foreign_warned:{sym}", True)
        for sym in self.symbols:
            if sym not in out["foreign"]:
                self.store.set(f"foreign_warned:{sym}", False)

        for sym, df in fresh.items():
            try:
                self._on_new_candle(sym, df, set(out["foreign"]))
            finally:
                self.store.set(self._last_key(sym), int(df.index[-1].timestamp() * 1000))

        self._heartbeat(now)
        self._snapshot(now, equity, bool(fresh))
        self._save_state()

    def _snapshot(self, now: int, equity: float, new_candle: bool) -> None:
        """Ảnh chụp trạng thái cho màn hình tổng hợp (python -m bot dashboard)."""
        trades = self.store.open_trades()
        pos = []
        for sym, p in self.ex.positions().items():
            tr = trades.get(sym)
            pos.append({"symbol": sym, "side": p.side, "qty": abs(p.qty), "entry": p.entry_price,
                        "mark": p.mark_price, "unrealized": p.unrealized, "bot": tr is not None,
                        "sl": tr["sl"] if tr else None, "tp": tr["tp"] if tr else None,
                        "risk": tr["risk_usd"] if tr else None, "trigger": tr["trigger"] if tr else ""})
        self.store.set("snapshot", {
            "time": now, "equity": equity, "mode": self.cfg.get("mode"), "exchange": getattr(self.ex, "name", "?"),
            "symbols": self.symbols, "timeframe": self.tf, "paused": self.state.paused,
            "signal_only": self.signal_only, "realized_today": self.state.realized_today,
            "day_start_equity": self.state.day_start_equity, "consecutive_losses": self.state.consecutive_losses,
            "positions": pos,
        })
        if new_candle or not self.store.equity_history():
            self.store.snapshot_equity(now, equity)

    # ------------------------------------------------------------ quyết định
    def _on_new_candle(self, symbol: str, df: pd.DataFrame, foreign: set[str]) -> None:
        data = self.strategy.populate(df)
        t = len(data) - 1
        candle_ms = int(data.index[t].timestamp() * 1000)
        trade = self.store.open_trades().get(symbol)
        if trade is not None:
            self._manage(symbol, data, t, trade)
            return
        d = self.strategy.evaluate(data, t)
        if not d.trigger:
            return
        action = "skip"
        if d.enter:
            self.state.open_symbols = set(self.store.open_trades()) | foreign
            was_paused = self.state.paused
            why = check_new_trade(self.state, symbol, self.risk_cfg)
            if why:
                action = f"risk: {why}"
                if self.state.paused and not was_paused:
                    self.notifier.send(f"⏸ Tạm dừng mở lệnh mới: {why}. Gửi /resume để chạy lại.")
            elif self.signal_only:
                action = "signal_only"
                self.notifier.send(f"📣 Tín hiệu {d.summary()} {symbol} @ {data['close'].iat[t]:g} (chế độ chỉ báo tín hiệu)")
            else:
                action = self._enter(symbol, data, t, d)
        self.store.log_decision(candle_ms, symbol, d, action)

    def _enter(self, symbol: str, data: pd.DataFrame, t: int, d) -> str:
        atr = float(data["atr"].iat[t])
        if math.isnan(atr):
            return "skip: chưa có ATR"
        rules = self.ex.symbol_rules(symbol)
        plan = size_order(d.side, float(data["close"].iat[t]), atr, self.ex.equity(), self.risk_cfg, rules,
                          d.size_fraction)
        if isinstance(plan, Reject):
            return f"reject: {plan.reason}"
        bo_ms = int(data.index[t].timestamp() * 1000) if d.trigger == "breakout_early" else None
        tid = self.executor.open_position(symbol, plan, trigger=d.trigger, score=d.score, breakout_ms=bo_ms)
        return f"open #{tid}" if tid else "open_failed"

    def _manage(self, symbol: str, data: pd.DataFrame, t: int, trade: dict) -> None:
        bpos = None
        if trade.get("breakout_ms"):
            ts = pd.Timestamp(int(trade["breakout_ms"]), unit="ms", tz="UTC")
            if ts in data.index:
                bpos = int(data.index.get_loc(ts))
        side = Side(trade["side"])
        pos = Position(side, float(trade["entry_price"]), entry_pos=0, sl=float(trade["sl"]), breakout_pos=bpos)
        for act, why in self.strategy.exit_actions(data, t, pos):
            if act is Action.EXIT:
                if self.executor.close_position(symbol, why):
                    self._record_close(self.store.trade(trade["id"]))
                return
            if act is Action.MOVE_SL_BREAKEVEN:
                self.executor.move_sl(symbol, trade, float(trade["entry_price"]))
                trade = self.store.trade(trade["id"])
        trap = self.cfg.get("trap_check") or {}
        if trade.get("parts", 1) == 1 and trap.get("entry_mode") == "split" and bpos is not None:
            n = int(trap.get("hold_candles", 3))
            d = self.strategy.evaluate(data, t)
            if d.enter and d.trigger == "breakout_confirmed" and d.side is side and bpos == t - n:
                px = float(data["close"].iat[t])
                dist = abs(px - float(trade["sl"]))
                if dist > 0 and side.sign * (float(trade["sl"]) - px) < 0:
                    rules = self.ex.symbol_rules(symbol)
                    budget = min(float(self.risk_cfg["risk_per_trade"]), 0.02) * d.size_fraction * self.ex.equity()
                    qty = math.floor(budget / dist / rules.step_size + 1e-9) * rules.step_size
                    if qty >= rules.min_qty:
                        self.executor.add_to_position(symbol, round(qty, 10), trade)

    # ------------------------------------------------------------ sổ sách
    def _record_close(self, trade: dict | None) -> None:
        if not trade or trade.get("pnl") is None:
            return
        pnl = float(trade["pnl"])
        self.state.record_close(pnl)
        day = self.state.day.isoformat() if self.state.day else pd.Timestamp.utcnow().date().isoformat()
        row = self.store.day(day) or {}
        self.store.upsert_day(day, trades=(row.get("trades") or 0) + 1, wins=(row.get("wins") or 0) + (pnl > 0),
                              pnl=(row.get("pnl") or 0.0) + pnl)
        limit = int(self.risk_cfg.get("max_consecutive_losses", 5))
        if self.state.consecutive_losses >= limit and not self.state.paused:
            self.state.paused = True
            self.notifier.send(f"⏸ Thua {self.state.consecutive_losses} lệnh liên tiếp, tạm dừng mở lệnh mới. "
                               "Gửi /resume để chạy lại.")
        self._save_state()

    def _roll_day(self, now: int, equity: float) -> None:
        ts = pd.Timestamp(now, unit="ms", tz="UTC")
        prev = self.state.day
        self.state.roll_day(ts, equity)
        if prev != self.state.day:
            if prev is not None:
                self.store.upsert_day(prev.isoformat(), end_equity=equity)
                self.notifier.send(self.daily_report(prev.isoformat()))
            self.store.upsert_day(self.state.day.isoformat(), start_equity=equity)

    def daily_report(self, day: str) -> str:
        r = self.store.day(day) or {}
        start, end = r.get("start_equity") or 0.0, r.get("end_equity") or self.ex.equity()
        trades, wins, pnl = r.get("trades") or 0, r.get("wins") or 0, r.get("pnl") or 0.0
        chg = (end / start - 1) * 100 if start else 0.0
        return (f"📊 Báo cáo ngày {day} (UTC)\nLệnh đóng: {trades} · thắng {wins}\n"
                f"Lãi/lỗ đã chốt: {pnl:+.2f} USDT\nVốn: {start:,.2f} → {end:,.2f} ({chg:+.2f}%)")

    def status_text(self) -> str:
        eq = self.ex.equity()
        pos = self.ex.positions()
        lines = [f"Chế độ: {self.cfg.get('mode')} · sàn {getattr(self.ex, 'name', '?')}",
                 f"Vốn: {eq:,.2f} USDT · lãi/lỗ hôm nay {self.state.realized_today:+.2f}",
                 f"Chuỗi thua: {self.state.consecutive_losses} · {'TẠM DỪNG' if self.state.paused else 'đang chạy'}"]
        trades = self.store.open_trades()
        for sym, p in pos.items():
            tr = trades.get(sym)
            tag = f"SL {tr['sl']:g} TP {tr['tp']:g}" if tr else "không do bot mở"
            lines.append(f"• {sym} {p.side} {abs(p.qty):g} @ {p.entry_price:g}, lãi tạm {p.unrealized:+.2f} ({tag})")
        if not pos:
            lines.append("Không có vị thế mở")
        return "\n".join(lines)

    def _heartbeat(self, now: int) -> None:
        last = self.store.get("last_heartbeat")
        if last is None or now - int(last) >= HEARTBEAT_MS:
            self.store.set("last_heartbeat", now)
            if last is not None:
                self.notifier.send("💓 Bot vẫn chạy\n" + self.status_text())

    # ------------------------------------------------------------ điều khiển
    def handle_command(self, cmd: str) -> None:
        if cmd == "/status":
            self.notifier.send(self.status_text())
        elif cmd == "/pause":
            self.state.paused = True
            self.notifier.send("⏸ Đã tạm dừng mở lệnh mới. Vị thế đang mở vẫn được quản lý (SL/TP, thoát lệnh).")
        elif cmd == "/resume":
            self.state.resume()
            self.notifier.send("▶️ Đã chạy lại, chuỗi thua đặt về 0.")
        elif cmd == "/closeall":
            self.state.paused = True
            trades = self.store.open_trades()
            for sym, tr in trades.items():
                if self.executor.close_position(sym, "lệnh /closeall"):
                    self._record_close(self.store.trade(tr["id"]))
            self.notifier.send(f"⏹ Đã đóng {len(trades)} vị thế của bot và tạm dừng. Gửi /resume để chạy lại.")
        elif cmd == "/help":
            self.notifier.send("/status xem trạng thái\n/pause tạm dừng mở lệnh mới\n/resume chạy lại\n"
                               "/closeall đóng mọi vị thế của bot và tạm dừng")
        self._save_state()

    # ------------------------------------------------------------ vòng lặp
    def start(self) -> None:
        if hasattr(self.ex, "dump"):
            saved = self.store.get("paper_exchange")
            if saved:
                self.ex.load(saved)
        else:
            self.executor.preflight(self.symbols, int(min(self.risk_cfg.get("max_leverage", 5), 10)))
        self.notifier.send(f"🚀 Bot khởi động · {self.cfg.get('mode')} · {getattr(self.ex, 'name', '?')}\n"
                           f"Cặp: {', '.join(self.symbols)} · khung {self.tf} · vốn {self.ex.equity():,.2f} USDT"
                           + (" · CHỈ BÁO TÍN HIỆU" if self.signal_only else ""))

    def run(self, poll_seconds: float = 60.0) -> None:
        self.start()

        def _stop(*_):
            self.stopped = True
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        errors = 0
        while not self.stopped:
            try:
                self.step()
                errors = 0
            except Exception as exc:  # noqa: BLE001 - bot không được chết vì một lỗi tạm thời
                errors += 1
                log.exception("Lỗi trong vòng chạy")
                if errors in (1, 5) or errors % 30 == 0:
                    self.notifier.send(f"⚠️ Lỗi vòng chạy (lần {errors}): {exc}")
            slept = 0.0
            while slept < poll_seconds and not self.stopped:
                time.sleep(1.0)
                slept += 1.0
        self._save_state()
        self.notifier.send("🛑 Bot dừng. Vị thế đang mở vẫn có SL/TP trên sàn.")
