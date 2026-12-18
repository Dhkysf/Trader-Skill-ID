#!/usr/bin/env python3
"""Forex auto-trading runner (DEMO ONLY) using the existing Trader-Skill-ID pipeline.

Not financial advice. Demo accounts only; never places live orders.
"""

import argparse
import bisect
import ctypes
import datetime
import gzip
import json
import os
import re
import statistics
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_SKILLS = os.path.dirname(_HERE)
for _sub in (
    "trader-core", "trader-entry", "trader-exit", "trader-timemachine",
    "trader-budget", "trader-risk", "trader-broker", "trader-journal",
):
    _p = os.path.join(_SKILLS, _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import market       # noqa: E402
import quant        # noqa: E402
import entry        # noqa: E402
import exit as exit_mod  # noqa: E402
import timemachine  # noqa: E402
import size         # noqa: E402
import check        # noqa: E402
import ticket       # noqa: E402
import journal      # noqa: E402
import bridge       # noqa: E402


class AutotradeError(Exception):
    pass


DEFAULT_CONFIG_PATH = "trader/config.json"
DEFAULT_STATE_PATH = "trader/state/broker.json"
DEFAULT_PORTFOLIO_PATH = "trader/portfolio.json"
DEFAULT_PRICES_PATH = "trader/prices.json"
DEFAULT_LOG_PATH = "trader/state/autotrade.jsonl"
DEFAULT_AT_STATE_PATH = "trader/state/autotrade_state.json"
DEFAULT_LOCK_PATH = "trader/state/autotrade.lock"
DEFAULT_BLACKOUT_PATH = "trader/state/blackout.json"
DEFAULT_WORK_DIR = "trader/autotrade"
EXAMPLE_FX_CONFIG_PATH = os.path.join(_SKILLS, "trader-budget", "config.fx.example.json")
SEND_TIMEOUT = 15.0
SEND_POLL = 0.2

DEFAULT_EDGE_GATE = {"min_history_trades": 20, "min_psr": 0.80, "min_avg_r": 0.0}
DEFAULT_AUTOTRADE = {
    "enabled": False,
    "mode": "dry_run",
    "fresh_minutes": 5,
    "max_trades_per_day": 2,
    "cooldown_minutes_after_loss": 60,
    "max_consecutive_losses": 3,
    "edge_gate": dict(DEFAULT_EDGE_GATE),
    "poll_seconds": 20,
    "bar_window_seconds": 90,
    "strategies": [],
}


# ---------------------------------------------------------------- time & I/O

def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)


def _fmt_utc(dt):
    return dt.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt_wib(dt_utc):
    return (dt_utc + datetime.timedelta(hours=7)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S+07:00")


def _parse_utc(text):
    if not text:
        return None
    s = str(text).strip()
    if s.endswith("Z"):
        s = s[:-1]
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


def _append_jsonl(path, row):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=True) + "\n")


def _log_event(log_path, now_utc, strategy, decision, reason, gates=None):
    row = {
        "time_utc": _fmt_utc(now_utc),
        "time_wib": _fmt_wib(now_utc),
        "strategy": strategy,
        "decision": decision,
        "reason": reason,
    }
    if gates is not None:
        row["gates"] = gates
    _append_jsonl(log_path, row)
    return row


def _fmt_console_line(row):
    wib_t = str(row.get("time_wib") or "")[11:19] or "?"
    return "%s WIB  %-18s  %-8s  %s" % (
        wib_t, row.get("strategy", "?"), row.get("decision", "?"), row.get("reason", ""),
    )


def _should_print_event(row):
    dec = row.get("decision")
    if dec != "skip":
        return True
    return str(row.get("reason") or "").startswith("alive")


def _print_event(row):
    print(_fmt_console_line(row), flush=True)


def _skip_key(reason):
    return re.sub(r"\d+", "N", str(reason))


def _log_skip(log_path, now_utc, sname, reason, log_state, gates=None):
    if log_state is None:
        return _log_event(log_path, now_utc, sname, "skip", reason, gates=gates)
    last_skip = log_state.setdefault("last_skip", {})
    last_hb = log_state.setdefault("last_hb", {})
    key = _skip_key(reason)
    if last_skip.get(sname) == key:
        prev_hb = last_hb.get(sname)
        if prev_hb is not None and (now_utc - prev_hb).total_seconds() >= 3600:
            last_hb[sname] = now_utc
            return _log_event(log_path, now_utc, sname, "skip", "alive, no new trigger")
        return None
    last_skip[sname] = key
    last_hb[sname] = now_utc
    return _log_event(log_path, now_utc, sname, "skip", reason, gates=gates)


def _log_late_skip(log_path, now_utc, sname, bar_start_ts, reason, log_state):
    if log_state is None:
        return _log_event(log_path, now_utc, sname, "skip", reason)
    late_logged = log_state.setdefault("late_logged", set())
    key = (sname, bar_start_ts)
    if key in late_logged:
        return None
    late_logged.add(key)
    log_state.setdefault("last_skip", {}).pop(sname, None)
    log_state.setdefault("last_hb", {})[sname] = now_utc
    return _log_event(log_path, now_utc, sname, "skip", reason)


def _log_refused(log_path, now_utc, sname, day_str, trig_bar_time, side, reason, log_state, gates=None):
    if log_state is None:
        return _log_event(log_path, now_utc, sname, "refused", reason, gates=gates)
    refused = log_state.setdefault("refused", set())
    rkey = (sname, day_str, trig_bar_time, side, re.sub(r"\d+(?:\.\d+)?", "N", str(reason)))
    if rkey in refused:
        return None
    refused.add(rkey)
    log_state.setdefault("last_skip", {}).pop(sname, None)
    log_state.setdefault("last_hb", {})[sname] = now_utc
    return _log_event(log_path, now_utc, sname, "refused", reason, gates=gates)


def _mark_active(log_state, sname, now_utc):
    if log_state is not None:
        log_state.setdefault("last_skip", {}).pop(sname, None)
        log_state.setdefault("last_hb", {})[sname] = now_utc


# ---------------------------------------------------------------- lock file

def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok and code.value == STILL_ACTIVE)
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_lock(lock_path, now_utc):
    if os.path.exists(lock_path):
        try:
            with open(lock_path, encoding="utf-8") as fh:
                data = json.load(fh)
            old_pid = data.get("pid")
            if _pid_alive(old_pid):
                raise AutotradeError(
                    "another autotrade runner is already active (pid=%s, started=%s, lock=%s)"
                    % (old_pid, data.get("started_utc", "?"), lock_path)
                )
        except (OSError, ValueError, TypeError):
            pass
    ticket.write_json(lock_path, {"pid": os.getpid(), "started_utc": _fmt_utc(now_utc)})


