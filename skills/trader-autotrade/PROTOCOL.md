# MT5 File Bridge Protocol (Demo Only)

Plain-ASCII `key=value` file protocol between `bridge.py` (Python stdlib) and `TraderSkillBridge.mq5` (MQL5 Expert Advisor).

## 1. Folder and Encoding

- **Default folder**: `%APPDATA%\MetaQuotes\Terminal\Common\Files\TraderSkillID\`
  - MQL5 uses `FILE_COMMON` with relative path `TraderSkillID\...`.
  - Python resolves `%APPDATA%` and allows override via `--bridge-dir` or `config.json` `autotrade.bridge_dir`.
- **Encoding**: Plain ASCII text (`FILE_TXT | FILE_ANSI` in MQL5; `encoding="ascii"` / `"utf-8"` in Python), one `key=value` per line. No JSON in MQL5. Files the EA reads (`inbox/<id>.txt`, `STOP`) MUST use CRLF (`\r\n`) because MQL5 `FileReadString` in `FILE_TXT` mode reads up to `\r\n`. Python readers (`.strip()`) accept both LF and CRLF, and the EA also splits stray `\n`/`\r` as defence in depth.
- **Timestamps**: UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ` (e.g. `2026-11-26T08:20:05Z`).

### Allowed file names
Only `.txt`, `.tmp`, and the extension-less `STOP` are allowed in the bridge folder. Never use `.cmd`, `.bat`, `.exe`, `.dll`, `.com`, or `.ex5` (MT5 blocks executable extensions in `FileFindFirst` with error `5002` `ERR_WRONG_FILENAME`).

## 2. Subfolders and Files

### `inbox/<id>.txt` (Python -> EA)
Python writes `inbox/<id>.tmp` first, flushes, and atomically renames to `inbox/<id>.txt`. The EA only scans `*.txt` and never reads `.tmp`. `id` must be 1-64 chars using only letters, digits, `-`, and `_`; if invalid or missing, the EA moves the file to `inbox/bad/<original name>` and prints a line in the Experts tab.

Fields:
- `id`: unique command ID (e.g. `20261126082005-a1b2c3d4-0001`)
- `created_utc`: UTC ISO timestamp when written
- `action`: `open` | `close` | `close_all`
- `symbol`: broker symbol (after `autotrade.symbol_map` / `SymbolSuffix`, e.g. `EURUSDm`)
- `side`: `buy` | `sell` (required for `open`)
- `volume`: lot size (e.g. `0.01`, required for `open`)
- `sl`: stop-loss price (required > 0 for `open`)
- `tp`: take-profit price (required > 0 for `open`)
- `deviation_points`: max slippage in points (e.g. `20`)
- `comment`: short ASCII order comment

### `outbox/<id>.txt` (EA -> Python)
The EA writes `outbox/<id>.tmp` and moves/renames to `outbox/<id>.txt` (`FILE_COMMON | FILE_REWRITE`).

Fields:
- `id`: matching command ID
- `status`: `filled` | `placed` | `rejected` | `expired` | `error`
  - `placed` (`TRADE_RETCODE_PLACED`, 10008): market order accepted by broker, not yet filled. `bridge.py` records `status="placed"` like `unknown`, refuses resend, and `bridge.py sync` resolves it from `deals.txt` by position/order ticket.
- `retcode`: MT5 trade server retcode (`0` on local validation reject/expire)
- `ticket`: MT5 order/position ticket (`0` if not placed)
- `deal_ticket`: MT5 deal ticket (`0` if not filled)
- `price`: actual fill price (`0` if not filled, or `0` with `message=price pending` if history lookup is not ready yet)
- `volume`: actual filled volume (`0` if not filled)
- `sl`: stop-loss price
- `tp`: take-profit price
- `time_utc`: UTC ISO timestamp of result
- `message`: short ASCII reason or `ok`

