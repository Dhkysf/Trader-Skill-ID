# Trader Skill ID

Bahasa Indonesia: [README.md](README.md)

Day-trading analysis assistant for AI agents (Claude Code, OpenAI Codex, Google Antigravity, Hermes Agent, OpenCode, Pi, Qwen Code, DeepSeek Harness, and other Agent Skills agents) for Indonesian traders: Indonesian stocks (IDX/BEI) and 24/5 spot forex.

Free, MIT, no signup, no API key. Plain standard-library Python (3.8+) reading public data: Yahoo Finance charts and Indonesian financial RSS feeds.

One skill scans thousands of charts for setups. Another tracks breaking news. One watches a setup bar by bar for the entry moment, another sets your stop and target before you enter, and the Time Machine replays the rest of the session 10,000 times from the last 60 days before you risk any money.

No order goes through until you say yes. Orders are always manual, with paper trading as the default.

## Short glossary

- **ORB (Opening-Range Breakout)**: price closing above or below the opening range (first 15 minutes by default).
- **Range breakout**: rolling price box of the last 12 five-minute bars; signals when a bar closes outside the box.
- **Fresh / Stale**: signal <= 15 minutes old (fresh) vs. too old to chase (stale).
- **ATR**: average price movement over the last 14 bars, used to set stop distance.
- **Stop (stop-loss)**: the exit price if the setup fails, to cap your loss.
- **R**: initial risk unit per trade (1R = distance from entry to stop; 2R = twice that distance).
- **ARA/ARB**: Auto Rejection Atas / Bawah, daily upper and lower price limits on IDX stocks.
- **Pip**: smallest price increment for a forex pair (0.0001 for EURUSD; 0.01 for USDJPY; 1 for USDIDR).
- **Lot**: position size unit (100 shares on IDX; 100,000 base units in forex, minimum 0.01 lot).

## Skills per market

| Command | Job | Markets | What it does |
| --- | --- | --- | --- |
| `/trader-scanner` | Chart Scanner | IDX, Forex | Scans for daily setups, opening-range breakouts (ORB), and range breakouts. |
| `/trader-news` | News Monitor | IDX (RSS + price), Forex (price) | Tracks Indonesian RSS headlines and daily price moves. |
| `/trader-entry` | Entry Timer | IDX, Forex | Watches bars for ORB, level, and range setups, with fresh/stale labels. |
| `/trader-exit` | Exit Planner | IDX, Forex | Sets stop (including range and ATR stops) and target before entry, checking ticks and ARA/ARB. |
| `/trader-timemachine` | Time Machine | IDX, Forex | Runs 10,000 simulated sessions + past history over the last 60 days, including range setups. |
| `/trader-budget` | Budget Manager | IDX, Forex | Sizes lots to your budget and max loss per trade. |
| `/trader-risk` | Risk Manager | IDX, Forex | Checks every order against your rules: PASS or BLOCK with reasons. |
| `/trader-broker` | Order Executor | IDX, Forex | Renders manual order tickets and logs your explicit yes and fills. |
| `/trader-autotrade` | MT5 Demo Bridge | Forex | Sends `"yes"`-approved forex orders to MetaTrader 5 (demo accounts only) via a local file bridge. |
| `/trader-alerts` | Price Alerts | IDX, Forex | Rings when a price, stop, target, opening bell, or flat-by time hits. |
| `/trader-journal` | Journal & Edge | IDX, Forex | Rebuilds closed trades (FIFO) or reads CSV, then runs PSR/DSR/MinTRL edge checks and Kelly. |

Shared module: `/trader-core` - market rules, trading hours, holidays, tick rounding (`markets/*.json`), and stdlib quant statistics (`quant.py`).

Current version: 0.2.1 - see [CHANGELOG.md](CHANGELOG.md).

## Install

