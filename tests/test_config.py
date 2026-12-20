import pytest
from sqlalchemy.engine import make_url

from app.config import ConfigError, Settings


def test_database_url_encodes_raw_at_in_password(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://wrang:pa@ss@localhost:5433/wrang"
    )
    settings = Settings()
    url = make_url(settings.database_url)
    assert url.host == "localhost"
    assert url.port == 5433
    assert url.password == "pa@ss"
    assert url.database == "wrang"


def test_database_url_leaves_encoded_password_unchanged(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://wrang:pa%40ss@localhost:5433/wrang"
    )
    assert Settings().database_url == (
        "postgresql+asyncpg://wrang:pa%40ss@localhost:5433/wrang"
    )


def test_localhost_public_base_url_warns_in_dev(monkeypatch, capsys):
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("PAYMENT_MODE", "razorpay")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8000")
    settings = Settings()
    assert settings.public_base_url == "http://localhost:8000"
    out = capsys.readouterr().out
    assert "WARNING" in out and "localhost" in out


def test_localhost_public_base_url_rejected_outside_dev(monkeypatch):
    monkeypatch.setenv("ENV", "staging")
    monkeypatch.setenv("PAYMENT_MODE", "razorpay")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000")
    with pytest.raises(ConfigError):
        Settings()


def test_same_owner_and_customer_bot_token_fails_fast(monkeypatch):
    monkeypatch.setenv("TELEGRAM_OWNER_BOT_TOKEN", "111111:same_token")
    monkeypatch.setenv("TELEGRAM_CUSTOMER_BOT_TOKEN", "111111:same_token")
    with pytest.raises(ConfigError):
        Settings()


def test_same_bot_id_with_different_secret_fails_fast(monkeypatch):
    monkeypatch.setenv("TELEGRAM_OWNER_BOT_TOKEN", "111111:one_secret")
    monkeypatch.setenv("TELEGRAM_CUSTOMER_BOT_TOKEN", "111111:other_secret")
    with pytest.raises(ConfigError):
        Settings()


def test_distinct_bot_tokens_are_accepted(monkeypatch):
    monkeypatch.setenv("TELEGRAM_OWNER_BOT_TOKEN", "111111:owner_secret")
    monkeypatch.setenv("TELEGRAM_CUSTOMER_BOT_TOKEN", "222222:customer_secret")
    settings = Settings()
    assert settings.telegram_owner_bot_token != settings.telegram_customer_bot_token
