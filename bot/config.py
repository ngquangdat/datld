"""Đọc và kiểm tra file cấu hình YAML."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config" / "default.yaml"

VALID_MODES = {"backtest", "paper", "live"}
VALID_ENVS = {"testnet", "mainnet"}
VALID_ROLES = {"gate", "score", "off"}
VALID_TIMEFRAMES = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d"}


class ConfigError(ValueError):
    """Cấu hình không hợp lệ."""


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Đọc cấu hình mặc định, ghi đè bằng file ``path`` (nếu có), rồi kiểm tra."""
    with open(DEFAULT_PATH, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    if path is not None:
        with open(path, encoding="utf-8") as fh:
            cfg = _deep_merge(cfg, yaml.safe_load(fh) or {})
    _normalize(cfg)
    validate(cfg)
    return cfg


def _normalize(cfg: dict[str, Any]) -> None:
    # YAML 1.1 đọc chữ off (không ngoặc) thành False; coi như "off"
    for section in ("features", "rules"):
        for feat in (cfg.get(section) or {}).values():
            if isinstance(feat, dict) and feat.get("role") is False:
                feat["role"] = "off"


def validate(cfg: dict[str, Any]) -> None:
    errors: list[str] = []
    if cfg.get("mode") not in VALID_MODES:
        errors.append(f"mode phải là một trong {sorted(VALID_MODES)}")
    if cfg.get("exchange", {}).get("env") not in VALID_ENVS:
        errors.append(f"exchange.env phải là một trong {sorted(VALID_ENVS)}")
    if cfg.get("exchange", {}).get("env") == "mainnet" and cfg.get("mode") != "live":
        errors.append("exchange.env: mainnet chỉ dùng với mode: live (tiền thật)")
    if cfg.get("timeframe") not in VALID_TIMEFRAMES:
        errors.append(f"timeframe không hợp lệ: {cfg.get('timeframe')!r}")
    symbols = cfg.get("symbols")
    if not symbols or not all(isinstance(s, str) and s.isupper() for s in symbols):
        errors.append("symbols phải là danh sách mã viết hoa, ví dụ [BTCUSDT]")
    for section in ("features", "rules"):
        for name, feat in (cfg.get(section) or {}).items():
            if not isinstance(feat, dict):
                errors.append(f"{section}.{name} phải là một mapping")
                continue
            if feat.get("role") not in VALID_ROLES:
                errors.append(f"{section}.{name}.role phải là một trong {sorted(VALID_ROLES)}")
            if not feat.get("group"):
                errors.append(f"{section}.{name}.group bị thiếu")
    strat = cfg.get("strategy") or {}
    if strat and strat.get("trigger") not in {"macd", "breakout"}:
        errors.append("strategy.trigger phải là macd hoặc breakout")
    trap = cfg.get("trap_check") or {}
    if trap and trap.get("entry_mode") not in {"early", "wait", "split"}:
        errors.append("trap_check.entry_mode phải là early, wait hoặc split")
    risk = cfg.get("risk") or {}
    if risk and not 0 < float(risk.get("risk_per_trade", 0)) <= 0.02:
        errors.append("risk.risk_per_trade phải trong (0, 0.02]")
    if errors:
        raise ConfigError("; ".join(errors))
