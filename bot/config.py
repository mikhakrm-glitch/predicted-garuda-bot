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
    """Parameters for the Dual-Alpha MPPM(gamma=10) crypto strategy."""

    # Portfolio & order sizing
    max_positions: int = 3
    base_pos_frac: float = 0.16
    locked_pos_frac: float = 0.08
    order_size_cap_frac: float = 0.245  # Strictly below 25% cap; slices larger orders
    max_tranche_notional_usd: float = 6000.0  # Keep slices under Kraken 1m volume_cap
    min_order_notional_usd: float = 500.0
    cash_reserve_frac: float = 0.15

    # Liquidity & volatility filters
    min_vol_5m_usd: float = 15000.0
    min_sig_5m: float = 0.0004
    max_sig_5m: float = 0.0150

    # Engine 1: Tier-1 Oversold Rebound
    dip_dev_4h: float = 0.0080
    dip_ema12h_floor: float = 0.980
    dip_min_r15m: float = 0.0012
    dip_min_btc_r15m: float = -0.0025

    # Engine 2: Cross-Sectional Laggard Catch-Up
    catchup_min_breadth_6h: float = 0.55
    catchup_min_btc_eth_1h: float = 0.0005
    catchup_gap_6h: float = 0.0085
    catchup_ema12h_floor: float = 0.988
    catchup_min_r15m: float = 0.0015

    # Engine 3: Bull-Regime Trend Pullback
    trend_min_breadth_4h: float = 0.72
    trend_min_btc_r4h: float = 0.0200
    trend_min_btc_r1h: float = 0.0020
    trend_min_asset_r4h: float = 0.0150
    trend_min_dev_1h: float = -0.0080
    trend_max_dev_1h: float = 0.0060
    trend_min_r15m: float = 0.0008
    trend_min_r5m: float = 0.0004
    trend_tp1_pct: float = 0.0110
    trend_tp2_pct: float = 0.0250
    trend_trail_arm_pct: float = 0.0085
    trend_trail_dist_pct: float = 0.0038
    trend_hard_stop_pct: float = 0.0090

    # Exits & risk controls
    tp1_pct: float = 0.0095
    tp1_trim_frac: float = 0.45
    tp2_pct: float = 0.0150
    hard_stop_pct: float = 0.0100
    breakeven_arm_pct: float = 0.0060
    breakeven_stop_pct: float = -0.0015
    trail_arm_pct: float = 0.0065
    trail_dist_pct: float = 0.0028
    locked_trail_dist_pct: float = 0.0018
    max_hold_minutes: int = 360
    cooldown_minutes: int = 60

    # Split-level MPPM(gamma=10) risk guards
    split_profit_lock_ret: float = 0.0025
    split_drawdown_brake_ret: float = -0.0045
    drawdown_pause_minutes: int = 90

    # Execution cadence
    poll_interval_sec: int = 60
    signal_interval_minutes: int = 5
