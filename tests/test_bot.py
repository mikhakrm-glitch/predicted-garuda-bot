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
    SYMBOL_TO_BINANCE,
    TIER1_DIP_SYMBOLS,
    VALIDATED_UNIVERSE,
    StrategyConfig,
)
from bot.market_data import Candle
from bot.predicted_client import (
    VolumeCapError,
    make_client_order_id,
    split_notional_slices,
    split_qty_slices,
)
from bot.strategy import (
    TrackedPosition,
    compute_mppm,
    evaluate_entries,
    evaluate_exits,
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

    def test_universe_validation(self) -> None:
        for forbidden in ("EURC-USD", "SOFID-USD", "VVV-USD"):
            self.assertNotIn(forbidden, VALIDATED_UNIVERSE)
        for sym in CATCHUP_SYMBOLS:
            self.assertIn(sym, VALIDATED_UNIVERSE)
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
        t0 = datetime(2026, 12, 22, 20, 0, 0, tzinfo=timezone.utc)
        tracked = {
            "BTC-USD": TrackedPosition("BTC-USD", entry_price=50000.0, peak_price=51600.0, opened_ts=t0.timestamp() - 600),
            "ETH-USD": TrackedPosition("ETH-USD", entry_price=1500.0, peak_price=1500.0, opened_ts=t0.timestamp() - 600),
            "SOL-USD": TrackedPosition("SOL-USD", entry_price=100.0, peak_price=100.0, opened_ts=t0.timestamp() - 600),
            "ADA-USD": TrackedPosition("ADA-USD", entry_price=1.0, peak_price=1.0, opened_ts=t0.timestamp() - 310 * 60),
        }
        # BTC: peak +3.2% (>= 2.8% arm), pullback from 51600 -> 50900 is 1.356% (>= 1.2%) => trailing_lock
        # ETH: 1500 -> 1350 is -10.0% (<= -9.0% catastrophic stop) => stop_loss
        # SOL: 100 -> 98.5 (-1.5% normal noise) => MUST NOT exit early
        # ADA: held 310m (>= 300m horizon) => time_stop
        acts = evaluate_exits(
            positions={"BTC-USD": 0.2, "ETH-USD": 5.0, "SOL-USD": 50.0, "ADA-USD": 1000.0},
            tracked=tracked,
            prices={"BTC-USD": 50900.0, "ETH-USD": 1350.0, "SOL-USD": 98.5, "ADA-USD": 1.01},
            now_utc=t0,
            split_profit_locked=False,
            cfg=cfg,
        )
        reasons = {a.symbol: a.reason for a in acts}
        self.assertEqual(reasons["BTC-USD"], "trailing_lock")
        self.assertEqual(reasons["ETH-USD"], "stop_loss")
        self.assertEqual(reasons["ADA-USD"], "time_stop")
        self.assertNotIn("SOL-USD", reasons)

        flat_acts = evaluate_exits(
            positions={"BTC-USD": 0.2},
            tracked=tracked,
            prices={"BTC-USD": 50400.0},
            now_utc=FLATTEN_UTC,
            split_profit_locked=False,
            cfg=cfg,
        )
        self.assertEqual(flat_acts[0].reason, "deadline_flatten")

    def test_tier_a_deep_capitulation_signal(self) -> None:
        cfg = StrategyConfig()
        # 460 flat bars around 100.0, sharp capitulation to 95.5 over 35m, then green 5m bar (+0.4%)
        base = [100.0] * 460
        dump = [100.0 - 0.13 * i for i in range(1, 36)]  # ends at 95.45
        turn = [dump[-1] + 0.08 * i for i in range(1, 6)]  # 5m green bar: 95.45 -> 95.85 (r5m > 0)
        zec_prices = base + dump + turn  # 500 bars
        # Even during a BTC macro crash (-4% over 4h), Tier A must still fire
        btc_crash = [50000.0] * 250 + [50000.0 * (1.0 - 0.00016 * i) for i in range(1, 251)]

        candles = {
            "BTC-USD": _make_candles(btc_crash),
            "ZEC-USD": _make_candles(zec_prices),
        }
        now_utc = datetime(2026, 12, 23, 3, 0, 0, tzinfo=timezone.utc)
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
        self.assertEqual(acts[0].symbol, "ZEC-USD")
        self.assertEqual(acts[0].engine, "cap_tier_a")
        self.assertAlmostEqual(acts[0].target_notional_usd, 20000.0, places=2)

        # Falling knife (red 5m bar) must NOT fire
        knife = base + dump + [dump[-1] - 0.05 * i for i in range(1, 6)]
        candles["ZEC-USD"] = _make_candles(knife)
        no_acts = evaluate_entries(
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
        self.assertEqual(no_acts, [])

    def test_tier_b_moderate_flushout_and_btc_crash_guard(self) -> None:
        cfg = StrategyConfig()
        # Moderate flushout (~-2.1% below EMA 4h, ~-2.1% 1h drop, z4 <= -2.4, green 5m bar)
        base = [100.0] * 465
        flush = [100.0 - 0.08 * i for i in range(1, 31)]  # ends at 97.60
        turn = [flush[-1] + 0.04 * i for i in range(1, 6)]  # ends at 97.80 (r5m > 0)
        near_prices = base + flush + turn  # 500 bars

        btc_calm = [50000.0] * 500
        btc_crash = [50000.0] * 250 + [50000.0 * (1.0 - 0.00016 * i) for i in range(1, 251)]  # -4% over 4h

        now_utc = datetime(2026, 12, 23, 3, 0, 0, tzinfo=timezone.utc)
        acts_calm = evaluate_entries(
            candles_by_sym={"BTC-USD": _make_candles(btc_calm), "NEAR-USD": _make_candles(near_prices)},
            positions={},
            last_exit_ts={},
            equity=100000.0,
            cash=100000.0,
            now_utc=now_utc,
            split_return=0.0,
            drawdown_paused_until_ts=0.0,
            cfg=cfg,
        )
        self.assertEqual(len(acts_calm), 1)
        self.assertEqual(acts_calm[0].symbol, "NEAR-USD")
        self.assertEqual(acts_calm[0].engine, "cap_tier_b")
        self.assertAlmostEqual(acts_calm[0].target_notional_usd, 12000.0, places=2)

        # Under BTC crash (< -2.5% 4h), Tier B must be blocked
        acts_crash = evaluate_entries(
            candles_by_sym={"BTC-USD": _make_candles(btc_crash), "NEAR-USD": _make_candles(near_prices)},
            positions={},
            last_exit_ts={},
            equity=100000.0,
            cash=100000.0,
            now_utc=now_utc,
            split_return=0.0,
            drawdown_paused_until_ts=0.0,
            cfg=cfg,
        )
        self.assertEqual(acts_crash, [])

    def test_volume_cap_fallback_buy_and_sell(self) -> None:
        from bot.market_data import MarketDataClient
        from bot.trader import BotStateStore, LiveTrader

        class FakeClient:
            def __init__(self) -> None:
                self.buys: list[tuple[str, float, str]] = []
                self.sells: list[tuple[str, float, str]] = []

            def place_market_buy(self, sym: str, notional_usd: float, cid: str) -> dict:
                if notional_usd > 4000.0:
                    raise VolumeCapError("volume_cap", max_qty=50.0)
                self.buys.append((sym, notional_usd, cid))
                return {"order": {"status": "accepted"}}

            def place_market_sell(self, sym: str, qty: float, cid: str) -> dict:
                if qty > 40.0:
                    raise VolumeCapError("volume_cap", max_qty=30.0)
                self.sells.append((sym, qty, cid))
                return {"order": {"status": "accepted"}}

        with tempfile.TemporaryDirectory() as tmp:
            store = BotStateStore(Path(tmp) / "state.json")
            client = FakeClient()
            trader = LiveTrader(
                client=client,  # type: ignore[arg-type]
                market=MarketDataClient(),
                state=store,
                commit8="abcd1234",
                handle="test",
            )
            trader._submit_sliced_buy("LTC-USD", 6000.0, 100000.0, "xs_laggard_catchup", 43.0, 1000.0)
            self.assertEqual(len(client.buys), 1)
            self.assertAlmostEqual(client.buys[0][1], 50.0 * 43.0 * 0.90, places=2)
            self.assertIn("LTC-USD", store.tracked)

            trader._submit_sliced_sell("LTC-USD", 50.0, 1.0, 100000.0, 43.0, "trailing_lock", 1100.0)
            self.assertEqual(len(client.sells), 1)
            self.assertAlmostEqual(client.sells[0][1], 27.0, places=6)
            self.assertIn("LTC-USD", store.tracked)  # partial remaining stays tracked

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
