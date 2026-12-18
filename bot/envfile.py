"""Đọc file .env đơn giản (KEY=VALUE), không cần thư viện ngoài.

Biến đã có trong môi trường (ví dụ do Docker truyền vào) được ưu tiên hơn file.
"""

from __future__ import annotations

import os
from pathlib import Path


def load_env(path: str | Path = ".env") -> dict[str, str]:
    p = Path(path)
    values: dict[str, str] = {}
    if p.exists():
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
                val = val[1:-1]
            values[key.strip()] = val
    for key, val in values.items():
        os.environ.setdefault(key, val)
    return values


def secret(name: str) -> str:
    return os.environ.get(name, "").strip()
