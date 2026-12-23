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
    """Parameters for the Tournament High-Risk Active Momentum + Capitulation Snapback strategy."""

    # Maximum-conviction spot-long sizing (0x leverage -> liquidations == 0)
    max_positions: int = 2
    base_pos_frac: float = 0.48  # Up to 96% equity deployed across top 2 live leaders
    locked_pos_scale: float = 0.80  # Keep strong conviction even after split profit lock
    order_size_cap_frac: float = 0.245  # Strictly below 25% cap; slices larger orders
    max_tranche_notional_usd: float = 6000.0  # Keep slices under Kraken 1m volume_cap
    min_order_notional_usd: float = 500.0
    cash_reserve_frac: float = 0.02

    # Liquidity filter (no rigid volume-spike bottleneck in thin Asia/London transitions)
    min_vol_5m_usd: float = 15000.0
    min_vol_surge_mult: float = 0.00  # Disabled rigid 5m spike wall; pure price + liquidity momentum

    # Engine 1: Active High-Risk Momentum Leader Breakout
    btc_r4h_floor: float = -0.0500
    breakout_lookback_minutes: int = 60  # 1-hour high breakout/press for fast leader capture
    breakout_tol_frac: float = 0.9970
    min_r5m: float = 0.0000
    min_r15m: float = 0.0025
    min_r1h: float = 0.0050
    min_rs_1h: float = 0.0025
    min_rs_4h: float = -0.0150  # Allow fresh 1h leadership reversals even if 4h lagged
    max_dev_4h: float = 0.0850

    # Engine 2: High-Risk Capitulation Z-Score Snapback (captures flushout V-reversals)
    cap_a_max_z4h: float = -2.40
    cap_a_max_dev_4h: float = -0.0250
    cap_a_max_r1h: float = -0.0160
    cap_b_min_btc_r4h: float = -0.0300
    cap_b_max_z4h: float = -2.25
    cap_b_max_dev_4h: float = -0.0160
    cap_b_max_r1h: float = -0.0100

    # Engine 1 (Momentum) exits: let big runners fly, rotate out stalled leaders after 45m
    tp_full_pct: float = 0.1500
    trail_arm_pct: float = 0.0220
    trail_dist_pct: float = 0.0110
    locked_trail_dist_pct: float = 0.0085
    hard_stop_pct: float = 0.0280
    ema1h_exit_min_hold_minutes: int = 45
    ema1h_exit_buffer: float = 0.9940
    max_hold_minutes: int = 360

    # Engine 2 (Snapback) exits: wide asymmetric structure (no noise SL)
    snap_tp_full_pct: float = 0.0800
    snap_trail_arm_pct: float = 0.0250
    snap_trail_dist_pct: float = 0.0110
    snap_locked_trail_dist_pct: float = 0.0085
    snap_hard_stop_pct: float = 0.0800
    snap_max_hold_minutes: int = 240

    cooldown_minutes: int = 20

    # Split-level MPPM(gamma=10) risk guards (non-blocking during final push)
    split_profit_lock_ret: float = 0.0250
    split_drawdown_brake_ret: float = -0.1500
    drawdown_pause_minutes: int = 15

    # Execution cadence
    poll_interval_sec: int = 60
    signal_interval_minutes: int = 5
