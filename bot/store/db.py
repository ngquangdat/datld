"""SQLite: lệnh, giao dịch, nhật ký quyết định, thống kê ngày, trạng thái rủi ro.

Sàn là nguồn sự thật về vị thế; database giữ lịch sử, lý do quyết định và các
giá trị bot cần nhớ qua lần khởi động lại (SL hiện tại, nến bùng nổ gốc...).
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  symbol TEXT NOT NULL, side TEXT NOT NULL, trigger TEXT, score INTEGER,
  entry_time INTEGER NOT NULL, entry_price REAL, qty REAL, sl REAL, tp REAL, risk_usd REAL,
  breakout_ms INTEGER, parts INTEGER DEFAULT 1,
  exit_time INTEGER, exit_price REAL, exit_reason TEXT, pnl REAL, fee REAL, status TEXT DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS orders (
  client_id TEXT PRIMARY KEY, exchange_id TEXT, trade_id INTEGER, kind TEXT, side TEXT,
  price REAL, qty REAL, status TEXT, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, candle_time INTEGER, symbol TEXT, trigger TEXT, side TEXT,
  score INTEGER, blocked_by TEXT, checks TEXT, action TEXT
);
CREATE TABLE IF NOT EXISTS daily_stats (
  date TEXT PRIMARY KEY, start_equity REAL, end_equity REAL, trades INTEGER DEFAULT 0, wins INTEGER DEFAULT 0,
  pnl REAL DEFAULT 0, halted INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS equity_snapshots (time INTEGER PRIMARY KEY, equity REAL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


class Store:
    def __init__(self, path: str | Path = "data/bot.db", readonly: bool = False):
        self.path = Path(path)
        if readonly:
            # dashboard: chỉ đọc, không tạo bảng, không khoá ghi của bot
            self.conn = sqlite3.connect(f"file:{self.path.resolve()}?mode=ro", uri=True, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            return
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        cur = self.conn.execute(sql, args)
        self.conn.commit()
        return cur

    # ------------------------------------------------------------ giao dịch
    def open_trade(self, **f: Any) -> int:
        cols = ", ".join(f)
        marks = ", ".join("?" for _ in f)
        return self._exec(f"INSERT INTO trades ({cols}) VALUES ({marks})", tuple(f.values())).lastrowid

    def update_trade(self, trade_id: int, **f: Any) -> None:
        sets = ", ".join(f"{k} = ?" for k in f)
        self._exec(f"UPDATE trades SET {sets} WHERE id = ?", (*f.values(), trade_id))

    def close_trade(self, trade_id: int, exit_price: float, reason: str, pnl: float, fee: float) -> None:
        self.update_trade(trade_id, exit_time=now_ms(), exit_price=exit_price, exit_reason=reason,
                          pnl=pnl, fee=fee, status="closed")

    def open_trades(self) -> dict[str, dict]:
        rows = self.conn.execute("SELECT * FROM trades WHERE status = 'open'").fetchall()
        return {r["symbol"]: dict(r) for r in rows}

    def trade(self, trade_id: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
        return dict(r) if r else None

    def trades(self, since_ms: int = 0) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM trades WHERE entry_time >= ? ORDER BY id", (since_ms,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ lệnh
    def save_order(self, client_id: str, exchange_id: str, trade_id: int, kind: str, side: str,
                   price: float, qty: float, status: str) -> None:
        self._exec("INSERT OR REPLACE INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (client_id, exchange_id, trade_id, kind, side, price, qty, status, now_ms()))

    # ------------------------------------------------------------ quyết định
    def log_decision(self, candle_ms: int, symbol: str, decision, action: str) -> None:
        checks = json.dumps([{"rule": c.rule, "role": c.role, "passed": None if c.passed is None else bool(c.passed), "detail": c.detail}
                             for c in decision.checks], ensure_ascii=False)
        self._exec(
            "INSERT INTO decisions (candle_time, symbol, trigger, side, score, blocked_by, checks, action) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (candle_ms, symbol, decision.trigger, decision.side.value if decision.side else "",
             decision.score, "; ".join(decision.blocked_by), checks, action),
        )

    # ------------------------------------------------------------ ngày, kv
    def upsert_day(self, date: str, **f: Any) -> None:
        self._exec("INSERT OR IGNORE INTO daily_stats (date) VALUES (?)", (date,))
        if f:
            sets = ", ".join(f"{k} = ?" for k in f)
            self._exec(f"UPDATE daily_stats SET {sets} WHERE date = ?", (*f.values(), date))

    def day(self, date: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM daily_stats WHERE date = ?", (date,)).fetchone()
        return dict(r) if r else None

    def snapshot_equity(self, time_ms: int, equity: float) -> None:
        self._exec("INSERT OR REPLACE INTO equity_snapshots VALUES (?, ?)", (time_ms, equity))

    def equity_history(self) -> list[tuple[int, float]]:
        try:
            rows = self.conn.execute("SELECT time, equity FROM equity_snapshots ORDER BY time").fetchall()
        except sqlite3.OperationalError:  # database cũ chưa có bảng này
            return []
        return [(r[0], r[1]) for r in rows]

    def get(self, key: str, default: Any = None) -> Any:
        r = self.conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def set(self, key: str, value: Any) -> None:
        self._exec("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps(value, ensure_ascii=False)))

    def close(self) -> None:
        with closing(self.conn):
            pass
