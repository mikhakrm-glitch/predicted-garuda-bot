"""HTTP client for predicted.gg live paper trading with retry, slicing, and mf1 tagging."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
import json
import math
import re
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import PREDICTED_DEFAULT_URL

TAG_RE = re.compile(r"^mf1\.[0-9a-f]{8}\.[1-9][0-9]*$")
USER_AGENT = "GarudaAlphaQuant/1.0"


class VolumeCapError(RuntimeError):
    """Raised when predicted.gg refuses an order due to 1-minute Kraken volume_cap."""

    def __init__(self, message: str, max_qty: float | None = None) -> None:
        super().__init__(message)
        self.max_qty = max_qty


class QtyIncrementError(RuntimeError):
    """Raised when predicted.gg refuses a sell order due to symbol qty_increment."""

    def __init__(self, message: str, increment: float | None = None) -> None:
        super().__init__(message)
        self.increment = increment


@dataclass(frozen=True)
class PositionSnapshot:
    """Open position on predicted.gg."""

    symbol: str
    qty: float
    avg_entry_price: float
    mark_price: float | None = None


@dataclass(frozen=True)
class AccountSnapshot:
    """Account balances and equity on predicted.gg."""

    equity: float
    cash: float
    buying_power: float
    seq: int


def make_client_order_id(commit8: str, seq: int) -> str:
    """Format and validate a race order client_order_id as mf1.<commit8>.<n>."""
    cid = f"mf1.{commit8.lower()}.{seq}"
    if not TAG_RE.match(cid):
        raise ValueError(f"Invalid tagged client_order_id: {cid!r}")
    return cid


def split_notional_slices(total_notional: float, max_slice_notional: float, min_slice_notional: float = 10.0) -> list[float]:
    """Split an order notional into chunks strictly <= max_slice_notional (25% equity cap)."""
    if total_notional <= 0.0 or max_slice_notional <= 0.0:
        return []
    if total_notional <= max_slice_notional:
        return [round(total_notional, 2)] if total_notional >= min_slice_notional else []
    count = math.ceil(total_notional / max_slice_notional)
    base = round(total_notional / count, 2)
    slices = [base] * count
    diff = round(total_notional - sum(slices), 2)
    if slices:
        slices[-1] = round(slices[-1] + diff, 2)
    return [s for s in slices if s >= min_slice_notional]


def quantize_qty(qty: float, qty_increment: float = 1e-8) -> float:
    """Round quantity down cleanly to an exact integer multiple of qty_increment."""
    if qty <= 0.0:
        return 0.0
    step = Decimal(str(qty_increment if qty_increment > 0.0 else 1e-8))
    q_dec = Decimal(str(qty))
    steps = (q_dec / step).to_integral_value(rounding=ROUND_DOWN)
    out = float(steps * step)
    return out if out > 0.0 else 0.0


def split_qty_slices(
    total_qty: float,
    price: float,
    max_slice_notional: float,
    qty_increment: float = 1e-8,
) -> list[float]:
    """Split a sell quantity into increment-aligned chunks whose notional <= max_slice_notional."""
    aligned_total = quantize_qty(total_qty, qty_increment)
    if aligned_total <= 0.0 or price <= 0.0 or max_slice_notional <= 0.0:
        return []
    total_notional = aligned_total * price
    if total_notional <= max_slice_notional:
        return [aligned_total]
    step = Decimal(str(qty_increment if qty_increment > 0.0 else 1e-8))
    tot_dec = Decimal(str(aligned_total))
    count = math.ceil(total_notional / max_slice_notional)
    chunk_dec = ((tot_dec / Decimal(count)) / step).to_integral_value(rounding=ROUND_DOWN) * step
    if chunk_dec <= 0:
        return [aligned_total]
    slices_dec = [chunk_dec] * (count - 1)
    rem_dec = tot_dec - sum(slices_dec)
    if rem_dec > 0:
        # Ensure remainder is strictly a multiple of step too
        rem_dec = (rem_dec / step).to_integral_value(rounding=ROUND_DOWN) * step
        if rem_dec > 0:
            slices_dec.append(rem_dec)
    return [float(s) for s in slices_dec if s > 0]


class PredictedClient:
    """Thread-safe REST client for https://api.predicted.gg."""

    def __init__(self, api_key: str, base_url: str = PREDICTED_DEFAULT_URL) -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        retries: int = 3,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if payload is not None:
            headers["Content-Type"] = "application/json"

        last_err: Exception | None = None
        for attempt in range(retries):
            req = Request(url, data=data, method=method, headers=headers)
            try:
                with urlopen(req, timeout=25) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 422:
                    try:
                        err_doc = json.loads(body)
                        details = err_doc.get("details") if isinstance(err_doc, dict) else None
                        if isinstance(details, dict) and details.get("reason") == "volume_cap":
                            raw_max = details.get("max_qty")
                            max_qty = float(raw_max) if raw_max is not None else None
                            raise VolumeCapError(f"HTTP 422 {path}: {body[:400]}", max_qty=max_qty) from exc
                        if isinstance(details, dict) and details.get("reason") == "qty_increment":
                            raw_inc = details.get("increment")
                            inc = float(raw_inc) if raw_inc is not None else None
                            raise QtyIncrementError(f"HTTP 422 {path}: {body[:400]}", increment=inc) from exc
                    except ValueError:
                        pass
                if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < retries:
                    time.sleep(1.0 * (attempt + 1))
                    last_err = RuntimeError(f"HTTP {exc.code} {path}: {body[:300]}")
                    continue
                raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc
            except (URLError, TimeoutError) as exc:
                if attempt + 1 < retries:
                    time.sleep(1.0 * (attempt + 1))
                    last_err = exc
                    continue
                raise RuntimeError(f"Network error {path}: {exc}") from exc
        raise RuntimeError(f"Failed request {path}: {last_err}")

    def get_account(self) -> AccountSnapshot:
        doc = self.request_json("GET", "/v1/account")
        return AccountSnapshot(
            equity=float(doc.get("equity") or 0.0),
            cash=float(doc.get("cash") or 0.0),
            buying_power=float(doc.get("buying_power") or 0.0),
            seq=int(doc.get("seq") or 0),
        )

    def get_positions(self) -> dict[str, PositionSnapshot]:
        doc = self.request_json("GET", "/v1/positions")
        out: dict[str, PositionSnapshot] = {}
        for item in doc.get("items", []):
            sym = str(item.get("symbol", ""))
            qty = float(item.get("qty") or 0.0)
            if not sym or abs(qty) <= 0.0:
                continue
            raw_mark = item.get("mark_price")
            out[sym] = PositionSnapshot(
                symbol=sym,
                qty=qty,
                avg_entry_price=float(item.get("avg_cost") or item.get("avg_entry_price") or 0.0),
                mark_price=float(raw_mark) if raw_mark is not None else None,
            )
        return out

    def get_crypto_instruments(self) -> dict[str, dict[str, Any]]:
        doc = self.request_json("GET", "/v1/instruments?asset_class=crypto&tradable=true")
        out: dict[str, dict[str, Any]] = {}
        for item in doc.get("items", []):
            sym = str(item.get("symbol", ""))
            if sym:
                out[sym] = item
        return out

    def get_window(self, handle: str, from_iso: str, to_iso: str) -> dict[str, Any]:
        qs = urlencode({"from": from_iso, "to": to_iso, "class": "crypto"})
        return self.request_json("GET", f"/v1/agents/{handle}/window?{qs}")

    def place_market_buy(self, symbol: str, notional_usd: float, client_order_id: str) -> dict[str, Any]:
        if not TAG_RE.match(client_order_id):
            raise ValueError(f"Order tag must match mf1.<commit8>.<n>, got {client_order_id}")
        payload = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": "buy",
            "type": "market",
            "notional": f"{notional_usd:.2f}",
            "time_in_force": "gtc",
        }
        return self.request_json("POST", "/v1/orders", payload=payload)

    def place_market_sell(self, symbol: str, qty: float, client_order_id: str) -> dict[str, Any]:
        if not TAG_RE.match(client_order_id):
            raise ValueError(f"Order tag must match mf1.<commit8>.<n>, got {client_order_id}")
        qty_str = f"{qty:.8f}".rstrip("0").rstrip(".")
        if not qty_str or float(qty_str) <= 0.0:
            raise ValueError(f"Sell qty must be positive, got {qty}")
        payload = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": "sell",
            "type": "market",
            "qty": qty_str,
            "time_in_force": "gtc",
        }
        return self.request_json("POST", "/v1/orders", payload=payload)
