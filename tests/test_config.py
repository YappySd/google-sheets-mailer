import pytest

from sheets_mailer.config import ConfigError, config_from_dict, load_config


def test_example_config_loads(monkeypatch):
    from pathlib import Path

    cfg = load_config(Path(__file__).resolve().parent.parent / "config.example.toml")
    assert cfg.sheet.backend == "google"
    assert cfg.limits.daily_limit > 0


def test_unknown_key():
    with pytest.raises(ConfigError, match="limits.dayli"):
        config_from_dict({"limits": {"dayli_limit": 5}})


def test_validate_lists_problems(monkeypatch):
    monkeypatch.delenv("SMTP_USERNAME", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    cfg = config_from_dict(
        {"limits": {"delay_min": 5, "delay_max": 1}, "unsubscribe": {"base_url": "https://u.example"}}
    )
    with pytest.raises(ConfigError) as e:
        cfg.validate()
    text = str(e.value)
    for part in ["spreadsheet_id", "from_email", "тема", "delay_min", "UNSUBSCRIBE_SECRET", "SMTP_USERNAME"]:
        assert part in text


def test_secrets_from_env(monkeypatch):
    monkeypatch.setenv("SMTP_PASSWORD", "app-pass")
    monkeypatch.setenv("UNSUBSCRIBE_SECRET", "zzz")
    cfg = config_from_dict({})
    assert cfg.transport.password == "app-pass" and cfg.unsubscribe.secret == "zzz"
