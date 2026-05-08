"""Persian message formatting for Telegram market report with deltas."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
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
    """Format a USD amount with grouping; digits in Persian.

    - Integers for large values
    - Up to 2 decimals for small values when needed (e.g., silver diffs)
    """
    v = float(value)
    if not isfinite(v):
        v = 0.0
    if abs(v - round(v)) < 1e-9:
        text = f"{int(round(v)):,}"
        return to_persian_digits(text) + " دلار"
    if abs(v) < 100:
        text = f"{v:,.2f}"
        return to_persian_digits(text) + " دلار"
    text = f"{int(round(v)):,}"
    return to_persian_digits(text) + " دلار"


@dataclass(frozen=True)
class CurrentPrices:
    usdt_toman: int | None
    usdt_toman_low24: int | None
    usdt_toman_high24: int | None
    eur_toman: int | None
    eur_toman_low24: int | None
    eur_toman_high24: int | None
    gbp_toman: int | None
    gbp_toman_low24: int | None
    gbp_toman_high24: int | None
    gold_ounce_usd: float | None
    gold_ounce_usd_low24: float | None
    gold_ounce_usd_high24: float | None
    gold_gram_18k_toman: int | None
    gold_gram_18k_toman_low24: int | None
    gold_gram_18k_toman_high24: int | None
    btc_usd: float | None
    btc_usd_low24: float | None
    btc_usd_high24: float | None
    eth_usd: float | None
    eth_usd_low24: float | None
    eth_usd_high24: float | None

    def as_json_dict(self) -> dict[str, float | int]:
        # Persist only "current" values for delta comparisons.
        out: dict[str, float | int] = {}
        if self.usdt_toman is not None:
            out["usdt_toman"] = self.usdt_toman
        if self.eur_toman is not None:
            out["eur_toman"] = self.eur_toman
        if self.gbp_toman is not None:
            out["gbp_toman"] = self.gbp_toman
        if self.gold_ounce_usd is not None:
            out["gold_ounce_usd"] = self.gold_ounce_usd
        if self.gold_gram_18k_toman is not None:
            out["gold_gram_18k_toman"] = self.gold_gram_18k_toman
        if self.btc_usd is not None:
            out["btc_usd"] = self.btc_usd
        if self.eth_usd is not None:
            out["eth_usd"] = self.eth_usd
        return out


def _gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    # Minimal Jalali conversion (no external dependency)
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        365 * gy
        + (gy2 + 3) // 4
        - (gy2 + 99) // 100
        + (gy2 + 399) // 400
        - 80
        + gd
        + g_d_m[gm - 1]
    )
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30
    return jy, jm, jd


def format_jalali_datetime(timezone_name: str) -> str:
    tz = ZoneInfo(timezone_name)
    now = datetime.now(tz)
    jy, jm, jd = _gregorian_to_jalali(now.year, now.month, now.day)
    text = f"{jy:04d}/{jm:02d}/{jd:02d} - {now:%H:%M}"
    return to_persian_digits(text)


@dataclass(frozen=True)
class Change:
    status_icon: str
    arrow: str
    diff_text: str
    pct_text: str


def calculateChange(current: float, previous: float) -> Change:
    if previous == 0:
        # Avoid divide-by-zero; treat as no baseline.
        return Change("⚪", "➖", "داده قبلی موجود نیست➖", "")
    diff = current - previous
    if abs(diff) < 1e-12:
        return Change("⚪", "➖", "بدون تغییر➖", "")
    pct = (diff / previous) * 100.0
    up = diff > 0
    status_icon = "🟢" if up else "🔴"
    arrow = "🔼" if up else "🔻"
    sign = "+" if up else "-"
    return Change(
        status_icon=status_icon,
        arrow=arrow,
        diff_text=str(diff),
        pct_text=f"%{abs(pct):.2f}{sign}",
    )


def _fmt_number_for_diff(value: float, unit: str) -> str:
    # For USD, keep up to 2 decimals if needed; for Toman, integer.
    if unit == "usd":
        if abs(value - round(value)) < 1e-9:
            return to_persian_digits(f"{int(round(value)):,}")
        return to_persian_digits(f"{value:,.2f}")
    return to_persian_digits(f"{int(round(value)):,}")


def formatPriceLine(
    label: str,
    current: float | int | None,
    unit: str,
    previous: float | int | None,
    low24: float | int | None = None,
    high24: float | int | None = None,
) -> str:
    if current is None:
        return f"⚪ {label}: ناموجود"

    if unit == "toman":
        current_text = format_toman(int(round(float(current)))).replace(" تومان", "")
        unit_label = "تومان"
    else:
        current_text = format_usd(float(current)).replace(" دلار", "")
        unit_label = "دلار"

    extra_24h = ""
    if low24 is not None and high24 is not None:
        if unit == "toman":
            low_text = format_toman(int(round(float(low24)))).replace(" تومان", "")
            high_text = format_toman(int(round(float(high24)))).replace(" تومان", "")
        else:
            low_text = format_usd(float(low24)).replace(" دلار", "")
            high_text = format_usd(float(high24)).replace(" دلار", "")
        extra_24h = f"\n↳ کمینه/بیشینه ۲۴ساعت: {low_text} / {high_text} {unit_label}"

    if previous is None:
        return f"⚪ {label}: {current_text} {unit_label}  داده قبلی موجود نیست➖{extra_24h}"

    ch = calculateChange(float(current), float(previous))
    if ch.arrow == "➖":
        return f"{ch.status_icon} {label}: {current_text} {unit_label}  {ch.diff_text}{extra_24h}"

    diff_num = _fmt_number_for_diff(abs(float(current) - float(previous)), "usd" if unit == "usd" else "toman")
    return (
        f"{ch.status_icon} {label}: {current_text} {unit_label}  "
        f"{diff_num}{ch.arrow} {to_persian_digits(ch.pct_text)}{extra_24h}"
    )


def formatTelegramMarketReport(
    prices: CurrentPrices,
    previous_prices: dict[str, float | int],
    timezone_name: str,
) -> str:
    header = "نرخ فروش #دلار، #ارز و #طلا در بازار -- تغییر نسبت به قیمت قبلی - درصد"
    lines: list[str] = [header, ""]

    # Order must match the spec.
    lines.append(
        formatPriceLine(
            "تتر",
            prices.usdt_toman,
            "toman",
            previous_prices.get("usdt_toman"),
            prices.usdt_toman_low24,
            prices.usdt_toman_high24,
        )
    )
    lines.append(
        formatPriceLine(
            "یورو",
            prices.eur_toman,
            "toman",
            previous_prices.get("eur_toman"),
            prices.eur_toman_low24,
            prices.eur_toman_high24,
        )
    )
    lines.append(
        formatPriceLine(
            "پوند",
            prices.gbp_toman,
            "toman",
            previous_prices.get("gbp_toman"),
            prices.gbp_toman_low24,
            prices.gbp_toman_high24,
        )
    )
    lines.append("")

    lines.append(
        formatPriceLine(
            "اونس طلا",
            prices.gold_ounce_usd,
            "usd",
            previous_prices.get("gold_ounce_usd"),
            prices.gold_ounce_usd_low24,
            prices.gold_ounce_usd_high24,
        )
    )
    lines.append(
        formatPriceLine(
            "گرم طلای ۱۸ عیار",
            prices.gold_gram_18k_toman,
            "toman",
            previous_prices.get("gold_gram_18k_toman"),
            prices.gold_gram_18k_toman_low24,
            prices.gold_gram_18k_toman_high24,
        )
    )
    lines.append("")

    lines.append(
        formatPriceLine(
            "بیت‌کوین",
            prices.btc_usd,
            "usd",
            previous_prices.get("btc_usd"),
            prices.btc_usd_low24,
            prices.btc_usd_high24,
        )
    )
    lines.append(
        formatPriceLine(
            "اتریوم",
            prices.eth_usd,
            "usd",
            previous_prices.get("eth_usd"),
            prices.eth_usd_low24,
            prices.eth_usd_high24,
        )
    )
    lines.append("")
    lines.append(f"⏱️ {format_jalali_datetime(timezone_name)}")
    return "\n".join(lines)
