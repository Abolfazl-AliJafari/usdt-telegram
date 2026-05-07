"""Persian message formatting for Telegram multi-price updates (Toman + USD)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def to_persian_digits(text: str) -> str:
    """Convert Western digits in a string to Persian digits."""
    return text.translate(_PERSIAN_DIGITS)


def format_toman(value: int) -> str:
    """Format an integer Toman amount with grouping; digits in Persian."""
    formatted = f"{value:,}"
    return to_persian_digits(formatted) + " تومان"


def format_usd(value: float | int) -> str:
    """Format a USD amount with grouping; digits in Persian."""
    if isinstance(value, float):
        # Keep it clean/Telegram-friendly: no decimals for these assets.
        value_int = int(round(value))
    else:
        value_int = int(value)
    formatted = f"{value_int:,}"
    return to_persian_digits(formatted) + " دلار"


@dataclass(frozen=True)
class MultiPrices:
    usdt_toman: int | None
    eur_toman: int | None
    gbp_toman: int | None
    gold_ounce_usd: float | None
    gold_toman: int | None
    silver_ounce_usd: float | None
    silver_gram_toman: int | None
    brent_usd: float | None
    brent_toman: int | None
    btc_usd: float | None
    eth_usd: float | None


def format_update_time(timezone_name: str) -> str:
    tz = ZoneInfo(timezone_name)
    now = datetime.now(tz)
    # Keep it dependency-free (Gregorian date), but Persian digits.
    return to_persian_digits(now.strftime("%Y/%m/%d - %H:%M"))


def _line(label: str, value: str | None) -> str:
    if value is None:
        return f"{label}: ناموجود"
    return f"{label}: {value}"


def format_prices_message(prices: MultiPrices, timezone_name: str) -> str:
    lines: list[str] = []
    lines.append("📊 قیمت‌های لحظه‌ای")
    lines.append("")

    lines.append(_line("💵 تتر", format_toman(prices.usdt_toman) if prices.usdt_toman is not None else None))
    lines.append(_line("🇪🇺 یورو", format_toman(prices.eur_toman) if prices.eur_toman is not None else None))
    lines.append(_line("🇬🇧 پوند", format_toman(prices.gbp_toman) if prices.gbp_toman is not None else None))

    # CoinGecko's tether-gold (XAUT) is effectively priced per troy ounce (USD).
    if prices.gold_ounce_usd is None or prices.gold_toman is None:
        lines.append("🥇 تتر گلد / طلا: ناموجود")
    else:
        lines.append(
            f"🥇 تتر گلد / طلا: {format_usd(prices.gold_ounce_usd)} | {format_toman(prices.gold_toman)}"
        )

    # Silver: ounce USD + gram Toman
    if prices.silver_ounce_usd is None or prices.silver_gram_toman is None:
        lines.append("🥈 نقره: ناموجود")
    else:
        lines.append(
            f"🥈 نقره: {format_usd(prices.silver_ounce_usd)} / انس | "
            f"{format_toman(prices.silver_gram_toman)} / گرم"
        )

    if prices.brent_usd is None or prices.brent_toman is None:
        lines.append("🛢 نفت برنت: ناموجود")
    else:
        lines.append(
            f"🛢 نفت برنت: {format_usd(prices.brent_usd)} | {format_toman(prices.brent_toman)} / بشکه"
        )

    lines.append(_line("₿ بیت‌کوین", format_usd(prices.btc_usd) if prices.btc_usd is not None else None))
    lines.append(_line("Ξ اتریوم", format_usd(prices.eth_usd) if prices.eth_usd is not None else None))

    lines.append("")
    lines.append(f"⏱ بروزرسانی: {format_update_time(timezone_name)}")

    return "\n".join(lines)
