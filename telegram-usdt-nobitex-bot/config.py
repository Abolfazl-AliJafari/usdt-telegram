"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


class ConfigurationError(ValueError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class Config:
    """Runtime configuration for the Telegram bot and Nobitex client."""

    bot_token: str
    send_interval_seconds: int
    database_path: str
    nobitex_symbol: str
    nobitex_orderbook_url_template: str
    timezone: str

    @staticmethod
    def from_env() -> Config:
        load_dotenv()

        bot_token = os.getenv("BOT_TOKEN", "").strip()
        if not bot_token:
            raise ConfigurationError("BOT_TOKEN is required. Set it in the environment or .env file.")

        send_interval_seconds = int(os.getenv("SEND_INTERVAL_SECONDS", "60"))
        if send_interval_seconds < 1:
            raise ConfigurationError("SEND_INTERVAL_SECONDS must be at least 1.")

        database_path = os.getenv("DATABASE_PATH", "bot.db").strip() or "bot.db"
        nobitex_symbol = os.getenv("NOBITEX_SYMBOL", "USDTIRT").strip() or "USDTIRT"
        nobitex_orderbook_url_template = (
            os.getenv(
                "NOBITEX_ORDERBOOK_URL",
                "https://apiv2.nobitex.ir/v3/orderbook/{symbol}",
            ).strip()
            or "https://apiv2.nobitex.ir/v3/orderbook/{symbol}"
        )
        timezone = os.getenv("TIMEZONE", "Asia/Tehran").strip() or "Asia/Tehran"

        return Config(
            bot_token=bot_token,
            send_interval_seconds=send_interval_seconds,
            database_path=database_path,
            nobitex_symbol=nobitex_symbol,
            nobitex_orderbook_url_template=nobitex_orderbook_url_template,
            timezone=timezone,
        )
