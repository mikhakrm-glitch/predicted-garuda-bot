"""Pure deterministic High-Risk Relative-Strength Momentum Breakout & EMA-1h Rider engine."""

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
    engine: str = "hr_momentum_breakout"
    closing: bool = False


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
    ema1h_by_sym: dict[str, float] | None = None,
) -> list[TradeAction]:
    """Evaluate open positions with engine-specific exits (EMA-1h rider for momentum, wide horizon for snapback)."""
    actions: list[TradeAction] = []
    if now_utc >= FLATTEN_UTC or now_utc >= RACE_END_UTC:
        for sym, qty in sorted(positions.items()):
            if qty > 0.0:
                actions.append(TradeAction(symbol=sym, side="sell", reason="deadline_flatten", sell_fraction=1.0))
        return actions

    now_ts = now_utc.timestamp()
    ema_map = ema1h_by_sym or {}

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
        if meta.closing:
            actions.append(TradeAction(symbol=sym, side="sell", reason="finish_exit", sell_fraction=1.0))
            continue
        if meta.entry_price <= 0.0:
            continue

        ret = px / meta.entry_price - 1.0
        best_ret = meta.peak_price / meta.entry_price - 1.0
        draw_from_peak = (meta.peak_price - px) / meta.peak_price
        age_min = (now_ts - meta.opened_ts) / 60.0
        is_snap = meta.engine in ("hr_cap_tier_a", "hr_cap_tier_b")

        if is_snap:
            active_trail = cfg.snap_locked_trail_dist_pct if split_profit_locked else cfg.snap_trail_dist_pct
            if ret <= -cfg.snap_hard_stop_pct:
                actions.append(TradeAction(symbol=sym, side="sell", reason="stop_loss", sell_fraction=1.0))
            elif ret >= cfg.snap_tp_full_pct:
                actions.append(TradeAction(symbol=sym, side="sell", reason="take_profit_full", sell_fraction=1.0))
            elif best_ret >= cfg.snap_trail_arm_pct and draw_from_peak >= active_trail:
                actions.append(TradeAction(symbol=sym, side="sell", reason="trailing_lock", sell_fraction=1.0))
            elif age_min >= cfg.snap_max_hold_minutes:
                actions.append(TradeAction(symbol=sym, side="sell", reason="time_stop", sell_fraction=1.0))
        else:
            active_trail = cfg.locked_trail_dist_pct if split_profit_locked else cfg.trail_dist_pct
            ema1h = ema_map.get(sym, 0.0)
            if ret <= -cfg.hard_stop_pct:
                actions.append(TradeAction(symbol=sym, side="sell", reason="stop_loss", sell_fraction=1.0))
            elif ret >= cfg.tp_full_pct:
                actions.append(TradeAction(symbol=sym, side="sell", reason="take_profit_full", sell_fraction=1.0))
            elif best_ret >= cfg.trail_arm_pct and draw_from_peak >= active_trail:
                actions.append(TradeAction(symbol=sym, side="sell", reason="trailing_lock", sell_fraction=1.0))
            elif ema1h > 0.0 and age_min >= cfg.ema1h_exit_min_hold_minutes and px < ema1h * cfg.ema1h_exit_buffer:
                actions.append(TradeAction(symbol=sym, side="sell", reason="ema1h_momentum_loss", sell_fraction=1.0))
            elif age_min >= cfg.max_hold_minutes:
                actions.append(TradeAction(symbol=sym, side="sell", reason="time_stop", sell_fraction=1.0))
    return actions


