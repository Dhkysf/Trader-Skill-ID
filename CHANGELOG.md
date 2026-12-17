# Changelog

All notable changes to Trader Skill ID are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- `trader-autotrade`: MT5 demo-only forex file bridge (`PROTOCOL.md`, `mql5/TraderSkillBridge.mq5`, `bridge.py`, `SKILL.md`) and `autotrade.py` runner (`run`, `report`, `replay`) with `dry_run`/`demo` mode, `or-opposite` stop default, edge/risk/global gates, `autotrade_state.json`, and `trader/autotrade/` working files.
- `trader-core/quant.py`: pure-Python stdlib quantitative statistics (skew, raw kurtosis, Sharpe, t-stat, PSR, expected max Sharpe, DSR, MinTRL, Kelly, drawdown, historical VaR/ES, profit factor, longest losing streak).
- `trader-journal` (`journal.py stats`): FIFO trade reconstruction from `trader/state/broker.json` and CSV import (including `;` and Indonesian decimal commas) with edge-check verdict.
- `trader-timemachine`: one-line PSR/MinTRL edge check after History when 10+ trades fired.
- `trader-budget`: informational Kelly line from `trader-journal` when 30+ closed trades exist (never raises size).

### Fixed
- `trader-journal`: `MinTRL` uses the luck benchmark (`expected_max_sharpe`, SR0) when `--trials` > 1 instead of 0.

## [0.2.1] - 2026-12-02

### Changed
- README install steps and intro are agent-neutral.

### Fixed
- `trader-entry` checks both buy and sell sides on forex `check`/`watch` when `--side` is omitted, picking the most recent trigger (and asking for `--side` on a same-bar tie).
- `trader-timemachine` keeps forex sessions with a late Sunday reopen when every bar from the plan's range start to the flat time is present.
- `trader-timemachine` uses forex-specific risk wording (`economic data releases, central bank news and spread spikes`) and prints `Based on N full sessions.` when 20+ sessions are used.

## [0.2.0] - 2026-11-30

### Added
- `install.py` (Python 3.8+ stdlib) to install all `trader-*` skills including `trader-core` into `.agents/skills/`, `.claude/skills/`, `~/.hermes/skills/trading/`, or `~/.gemini/config/skills/` with `--force` cleanup.
- Claude Code plugin and marketplace manifests (`.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`).
- `Agent notes` and live-data reminder across `SKILL.md` files, multi-agent install table and `data\daftar-saham.csv` steps in `README.md` and `README.en.md`, and Agent Skills spec + installer tests.
- Rolling range breakout setup (`--setup range`) in `trader-scanner` and `trader-entry`, plus fresh vs. stale trigger labels (`--fresh`).
- Range (`range-low`, `range-high`, `range-mid`) and ATR (`atr`, `atr:K`) stop rules in `trader-exit`, plus range setup replays in `trader-timemachine`.

### Changed
- Made all `SKILL.md` files agent-neutral and moved `argument-hint` into `metadata` for strict `skills-ref` compliance.
- `trader-exit` refuses stale `entry.json` triggers, `trader-entry` omits the `/trader-exit` next-step line on stale triggers, and FX `range` hits display pips beyond the base instead of `+0.00%`.

### Fixed
- `trader-timemachine` accepts forex ORB plans (`cf1cc80`).

## [0.1.0] - 2026-11-27

### Added
- Antigravity plugin manifest (`.antigravity-plugin/plugin.json`), `skills/` layout, `check.bat`, and `AGENTS.md`.
- `trader-core` market profile engine (`market.py`, `markets/idx.json`, `markets/fx.json`) for sessions, holidays, DST, overnight sessions, tick tables, ARA/ARB bands, and market capabilities.
- Full Indonesian stock (IDX/BEI) support across all 9 skills: Daftar Saham universe, Indonesian RSS news feeds, WIB sessions with lunch-break handling, 10-minute Yahoo delay notice, 100-share lots and broker fees, ARA/ARB checks, manual tickets, and offline IDX fixtures/tests.
- Full 24/5 spot forex support across the pipeline (`fx.json`, `config.fx.example.json`): London/NY ORB long and short scans, short entries and exits in pips, 0.01-lot and leverage/spread sizing, forex risk checks, manual forex tickets, 24-hour Time Machine replays, and offline forex fixtures/tests.
- Indonesian main `README.md` with plain-language glossary, `README.en.md`, and bilingual EN/ID triggers in every `SKILL.md`.

### Changed
- Rebranded from upstream `day-trader-skill` (commit `3d0f4ef`) to `Trader Skill ID` and ported `SKILL.md` files to Google Antigravity.
- Made `idx` the default market profile and unified currency-neutral money limits.
- Polished forex wording in script outputs (`Risk per unit`, `BEFORE you enter`, `close below a level`) without altering IDX output.

### Fixed
- Polite single-429 retry rule across all network calls.
- Stricter per-order `"yes"` parsing, risk PASS fingerprint covering market and stop, and buy/sell fee accounting in budget and portfolio fills.
- Holiday, calendar-year, and missing ARA/ARB rule checks without crashing.

### Removed
- US stock market profile, US-only tests/fixtures, and US-only `trader-analyst` and `trader-pelosi` skills.
