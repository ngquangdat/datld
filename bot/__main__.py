"""Dòng lệnh: ``python -m bot <lệnh>``.

    python -m bot download                  # tải nến, funding, metrics theo config
    python -m bot indicators --symbol BTCUSDT --tail 5
"""

from __future__ import annotations

import argparse
import logging
import sys

import pandas as pd

from .config import load_config
from .data import BinancePublic, CandleStore, check_gaps
from .data.merge import attach_funding, attach_metrics
from .indicators import compute
from .strategy import FourGateStrategy, Side

log = logging.getLogger("bot")


def cmd_download(cfg: dict, args: argparse.Namespace) -> int:
    api = BinancePublic()
    store = CandleStore(cfg["data"]["dir"])
    symbols = args.symbols or cfg["symbols"]
    tf = args.timeframe or cfg["timeframe"]
    start = args.start or cfg["data"]["start"]
    for sym in symbols:
        df = store.update_klines(api, sym, tf, start)
        gaps = check_gaps(df, tf)
        log.info("%s %s: %s nến (%s → %s), %s khoảng trống", sym, tf, len(df),
                 df.index.min() if len(df) else "-", df.index.max() if len(df) else "-", len(gaps))
        if cfg["data"].get("funding"):
            f = store.update_funding(api, sym, start)
            log.info("%s funding: %s bản ghi", sym, len(f))
        if cfg["data"].get("metrics") and not args.skip_metrics:
            m = store.update_metrics(api, sym, start)
            log.info("%s metrics (OI, Long/Short): %s dòng", sym, len(m))
    return 0


def cmd_indicators(cfg: dict, args: argparse.Namespace) -> int:
    store = CandleStore(cfg["data"]["dir"])
    tf = args.timeframe or cfg["timeframe"]
    df = store.load(args.symbol, f"klines_{tf}")
    if df.empty:
        log.error("Chưa có dữ liệu %s %s, hãy chạy: python -m bot download", args.symbol, tf)
        return 1
    out = compute(df, cfg["features"], include_off=args.all)
    with pd.option_context("display.max_columns", None, "display.width", 200):
        print(out.tail(args.tail).T)
    if args.save:
        out.to_csv(args.save)
        log.info("Đã lưu %s", args.save)
    return 0


def load_market(cfg: dict, symbol: str, tf: str) -> pd.DataFrame:
    store = CandleStore(cfg["data"]["dir"])
    df = store.load(symbol, f"klines_{tf}")
    if df.empty:
        return df
    df = attach_funding(df, store.load(symbol, "funding"))
    return attach_metrics(df, store.load(symbol, "metrics"))


def cmd_signals(cfg: dict, args: argparse.Namespace) -> int:
    tf = args.timeframe or cfg["timeframe"]
    df = load_market(cfg, args.symbol, tf)
    if df.empty:
        log.error("Chưa có dữ liệu %s %s, hãy chạy: python -m bot download", args.symbol, tf)
        return 1
    if args.trigger:
        cfg["strategy"]["trigger"] = args.trigger
    strat = FourGateStrategy(cfg)
    full = strat.populate(df)
    sig = strat.signals(full, start=max(0, len(full) - args.last))
    if sig.empty:
        print("Không có kích hoạt nào trong khoảng này.")
        return 0
    entered = sig[sig["side"] != ""]
    print(f"{len(sig)} lần kích hoạt, {len(entered)} lần đủ điều kiện vào lệnh ({args.last} nến gần nhất)")
    blockers = (
        sig.loc[sig["side"] == "", "blocked_by"].str.split("; ").explode().str.split(" ").str[0].value_counts()
    )
    if len(blockers):
        print("\nĐiều kiện chặn nhiều nhất:")
        print(blockers.head(10).to_string())
    with pd.option_context("display.max_colwidth", 120, "display.width", 200):
        print("\nGần nhất:")
        print(sig.tail(args.tail).to_string())
    if args.explain:
        last = len(full) - 1
        print(f"\nNến cuối {full.index[last]}: {strat.evaluate(full, last).summary()}")
        for side in (Side.LONG, Side.SHORT):
            d = strat.evaluate(full, last, force_side=side)
            print(f"\n  Nếu {side.value.upper()}: điểm {d.score}/{d.min_score}, chặn bởi: {', '.join(d.blocked_by) or 'không'}")
            for c in d.checks:
                mark = {True: "đạt", False: "KHÔNG", None: "bỏ qua"}[c.passed]
                print(f"    [{c.role:5}] {c.rule:15} {mark:6} {c.detail}")
    return 0


def _market_for(cfg: dict, symbols: list[str], tf: str) -> dict:
    store = CandleStore(cfg["data"]["dir"])
    data = {}
    for sym in symbols:
        df = load_market(cfg, sym, tf)
        if df.empty:
            log.error("Chưa có dữ liệu %s %s, hãy chạy: python -m bot download", sym, tf)
            continue
        data[sym] = (df, store.load(sym, "funding"))
    return data


