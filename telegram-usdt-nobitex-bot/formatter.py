"""Persian message formatting for Telegram price updates."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from nobitex_client import NobitexTicker

_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def to_persian_digits(text: str) -> str:
    """Convert Western digits in a string to Persian digits."""
    return text.translate(_PERSIAN_DIGITS)


def format_irt(value: int) -> str:
    """Format an integer Rial/Toman amount with grouping; digits in Persian."""
    formatted = f"{value:,}"
    return to_persian_digits(formatted) + " تومان"


def format_nobitex_update_time(last_update_ms: int, timezone_name: str) -> str:
    """Format Nobitex lastUpdate (epoch ms) in the configured zone."""
    tz = ZoneInfo(timezone_name)
    seconds = last_update_ms / 1000.0
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone(tz)
    return to_persian_digits(dt.strftime("%H:%M:%S"))


def format_bot_time(timezone_name: str) -> str:
    """Current time in the configured zone for 'bot send time' line."""
    tz = ZoneInfo(timezone_name)
    now = datetime.now(tz)
    return to_persian_digits(now.strftime("%H:%M:%S"))


def format_price_message(ticker: NobitexTicker, timezone_name: str) -> str:
    """Build the full Persian price message for a group."""
    symbol_display = "USDT/IRT" if ticker.symbol.upper() == "USDTIRT" else ticker.symbol

    nobitex_time = format_nobitex_update_time(ticker.last_update_ms, timezone_name)
    bot_time = format_bot_time(timezone_name)

    return (
        "💵 قیمت لحظه‌ای تتر در نوبیتکس\n\n"
        f"نماد: {symbol_display}\n\n"
        f"🟢 قیمت خرید: {format_irt(ticker.best_buy_price)}\n"
        f"🔴 قیمت فروش: {format_irt(ticker.best_sell_price)}\n"
        f"⚪️ آخرین معامله: {format_irt(ticker.last_trade_price)}\n\n"
        f"🕒 آخرین بروزرسانی نوبیتکس: {nobitex_time}\n"
        f"⏱ زمان ارسال بات: {bot_time}"
    )
