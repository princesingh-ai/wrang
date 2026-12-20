import os
from functools import lru_cache
from typing import Annotated

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class ConfigError(RuntimeError):
    pass


_ENV_FILE = os.getenv("WRANG_ENV_FILE", ".env") or None


def _is_local_base_url(url: str) -> bool:
    lowered = url.lower()
    return "localhost" in lowered or "127.0.0.1" in lowered


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE, extra="ignore", case_sensitive=False, env_ignore_empty=True
    )

    env: str = "dev"
    product_name: str = "Wrang"
    database_url: str = "postgresql+asyncpg://wrang:wrang@localhost:5433/wrang"

    sarvam_api_key: str = ""
    sarvam_model: str = "sarvam-105b"
    sarvam_base_url: str = "https://api.sarvam.ai"
    sarvam_reasoning_effort: str = ""

    telegram_owner_bot_token: str = ""
    telegram_customer_bot_token: str = ""
    telegram_webhook_secret: str = "dev-webhook-secret"
    owner_telegram_ids: Annotated[list[int], NoDecode] = []
    customer_bot_username: str = ""
    telegram_debounce_seconds: float = 0.4
    import_max_mb: int = 10
    import_token_ttl_days: int = 7
    import_dir: str = "./data/imports"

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
    def _runtime_guards(self) -> "Settings":
        owner_token = self.telegram_owner_bot_token.strip()
        customer_token = self.telegram_customer_bot_token.strip()
        if owner_token and customer_token:
            owner_id = owner_token.split(":", 1)[0]
            customer_id = customer_token.split(":", 1)[0]
            if owner_token == customer_token or owner_id == customer_id:
                raise ConfigError(
                    "TELEGRAM_OWNER_BOT_TOKEN and TELEGRAM_CUSTOMER_BOT_TOKEN must belong "
                    "to two different @BotFather bots"
                )
        if self.env == "prod" and self.payment_mode == "simulator":
            raise ConfigError("PAYMENT_MODE=simulator is not allowed when ENV=prod")
        if _is_local_base_url(self.public_base_url):
            message = (
                "PUBLIC_BASE_URL points to localhost/127.0.0.1; phone links will not open. "
                "Use the cloudflared Quick Tunnel URL (https://<...>.trycloudflare.com)."
            )
            if self.env != "dev":
                raise ConfigError(message)
            print(f"WARNING: {message}")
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