def cmd_backtest(cfg: dict, args: argparse.Namespace) -> int:
    from .backtest import Backtester, summarize, write_report

    tf = args.timeframe or cfg["timeframe"]
    data = _market_for(cfg, args.symbols or cfg["symbols"], tf)
    if not data:
        return 1
    results = []
    for sym, (df, funding) in data.items():
        if args.since:
            df = df[df.index >= pd.Timestamp(args.since, tz="UTC")]
        res = Backtester(cfg, sym).run(df, funding)
        results.append(res)
        s = summarize(res)
        print(f"{sym}: {s['trades']} lệnh, thắng {s['win_rate'] * 100 if s['trades'] else 0:.1f}%, "
              f"PF {s['profit_factor']:.2f} (OOS {s.get('pf_oos', float('nan')):.2f}), "
              f"lợi nhuận {s['return'] * 100:.1f}%, drawdown {s['max_drawdown'] * 100:.1f}%")
        if args.trades_csv:
            res.trades.to_csv(f"{args.trades_csv.rstrip('/')}/{sym}_trades.csv", index=False)
    out = write_report(results, args.out, title=f"Backtest {', '.join(data)} {tf}")
    print(f"Báo cáo: {out}")
    return 0


def cmd_compare(cfg: dict, args: argparse.Namespace) -> int:
    from .backtest import compare

    tf = args.timeframe or cfg["timeframe"]
    data = _market_for(cfg, args.symbols or cfg["symbols"], tf)
    if not data:
        return 1
    table = compare(cfg, data)
    with pd.option_context("display.width", 220, "display.max_rows", 200, "display.float_format", "{:.3f}".format):
        print(table.to_string())
    table.to_csv(args.out)
    print(f"Đã lưu {args.out}")
    return 0


def cmd_trapstudy(cfg: dict, args: argparse.Namespace) -> int:
    from .backtest import trap_study

    tf = args.timeframe or cfg["timeframe"]
    data = _market_for(cfg, args.symbols or cfg["symbols"], tf)
    if not data:
        return 1
    frames = []
    for sym, (df, _) in data.items():
        out = trap_study(cfg, df)
        print(f"\n===== {sym} =====")
        for name, table in out.items():
            if name == "events":
                continue
            print(f"\n-- {name}")
            with pd.option_context("display.float_format", "{:.3f}".format, "display.width", 200):
                print(table.to_string())
        ev = out["events"].assign(symbol=sym)
        frames.append(ev)
    if frames and args.out:
        pd.concat(frames).to_csv(args.out, index=False)
        print(f"\nĐã lưu từng sự kiện vào {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bot", description="Bot giao dịch Binance Futures")
    parser.add_argument("--config", help="file YAML ghi đè config/default.yaml")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("download", help="tải/cập nhật dữ liệu lịch sử")
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--timeframe")
    p.add_argument("--start", help="ví dụ 2023-01-01")
    p.add_argument("--skip-metrics", action="store_true", help="bỏ qua file metrics (tải lâu)")

    p = sub.add_parser("indicators", help="tính chỉ báo trên dữ liệu đã tải")
    p.add_argument("--symbol", required=True)
    p.add_argument("--timeframe")
    p.add_argument("--tail", type=int, default=3)
    p.add_argument("--all", action="store_true", help="tính cả chỉ báo đang để role: off")
    p.add_argument("--save", help="lưu kết quả ra CSV")

    p = sub.add_parser("signals", help="xem tín hiệu chiến lược và lý do bị chặn")
    p.add_argument("--symbol", required=True)
    p.add_argument("--timeframe")
    p.add_argument("--last", type=int, default=2000, help="số nến gần nhất để quét")
    p.add_argument("--tail", type=int, default=15)
    p.add_argument("--trigger", choices=["macd", "breakout"])
    p.add_argument("--explain", action="store_true", help="giải thích từng quy luật ở nến cuối")

    p = sub.add_parser("backtest", help="chạy backtest và xuất báo cáo HTML")
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--timeframe")
    p.add_argument("--since", help="chỉ dùng dữ liệu từ ngày này")
    p.add_argument("--out", default="reports/backtest.html")
    p.add_argument("--trades-csv", help="thư mục lưu danh sách lệnh CSV")

    p = sub.add_parser("compare", help="so sánh bật/tắt từng quy luật và cách kích hoạt")
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--timeframe")
    p.add_argument("--out", default="reports/compare.csv")

    p = sub.add_parser("trapstudy", help="đo tỷ lệ trap sau nến bùng nổ")
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--timeframe")
    p.add_argument("--out", default="reports/trap_events.csv")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    cfg = load_config(args.config)
    handlers = {"download": cmd_download, "indicators": cmd_indicators, "signals": cmd_signals,
                "backtest": cmd_backtest, "compare": cmd_compare, "trapstudy": cmd_trapstudy}
    return handlers[args.command](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
