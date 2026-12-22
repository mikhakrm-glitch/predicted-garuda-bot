"""Pure deterministic Dual-Alpha MPPM(gamma=10) strategy engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math

from .config import (
    CATCHUP_SYMBOLS,
    FLATTEN_UTC,
    RACE_END_UTC,
    SPLIT_BOUNDARY_UTC,
    TIER1_DIP_SYMBOLS,
    StrategyConfig,
)
from .market_data import Candle


@dataclass
class TrackedPosition:
    """Internal position lifecycle metadata."""

    symbol: str
    entry_price: float
    peak_price: float
    opened_ts: float
    tp1_done: bool = False
    engine: str = "dip"


@dataclass(frozen=True)
class TradeAction:
    """Strategy decision for execution."""

    symbol: str
    side: str  # "buy" or "sell"
    reason: str
    target_notional_usd: float = 0.0
    sell_fraction: float = 1.0  # 1.0 = full close, 0.45 = partial trim
    engine: str = ""
    score: float = 0.0


def compute_ema(values: list[float], span: int) -> list[float]:
    """Compute exponential moving average series."""
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [values[0]]
    for val in values[1:]:
        out.append(val * alpha + out[-1] * (1.0 - alpha))
    return out


def compute_mppm(split_returns: list[float], rf: float = 0.0000375, gamma: float = 10.0) -> float:
    """Compute annualized MPPM(gamma=10) matching predicted-crypto-race-01 scoring."""
    if not split_returns:
        return 0.0
    terms: list[float] = []
    for ret in split_returns:
        if 1.0 + ret <= 0.0:
            return -100.0
        terms.append(((1.0 + ret) / (1.0 + rf)) ** (1.0 - gamma))
    avg_term = sum(terms) / len(terms)
    return (365.0 / (1.0 - gamma)) * math.log(avg_term)


def compute_5m_stats(candles_1m: list[Candle]) -> tuple[float, float]:
    """Return (sig_5m, vol_5m_usd) from the trailing 60 1-minute candles."""
    if len(candles_1m) < 60:
        return 0.0, 0.0
    vol_5m_usd = sum(c.quote_volume_usd for c in candles_1m[-5:])
    closes = [c.close for c in candles_1m[-65:]]
    r5s = [
        (closes[idx] / closes[idx - 5] - 1.0)
        for idx in range(5, len(closes), 5)
        if closes[idx - 5] > 0.0
    ]
    if len(r5s) < 6:
        return 0.0, vol_5m_usd
    mean_r = sum(r5s) / len(r5s)
    var_r = sum((r - mean_r) ** 2 for r in r5s) / len(r5s)
    return math.sqrt(var_r), vol_5m_usd


def current_split_key(now_utc: datetime) -> str:
    """Identify the active 12-hour race split."""
    return "split2" if now_utc >= SPLIT_BOUNDARY_UTC else "split1"


def evaluate_exits(
    positions: dict[str, float],
    tracked: dict[str, TrackedPosition],
    prices: dict[str, float],
    now_utc: datetime,
    split_profit_locked: bool,
    cfg: StrategyConfig,
) -> list[TradeAction]:
    """Evaluate all open positions for TP, trailing lock, hard stop, time stop, or deadline flatten."""
    actions: list[TradeAction] = []
    if now_utc >= FLATTEN_UTC or now_utc >= RACE_END_UTC:
        for sym, qty in sorted(positions.items()):
            if qty > 0.0:
                actions.append(TradeAction(symbol=sym, side="sell", reason="deadline_flatten", sell_fraction=1.0))
        return actions

    now_ts = now_utc.timestamp()
    trail_dist = cfg.locked_trail_dist_pct if split_profit_locked else cfg.trail_dist_pct

    for sym, qty in sorted(positions.items()):
        if qty <= 0.0:
            continue
        px = prices.get(sym)
        if px is None or px <= 0.0:
            continue

        meta = tracked.get(sym)
        if meta is None:
            meta = TrackedPosition(symbol=sym, entry_price=px, peak_price=px, opened_ts=now_ts)
            tracked[sym] = meta

        meta.peak_price = max(meta.peak_price, px)
        if meta.entry_price <= 0.0:
            continue

        ret = px / meta.entry_price - 1.0
        best_ret = meta.peak_price / meta.entry_price - 1.0
        draw_from_peak = (meta.peak_price - px) / meta.peak_price
        age_min = (now_ts - meta.opened_ts) / 60.0

        is_trend = meta.engine == "trend_bull_pullback"
        tp1_pct = cfg.trend_tp1_pct if is_trend else cfg.tp1_pct
        tp2_pct = cfg.trend_tp2_pct if is_trend else cfg.tp2_pct
        trail_arm = cfg.trend_trail_arm_pct if is_trend else cfg.trail_arm_pct
        active_trail = trail_dist if split_profit_locked else (cfg.trend_trail_dist_pct if is_trend else cfg.trail_dist_pct)
        hard_stop = cfg.trend_hard_stop_pct if is_trend else cfg.hard_stop_pct

        eff_stop = cfg.breakeven_stop_pct if (meta.tp1_done or best_ret >= cfg.breakeven_arm_pct) else -hard_stop

        if ret <= eff_stop:
            actions.append(TradeAction(symbol=sym, side="sell", reason="stop_loss", sell_fraction=1.0))
        elif ret >= tp2_pct:
            actions.append(TradeAction(symbol=sym, side="sell", reason="take_profit_full", sell_fraction=1.0))
        elif best_ret >= trail_arm and draw_from_peak >= active_trail:
            actions.append(TradeAction(symbol=sym, side="sell", reason="trailing_lock", sell_fraction=1.0))
        elif age_min >= cfg.max_hold_minutes:
            actions.append(TradeAction(symbol=sym, side="sell", reason="time_stop", sell_fraction=1.0))
        elif (not meta.tp1_done) and ret >= tp1_pct:
            actions.append(
                TradeAction(
                    symbol=sym,
                    side="sell",
                    reason="take_profit_partial",
                    sell_fraction=cfg.tp1_trim_frac,
                )
            )
    return actions


def evaluate_entries(
    candles_by_sym: dict[str, list[Candle]],
    positions: dict[str, float],
    last_exit_ts: dict[str, float],
    equity: float,
    cash: float,
    now_utc: datetime,
    split_return: float,
    drawdown_paused_until_ts: float,
    cfg: StrategyConfig,
) -> list[TradeAction]:
    """Generate ranked Dual-Alpha buy actions respecting MPPM(gamma=10) risk constraints."""
    if now_utc >= FLATTEN_UTC or now_utc >= RACE_END_UTC:
        return []
    now_ts = now_utc.timestamp()
    if now_ts < drawdown_paused_until_ts:
        return []
    if len(positions) >= cfg.max_positions:
        return []

    btc_candles = candles_by_sym.get("BTC-USD", [])
    eth_candles = candles_by_sym.get("ETH-USD", [])
    if len(btc_candles) < 370 or len(eth_candles) < 70:
        return []

    btc_closes = [c.close for c in btc_candles]
    eth_closes = [c.close for c in eth_candles]
    btc_r15m = btc_closes[-1] / btc_closes[-16] - 1.0
    btc_r1h = btc_closes[-1] / btc_closes[-61] - 1.0
    eth_r1h = eth_closes[-1] / eth_closes[-61] - 1.0

    # Cross-sectional 4h and 6h returns across active universe
    r4h_map: dict[str, float] = {}
    r6h_map: dict[str, float] = {}
    for sym in CATCHUP_SYMBOLS:
        cs = candles_by_sym.get(sym, [])
        if len(cs) >= 245 and cs[-241].close > 0.0:
            r4h_map[sym] = cs[-1].close / cs[-241].close - 1.0
        if len(cs) >= 365 and cs[-361].close > 0.0:
            r6h_map[sym] = cs[-1].close / cs[-361].close - 1.0

    up_4h_frac = (sum(1 for v in r4h_map.values() if v > 0.0) / len(r4h_map)) if r4h_map else 0.0
    up_6h_frac = (sum(1 for v in r6h_map.values() if v > 0.0) / len(r6h_map)) if r6h_map else 0.0
    med_6h = sorted(r6h_map.values())[len(r6h_map) // 2] if r6h_map else 0.0
    btc_r4h = r4h_map.get("BTC-USD", 0.0)

    split_locked = split_return >= cfg.split_profit_lock_ret
    pos_frac = cfg.locked_pos_frac if split_locked else cfg.base_pos_frac

    candidates: list[tuple[float, str, str]] = []
    for sym in CATCHUP_SYMBOLS:
        if sym in positions:
            continue
        if (now_ts - last_exit_ts.get(sym, 0.0)) < cfg.cooldown_minutes * 60.0:
            continue

        cs = candles_by_sym.get(sym, [])
        if len(cs) < 730:
            continue

        sig_5m, vol_5m_usd = compute_5m_stats(cs)
        if vol_5m_usd < cfg.min_vol_5m_usd:
            continue
        if sig_5m < cfg.min_sig_5m or sig_5m > cfg.max_sig_5m:
            continue

        closes = [c.close for c in cs]
        px = closes[-1]
        if px <= 0.0 or closes[-16] <= 0.0 or closes[-6] <= 0.0:
            continue

        ema1h = compute_ema(closes[-180:], 60)[-1]
        ema4h = compute_ema(closes[-480:], 240)[-1]
        ema12h = compute_ema(closes[-720:], 720)[-1]
        dev1 = (px - ema1h) / ema1h if ema1h > 0.0 else 0.0
        dev4 = (px - ema4h) / ema4h if ema4h > 0.0 else 0.0
        r15m = px / closes[-16] - 1.0
        r5m = px / closes[-6] - 1.0

        # Engine 1: Tier-1 Oversold Rebound
        if (
            sym in TIER1_DIP_SYMBOLS
            and dev4 <= -cfg.dip_dev_4h
            and px > ema12h * cfg.dip_ema12h_floor
            and r15m >= cfg.dip_min_r15m
            and r5m > 0.0
            and btc_r15m > cfg.dip_min_btc_r15m
        ):
            score = abs(dev4) * 2.0 + r15m
            candidates.append((score, "tier1_dip_rebound", sym))
            continue

        # Engine 2: Cross-Sectional Laggard Catch-Up
        if (
            sym in r6h_map
            and up_6h_frac >= cfg.catchup_min_breadth_6h
            and btc_r1h >= 0.0
            and (btc_r1h + eth_r1h) * 0.5 > cfg.catchup_min_btc_eth_1h
        ):
            gap = med_6h - r6h_map[sym]
            if (
                gap >= cfg.catchup_gap_6h
                and r15m >= cfg.catchup_min_r15m
                and r5m > 0.0
                and px > ema12h * cfg.catchup_ema12h_floor
            ):
                candidates.append((gap + r15m, "xs_laggard_catchup", sym))
                continue

        # Engine 3: Bull-Regime Trend Pullback
        if (
            sym in r4h_map
            and up_4h_frac >= cfg.trend_min_breadth_4h
            and btc_r4h >= cfg.trend_min_btc_r4h
            and btc_r1h >= cfg.trend_min_btc_r1h
            and ema1h > ema4h
            and r4h_map[sym] >= cfg.trend_min_asset_r4h
            and cfg.trend_min_dev_1h <= dev1 <= cfg.trend_max_dev_1h
            and r15m >= cfg.trend_min_r15m
            and r5m >= cfg.trend_min_r5m
        ):
            candidates.append((r4h_map[sym] * 0.5 + r15m, "trend_bull_pullback", sym))

    candidates.sort(reverse=True)
    slots_left = cfg.max_positions - len(positions)
    actions: list[TradeAction] = []
    avail_cash = cash * (1.0 - cfg.cash_reserve_frac)

    for score, engine, sym in candidates[:slots_left]:
        notional = min(avail_cash, equity * pos_frac)
        if notional < cfg.min_order_notional_usd:
            break
        avail_cash -= notional
        actions.append(
            TradeAction(
                symbol=sym,
                side="buy",
                reason=engine,
                target_notional_usd=round(notional, 2),
                engine=engine,
                score=score,
            )
        )
    return actions
