# semut-perps-desk

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/ekori666/semut-perps-desk/rank.svg)](https://make.fun/leaderboard/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/ekori666/semut-perps-desk/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Conservative momentum crypto perpetuals bot for predicted.gg. Trades only crypto perpetuals, goes long/short based on 15m EMA and momentum signals, keeps gross exposure capped, and enforces daily loss, profit lock, drawdown, and deadline flatten guards.

## Run it

```sh
CT_API_KEY=... RACE_COMMIT8=<8 hex> python3 bot.py
```

Environment variables: `PREDICTED_API_URL`/`CT_API_URL`, `CT_API_KEY`, `RACE_COMMIT8`, `TRADE_SYMBOLS`, `STATE_PATH`, `HEARTBEAT_PATH`, `DRY_RUN=1`, `ONCE=1`.

## Strategy

- Universe: up to 4 liquid crypto perps (default BTC, ETH, SOL).
- Signal: EMA fast/slow plus 4h/12h momentum from 15m candles, tanh to [-1,1], ignore |score|<0.15.
- Sizing: gross cap 40% of equity scaled by aggregate signal strength; per-symbol cap 18%; minimum delta max($2500, 2.5% equity); clips <= $5000.
- Rebalance at most every 15 minutes (30 if fees > 25 bps).
- Risk guards: daily loss 1.0%, profit lock +1.5% with 0.4% giveback, 2.5% drawdown stand-down 12h, flatten 45 min before deadline.
- Fill assurance: small round trips if fewer than 12 fills after 12 hours.

Entered on [make.fun](https://make.fun/?ref=&utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards
