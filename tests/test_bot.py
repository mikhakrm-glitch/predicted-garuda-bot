"""Unit tests for predicted-garuda-bot (determinism, bind nonce, sizing, and strategy)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from bot.bind_receipt import compute_bind_nonce
from bot.config import (
    BINANCE_TO_SYMBOL,
    CATCHUP_SYMBOLS,
    FLATTEN_UTC,
    NON_BINANCE_SYMBOLS,
    SYMBOL_TO_BINANCE,
    TIER1_DIP_SYMBOLS,
    VALIDATED_UNIVERSE,
    StrategyConfig,
)
from bot.market_data import Candle
from bot.predicted_client import (
    QtyIncrementError,
    VolumeCapError,
    make_client_order_id,
    quantize_qty,
    split_notional_slices,
    split_qty_slices,
)
from bot.strategy import (
    TrackedPosition,
    compute_mppm,
    evaluate_entries,
    evaluate_exits,
    evaluate_twap_topups,
)


def _make_candles(prices: list[float], vol_usd: float = 50000.0) -> list[Candle]:
    base_ms = 1766404800000
    return [
        Candle(
            open_time_ms=base_ms + i * 60000,
            open=p,
            high=p * 1.001,
            low=p * 0.999,
            close=p,
            quote_volume_usd=vol_usd,
        )
        for i, p in enumerate(prices)
    ]


class TestGarudaBot(unittest.TestCase):
    def test_bind_nonce_format_and_determinism(self) -> None:
        n1 = compute_bind_nonce("predicted-crypto-race-01", "acc_123", "agt_456")
        n2 = compute_bind_nonce("predicted-crypto-race-01", "acc_123", "agt_456")
        self.assertEqual(n1, n2)
        self.assertEqual(len(n1), 44)
        self.assertRegex(n1, r"^mf1:[a-z2-7]{40}$")

    def test_order_tagging_and_slicing(self) -> None:
        cid = make_client_order_id("AbCd1234", 7)
        self.assertEqual(cid, "mf1.abcd1234.7")
        with self.assertRaises(ValueError):
            make_client_order_id("bad", 1)

        slices = split_notional_slices(60000.0, 24500.0)
        self.assertEqual(len(slices), 3)
        self.assertAlmostEqual(sum(slices), 60000.0, places=2)
        self.assertTrue(all(s <= 24500.0 for s in slices))

        q_slices = split_qty_slices(10.0, 5000.0, 24500.0)
        self.assertEqual(len(q_slices), 3)
        self.assertAlmostEqual(sum(q_slices), 10.0, places=6)
        self.assertTrue(all(q * 5000.0 <= 24500.0 + 1e-6 for q in q_slices))

        # STRK-USD trades in 0.00001 increments; every slice & sum must align cleanly
        strk_slices = split_qty_slices(387028.97374, 0.0561, 3000.0, qty_increment=0.00001)
        self.assertGreater(len(strk_slices), 1)
        for q in strk_slices:
            self.assertEqual(round(q * 100000), q * 100000)
        self.assertAlmostEqual(sum(strk_slices), quantize_qty(387028.97374, 0.00001), places=5)

    def test_universe_validation(self) -> None:
        for forbidden in ("EURC-USD", "SOFID-USD", "XMR-USD"):
            self.assertNotIn(forbidden, VALIDATED_UNIVERSE)
        self.assertIn("VVV-USD", CATCHUP_SYMBOLS)
        self.assertNotIn("VVV-USD", SYMBOL_TO_BINANCE)
        for sym in CATCHUP_SYMBOLS:
            self.assertIn(sym, VALIDATED_UNIVERSE)
            if sym not in NON_BINANCE_SYMBOLS:
                self.assertIn(sym, SYMBOL_TO_BINANCE)
                self.assertEqual(BINANCE_TO_SYMBOL[SYMBOL_TO_BINANCE[sym]], sym)
        for sym in TIER1_DIP_SYMBOLS:
            self.assertIn(sym, CATCHUP_SYMBOLS)

    def test_mppm_gamma10(self) -> None:
        score = compute_mppm([0.001, 0.001], rf=0.0000375, gamma=10.0)
        self.assertGreater(score, 0.30)
        ruin = compute_mppm([-1.0, 0.01])
        self.assertEqual(ruin, -100.0)

    def test_exits_and_deadline_flatten(self) -> None:
        cfg = StrategyConfig()
        t0 = datetime(2026, 12, 23, 3, 30, 0, tzinfo=timezone.utc)
        tracked = {
            "BTC-USD": TrackedPosition("BTC-USD", entry_price=50000.0, peak_price=52000.0, opened_ts=t0.timestamp() - 600),
            "ETH-USD": TrackedPosition("ETH-USD", entry_price=1500.0, peak_price=1500.0, opened_ts=t0.timestamp() - 600),
            "SOL-USD": TrackedPosition("SOL-USD", entry_price=100.0, peak_price=101.0, opened_ts=t0.timestamp() - 185 * 60),
            "ADA-USD": TrackedPosition("ADA-USD", entry_price=1.0, peak_price=1.01, opened_ts=t0.timestamp() - 370 * 60),
            "STRK-USD": TrackedPosition("STRK-USD", entry_price=100.0, peak_price=101.5, opened_ts=t0.timestamp() - 3000),
        }
        # BTC: peak +4.0% (>= 3.5% arm), pullback 52000 -> 51100 is 1.73% (>= 1.5%) => trailing_lock
        # ETH: 1500 -> 1440 is -4.0% (<= -3.5% hard stop) => stop_loss
        # SOL: held 185m (>= 180m) and price 98.5 < ema1h 100.0 * 0.988 => ema1h_momentum_loss
        # ADA: held 370m (>= 360m) => time_stop
        # STRK: above ema1h, healthy runner (+1.5%) => stays open
        acts = evaluate_exits(
            positions={"BTC-USD": 0.2, "ETH-USD": 5.0, "SOL-USD": 50.0, "ADA-USD": 1000.0, "STRK-USD": 10.0},
            tracked=tracked,
            prices={"BTC-USD": 51100.0, "ETH-USD": 1440.0, "SOL-USD": 98.5, "ADA-USD": 1.01, "STRK-USD": 101.5},
            now_utc=t0,
            split_profit_locked=False,
            cfg=cfg,
            ema1h_by_sym={"SOL-USD": 100.0, "STRK-USD": 100.5, "ADA-USD": 1.00},
        )
        reasons = {a.symbol: a.reason for a in acts}
        self.assertEqual(reasons["BTC-USD"], "trailing_lock")
        self.assertEqual(reasons["ETH-USD"], "stop_loss")
        self.assertEqual(reasons["SOL-USD"], "ema1h_momentum_loss")
        self.assertEqual(reasons["ADA-USD"], "time_stop")
        self.assertNotIn("STRK-USD", reasons)

        flat_acts = evaluate_exits(
            positions={"BTC-USD": 0.2},
            tracked=tracked,
            prices={"BTC-USD": 50400.0},
            now_utc=FLATTEN_UTC,
            split_profit_locked=False,
            cfg=cfg,
        )
        self.assertEqual(flat_acts[0].reason, "deadline_flatten")

    def test_hr_momentum_breakout_signal_and_sizing(self) -> None:
        cfg = StrategyConfig()
        # 500 bars: flat base 100.0, steady 4h uptrend +3.2%, then explosive 15m breakout +1.2% with 2.5x volume surge
        base = [100.0] * 300
        climb = [100.0 + 0.015 * i for i in range(1, 185)]  # ends at 102.76
        surge = [climb[-1] + 0.08 * i for i in range(1, 17)]  # 16 bars: ends at 104.04 (+1.25% 15m, +4.0% 4h)
        strk_prices = base + climb + surge  # 500 bars
        strk_candles = _make_candles(strk_prices, vol_usd=10000.0)
        # Boost trailing 5m volume to 30000/min => 150k 5m vol vs ~54k avg (~2.8x surge)
        strk_candles = strk_candles[:-5] + [
            Candle(c.open_time_ms, c.open, c.high, c.low, c.close, 30000.0) for c in strk_candles[-5:]
        ]

        btc_flat = [50000.0] * 500
        candles = {
            "BTC-USD": _make_candles(btc_flat),
            "STRK-USD": strk_candles,
        }
        now_utc = datetime(2026, 12, 23, 3, 30, 0, tzinfo=timezone.utc)
        acts = evaluate_entries(
            candles_by_sym=candles,
            positions={},
            last_exit_ts={},
            equity=100000.0,
            cash=100000.0,
            now_utc=now_utc,
            split_return=0.0,
            drawdown_paused_until_ts=0.0,
            cfg=cfg,
        )
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0].symbol, "STRK-USD")
        self.assertEqual(acts[0].engine, "hr_momentum_breakout")
        self.assertAlmostEqual(acts[0].target_notional_usd, 6000.0, places=2)

    def test_hr_momentum_blocks_btc_crash_and_low_volume(self) -> None:
        cfg = StrategyConfig()
        base = [100.0] * 300
        climb = [100.0 + 0.015 * i for i in range(1, 185)]
        surge = [climb[-1] + 0.08 * i for i in range(1, 17)]
        strk_prices = base + climb + surge
        # Illiquid pair (< $5k / 5m) must be rejected
        strk_low_vol = _make_candles(strk_prices, vol_usd=500.0)
        now_utc = datetime(2026, 12, 23, 3, 30, 0, tzinfo=timezone.utc)
        no_vol_acts = evaluate_entries(
            candles_by_sym={"BTC-USD": _make_candles([50000.0] * 500), "STRK-USD": strk_low_vol},
            positions={},
            last_exit_ts={},
            equity=100000.0,
            cash=100000.0,
            now_utc=now_utc,
            split_return=0.0,
            drawdown_paused_until_ts=0.0,
            cfg=cfg,
        )
        self.assertEqual(no_vol_acts, [])

        # Severe BTC crash (-6% over 4h) must block momentum breakout entries
        strk_surge_vol = _make_candles(strk_prices, vol_usd=30000.0)
        btc_crash = [50000.0] * 250 + [50000.0 * (1.0 - 0.00028 * i) for i in range(1, 251)]
        crash_acts = evaluate_entries(
            candles_by_sym={"BTC-USD": _make_candles(btc_crash), "STRK-USD": strk_surge_vol},
            positions={},
            last_exit_ts={},
            equity=100000.0,
            cash=100000.0,
            now_utc=now_utc,
            split_return=0.0,
            drawdown_paused_until_ts=0.0,
            cfg=cfg,
        )
        self.assertEqual(crash_acts, [])

    def test_hr_dual_snapback_engine_entry_and_exit_isolation(self) -> None:
        cfg = StrategyConfig()
        # Deep flushout + green 5m turn triggers hr_cap_tier_a initial TWAP tranche ($6000)
        base = [100.0] * 460
        dump = [100.0 - 0.13 * i for i in range(1, 36)]
        turn = [dump[-1] + 0.08 * i for i in range(1, 6)]
        zec_prices = base + dump + turn
        now_utc = datetime(2026, 12, 23, 7, 0, 0, tzinfo=timezone.utc)
        acts = evaluate_entries(
            candles_by_sym={"BTC-USD": _make_candles([50000.0] * 500), "ZEC-USD": _make_candles(zec_prices)},
            positions={},
            last_exit_ts={},
            equity=100000.0,
            cash=100000.0,
            now_utc=now_utc,
            split_return=0.0,
            drawdown_paused_until_ts=0.0,
            cfg=cfg,
        )
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0].symbol, "ZEC-USD")
        self.assertEqual(acts[0].engine, "hr_cap_tier_a")
        self.assertAlmostEqual(acts[0].target_notional_usd, 6000.0, places=2)

    def test_twap_topup_accumulates_to_target_weight_and_guards_losers(self) -> None:
        cfg = StrategyConfig()
        now_utc = datetime(2026, 12, 23, 7, 30, 0, tzinfo=timezone.utc)
        tracked = {
            "VVV-USD": TrackedPosition("VVV-USD", entry_price=29.5, peak_price=30.0, opened_ts=now_utc.timestamp() - 300),
            "HYPE-USD": TrackedPosition("HYPE-USD", entry_price=70.0, peak_price=70.0, opened_ts=now_utc.timestamp() - 300),
            "BTC-USD": TrackedPosition("BTC-USD", entry_price=47000.0, peak_price=47200.0, opened_ts=now_utc.timestamp() - 300),
        }
        # VVV: $3000 filled (< $24k target, +1.7% in profit) => top up $3000
        # HYPE: $3000 filled but down -3% from entry (< -1.5% guard) => do NOT average down
        # BTC: $23500 filled (>= 90% of $24k target) => already filled, no top-up
        acts = evaluate_twap_topups(
            positions={"VVV-USD": 100.0, "HYPE-USD": 44.0, "BTC-USD": 0.5, "ENA-USD": 1000.0},
            tracked={
                **tracked,
                "ENA-USD": TrackedPosition("ENA-USD", entry_price=0.12, peak_price=0.125, opened_ts=now_utc.timestamp() - 300, closing=True),
            },
            prices={"VVV-USD": 30.0, "HYPE-USD": 67.9, "BTC-USD": 47000.0, "ENA-USD": 0.125},
            equity=100000.0,
            cash=70000.0,
            now_utc=now_utc,
            split_return=0.0,
            drawdown_paused_until_ts=0.0,
            cfg=cfg,
        )
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0].symbol, "VVV-USD")
        self.assertEqual(acts[0].reason, "twap_topup")
        self.assertAlmostEqual(acts[0].target_notional_usd, 3000.0, places=2)

        # Closing position continues emitting finish_exit until completely flat
        closing_exits = evaluate_exits(
            positions={"ENA-USD": 1000.0},
            tracked={"ENA-USD": TrackedPosition("ENA-USD", 0.12, 0.125, now_utc.timestamp() - 300, closing=True)},
            prices={"ENA-USD": 0.121},
            now_utc=now_utc,
            split_profit_locked=False,
            cfg=cfg,
        )
        self.assertEqual(len(closing_exits), 1)
        self.assertEqual(closing_exits[0].reason, "finish_exit")

        # Snapback position must NOT exit on -3% (momentum SL) or ema1h loss
        tracked = {
            "ZEC-USD": TrackedPosition(
                "ZEC-USD", entry_price=100.0, peak_price=100.0, opened_ts=now_utc.timestamp() - 3600, engine="hr_cap_tier_a"
            )
        }
        exits = evaluate_exits(
            positions={"ZEC-USD": 100.0},
            tracked=tracked,
            prices={"ZEC-USD": 96.0},
            now_utc=now_utc,
            split_profit_locked=False,
            cfg=cfg,
            ema1h_by_sym={"ZEC-USD": 101.0},
        )
        self.assertEqual(exits, [])

    def test_volume_cap_fallback_buy_and_sell(self) -> None:
        from bot.market_data import MarketDataClient
        from bot.trader import BotStateStore, LiveTrader

        class FakeClient:
            def __init__(self) -> None:
                self.buys: list[tuple[str, float, str]] = []
                self.sells: list[tuple[str, float, str]] = []
                self.fail_inc_done: bool = False

            def place_market_buy(self, sym: str, notional_usd: float, cid: str) -> dict:
                if notional_usd > 4000.0:
                    raise VolumeCapError("volume_cap", max_qty=50.0)
                self.buys.append((sym, notional_usd, cid))
                return {"order": {"status": "accepted"}}

            def place_market_sell(self, sym: str, qty: float, cid: str) -> dict:
                if qty > 100.0 and sym != "STRK-USD":
                    raise VolumeCapError("volume_cap", max_qty=30.0)
                if qty > 40.0 and sym == "LTC-USD":
                    raise VolumeCapError("volume_cap", max_qty=30.0)
                if sym == "STRK-USD" and not self.fail_inc_done:
                    self.fail_inc_done = True
                    raise QtyIncrementError("qty_increment", increment=0.00001)
                self.sells.append((sym, qty, cid))
                return {"order": {"status": "accepted"}}

            def get_crypto_instruments(self) -> dict:
                return {}

        with tempfile.TemporaryDirectory() as tmp:
            store = BotStateStore(Path(tmp) / "state.json")
            client = FakeClient()
            trader = LiveTrader(
                client=client,  # type: ignore[arg-type]
                market=MarketDataClient(),
                state=store,
                commit8="abcd1234",
                handle="test",
                cfg=StrategyConfig(max_tranche_notional_usd=6000.0),
            )
            trader._submit_sliced_buy("LTC-USD", 6000.0, 100000.0, "xs_laggard_catchup", 43.0, 1000.0)
            self.assertEqual(len(client.buys), 1)
            self.assertAlmostEqual(client.buys[0][1], 50.0 * 43.0 * 0.90, places=2)
            self.assertIn("LTC-USD", store.tracked)

            store.tracked["LTC-USD"] = TrackedPosition("LTC-USD", 43.0, 44.0, 1000.0)
            trader._submit_sliced_sell("LTC-USD", 50.0, 1.0, 100000.0, 43.0, "trailing_lock", 1100.0)
            self.assertEqual(len(client.sells), 1)
            self.assertAlmostEqual(client.sells[0][1], 27.0, places=6)
            self.assertIn("LTC-USD", store.tracked)  # partial remaining stays tracked
            self.assertTrue(store.tracked["LTC-USD"].closing)

            # QtyIncrementError fallback retry cleanly re-quantizes and completes sell
            trader._qty_increments["STRK-USD"] = 1e-8
            trader._submit_sliced_sell("STRK-USD", 5000.1234567, 1.0, 100000.0, 0.056, "ema1h_momentum_loss", 1200.0)
            self.assertTrue(client.fail_inc_done)
            self.assertAlmostEqual(client.sells[-1][1], 5000.12345, places=6)

    def test_get_positions_parses_avg_cost_not_cost_basis(self) -> None:
        from bot.predicted_client import PredictedClient

        class StubClient(PredictedClient):
            def request_json(self, method: str, path: str, payload=None, retries: int = 3) -> dict:
                return {
                    "items": [
                        {
                            "symbol": "BTC-USD",
                            "qty": "0.29931511",
                            "avg_cost": "46969.65",
                            "cost_basis": "14058.72",
                            "mark_price": "47066.9",
                        }
                    ]
                }

        pos = StubClient(api_key="test").get_positions()["BTC-USD"]
        self.assertAlmostEqual(pos.avg_entry_price, 46969.65, places=2)
        self.assertAlmostEqual(pos.mark_price or 0.0, 47066.9, places=2)

    def test_trader_reconciles_twap_avg_cost_shift(self) -> None:
        from bot.market_data import MarketDataClient
        from bot.predicted_client import AccountSnapshot, PositionSnapshot, PredictedClient
        from bot.trader import BotStateStore, LiveTrader

        class FakeReconcileClient(PredictedClient):
            def __init__(self) -> None:
                super().__init__(api_key="test")
                self.buys: list[tuple[str, float]] = []

            def get_crypto_instruments(self) -> dict:
                return {"STRK-USD": {"qty_increment": "0.00001"}}

            def get_account(self) -> AccountSnapshot:
                return AccountSnapshot(equity=100000.0, cash=70000.0, buying_power=100000.0, seq=1)

            def get_positions(self) -> dict[str, PositionSnapshot]:
                return {
                    "STRK-USD": PositionSnapshot(
                        symbol="STRK-USD", qty=200000.0, avg_entry_price=0.0558, mark_price=0.0566
                    )
                }

            def place_market_buy(self, symbol: str, notional_usd: float, client_order_id: str) -> dict:
                self.buys.append((symbol, notional_usd))
                return {"order": {"status": "accepted"}}

        class FakeMarket(MarketDataClient):
            def fetch_batch_prices(self, symbols) -> dict[str, float]:
                return {"STRK-USD": 0.0566}

            def fetch_klines_1m(self, symbol: str, limit: int = 800):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            store = BotStateStore(Path(tmp) / "state.json")
            store.tracked["STRK-USD"] = TrackedPosition(
                symbol="STRK-USD", entry_price=0.0549, peak_price=0.0562, opened_ts=1798009439.0
            )
            fake_client = FakeReconcileClient()
            trader = LiveTrader(
                client=fake_client,
                market=FakeMarket(),
                state=store,
                commit8="abcd1234",
                handle="test",
            )
            trader._last_signal_bar_ts = 9999999999.0  # skip entry fetch in this tick
            trader.run_tick(datetime(2026, 12, 23, 7, 30, 0, tzinfo=timezone.utc))
            self.assertAlmostEqual(store.tracked["STRK-USD"].entry_price, 0.0558, places=6)
            self.assertAlmostEqual(store.tracked["STRK-USD"].peak_price, 0.0566, places=6)
            self.assertEqual(fake_client.buys, [("STRK-USD", 3000.0)])

    def test_sandbox_entrypoint_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bot_dir = tmp_path / "bot"
            out1 = tmp_path / "out1"
            out2 = tmp_path / "out2"
            bot_dir.mkdir()
            sample = {"handle": "test-agent", "order": {"id": "o1"}, "receipt": {"order_id": "o1"}}
            (bot_dir / "PREDICTED.json").write_text(json.dumps(sample), encoding="utf-8")

            for out_dir in (out1, out2):
                env = {"PATH": "", "MAKEFUN_BOT_DIR": str(bot_dir), "MAKEFUN_OUTPUT_DIR": str(out_dir)}
                res = subprocess.run(
                    [sys.executable, "-P", "-s", str(ROOT_DIR / "main.py")],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

            b1 = (out1 / "PREDICTED.json").read_bytes()
            b2 = (out2 / "PREDICTED.json").read_bytes()
            self.assertEqual(b1, b2)
            self.assertEqual(json.loads(b1.decode("utf-8"))["handle"], "test-agent")


if __name__ == "__main__":
    unittest.main()
