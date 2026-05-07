"""Market data fetchers for Telegram price message.

Design goals:
- One shared aiohttp session
- Per-source failures do not crash the bot
- Short TTL caching to reduce repeated external calls
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Coroutine, Mapping

import aiohttp

from formatter import MultiPrices

logger = logging.getLogger(__name__)

TROY_OUNCE_GRAMS = 31.1034768


class MarketDataError(RuntimeError):
    pass


_CACHE: dict[str, tuple[float, Any]] = {}
_LOCKS: dict[str, asyncio.Lock] = {}


def _lock_for(key: str) -> asyncio.Lock:
    lock = _LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[key] = lock
    return lock


async def _cached(
    key: str,
    ttl_seconds: int,
    factory: Callable[[], Coroutine[Any, Any, Any]],
) -> Any:
    now = time.time()
    hit = _CACHE.get(key)
    if hit is not None:
        expires_at, value = hit
        if now < expires_at:
            return value

    lock = _lock_for(key)
    async with lock:
        now = time.time()
        hit = _CACHE.get(key)
        if hit is not None:
            expires_at, value = hit
            if now < expires_at:
                return value
        value = await factory()
        _CACHE[key] = (now + ttl_seconds, value)
        return value


async def fetchNobitexStats(session: aiohttp.ClientSession) -> dict[str, Any]:
    url = "https://apiv2.nobitex.ir/market/stats"

    async def _do() -> dict[str, Any]:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status != 200:
                raise MarketDataError(f"Nobitex stats HTTP {resp.status}")
            data: Any = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise MarketDataError("Nobitex stats JSON is not an object")
            return data

    return await _cached("nobitex_stats", 30, _do)


def getNobitexPairPrice(stats_payload: Mapping[str, Any], pair: str) -> int:
    # Expected shape (based on Nobitex): { "stats": { "usdt-rls": {...} } }
    stats = stats_payload.get("stats")
    if not isinstance(stats, dict):
        raise MarketDataError("Nobitex stats missing 'stats' object")
    entry = stats.get(pair)
    if not isinstance(entry, dict):
        raise MarketDataError(f"Nobitex stats missing pair {pair!r}")

    for field in ("latest", "bestSell", "bestBuy"):
        value = entry.get(field)
        if value is None:
            continue
        try:
            # Nobitex often returns numeric strings.
            return int(float(str(value).strip()))
        except Exception:
            continue

    raise MarketDataError(f"Nobitex pair {pair!r} has no usable price fields")


async def fetchCoinGeckoPrices(session: aiohttp.ClientSession, ids: list[str]) -> dict[str, float]:
    ids_param = ",".join(ids)
    url = (
        "https://api.coingecko.com/api/v3/simple/price"
        f"?ids={ids_param}&vs_currencies=usd"
    )

    async def _do() -> dict[str, float]:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status != 200:
                raise MarketDataError(f"CoinGecko HTTP {resp.status}")
            data: Any = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise MarketDataError("CoinGecko JSON is not an object")
            out: dict[str, float] = {}
            for asset_id in ids:
                node = data.get(asset_id)
                if isinstance(node, dict) and "usd" in node:
                    try:
                        out[asset_id] = float(node["usd"])
                    except Exception:
                        continue
            return out

    return await _cached(f"coingecko_usd:{ids_param}", 60, _do)


async def fetchEurUsdRate(session: aiohttp.ClientSession) -> float:
    url = "https://api.frankfurter.dev/v1/latest?base=EUR&symbols=USD"

    async def _do() -> float:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status != 200:
                raise MarketDataError(f"Frankfurter HTTP {resp.status}")
            data: Any = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise MarketDataError("Frankfurter JSON is not an object")
            rates = data.get("rates")
            if not isinstance(rates, dict) or "USD" not in rates:
                raise MarketDataError("Frankfurter missing rates.USD")
            return float(rates["USD"])

    return await _cached("frankfurter_eur_usd", 300, _do)


async def fetchFiatUsdRates(session: aiohttp.ClientSession) -> tuple[float, float]:
    """Return (EUR_USD, GBP_USD) using one Frankfurter call."""
    url = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=EUR,GBP"

    async def _do() -> tuple[float, float]:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status != 200:
                raise MarketDataError(f"Frankfurter HTTP {resp.status}")
            data: Any = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise MarketDataError("Frankfurter JSON is not an object")
            rates = data.get("rates")
            if not isinstance(rates, dict):
                raise MarketDataError("Frankfurter missing rates object")
            eur = rates.get("EUR")
            gbp = rates.get("GBP")
            if eur is None or gbp is None:
                raise MarketDataError("Frankfurter missing EUR/GBP rates")
            # base=USD returns USD->EUR, USD->GBP; invert to get EUR/USD and GBP/USD.
            eur_usd = 1.0 / float(eur)
            gbp_usd = 1.0 / float(gbp)
            return eur_usd, gbp_usd

    return await _cached("frankfurter_usd_eur_gbp", 300, _do)


async def fetchGoldPrice(session: aiohttp.ClientSession) -> float:
    prices = await fetchCoinGeckoPrices(session, ["tether-gold"])
    if "tether-gold" not in prices:
        raise MarketDataError("CoinGecko missing tether-gold usd")
    return float(prices["tether-gold"])


async def fetchSilverPrice(session: aiohttp.ClientSession) -> float | None:
    """Return silver (XAG) troy ounce price in USD if a configured provider exists."""
    api_key = (
        os.getenv("METALS_API_KEY", "").strip()
        or os.getenv("SILVER_API_KEY", "").strip()
        or os.getenv("GOLD_API_KEY", "").strip()
        or ""
    ).strip()
    if not api_key:
        return None

    # metals-api.com provides XAG/USD in quotes via base=USD&symbols=XAG
    # (We keep it minimal and optional; if this fails we show ناموجود.)
    url = f"https://metals-api.com/api/latest?access_key={api_key}&base=USD&symbols=XAG"

    async def _do() -> float | None:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status != 200:
                raise MarketDataError(f"Metals API HTTP {resp.status}")
            data: Any = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise MarketDataError("Metals API JSON is not an object")
            rates = data.get("rates")
            if not isinstance(rates, dict) or "XAG" not in rates:
                raise MarketDataError("Metals API missing rates.XAG")
            # With base=USD, XAG is USD->XAG, so USD per XAG = 1 / rate.
            xag = float(rates["XAG"])
            if xag == 0:
                raise MarketDataError("Metals API invalid XAG rate")
            return 1.0 / xag

    return await _cached("metals_xag_usd_per_oz", 300, _do)


@dataclass(frozen=True)
class OilPrice:
    brent_usd: float


async def _fetch_oilpriceapi_brent(session: aiohttp.ClientSession, api_key: str) -> OilPrice:
    # Provider: OilPriceAPI (token-based). Exact response shapes vary by plan.
    url = "https://api.oilpriceapi.com/v1/prices/latest"
    headers = {"Authorization": f"Token {api_key}", "Accept": "application/json"}
    async with session.get(url, headers=headers) as resp:
        if resp.status != 200:
            raise MarketDataError(f"OilPriceAPI HTTP {resp.status}")
        data: Any = await resp.json(content_type=None)
        if not isinstance(data, dict):
            raise MarketDataError("OilPriceAPI JSON is not an object")
        # Try a few common shapes.
        price = None
        if isinstance(data.get("data"), dict):
            price = data["data"].get("price")
        if price is None:
            price = data.get("price")
        if price is None:
            raise MarketDataError("OilPriceAPI missing price field")
        return OilPrice(brent_usd=float(price))


async def _fetch_apininjas_brent(session: aiohttp.ClientSession, api_key: str) -> OilPrice:
    raise NotImplementedError("API Ninjas oil provider is disabled by project requirements.")


async def fetchOilPrice(session: aiohttp.ClientSession) -> OilPrice | None:
    api_key = (os.getenv("OIL_PRICE_API_KEY", "").strip() or None)
    if not api_key:
        return None

    async def _do() -> OilPrice | None:
        return await _fetch_oilpriceapi_brent(session, api_key)

    return await _cached("oil_brent_usd", 300, _do)


async def build_multi_prices(session: aiohttp.ClientSession) -> MultiPrices:
    # USDT/RLS (Rial) is the base conversion proxy for USD->Rial.
    usdt_rls: int | None = None
    try:
        stats = await fetchNobitexStats(session)
        usdt_rls = getNobitexPairPrice(stats, "usdt-rls")
    except Exception as exc:
        logger.error("Failed to fetch USDT/RLS from Nobitex stats: %s", exc)

    def _rls_to_toman(rls: int) -> int:
        return int(round(rls / 10))

    usdt_toman: int | None = _rls_to_toman(usdt_rls) if usdt_rls is not None else None
    eur_toman: int | None = None
    gbp_toman: int | None = None

    gold_ounce_usd: float | None = None
    gold_toman: int | None = None

    silver_ounce_usd: float | None = None
    silver_gram_toman: int | None = None

    brent_usd: float | None = None
    brent_toman: int | None = None
    btc_usd: float | None = None
    eth_usd: float | None = None

    # EUR/GBP in Toman requires USD->Rial proxy.
    try:
        eur_usd, gbp_usd = await fetchFiatUsdRates(session)
        if usdt_rls is not None:
            eur_toman = _rls_to_toman(int(round(eur_usd * usdt_rls)))
            gbp_toman = _rls_to_toman(int(round(gbp_usd * usdt_rls)))
    except Exception as exc:
        logger.warning("Failed to fetch/compute EUR/GBP in Toman: %s", exc)

    # Gold (USD per ounce via XAUT)
    try:
        gold_ounce_usd = await fetchGoldPrice(session)
        if usdt_rls is not None and gold_ounce_usd is not None:
            gold_toman = _rls_to_toman(int(round(gold_ounce_usd * usdt_rls)))
    except Exception as exc:
        logger.warning("Failed to fetch/compute gold: %s", exc)

    # Silver (optional, only if a metals API key exists)
    try:
        silver_ounce_usd = await fetchSilverPrice(session)
        if silver_ounce_usd is not None and usdt_rls is not None:
            silver_gram_usd = silver_ounce_usd / TROY_OUNCE_GRAMS
            silver_gram_toman = _rls_to_toman(int(round(silver_gram_usd * usdt_rls)))
    except Exception as exc:
        logger.warning("Failed to fetch/compute silver: %s", exc)

    # CoinGecko crypto (USD only)
    try:
        cg = await fetchCoinGeckoPrices(session, ["bitcoin", "ethereum"])
        btc_usd = cg.get("bitcoin")
        eth_usd = cg.get("ethereum")
    except Exception as exc:
        logger.warning("Failed to fetch CoinGecko crypto: %s", exc)

    # Oil (optional)
    try:
        oil = await fetchOilPrice(session)
        if oil is not None:
            brent_usd = oil.brent_usd
            if usdt_rls is not None and brent_usd is not None:
                brent_toman = _rls_to_toman(int(round(brent_usd * usdt_rls)))
    except Exception as exc:
        logger.warning("Failed to fetch oil price: %s", exc)

    return MultiPrices(
        usdt_toman=usdt_toman,
        eur_toman=eur_toman,
        gbp_toman=gbp_toman,
        gold_ounce_usd=gold_ounce_usd,
        gold_toman=gold_toman,
        silver_ounce_usd=silver_ounce_usd,
        silver_gram_toman=silver_gram_toman,
        brent_usd=brent_usd,
        brent_toman=brent_toman,
        btc_usd=btc_usd,
        eth_usd=eth_usd,
    )

