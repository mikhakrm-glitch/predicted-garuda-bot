"""Pure deterministic Tiered Capitulation Z-Score Snapback MPPM(gamma=10) strategy engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math

from .config import (
    CATCHUP_SYMBOLS,
    FLATTEN_UTC,
    RACE_END_UTC,
    SPLIT_BOUNDARY_UTC,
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
    engine: str = "cap_tier_b"


@dataclass(frozen=True)
class TradeAction:
    """Strategy decision for execution."""

    symbol: str
    side: str  # "buy" or "sell"
    reason: str
    target_notional_usd: float = 0.0
    sell_fraction: float = 1.0  # 1.0 = full close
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


def compute_rolling_zscore_4h(closes_1m: list[float]) -> float:
    """Compute 4-hour rolling price Z-score sampled at 5-minute intervals (48 points)."""
    if len(closes_1m) < 240:
        return 0.0
    window = [closes_1m[-1 - 5 * k] for k in range(48)]
    mean_px = sum(window) / 48.0
    var_px = sum((x - mean_px) ** 2 for x in window) / 48.0
    if var_px <= 1e-24:
        return 0.0
    return (closes_1m[-1] - mean_px) / math.sqrt(var_px)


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
    """Evaluate open positions for catastrophic SL, full TP, trailing profit lock, time exit, or flatten."""
    actions: list[TradeAction] = []
    if now_utc >= FLATTEN_UTC or now_utc >= RACE_END_UTC:
        for sym, qty in sorted(positions.items()):
            if qty > 0.0:
                actions.append(TradeAction(symbol=sym, side="sell", reason="deadline_flatten", sell_fraction=1.0))
        return actions

    now_ts = now_utc.timestamp()
    active_trail = cfg.locked_trail_dist_pct if split_profit_locked else cfg.trail_dist_pct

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

        if ret <= -cfg.catastrophic_stop_pct:
            actions.append(TradeAction(symbol=sym, side="sell", reason="stop_loss", sell_fraction=1.0))
        elif ret >= cfg.tp_full_pct:
            actions.append(TradeAction(symbol=sym, side="sell", reason="take_profit_full", sell_fraction=1.0))
        elif best_ret >= cfg.trail_arm_pct and draw_from_peak >= active_trail:
            actions.append(TradeAction(symbol=sym, side="sell", reason="trailing_lock", sell_fraction=1.0))
        elif age_min >= cfg.max_hold_minutes:
            actions.append(TradeAction(symbol=sym, side="sell", reason="time_stop", sell_fraction=1.0))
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
    """Generate ranked Long-Only Tiered Capitulation Z-Score Snapback buy actions."""
    if now_utc >= FLATTEN_UTC or now_utc >= RACE_END_UTC:
        return []
    now_ts = now_utc.timestamp()
    if now_ts < drawdown_paused_until_ts:
        return []
    if len(positions) >= cfg.max_positions:
        return []

    btc_candles = candles_by_sym.get("BTC-USD", [])
    if len(btc_candles) < 245:
        return []

    btc_closes = [c.close for c in btc_candles]
    if btc_closes[-241] <= 0.0:
        return []
    btc_r4h = btc_closes[-1] / btc_closes[-241] - 1.0

    size_scale = cfg.locked_pos_scale if split_return >= cfg.split_profit_lock_ret else 1.0

    # (priority_score, engine_name, size_frac, symbol)
    candidates: list[tuple[float, str, float, str]] = []
    for sym in CATCHUP_SYMBOLS:
        if sym in positions:
            continue
        if (now_ts - last_exit_ts.get(sym, 0.0)) < cfg.cooldown_minutes * 60.0:
            continue

        cs = candles_by_sym.get(sym, [])
        if len(cs) < 485:
            continue

        vol_5m_usd = sum(c.quote_volume_usd for c in cs[-5:])
        if vol_5m_usd < cfg.min_vol_5m_usd:
            continue

        closes = [c.close for c in cs]
        px = closes[-1]
        if px <= 0.0 or closes[-6] <= 0.0 or closes[-61] <= 0.0:
            continue

        # Require the first green 5-minute bar confirming selling exhaustion
        r5m = px / closes[-6] - 1.0
        if r5m <= 0.0:
            continue

        ema4h = compute_ema(closes[-480:], 240)[-1]
        if ema4h <= 0.0:
            continue
        dev4 = (px - ema4h) / ema4h
        r1h = px / closes[-61] - 1.0
        z4 = compute_rolling_zscore_4h(closes)

        # Tier A: Deep Capitulation Snapback (highest conviction, fires in all regimes)
        if z4 <= cfg.tier_a_max_z4h and dev4 <= cfg.tier_a_max_dev_4h and r1h <= cfg.tier_a_max_r1h:
            candidates.append((abs(dev4) + 1.0, "cap_tier_a", cfg.tier_a_pos_frac * size_scale, sym))
            continue

        # Tier B: Moderate Flushout Snapback (guarded against active macro BTC crash)
        if (
            btc_r4h >= cfg.tier_b_min_btc_r4h
            and z4 <= cfg.tier_b_max_z4h
            and dev4 <= cfg.tier_b_max_dev_4h
            and r1h <= cfg.tier_b_max_r1h
        ):
            candidates.append((abs(dev4), "cap_tier_b", cfg.tier_b_pos_frac * size_scale, sym))

    candidates.sort(reverse=True)
    slots_left = cfg.max_positions - len(positions)
    actions: list[TradeAction] = []
    avail_cash = cash * (1.0 - cfg.cash_reserve_frac)

    for score, engine, frac, sym in candidates[:slots_left]:
        notional = min(avail_cash, equity * frac)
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
