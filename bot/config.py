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

# Validated symbols on predicted.gg (asset_class=crypto, tradable=true).
# Binance-supported pairs use Binance Vision primary; VVV-USD uses Hyperliquid/Gate.io live feed.
NON_BINANCE_SYMBOLS: frozenset[str] = frozenset({"VVV-USD"})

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
    "VVV-USD",
)

# High-liquidity Tier-1 trading universe for active execution (tight Kraken spreads).
TIER1_DIP_SYMBOLS: tuple[str, ...] = (
    "BTC-USD",
    "ETH-USD",
    "SOL-USD",
    "XRP-USD",
    "LINK-USD",
)

# Active 24-coin high-beta momentum universe (includes VVV-USD via Gate.io/Hyperliquid).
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
    "VVV-USD",
)

SYMBOL_TO_BINANCE: dict[str, str] = {
    sym: f"{sym.split('-')[0]}USDT" for sym in VALIDATED_UNIVERSE if sym not in NON_BINANCE_SYMBOLS
}

BINANCE_TO_SYMBOL: dict[str, str] = {
    bsym: sym for sym, bsym in SYMBOL_TO_BINANCE.items()
}


@dataclass(frozen=True)
class StrategyConfig:
    """Parameters for the Target-Weight TWAP High-Momentum Sleeve + Snapback strategy."""

    # Target-weight TWAP sleeve sizing (4 leaders x 24% = 96% deployed, 0x leverage -> liquidations == 0)
    max_positions: int = 4
    base_pos_frac: float = 0.24  # Target 24% equity per active momentum leader
    locked_pos_scale: float = 0.50  # Protect Top-15 lead once split profit lock triggers
    order_size_cap_frac: float = 0.245  # Strictly below 25% cap
    max_tranche_notional_usd: float = 3000.0  # Smooth TWAP slices that fill cleanly under Kraken 1m volume_cap
    twap_topup_notional_usd: float = 3000.0  # Per-minute TWAP top-up per under-allocated active leader
    twap_fill_tol_frac: float = 0.90  # Keep topping up until >= 90% of target weight is filled
    min_order_notional_usd: float = 400.0
    cash_reserve_frac: float = 0.02

    # Liquidity filter
    min_vol_5m_usd: float = 5000.0
    min_vol_surge_mult: float = 0.00

    # Engine 1: Cross-Sectional High-Momentum Leader Sleeve (low-churn London sprint)
    btc_r4h_floor: float = -0.0500
    breakout_lookback_minutes: int = 60
    breakout_tol_frac: float = 0.9940
    min_r5m: float = 0.0000
    min_r15m: float = 0.0020
    min_r1h: float = 0.0060
    min_rs_1h: float = 0.0030
    min_rs_4h: float = -0.0350
    max_dev_4h: float = 0.1000

    # Engine 2: Deep Capitulation Z-Score Snapback (captures flushout V-reversals like ZEC dip)
    cap_a_max_z4h: float = -2.30
    cap_a_max_dev_4h: float = -0.0220
    cap_a_max_r1h: float = -0.0140
    cap_b_min_btc_r4h: float = -0.0350
    cap_b_max_z4h: float = -2.10
    cap_b_max_dev_4h: float = -0.0140
    cap_b_max_r1h: float = -0.0080

    # Engine 1 (Momentum) exits: eliminate 45m fee-churn; hold runners to +3.5% trail or +12% TP
    tp_full_pct: float = 0.1200
    trail_arm_pct: float = 0.0350
    trail_dist_pct: float = 0.0150
    locked_trail_dist_pct: float = 0.0080
    hard_stop_pct: float = 0.0350
    ema1h_exit_min_hold_minutes: int = 180
    ema1h_exit_buffer: float = 0.9880
    max_hold_minutes: int = 360

    # Engine 2 (Snapback) exits: wide asymmetric structure
    snap_tp_full_pct: float = 0.0800
    snap_trail_arm_pct: float = 0.0250
    snap_trail_dist_pct: float = 0.0120
    snap_locked_trail_dist_pct: float = 0.0070
    snap_hard_stop_pct: float = 0.0800
    snap_max_hold_minutes: int = 240

    cooldown_minutes: int = 45

    # Split-level MPPM(gamma=10) risk guards (lock profit once +3.5% in Split 2)
    split_profit_lock_ret: float = 0.0350
    split_drawdown_brake_ret: float = -0.1500
    drawdown_pause_minutes: int = 15

    # Execution cadence
    poll_interval_sec: int = 60
    signal_interval_minutes: int = 5
