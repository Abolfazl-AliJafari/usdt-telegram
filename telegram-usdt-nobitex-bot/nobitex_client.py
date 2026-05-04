"""Async Nobitex public orderbook client."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping

import aiohttp

logger = logging.getLogger(__name__)

DEFAULT_HEADERS: Mapping[str, str] = {
    "Accept": "application/json",
    "User-Agent": "TraderBot/TelegramUSDTPriceBot",
}


class NobitexAPIError(RuntimeError):
    """Raised when the Nobitex response is invalid or unsuccessful."""


@dataclass(frozen=True)
class NobitexTicker:
    """Parsed USDT/IRT (or other symbol) top-of-book snapshot."""

    symbol: str
    best_buy_price: int
    best_sell_price: int
    last_trade_price: int
    last_update_ms: int


def _to_int(value: object, field: str) -> int:
    if isinstance(value, bool):
        raise NobitexAPIError(f"Invalid type for {field}: bool")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value:  # NaN
            raise NobitexAPIError(f"Invalid float for {field}")
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise NobitexAPIError(f"Empty string for {field}")
        return int(float(text))
    raise NobitexAPIError(f"Unsupported type for {field}: {type(value).__name__}")


def _first_price(levels: object, side: str) -> int:
    if not isinstance(levels, list) or not levels:
        raise NobitexAPIError(f"{side} must be a non-empty list")
    first = levels[0]
    if not isinstance(first, (list, tuple)) or len(first) < 1:
        raise NobitexAPIError(f"{side}[0] must be [price, amount]")
    return _to_int(first[0], f"{side}[0][0]")


class NobitexClient:
    """Fetches and validates Nobitex v3 orderbook JSON."""

    def __init__(self, session: aiohttp.ClientSession, url_template: str) -> None:
        self._session = session
        self._url_template = url_template

    def _build_url(self, symbol: str) -> str:
        return self._url_template.format(symbol=symbol)

    async def fetch_orderbook(self, symbol: str) -> dict[str, Any]:
        url = self._build_url(symbol)
        try:
            async with self._session.get(url, headers=dict(DEFAULT_HEADERS)) as resp:
                if resp.status != 200:
                    text_snippet = (await resp.text())[:500]
                    raise NobitexAPIError(f"HTTP {resp.status} from Nobitex: {text_snippet}")
                try:
                    data: Any = await resp.json(content_type=None)
                except aiohttp.ContentTypeError as exc:
                    raise NobitexAPIError("Nobitex response is not valid JSON") from exc
                if not isinstance(data, dict):
                    raise NobitexAPIError("Nobitex response JSON is not an object")
                return data
        except aiohttp.ClientError as exc:
            logger.warning("Nobitex network error: %s", exc)
            raise NobitexAPIError(f"Nobitex network error: {exc}") from exc

    def parse_ticker(self, symbol: str, payload: Mapping[str, Any]) -> NobitexTicker:
        if payload.get("status") != "ok":
            raise NobitexAPIError(f"Nobitex status is not ok: {payload.get('status')!r}")

        asks = payload.get("asks")
        bids = payload.get("bids")
        best_sell = _first_price(asks, "asks")
        best_buy = _first_price(bids, "bids")

        if "lastTradePrice" not in payload:
            raise NobitexAPIError("Missing lastTradePrice")
        if "lastUpdate" not in payload:
            raise NobitexAPIError("Missing lastUpdate")

        last_trade = _to_int(payload.get("lastTradePrice"), "lastTradePrice")
        last_update = _to_int(payload.get("lastUpdate"), "lastUpdate")

        return NobitexTicker(
            symbol=symbol,
            best_buy_price=best_buy,
            best_sell_price=best_sell,
            last_trade_price=last_trade,
            last_update_ms=last_update,
        )

    async def fetch_ticker(self, symbol: str) -> NobitexTicker:
        raw = await self.fetch_orderbook(symbol)
        return self.parse_ticker(symbol, raw)
