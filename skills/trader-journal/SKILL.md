---
name: trader-journal
description: >-
  Trade journal and statistical edge check ("rekap & uji edge") for Indonesian
  stocks (IDX) and spot forex. Rebuilds closed round-trip trades FIFO from
  trader/state/broker.json or reads a CSV export (including Indonesian ";" and
  decimal-comma exports from Excel or MT5), then computes Sharpe, PSR, DSR,
  MinTRL, Kelly, drawdown, VaR, profit factor, and losing streak. Use when the
  user asks "is my edge real", "rekap", "uji edge", "jurnal trading", "kelly",
  "sharpe", "how many trades do I need", or "berapa transaksi lagi".
metadata:
  argument-hint: "[stats] [--csv FILE] [--trials N]"
---

# trader-journal

`trader-journal` answers three questions from your actual closed trades:
1. Is my edge real (PSR, DSR, MinTRL)?
2. How many more trades do I need?
3. How much may I risk per trade (full / half Kelly)?

`<skill-dir>` is the folder that holds this `SKILL.md` (`skills/trader-journal` in this repo, `.agents/skills/trader-journal` or your agent's skills folder in a workspace). Commands below use `python` (use `python3` on macOS/Linux).

Example dates are examples; use live data (no --now/--offline) unless the user asks for a replay.

```powershell
python "<skill-dir>\journal.py" stats
python "<skill-dir>\journal.py" stats --csv trades.csv --trials 5
python "<skill-dir>\journal.py" stats --symbol BBCA --setup orb --since 2026-10-01
python "<skill-dir>\journal.py" stats --json
```

## What it reads

- `trader/state/broker.json`: matches `filled` orders FIFO per symbol. Planned risk comes from the matching `approved` entry order's `max_loss` (and `stop`). Trades without a stop are listed and skipped for R statistics.
- `--csv FILE`: reads a CSV with an `r` column, or `pnl` + `risk` columns (optional `symbol`, `setup`, `date` / `close_date`). Supports `;` delimiters and Indonesian decimal commas (`1,5` or `1.234,5`).
- `--trials N`: number of setups or parameter variants tried (default `1`). When `N > 1`, Deflated Sharpe Ratio (DSR) is checked alongside PSR.

## Verdict rules

- `edge looks real`: PSR >= 97.5 %, DSR >= 97.5 % (if `--trials > 1`), at least 60 trades, and `MinTRL <= trades`.
- `promising but unproven`: gate >= 80 %.
- `no evidence of edge`: otherwise.

## Example

```text
Journal & edge check: 30 closed trade(s) with R.
  Win rate: 46.7 % | Avg R (expectancy): +0.337 R | Profit factor: 1.66 | Sharpe/trade: 0.234 (t=1.28)
  PSR (chance the edge is above zero): 90.2 % (need 97.5 %)
  MinTRL (95 %): about 48 trades needed, you have 30
  Max drawdown: 2.00 R (1.99 % at 1 % risk) | Longest losing streak: 2
  Historical VaR 95 % per trade: 1.00 R (ES 1.00 R)
  Kelly per trade: full 18.5 % / half 9.2 % of account
Verdict: promising but unproven.
Educational, not financial advice.
```

## Out of scope

Automatic trading, option pricing, GARCH, HMM regimes, and pairs trading are out of scope.

## Safety

- Educational, not financial advice.
- Never places, cancels, or modifies any order.
- Kelly is informational only; `trader-budget` never raises position size above your configured limits.
