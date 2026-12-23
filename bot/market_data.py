"""External crypto market data client (Binance Vision primary + Gate.io / Hyperliquid fallback)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .config import (
    BINANCE_TO_SYMBOL,
    BINANCE_VISION_URL,
    GATE_API_URL,
    HYPERLIQUID_API_URL,
    SYMBOL_TO_BINANCE,
)

USER_AGENT = "GarudaAlphaQuant/1.0"
MAX_KLINE_STALE_MS = 15 * 60 * 1000  # Reject delisted/frozen pairs (> 15m stale)


@dataclass(frozen=True)
class Candle:
    """OHLCV 1-minute or 5-minute candle."""

    open_time_ms: int
    open: float
    high: float
    low: float
    close: float
    quote_volume_usd: float


def _http_get_json(url: str, timeout: float = 15.0) -> Any:
    req = Request(
        url,
        method="GET",
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 15.0) -> Any:
    data = json.dumps(payload).encode("utf-8")
    req = Request(
        url,
        data=data,
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class MarketDataClient:
    """Fetches real-time quotes and historical klines from resilient public endpoints."""

    def __init__(
        self,
        binance_url: str = BINANCE_VISION_URL,
        gate_url: str = GATE_API_URL,
        hyperliquid_url: str = HYPERLIQUID_API_URL,
    ) -> None:
        self.binance_url = binance_url.rstrip("/")
        self.gate_url = gate_url.rstrip("/")
        self.hyperliquid_url = hyperliquid_url.rstrip("/")

    def fetch_batch_prices(self, symbols: tuple[str, ...] | list[str]) -> dict[str, float]:
        """Fetch latest prices via Binance Vision batch ticker + Hyperliquid/Gate fallback for non-Binance symbols."""
        binance_syms = [SYMBOL_TO_BINANCE[s] for s in symbols if s in SYMBOL_TO_BINANCE]
        out: dict[str, float] = {}
        if binance_syms:
            try:
                encoded = quote(json.dumps(binance_syms, separators=(",", ":")))
                url = f"{self.binance_url}/api/v3/ticker/price?symbols={encoded}"
                rows = _http_get_json(url)
                if isinstance(rows, list):
                    for row in rows:
                        bsym = str(row.get("symbol", ""))
                        sym = BINANCE_TO_SYMBOL.get(bsym)
                        if sym:
                            price = float(row.get("price", 0.0))
                            if price > 0.0:
                                out[sym] = price
            except (HTTPError, URLError, ValueError, TimeoutError):
                pass

        missing = [s for s in symbols if s not in out]
        if missing:
            fb = self._fetch_fallback_prices(missing)
            out.update(fb)
        return out

    def _fetch_fallback_prices(self, symbols: tuple[str, ...] | list[str]) -> dict[str, float]:
        """Fallback to Hyperliquid allMids, then Gate.io spot tickers."""
        out: dict[str, float] = {}
        try:
            mids = _http_post_json(f"{self.hyperliquid_url}/info", {"type": "allMids"})
            if isinstance(mids, dict):
                for sym in symbols:
                    base = sym.split("-")[0]
                    raw = mids.get(base)
                    if raw is not None:
                        px = float(raw)
                        if px > 0.0:
                            out[sym] = px
                if len(out) >= len(symbols) // 2:
                    return out
        except (HTTPError, URLError, ValueError, TimeoutError):
            pass

        for sym in symbols:
            if sym in out:
                continue
            pair = sym.replace("-", "_")
            pair_usdt = f"{sym.split('-')[0]}_USDT"
            try:
                rows = _http_get_json(f"{self.gate_url}/api/v4/spot/tickers?currency_pair={pair_usdt}")
                if isinstance(rows, list) and rows:
                    px = float(rows[0].get("last", 0.0))
                    if px > 0.0:
                        out[sym] = px
            except (HTTPError, URLError, ValueError, TimeoutError):
                continue
        return out

    def fetch_klines_1m(self, symbol: str, limit: int = 800) -> list[Candle]:
        """Fetch 1-minute klines from Binance Vision, falling back to Gate.io 1m candlesticks."""
        bsym = SYMBOL_TO_BINANCE.get(symbol)
        now_ms = int(time.time() * 1000)
        if bsym:
            try:
                url = f"{self.binance_url}/api/v3/klines?symbol={bsym}&interval=1m&limit={min(1000, max(10, limit))}"
                rows = _http_get_json(url)
                if isinstance(rows, list) and rows:
                    candles = [
                        Candle(
                            open_time_ms=int(r[0]),
                            open=float(r[1]),
                            high=float(r[2]),
                            low=float(r[3]),
                            close=float(r[4]),
                            quote_volume_usd=float(r[7]),
                        )
                        for r in rows
                    ]
                    if (now_ms - candles[-1].open_time_ms) <= MAX_KLINE_STALE_MS:
                        return candles
            except (HTTPError, URLError, ValueError, TimeoutError):
                pass

        # Fallback: Gate.io candlesticks [ts_sec, quote_vol, close, high, low, open, base_vol]
        pair_usdt = f"{symbol.split('-')[0]}_USDT"
        try:
            url = f"{self.gate_url}/api/v4/spot/candlesticks?currency_pair={pair_usdt}&interval=1m&limit={min(1000, max(10, limit))}"
            rows = _http_get_json(url)
            if isinstance(rows, list) and rows:
                candles = []
                for r in rows:
                    candles.append(
                        Candle(
                            open_time_ms=int(float(r[0]) * 1000),
                            open=float(r[5]),
                            high=float(r[3]),
                            low=float(r[4]),
                            close=float(r[2]),
                            quote_volume_usd=float(r[1]),
                        )
                    )
                candles.sort(key=lambda c: c.open_time_ms)
                if (now_ms - candles[-1].open_time_ms) <= MAX_KLINE_STALE_MS:
                    return candles
        except (HTTPError, URLError, ValueError, TimeoutError):
            pass
        return []
