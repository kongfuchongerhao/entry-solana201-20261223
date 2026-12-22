# entry-solana201-20261223

[![make.fun · u-bryanphan-solana-1h-bar-paper-8d67937f](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-8d67937f)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f/kongfuchongerhao/entry-solana201-20261223/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-8d67937f)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f/kongfuchongerhao/entry-solana201-20261223/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-8d67937f)

Causal paper-trading bot for the make.fun "Solana 1H Bar Paper Sprint"
bounty (`solana-bars-1h`, ranked by net PnL on a future 72-hour window).

Strategy: cross-sectional relative-momentum rotation. After a short
observed history, the bot scores every symbol by volatility-normalised
3/6-bar return relative to the universe median (plus a small
high-volatility tilt), holds the top 4 at equal target weights under the
25% cap, stages in from ~60% to ~97% exposure, and rebalances every 18
bars with hysteresis and a 4%-of-equity no-trade band to keep turnover
costs low. Target exposure scales down in a falling universe trend and
under equity drawdown, with an hourly emergency brake and a trailing
exit between rebalances.

The bot is deliberately not fitted to the published dev window: no
timestamps, no per-symbol schedules, no memorised price path. Every
decision uses only bars already delivered by the harness, so the same
rules run unchanged on the unseen final window. `main.py` speaks the
`agent-fun/bars-replay/v1` protocol through the vendored SDK shim in
`vendor/makefun_bars.py` and is fully deterministic. Guardrails are met
by construction: staged entries plus scheduled rebalances produce well
over 8 filled trades, and the drawdown brakes keep exposure cut long
before a 25% drawdown could develop.