def release_lock(lock_path):
    try:
        if os.path.exists(lock_path):
            with open(lock_path, encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("pid") == os.getpid():
                os.remove(lock_path)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------- config & startup guards

def load_and_validate_config(config_path):
    cfg = ticket.read_json(config_path, "config", required=True)
    p = market.from_config(cfg)
    if not market.is_fx(p):
        raise AutotradeError("autotrade is forex-only (config market must be 'fx', got %r)" % p.get("id"))
    raw_at = cfg.get("autotrade") or {}
    if raw_at.get("enabled") is not True:
        raise AutotradeError("autotrade.enabled must be true in %s" % config_path)
    at = dict(DEFAULT_AUTOTRADE)
    at.update(raw_at)
    eg = dict(DEFAULT_EDGE_GATE)
    eg.update(raw_at.get("edge_gate") or {})
    at["edge_gate"] = eg
    mode = str(at.get("mode") or "dry_run").strip().lower()
    if mode not in ("dry_run", "demo"):
        raise AutotradeError("autotrade.mode must be 'dry_run' or 'demo' (got %r); live is never allowed" % mode)
    at["mode"] = mode
    return cfg, p, at


def _load_example_autotrade():
    with open(EXAMPLE_FX_CONFIG_PATH, encoding="utf-8") as fh:
        ex = json.load(fh)
    return ex["autotrade"]


def _load_raw_fx_config(config_path):
    if not os.path.isfile(config_path):
        raise AutotradeError("config not found: %s" % config_path)
    try:
        with open(config_path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as e:
        raise AutotradeError("invalid JSON in %s: %s" % (config_path, e))
    if not isinstance(cfg, dict):
        raise AutotradeError("config must be a JSON object: %s" % config_path)
    p = market.from_config(cfg)
    if not market.is_fx(p):
        raise AutotradeError("autotrade config upgrade is forex-only (config market must be 'fx', got %r)" % p.get("id"))
    return cfg


def find_missing_autotrade_keys(cfg, example_at=None):
    ex_at = example_at if example_at is not None else _load_example_autotrade()
    at = cfg.get("autotrade")
    if not isinstance(at, dict):
        missing = []
        for k, v in ex_at.items():
            missing.append("autotrade.%s" % k)
            if isinstance(v, dict):
                for sk in v:
                    missing.append("autotrade.%s.%s" % (k, sk))
        return missing
    missing = []
    for k, v in ex_at.items():
        if k not in at:
            missing.append("autotrade.%s" % k)
            if isinstance(v, dict):
                for sk in v:
                    missing.append("autotrade.%s.%s" % (k, sk))
        elif isinstance(v, dict) and isinstance(at.get(k), dict):
            for sk in v:
                if sk not in at[k]:
                    missing.append("autotrade.%s.%s" % (k, sk))
    return missing


def upgrade_autotrade_config(config_path, now_utc=None):
    cfg = _load_raw_fx_config(config_path)
    ex_at = _load_example_autotrade()
    missing = find_missing_autotrade_keys(cfg, ex_at)
    if not missing:
        return {"added": [], "backup": None, "changed": False}

    ts = (now_utc or _utc_now()).strftime("%Y%m%d-%H%M%S")
    bak_path = "%s.bak-%s" % (config_path, ts)
    with open(config_path, "rb") as src, open(bak_path, "wb") as dst:
        dst.write(src.read())

    if not isinstance(cfg.get("autotrade"), dict):
        cfg["autotrade"] = {}
    at = cfg["autotrade"]
    added = []
    for k, v in ex_at.items():
        if k not in at:
            val = json.loads(json.dumps(v))
            if k == "mode":
                val = "dry_run"
            at[k] = val
            added.append("autotrade.%s" % k)
        elif isinstance(v, dict) and isinstance(at.get(k), dict):
            for sk, sv in v.items():
                if sk not in at[k]:
                    at[k][sk] = json.loads(json.dumps(sv))
                    added.append("autotrade.%s.%s" % (k, sk))

    tmp_path = config_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
        fh.write("\n")
        fh.flush()
    os.replace(tmp_path, config_path)
    return {"added": added, "backup": bak_path, "changed": True}


def cmd_config(a):
    if a.check:
        cfg = _load_raw_fx_config(a.config)
        missing = find_missing_autotrade_keys(cfg)
        if not missing:
            print("Config OK: all autotrade keys present in %s" % a.config)
            return 0
        print("Missing autotrade keys in %s:" % a.config)
        for k in missing:
            print("  - %s" % k)
        print("Run: autotrade.py config --upgrade --config %s" % a.config)
        return 1
    res = upgrade_autotrade_config(a.config)
    if not res["changed"]:
        print("Config up to date: nothing added to %s" % a.config)
        return 0
    print("Backup: %s" % res["backup"])
    print("Added %d key(s) to %s:" % (len(res["added"]), a.config))
    for k in res["added"]:
        print("  + %s" % k)
    return 0


def check_bridge_ready(bdir, now_utc):
    try:
        scalars, positions, quotes, age = bridge.read_status(bdir, now_utc)
    except (bridge.BridgeError, OSError) as e:
        raise AutotradeError(str(e))
    if scalars.get("terminal_trade_allowed") != "1" or scalars.get("ea_trade_allowed") != "1":
        raise AutotradeError(
            "algorithmic trading is disabled in MT5 (terminal=%s, ea=%s)"
            % (scalars.get("terminal_trade_allowed"), scalars.get("ea_trade_allowed"))
        )
    return scalars, positions, quotes, age


# ---------------------------------------------------------------- autotrade_state (one action per trigger)

def _load_at_state(path):
    doc = ticket.read_json(path, "autotrade state", required=False)
    if not isinstance(doc, dict):
        return {"acted": []}
    doc.setdefault("acted", [])
    return doc


def _has_acted_trigger(at_state, strat_name, day_str, setup, trig_bar_time, side):
    for rec in at_state.get("acted", []):
        if (
            rec.get("strategy") == strat_name
            and rec.get("date") == day_str
            and rec.get("trigger_bar_time") == trig_bar_time
            and rec.get("side") == side
        ):
            return rec
        if (
            setup == "orb"
            and rec.get("strategy") == strat_name
            and rec.get("date") == day_str
            and rec.get("decision") in ("sent", "filled", "placed", "unknown", "filled_price_pending")
        ):
            return rec
    return None


def _record_acted(at_state_path, at_state, strat_name, day_str, setup, trig_bar_time, side, decision, now_utc):
    at_state.setdefault("acted", []).append({
        "strategy": strat_name,
        "date": day_str,
        "setup": setup,
        "trigger_bar_time": trig_bar_time,
        "side": side,
        "decision": decision,
        "at_utc": _fmt_utc(now_utc),
    })
    ticket.write_json(at_state_path, at_state)


# ---------------------------------------------------------------- global gates

def _active_blackout(blackout_path, now_utc):
    if not blackout_path or not os.path.exists(blackout_path):
        return None
    try:
        with open(blackout_path, encoding="utf-8") as fh:
            windows = json.load(fh)
    except (OSError, ValueError) as e:
        return "blackout.json unreadable: %s" % e
    if not isinstance(windows, list):
        return None
    for w in windows:
        if not isinstance(w, dict):
            continue
        s = _parse_utc(w.get("start_utc"))
        e = _parse_utc(w.get("end_utc"))
        if s and e and s <= now_utc <= e:
            return w.get("reason") or "news/calendar blackout (%s..%s)" % (w.get("start_utc"), w.get("end_utc"))
    return None


def _unresolved_orders(state):
    orders = (state or {}).get("orders", [])
    resolved_cids = set()
    resolved_fps = set()
    for rec in orders:
        if rec.get("status") in ("filled", "not_sent"):
            if rec.get("command_id"):
                resolved_cids.add(rec["command_id"])
            elif rec.get("fingerprint"):
                resolved_fps.add(rec["fingerprint"])
    bad = []
    for rec in orders:
        if rec.get("status") in ("unknown", "placed", "filled_price_pending"):
            cid = rec.get("command_id")
            fp = rec.get("fingerprint")
            if cid and cid in resolved_cids:
                continue
            if not cid and fp and fp in resolved_fps:
                continue
            bad.append("%s(%s)" % (rec.get("symbol", "?"), rec.get("status")))
    return bad


def _closed_trades_stats(state, cfg, p, today_str, now_utc, usdidr=None):
    """Return (trades_today, realised_loss_today, consec_losses, last_loss_utc)."""
    trades = journal.reconstruct_broker(state, cfg=cfg, p=p, usdidr=usdidr)
    fill_times = []
    for rec in (state or {}).get("orders", []):
        if rec.get("status") == "filled" and rec.get("at"):
            t = _parse_utc(rec.get("at"))
            if t is not None:
                fill_times.append((ticket.rec_day(rec), market.base_symbol(p, rec.get("symbol")), t))

    realised_today = 0.0
    for tr in trades:
        if tr.get("close_date") == today_str:
            realised_today += float(tr.get("pnl") or 0.0)

    consec_losses = 0
    for tr in reversed(trades):
        if float(tr.get("pnl") or 0.0) < 0:
            consec_losses += 1
        else:
            break

    last_loss_utc = None
    for tr in reversed(trades):
        if float(tr.get("pnl") or 0.0) < 0:
            cd = tr.get("close_date")
            sym = tr.get("symbol")
            for f_day, f_sym, f_utc in reversed(fill_times):
                if f_day == cd and f_sym == sym:
                    last_loss_utc = f_utc
                    break
            if last_loss_utc is None and cd:
                try:
                    last_loss_utc = datetime.datetime.strptime(cd, "%Y-%m-%d")
                except ValueError:
                    pass
            break

    # Count unique entry trades today: closed round-trips opened today + any open/pending entry sends
    closed_today = sum(1 for tr in trades if tr.get("open_date") == today_str)
    seen_entries = set()
    for rec in (state or {}).get("orders", []):
        if ticket.rec_day(rec) == today_str and rec.get("status") in ("sent", "placed", "filled", "unknown", "filled_price_pending"):
            if rec.get("kind", "entry") != "exit":
                key = rec.get("command_id") or rec.get("fingerprint") or "%s:%s:%s" % (rec.get("symbol"), rec.get("side"), rec.get("at"))
                seen_entries.add(key)
    done_today = max(closed_today, len(seen_entries) if not closed_today else closed_today)
    return done_today, max(0.0, -realised_today), consec_losses, last_loss_utc


def check_global_gates(cfg, p, at, bdir, state, now_utc, today_str, blackout_path, usdidr=None):
    """Return (ok, reason, gates_dict)."""
    stop_path = os.path.join(bdir, "STOP")
    if os.path.isfile(stop_path):
        return False, "STOP file present in %s" % bdir, {"stop_file": True}

    bo = _active_blackout(blackout_path, now_utc)
    if bo:
        return False, "blackout active: %s" % bo, {"blackout": bo}

    try:
        scalars, positions, quotes, age = check_bridge_ready(bdir, now_utc)
    except AutotradeError as e:
        return False, str(e), {"bridge_ok": False}

    if scalars.get("stopped") == "1":
        return False, "EA reports stopped=1", {"stopped": 1}

    unresolved = _unresolved_orders(state)
    if unresolved:
        return False, "unresolved orders pending sync: %s" % ", ".join(unresolved), {"unresolved": unresolved}

    max_pos = int(at.get("max_positions") or 1)
    if len(positions) >= max_pos:
        return False, "open position(s) already active (%d >= %d)" % (len(positions), max_pos), {"open_positions": len(positions)}

    trades_today, loss_today, consec_losses, last_loss_utc = _closed_trades_stats(
        state, cfg, p, today_str, now_utc, usdidr=usdidr
    )
    max_trades = int(at.get("max_trades_per_day") or 2)
    if trades_today >= max_trades:
        return False, "max_trades_per_day reached (%d >= %d)" % (trades_today, max_trades), {"trades_today": trades_today}

    max_consec = int(at.get("max_consecutive_losses") or 3)
    if consec_losses >= max_consec:
        return False, "max_consecutive_losses reached (%d >= %d)" % (consec_losses, max_consec), {"consecutive_losses": consec_losses}

    cooldown_min = float(at.get("cooldown_minutes_after_loss") or 60)
    if last_loss_utc is not None and cooldown_min > 0:
        mins_since_loss = (now_utc - last_loss_utc).total_seconds() / 60.0
        if mins_since_loss < cooldown_min:
            return False, "cooldown after loss (%.1fm < %.0fm)" % (mins_since_loss, cooldown_min), {"cooldown_rem_min": round(cooldown_min - mins_since_loss, 1)}

    max_daily = ticket._f(cfg.get("max_daily_loss"))
    if max_daily is not None and max_daily > 0 and loss_today >= max_daily - 1e-9:
        return False, "max_daily_loss reached (%.2f >= %.2f)" % (loss_today, max_daily), {"loss_today": loss_today}

    gates = {
        "heartbeat_age_s": round(age, 1),
        "open_positions": len(positions),
        "trades_today": trades_today,
        "loss_today": round(loss_today, 2),
        "consecutive_losses": consec_losses,
    }
    return True, "ok", gates


# ---------------------------------------------------------------- chart & session helpers

_OFFLINE_CACHE = {}


def _find_offline_path(offline_dir, sym, p):
    cand = None
    if os.path.isdir(offline_dir):
        for fn in sorted(os.listdir(offline_dir)):
            if fn.upper().startswith(sym.upper()) and (fn.endswith(".json") or fn.endswith(".json.gz")):
                cand = os.path.join(offline_dir, fn)
                break
    return cand


def _load_offline_cached(offline_dir, sym, p):
    """Load, parse, and cache an offline fixture file for fast no-lookahead slicing."""
    key = ("dir", os.path.abspath(offline_dir), sym)
    if key in _OFFLINE_CACHE:
        return _OFFLINE_CACHE[key]
    try:
        raw = timemachine.read_offline(offline_dir, sym, p=p)
    except timemachine.TMError:
        path = _find_offline_path(offline_dir, sym, p)
        if not path:
            raise AutotradeError("no offline fixture for %s in %s" % (sym, offline_dir))
        if path.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                raw = fh.read()
        else:
            with open(path, encoding="utf-8") as fh:
                raw = fh.read()
    doc = json.loads(raw)
    full_chart = entry.parse_chart(raw, sym, p=p)
    close_ts = [int(b["t"]) + 300 for b in full_chart.get("bars", [])]
    val = (doc, full_chart, close_ts)
    _OFFLINE_CACHE[key] = val
    return val


def _slice_chart_doc(doc, now_utc):
    """Return JSON string of `doc` filtered to bars closed by `now_utc`."""
    res = dict(doc["chart"]["result"][0])
    ts_list = res.get("timestamp") or []
    now_ts = int(now_utc.replace(tzinfo=datetime.timezone.utc).timestamp())
    keep_idx = [i for i, t in enumerate(ts_list) if int(t) + 300 <= now_ts]
    res["timestamp"] = [ts_list[i] for i in keep_idx]
    ind = (res.get("indicators") or {}).get("quote") or []
    if ind:
        q = dict(ind[0])
        for k in ("open", "high", "low", "close", "volume"):
            if k in q and isinstance(q[k], list):
                q[k] = [q[k][i] for i in keep_idx]
        res["indicators"] = {"quote": [q]}
    return json.dumps({"chart": {"result": [res]}})


def _slice_chart_to_now(raw_text, now_utc):
    """Filter Yahoo chart JSON bars to <= now_utc (for offline/replay no-lookahead)."""
    return _slice_chart_doc(json.loads(raw_text), now_utc)


def _fetch_chart_raw(sym, p, offline_dir=None, now_utc=None):
    if offline_dir:
        try:
            raw = timemachine.read_offline(offline_dir, sym, p=p)
        except timemachine.TMError:
            cand = None
            if os.path.isdir(offline_dir):
                for fn in sorted(os.listdir(offline_dir)):
                    if fn.upper().startswith(sym.upper()) and (fn.endswith(".json") or fn.endswith(".json.gz")):
                        cand = os.path.join(offline_dir, fn)
                        break
            if not cand:
                raise AutotradeError("no offline fixture for %s in %s" % (sym, offline_dir))
            if cand.endswith(".gz"):
                with gzip.open(cand, "rt", encoding="utf-8") as fh:
                    raw = fh.read()
            else:
                with open(cand, encoding="utf-8") as fh:
                    raw = fh.read()
        if now_utc is not None:
            raw = _slice_chart_to_now(raw, now_utc)
        return raw
    return timemachine.fetch_chart(sym, p=p)


def _has_closed_bar(chart, expected_bar_start_ts):
    return any(int(b.get("t", 0)) == expected_bar_start_ts for b in chart.get("bars", []))


def _in_strategy_window(p, cfg, strat, now_utc):
    local = market.to_local(p, now_utc)
    day = local.date()
    if not market.is_trading_day(p, day) and not market.trading_day_window(p, day):
        return False, "market closed"
    sess_name = strat.get("session")
    if sess_name and p.get("orb_sessions"):
        try:
            so = market.orb_session_open(p, sess_name, day)
        except ValueError as e:
            return False, str(e)
        if local < so:
            return False, "before %s session open (%s)" % (sess_name, so.strftime("%H:%M"))
    after_str = cfg.get("no_entries_after") or (p.get("defaults") or {}).get("no_entries_after")
    if after_str:
        hm = bridge._parse_hhmm(after_str)
        if hm is not None:
            cutoff = datetime.datetime.combine(day, datetime.time(hm // 60, hm % 60))
            if local >= cutoff:
                return False, "at/after no_entries_after (%s)" % after_str
    return True, "ok"


# ---------------------------------------------------------------- stop, edge gate, approval

def resolve_stop_rule(strat, side):
    setup = str(strat.get("setup") or "orb").lower()
    raw = strat.get("stop")
    if not raw:
        if setup == "orb":
            raw = "or-opposite"
        elif setup == "range":
            return None, "range-default"
        else:
            return None, "setup-default"
    if str(raw).strip().lower() == "or-opposite":
        resolved = "or-high" if side == "sell" else "or-low"
        return resolved, resolved
    return str(raw), str(raw)


def evaluate_edge_gate(tm_doc, edge_cfg):
    hist = tm_doc.get("history") or {}
    trades = hist.get("trades") or []
    n = len(trades)
    min_n = int(edge_cfg.get("min_history_trades", 20))
    min_psr = float(edge_cfg.get("min_psr", 0.80))
    min_avg_r = float(edge_cfg.get("min_avg_r", 0.0))

    if n < min_n:
        return False, "edge gate: history trades %d < %d" % (n, min_n), {"history_trades": n}
    rs = [float(t["R"] if "R" in t else t["r"]) for t in trades if t.get("R") is not None or t.get("r") is not None]
    if len(rs) < min_n:
        return False, "edge gate: R-multiple trades %d < %d" % (len(rs), min_n), {"history_trades": len(rs)}
    avg_r = statistics.mean(rs)
    sr = quant.sharpe(rs)
    sk = quant.sample_skew(rs)
    ku = quant.raw_kurtosis(rs)
    psr_val = quant.psr(sr, len(rs), sk, ku, benchmark=0.0) if sr is not None else 0.0
    if psr_val is None:
        psr_val = 0.0
    metrics = {"history_trades": len(rs), "psr": round(psr_val, 4), "avg_r": round(avg_r, 4)}
    if avg_r <= min_avg_r:
        return False, "edge gate: avg R %.3f <= %.3f (n=%d, PSR %.3f)" % (avg_r, min_avg_r, len(rs), psr_val), metrics
    if psr_val < min_psr:
        return False, "edge gate: PSR %.3f < %.3f (n=%d, avg R %.3f)" % (psr_val, min_psr, len(rs), avg_r), metrics
    return True, "ok", metrics


def _write_autotrade_approval(state_path, order, cfg, p, rv, now_utc, today_str, strat_name, reasons):
    state = ticket.load_state(state_path)
    loss, stop = ticket.max_loss(order, p=p, cfg=cfg, rv=rv)
    plain_s = ticket.plain(order, p=p, cfg=cfg, rv=rv)
    setup = (order.get("plan") or {}).get("setup") or order.get("setup")
    rec = {
        "at": ticket.local_iso(now_utc, p=p),
        "date": today_str,
        "index": 1,
        "fingerprint": ticket.fingerprint(order),
        "symbol": market.base_symbol(p, order.get("symbol")),
        "side": order.get("side"),
        "qty": order.get("qty"),
        "kind": ticket.kind_of(order, rv),
        "max_loss": loss,
        "stop": stop,
        "plain": plain_s,
        "status": "approved",
        "reply": "yes",
        "approved_by": "autotrade",
        "strategy": strat_name,
        "reasons": reasons,
        "paper": bool(cfg.get("paper", True)),
        "broker": "mt5-demo",
    }
    if setup:
        rec["setup"] = setup
    state.setdefault("orders", []).append(rec)
    ticket.write_json(state_path, state)
    return rec


# ---------------------------------------------------------------- single cycle

def run_cycle(
    cfg, p, at, bdir, now_utc, expected_bar_start_ts,
    config_path=DEFAULT_CONFIG_PATH,
    state_path=DEFAULT_STATE_PATH,
    portfolio_path=DEFAULT_PORTFOLIO_PATH,
    prices_path=DEFAULT_PRICES_PATH,
    log_path=DEFAULT_LOG_PATH,
    at_state_path=DEFAULT_AT_STATE_PATH,
    blackout_path=DEFAULT_BLACKOUT_PATH,
    work_dir=DEFAULT_WORK_DIR,
    offline_dir=None,
    usdidr=None,
    log_late=True,
    log_state=None,
):
    """Run one evaluation cycle across enabled strategies. Returns list of logged events."""
    events = []
    today_str = market.to_local(p, now_utc).date().isoformat()
    state = ticket.load_state(state_path)
    at_state = _load_at_state(at_state_path)
    mode = at["mode"]
    fresh_min = int(at.get("fresh_minutes") or 5)
    edge_cfg = at.get("edge_gate") or DEFAULT_EDGE_GATE
    strategies = [s for s in (at.get("strategies") or []) if s.get("enabled", True)]

    try:
        ok_global, global_why, global_gates = check_global_gates(
            cfg, p, at, bdir, state, now_utc, today_str, blackout_path, usdidr=usdidr
        )
    except Exception as e:
        ev_err = _log_event(log_path, now_utc, "runner", "error", "global_gates: %s: %s" % (type(e).__name__, e))
        return [ev_err]

    chart_cache = {}
    for strat in strategies:
        sname = strat.get("name") or strat.get("symbol") or "unnamed"
        try:
            in_win, win_why = _in_strategy_window(p, cfg, strat, now_utc)
            if not in_win:
                continue

            sym = market.base_symbol(p, strat["symbol"])
            if sym not in chart_cache:
                if offline_dir:
                    doc, full_chart, close_ts = _load_offline_cached(offline_dir, sym, p)
                    if now_utc is not None:
                        now_ts = int(now_utc.replace(tzinfo=datetime.timezone.utc).timestamp())
                        lo = bisect.bisect_left(close_ts, now_ts - 48 * 3600)
                        cut = bisect.bisect_right(close_ts, now_ts)
                        chart = dict(full_chart, bars=full_chart["bars"][lo:cut])
                        raw_text = None
                    else:
                        chart = full_chart
                        raw_text = None
                    chart_cache[sym] = (raw_text, chart, doc)
                else:
                    raw_text = _fetch_chart_raw(sym, p)
                    chart = entry.parse_chart(raw_text, sym, p=p)
                    chart_cache[sym] = (raw_text, chart, None)
            raw_text, chart, doc = chart_cache[sym]

            if not _has_closed_bar(chart, expected_bar_start_ts):
                late_reason = "data late: expected 5m bar %d not yet in feed" % expected_bar_start_ts
                ev_skip = _log_late_skip(log_path, now_utc, sname, expected_bar_start_ts, late_reason, log_state) if log_late else None
                events.append(ev_skip or {
                    "time_utc": _fmt_utc(now_utc), "time_wib": _fmt_wib(now_utc),
                    "strategy": sname, "decision": "skip", "reason": late_reason,
                })
                continue

            setup = str(strat.get("setup") or "orb").lower()
            ev = entry.evaluate(
                chart, now_utc,
                setup=setup,
                or_minutes=int(strat.get("or_minutes") or 15),
                interval="5m",
                side=strat.get("side", "auto"),
                session_name=strat.get("session"),
                cfg=cfg, p=p,
                fresh_min=fresh_min,
            )
            pend = ev.get("_pending")
            if pend and int(pend.get("t", -1)) == expected_bar_start_ts:
                late_reason = "data late: %s pending" % entry.hm(pend["et"])
                ev_skip = _log_late_skip(log_path, now_utc, sname, expected_bar_start_ts, late_reason, log_state) if log_late else None
                events.append(ev_skip or {
                    "time_utc": _fmt_utc(now_utc), "time_wib": _fmt_wib(now_utc),
                    "strategy": sname, "decision": "skip", "reason": late_reason,
                })
                continue
            if ev.get("status") != "triggered":
                ev_skip = _log_skip(log_path, now_utc, sname, ev.get("reason") or ev.get("status", "waiting"), log_state)
                if ev_skip:
                    events.append(ev_skip)
                continue

            mins_since = int(ev.get("minutes_since") or 0)
            if mins_since > fresh_min:
                ev_skip = _log_skip(
                    log_path, now_utc, sname,
                    "stale trigger: %d min old > fresh_minutes %d" % (mins_since, fresh_min),
                    log_state,
                    gates={"minutes_since": mins_since, "fresh_minutes": fresh_min},
                )
                if ev_skip:
                    events.append(ev_skip)
                continue

            trig = ev["trigger"]
            trig_bar_time = trig.get("bar_start") or trig.get("time") or str(trig.get("bar_index"))
            side = ev.get("side", "buy")
            prior_act = _has_acted_trigger(at_state, sname, today_str, setup, trig_bar_time, side)
            if prior_act:
                ev_skip = _log_skip(
                    log_path, now_utc, sname,
                    "already acted on trigger %s (%s, %s)" % (trig_bar_time, side, prior_act.get("decision")),
                    log_state,
                )
                if ev_skip:
                    events.append(ev_skip)
                continue

            if not ok_global:
                ev_ref = _log_refused(log_path, now_utc, sname, today_str, trig_bar_time, side, global_why, log_state, gates=global_gates)
                if ev_ref:
                    events.append(ev_ref)
                continue

            os.makedirs(work_dir, exist_ok=True)
            entry_path = os.path.join(work_dir, "entry.json")
            plan_path = os.path.join(work_dir, "plan.json")
            orders_path = os.path.join(work_dir, "orders.json")
            risk_path = os.path.join(work_dir, "risk.json")

            edoc = entry.entry_doc(ev, now_utc)
            entry.write_json(entry_path, edoc)

            stop_arg, stop_label = resolve_stop_rule(strat, side)
            target_arg = strat.get("target") or "2R"
            exit_args = argparse.Namespace(
                from_path=entry_path, symbol=None, entry=None, or_high=None, or_low=None,
                or_minutes=None, setup=None, date=None, time=None, entry_bar=None,
                interval=None, side=None, stop=stop_arg, target=target_arg,
                flat_by=None, prev_close=None, config=config_path,
                offline=offline_dir, now=_fmt_utc(now_utc),
            )
            plan, _ = exit_mod.build_plan(exit_args, now_utc)
            ticket.write_json(plan_path, plan)

            if raw_text is None:
                raw_text = _slice_chart_doc(doc, now_utc) if (doc is not None and now_utc is not None) else json.dumps(doc)
            tm_doc = timemachine.time_machine(raw_text, plan, now_utc, replays=2000, seed=19, p=p)
            ok_edge, edge_why, edge_metrics = evaluate_edge_gate(tm_doc, edge_cfg)
            if not ok_edge:
                ev_ref = _log_refused(log_path, now_utc, sname, today_str, trig_bar_time, side, edge_why, log_state, gates=edge_metrics)
                if ev_ref:
                    events.append(ev_ref)
                continue

            size_cfg = dict(cfg)
            max_vol = ticket._f(at.get("max_volume"))
            if max_vol is not None:
                cur_max = ticket._f(size_cfg.get("max_lots"))
                size_cfg["max_lots"] = min(cur_max, max_vol) if cur_max is not None else max_vol

            portfolio = ticket.read_json(portfolio_path, "portfolio", required=False)
            cash = portfolio.get("cash") if isinstance(portfolio, dict) else None
            sized = size.size_trade(plan, size_cfg, cash=cash, today=today_str, usdidr=usdidr)
            if sized.get("qty", 0) <= 0:
                ev_ref = _log_refused(log_path, now_utc, sname, today_str, trig_bar_time, side, "sized qty <= 0", log_state, gates=edge_metrics)
                if ev_ref:
                    events.append(ev_ref)
                continue

            order = size.bracket_order(sized)
            size.write_orders(orders_path, [order], cfg, source="autotrade:%s" % sname, now_utc=now_utc)

            pdoc = ticket.read_json(prices_path, "prices", required=False) or {}
            prices, ptimes = check.load_prices(pdoc, p=p)
            prev_closes = check.load_prev_closes(pdoc, p=p)
            risk_res = check.check(
                [order], cfg, portfolio=portfolio, prices=prices, state=state,
                today=today_str, now=now_utc, price_times=ptimes, prev_closes=prev_closes, usdidr=usdidr,
            )
            risk_doc = dict(risk_res, date=today_str, checked_at=_fmt_utc(now_utc))
            ticket.write_json(risk_path, risk_doc)
            rv = risk_res["results"][0]
            if rv.get("verdict") != "PASS":
                why = "trader-risk BLOCK: %s" % "; ".join(rv.get("reasons") or [])
                ev_ref = _log_refused(log_path, now_utc, sname, today_str, trig_bar_time, side, why, log_state, gates=edge_metrics)
                if ev_ref:
                    events.append(ev_ref)
                continue

            gate_summary = dict(global_gates)
            gate_summary.update(edge_metrics)
            gate_summary.update({
                "stop_rule": stop_label,
                "qty": order.get("qty"),
                "minutes_since": mins_since,
            })

            if mode == "dry_run":
                _record_acted(at_state_path, at_state, sname, today_str, setup, trig_bar_time, side, "dry_run", now_utc)
                reason = "dry_run %s %s %s (stop=%s, PSR=%.2f, avgR=%.3f, n=%d)" % (
                    side, order.get("qty"), sym, stop_label,
                    edge_metrics["psr"], edge_metrics["avg_r"], edge_metrics["history_trades"],
                )
                _mark_active(log_state, sname, now_utc)
                events.append(_log_event(log_path, now_utc, sname, "dry_run", reason, gates=gate_summary))
                continue

            _write_autotrade_approval(
                state_path, order, cfg, p, rv, now_utc, today_str, sname, gate_summary
            )
            send_args = argparse.Namespace(
                config=config_path, bridge_dir=bdir, now=_fmt_utc(now_utc),
                orders=orders_path, risk=risk_path, state=state_path, portfolio=portfolio_path,
                index=1, deviation=20, timeout=SEND_TIMEOUT, poll=SEND_POLL,
            )
            rc = bridge.cmd_send(send_args)
            decision = "filled" if rc == 0 else "sent"
            _record_acted(at_state_path, at_state, sname, today_str, setup, trig_bar_time, side, decision, now_utc)

            sync_args = argparse.Namespace(
                config=config_path, bridge_dir=bdir, now=_fmt_utc(now_utc),
                state=state_path, portfolio=portfolio_path,
            )
            bridge.cmd_sync(sync_args)

            reason = "%s %s %s %s (stop=%s, PSR=%.2f, avgR=%.3f, n=%d)" % (
                decision, side, order.get("qty"), sym, stop_label,
                edge_metrics["psr"], edge_metrics["avg_r"], edge_metrics["history_trades"],
            )
            _mark_active(log_state, sname, now_utc)
            events.append(_log_event(log_path, now_utc, sname, decision, reason, gates=gate_summary))
            # One send per cycle; refresh global state
            ok_global = False
            global_why = "order sent this cycle"
        except Exception as e:
            events.append(_log_event(log_path, now_utc, sname, "error", "%s: %s" % (type(e).__name__, e)))

    return events


# ---------------------------------------------------------------- CLI commands

def cmd_run(a, now_fn=None, sleep_fn=None, max_iterations=None, offline_dir=None):
    clock = now_fn if now_fn is not None else _utc_now
    sleeper = sleep_fn if sleep_fn is not None else time.sleep
    cfg, p, at = load_and_validate_config(a.config)
    missing = find_missing_autotrade_keys(cfg)
    if missing:
        raise AutotradeError(
            "missing autotrade config key(s): %s. Run: autotrade.py config --upgrade --config %s"
            % (", ".join(missing), a.config)
        )
    bdir = bridge._resolve_bridge_dir(a.bridge_dir, cfg)
    now_utc = clock()
    acquire_lock(a.lock, now_utc)
    try:
        try:
            sync_args = argparse.Namespace(
                config=a.config, bridge_dir=bdir, now=_fmt_utc(now_utc),
                state=a.state, portfolio=a.portfolio,
            )
            bridge.cmd_sync(sync_args)
        except Exception as e:
            _print_event(_log_event(a.log, now_utc, "runner", "error", "startup_sync: %s: %s" % (type(e).__name__, e)))

        positions = []
        try:
            _, positions, _, _ = check_bridge_ready(bdir, now_utc)
        except Exception as e:
            _print_event(_log_event(a.log, now_utc, "runner", "error", "startup_bridge: %s: %s" % (type(e).__name__, e)))

        ev_start = _log_event(
            a.log, now_utc, "runner", "start",
            "started mode=%s strategies=%d positions=%d" % (
                at["mode"], len([s for s in at.get("strategies", []) if s.get("enabled", True)]), len(positions)
            ),
        )
        _print_event(ev_start)
        poll_sec = max(1, int(at.get("poll_seconds") or 20))
        bar_window_sec = max(10, int(at.get("bar_window_seconds") or 90))
        if a.once:
            now_utc = clock()
            now_ts = int(now_utc.replace(tzinfo=datetime.timezone.utc).timestamp())
            bar_start = (now_ts // 300) * 300 - 300
            try:
                evs = run_cycle(
                    cfg, p, at, bdir, now_utc, bar_start,
                    config_path=a.config, state_path=a.state, portfolio_path=a.portfolio,
                    prices_path=a.prices, log_path=a.log, at_state_path=a.at_state,
                    blackout_path=a.blackout, work_dir=a.work_dir, offline_dir=offline_dir,
                )
                for ev in evs:
                    if _should_print_event(ev):
                        _print_event(ev)
            except Exception as e:
                _print_event(_log_event(a.log, now_utc, "runner", "error", "cycle: %s: %s" % (type(e).__name__, e)))
            return 0

        acted_bars = set()
        log_state = {}
        consec_errors = 0
        last_console_utc = now_utc
        iters = 0
        while max_iterations is None or iters < max_iterations:
            iters += 1
            step = "clock"
            ran_cycle = False
            cycle_ok = True
            try:
                now_utc = clock()
                now_ts = int(now_utc.replace(tzinfo=datetime.timezone.utc).timestamp())
                bar_close = (now_ts // 300) * 300
                offset = now_ts - bar_close
                bar_start = bar_close - 300
                if 10 <= offset <= bar_window_sec and bar_start not in acted_bars:
                    ran_cycle = True
                    step = "cycle"
                    evs = run_cycle(
                        cfg, p, at, bdir, now_utc, bar_start,
                        config_path=a.config, state_path=a.state, portfolio_path=a.portfolio,
                        prices_path=a.prices, log_path=a.log, at_state_path=a.at_state,
                        blackout_path=a.blackout, work_dir=a.work_dir, offline_dir=offline_dir,
                        log_late=True,
                        log_state=log_state,
                    )
                    for ev in evs:
                        if _should_print_event(ev):
                            _print_event(ev)
                            last_console_utc = now_utc
                    if any(e.get("decision") == "error" for e in evs):
                        cycle_ok = False
                    elif not any(e.get("decision") == "skip" and str(e.get("reason", "")).startswith("data late:") for e in evs):
                        acted_bars.add(bar_start)
                if (now_utc - last_console_utc).total_seconds() >= 3600:
                    hb = _log_event(a.log, now_utc, "runner", "skip", "alive, no new trigger")
                    _print_event(hb)
                    last_console_utc = now_utc
            except KeyboardInterrupt:
                raise
            except Exception as e:
                cycle_ok = False
                ev_err = _log_event(a.log, now_utc, "runner", "error", "%s: %s: %s" % (step, type(e).__name__, e))
                _print_event(ev_err)
                last_console_utc = now_utc
            if not cycle_ok:
                consec_errors += 1
            elif ran_cycle:
                consec_errors = 0
            sleeper(60 if consec_errors >= 5 else poll_sec)
        return 0
    except KeyboardInterrupt:
        stop_utc = clock() if now_fn is not None else _utc_now()
        _print_event(_log_event(a.log, stop_utc, "runner", "stop", "stopped by KeyboardInterrupt"))
        return 0
    finally:
        release_lock(a.lock)


def format_report(day_str, log_path=DEFAULT_LOG_PATH, state_path=DEFAULT_STATE_PATH, config_path=DEFAULT_CONFIG_PATH):
    rows = []
    if log_path and os.path.isfile(log_path):
        with open(log_path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                wib_day = str(rec.get("time_wib") or "")[:10]
                utc_day = str(rec.get("time_utc") or "")[:10]
                if wib_day == day_str or utc_day == day_str:
                    rows.append(rec)

    counts = {}
    for r in rows:
        d = r.get("decision") or "unknown"
        counts[d] = counts.get(d, 0) + 1
    sent_count = counts.get("sent", 0) + counts.get("filled", 0)

    cfg = ticket.read_json(config_path, "config", required=False) or {}
    p = market.from_config(cfg) if cfg else market.load("fx")
    state = ticket.load_state(state_path)
    trades = journal.reconstruct_broker(state, cfg=cfg, p=p) if state.get("orders") else []
    pnl_today = sum(float(tr.get("pnl") or 0.0) for tr in trades if tr.get("close_date") == day_str)
    acct_ccy = market.account_currency(p, cfg) if market.is_fx(p) else (p.get("currency") or "IDR")

    non_skips = [r for r in rows if r.get("decision") != "skip"]
    skips = [r for r in rows if r.get("decision") == "skip"]

    def _fmt_row(r):
        wib_t = str(r.get("time_wib") or "")[11:19] or "?"
        return "    %s WIB  %-18s  %-8s  %s" % (
            wib_t, r.get("strategy", "?"), r.get("decision", "?"), r.get("reason", ""),
        )

    lines = [
        "Autotrade Report (%s, times in WIB)" % day_str,
        "  Non-skip decisions (%d):" % len(non_skips),
    ]
    if non_skips:
        lines.extend(_fmt_row(r) for r in non_skips)
    else:
        lines.append("    none")
    lines.extend([
        "  Decisions: %s" % (", ".join("%s=%d" % (k, counts[k]) for k in sorted(counts)) or "none"),
        "  Trades sent: %d | Realised P&L: %s" % (sent_count, market.money(p, pnl_today, currency=acct_ccy)),
        "  Last %d skip reasons:" % min(5, len(skips)),
    ])
    for r in skips[-5:]:
        lines.append(_fmt_row(r))
    return "\n".join(lines)


def cmd_report(a):
    day_str = a.date or _fmt_wib(_utc_now())[:10]
    print(format_report(day_str, log_path=a.log, state_path=a.state, config_path=a.config))
    return 0


def _refuse_real_mt5_dir(bdir):
    norm = os.path.normcase(os.path.abspath(bdir)).replace("\\", "/").lower()
    appdata = os.environ.get("APPDATA")
    if appdata:
        real_mt5 = os.path.normcase(
            os.path.abspath(os.path.join(appdata, "MetaQuotes", "Terminal", "Common", "Files", "TraderSkillID"))
        ).replace("\\", "/").lower()
        if norm == real_mt5 or norm.startswith(real_mt5 + "/"):
            raise AutotradeError("replay refuses to use the real MT5 Common\\Files\\TraderSkillID folder: %s" % bdir)
    if "/common/files/traderskillid" in norm:
        raise AutotradeError("replay refuses to use the real MT5 Common\\Files\\TraderSkillID folder: %s" % bdir)


class _SimReplayEA:
    """Self-contained simulated EA for offline replay (status.txt + optional bar-based fills)."""

    def __init__(self, bdir, cfg, p, offline_dir, strategies, simulate_fills=False):
        self.bdir = bdir
        self.cfg = cfg
        self.p = p
        self.offline_dir = offline_dir
        self.simulate_fills = simulate_fills
        self.positions = []
        self._next_ticket = 9001
        self._next_deal = 8001
        os.makedirs(os.path.join(bdir, "inbox"), exist_ok=True)
        os.makedirs(os.path.join(bdir, "outbox"), exist_ok=True)
        self._charts = {}
        for s in strategies:
            sym = market.base_symbol(p, s["symbol"])
            if sym not in self._charts:
                _, full_chart, close_ts = _load_offline_cached(offline_dir, sym, p)
                self._charts[sym] = (full_chart["bars"], close_ts)

    def _latest_bar(self, sym, now_utc):
        bars, close_ts = self._charts.get(sym, ([], []))
        if not bars:
            return None, None
        now_ts = int(now_utc.replace(tzinfo=datetime.timezone.utc).timestamp())
        idx = bisect.bisect_right(close_ts, now_ts) - 1
        if idx < 0:
            return None, None
        return bars[idx], idx

    def _quotes_lines(self, now_utc):
        lines = []
        for sym in sorted(self._charts):
            bar, _ = self._latest_bar(sym, now_utc)
            if not bar:
                continue
            mid = float(bar["c"])
            pip = float(market.pip_size(self.p, sym))
            sp_pips = float(market.spread_pips(self.p, sym, cfg=self.cfg))
            half = 0.5 * sp_pips * pip
            dec = market.price_decimals(self.p, symbol=sym)
            fmt = "%." + str(dec) + "f"
            bsym = bridge.to_broker_symbol(self.cfg, sym)
            lines.append("quote=%s,%s,%s,%d" % (bsym, fmt % (mid - half), fmt % (mid + half), int(round(sp_pips * 10))))
        return lines

    def write_status(self, now_utc):
        flat_utc, _ = bridge.profile_flat_utc(now_utc, self.cfg, self.p)
        lines = [
            "time_utc=%s" % _fmt_utc(now_utc),
            "login=12345678",
            "server=MetaQuotes-Demo",
            "trade_mode=demo",
            "balance=10000.00",
            "equity=10000.00",
            "currency=USD",
            "terminal_trade_allowed=1",
            "ea_trade_allowed=1",
            "stopped=0",
            "flat_time_utc=%s" % flat_utc.strftime("%H:%M"),
            "server_offset_sec=7200",
        ]
        for pos in self.positions:
            lines.append("position=%s,%s,%s,%s,%s,%s,%s,0.00" % (
                pos["ticket"], pos["bsym"], pos["side"], pos["volume"],
                pos["open_price"], pos["sl"], pos["tp"],
            ))
        lines.extend(self._quotes_lines(now_utc))
        bridge._atomic_write_text(os.path.join(self.bdir, "status.txt"), "\n".join(lines) + "\n")

    def _fill_price(self, sym, now_utc):
        bars, _ = self._charts.get(sym, ([], []))
        bar, idx = self._latest_bar(sym, now_utc)
        if idx is not None and idx + 1 < len(bars):
            return float(bars[idx + 1]["o"])
        return float(bar["c"]) if bar else 0.0

    def answer_cmd(self, cmd_id, now_utc):
        cmd_path = os.path.join(self.bdir, "inbox", "%s.txt" % cmd_id)
        if not os.path.isfile(cmd_path):
            return None
        kv, _, _ = bridge._read_kv_file(cmd_path)
        os.remove(cmd_path)
        bsym = kv.get("symbol", "")
        sym = bridge.to_pack_symbol(self.cfg, self.p, bsym)
        side = kv.get("side", "buy")
        vol = kv.get("volume", "0.01")
        sl = kv.get("sl", "0")
        tp = kv.get("tp", "0")
        px = self._fill_price(sym, now_utc)
        dec = market.price_decimals(self.p, symbol=sym)
        px_s = ("%." + str(dec) + "f") % px
        t_id = self._next_ticket
        d_id = self._next_deal
        self._next_ticket += 1
        self._next_deal += 1
        self.positions.append({
            "ticket": t_id, "sym": sym, "bsym": bsym, "side": side,
            "volume": vol, "open_price": px_s, "sl": float(sl or 0), "tp": float(tp or 0),
        })
        res = [
            "id=%s" % cmd_id, "status=filled", "retcode=10009",
            "ticket=%d" % t_id, "deal_ticket=%d" % d_id,
            "price=%s" % px_s, "volume=%s" % vol, "sl=%s" % sl, "tp=%s" % tp,
            "time_utc=%s" % _fmt_utc(now_utc), "message=sim_fill",
        ]
        bridge._atomic_write_text(os.path.join(self.bdir, "outbox", "%s.txt" % cmd_id), "\n".join(res) + "\n")
        return bridge._read_kv_file(os.path.join(self.bdir, "outbox", "%s.txt" % cmd_id))[0]

    def _append_close_deal(self, pos, close_px, now_utc):
        d_id = self._next_deal
        self._next_deal += 1
        close_side = "sell" if pos["side"] == "buy" else "buy"
        dec = market.price_decimals(self.p, symbol=pos["sym"])
        px_s = ("%." + str(dec) + "f") % close_px
        row = "%d,%d,%s,%s,%s,%s,%s,0.00,0.00,0.00\r\n" % (
            d_id, pos["ticket"], _fmt_utc(now_utc), pos["bsym"], close_side, pos["volume"], px_s,
        )
        deals_path = os.path.join(self.bdir, "deals.txt")
        with open(deals_path, "a", encoding="ascii", newline="") as fh:
            fh.write(row)

    def check_exits(self, now_utc, force_flat=False):
        if not self.positions:
            return False
        closed_any = False
        kept = []
        for pos in self.positions:
            bar, _ = self._latest_bar(pos["sym"], now_utc)
            if not bar:
                kept.append(pos)
                continue
            lo, hi, cl = float(bar["l"]), float(bar["h"]), float(bar["c"])
            sl, tp = pos["sl"], pos["tp"]
            hit_px = None
            if pos["side"] == "buy":
                if sl > 0 and lo <= sl:
                    hit_px = sl
                elif tp > 0 and hi >= tp:
                    hit_px = tp
            else:
                if sl > 0 and hi >= sl:
                    hit_px = sl
                elif tp > 0 and lo <= tp:
                    hit_px = tp
            if hit_px is None and force_flat:
                hit_px = cl
            if hit_px is not None:
                self._append_close_deal(pos, hit_px, now_utc)
                closed_any = True
            else:
                kept.append(pos)
        self.positions = kept
        return closed_any


def _make_replay_run_dir(day_str, now_utc=None):
    ts = (now_utc or _utc_now()).strftime("%H%M%S")
    base = os.path.join("trader", "replay", "%s-%s" % (day_str, ts))
    cand = base
    n = 2
    while True:
        try:
            os.makedirs(cand, exist_ok=False)
            return cand
        except FileExistsError:
            cand = "%s-%d" % (base, n)
            n += 1


def _norm_path(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _refuse_live_replay_paths(state_path, portfolio_path, log_path, at_state_path, blackout_path, work_dir):
    live_exact = (
        DEFAULT_STATE_PATH,
        DEFAULT_PORTFOLIO_PATH,
        DEFAULT_LOG_PATH,
        DEFAULT_AT_STATE_PATH,
        DEFAULT_BLACKOUT_PATH,
        DEFAULT_WORK_DIR,
    )
    live_norm = [_norm_path(p) for p in live_exact]
    live_work = _norm_path(DEFAULT_WORK_DIR)
    for p in (state_path, portfolio_path, log_path, at_state_path, blackout_path, work_dir):
        if not p:
            continue
        np = _norm_path(p)
        if np in live_norm or np.startswith(live_work + os.sep):
            raise AutotradeError("replay refuses to write to live path: %s" % p)


def replay_day(
    offline_dir, day_str, bdir=None,
    config_path=DEFAULT_CONFIG_PATH,
    state_path=None,
    portfolio_path=None,
    prices_path=DEFAULT_PRICES_PATH,
    log_path=None,
    at_state_path=None,
    blackout_path=None,
    work_dir=None,
    on_tick=None,
    simulate_fills=False,
):
    if any(x is None for x in (bdir, state_path, portfolio_path, log_path, at_state_path, blackout_path, work_dir)):
        run_dir = _make_replay_run_dir(day_str)
        if bdir is None:
            bdir = os.path.join(run_dir, "bridge")
        if state_path is None:
            state_path = os.path.join(run_dir, "broker.json")
        if portfolio_path is None:
            portfolio_path = os.path.join(run_dir, "portfolio.json")
        if log_path is None:
            log_path = os.path.join(run_dir, "autotrade.jsonl")
        if at_state_path is None:
            at_state_path = os.path.join(run_dir, "autotrade_state.json")
        if blackout_path is None:
            blackout_path = os.path.join(run_dir, "blackout.json")
            with open(blackout_path, "w", encoding="utf-8") as fh:
                fh.write("[]\n")
        if work_dir is None:
            work_dir = os.path.join(run_dir, "work")
    _refuse_real_mt5_dir(bdir)
    _refuse_live_replay_paths(state_path, portfolio_path, log_path, at_state_path, blackout_path, work_dir)
    cfg, p, at = load_and_validate_config(config_path)
    day = datetime.date.fromisoformat(day_str)
    strategies = [s for s in (at.get("strategies") or []) if s.get("enabled", True)]
    if not strategies:
        raise AutotradeError("no enabled strategies in %s" % config_path)

    sim_ea = None
    if on_tick is None:
        at = dict(at, mode="demo" if simulate_fills else "dry_run")
        sim_ea = _SimReplayEA(bdir, cfg, p, offline_dir, strategies, simulate_fills=simulate_fills)

    starts = []
    for s in strategies:
        sess = s.get("session")
        if sess and p.get("orb_sessions"):
            starts.append(market.orb_session_open(p, sess, day))
    if starts:
        start_local = min(starts)
    else:
        tw = market.trading_day_window(p, day)
        start_local = tw[0][0] if tw else datetime.datetime.combine(day, datetime.time(0, 0))

    after_str = cfg.get("no_entries_after") or (p.get("defaults") or {}).get("no_entries_after") or "16:30"
    hm = bridge._parse_hhmm(after_str) or (16 * 60 + 30)
    end_local = datetime.datetime.combine(day, datetime.time(hm // 60, hm % 60))

    start_utc = market.local_to_utc(p, start_local)
    end_utc = market.local_to_utc(p, end_local)

    all_events = []
    log_state = {}
    bar_close = start_utc + datetime.timedelta(minutes=5)
    orig_wait = bridge._wait_for_result
    cur_now = [start_utc]
    if sim_ea is not None and simulate_fills:
        def _sim_wait(bridge_dir, cmd_id, timeout=15.0, poll=0.2):
            return sim_ea.answer_cmd(cmd_id, cur_now[0])
        bridge._wait_for_result = _sim_wait

    try:
        while bar_close <= end_utc:
            now_utc = bar_close + datetime.timedelta(seconds=15)
            cur_now[0] = now_utc
            bar_start_ts = int((bar_close - datetime.timedelta(minutes=5)).replace(tzinfo=datetime.timezone.utc).timestamp())
            if sim_ea is not None:
                if simulate_fills and sim_ea.check_exits(now_utc):
                    bridge.cmd_sync(argparse.Namespace(
                        config=config_path, bridge_dir=bdir, now=_fmt_utc(now_utc),
                        state=state_path, portfolio=portfolio_path,
                    ))
                sim_ea.write_status(now_utc)
            elif on_tick is not None:
                on_tick(now_utc)
            evs = run_cycle(
                cfg, p, at, bdir, now_utc, bar_start_ts,
                config_path=config_path, state_path=state_path, portfolio_path=portfolio_path,
                prices_path=prices_path, log_path=log_path, at_state_path=at_state_path,
                blackout_path=blackout_path, work_dir=work_dir, offline_dir=offline_dir,
                log_state=log_state,
            )
            all_events.extend(evs)
            bar_close += datetime.timedelta(minutes=5)

        if sim_ea is not None and simulate_fills and sim_ea.positions:
            flat_utc, _ = bridge.profile_flat_utc(end_utc, cfg, p)
            while bar_close <= flat_utc and sim_ea.positions:
                now_utc = bar_close + datetime.timedelta(seconds=15)
                is_last = (bar_close + datetime.timedelta(minutes=5)) > flat_utc
                if sim_ea.check_exits(now_utc, force_flat=is_last):
                    bridge.cmd_sync(argparse.Namespace(
                        config=config_path, bridge_dir=bdir, now=_fmt_utc(now_utc),
                        state=state_path, portfolio=portfolio_path,
                    ))
                bar_close += datetime.timedelta(minutes=5)
    finally:
        bridge._wait_for_result = orig_wait
    return all_events


def cmd_replay(a):
    load_and_validate_config(a.config)
    run_dir = None
    if any(x is None for x in (a.bridge_dir, a.state, a.portfolio, a.log, a.at_state, a.blackout, a.work_dir)):
        run_dir = _make_replay_run_dir(a.date)
    bdir = a.bridge_dir if a.bridge_dir is not None else os.path.join(run_dir, "bridge")
    state_path = a.state if a.state is not None else os.path.join(run_dir, "broker.json")
    portfolio_path = a.portfolio if a.portfolio is not None else os.path.join(run_dir, "portfolio.json")
    log_path = a.log if a.log is not None else os.path.join(run_dir, "autotrade.jsonl")
    at_state_path = a.at_state if a.at_state is not None else os.path.join(run_dir, "autotrade_state.json")
    if a.blackout is not None:
        blackout_path = a.blackout
    else:
        blackout_path = os.path.join(run_dir, "blackout.json")
        with open(blackout_path, "w", encoding="utf-8") as fh:
            fh.write("[]\n")
    work_dir = a.work_dir if a.work_dir is not None else os.path.join(run_dir, "work")
    evs = replay_day(
        a.offline, a.date, bdir,
        config_path=a.config, state_path=state_path, portfolio_path=portfolio_path,
        prices_path=a.prices, log_path=log_path, at_state_path=at_state_path,
        blackout_path=blackout_path, work_dir=work_dir,
        simulate_fills=a.simulate_fills,
    )
    for e in evs:
        if e.get("decision") != "skip":
            print("%s WIB  %-18s  %-8s  %s" % (
                str(e.get("time_wib") or "")[11:19] or "?",
                e.get("strategy", "?"), e.get("decision", "?"), e.get("reason", ""),
            ))
    counts = {k: sum(1 for e in evs if e.get("decision") == k) for k in ("dry_run", "refused", "sent", "filled")}
    print("Replay %s complete: dry_run=%d refused=%d sent=%d filled=%d (log: %s)" % (
        a.date, counts["dry_run"], counts["refused"], counts["sent"], counts["filled"], log_path,
    ))
    print("report: autotrade.py report --log %s" % log_path)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Forex auto-trading runner (DEMO ONLY, trader-autotrade).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run the demo-only autotrade loop")
    p_run.add_argument("--once", action="store_true", help="Run a single cycle and exit")
    p_run.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    p_run.add_argument("--bridge-dir", default=None)
    p_run.add_argument("--state", default=DEFAULT_STATE_PATH)
    p_run.add_argument("--portfolio", default=DEFAULT_PORTFOLIO_PATH)
    p_run.add_argument("--prices", default=DEFAULT_PRICES_PATH)
    p_run.add_argument("--log", default=DEFAULT_LOG_PATH)
    p_run.add_argument("--at-state", default=DEFAULT_AT_STATE_PATH)
    p_run.add_argument("--lock", default=DEFAULT_LOCK_PATH)
    p_run.add_argument("--blackout", default=DEFAULT_BLACKOUT_PATH)
    p_run.add_argument("--work-dir", default=DEFAULT_WORK_DIR)
    p_run.set_defaults(func=cmd_run)

    p_rep = sub.add_parser("report", help="Show today's autotrade decisions and P&L in WIB")
    p_rep.add_argument("--date", default=None, help="YYYY-MM-DD (default: today WIB)")
    p_rep.add_argument("--log", default=DEFAULT_LOG_PATH)
    p_rep.add_argument("--state", default=DEFAULT_STATE_PATH)
    p_rep.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    p_rep.set_defaults(func=cmd_report)

    p_rpl = sub.add_parser("replay", help="Replay one past day offline in an isolated trader/replay/ run folder")
    p_rpl.add_argument("--offline", required=True, help="Folder with offline 5m fixtures")
    p_rpl.add_argument("--date", required=True, help="YYYY-MM-DD")
    p_rpl.add_argument("--bridge-dir", default=None)
    p_rpl.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    p_rpl.add_argument("--state", default=None)
    p_rpl.add_argument("--portfolio", default=None)
    p_rpl.add_argument("--prices", default=DEFAULT_PRICES_PATH)
    p_rpl.add_argument("--log", default=None)
    p_rpl.add_argument("--at-state", default=None)
    p_rpl.add_argument("--blackout", default=None)
    p_rpl.add_argument("--work-dir", default=None)
    p_rpl.add_argument("--simulate-fills", action="store_true", help="Simulate next-bar-open fills and SL/TP/flat exits")
    p_rpl.set_defaults(func=cmd_replay)

    p_cfg = sub.add_parser("config", help="Check or upgrade autotrade keys in trader/config.json")
    p_cfg.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    cfg_act = p_cfg.add_mutually_exclusive_group(required=True)
    cfg_act.add_argument("--check", action="store_true", help="List missing autotrade keys")
    cfg_act.add_argument("--upgrade", action="store_true", help="Back up config.json and add missing autotrade keys")
    p_cfg.set_defaults(func=cmd_config)

    a = ap.parse_args(argv)
    try:
        return a.func(a)
    except AutotradeError as e:
        print("autotrade.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
