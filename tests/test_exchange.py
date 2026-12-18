import hashlib
import hmac
from urllib.parse import parse_qsl, urlsplit

import pytest

from bot.exchange import BinanceFutures, ExchangeError


class FakeResp:
    def __init__(self, data, status=200, headers=None):
        self._data, self.status_code, self.headers, self.text = data, status, headers or {}, str(data)

    def json(self):
        return self._data


class FakeSession:
    """Ghi lại request; trả lời theo (method, path) từ hàng đợi."""

    def __init__(self, replies):
        self.replies = {k: list(v) for k, v in replies.items()}
        self.calls = []
        self.headers = {}

    def request(self, method, url, timeout=None):
        parts = urlsplit(url)
        params = dict(parse_qsl(parts.query))
        self.calls.append((method, parts.path, params, parts.query))
        queue = self.replies[(method, parts.path)]
        return queue.pop(0) if len(queue) > 1 else queue[0]


def make(replies, env="testnet"):
    s = FakeSession(replies)
    return BinanceFutures("KEY", "SECRET", env=env, session=s), s


def test_base_url_and_key_header():
    ex, s = make({})
    assert ex.base == "https://demo-fapi.binance.com"
    assert s.headers["X-MBX-APIKEY"] == "KEY"
    with pytest.raises(ValueError):
        BinanceFutures("", "", env="testnet")
    with pytest.raises(ValueError):
        BinanceFutures("k", "s", env="prod")


def test_signature_is_hmac_of_query():
    ex, s = make({("GET", "/fapi/v3/account"): [FakeResp({"totalMarginBalance": "3000.5"})]})
    assert ex.equity() == 3000.5
    _, _, params, query = s.calls[0]
    body, _, sig = query.rpartition("&signature=")
    assert sig == hmac.new(b"SECRET", body.encode(), hashlib.sha256).hexdigest()
    assert "timestamp" in params and "recvWindow" in params


def test_stop_order_uses_algo_endpoint():
    ex, s = make({("POST", "/fapi/v1/algoOrder"): [FakeResp({"algoId": 77, "clientAlgoId": "fb-1-sl"})]})
    o = ex.stop_order("BTCUSDT", "SELL", "STOP_MARKET", 41000.5, "fb-1-sl")
    assert o.algo_id == "77"
    p = s.calls[0][2]
    assert p["algoType"] == "CONDITIONAL" and p["type"] == "STOP_MARKET"
    assert p["triggerPrice"] == "41000.5" and p["closePosition"] == "true"
    assert p["workingType"] == "MARK_PRICE" and p["clientAlgoId"] == "fb-1-sl"
    with pytest.raises(ValueError):
        ex.stop_order("BTCUSDT", "SELL", "LIMIT", 1.0, "x")


def test_market_order_reduce_only_flag():
    reply = FakeResp({"orderId": 5, "avgPrice": "40000", "executedQty": "0.01", "status": "FILLED"})
    ex, s = make({("POST", "/fapi/v1/order"): [reply]})
    f = ex.market_order("BTCUSDT", "BUY", 0.01, "fb-1-in")
    assert f.avg_price == 40000 and f.qty == 0.01
    assert "reduceOnly" not in s.calls[0][2]
    ex.market_order("BTCUSDT", "SELL", 0.01, "fb-1-out", reduce_only=True)
    assert s.calls[1][2]["reduceOnly"] == "true"


def test_margin_type_no_change_is_ignored():
    ex, s = make({
        ("POST", "/fapi/v1/marginType"): [FakeResp({"code": -4046, "msg": "No need to change margin type."}, 400)],
        ("POST", "/fapi/v1/leverage"): [FakeResp({"leverage": 5})],
    })
    ex.set_isolated_and_leverage("BTCUSDT", 5)
    assert s.calls[-1][2]["leverage"] == "5"


def test_error_code_raised():
    ex, _ = make({("GET", "/fapi/v3/account"): [FakeResp({"code": -2015, "msg": "Invalid API-key"}, 401)]})
    with pytest.raises(ExchangeError) as e:
        ex.equity()
    assert e.value.code == -2015


def test_time_resync_on_1021(monkeypatch):
    import time as _t
    ex, s = make({
        ("GET", "/fapi/v3/account"): [FakeResp({"code": -1021, "msg": "Timestamp outside recvWindow"}, 400),
                                      FakeResp({"totalMarginBalance": "10"})],
        ("GET", "/fapi/v1/time"): [FakeResp({"serverTime": int(_t.time() * 1000) + 5000})],
    })
    assert ex.equity() == 10
    assert 4000 < ex.time_offset < 6000
    assert [c[1] for c in s.calls] == ["/fapi/v3/account", "/fapi/v1/time", "/fapi/v3/account"]


def test_preflight_and_positions():
    ex, _ = make({
        ("GET", "/fapi/v1/positionSide/dual"): [FakeResp({"dualSidePosition": True})],
        ("GET", "/fapi/v1/multiAssetsMargin"): [FakeResp({"multiAssetsMargin": False})],
        ("GET", "/fapi/v3/positionRisk"): [FakeResp([
            {"symbol": "BTCUSDT", "positionAmt": "-0.02", "entryPrice": "40000", "unRealizedProfit": "3"},
            {"symbol": "ETHUSDT", "positionAmt": "0", "entryPrice": "0"},
        ])],
    })
    assert ex.preflight_info() == {"hedge_mode": True, "multi_assets": False}
    pos = ex.positions()
    assert list(pos) == ["BTCUSDT"] and pos["BTCUSDT"].side == "short"


def test_symbol_rules_from_exchange_info():
    info = {"symbols": [{"symbol": "BTCUSDT", "filters": [
        {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
        {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
        {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
        {"filterType": "MIN_NOTIONAL", "notional": "100"},
    ]}]}
    ex, s = make({("GET", "/fapi/v1/exchangeInfo"): [FakeResp(info)]})
    r = ex.symbol_rules("BTCUSDT")
    assert (r.tick_size, r.step_size, r.min_notional) == (0.1, 0.001, 100.0)
    ex.symbol_rules("BTCUSDT")
    assert len(s.calls) == 1  # có cache
    with pytest.raises(ExchangeError):
        ex.symbol_rules("XYZUSDT")
    assert "signature" not in s.calls[0][3]


def test_realized_since_sums_trades():
    ex, _ = make({("GET", "/fapi/v1/userTrades"): [FakeResp([
        {"realizedPnl": "0", "commission": "0.2", "price": "40000"},
        {"realizedPnl": "12.5", "commission": "0.21", "price": "40500"},
    ])]})
    pnl, fee, last = ex.realized_since("BTCUSDT", 0)
    assert pnl == 12.5 and abs(fee - 0.41) < 1e-9 and last == 40500
