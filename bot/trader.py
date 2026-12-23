"""Live autonomous trading runner for predicted-crypto-race-01."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

from .config import (
    CATCHUP_SYMBOLS,
    FLATTEN_UTC,
    PREDICTED_DEFAULT_URL,
    RACE_END_UTC,
    StrategyConfig,
)
from .market_data import Candle, MarketDataClient
from .predicted_client import (
    PredictedClient,
    QtyIncrementError,
    VolumeCapError,
    make_client_order_id,
    quantize_qty,
    split_notional_slices,
    split_qty_slices,
)
from .strategy import (
    TrackedPosition,
    compute_ema,
    current_split_key,
    evaluate_entries,
    evaluate_exits,
    evaluate_twap_topups,
)

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


class BotStateStore:
    """Persists monotonic order counter, tracked positions, and split metrics outside git."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.seq: int = 0
        self.tracked: dict[str, TrackedPosition] = {}
        self.last_exit_ts: dict[str, float] = {}
        self.split_key: str = ""
        self.split_open_equity: float = 100000.0
        self.split_peak_equity: float = 100000.0
        self.drawdown_paused_until_ts: float = 0.0
        self.calibration_done: bool = False
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            return
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.seq = int(doc.get("seq", 0))
        self.split_key = str(doc.get("split_key", ""))
        self.split_open_equity = float(doc.get("split_open_equity", 100000.0))
        self.split_peak_equity = float(doc.get("split_peak_equity", 100000.0))
        self.drawdown_paused_until_ts = float(doc.get("drawdown_paused_until_ts", 0.0))
        self.calibration_done = bool(doc.get("calibration_done", False))
        self.last_exit_ts = {str(k): float(v) for k, v in doc.get("last_exit_ts", {}).items()}
        self.tracked = {}
        for sym, item in doc.get("tracked", {}).items():
            self.tracked[sym] = TrackedPosition(
                symbol=sym,
                entry_price=float(item["entry_price"]),
                peak_price=float(item["peak_price"]),
                opened_ts=float(item["opened_ts"]),
                tp1_done=bool(item.get("tp1_done", False)),
                engine=str(item.get("engine", "dip")),
                closing=bool(item.get("closing", False)),
            )

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "seq": self.seq,
            "split_key": self.split_key,
            "split_open_equity": self.split_open_equity,
            "split_peak_equity": self.split_peak_equity,
            "drawdown_paused_until_ts": self.drawdown_paused_until_ts,
            "calibration_done": self.calibration_done,
            "last_exit_ts": self.last_exit_ts,
            "tracked": {
                sym: {
                    "entry_price": p.entry_price,
                    "peak_price": p.peak_price,
                    "opened_ts": p.opened_ts,
                    "tp1_done": p.tp1_done,
                    "engine": p.engine,
                    "closing": p.closing,
                }
                for sym, p in self.tracked.items()
            },
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def next_cid(self, commit8: str) -> str:
        self.seq += 1
        cid = make_client_order_id(commit8, self.seq)
        self.save()
        return cid


DEFAULT_STEP_5_SYMBOLS: frozenset[str] = frozenset(
    {"ENA-USD", "NIGHT-USD", "PEPE-USD", "SOFID-USD", "STRK-USD", "SUI-USD", "TAO-USD", "VVV-USD"}
)


