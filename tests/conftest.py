import numpy as np
import pandas as pd
import pytest


def make_candles(n: int = 600, seed: int = 7, start: str = "2024-01-01") -> pd.DataFrame:
    """Nến giả lập: random walk có xu hướng đổi chiều, đủ thật để thử chỉ báo."""
    rng = np.random.default_rng(seed)
    drift = np.repeat(rng.choice([-0.0008, 0.0, 0.0008], size=n // 50 + 1), 50)[:n]
    rets = drift + rng.normal(0, 0.006, n)
    close = 40_000 * np.exp(np.cumsum(rets))
    open_ = np.r_[close[0], close[:-1]]
    spread = np.abs(rng.normal(0, 0.004, n)) * close
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.lognormal(mean=5, sigma=0.5, size=n)
    taker_buy = volume * rng.uniform(0.3, 0.7, n)
    idx = pd.date_range(start, periods=n, freq="1h", tz="UTC", name="open_time")
    return pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "taker_buy_volume": taker_buy,
        },
        index=idx,
    )


@pytest.fixture
def candles() -> pd.DataFrame:
    return make_candles()
