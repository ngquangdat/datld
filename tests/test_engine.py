import pandas as pd
import pytest

from bot.config import load_config
from bot.engine import Engine
from bot.exchange import PaperExchange
from bot.notifier import Notifier, TelegramNotifier
from bot.risk import SymbolRules
from bot.store import Store
from bot.strategy import Decision, Side

from conftest import make_candles

H = 3600_000


class Market:
    """Nguồn nến giả: tới thời điểm ``now`` chỉ thấy các nến đã đóng."""

    def __init__(self, n=700):
        df = make_candles(n)
        df["close_time"] = df.index + pd.Timedelta(hours=1) - pd.Timedelta(milliseconds=1)
        self.df = df
        self.now = int(df.index[400].timestamp() * 1000) + 5_000  # vừa đóng nến 399

    def klines(self, symbol, interval, limit):
        cut = self.df[self.df["close_time"] < pd.Timestamp(self.now, unit="ms", tz="UTC")]
        return cut.tail(limit)

    def advance(self, hours=1):
        self.now += hours * H

    def last(self):
        return self.klines("BTCUSDT", "1h", 1).iloc[-1]


class Recorder(Notifier):
    def __init__(self):
        self.sent, self.cmds = [], []

    def send(self, text):
        self.sent.append(text)

    def poll_commands(self):
        out, self.cmds = self.cmds, []
        return out


@pytest.fixture
def setup():
    cfg = load_config()
    cfg = dict(cfg, symbols=["BTCUSDT"], mode="paper")
    mk = Market()
    ex = PaperExchange(equity=3000, slippage=0.0, rules=SymbolRules(step_size=0.001, tick_size=0.1),
                       candles_source=mk.klines)
    store = Store(":memory:")
    note = Recorder()
    eng = Engine(cfg, ex, store, note, clock=lambda: mk.now)
    eng.start()
    return eng, ex, store, note, mk


def force_entry(eng, side=Side.LONG):
    def evaluate(data, t, force_side=None):
        return Decision(time=data.index[t], side=side, trigger="test", score=3, min_score=2)
    eng.strategy.evaluate = evaluate


def no_exit(eng):
    eng.strategy.exit_actions = lambda data, t, pos: []


def test_processes_each_candle_once(setup):
    eng, ex, store, note, mk = setup
    calls = []
    orig = eng._on_new_candle
    eng._on_new_candle = lambda *a: (calls.append(1), orig(*a))
    eng.step()
    eng.step()             # cùng thời điểm: không có nến mới
    mk.advance()
    eng.step()
    assert len(calls) == 2
    snap = store.get("snapshot")
    assert snap["equity"] == 3000 and snap["positions"] == []
    assert len(store.equity_history()) == 2


def test_entry_then_sl_hit_records_loss(setup):
    eng, ex, store, note, mk = setup
    force_entry(eng)
    no_exit(eng)
    eng.step()
    tr = store.open_trades()["BTCUSDT"]
    assert any(o.type == "STOP_MARKET" for o in ex.open_stops("BTCUSDT"))
    # nến sau đâm thủng SL
    i = mk.df.index.get_loc(pd.Timestamp(mk.last().name))
    mk.df.iloc[i + 1, mk.df.columns.get_loc("low")] = tr["sl"] - 500
    eng.strategy.evaluate = lambda data, t, force_side=None: Decision(time=data.index[t], side=None)
    mk.advance()
    eng.step()
    assert store.open_trades() == {}
    closed = store.trades()[0]
    assert closed["status"] == "closed" and closed["pnl"] < 0
    assert eng.state.consecutive_losses == 1 and eng.state.realized_today < 0
    assert any("ĐÓNG LONG" in s for s in note.sent)


def test_daily_loss_limit_blocks_entry(setup):
    eng, ex, store, note, mk = setup
    force_entry(eng)
    eng.step()                       # ngày bắt đầu, vốn đầu ngày được ghi
    eng.executor.close_position("BTCUSDT", "test")
    store.conn.execute("DELETE FROM trades")
    eng.state.realized_today = -0.04 * eng.state.day_start_equity
    mk.advance()
    eng.step()
    assert store.open_trades() == {}
    row = store.conn.execute("SELECT action FROM decisions ORDER BY id DESC LIMIT 1").fetchone()
    assert row["action"].startswith("risk: lỗ trong ngày")