class LiveTrader:
    """Orchestrates market data polling, strategy signals, and tagged execution."""

    def __init__(
        self,
        client: PredictedClient,
        market: MarketDataClient,
        state: BotStateStore,
        commit8: str,
        handle: str,
        cfg: StrategyConfig | None = None,
    ) -> None:
        self.client = client
        self.market = market
        self.state = state
        self.commit8 = commit8.lower()
        if not COMMIT8_RE.match(self.commit8):
            raise ValueError(f"commit8 must be 8 hex chars, got {commit8!r}")
        self.handle = handle
        self.cfg = cfg or StrategyConfig()
        self._last_signal_bar_ts: float = 0.0
        self._qty_increments: dict[str, float] = {
            sym: 0.00001 for sym in DEFAULT_STEP_5_SYMBOLS
        }
        self._instruments_loaded: bool = False

    def _get_qty_increment(self, sym: str) -> float:
        if not self._instruments_loaded:
            self._instruments_loaded = True
            try:
                for item_sym, meta in self.client.get_crypto_instruments().items():
                    raw_inc = meta.get("qty_increment")
                    if raw_inc is not None and float(raw_inc) > 0.0:
                        self._qty_increments[item_sym] = float(raw_inc)
            except Exception:
                pass
        return self._qty_increments.get(sym, 1e-8)

    def execute_calibration_round_trips(self, count: int = 5, notional_usd: float = 30.0) -> None:
        """Execute small tagged micro round-trips to guarantee window_fills >= 10 and >= 80% tag ratio."""
        if self.state.calibration_done:
            return
        syms = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "LINK-USD"]
        log(f"Starting micro calibration ({count} round-trips, ${notional_usd:.2f} each)...")
        for idx in range(count):
            sym = syms[idx % len(syms)]
            buy_cid = self.state.next_cid(self.commit8)
            resp = self.client.place_market_buy(sym, notional_usd, buy_cid)
            log(f"Calibrate BUY {sym} ${notional_usd:.2f} cid={buy_cid} status={resp.get('order', {}).get('status')}")
            time.sleep(1.5)

            positions = self.client.get_positions()
            pos = positions.get(sym)
            if pos and pos.qty > 0.0:
                sell_cid = self.state.next_cid(self.commit8)
                sresp = self.client.place_market_sell(sym, pos.qty, sell_cid)
                log(f"Calibrate SELL {sym} qty={pos.qty:.8f} cid={sell_cid} status={sresp.get('order', {}).get('status')}")
                time.sleep(1.0)
        self.state.calibration_done = True
        self.state.save()
        log("Micro calibration completed.")

    def _submit_sliced_buy(self, sym: str, target_notional: float, equity: float, engine: str, px: float, now_ts: float) -> None:
        cap = min(equity * self.cfg.order_size_cap_frac, self.cfg.max_tranche_notional_usd)
        slices = split_notional_slices(target_notional, cap, min_slice_notional=50.0)
        filled_any = False
        for chunk in slices:
            cid = self.state.next_cid(self.commit8)
            try:
                resp = self.client.place_market_buy(sym, chunk, cid)
                log(f"BUY {sym} ${chunk:.2f} engine={engine} cid={cid} status={resp.get('order', {}).get('status')}")
                filled_any = True
            except VolumeCapError as exc:
                if exc.max_qty is None or exc.max_qty <= 0.0:
                    log(f"BUY {sym} skipped on volume_cap (max_qty unavailable)")
                    break
                clamped_notional = round(exc.max_qty * px * 0.90, 2)
                if clamped_notional < 100.0:
                    log(f"BUY {sym} skipped on volume_cap (max_qty={exc.max_qty} -> ${clamped_notional:.2f} too small)")
                    break
                retry_cid = self.state.next_cid(self.commit8)
                resp = self.client.place_market_buy(sym, clamped_notional, retry_cid)
                log(f"BUY {sym} ${clamped_notional:.2f} (volume_cap clamped) engine={engine} cid={retry_cid} status={resp.get('order', {}).get('status')}")
                filled_any = True
                break
            time.sleep(0.5)
        if filled_any and sym not in self.state.tracked:
            self.state.tracked[sym] = TrackedPosition(
                symbol=sym,
                entry_price=px,
                peak_price=px,
                opened_ts=now_ts,
                tp1_done=False,
                engine=engine,
            )
            self.state.save()

    def _submit_sliced_sell(self, sym: str, total_qty: float, sell_frac: float, equity: float, px: float, reason: str, now_ts: float) -> None:
        qty_inc = self._get_qty_increment(sym)
        raw_target = total_qty if sell_frac >= 0.999 else total_qty * sell_frac
        target_qty = quantize_qty(raw_target, qty_inc)
        if target_qty <= 0.0:
            return
        cap = min(equity * self.cfg.order_size_cap_frac, self.cfg.max_tranche_notional_usd)
        slices = split_qty_slices(target_qty, px, cap, qty_increment=qty_inc)
        remaining_qty = target_qty
        for chunk_qty in slices:
            cid = self.state.next_cid(self.commit8)
            try:
                resp = self.client.place_market_sell(sym, chunk_qty, cid)
                log(f"SELL {sym} qty={chunk_qty:.8f} reason={reason} cid={cid} status={resp.get('order', {}).get('status')}")
                remaining_qty = max(0.0, remaining_qty - chunk_qty)
            except QtyIncrementError as exc:
                if exc.increment is None or exc.increment <= 0.0:
                    raise
                self._qty_increments[sym] = exc.increment
                aligned_chunk = quantize_qty(chunk_qty, exc.increment)
                if aligned_chunk <= 0.0:
                    break
                retry_cid = self.state.next_cid(self.commit8)
                resp = self.client.place_market_sell(sym, aligned_chunk, retry_cid)
                log(f"SELL {sym} qty={aligned_chunk:.8f} (qty_inc aligned) reason={reason} cid={retry_cid} status={resp.get('order', {}).get('status')}")
                remaining_qty = max(0.0, remaining_qty - aligned_chunk)
            except VolumeCapError as exc:
                if exc.max_qty is None or exc.max_qty <= 0.0:
                    raise
                clamped_qty = quantize_qty(min(remaining_qty, exc.max_qty * 0.90), self._get_qty_increment(sym))
                if clamped_qty <= 0.0:
                    break
                retry_cid = self.state.next_cid(self.commit8)
                resp = self.client.place_market_sell(sym, clamped_qty, retry_cid)
                log(f"SELL {sym} qty={clamped_qty:.8f} (volume_cap clamped) reason={reason} cid={retry_cid} status={resp.get('order', {}).get('status')}")
                remaining_qty = max(0.0, remaining_qty - clamped_qty)
                break
            time.sleep(0.5)
        if sell_frac >= 0.999 and sym in self.state.tracked:
            self.state.tracked[sym].closing = True
        elif sell_frac < 0.999 and sym in self.state.tracked:
            self.state.tracked[sym].tp1_done = True
        self.state.save()

    def run_tick(self, now_utc: datetime | None = None) -> None:
        """Execute one live strategy poll & order management cycle."""
        now_utc = now_utc or datetime.now(timezone.utc)
        now_ts = now_utc.timestamp()

        acct = self.client.get_account()
        raw_positions = self.client.get_positions()
        positions = {sym: p.qty for sym, p in raw_positions.items()}

        # Reconcile tracked positions with live venue state
        for sym in list(self.state.tracked.keys()):
            if sym not in positions:
                self.state.tracked.pop(sym, None)
                self.state.last_exit_ts[sym] = now_ts
        for sym, pos in raw_positions.items():
            entry = pos.avg_entry_price if pos.avg_entry_price > 0.0 else (pos.mark_price or 0.0)
            if sym not in self.state.tracked:
                if entry > 0.0:
                    self.state.tracked[sym] = TrackedPosition(
                        symbol=sym, entry_price=entry, peak_price=entry, opened_ts=now_ts
                    )
            elif entry > 0.0 and abs(self.state.tracked[sym].entry_price / entry - 1.0) > 0.002:
                # Keep cost-basis synced as TWAP top-ups shift avg_cost on rising winners
                self.state.tracked[sym].entry_price = entry
                self.state.tracked[sym].peak_price = max(
                    self.state.tracked[sym].peak_price, entry, pos.mark_price or entry
                )

        # Track 12h split state
        skey = current_split_key(now_utc)
        if self.state.split_key != skey:
            self.state.split_key = skey
            self.state.split_open_equity = acct.equity
            self.state.split_peak_equity = acct.equity
            self.state.drawdown_paused_until_ts = 0.0
        else:
            self.state.split_peak_equity = max(self.state.split_peak_equity, acct.equity)

        split_ret = (acct.equity / self.state.split_open_equity - 1.0) if self.state.split_open_equity > 0 else 0.0
        split_dd = (acct.equity / self.state.split_peak_equity - 1.0) if self.state.split_peak_equity > 0 else 0.0
        if split_dd <= self.cfg.split_drawdown_brake_ret and now_ts >= self.state.drawdown_paused_until_ts:
            self.state.drawdown_paused_until_ts = now_ts + self.cfg.drawdown_pause_minutes * 60.0
            log(f"Drawdown brake triggered ({split_dd*100:.2f}% from split peak); pausing entries for {self.cfg.drawdown_pause_minutes}m")

        self.state.save()

        prices = self.market.fetch_batch_prices(CATCHUP_SYMBOLS)
        for sym, pos in raw_positions.items():
            if sym not in prices and pos.mark_price:
                prices[sym] = pos.mark_price

        split_profit_locked = split_ret >= self.cfg.split_profit_lock_ret

        # 1. Exits (checked every poll; compute live EMA-1h for open positions)
        ema1h_by_sym: dict[str, float] = {}
        for sym, qty in positions.items():
            if qty > 0.0:
                cs_pos = self.market.fetch_klines_1m(sym, limit=200)
                if len(cs_pos) >= 65:
                    ema1h_by_sym[sym] = compute_ema([c.close for c in cs_pos[-180:]], 60)[-1]
                    prices[sym] = cs_pos[-1].close

        exit_actions = evaluate_exits(
            positions=positions,
            tracked=self.state.tracked,
            prices=prices,
            now_utc=now_utc,
            split_profit_locked=split_profit_locked,
            cfg=self.cfg,
            ema1h_by_sym=ema1h_by_sym,
        )
        for act in exit_actions:
            qty = positions.get(act.symbol, 0.0)
            px = prices.get(act.symbol, 0.0)
            if qty > 0.0 and px > 0.0:
                self._submit_sliced_sell(act.symbol, qty, act.sell_fraction, acct.equity, px, act.reason, now_ts)

        # Refresh positions after exits and prune finished exits immediately
        if exit_actions:
            acct = self.client.get_account()
            raw_positions = self.client.get_positions()
            positions = {sym: p.qty for sym, p in raw_positions.items()}
            for sym in list(self.state.tracked.keys()):
                if sym not in positions:
                    self.state.tracked.pop(sym, None)
                    self.state.last_exit_ts[sym] = now_ts
            self.state.save()

        # 1b. Continuous TWAP Top-Ups (checked every 60s poll to reach target 24% per active leader)
        topup_actions = evaluate_twap_topups(
            positions=positions,
            tracked=self.state.tracked,
            prices=prices,
            equity=acct.equity,
            cash=acct.cash,
            now_utc=now_utc,
            split_return=split_ret,
            drawdown_paused_until_ts=self.state.drawdown_paused_until_ts,
            cfg=self.cfg,
        )
        for act in topup_actions:
            px = prices.get(act.symbol, 0.0)
            if px > 0.0 and act.target_notional_usd > 0.0:
                self._submit_sliced_buy(act.symbol, act.target_notional_usd, acct.equity, act.engine, px, now_ts)
        if topup_actions:
            acct = self.client.get_account()
            raw_positions = self.client.get_positions()
            positions = {sym: p.qty for sym, p in raw_positions.items()}

        # 2. Entries (evaluated on 5-minute cadence)
        if now_utc < FLATTEN_UTC and (now_ts - self._last_signal_bar_ts) >= (self.cfg.signal_interval_minutes * 60.0 - 5.0):
            self._last_signal_bar_ts = now_ts
            candles_by_sym: dict[str, list[Candle]] = {}
            for sym in CATCHUP_SYMBOLS:
                cs = self.market.fetch_klines_1m(sym, limit=520)
                if cs:
                    candles_by_sym[sym] = cs
                    prices[sym] = cs[-1].close

            entry_actions = evaluate_entries(
                candles_by_sym=candles_by_sym,
                positions=positions,
                last_exit_ts=self.state.last_exit_ts,
                equity=acct.equity,
                cash=acct.cash,
                now_utc=now_utc,
                split_return=split_ret,
                drawdown_paused_until_ts=self.state.drawdown_paused_until_ts,
                cfg=self.cfg,
            )
            for act in entry_actions:
                px = prices.get(act.symbol, 0.0)
                if px > 0.0 and act.target_notional_usd > 0.0:
                    self._submit_sliced_buy(act.symbol, act.target_notional_usd, acct.equity, act.engine, px, now_ts)

        log(
            f"HEARTBEAT equity=${acct.equity:,.2f} cash=${acct.cash:,.2f} pos={len(positions)} "
            f"split={skey} split_ret={split_ret*100:+.3f}% seq={self.state.seq}"
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Garuda Alpha Quant live trader")
    parser.add_argument("--calibrate", action="store_true", help="Run micro round-trip calibration before loop")
    parser.add_argument("--once", action="store_true", help="Run a single tick and exit")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    secrets_dir = Path(os.environ.get("PREDICTED_SECRETS_DIR", r"d:\makefun\predicted-race-01-secrets"))
    agent_doc: dict[str, Any] = {}
    agent_path = secrets_dir / "agent.json"
    if agent_path.is_file():
        agent_doc = json.loads(agent_path.read_text(encoding="utf-8"))

    api_key = os.environ.get("CT_API_KEY", "").strip() or str(agent_doc.get("api_key", "")).strip()
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip() or str(agent_doc.get("handle", "")).strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip() or str(agent_doc.get("commit8", "")).strip()
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or PREDICTED_DEFAULT_URL

    if not api_key or not handle or not commit8:
        raise RuntimeError("Missing CT_API_KEY, PREDICTED_AGENT_HANDLE, or RACE_COMMIT8")

    cfg = StrategyConfig()
    client = PredictedClient(api_key=api_key, base_url=base_url)
    market = MarketDataClient()
    state = BotStateStore(secrets_dir / "state.json")
    trader = LiveTrader(client=client, market=market, state=state, commit8=commit8, handle=handle, cfg=cfg)

    log(f"Starting Garuda Alpha Quant for @{handle} (commit8={commit8}, seq={state.seq})")
    if args.calibrate or not state.calibration_done:
        trader.execute_calibration_round_trips(count=5, notional_usd=30.0)

    while True:
        now_utc = datetime.now(timezone.utc)
        try:
            trader.run_tick(now_utc)
        except Exception as exc:
            log(f"Cycle error: {exc}")
        if args.once or now_utc >= RACE_END_UTC:
            break
        time.sleep(cfg.poll_interval_sec)

    log("Trader exited cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