def evaluate_twap_topups(
    positions: dict[str, float],
    tracked: dict[str, TrackedPosition],
    prices: dict[str, float],
    equity: float,
    cash: float,
    now_utc: datetime,
    split_return: float,
    drawdown_paused_until_ts: float,
    cfg: StrategyConfig,
) -> list[TradeAction]:
    """Generate steady TWAP top-up buys for open leaders still below their target portfolio weight."""
    if now_utc >= FLATTEN_UTC or now_utc >= RACE_END_UTC:
        return []
    if now_utc.timestamp() < drawdown_paused_until_ts:
        return []
    if split_return >= cfg.split_profit_lock_ret:
        return []

    target_usd = equity * cfg.base_pos_frac
    avail_cash = cash * (1.0 - cfg.cash_reserve_frac)
    actions: list[TradeAction] = []

    for sym, qty in sorted(positions.items()):
        if qty <= 0.0:
            continue
        px = prices.get(sym, 0.0)
        if px <= 0.0:
            continue
        meta = tracked.get(sym)
        if meta is not None:
            if meta.closing:
                continue
            if meta.entry_price > 0.0 and (px / meta.entry_price - 1.0) < -0.015:
                # Never average into a deeply losing position
                continue
        cur_val = qty * px
        if cur_val >= target_usd * cfg.twap_fill_tol_frac:
            continue
        deficit = target_usd - cur_val
        chunk = min(avail_cash, deficit, cfg.twap_topup_notional_usd)
        if chunk < cfg.min_order_notional_usd:
            continue
        avail_cash -= chunk
        engine = meta.engine if meta is not None else "hr_momentum_breakout"
        actions.append(
            TradeAction(
                symbol=sym,
                side="buy",
                reason="twap_topup",
                target_notional_usd=round(chunk, 2),
                engine=engine,
                score=deficit,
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
    """Generate ranked Target-Weight TWAP High-Momentum Sleeve + Capitulation Snapback buys."""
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
    if btc_closes[-61] <= 0.0 or btc_closes[-241] <= 0.0:
        return []
    btc_r1h = btc_closes[-1] / btc_closes[-61] - 1.0
    btc_r4h = btc_closes[-1] / btc_closes[-241] - 1.0

    size_scale = cfg.locked_pos_scale if split_return >= cfg.split_profit_lock_ret else 1.0
    pos_frac = cfg.base_pos_frac * size_scale
    lb_min = cfg.breakout_lookback_minutes

    # (priority_score, engine_name, symbol)
    candidates: list[tuple[float, str, str]] = []
    for sym in CATCHUP_SYMBOLS:
        if sym in positions:
            continue
        if (now_ts - last_exit_ts.get(sym, 0.0)) < cfg.cooldown_minutes * 60.0:
            continue

        cs = candles_by_sym.get(sym, [])
        if len(cs) < 250:
            continue

        vol_5m_usd = sum(c.quote_volume_usd for c in cs[-5:])
        if vol_5m_usd < cfg.min_vol_5m_usd:
            continue
        vol_2h_usd = sum(c.quote_volume_usd for c in cs[-min(120, len(cs)) :])
        avg_5m_vol = vol_2h_usd / max(1.0, min(120, len(cs)) / 5.0)

        closes = [c.close for c in cs]
        px = closes[-1]
        if px <= 0.0 or closes[-6] <= 0.0 or closes[-16] <= 0.0 or closes[-61] <= 0.0 or closes[-241] <= 0.0:
            continue

        ema15m = compute_ema(closes[-60:], 15)[-1]
        ema1h = compute_ema(closes[-min(180, len(closes)) :], 60)[-1]
        ema4h = compute_ema(closes[-min(480, len(closes)) :], 240)[-1]
        if ema4h <= 0.0:
            continue

        r5m = px / closes[-6] - 1.0
        r15m = px / closes[-16] - 1.0
        r1h = px / closes[-61] - 1.0
        r4h = px / closes[-241] - 1.0
        dev4 = (px - ema4h) / ema4h
        rs_1h = r1h - btc_r1h
        rs_4h = r4h - btc_r4h

        # Engine 1: Cross-Sectional High-Momentum Leader Sleeve
        prev_hi = max(c.high for c in cs[-(lb_min + 5) : -5])
        vol_ok = cfg.min_vol_surge_mult <= 0.0 or (avg_5m_vol > 0.0 and (vol_5m_usd / avg_5m_vol) >= cfg.min_vol_surge_mult)
        if (
            btc_r4h >= cfg.btc_r4h_floor
            and vol_ok
            and prev_hi > 0.0
            and px >= prev_hi * cfg.breakout_tol_frac
            and px > ema15m
            and r5m >= cfg.min_r5m
            and r15m >= cfg.min_r15m
            and r1h >= cfg.min_r1h
            and rs_1h >= cfg.min_rs_1h
            and rs_4h >= cfg.min_rs_4h
            and dev4 <= cfg.max_dev_4h
        ):
            trend_bonus = 0.015 if (ema15m > ema1h > ema4h) else (0.008 if ema15m > ema1h else 0.0)
            score = r15m * 2.5 + r1h * 2.0 + r4h * 0.8 + rs_1h * 1.0 + trend_bonus
            candidates.append((score, "hr_momentum_breakout", sym))
            continue

        # Engine 2: High-Risk Capitulation Z-Score Snapback
        if r5m > 0.0 and len(closes) >= 245:
            z4 = compute_rolling_zscore_4h(closes)
            if z4 <= cfg.cap_a_max_z4h and dev4 <= cfg.cap_a_max_dev_4h and r1h <= cfg.cap_a_max_r1h:
                candidates.append((abs(dev4) + 1.0, "hr_cap_tier_a", sym))
            elif (
                btc_r4h >= cfg.cap_b_min_btc_r4h
                and z4 <= cfg.cap_b_max_z4h
                and dev4 <= cfg.cap_b_max_dev_4h
                and r1h <= cfg.cap_b_max_r1h
            ):
                candidates.append((abs(dev4) + 0.5, "hr_cap_tier_b", sym))

    candidates.sort(reverse=True)
    slots_left = cfg.max_positions - len(positions)
    actions: list[TradeAction] = []
    avail_cash = cash * (1.0 - cfg.cash_reserve_frac)

    for score, engine, sym in candidates[:slots_left]:
        # Initial entry sends up to 2 TWAP tranches immediately; subsequent ticks top up to full target weight
        init_cap = min(equity * pos_frac, cfg.twap_topup_notional_usd * 2.0)
        notional = min(avail_cash, init_cap)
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
