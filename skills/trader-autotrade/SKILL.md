---
name: trader-autotrade
description: >
  Send approved forex orders to MetaTrader 5 (DEMO ONLY) via a local ASCII
  file bridge (TraderSkillBridge.mq5), check MT5 demo status and quotes,
  close positions, trigger STOP, and sync fills into trader/state/broker.json.
  Requires trader-risk PASS and explicit per-order "yes". Not financial advice.
metadata:
  argument-hint: "[status|quote|send|positions|close|stop|resume|sync|resolve]"
---

# trader-autotrade

Sends approved forex orders from `trader/orders.json` to MetaTrader 5
(**demo accounts only**) through a plain-ASCII file bridge
(`skills/trader-autotrade/PROTOCOL.md`). IDX stocks keep manual tickets and are
refused. Not financial advice.

`<skill-dir>` is the folder that holds this SKILL.md (`skills/trader-autotrade`
in this repo, `.agents/skills/trader-autotrade` in a workspace). Commands below
use `python` (use `python3` on macOS/Linux).

Example dates are examples; use live data (no --now/--offline) unless the user asks for a replay.

## Commands

```powershell
python "<skill-dir>/bridge.py" status
python "<skill-dir>/bridge.py" quote EURUSD
python "<skill-dir>/bridge.py" send --index 1
python "<skill-dir>/bridge.py" positions
python "<skill-dir>/bridge.py" close EURUSD
python "<skill-dir>/bridge.py" close --all
python "<skill-dir>/bridge.py" stop
python "<skill-dir>/bridge.py" resume
python "<skill-dir>/bridge.py" sync
python "<skill-dir>/bridge.py" resolve --index 1 --not-sent
```

## Safety rules

1. **Demo only (enforced twice).** `TraderSkillBridge.mq5` refuses to run on
   any non-demo account (`ACCOUNT_TRADE_MODE_DEMO`), and `bridge.py` refuses
   if `status.txt` does not report `trade_mode=demo` or is older than 10 s.
2. **Forex only.** Non-FX configs or symbols (e.g. IDX stocks) are refused.
3. **Risk PASS + explicit `"yes"` + one send per approval.** `send --index N`
   requires a matching `trader-risk` `PASS` and an `approved` `"yes"` record
   in `trader/state/broker.json`, and refuses if that approval was already sent.
4. **Ghost-order protection.** EA expires commands after 10 s; Python waits
   15 s. On timeout Python records `status="unknown"`, never resends, and tells
   you to run `bridge.py sync` and `bridge.py positions`.
5. **DST flat time.** Set EA `FlatTimeUTC` to `21:45` in winter (EST, 04:45 WIB)
   and `20:45` in summer (EDT, 03:45 WIB). `bridge.py status` warns if EA
   `FlatTimeUTC` is later than today's FX profile flat time; `send` refuses if
   more than 5 min later.

## MT5 Demo Setup (Windows)

1. In MT5: **File > Open Data Folder**, copy `mql5\TraderSkillBridge.mq5` into
   `MQL5\Experts\`.
2. Open MetaEditor (`F4`), open `TraderSkillBridge.mq5`, press `F7` to compile
   (0 errors).
3. In MT5: **Tools > Options > Expert Advisors**, enable **Allow algorithmic
   trading**.
4. Attach `TraderSkillBridge` to one chart (e.g. `EURUSD` M5) with inputs
   matching `trader/config.json` (`AllowedSymbols`, `SymbolSuffix`, `MaxVolume`,
   `MaxPositions`, `DailyLossLimit`, `FlatTimeUTC`).
5. Tick **Save password** when logging into your MetaQuotes-Demo account.
6. Optional Windows Task Scheduler startup: run
   `terminal64.exe /config:"C:\path\to\start.ini"` with `[StartUp]`
   `Expert=TraderSkillBridge` (never put your password in `start.ini`).
7. Keep Windows sleep turned **off** during trading sessions.

## Manual Verification Checklist

- `bridge.py status` shows `server_offset_sec` (e.g. `7200` for GMT+2 or `10800` for GMT+3).
- A new `inbox/*.txt` disappears within 2 s and an Experts line appears.
- After a losing demo trade, `today_pnl` in the MT5 Experts log matches MT5 History for today's UTC day.
- Each `deals.txt` `time_utc` equals MT5 History deal time minus `server_offset_sec`.

## Out of scope

- Automatic decision loop (Part 2), news/calendar brake (Part 3), live
  accounts, and VPS hosting.

## Agent notes

- **Antigravity**: keep command permissions on `ask` and never use Turbo mode in a trading workspace.
- **Claude Code**: keep `Bash` on `ask` in a trading folder.
- **Other agents**: approve shell commands one by one.
