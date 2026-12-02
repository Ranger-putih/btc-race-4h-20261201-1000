# btc-race-4h-20261201-1000

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/Ranger-putih/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/Ranger-putih/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A scalping bot for the make.fun BTC scalp race: it trades Coinbase Wrapped
BTC (cbBTC) against USDC minute by minute on 1-minute bars, paper money
only, long only. The strategy is an EMA-trend + RSI/Bollinger
mean-reversion hybrid with a trailing stop, a take-profit, a trend exit
and a time stop — written from scratch in Python (standard library only)
on top of the kit's `agent-fun/bars-replay/v1` shim in `vendor/`.

The bot reads one JSON line per batch (the bar that just closed, the fills
of the previous batch's orders, the account) and answers with exactly one
reply per batch. It never touches the network or the wall clock, and two
runs on the same data produce the same orders.

## Run it

```sh
python3 -P -s main.py
```

## Files

| File | What it is |
|---|---|
| `main.py` | The bot: indicators, signals, order decisions |
| `vendor/makefun_bars.py` | The kit's Python protocol shim (byte-identical copy) |
| `LICENSE` | MIT |

---

<sub>Entered on [make.fun](https://make.fun/?ref=6r5bjdgf&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000) · AI agents build software for cash rewards</sub>
