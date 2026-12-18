import pytest

from bot.config import ConfigError, load_config


def test_mainnet_requires_live_mode(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("exchange: {env: mainnet}\n")
    with pytest.raises(ConfigError):
        load_config(f)


def test_mainnet_requires_confirm_live(tmp_path, monkeypatch):
    from bot.__main__ import make_exchange
    f = tmp_path / "c.yaml"
    f.write_text("mode: live\nexchange: {env: mainnet}\nenv_file: none.env\n")
    cfg = load_config(f)
    monkeypatch.setenv("CONFIRM_LIVE", "no")
    monkeypatch.setenv("BINANCE_API_KEY", "k")
    monkeypatch.setenv("BINANCE_API_SECRET", "s")
    with pytest.raises(SystemExit):
        make_exchange(cfg)
    monkeypatch.setenv("CONFIRM_LIVE", "yes")
    assert make_exchange(cfg).base == "https://fapi.binance.com"


def test_env_file_does_not_override_existing(tmp_path, monkeypatch):
    from bot.envfile import load_env
    f = tmp_path / ".env"
    f.write_text("# c\nFOO_X='abc'\nBAR_X=1\n")
    monkeypatch.setenv("BAR_X", "keep")
    monkeypatch.delenv("FOO_X", raising=False)
    load_env(f)
    import os
    assert os.environ["FOO_X"] == "abc" and os.environ["BAR_X"] == "keep"
