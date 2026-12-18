import numpy as np
import pandas as pd
import pytest

from bot.indicators.core import ema, rma, true_range


def _ref_recursive(values, alpha, n):
    out = [np.nan] * len(values)
    prev = float(np.mean(values[:n]))
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = alpha * values[i] + (1 - alpha) * prev
        out[i] = prev
    return np.array(out)


def test_ema_matches_reference(candles):
    c = candles["close"]
    np.testing.assert_allclose(ema(c, 20).to_numpy(), _ref_recursive(c.to_numpy(), 2 / 21, 20), equal_nan=True)


def test_rma_matches_reference(candles):
    c = candles["close"]
    np.testing.assert_allclose(rma(c, 14).to_numpy(), _ref_recursive(c.to_numpy(), 1 / 14, 14), equal_nan=True)


def test_ema_seed_is_sma():
    s = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    out = ema(s, 3)
    assert np.isnan(out.iloc[1])
    assert out.iloc[2] == pytest.approx(2.0)
    assert out.iloc[3] == pytest.approx(0.5 * 4 + 0.5 * 2.0)


def test_ema_skips_leading_nan():
    s = pd.Series([np.nan, np.nan, 1.0, 2.0, 3.0, 4.0])
    out = ema(s, 3)
    assert np.isnan(out.iloc[3])
    assert out.iloc[4] == pytest.approx(2.0)


def test_true_range_uses_previous_close():
    df = pd.DataFrame({"high": [10.0, 12.0], "low": [9.0, 11.5], "close": [9.5, 11.8]})
    tr = true_range(df)
    assert tr.iloc[0] == pytest.approx(1.0)
    assert tr.iloc[1] == pytest.approx(12.0 - 9.5)
