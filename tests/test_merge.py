import pandas as pd

from bot.data.merge import attach_funding, attach_metrics


def _candles():
    idx = pd.date_range("2024-01-01", periods=10, freq="1h", tz="UTC", name="open_time")
    df = pd.DataFrame({"close": range(10)}, index=idx, dtype=float)
    df["close_time"] = idx + pd.Timedelta(hours=1) - pd.Timedelta(milliseconds=1)
    return df


def test_funding_only_known_at_close():
    funding = pd.DataFrame(
        {"funding_rate": [0.0001, 0.0003]},
        index=pd.DatetimeIndex(["2024-01-01 00:00", "2024-01-01 08:00"], tz="UTC", name="funding_time"),
    )
    out = attach_funding(_candles(), funding)
    # nến 07:00 đóng lúc 07:59:59.999 -> chưa biết funding 08:00
    assert out.loc["2024-01-01 07:00", "funding_rate"] == 0.0001
    assert out.loc["2024-01-01 08:00", "funding_rate"] == 0.0003
    assert len(out) == 10


def test_metrics_columns_renamed():
    m = pd.DataFrame(
        {"sum_open_interest": [100.0, 110.0], "sum_toptrader_long_short_ratio": [1.2, 1.3]},
        index=pd.DatetimeIndex(["2024-01-01 00:55", "2024-01-01 02:30"], tz="UTC"),
    )
    out = attach_metrics(_candles(), m)
    assert out["open_interest"].iat[0] == 100.0  # nến 00:00 đóng 00:59:59, đã có số 00:55
    assert out.loc["2024-01-01 01:00", "open_interest"] == 100.0
    assert out.loc["2024-01-01 02:00", "open_interest"] == 110.0  # đóng 02:59, đã có số 02:30
    assert out.loc["2024-01-01 03:00", "open_interest"] == 110.0


def test_metrics_before_first_record_is_nan():
    m = pd.DataFrame({"sum_open_interest": [100.0]}, index=pd.DatetimeIndex(["2024-01-01 01:10"], tz="UTC"))
    out = attach_metrics(_candles(), m)
    assert pd.isna(out["open_interest"].iat[0])
    assert out["open_interest"].iat[1] == 100.0


def test_empty_sources_leave_candles_unchanged():
    c = _candles()
    pd.testing.assert_frame_equal(attach_funding(c, pd.DataFrame()), c)