The skills write working files (`watchlist.json`, `plan.json`, `orders.json`, `state/`) into `trader\` inside your current folder. A dedicated folder keeps trading state out of your code repos.

In PowerShell, install the skills into your trading folder's `.agents\skills\` directory:

```powershell
python install.py --agent agents --dest E:\Projects\Trading-Lab
```

Claude Code: use `--agent claude`.

Updating to a new version:

```powershell
git pull
python install.py --agent agents --dest E:\Projects\Trading-Lab --force
```

For a forex workspace (`autotrade` + MT5 EA), this one command also upgrades `trader\config.json` and copies/recompiles the EA:

```powershell
git pull
python install.py --agent antigravity --dest "<Trading-FX>" --force --upgrade-config --mt5
```

Your `trader\` and `data\` folders are not touched.

Open that folder in your agent, start a new chat, and run `/trader-news BBCA` (see the table below for how each agent invokes skills).

Requires Python 3.8 or newer. Nothing to pip install.

To configure your workspace, copy an example config to `trader\config.json`:
- IDX: `skills\trader-budget\config.example.json`
- Forex: `skills\trader-budget\config.fx.example.json`

## Other agents

All skills follow the open [Agent Skills](https://agentskills.io/specification) standard. Every script imports `..\trader-core\market.py`, so `trader-core` must be installed as a sibling folder alongside the other skills. When using `npx skills add Dhkysf/Trader-Skill-ID`, make sure `trader-core` is included.

| Agent | Install command | How to call a skill | Where files go |
| --- | --- | --- | --- |
| Google Antigravity | `python install.py --agent antigravity --dest <folder>` or `agy plugin install https://github.com/Dhkysf/Trader-Skill-ID` | `/trader-news BBCA` | `.agents\skills\` or `~/.gemini/config/skills/` |
| Claude Code | `claude plugin marketplace add Dhkysf/Trader-Skill-ID` then `claude plugin install trader-skill-id@trader-skill-id` (or `python install.py --agent claude --dest <folder>`) | `/trader-skill-id:trader-news BBCA` (plugin) or `/trader-news BBCA` (local) | `.claude\skills\` or `~/.claude/skills/` |
| OpenAI Codex | `python install.py --agent agents --dest <folder>` | `$trader-news BBCA` or `/skills` | `.agents\skills\` or `~/.agents/skills/` |
| DeepSeek Harness | `python install.py --agent agents --dest <folder>` | `/trader-news` or ask in chat | `.agents\skills\` or `.dsh\skills\` |
| OpenCode | `python install.py --agent agents --dest <folder>` | ask in chat or `/trader-news` | `.agents\skills\` or `.opencode\skills\` / `~/.config/opencode/skills/` |
| Hermes Agent | `python install.py --agent hermes --dest <folder>` (or `--global`, or add `~/.agents/skills` to `skills.external_dirs` in `~/.hermes/config.yaml`) | `/trader-news BBCA` | `.agents\skills\` or `~/.hermes/skills/trading/` |
| Pi coding agent | `python install.py --agent agents --dest <folder>` | `/skill:trader-news BBCA` or ask in chat | `.agents\skills\` or `~/.agents/skills/` / `.pi\skills\` |
| Qwen Code | `python install.py --agent agents --dest <folder>` (requires a trusted workspace for project skills) | `/trader-news BBCA` or ask in chat | `.agents\skills\` or `.qwen\skills\` |
| Multi-agent CLI | `npx skills add Dhkysf/Trader-Skill-ID` (must include `trader-core`) | depends on agent | agent's skills folder |

Out of scope for this pack: agent-specific hooks, MCP servers, and public marketplace submissions.

## IDX stock list (`data\daftar-saham.csv`)

To scan the full IDX universe with `scan.py universe`:

1. Download "Daftar Saham" from `idx.co.id`.
2. Open it in Excel or LibreOffice and **Save As CSV UTF-8** to `data\daftar-saham.csv`.
3. Run `python skills\trader-scanner\scan.py universe --from data\daftar-saham.csv`.

## How to use it

Everything lands in `trader\` in your workspace, and each skill reads what the last one wrote:

```text
scanner -> news -> entry -> exit -> timemachine -> budget -> risk -> broker   (one trade)
alerts: stop, target, flat by the close                                       (while it is open)
news                                                                           (on a schedule)
```

Direct Python commands (Windows PowerShell; use `python3` and `/` on macOS/Linux):

```powershell
python skills\trader-scanner\scan.py universe --from data\daftar-saham.csv
python skills\trader-scanner\scan.py daily
python skills\trader-scanner\scan.py orb --at 10:15
python skills\trader-scanner\scan.py orb --session london
python skills\trader-scanner\scan.py range
python skills\trader-news\news.py --tickers BBCA --hours 12
python skills\trader-entry\entry.py check BBCA --setup orb
python skills\trader-entry\entry.py check EURUSD --setup range --side sell
python skills\trader-entry\entry.py watch BBCA --every 30
python skills\trader-exit\exit.py plan --stop or-mid --target 1R --write
python skills\trader-exit\exit.py plan --from trader\entry.json --stop atr:1.5 --target 2R --write
python skills\trader-timemachine\timemachine.py run --write
python skills\trader-budget\size.py --write
python skills\trader-risk\check.py
python skills\trader-broker\ticket.py show
python skills\trader-alerts\alerts.py add --from-plan
python skills\trader-alerts\alerts.py check
python skills\trader-journal\journal.py stats
```

For a SELL hit, pass `--side sell` to `entry.py`.

Run the offline test suite:

```powershell
.\check.bat nopause
python -m unittest discover -s tests -v
```

## Data and delay

- **IDX stocks (Yahoo Finance `.JK`)**: delayed by about 10 minutes.
- **Forex (Yahoo Finance `=X`)**: real-time (0-minute delay).
- **Free and unofficial**: Yahoo Finance's chart endpoint is not an official API; it can lag, change, or rate-limit you. Always verify prices in your broker app before acting.

## Changing rules

Market rules live in `skills\trader-core\markets\`, never hardcoded in scripts:

- **IDX ARA/ARB bands**: in `skills\trader-core\markets\idx.json`, the current rule is valid until `valid_until` (`2026-12-31`, Peraturan II-A, Kep-00158/BEI/10-2026). Update `auto_rejection` when IDX changes the rule.
- **Yearly IDX holidays**: update `holidays` and `calendar_years` (`[2026]`) in `skills\trader-core\markets\idx.json` each year.
- **Forex profile**: update supported pairs, default spreads, and DST rules in `skills\trader-core\markets\fx.json`.

## MT5 Demo Bridge (Forex)

Forex only and **demo accounts only** (`ACCOUNT_TRADE_MODE_DEMO`). Windows setup:

1. In MT5, open **File > Open Data Folder** and copy `skills\trader-autotrade\mql5\TraderSkillBridge.mq5` into `MQL5\Experts\`.
2. Open MetaEditor (`F4`) and compile `TraderSkillBridge.mq5` (`F7`, 0 errors).
3. In MT5, open **Tools > Options > Expert Advisors** and enable **Allow algorithmic trading**.
4. Attach the EA to one chart (e.g. `EURUSD` M5) with limits matching `trader\config.json` (`AllowedSymbols`, `SymbolSuffix`, `MaxVolume`, `MaxPositions`, `DailyLossLimit`, `FlatTimeUTC`: `21:45` UTC winter / `20:45` UTC summer).
5. Tick **Save password** when logging into your MetaQuotes-Demo account.
6. Optional: Windows Task Scheduler can launch `terminal64.exe /config:"C:\path\to\start.ini"` with `[StartUp]` `Expert=TraderSkillBridge` (never put your password in `start.ini`).
7. Keep Windows sleep turned **off** during trading sessions.

Out of scope for this version: automatic decision loop (Part 2), news/calendar brake (Part 3), live accounts, and VPS.

## Fine print

**Not financial advice.** This software reads public data and does arithmetic. It does not know your situation and cannot predict the future. Most people who day trade lose money. You can lose money. Decide for yourself, and consult a licensed professional if you need advice.

**No trade goes through until you say yes.** Only `/trader-broker` prepares order tickets, and only after `/trader-risk` passes that exact order and you type `yes` for it in the chat. Orders are always manual: you enter them in your broker app or platform yourself. Set any brokerage tool permission to `ask` in your agent, never `allow` / auto-approve, and never enable auto-run mode in a trading workspace.

**Paper first.** `"paper": true` and `"broker": "manual"` are the defaults in both `config.example.json` and `config.fx.example.json`.

**Forex only with a Bappebti-licensed broker.** For forex trading in Indonesia, use only a broker licensed and supervised by Bappebti (check the official Bappebti list before depositing).

**The Time Machine is a simulation, not a prediction.** It is built from the last 60 days of 5-minute bars. The future can bring earnings, halts, or headlines those 60 days never saw.

**A stop is a plan, not a guarantee.** In a fast market or across a gap (including the IDX lunch break), a stop can fill worse than its price.

**Taxes.** Nothing here is tax advice.

## Credits

Based on [Jakeschincariol/day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) (MIT), upstream commit 3d0f4ef.
Quantitative statistics in `trader-core/quant.py` are re-implemented in pure Python stdlib from [51bodila/quant-trading-math](https://github.com/51bodila/quant-trading-math) (MIT), Bailey & Lopez de Prado (2012, 2014), and Kelly (1956).

## License

MIT.
