# predicted-garuda-bot

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/mikhakrm-glitch/predicted-garuda-bot/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/mikhakrm-glitch/predicted-garuda-bot/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

Target-Weight TWAP High-Momentum Sleeve & Capitulation Snapback crypto trading bot for [predicted.gg](https://predicted.gg/a/garuda-alpha-quant) scanning 24 live crypto pairs (Binance Vision + Gate.io/Hyperliquid live feed including `VVV-USD`), continuously accumulating up to 4×24% (96% equity, 0x leverage) via per-minute TWAP top-ups to clear Kraken 1-minute `volume_cap`, with EMA-1h momentum rotation, trailing profit lock, and split profit protection.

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
