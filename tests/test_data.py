import io
import zipfile
from datetime import date

import pandas as pd
import pytest

from bot.config import ConfigError, load_config, validate
from bot.data import BinancePublic, CandleStore, check_gaps, klines_to_frame

H = 3_600_000
T0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC


def _kline(open_ms):
    return [open_ms, "100", "101", "99", "100.5", "10", open_ms + H - 1, "1000", 5, "6", "600", "0"]


class FakeResponse:
    def __init__(self, payload=None, status=200, content=b"", headers=None):
        self._payload = payload
        self.status_code = status
        self.content = content
        self.headers = headers or {}
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        return self.handler(url, params or {})


def test_klines_paginates_and_drops_open_candle(monkeypatch):
    monkeypatch.setattr("bot.data.binance_public.KLINE_LIMIT", 3)
    all_opens = [T0 + i * H for i in range(7)]

    def handler(url, params):
        start = params["startTime"]
        batch = [_kline(o) for o in all_opens if o >= start][: params["limit"]]
        return FakeResponse(batch)

    sess = FakeSession(handler)
    api = BinancePublic(session=sess, pause=0)
    now = all_opens[-1] + H // 2  # nến cuối đang chạy
    df = api.klines("BTCUSDT", "1h", T0, now_ms=now)
    assert len(df) == 6
    assert df.index[0] == pd.Timestamp(T0, unit="ms", tz="UTC")
    assert len(sess.calls) == 3
    assert df["taker_buy_volume"].iloc[0] == 6.0


def test_klines_waits_on_rate_limit(monkeypatch):
    sleeps = []
    monkeypatch.setattr("bot.data.binance_public.time.sleep", lambda s: sleeps.append(s))
    responses = iter([FakeResponse(status=429, headers={"Retry-After": "7"}), FakeResponse([_kline(T0)])])
    api = BinancePublic(session=FakeSession(lambda u, p: next(responses)), pause=0)
    df = api.klines("BTCUSDT", "1h", T0, end=T0 + H, now_ms=T0 + 2 * H)
    assert len(df) == 1
    assert 7 in sleeps


def test_funding_rates_parse():
    payload = [
        {"symbol": "BTCUSDT", "fundingTime": T0, "fundingRate": "0.0001", "markPrice": "42000"},
        {"symbol": "BTCUSDT", "fundingTime": T0 + 8 * H, "fundingRate": "-0.0002", "markPrice": ""},
    ]
    api = BinancePublic(session=FakeSession(lambda u, p: FakeResponse(payload)), pause=0)
    f = api.funding_rates("BTCUSDT", T0, T0 + 24 * H)
    assert f["funding_rate"].tolist() == [0.0001, -0.0002]
    assert pd.isna(f["mark_price"].iloc[1])


def _metrics_zip():
    csv = (
        "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
        "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio\n"
        "2024-01-01 00:05:00,BTCUSDT,100,4200000,1.5,1.2,1.1,0.9\n"
        "2024-01-01 00:10:00,BTCUSDT,101,4242000,1.4,1.1,1.0,1.1\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("BTCUSDT-metrics-2024-01-01.csv", csv)
    return buf.getvalue()


def test_metrics_skip_missing_days():
    def handler(url, params):
        if url.endswith("2024-01-01.zip"):
            return FakeResponse(content=_metrics_zip())
        return FakeResponse(status=404)

    api = BinancePublic(session=FakeSession(handler), pause=0)
    m = api.metrics("BTCUSDT", date(2024, 1, 1), date(2024, 1, 2))
    assert len(m) == 2
    assert m["sum_open_interest"].tolist() == [100, 101]
    assert "symbol" not in m


def test_store_roundtrip_and_merge(tmp_path):
    store = CandleStore(tmp_path)
    a = klines_to_frame([_kline(T0 + i * H) for i in range(3)])
    b = klines_to_frame([_kline(T0 + i * H) for i in range(2, 5)])
    store.save("BTCUSDT", "klines_1h", a)
    merged = store.merge_save("BTCUSDT", "klines_1h", b)
    assert len(merged) == 5
    loaded = store.load("BTCUSDT", "klines_1h")
    assert loaded.index.tz is not None
    pd.testing.assert_index_equal(loaded.index, merged.index)


def test_check_gaps():
    df = klines_to_frame([_kline(T0), _kline(T0 + H), _kline(T0 + 4 * H)])
    gaps = check_gaps(df, "1h")
    assert len(gaps) == 1


def test_default_config_is_valid():
    cfg = load_config()
    assert cfg["exchange"]["env"] == "testnet"


def test_invalid_role_rejected():
    cfg = load_config()
    cfg["features"]["rsi"]["role"] = "maybe"
    with pytest.raises(ConfigError):
        validate(cfg)
