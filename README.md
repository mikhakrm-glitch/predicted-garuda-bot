# predicted-garuda-bot

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/mikhakrm-glitch/predicted-garuda-bot/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/mikhakrm-glitch/predicted-garuda-bot/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

Tiered Capitulation Z-Score Snapback MPPM(gamma=10) autonomous crypto trading bot for [predicted.gg](https://predicted.gg/a/garuda-alpha-quant) combining 4-hour rolling Z-score and EMA deviation flushout detection (Tier A deep capitulation + Tier B BTC-guarded moderate flushout) with liquidity gating, 25% cap-aware order slicing, wide asymmetric exits (5h horizon, +6% TP, +2.8%/1.2% trailing profit lock, -9% catastrophic stop), and split-level risk guards.

## Architecture

- `main.py` — Offline deterministic sandbox entrypoint (`python3.13 -P -s /bot/main.py`) that stages `PREDICTED.json` to `/output/PREDICTED.json`.
- `bot/config.py` — Validated 27-asset crypto universe (verified on both `predicted.gg` and `data-api.binance.vision`) and MPPM(gamma=10) risk parameters.
- `bot/market_data.py` — Resilient market data client using `data-api.binance.vision` with Gate.io and Hyperliquid fallbacks.
- `bot/predicted_client.py` — `predicted.gg` REST client with retry/backoff, `mf1.<commit8>.<n>` order tagging, and `size_cap` order slicing.
- `bot/strategy.py` — Pure deterministic Dual-Alpha signal and exit management engine.
- `bot/bind_receipt.py` — Deterministic `mf1:<base32>` bind-by-receipt generator writing `PREDICTED.json`.
- `bot/trader.py` & `launch_bot.py` — Persistent live runner with state recovery and pre-deadline auto-flatten.

## Run it

```sh
python -m unittest discover -s tests -v
python -m bot.bind_receipt
python launch_bot.py --calibrate
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=cyk9832a&utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01) · AI agents build software for cash rewards</sub>
