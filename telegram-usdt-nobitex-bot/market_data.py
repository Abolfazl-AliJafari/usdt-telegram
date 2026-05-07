"""Market data fetchers for Telegram market report.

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
from typing import Any, Callable, Coroutine, Mapping, Sequence

import aiohttp

from formatter import CurrentPrices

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

async def fetchWallexMarkets(session: aiohttp.ClientSession) -> Any:
    url = "https://api.wallex.ir/v1/markets"

    async def _do() -> Any:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status != 200:
                raise MarketDataError(f"Wallex markets HTTP {resp.status}")
            return await resp.json(content_type=None)

    return await _cached("wallex_markets", 30, _do)


def _iter_wallex_markets(payload: Any) -> list[dict[str, Any]]:
    # Wallex shapes can vary. Handle common cases:
    # - {"result": {"SYMBOL": {...}, ...}}
    # - {"result": [{...}, {...}]}
    # - {"markets": [...]}
    if isinstance(payload, dict):
        if "result" in payload:
            result = payload["result"]
            if isinstance(result, dict):
                markets: list[dict[str, Any]] = []
                for sym, obj in result.items():
                    if isinstance(obj, dict):
                        o = dict(obj)
                        o.setdefault("symbol", sym)
                        markets.append(o)
                return markets
            if isinstance(result, list):
                return [m for m in result if isinstance(m, dict)]
        for key in ("markets", "data"):
            if key in payload and isinstance(payload[key], list):
                return [m for m in payload[key] if isinstance(m, dict)]
    if isinstance(payload, list):
        return [m for m in payload if isinstance(m, dict)]
    return []


def getWallexMarketPrice(markets_payload: Any, symbols: Sequence[str]) -> float:
    markets = _iter_wallex_markets(markets_payload)
    wanted = {s.upper(): s for s in symbols}
    for m in markets:
        sym = str(m.get("symbol") or m.get("key") or m.get("name") or "").upper()
        if sym not in wanted:
            continue
        stats = m.get("stats") if isinstance(m.get("stats"), dict) else {}
        for field in ("lastPrice", "askPrice", "bidPrice"):
            val = stats.get(field)
            if val is None:
                continue
            try:
                return float(val)
            except Exception:
                continue
    raise MarketDataError(f"Wallex symbols not found or no price: {list(symbols)}")


async def build_current_prices(session: aiohttp.ClientSession) -> CurrentPrices:
    # USDT/RLS (Rial) is the base conversion proxy for USD->Rial.
    usdt_rls: int | None = None
    try:
        stats = await fetchNobitexStats(session)
        usdt_rls = getNobitexPairPrice(stats, "usdt-rls")
    except Exception as exc:
        logger.error("Failed to fetch USDT/RLS from Nobitex stats: %s", exc)

    def _rls_to_toman(rls: float) -> int:
        return int(round(float(rls) / 10.0))

    usdt_toman: int | None = _rls_to_toman(usdt_rls) if usdt_rls is not None else None
    eur_toman: int | None = None
    gbp_toman: int | None = None

    gold_ounce_usd: float | None = None
    gold_gram_18k_toman: int | None = None

    silver_ounce_usd: float | None = None
    silver_ounce_toman: int | None = None

    oil_usd: float | None = None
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

    # Wallex markets (gold/silver/oil preferred)
    wallex_payload: Any | None = None
    try:
        wallex_payload = await fetchWallexMarkets(session)
    except Exception as exc:
        logger.warning("Failed to fetch Wallex markets: %s", exc)

    # Gold ounce USD: Wallex XAUTUSDT/PAXGUSDT -> Nobitex xaut-usdt/paxg-usdt -> CoinGecko
    if wallex_payload is not None:
        try:
            gold_ounce_usd = getWallexMarketPrice(wallex_payload, ["XAUTUSDT", "PAXGUSDT"])
        except Exception:
            gold_ounce_usd = None
    if gold_ounce_usd is None:
        try:
            if usdt_rls is not None:
                # These pairs are priced in USDT (≈ USD). Try XAUT first, then PAXG.
                try:
                    gold_ounce_usd = float(getNobitexPairPrice(stats, "xaut-usdt"))
                except Exception:
                    gold_ounce_usd = float(getNobitexPairPrice(stats, "paxg-usdt"))
        except Exception:
            gold_ounce_usd = None
    if gold_ounce_usd is None:
        try:
            cg_gold = await fetchCoinGeckoPrices(session, ["tether-gold", "pax-gold"])
            if "tether-gold" in cg_gold:
                gold_ounce_usd = cg_gold["tether-gold"]
            elif "pax-gold" in cg_gold:
                gold_ounce_usd = cg_gold["pax-gold"]
        except Exception:
            gold_ounce_usd = None

    # Gold gram 18k in Toman (derived)
    try:
        if gold_ounce_usd is not None and usdt_rls is not None:
            gram_24k_usd = float(gold_ounce_usd) / TROY_OUNCE_GRAMS
            gram_18k_usd = gram_24k_usd * 0.75
            gold_gram_18k_toman = _rls_to_toman(gram_18k_usd * float(usdt_rls))
    except Exception as exc:
        logger.warning("Failed to compute gold gram 18k: %s", exc)

    # Silver ounce USD and Toman: Wallex only
    try:
        if wallex_payload is not None:
            silver_ounce_usd = getWallexMarketPrice(
                wallex_payload, ["SLVONUSDT", "SLVON", "XAGUSDT", "SILVERUSDT", "KAGUSDT"]
            )
    except Exception as exc:
        logger.warning("Failed to fetch silver USD from Wallex: %s", exc)

    try:
        if wallex_payload is not None:
            silver_ounce_toman = int(
                round(
                    getWallexMarketPrice(
                        wallex_payload, ["SLVONTMN", "XAGTMN", "SILVERTMN", "KAGTMN"]
                    )
                )
            )
    except Exception:
        silver_ounce_toman = None
        # If only USD is available, optionally convert using USDT/RLS
        try:
            if silver_ounce_usd is not None and usdt_rls is not None:
                silver_ounce_toman = _rls_to_toman(float(silver_ounce_usd) * float(usdt_rls))
        except Exception:
            silver_ounce_toman = None

    # Digital oil certificate from Wallex (USD)
    try:
        if wallex_payload is not None:
            oil_usd = getWallexMarketPrice(wallex_payload, ["USOONUSDT", "USOON"])
    except Exception as exc:
        logger.warning("Failed to fetch digital oil certificate from Wallex: %s", exc)

    # CoinGecko crypto (USD only)
    try:
        cg = await fetchCoinGeckoPrices(session, ["bitcoin", "ethereum"])
        btc_usd = cg.get("bitcoin")
        eth_usd = cg.get("ethereum")
    except Exception as exc:
        logger.warning("Failed to fetch CoinGecko crypto: %s", exc)

    return CurrentPrices(
        usdt_toman=usdt_toman,
        eur_toman=eur_toman,
        gbp_toman=gbp_toman,
        gold_ounce_usd=gold_ounce_usd,
        gold_gram_18k_toman=gold_gram_18k_toman,
        silver_ounce_usd=silver_ounce_usd,
        silver_ounce_toman=silver_ounce_toman,
        oil_usd=oil_usd,
        btc_usd=btc_usd,
        eth_usd=eth_usd,
    )

