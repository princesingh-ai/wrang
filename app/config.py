from functools import lru_cache
from typing import Annotated

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class ConfigError(RuntimeError):
    pass


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", case_sensitive=False, env_ignore_empty=True
    )

    env: str = "dev"
    product_name: str = "Wrang"
    database_url: str = "postgresql+asyncpg://wrang:wrang@localhost:5433/wrang"

    sarvam_api_key: str = ""
    sarvam_model: str = "sarvam-105b"
    sarvam_base_url: str = "https://api.sarvam.ai"

    telegram_owner_bot_token: str = ""
    telegram_customer_bot_token: str = ""
    telegram_webhook_secret: str = "dev-webhook-secret"
    owner_telegram_ids: Annotated[list[int], NoDecode] = []

    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    razorpay_test_mode: bool = True
    payment_mode: str = "razorpay"
    public_base_url: str = "http://localhost:8000"

    business_id: str = "biz_demo"
    business_name: str = "Sharma Wholesale"
    daily_summary_hour_ist: int = 9

    log_level: str = "INFO"
    log_format: str = "text"
    sentry_dsn: str = ""
    metrics_basic_auth: str = ""
    backup_dir: str = "~/wrang-backups"
    backup_retain_days: int = 7

    @field_validator("database_url", mode="before")
    @classmethod
    def _encode_raw_at_in_password(cls, v: object) -> object:
        if not isinstance(v, str) or "://" not in v or "@" not in v:
            return v
        scheme, rest = v.split("://", 1)
        userinfo, sep, host = rest.rpartition("@")
        if not sep or ":" not in userinfo:
            return v
        user, password = userinfo.split(":", 1)
        if "@" not in password:
            return v
        return f"{scheme}://{user}:{password.replace('@', '%40')}@{host}"

    @field_validator("payment_mode")
    @classmethod
    def _valid_payment_mode(cls, v: str) -> str:
        mode = v.strip().lower()
        if mode not in ("razorpay", "simulator"):
            raise ValueError("PAYMENT_MODE must be 'razorpay' or 'simulator'")
        return mode

    @field_validator("public_base_url")
    @classmethod
    def _clean_public_base_url(cls, v: str) -> str:
        return v.strip().rstrip("/")

    @model_validator(mode="after")
    def _forbid_simulator_in_prod(self) -> "Settings":
        if self.env == "prod" and self.payment_mode == "simulator":
            raise ConfigError("PAYMENT_MODE=simulator is not allowed when ENV=prod")
        return self

    @field_validator("owner_telegram_ids", mode="before")
    @classmethod
    def _split_ids(cls, v: object) -> object:
        if isinstance(v, str):
            return [int(x) for x in v.replace(" ", "").split(",") if x]
        return v

    def is_owner(self, telegram_id: int | str) -> bool:
        return int(telegram_id) in self.owner_telegram_ids


@lru_cache
def get_settings() -> Settings:
    return Settings()
