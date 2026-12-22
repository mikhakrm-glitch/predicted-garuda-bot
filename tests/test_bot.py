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
            "BTC-USD": TrackedPosition("BTC-USD", entry_price=50000.0, peak_price=50500.0, opened_ts=t0.timestamp() - 600),
            "ETH-USD": TrackedPosition("ETH-USD", entry_price=1500.0, peak_price=1500.0, opened_ts=t0.timestamp() - 600),
        }
        # Trailing stop on BTC (peak 50500 -> 50300 is 0.396% drop >= 0.28%, peak gain 1% >= 0.65%)
        # Hard stop on ETH (1500 -> 1480 is -1.33% <= -1.0%)
        acts = evaluate_exits(
            positions={"BTC-USD": 0.2, "ETH-USD": 5.0},
            tracked=tracked,
            prices={"BTC-USD": 50300.0, "ETH-USD": 1480.0},
            now_utc=t0,
            split_profit_locked=False,
            cfg=cfg,
        )
        reasons = {a.symbol: a.reason for a in acts}
        self.assertEqual(reasons["BTC-USD"], "trailing_lock")
        self.assertEqual(reasons["ETH-USD"], "stop_loss")

        flat_acts = evaluate_exits(
            positions={"BTC-USD": 0.2},
            tracked=tracked,
            prices={"BTC-USD": 50400.0},
            now_utc=FLATTEN_UTC,
            split_profit_locked=False,
            cfg=cfg,
        )
        self.assertEqual(flat_acts[0].reason, "deadline_flatten")

    def test_dip_rebound_entry_signal(self) -> None:
        cfg = StrategyConfig()
        # Construct 750 bars: flat around 100.0, sharp dip to 98.13 over 34m, then 16m bounce to 98.52
        base = [100.0] * 700
        dip = [100.0 - 0.055 * i for i in range(1, 35)]
        bounce = [dip[-1] * (1.0 + 0.00025 * i) for i in range(1, 17)]
        sol_prices = base + dip + bounce
        btc_prices = [50000.0 + i * 0.5 for i in range(750)]
        eth_prices = [1500.0 + i * 0.02 for i in range(750)]

        candles = {
            "BTC-USD": _make_candles(btc_prices),
            "ETH-USD": _make_candles(eth_prices),
            "SOL-USD": _make_candles(sol_prices),
        }
        now_utc = datetime(2026, 12, 22, 20, 0, 0, tzinfo=timezone.utc)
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
        self.assertTrue(any(a.symbol == "SOL-USD" and a.engine == "tier1_dip_rebound" for a in acts))

    def test_xs_catchup_entry_signal(self) -> None:
        cfg = StrategyConfig()
        # Market breadth >= 55% up over 6h, BTC & ETH up 1h, ADA lagged by > 1% then bounced
        up_prices = [100.0 + (0.005 * max(0, i - 380)) for i in range(750)]
        ada_prices = [100.0] * 730 + [100.0 + 0.03 * i for i in range(1, 21)]
        btc_prices = [50000.0 + (3.0 * max(0, i - 380)) for i in range(750)]
        eth_prices = [1500.0 + (0.10 * max(0, i - 380)) for i in range(750)]

        candles = {sym: _make_candles(up_prices) for sym in CATCHUP_SYMBOLS}
        candles["BTC-USD"] = _make_candles(btc_prices)
        candles["ETH-USD"] = _make_candles(eth_prices)
        candles["ADA-USD"] = _make_candles(ada_prices)

        now_utc = datetime(2026, 12, 22, 20, 0, 0, tzinfo=timezone.utc)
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
        self.assertTrue(any(a.symbol == "ADA-USD" and a.engine == "xs_laggard_catchup" for a in acts))

    def test_trend_bull_pullback_entry_signal(self) -> None:
        cfg = StrategyConfig()
        # Broad bull rally (+3.5% over 4h across >= 75% of symbols) followed by mild pullback & 16m bounce
        rally = [100.0] * 480 + [100.0 * (1.0 + 0.00015 * i) for i in range(1, 271)]
        pre = [100.0] * 480 + [100.0 * (1.0 + 0.00015 * i) for i in range(1, 245)]
        dip = [pre[-1] * (1.0 - 0.0005 * i) for i in range(1, 11)]
        bounce = [dip[-1] * (1.0 + 0.0002 * i) for i in range(1, 17)]
        sol_rally = pre + dip + bounce  # 480 + 244 + 10 + 16 = 750
        btc_rally = [50000.0] * 480 + [50000.0 * (1.0 + 0.00016 * i) for i in range(1, 271)]
        eth_rally = [1500.0] * 480 + [1500.0 * (1.0 + 0.00015 * i) for i in range(1, 271)]

        candles = {sym: _make_candles(rally) for sym in CATCHUP_SYMBOLS}
        candles["BTC-USD"] = _make_candles(btc_rally)
        candles["ETH-USD"] = _make_candles(eth_rally)
        candles["SOL-USD"] = _make_candles(sol_rally)

        now_utc = datetime(2026, 12, 22, 22, 45, 0, tzinfo=timezone.utc)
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
        self.assertTrue(any(a.symbol == "SOL-USD" and a.engine == "trend_bull_pullback" for a in acts))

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
