"""Chống look-ahead: giá trị chỉ báo tại nến t chỉ được phụ thuộc vào nến <= t.

Tính chỉ báo trên toàn bộ dữ liệu, rồi tính lại trên dữ liệu bị cắt tại t.
Nếu hai kết quả khác nhau ở nến t thì chỉ báo đã nhìn vào tương lai.
"""

import numpy as np
import pytest

from bot.config import load_config
from bot.indicators import compute


@pytest.mark.parametrize("cut", [120, 260, 333, 480, 599])
def test_no_lookahead(candles, cut):
    features = load_config()["features"]
    full = compute(candles, features, include_off=True)
    partial = compute(candles.iloc[: cut + 1], features, include_off=True)
    a = full.iloc[cut]
    b = partial.iloc[-1]
    bad = [
        col
        for col in full.columns
        if not np.isclose(a[col], b[col], equal_nan=True, rtol=1e-9, atol=1e-9)
    ]
    assert not bad, f"chỉ báo nhìn vào tương lai tại nến {cut}: {bad}"
