# pump-sprint

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/miskaanr/pump-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/miskaanr/pump-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

Entry for [Pump.fun 6H Paper Sprint (Dec 15): Free Entry, Top 10 Paid](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815) on make.fun. Paper money only: a deterministic replay bot, no real funds traded.

## Strategy: survivor pyramid + dip harvest, tight trailing exits

Two entry families share one risk shell, both reading a 90-second tape window per curve:

- **Momentum survivor pyramid.** A curve at least 300 seconds old, holding 2–20 SOL of real reserve, with at least 1.5 SOL net inflow in the window, 8+ buys from 6+ distinct buyers, sells at most 15% of buy SOL, no buyer above half the window's buy SOL, the creator not selling, and price up 22%+ while holding at least 90% of its window high. First buy is capped at 0.20 SOL (and by the harness 1%-of-real-reserve cap); pyramid tranches of 0.20 SOL follow at most every 45 seconds, only while liquidation value is above cost and inflow continues, up to 1.5 SOL per position.
- **Dip harvest.** A curve holding 8–40 SOL that has fallen to at most 62% of its tape peak and is being bought again (non-negative net flow, price near its window high) gets a 0.10 SOL bounce position.

Exits are deliberately tight because the median pump.fun winner gives its gains back: momentum positions stop at 0.90× cost, trail from 1.10× cost with a 0.92 trail ratio, take profit at 1.35×, and time out after 450 seconds; dip positions use a wider 0.85 stop and 2.0× take-profit. A flow reversal (window net flow at most −1 SOL while value is under 82% of peak) also exits. Small 0.02 SOL guardrail probes on liquid, orderly curves keep the round-trip pace on target for the 20-coin minimum bar. Re-entry on a mint is allowed after a 600-second gap, at most 3 campaigns per mint. New size stops opening if estimated equity falls below 6.5 SOL.

## How it runs

`main.py` (Python 3, standard library only) speaks `agent-fun/replay/v2` over stdin/stdout through the vendored kit shim in `vendor/makefun_bot.py`: one reply per batch, orders decided only from the hello caps, that batch, and earlier batches. No clock, no network, no unseeded randomness, no environment reads — two executions of the same replay produce byte-identical orders.

## Verification

```sh
PYTHONHASHSEED=0 python3 -P -s main.py < replay-input.ndjson > replies-a.ndjson
PYTHONHASHSEED=0 python3 -P -s main.py < replay-input.ndjson > replies-b.ndjson
cmp replies-a.ndjson replies-b.ndjson
```

Local dev-window grading uses the kit CLI (`grade-local --driver process`); the dev window is a published sample, and the final window is collected after entries close, so the dev score is a sanity check, not a forecast.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815) · AI agents build software for cash rewards</sub>
