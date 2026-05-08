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
from datetime import date, timedelta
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


def getNobitexPairHighLow24(stats_payload: Mapping[str, Any], pair: str) -> tuple[int | None, int | None]:
    stats = stats_payload.get("stats")
    if not isinstance(stats, dict):
        return None, None
    entry = stats.get(pair)
    if not isinstance(entry, dict):
        return None, None

    def _pick(*keys: str) -> int | None:
        for k in keys:
            if k not in entry:
                continue
            v = entry.get(k)
            if v is None:
                continue
            try:
                return int(float(str(v).strip()))
            except Exception:
                continue
        return None

    low = _pick("dayLow", "low", "lowest", "low24h", "low_24h")
    high = _pick("dayHigh", "high", "highest", "high24h", "high_24h")
    return low, high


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


async def fetchCoinGeckoMarkets(session: aiohttp.ClientSession, ids: list[str]) -> dict[str, dict[str, float]]:
    ids_param = ",".join(ids)
    url = f"https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&ids={ids_param}"

    async def _do() -> dict[str, dict[str, float]]:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status != 200:
                raise MarketDataError(f"CoinGecko markets HTTP {resp.status}")
            data: Any = await resp.json(content_type=None)
            if not isinstance(data, list):
                raise MarketDataError("CoinGecko markets JSON is not a list")
            out: dict[str, dict[str, float]] = {}
            for item in data:
                if not isinstance(item, dict):
                    continue
                asset_id = item.get("id")
                if not isinstance(asset_id, str):
                    continue
                try:
                    current = float(item["current_price"])
                except Exception:
                    continue
                low24 = item.get("low_24h")
                high24 = item.get("high_24h")
                out[asset_id] = {
                    "current": current,
                    "low_24h": float(low24) if low24 is not None else current,
                    "high_24h": float(high24) if high24 is not None else current,
                }
            return out

    return await _cached(f"coingecko_markets_usd:{ids_param}", 60, _do)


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


