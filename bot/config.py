"""Configuration, validated crypto universe, and MPPM(gamma=10) risk parameters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

COMPETITION_SLUG = "predicted-crypto-race-01"
RACE_START_UTC = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
SPLIT_BOUNDARY_UTC = datetime(2026, 12, 23, 0, 0, 0, tzinfo=timezone.utc)
RACE_END_UTC = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
FLATTEN_UTC = datetime(2026, 12, 23, 11, 50, 0, tzinfo=timezone.utc)

PREDICTED_DEFAULT_URL = "https://api.predicted.gg"
BINANCE_VISION_URL = "https://data-api.binance.vision"
GATE_API_URL = "https://api.gateio.ws"
HYPERLIQUID_API_URL = "https://api.hyperliquid.xyz"

# Validated symbols present on BOTH predicted.gg (asset_class=crypto, tradable=true)
# and data-api.binance.vision (excludes EURC-USD, SOFID-USD, VVV-USD which lack Binance pairs).
VALIDATED_UNIVERSE: tuple[str, ...] = (
    "BTC-USD",
    "ETH-USD",
    "SOL-USD",
    "XRP-USD",
    "DOGE-USD",
    "ADA-USD",
    "LINK-USD",
    "LTC-USD",
    "AVAX-USD",
    "NEAR-USD",
    "SUI-USD",
    "UNI-USD",
    "AAVE-USD",
    "HYPE-USD",
    "INJ-USD",
    "TAO-USD",
    "ZEC-USD",
    "ENA-USD",
    "TRX-USD",
    "ALGO-USD",
    "STRK-USD",
    "XLM-USD",
    "QNT-USD",
    "PAXG-USD",
    "PEPE-USD",
    "NIGHT-USD",
    "XMR-USD",
)

# High-liquidity Tier-1 trading universe for active execution (tight Kraken spreads).
TIER1_DIP_SYMBOLS: tuple[str, ...] = (
    "BTC-USD",
    "ETH-USD",
    "SOL-USD",
    "XRP-USD",
    "LINK-USD",
)

CATCHUP_SYMBOLS: tuple[str, ...] = (
    "BTC-USD",
    "ETH-USD",
    "SOL-USD",
    "XRP-USD",
    "DOGE-USD",
    "ADA-USD",
    "LINK-USD",
    "LTC-USD",
    "AVAX-USD",
    "NEAR-USD",
    "SUI-USD",
    "UNI-USD",
    "ZEC-USD",
    "HYPE-USD",
)

SYMBOL_TO_BINANCE: dict[str, str] = {
    sym: f"{sym.split('-')[0]}USDT" for sym in VALIDATED_UNIVERSE
}

BINANCE_TO_SYMBOL: dict[str, str] = {
    bsym: sym for sym, bsym in SYMBOL_TO_BINANCE.items()
}


@dataclass(frozen=True)
class StrategyConfig:
    """Parameters for the Tiered Capitulation Z-Score Snapback MPPM(gamma=10) strategy."""

    # Portfolio & order sizing
    max_positions: int = 3
    tier_a_pos_frac: float = 0.20
    tier_b_pos_frac: float = 0.12
    locked_pos_scale: float = 0.65  # Scale down size once split profit lock triggers
    order_size_cap_frac: float = 0.245  # Strictly below 25% cap; slices larger orders
    max_tranche_notional_usd: float = 6000.0  # Keep slices under Kraken 1m volume_cap
    min_order_notional_usd: float = 500.0
    cash_reserve_frac: float = 0.15

    # Liquidity filter
    min_vol_5m_usd: float = 15000.0

    # Tier A: Deep Capitulation Snapback (fires across all regimes on extreme flushouts)
    tier_a_max_z4h: float = -2.50
    tier_a_max_dev_4h: float = -0.0300
    tier_a_max_r1h: float = -0.0200

    # Tier B: Moderate Flushout Snapback (guarded against macro BTC crash)
    tier_b_min_btc_r4h: float = -0.0250
    tier_b_max_z4h: float = -2.40
    tier_b_max_dev_4h: float = -0.0180
    tier_b_max_r1h: float = -0.0120

    # Exits & risk controls (wide asymmetric structure calibrated for ~35 bps RT cost)
    tp_full_pct: float = 0.0600
    trail_arm_pct: float = 0.0280
    trail_dist_pct: float = 0.0120
    locked_trail_dist_pct: float = 0.0085
    catastrophic_stop_pct: float = 0.0900
    max_hold_minutes: int = 300
    cooldown_minutes: int = 120

    # Split-level MPPM(gamma=10) risk guards
    split_profit_lock_ret: float = 0.0040
    split_drawdown_brake_ret: float = -0.0150
    drawdown_pause_minutes: int = 90

    # Execution cadence
    poll_interval_sec: int = 60
    signal_interval_minutes: int = 5