def test_pause_resume_and_closeall(setup):
    eng, ex, store, note, mk = setup
    force_entry(eng)
    no_exit(eng)
    note.cmds = ["/pause"]
    eng.step()
    assert store.open_trades() == {}
    note.cmds = ["/resume"]
    mk.advance()
    eng.step()
    assert "BTCUSDT" in store.open_trades()
    note.cmds = ["/closeall"]
    mk.advance()
    eng.step()
    assert store.open_trades() == {} and ex.positions() == {}
    assert eng.state.paused


def test_signal_only_does_not_trade(setup):
    eng, ex, store, note, mk = setup
    eng.signal_only = True
    force_entry(eng)
    eng.step()
    assert ex.positions() == {}
    assert any("Tín hiệu" in s for s in note.sent)


def test_state_survives_restart(setup):
    eng, ex, store, note, mk = setup
    force_entry(eng)
    no_exit(eng)
    eng.step()
    eng.state.consecutive_losses = 2
    eng._save_state()
    ex2 = PaperExchange(equity=1, candles_source=mk.klines, rules=ex.rules)
    eng2 = Engine(eng.cfg, ex2, store, Recorder(), clock=lambda: mk.now)
    eng2.start()
    assert eng2.state.consecutive_losses == 2
    assert "BTCUSDT" in ex2.positions()          # paper khôi phục vị thế
    assert abs(ex2.equity() - ex.equity()) < 1e-6


def test_breakeven_moves_stop(setup):
    eng, ex, store, note, mk = setup
    from bot.strategy import Action
    force_entry(eng)
    eng.strategy.exit_actions = lambda data, t, pos: [(Action.MOVE_SL_BREAKEVEN, "test")]
    eng.step()
    tr = store.open_trades()["BTCUSDT"]
    mk.advance()
    eng.step()
    tr2 = store.open_trades().get("BTCUSDT")
    assert tr2 is not None
    assert tr2["sl"] == pytest.approx(round(tr["entry_price"], 1), abs=0.1)
    assert len([o for o in ex.open_stops("BTCUSDT") if o.type == "STOP_MARKET"]) == 1


def test_first_run_ignores_stale_candle(setup):
    eng, ex, store, note, mk = setup
    force_entry(eng)
    mk.now += 30 * 60_000          # nến cuối đã đóng 30 phút trước
    eng.step()
    assert ex.positions() == {}
    mk.advance()
    eng.step()
    assert "BTCUSDT" in ex.positions()


def test_daily_report_on_day_change(setup):
    eng, ex, store, note, mk = setup
    eng.step()
    mk.advance(24)
    eng.step()
    assert any(s.startswith("📊 Báo cáo ngày") for s in note.sent)


class FakeTG:
    def __init__(self, updates):
        self.updates, self.posts = updates, []

    def get(self, url, params=None, timeout=None):
        class R:
            def json(_):
                return {"ok": True, "result": self.updates}
        return R()

    def post(self, url, json=None, timeout=None):
        self.posts.append(json)

        class R:
            status_code = 200
            text = ""
        return R()


def test_telegram_only_accepts_own_chat():
    s = FakeTG([
        {"update_id": 1, "message": {"chat": {"id": 111}, "text": "/status"}},
        {"update_id": 2, "message": {"chat": {"id": 999}, "text": "/closeall"}},
        {"update_id": 3, "message": {"chat": {"id": 111}, "text": "/pause@mybot"}},
        {"update_id": 4, "message": {"chat": {"id": 111}, "text": "xin chào"}},
    ])
    tg = TelegramNotifier("T", "111", session=s)
    assert tg.poll_commands() == ["/status", "/pause"]
    assert tg.offset == 5
    tg.send("hi")
    assert s.posts[0]["chat_id"] == "111"