### Command Expiry, Deduplication, and Ghost Orders
- **EA expiry**: if `TimeGMT() - created_utc > 10` seconds, the EA does not execute the command and writes `status=expired` to `outbox/<id>.txt`.
- **EA deduplication**: the EA records every processed `id` in `processed_ids.txt` (one ID per line) and never executes the same `id` twice.
- **Zero fill price**: if `status=filled` arrives with `price=0` (or `volume=0`), `bridge.py send` polls `deals.txt` by `deal_ticket` for up to 3 seconds; if still missing, it records `status="filled_price_pending"` (blocking resend) and tells the user to run `bridge.py sync`, which completes the fill idempotently by deal ticket. Any exception after `inbox/<id>.txt` is written still records `status="unknown"` for that `command_id`.
- **Resolving `unknown` / `placed` as `not_sent`**: `bridge.py resolve --index N --not-sent` marks an `unknown` or `placed` order as `not_sent` (with `--reason`), only if `status.txt` shows no open position for that symbol and `deals.txt` has no deal for that symbol at or after the command's `created_utc`. Once resolved, the user can approve and send a fresh ticket.

### `status.txt` (EA -> Python, rewritten every 2 s)
Rewritten atomically via `status.tmp` -> `status.txt`. On Windows, reading or replacing bridge files while the EA rewrites them can transiently hit `PermissionError` or `FileNotFoundError`, so `bridge.py` retries up to 10 times (0.1 s apart) before raising `BridgeError`.

Scalar fields:
- `time_utc`: current UTC ISO timestamp
- `login`: MT5 account login
- `server`: MT5 broker server name
- `trade_mode`: `demo` | `real` | `contest`
- `balance`: account balance
- `equity`: account equity
- `currency`: account currency (e.g. `USD`)
- `terminal_trade_allowed`: `0` | `1`
- `ea_trade_allowed`: `0` | `1`
- `stopped`: `0` | `1` (1 when `STOP` file is present)
- `flat_time_utc`: EA `FlatTimeUTC` input (`HH:MM`)
- `server_offset_sec`: trade server time minus UTC in seconds, rounded to nearest 15 min (e.g. `7200` or `10800`)
- `ea_version`: EA version string matching `#property version` / `EA_VERSION` in `TraderSkillBridge.mq5` and `EA_VERSION` in `bridge.py` (bump all three together whenever `TraderSkillBridge.mq5` changes)

Repeating lines:
- `position=<ticket>,<symbol>,<side>,<volume>,<open_price>,<sl>,<tp>,<profit>` (only positions matching EA `MagicNumber`; `symbol` is broker symbol)
- `quote=<symbol>,<bid>,<ask>,<spread_points>` (one per symbol in EA `AllowedSymbols` + `SymbolSuffix`)

### `deals.txt` (EA -> Python, append-only)
One comma-separated line per deal matching `MagicNumber` (`DEAL_ENTRY_IN`, `DEAL_ENTRY_OUT`, `DEAL_ENTRY_INOUT`):
`<deal_ticket>,<position_id>,<time_utc>,<symbol>,<side>,<volume>,<price>,<profit>,<commission>,<swap>`

- Appended by `OnTradeTransaction` (`TRADE_TRANSACTION_DEAL_ADD`). `time_utc` is `DEAL_TIME - server_offset_sec` (true UTC).
- **EA restart recovery**: in `OnInit()`, after verifying `ACCOUNT_TRADE_MODE_DEMO`, the EA calls `HistorySelect` for the current UTC day in server-time bounds (`UTC midnight + server_offset_sec` to `TimeTradeServer() + 60`) and appends any deal matching `MagicNumber` whose `deal_ticket` is not already in `deals.txt`.

### `STOP` (Kill Switch)
Empty or short text file at `<bridge_dir>\STOP`. While present, the EA closes all positions with its `MagicNumber` and refuses all new `open` commands until `STOP` is deleted (`bridge.py resume`).

## 3. Demo-Only and Safety Rules

1. **Demo-only enforced twice**:
   - EA refuses to initialize or trade unless `AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO`. No input can disable this.
   - Python refuses any command if `status.txt` `trade_mode != demo` or heartbeat age > 10 s.
2. **Broker symbol mapping**:
   - Config `autotrade.symbol_map` (e.g. `{"EURUSD": "EURUSDm"}`) and EA `SymbolSuffix` (e.g. `"m"`).
   - `inbox/<id>.txt` carries the broker symbol; Python maps `status.txt` and `deals.txt` broker symbols back to pack symbols.
3. **Flat time & DST**:
   - NY rollover 16:45 ET = `21:45` UTC (winter/EST, 04:45 WIB) and `20:45` UTC (summer/EDT, 03:45 WIB).
   - `bridge.py status` warns if EA `flat_time_utc` is later than today's FX profile flat time; `bridge.py send` refuses if it is more than 5 minutes later.
