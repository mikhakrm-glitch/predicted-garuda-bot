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
)

# High-liquidity Tier-1 trading universe for active execution (tight Kraken spreads).
TIER1_DIP_SYMBOLS: tuple[str, ...] = (
    "BTC-USD",
    "ETH-USD",
    "SOL-USD",
    "XRP-USD",
    "LINK-USD",
)

# Active high-beta liquid momentum universe (23 verified live Binance + Kraken pairs; excludes delisted XMR, PAXG, thin NIGHT/QNT).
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
    "PEPE-USD",
)

SYMBOL_TO_BINANCE: dict[str, str] = {
    sym: f"{sym.split('-')[0]}USDT" for sym in VALIDATED_UNIVERSE
}

BINANCE_TO_SYMBOL: dict[str, str] = {
    bsym: sym for sym, bsym in SYMBOL_TO_BINANCE.items()
}


@dataclass(frozen=True)
class StrategyConfig:
    """Parameters for the High-Risk Relative-Strength Momentum Breakout & EMA-1h Rider strategy."""

    # Concentrated high-risk spot-long sizing (0x leverage -> liquidations == 0)
    max_positions: int = 2
    base_pos_frac: float = 0.40  # Up to 80% deployed across top 2 momentum leaders
    locked_pos_scale: float = 0.70  # Trim new entry size to 28% once split profit lock triggers
    order_size_cap_frac: float = 0.245  # Strictly below 25% cap; slices larger orders
    max_tranche_notional_usd: float = 6000.0  # Keep slices under Kraken 1m volume_cap
    min_order_notional_usd: float = 500.0
    cash_reserve_frac: float = 0.05

    # Liquidity & volume surge filters
    min_vol_5m_usd: float = 20000.0
    min_vol_surge_mult: float = 1.50

    # High-Risk Momentum Breakout & Relative-Strength Ignition
    btc_r4h_floor: float = -0.0400  # Block longs only during severe BTC waterfall crash
    breakout_lookback_minutes: int = 120  # 2-hour high breakout
    breakout_tol_frac: float = 0.9990
    min_r5m: float = 0.0010
    min_r15m: float = 0.0050
    min_r1h: float = 0.0120
    min_rs_1h: float = 0.0100  # Asset 1h outperformance vs BTC
    min_rs_4h: float = 0.0150  # Asset 4h outperformance vs BTC
    max_dev_4h: float = 0.0750  # Avoid parabolic exhaustion beyond +7.5% over EMA 4h

    # Exits: ride winners via EMA-1h trend + wide trail, cut failed breakouts fast
    tp_full_pct: float = 0.1200
    trail_arm_pct: float = 0.0300
    trail_dist_pct: float = 0.0150
    locked_trail_dist_pct: float = 0.0100
    hard_stop_pct: float = 0.0300
    ema1h_exit_min_hold_minutes: int = 30
    ema1h_exit_buffer: float = 0.9960
    max_hold_minutes: int = 480
    cooldown_minutes: int = 60

    # Split-level MPPM(gamma=10) risk guards
    split_profit_lock_ret: float = 0.0150
    split_drawdown_brake_ret: float = -0.0350
    drawdown_pause_minutes: int = 45

    # Execution cadence
    poll_interval_sec: int = 60
    signal_interval_minutes: int = 5
