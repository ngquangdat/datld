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


def make_exchange(cfg: dict):
    """Tạo kết nối sàn theo config. Mainnet cần mode: live và CONFIRM_LIVE=yes."""
    from .envfile import load_env, secret
    from .exchange import BinanceFutures

    load_env(cfg.get("env_file", ".env"))
    env = cfg["exchange"]["env"]
    if env == "mainnet" and (cfg.get("mode") != "live" or secret("CONFIRM_LIVE").lower() != "yes"):
        raise SystemExit("Từ chối kết nối mainnet: cần mode: live trong config VÀ CONFIRM_LIVE=yes trong .env")
    return BinanceFutures(secret("BINANCE_API_KEY"), secret("BINANCE_API_SECRET"), env=env)


def cmd_preflight(cfg: dict, args: argparse.Namespace) -> int:
    """Kiểm tra kết nối và cài đặt tài khoản, không đặt lệnh nào (trừ khi --set-leverage)."""
    from .exchange import ExchangeError

    ex = make_exchange(cfg)
    symbols = args.symbols or cfg["symbols"]
    ok = True
    try:
        ex.sync_time()
        print(f"Sàn: {ex.name} ({ex.base}) · lệch giờ {ex.time_offset} ms")
        info = ex.preflight_info()
        print(f"Hedge mode: {'BẬT (cần tắt)' if info['hedge_mode'] else 'tắt'} · "
              f"Multi-Assets: {'BẬT (cần tắt)' if info['multi_assets'] else 'tắt'}")
        ok = not info["hedge_mode"] and not info["multi_assets"]
        print(f"Vốn (margin balance): {ex.equity():,.2f} USDT")
        pos = ex.positions()
        print(f"Vị thế đang mở: {', '.join(f'{s} {p.qty:+g}' for s, p in pos.items()) or 'không có'}")
        for s in symbols:
            r = ex.symbol_rules(s)
            stops = ex.open_stops(s)
            print(f"{s}: step {r.step_size:g} · tick {r.tick_size:g} · tối thiểu {r.min_notional:g} USDT · "
                  f"{len(stops)} lệnh SL/TP đang chờ")
            if args.set_leverage:
                lev = int(min(cfg["risk"].get("max_leverage", 5), 10))
                ex.set_isolated_and_leverage(s, lev)
                print(f"  đã đặt ISOLATED, đòn bẩy {lev}x")
        last = ex.klines(symbols[0], cfg["timeframe"], 3)
        print(f"Nến {cfg['timeframe']} gần nhất của {symbols[0]}: {last.index[-1]} close {last['close'].iloc[-1]:g}")
    except ExchangeError as exc:
        print(f"LỖI: {exc}")
        return 1
    print("Preflight OK" if ok else "Preflight CHƯA ĐẠT: sửa cài đặt tài khoản rồi chạy lại")
    return 0 if ok else 1


def cmd_run(cfg: dict, args: argparse.Namespace) -> int:
    """Chạy bot liên tục: paper (giả lập, giá thật) hoặc live (testnet/mainnet theo exchange.env)."""
    from .engine import Engine
    from .envfile import load_env, secret
    from .exchange import PaperExchange
    from .notifier import Notifier, TelegramNotifier
    from .store import Store

    load_env(cfg.get("env_file", ".env"))
    mode = args.mode or cfg["mode"]
    if mode not in ("paper", "live"):
        print("Đặt mode: paper hoặc live (trong config hoặc --mode) để chạy bot")
        return 2
    cfg = dict(cfg, mode=mode)
    public = BinancePublic()
    if mode == "paper":
        bt = cfg.get("backtest", {})
        ex = PaperExchange(equity=float(bt.get("initial_equity", 3000)), fee=float(bt.get("fee_taker", 0.0005)),
                           slippage=float(bt.get("slippage", 0.0003)),
                           candles_source=lambda s, iv, limit: public.recent_klines(s, iv, limit))
        try:
            ex.rules_map = public.symbol_rules()
        except Exception as exc:  # noqa: BLE001
            log.warning("Không lấy được exchangeInfo, dùng luật mặc định: %s", exc)
        db = default_db(cfg, "paper")
    else:
        ex = make_exchange(cfg)
        ex.sync_time()
        db = default_db(cfg, "live")
    token, chat = secret("TELEGRAM_BOT_TOKEN"), secret("TELEGRAM_CHAT_ID")
    notifier = TelegramNotifier(token, chat) if token and chat else Notifier()
    if not token:
        log.warning("Chưa cấu hình Telegram, thông báo chỉ ghi vào log")
    engine = Engine(cfg, ex, Store(db), notifier, public=public)
    if args.once:
        engine.start()
        engine.step()
        print(engine.status_text())
        return 0
    engine.run(poll_seconds=float(cfg.get("engine", {}).get("poll_seconds", 60)))
    return 0


def default_db(cfg: dict, mode: str | None = None) -> str:
    mode = mode or cfg["mode"]
    name = "bot-paper.db" if mode == "paper" else f"bot-{cfg['exchange']['env']}.db"
    return f"{cfg['data']['dir']}/{name}"


def cmd_dashboard(cfg: dict, args: argparse.Namespace) -> int:
    """Màn hình tổng hợp (web, chỉ đọc)."""
    from .dashboard import serve
    from .envfile import load_env, secret

    load_env(cfg.get("env_file", ".env"))
    dcfg = cfg.get("dashboard") or {}
    db = args.db or default_db(cfg, "paper" if cfg["mode"] == "backtest" else None)
    serve(db, host=args.host or dcfg.get("host", "127.0.0.1"), port=args.port or int(dcfg.get("port", 8080)),
          token=secret("DASHBOARD_TOKEN"), tz_name=dcfg.get("timezone", "Asia/Ho_Chi_Minh"),
          allow_open=args.allow_open)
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

    p = sub.add_parser("preflight", help="kiểm tra API key, chế độ tài khoản, luật cặp (testnet mặc định)")
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--set-leverage", action="store_true", help="đặt ISOLATED và đòn bẩy theo risk.max_leverage")

    p = sub.add_parser("run", help="chạy bot liên tục (paper hoặc live)")
    p.add_argument("--mode", choices=["paper", "live"], help="ghi đè mode trong config")
    p.add_argument("--once", action="store_true", help="chạy một vòng rồi thoát (để kiểm tra)")

    p = sub.add_parser("dashboard", help="màn hình tổng hợp trên trình duyệt (chỉ đọc)")
    p.add_argument("--db", help="mặc định theo mode/env trong config")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--allow-open", action="store_true",
                   help="cho phép nghe ngoài 127.0.0.1 không cần token (chỉ dùng trong Docker khi cổng chỉ mở cho localhost)")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    cfg = load_config(args.config)
    handlers = {"download": cmd_download, "indicators": cmd_indicators, "signals": cmd_signals,
                "backtest": cmd_backtest, "compare": cmd_compare, "trapstudy": cmd_trapstudy,
                "preflight": cmd_preflight, "run": cmd_run,
                "dashboard": cmd_dashboard}
    return handlers[args.command](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