async def fetchFiatUsdHighLow24(session: aiohttp.ClientSession) -> dict[str, tuple[float, float]]:
    """Return per-currency (low, high) for EUR/USD and GBP/USD over the last 24h (daily granularity)."""
    today = date.today()
    start = today - timedelta(days=2)
    url = f"https://api.frankfurter.dev/v1/{start.isoformat()}..{today.isoformat()}?base=USD&symbols=EUR,GBP"

    async def _do() -> dict[str, tuple[float, float]]:
        async with session.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status != 200:
                raise MarketDataError(f"Frankfurter timeseries HTTP {resp.status}")
            data: Any = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise MarketDataError("Frankfurter timeseries JSON is not an object")
            rates = data.get("rates")
            if not isinstance(rates, dict):
                raise MarketDataError("Frankfurter timeseries missing rates object")

            eur_usd_values: list[float] = []
            gbp_usd_values: list[float] = []
            for _d, r in rates.items():
                if not isinstance(r, dict):
                    continue
                if "EUR" in r:
                    try:
                        eur_usd_values.append(1.0 / float(r["EUR"]))
                    except Exception:
                        pass
                if "GBP" in r:
                    try:
                        gbp_usd_values.append(1.0 / float(r["GBP"]))
                    except Exception:
                        pass
            out: dict[str, tuple[float, float]] = {}
            if eur_usd_values:
                out["EUR"] = (min(eur_usd_values), max(eur_usd_values))
            if gbp_usd_values:
                out["GBP"] = (min(gbp_usd_values), max(gbp_usd_values))
            return out

    return await _cached("frankfurter_usd_eur_gbp_24h", 300, _do)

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
    candidates: list[tuple[int, dict[str, Any]]] = []

    def _extract_price(market: dict[str, Any]) -> float | None:
        stats = market.get("stats") if isinstance(market.get("stats"), dict) else {}
        for field in ("lastPrice", "askPrice", "bidPrice"):
            val = stats.get(field)
            if val is None:
                continue
            try:
                return float(val)
            except Exception:
                continue
        return None

    for m in markets:
        sym = str(m.get("symbol") or m.get("key") or m.get("name") or "").upper()
        if sym in wanted:
            candidates.append((0, m))

    # Fuzzy fallback: Wallex sometimes changes symbol naming; try substring matches.
    if not candidates:
        needles = {s.upper() for s in symbols}
        for m in markets:
            sym = str(m.get("symbol") or m.get("key") or m.get("name") or "").upper()
            if not sym:
                continue
            for needle in needles:
                if needle in sym:
                    candidates.append((1, m))
                    break

    # Try candidates in priority order: exact match then fuzzy match.
    for _, m in sorted(candidates, key=lambda x: x[0]):
        price = _extract_price(m)
        if price is not None:
            return price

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
    usdt_toman_low24: int | None = None
    usdt_toman_high24: int | None = None
    eur_toman: int | None = None
    eur_toman_low24: int | None = None
    eur_toman_high24: int | None = None
    gbp_toman: int | None = None
    gbp_toman_low24: int | None = None
    gbp_toman_high24: int | None = None

    gold_ounce_usd: float | None = None
    gold_ounce_usd_low24: float | None = None
    gold_ounce_usd_high24: float | None = None
    gold_gram_18k_toman: int | None = None
    gold_gram_18k_toman_low24: int | None = None
    gold_gram_18k_toman_high24: int | None = None
    btc_usd: float | None = None
    btc_usd_low24: float | None = None
    btc_usd_high24: float | None = None
    eth_usd: float | None = None
    eth_usd_low24: float | None = None
    eth_usd_high24: float | None = None

    # EUR/GBP in Toman requires USD->Rial proxy.
    try:
        eur_usd, gbp_usd = await fetchFiatUsdRates(session)
        if usdt_rls is not None:
            eur_toman = _rls_to_toman(int(round(eur_usd * usdt_rls)))
            gbp_toman = _rls_to_toman(int(round(gbp_usd * usdt_rls)))
    except Exception as exc:
        logger.warning("Failed to fetch/compute EUR/GBP in Toman: %s", exc)

    # Fiat 24h high/low (daily granularity from Frankfurter)
    try:
        bands = await fetchFiatUsdHighLow24(session)
        if usdt_rls is not None:
            if "EUR" in bands:
                lo, hi = bands["EUR"]
                eur_toman_low24 = _rls_to_toman(lo * float(usdt_rls))
                eur_toman_high24 = _rls_to_toman(hi * float(usdt_rls))
            if "GBP" in bands:
                lo, hi = bands["GBP"]
                gbp_toman_low24 = _rls_to_toman(lo * float(usdt_rls))
                gbp_toman_high24 = _rls_to_toman(hi * float(usdt_rls))
    except Exception as exc:
        logger.warning("Failed to fetch fiat 24h bands: %s", exc)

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

    # USDT 24h bands from Nobitex (if present)
    try:
        if usdt_rls is not None:
            low_rls, high_rls = getNobitexPairHighLow24(stats, "usdt-rls")
            if low_rls is not None:
                usdt_toman_low24 = _rls_to_toman(low_rls)
            if high_rls is not None:
                usdt_toman_high24 = _rls_to_toman(high_rls)
    except Exception:
        pass

    # Gold + crypto 24h bands from CoinGecko markets
    try:
        cg_m = await fetchCoinGeckoMarkets(session, ["bitcoin", "ethereum", "tether-gold", "pax-gold"])
        if "bitcoin" in cg_m:
            btc_usd_low24 = cg_m["bitcoin"]["low_24h"]
            btc_usd_high24 = cg_m["bitcoin"]["high_24h"]
        if "ethereum" in cg_m:
            eth_usd_low24 = cg_m["ethereum"]["low_24h"]
            eth_usd_high24 = cg_m["ethereum"]["high_24h"]

        # Gold (prefer tether-gold, else pax-gold)
        if "tether-gold" in cg_m:
            gold_ounce_usd_low24 = cg_m["tether-gold"]["low_24h"]
            gold_ounce_usd_high24 = cg_m["tether-gold"]["high_24h"]
        elif "pax-gold" in cg_m:
            gold_ounce_usd_low24 = cg_m["pax-gold"]["low_24h"]
            gold_ounce_usd_high24 = cg_m["pax-gold"]["high_24h"]
    except Exception as exc:
        logger.warning("Failed to fetch CoinGecko 24h bands: %s", exc)

    # Gold gram 18k in Toman (derived)
    try:
        if gold_ounce_usd is not None and usdt_rls is not None:
            gram_24k_usd = float(gold_ounce_usd) / TROY_OUNCE_GRAMS
            gram_18k_usd = gram_24k_usd * 0.75
            gold_gram_18k_toman = _rls_to_toman(gram_18k_usd * float(usdt_rls))
    except Exception as exc:
        logger.warning("Failed to compute gold gram 18k: %s", exc)

    # Gold gram 18k 24h low/high (derived from ounce 24h low/high)
    try:
        if gold_ounce_usd_low24 is not None and usdt_rls is not None:
            lo_gram_24k_usd = float(gold_ounce_usd_low24) / TROY_OUNCE_GRAMS
            lo_gram_18k_usd = lo_gram_24k_usd * 0.75
            gold_gram_18k_toman_low24 = _rls_to_toman(lo_gram_18k_usd * float(usdt_rls))
        if gold_ounce_usd_high24 is not None and usdt_rls is not None:
            hi_gram_24k_usd = float(gold_ounce_usd_high24) / TROY_OUNCE_GRAMS
            hi_gram_18k_usd = hi_gram_24k_usd * 0.75
            gold_gram_18k_toman_high24 = _rls_to_toman(hi_gram_18k_usd * float(usdt_rls))
    except Exception:
        pass

    # CoinGecko crypto (USD only)
    try:
        cg = await fetchCoinGeckoPrices(session, ["bitcoin", "ethereum"])
        btc_usd = cg.get("bitcoin")
        eth_usd = cg.get("ethereum")
    except Exception as exc:
        logger.warning("Failed to fetch CoinGecko crypto: %s", exc)

    return CurrentPrices(
        usdt_toman=usdt_toman,
        usdt_toman_low24=usdt_toman_low24,
        usdt_toman_high24=usdt_toman_high24,
        eur_toman=eur_toman,
        eur_toman_low24=eur_toman_low24,
        eur_toman_high24=eur_toman_high24,
        gbp_toman=gbp_toman,
        gbp_toman_low24=gbp_toman_low24,
        gbp_toman_high24=gbp_toman_high24,
        gold_ounce_usd=gold_ounce_usd,
        gold_ounce_usd_low24=gold_ounce_usd_low24,
        gold_ounce_usd_high24=gold_ounce_usd_high24,
        gold_gram_18k_toman=gold_gram_18k_toman,
        gold_gram_18k_toman_low24=gold_gram_18k_toman_low24,
        gold_gram_18k_toman_high24=gold_gram_18k_toman_high24,
        btc_usd=btc_usd,
        btc_usd_low24=btc_usd_low24,
        btc_usd_high24=btc_usd_high24,
        eth_usd=eth_usd,
        eth_usd_low24=eth_usd_low24,
        eth_usd_high24=eth_usd_high24,
    )

