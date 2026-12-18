#!/usr/bin/env python3
"""MT5 demo-only file bridge for Trader Skill ID (Python 3.8+ stdlib only).

Reads trader/orders.json, trader/state/risk.json, and trader/state/broker.json,
enforces demo-only, FX-only, risk PASS, explicit "yes", one-send-per-approval,
and DST flat-time checks, then communicates with TraderSkillBridge.mq5 via
plain-ASCII key=value files.
"""
import argparse
import datetime
import os
import random
import re
import shutil
import subprocess
import sys
import time

EA_VERSION = "1.01"
IO_RETRIES = 10
IO_RETRY_DELAY = 0.1

_HERE = os.path.dirname(os.path.abspath(__file__))
_CORE = os.path.normpath(os.path.join(_HERE, "..", "trader-core"))
_BROKER = os.path.normpath(os.path.join(_HERE, "..", "trader-broker"))
for _d in (_CORE, _BROKER):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import market  # noqa: E402
import ticket  # noqa: E402


class BridgeError(Exception):
    pass


# ---------------------------------------------------------------- time & config

def _parse_utc(text):
    if not text:
        return None
    s = str(text).strip()
    if s.endswith("Z"):
        s = s[:-1]
    try:
        return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def _fmt_utc(dt):
    return dt.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_hhmm(text):
    m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", (text or "").strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _load_cfg_and_profile(config_path):
    cfg = ticket.read_json(config_path, "config", required=False) or {}
    p = market.from_config(cfg)
    if not market.is_fx(p):
        raise BridgeError("trader-autotrade is forex-only (config market must be 'fx', got %r)" % p.get("id"))
    return cfg, p


def _require_enabled(cfg):
    at = cfg.get("autotrade") or {}
    if at.get("enabled") is not True:
        raise BridgeError("autotrade.enabled is false in config.json; set it to true to use the MT5 demo bridge")
    return at


def _resolve_bridge_dir(bridge_dir_arg, cfg):
    if bridge_dir_arg:
        return os.path.abspath(bridge_dir_arg)
    at = cfg.get("autotrade") or {}
    if at.get("bridge_dir"):
        return os.path.abspath(at["bridge_dir"])
    appdata = os.environ.get("APPDATA")
    if appdata:
        return os.path.join(appdata, "MetaQuotes", "Terminal", "Common", "Files", "TraderSkillID")
    raise BridgeError("cannot determine MT5 Common Files folder (APPDATA not set); pass --bridge-dir")


# ---------------------------------------------------------------- symbol mapping

def to_broker_symbol(cfg, pack_sym):
    smap = (cfg.get("autotrade") or {}).get("symbol_map") or {}
    return str(smap.get(pack_sym, pack_sym))


def to_pack_symbol(cfg, p, broker_sym):
    smap = (cfg.get("autotrade") or {}).get("symbol_map") or {}
    for k, v in smap.items():
        if v == broker_sym:
            return market.base_symbol(p, k)
    up = str(broker_sym or "").strip().upper()
    pairs = market.pair_symbols(p)
    if up in pairs:
        return up
    for pair in pairs:
        if up.startswith(pair):
            return pair
    return up


def _require_fx_symbol(p, symbol):
    sym = market.base_symbol(p, symbol)
    try:
        market.require_pair(p, sym)
    except ValueError as e:
        raise BridgeError("forex-only bridge refused %r: %s" % (symbol, e))
    return sym


# ---------------------------------------------------------------- status & flat time

def _retry_io(path, fn, sleep_fn=None, retries=IO_RETRIES, delay=IO_RETRY_DELAY, missing_msg=None):
    sleeper = sleep_fn if sleep_fn is not None else time.sleep
    name = os.path.basename(path) or path
    for attempt in range(retries + 1):
        try:
            return fn()
        except (PermissionError, FileNotFoundError) as e:
            if attempt < retries:
                sleeper(delay)
                continue
            if isinstance(e, FileNotFoundError) and missing_msg:
                raise BridgeError(missing_msg)
            raise BridgeError("%s is busy (MT5 is rewriting it); try again" % name)
        except OSError as e:
            raise BridgeError("%s: %s" % (name, e))


def _read_bridge_text(path, sleep_fn=None, missing_msg=None):
    def _do():
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    return _retry_io(path, _do, sleep_fn=sleep_fn, missing_msg=missing_msg)


def _read_kv_file(path, sleep_fn=None, missing_msg=None):
    scalars = {}
    positions = []
    quotes = {}
    for raw in _read_bridge_text(path, sleep_fn=sleep_fn, missing_msg=missing_msg).splitlines():
        line = raw.strip()
        if not line or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k == "position":
            cols = [c.strip() for c in v.split(",")]
            if len(cols) >= 8:
                positions.append({
                    "ticket": cols[0], "symbol": cols[1], "side": cols[2],
                    "volume": float(cols[3]), "open_price": float(cols[4]),
                    "sl": float(cols[5]), "tp": float(cols[6]), "profit": float(cols[7]),
                })
        elif k == "quote":
            cols = [c.strip() for c in v.split(",")]
            if len(cols) >= 4:
                quotes[cols[0]] = {
                    "symbol": cols[0], "bid": float(cols[1]),
                    "ask": float(cols[2]), "spread_points": int(float(cols[3])),
                }
        else:
            scalars[k] = v
    return scalars, positions, quotes


def read_status(bridge_dir, now_utc, max_age=10, sleep_fn=None):
    path = os.path.join(bridge_dir, "status.txt")
    missing_msg = "status.txt not found in %s (is TraderSkillBridge.mq5 running in MT5?)" % bridge_dir
    scalars, positions, quotes = _read_kv_file(path, sleep_fn=sleep_fn, missing_msg=missing_msg)
    ts = _parse_utc(scalars.get("time_utc"))
    if ts is None:
        raise BridgeError("status.txt has invalid time_utc: %r" % scalars.get("time_utc"))
    age = (now_utc - ts).total_seconds()
    if age > max_age:
        raise BridgeError("status.txt is stale (%.1fs old, max %ds); check MT5 EA" % (age, max_age))
    mode = (scalars.get("trade_mode") or "").lower()
    if mode != "demo":
        raise BridgeError("DEMO ONLY: refused because MT5 trade_mode is %r (must be 'demo')" % mode)
    return scalars, positions, quotes, age


def profile_flat_utc(now_utc, cfg, p):
    """Return (prof_utc_dt, prof_wib_dt) for today's FX flat_by time."""
    flat_str = cfg.get("flat_by") or (p.get("defaults") or {}).get("flat_by") or "16:45"
    hm = _parse_hhmm(flat_str)
    if hm is None:
        hm = 16 * 60 + 45
    local_d = market.to_local(p, now_utc).date()
    local_dt = datetime.datetime.combine(local_d, datetime.time(hm // 60, hm % 60))
    utc_dt = market.local_to_utc(p, local_dt)
    wib_dt = utc_dt + datetime.timedelta(hours=7)
    return utc_dt, wib_dt


def flat_time_diff_minutes(ea_flat_str, prof_utc_dt):
    """Signed minutes (ea_flat - prof_flat), wrapped to [-720, 720]."""
    ea_min = _parse_hhmm(ea_flat_str)
    if ea_min is None:
        return None
    prof_min = prof_utc_dt.hour * 60 + prof_utc_dt.minute
    diff = ea_min - prof_min
    if diff > 720:
        diff -= 1440
    elif diff < -720:
        diff += 1440
    return diff


# ---------------------------------------------------------------- atomic I/O

def _atomic_write_text(path, text, sleep_fn=None):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    tmp = path[:-4] + ".tmp" if path.endswith(".txt") else (path + ".tmp")
    with open(tmp, "w", encoding="ascii", newline="\r\n") as fh:
        fh.write(text)
        fh.flush()
    _retry_io(path, lambda: os.replace(tmp, path), sleep_fn=sleep_fn)


def _wait_for_result(bridge_dir, cmd_id, timeout=15.0, poll=0.2):
    res_path = os.path.join(bridge_dir, "outbox", "%s.txt" % cmd_id)
    deadline = time.monotonic() + timeout
    while time.monotonic() <= deadline:
        if os.path.isfile(res_path):
            scalars, _, _ = _read_kv_file(res_path)
            if scalars.get("id") == cmd_id and scalars.get("status"):
                return scalars
        time.sleep(poll)
    return None


def _send_and_wait(bridge_dir, cmd_id, fields, timeout=15.0, poll=0.2):
    lines = ["%s=%s" % (k, v) for k, v in fields]
    cmd_path = os.path.join(bridge_dir, "inbox", "%s.txt" % cmd_id)
    _atomic_write_text(cmd_path, "\n".join(lines) + "\n")
    return _wait_for_result(bridge_dir, cmd_id, timeout=timeout, poll=poll)


def _lookup_deal_in_file(bridge_dir, deal_ticket, timeout=3.0, poll=0.2):
    if not deal_ticket or str(deal_ticket) == "0":
        return None
    target = str(deal_ticket)
    deals_path = os.path.join(bridge_dir, "deals.txt")
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if os.path.isfile(deals_path):
            for raw in _read_bridge_text(deals_path).splitlines():
                line = raw.strip()
                if not line:
                    continue
                cols = [c.strip() for c in line.split(",")]
                if len(cols) >= 10 and cols[0] == target:
                    vol = ticket._f(cols[5])
                    px = ticket._f(cols[6])
                    comm = ticket._f(cols[8]) or 0.0
                    swap = ticket._f(cols[9]) or 0.0
                    if px is not None and px > 0 and vol is not None and vol > 0:
                        return {"price": px, "volume": vol, "cost": max(0.0, -(comm + swap))}
        rem = deadline - time.monotonic()
        if rem <= 0:
            return None
        time.sleep(min(poll, rem))


# ---------------------------------------------------------------- broker.json helpers

def _recorded_deal_tickets(state):
    out = set()
    for rec in state.get("orders", []):
        if rec.get("status") != "filled":
            continue
        dt = rec.get("mt5_deal_ticket")
        if dt is not None and str(dt) not in ("", "0"):
            out.add(str(dt))
    return out


def _has_prior_send(state, fp, today):
    for rec in state.get("orders", []):
        if rec.get("fingerprint") == fp and ticket.rec_day(rec) == today:
            if rec.get("status") in ("sent", "placed", "filled", "unknown", "filled_price_pending"):
                return rec
    return None


def _record_created_utc(rec):
    ts = _parse_utc(rec.get("created_utc"))
    if ts is not None:
        return ts
    m = re.match(r"^(\d{14})-", str(rec.get("command_id") or ""))
    if m:
        return datetime.datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    return None


def _record_fill_both(state_path, portfolio_path, cfg, p, now, today, sym, side, qty, price,
                      fee=None, fp=None, cmd_id=None, mt5_ticket=None, deal_ticket=None):
    usdidr = None
    if os.path.exists("trader/prices.json"):
        pdoc = ticket.read_json("trader/prices.json", "prices", required=False) or {}
        usdidr = ticket._f((pdoc.get("prices") or {}).get("USDIDR"))
    pf, calc_fee = ticket.apply_fill(portfolio_path, cfg, sym, side, qty, price, today, p, fee, usdidr=usdidr)
    shown_fee = calc_fee if (calc_fee or fee is not None) else None

    state = ticket.load_state(state_path)
    px_s = market.price(p, price, symbol=sym)
    entry = {
        "at": ticket.local_iso(now, p=p), "date": today, "status": "filled",
        "symbol": sym, "side": side, "qty": ticket._str_num(float(qty)), "price": float(price),
        "plain": "%s %s %s at %s" % (side.upper(), ticket._str_num(float(qty)), sym, px_s),
        "broker": "mt5-demo",
    }
    if shown_fee is not None:
        entry["fee"] = shown_fee
    if fp:
        entry["fingerprint"] = fp
    if cmd_id:
        entry["command_id"] = cmd_id
    if mt5_ticket and str(mt5_ticket) != "0":
        entry["mt5_ticket"] = str(mt5_ticket)
    if deal_ticket and str(deal_ticket) != "0":
        entry["mt5_deal_ticket"] = str(deal_ticket)
    state.setdefault("orders", []).append(entry)
    ticket.write_json(state_path, state)
    return pf


# ---------------------------------------------------------------- commands

def cmd_status(a):
    cfg, p = _load_cfg_and_profile(a.config)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    now_utc = ticket.parse_now(a.now, p=p)
    scalars, positions, quotes, age = read_status(bdir, now_utc)
    prof_utc, prof_wib = profile_flat_utc(now_utc, cfg, p)
    ea_flat = scalars.get("flat_time_utc", "")
    diff = flat_time_diff_minutes(ea_flat, prof_utc)

    ea_ver = scalars.get("ea_version") or "unknown"
    print("MT5 Bridge Status (DEMO ONLY, EA %s)" % ea_ver)
    if scalars.get("ea_version") != EA_VERSION:
        print("  WARNING: EA in MT5 is %s, this skill expects %s: run bridge.py install-ea"
              % (ea_ver, EA_VERSION))
    print("  Account: %s (%s) | mode=%s | balance=%s %s | equity=%s %s" % (
        scalars.get("login", "?"), scalars.get("server", "?"), scalars.get("trade_mode"),
        scalars.get("balance", "?"), scalars.get("currency", ""),
        scalars.get("equity", "?"), scalars.get("currency", ""),
    ))
    print("  Algo trading: terminal=%s ea=%s | stopped=%s | heartbeat=%.1fs ago | server_offset_sec=%s" % (
        scalars.get("terminal_trade_allowed", "0"), scalars.get("ea_trade_allowed", "0"),
        scalars.get("stopped", "0"), age, scalars.get("server_offset_sec", "?"),
    ))
    print("  EA FlatTimeUTC: %s | Profile flat: %s UTC (%s WIB)" % (
        ea_flat or "unset", prof_utc.strftime("%H:%M"), prof_wib.strftime("%H:%M"),
    ))
    if diff is not None and diff > 0:
        print("  WARNING: EA FlatTimeUTC (%s UTC) is %d min later than today's profile flat time (%s UTC / %s WIB)."
              % (ea_flat, diff, prof_utc.strftime("%H:%M"), prof_wib.strftime("%H:%M")))
    print("  Positions: %d | Quotes: %d" % (len(positions), len(quotes)))
    inbox_dir = os.path.join(bdir, "inbox")
    if os.path.isdir(inbox_dir):
        old_cmds = sorted(f for f in os.listdir(inbox_dir) if f.lower().endswith(".cmd"))
        if old_cmds:
            print("  WARNING: old .cmd files from before 0.2.x: the EA cannot read them; delete them by hand: %s"
                  % ", ".join(old_cmds))
    return 0


def cmd_quote(a):
    cfg, p = _load_cfg_and_profile(a.config)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    now_utc = ticket.parse_now(a.now, p=p)
    _, _, quotes, _ = read_status(bdir, now_utc)
    sym = _require_fx_symbol(p, a.symbol)
    bsym = to_broker_symbol(cfg, sym)
    q = quotes.get(bsym)
    if not q:
        raise BridgeError("no quote for %s (broker symbol %s) in status.txt" % (sym, bsym))
    label = sym if bsym == sym else "%s (%s)" % (sym, bsym)
    print("%s  bid=%s  ask=%s  spread=%d pts" % (
        label, market.price(p, q["bid"], symbol=sym), market.price(p, q["ask"], symbol=sym), q["spread_points"],
    ))
    return 0


def cmd_positions(a):
    cfg, p = _load_cfg_and_profile(a.config)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    now_utc = ticket.parse_now(a.now, p=p)
    _, positions, _, _ = read_status(bdir, now_utc)
    if not positions:
        print("No open MT5 positions for this EA.")
        return 0
    for pos in positions:
        sym = to_pack_symbol(cfg, p, pos["symbol"])
        print("  #%s %s %s %.2f @ %s | SL %s TP %s | PnL %.2f" % (
            pos["ticket"], pos["side"].upper(), sym, pos["volume"],
            market.price(p, pos["open_price"], symbol=sym),
            market.price(p, pos["sl"], symbol=sym),
            market.price(p, pos["tp"], symbol=sym),
            pos["profit"],
        ))
    return 0


def cmd_send(a):
    cfg, p = _load_cfg_and_profile(a.config)
    at = _require_enabled(cfg)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    now_utc = ticket.parse_now(a.now, p=p)
    today = ticket.market.to_local(p, now_utc).date().isoformat()

    orders_doc = ticket.read_json(a.orders, "orders")
    orders = orders_doc.get("orders") if isinstance(orders_doc, dict) else orders_doc
    order = ticket._pick(orders, a.index)

    sym = _require_fx_symbol(p, order.get("symbol"))
    allowed = at.get("allowed_symbols") or []
    if allowed and sym not in [market.base_symbol(p, s) for s in allowed]:
        raise BridgeError("%s is not in autotrade.allowed_symbols" % sym)

    vol = ticket._f(order.get("qty"))
    max_vol = ticket._f(at.get("max_volume"))
    if vol is None or vol <= 0:
        raise BridgeError("order %d has invalid qty: %r" % (a.index, order.get("qty")))
    if max_vol is not None and vol > max_vol + 1e-9:
        raise BridgeError("order %d volume %.2f exceeds autotrade.max_volume %.2f" % (a.index, vol, max_vol))

    sl = ticket._f(order.get("stop_loss_stop_price")) or ticket._f((order.get("plan") or {}).get("stop"))
    tp = ticket._f(order.get("take_profit_limit_price")) or ticket._f((order.get("plan") or {}).get("target"))
    if not sl or not tp:
        raise BridgeError("order %d must have both stop-loss and take-profit" % a.index)

    risk = ticket.read_json(a.risk, "risk check", required=False)
    state = ticket.load_state(a.state)
    fp = ticket.fingerprint(order)

    rv, why = ticket.risk_verdict(risk, fp, today)
    if rv is None or rv.get("verdict") != "PASS":
        raise BridgeError("order %d does not have a matching trader-risk PASS today (%s)" % (a.index, why or "BLOCK"))

    prior = _has_prior_send(state, fp, today)
    if prior:
        raise BridgeError("order %d already has a %s record today; one send per approval" % (a.index, prior.get("status")))

    rec = ticket.latest(state, fp, today)
    if not rec or rec.get("status") != "approved":
        raise BridgeError("order %d has no explicit 'yes' approval in %s" % (a.index, a.state))

    max_age = ticket._f(at.get("max_approval_age_sec"))
    if max_age is None:
        max_age = 120.0
    if not rec.get("at"):
        raise BridgeError("approval has no timestamp; make a new ticket")
    approved_utc = ticket.parse_now(rec["at"], p=p)
    approval_age = (now_utc - approved_utc).total_seconds()
    if approval_age > max_age + 1e-9:
        raise BridgeError("approval is %.0fs old (max %ds); make a new ticket" % (approval_age, int(max_age)))

    scalars, _, quotes, _ = read_status(bdir, now_utc)
    if scalars.get("stopped") == "1":
        raise BridgeError("STOP file is active in %s; run bridge.py resume first" % bdir)
    if scalars.get("terminal_trade_allowed") != "1" or scalars.get("ea_trade_allowed") != "1":
        raise BridgeError("algorithmic trading is disabled in MT5 (terminal=%s, ea=%s)"
                          % (scalars.get("terminal_trade_allowed"), scalars.get("ea_trade_allowed")))

    prof_utc, prof_wib = profile_flat_utc(now_utc, cfg, p)
    ea_flat = scalars.get("flat_time_utc", "")
    diff = flat_time_diff_minutes(ea_flat, prof_utc)
    if diff is None or diff > 5:
        raise BridgeError("EA FlatTimeUTC (%s UTC) is more than 5 min later than today's profile flat time (%s UTC / %s WIB)"
                          % (ea_flat or "unset", prof_utc.strftime("%H:%M"), prof_wib.strftime("%H:%M")))

    bsym = to_broker_symbol(cfg, sym)
    if bsym not in quotes:
        raise BridgeError("broker symbol %s is not in status.txt quotes" % bsym)

    side = str(order.get("side", "")).lower()
    q = quotes[bsym]
    live_px = q["ask"] if side == "buy" else q["bid"]
    pip = float(market.pip_size(p, sym))
    max_drift = ticket._f(at.get("max_entry_drift_pips"))
    if max_drift is None:
        max_drift = 2.0
    plan_entry = (ticket._f(order.get("limit_price"))
                  if str(order.get("type", "market")) == "limit"
                  else ticket._f((order.get("plan") or {}).get("entry")))
    if plan_entry is not None and plan_entry > 0:
        adverse_pips = ((live_px - plan_entry) / pip) if side == "buy" else ((plan_entry - live_px) / pip)
        if adverse_pips > max_drift + 1e-9:
            raise BridgeError("entry drift %.1f pips exceeds max %.1f pips (live %s vs plan %s); make a new ticket"
                              % (adverse_pips, max_drift, market.price(p, live_px, symbol=sym),
                                 market.price(p, plan_entry, symbol=sym)))

    approved_max_loss = ticket._f(rec.get("max_loss"))
    if approved_max_loss is None:
        approved_max_loss = ticket.max_loss(order, p=p, cfg=cfg, rv=rv)[0]
    stop_pips = ((live_px - sl) / pip) if side == "buy" else ((sl - live_px) / pip)
    if approved_max_loss is not None and approved_max_loss > 0 and stop_pips > 0:
        acct_ccy = market.account_currency(p, cfg)
        usdidr = None
        if os.path.exists("trader/prices.json"):
            pdoc = ticket.read_json("trader/prices.json", "prices", required=False) or {}
            usdidr = ticket._f((pdoc.get("prices") or {}).get("USDIDR"))
        try:
            pip_val = float(market.pip_value(p, sym, live_px, acct_ccy, usdidr))
        except ValueError as e:
            raise BridgeError(str(e))
        live_risk = stop_pips * pip_val * vol
        if live_risk > approved_max_loss * 1.10 + 1e-9:
            raise BridgeError("live risk %s exceeds approved max_loss %s by more than 10 %% (%.1f pips to stop); make a new ticket"
                              % (market.money(p, live_risk, currency=acct_ccy),
                                 market.money(p, approved_max_loss, currency=acct_ccy), stop_pips))

    cmd_id = "%s-%s-%04d" % (now_utc.strftime("%Y%m%d%H%M%S"), fp[:8], random.randint(0, 9999))
    fields = [
        ("id", cmd_id),
        ("created_utc", _fmt_utc(now_utc)),
        ("action", "open"),
        ("symbol", bsym),
        ("side", side),
        ("volume", "%.2f" % vol),
        ("sl", market.price(p, sl, symbol=sym)),
        ("tp", market.price(p, tp, symbol=sym)),
        ("deviation_points", str(a.deviation)),
        ("comment", "TSID-%s" % fp[:8]),
    ]
    cmd_path = os.path.join(bdir, "inbox", "%s.txt" % cmd_id)
    _atomic_write_text(cmd_path, "\n".join("%s=%s" % (k, v) for k, v in fields) + "\n")

    recorded = False
    try:
        res = _wait_for_result(bdir, cmd_id, timeout=a.timeout, poll=a.poll)
        if res is None:
            state = ticket.load_state(a.state)
            state.setdefault("orders", []).append({
                "at": ticket.local_iso(now_utc, p=p), "date": today, "index": a.index,
                "fingerprint": fp, "symbol": sym, "side": side,
                "qty": ticket._str_num(vol), "status": "unknown", "command_id": cmd_id,
                "created_utc": _fmt_utc(now_utc), "broker": "mt5-demo",
            })
            ticket.write_json(a.state, state)
            recorded = True
            print("TIMEOUT waiting for MT5 result (id=%s). Recorded status 'unknown'; do NOT resend." % cmd_id)
            print("Run `bridge.py sync` and `bridge.py positions` to check whether the order filled.")
            return 1

        st = res.get("status", "").lower()
        if st == "placed":
            state = ticket.load_state(a.state)
            entry = {
                "at": ticket.local_iso(now_utc, p=p), "date": today, "index": a.index,
                "fingerprint": fp, "symbol": sym, "side": side,
                "qty": ticket._str_num(vol), "status": "placed", "command_id": cmd_id,
                "created_utc": _fmt_utc(now_utc), "broker": "mt5-demo",
            }
            if res.get("ticket") and str(res.get("ticket")) != "0":
                entry["mt5_ticket"] = str(res.get("ticket"))
            state.setdefault("orders", []).append(entry)
            ticket.write_json(a.state, state)
            recorded = True
            print("MT5 placed (retcode=%s, ticket=%s, id=%s): order accepted, not yet filled; do NOT resend."
                  % (res.get("retcode", "0"), res.get("ticket", "0"), cmd_id))
            print("Run `bridge.py sync` and `bridge.py positions` to check whether the order filled.")
            return 1
        if st != "filled":
            recorded = True
            print("MT5 %s (retcode=%s): %s" % (st, res.get("retcode", "0"), res.get("message", "")))
            return 1

        fill_px = ticket._f(res.get("price"))
        fill_vol = ticket._f(res.get("volume")) or vol
        deal_id = str(res.get("deal_ticket") or "0")
        fee = None
        if fill_px is None or fill_px <= 0 or fill_vol is None or fill_vol <= 0:
            deal = _lookup_deal_in_file(bdir, deal_id, timeout=min(3.0, a.timeout), poll=a.poll)
            if deal is not None:
                fill_px = deal["price"]
                fill_vol = deal["volume"]
                fee = deal["cost"] if deal["cost"] > 0 else None
            else:
                state = ticket.load_state(a.state)
                entry = {
                    "at": ticket.local_iso(now_utc, p=p), "date": today, "index": a.index,
                    "fingerprint": fp, "symbol": sym, "side": side,
                    "qty": ticket._str_num(vol), "status": "filled_price_pending",
                    "command_id": cmd_id, "created_utc": _fmt_utc(now_utc), "broker": "mt5-demo",
                }
                if res.get("ticket") and str(res.get("ticket")) != "0":
                    entry["mt5_ticket"] = str(res.get("ticket"))
                if deal_id != "0":
                    entry["mt5_deal_ticket"] = deal_id
                state.setdefault("orders", []).append(entry)
                ticket.write_json(a.state, state)
                recorded = True
                print("MT5 filled (ticket=%s, deal=%s, id=%s) but fill price is pending; do NOT resend."
                      % (res.get("ticket", "0"), deal_id, cmd_id))
                print("Run `bridge.py sync` to complete the fill from deals.txt.")
                return 1

        pf = _record_fill_both(
            a.state, a.portfolio, cfg, p, now_utc, today, sym, side,
            fill_vol, fill_px, fee=fee, fp=fp, cmd_id=cmd_id,
            mt5_ticket=res.get("ticket"), deal_ticket=deal_id,
        )
        recorded = True
        print("FILLED %s %.2f %s at %s (ticket=%s, deal=%s). Cash now %s." % (
            side.upper(), fill_vol, sym, market.price(p, fill_px, symbol=sym),
            res.get("ticket", "0"), deal_id,
            market.money(p, pf["cash"], currency=market.account_currency(p, cfg)),
        ))
        return 0
    except Exception:
        if not recorded:
            try:
                state = ticket.load_state(a.state)
                state.setdefault("orders", []).append({
                    "at": ticket.local_iso(now_utc, p=p), "date": today, "index": a.index,
                    "fingerprint": fp, "symbol": sym, "side": side,
                    "qty": ticket._str_num(vol), "status": "unknown", "command_id": cmd_id,
                    "created_utc": _fmt_utc(now_utc), "broker": "mt5-demo",
                })
                ticket.write_json(a.state, state)
            except Exception:
                pass
        raise


def cmd_close(a):
    cfg, p = _load_cfg_and_profile(a.config)
    _require_enabled(cfg)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    now_utc = ticket.parse_now(a.now, p=p)
    scalars, _, _, _ = read_status(bdir, now_utc)
    if scalars.get("terminal_trade_allowed") != "1" or scalars.get("ea_trade_allowed") != "1":
        raise BridgeError("algorithmic trading is disabled in MT5")

    if a.all:
        action, bsym, sym_label = "close_all", "", "ALL"
    else:
        if not a.symbol:
            raise BridgeError("pass SYMBOL or --all")
        sym = _require_fx_symbol(p, a.symbol)
        bsym = to_broker_symbol(cfg, sym)
        action, sym_label = "close", sym

    cmd_id = "%s-close-%04d" % (now_utc.strftime("%Y%m%d%H%M%S"), random.randint(0, 9999))
    fields = [
        ("id", cmd_id), ("created_utc", _fmt_utc(now_utc)), ("action", action),
        ("symbol", bsym), ("side", ""), ("volume", "0"), ("sl", "0"), ("tp", "0"),
        ("deviation_points", str(a.deviation)), ("comment", "TSID-close"),
    ]
    res = _send_and_wait(bdir, cmd_id, fields, timeout=a.timeout, poll=a.poll)
    if res is None:
        print("TIMEOUT waiting for close result (id=%s). Run `bridge.py sync` and `bridge.py positions`." % cmd_id)
        return 1
    if res.get("status", "").lower() != "filled":
        print("MT5 close %s: %s" % (res.get("status"), res.get("message", "")))
        return 1
    print("Close %s: %s" % (sym_label, res.get("message", "ok")))
    return 0


def cmd_stop(a):
    cfg, _ = _load_cfg_and_profile(a.config)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    _atomic_write_text(os.path.join(bdir, "STOP"), "STOP\n")
    print("Created STOP file in %s. EA will close all MagicNumber positions and refuse new opens." % bdir)
    return 0


def cmd_resume(a):
    cfg, _ = _load_cfg_and_profile(a.config)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    stop_path = os.path.join(bdir, "STOP")
    if os.path.isfile(stop_path):
        _retry_io(stop_path, lambda: os.remove(stop_path))
        print("Deleted STOP file in %s." % bdir)
    else:
        print("No STOP file present in %s." % bdir)
    return 0


def cmd_sync(a):
    cfg, p = _load_cfg_and_profile(a.config)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    now_utc = ticket.parse_now(a.now, p=p)
    state = ticket.load_state(a.state)
    seen_deals = _recorded_deal_tickets(state)
    added = 0

    # 1. Check any unresolved 'unknown' commands in outbox/
    for rec in list(state.get("orders", [])):
        if rec.get("status") != "unknown" or not rec.get("command_id"):
            continue
        cid = rec["command_id"]
        res_path = os.path.join(bdir, "outbox", "%s.txt" % cid)
        if not os.path.isfile(res_path):
            continue
        res, _, _ = _read_kv_file(res_path)
        if res.get("status", "").lower() == "filled":
            dt_id = str(res.get("deal_ticket") or "0")
            if dt_id != "0" and dt_id in seen_deals:
                continue
            px = ticket._f(res.get("price"))
            vol = ticket._f(res.get("volume") or rec.get("qty"))
            if px is None or px <= 0 or vol is None or vol <= 0:
                continue
            sym = _require_fx_symbol(p, rec.get("symbol"))
            t_utc = _parse_utc(res.get("time_utc")) or now_utc
            day = market.to_local(p, t_utc).date().isoformat()
            _record_fill_both(
                a.state, a.portfolio, cfg, p, t_utc, day, sym, rec["side"],
                vol, px,
                fp=rec.get("fingerprint"), cmd_id=cid,
                mt5_ticket=res.get("ticket"), deal_ticket=dt_id,
            )
            if dt_id != "0":
                seen_deals.add(dt_id)
            added += 1

    # 2. Replay unseen deals from deals.txt
    filled_cids = set(
        r.get("command_id") for r in state.get("orders", [])
        if r.get("status") == "filled" and r.get("command_id")
    )
    pending_by_deal = {}
    placed_by_ticket = {}
    for rec in state.get("orders", []):
        if rec.get("command_id") in filled_cids:
            continue
        if rec.get("status") == "filled_price_pending" and rec.get("mt5_deal_ticket"):
            pending_by_deal[str(rec["mt5_deal_ticket"])] = rec
        if rec.get("status") in ("placed", "filled_price_pending") and rec.get("mt5_ticket"):
            placed_by_ticket[str(rec["mt5_ticket"])] = rec

    deals_path = os.path.join(bdir, "deals.txt")
    if os.path.isfile(deals_path):
        for raw in _read_bridge_text(deals_path).splitlines():
            line = raw.strip()
            if not line:
                continue
            cols = [c.strip() for c in line.split(",")]
            if len(cols) < 10:
                continue
            dt_id, pos_id, t_str, bsym, side, vol_s, px_s, _prof, comm_s, swap_s = cols[:10]
            if not dt_id or dt_id in seen_deals:
                continue
            vol_f = ticket._f(vol_s)
            px_f = ticket._f(px_s)
            if vol_f is None or vol_f <= 0 or px_f is None or px_f <= 0:
                continue
            sym = to_pack_symbol(cfg, p, bsym)
            if sym not in market.pair_symbols(p):
                continue
            t_utc = _parse_utc(t_str) or now_utc
            day = market.to_local(p, t_utc).date().isoformat()
            cost = max(0.0, -(float(comm_s) + float(swap_s)))
            matched = pending_by_deal.get(dt_id)
            if matched is None and pos_id not in ("", "0"):
                matched = placed_by_ticket.get(pos_id)
            if matched and (matched.get("symbol") != sym or matched.get("side") != side.lower()):
                matched = None
            if matched:
                pending_by_deal.pop(str(matched.get("mt5_deal_ticket") or ""), None)
                placed_by_ticket.pop(str(matched.get("mt5_ticket") or ""), None)
            _record_fill_both(
                a.state, a.portfolio, cfg, p, t_utc, day, sym, side.lower(),
                vol_f, px_f, fee=cost if cost > 0 else None,
                fp=matched.get("fingerprint") if matched else None,
                cmd_id=matched.get("command_id") if matched else None,
                mt5_ticket=pos_id if pos_id not in ("", "0") else None,
                deal_ticket=dt_id,
            )
            seen_deals.add(dt_id)
            added += 1

    print("Sync complete: %d new fill(s) recorded." % added)
    return 0


def cmd_resolve(a):
    if not a.not_sent:
        raise BridgeError("pass --not-sent to resolve an unknown or placed order")
    cfg, p = _load_cfg_and_profile(a.config)
    bdir = _resolve_bridge_dir(a.bridge_dir, cfg)
    now_utc = ticket.parse_now(a.now, p=p)
    today = market.to_local(p, now_utc).date().isoformat()

    orders_doc = ticket.read_json(a.orders, "orders")
    orders = orders_doc.get("orders") if isinstance(orders_doc, dict) else orders_doc
    order = ticket._pick(orders, a.index)
    sym = _require_fx_symbol(p, order.get("symbol"))
    fp = ticket.fingerprint(order)

    state = ticket.load_state(a.state)
    rec = ticket.latest(state, fp, today)
    if not rec or rec.get("status") not in ("unknown", "placed"):
        raise BridgeError("order %d latest record today is %r (expected 'unknown' or 'placed')"
                          % (a.index, rec.get("status") if rec else None))

    created_utc = _record_created_utc(rec)
    if created_utc is None:
        raise BridgeError("cannot determine created_utc for order %d (command_id=%r)"
                          % (a.index, rec.get("command_id")))

    _, positions, _, _ = read_status(bdir, now_utc)
    for pos in positions:
        if to_pack_symbol(cfg, p, pos["symbol"]) == sym:
            raise BridgeError("refused: status.txt shows open %s position #%s (%s %.2f); run `bridge.py sync`"
                              % (sym, pos["ticket"], pos["side"], pos["volume"]))

    deals_path = os.path.join(bdir, "deals.txt")
    if os.path.isfile(deals_path):
        for raw in _read_bridge_text(deals_path).splitlines():
            line = raw.strip()
            if not line:
                continue
            cols = [c.strip() for c in line.split(",")]
            if len(cols) < 10:
                continue
            dt_id, _pos_id, t_str, bsym = cols[:4]
            if to_pack_symbol(cfg, p, bsym) != sym:
                continue
            t_utc = _parse_utc(t_str)
            if t_utc is None or t_utc >= created_utc:
                raise BridgeError("refused: deals.txt has %s deal #%s at %s (>= created_utc %s); run `bridge.py sync`"
                                  % (sym, dt_id, t_str, _fmt_utc(created_utc)))

    state.setdefault("orders", []).append({
        "at": ticket.local_iso(now_utc, p=p), "date": today, "index": a.index,
        "fingerprint": fp, "symbol": sym,
        "side": rec.get("side") or str(order.get("side", "")).lower(),
        "qty": rec.get("qty") or ticket._str_num(ticket._f(order.get("qty")) or 0),
        "status": "not_sent", "command_id": rec.get("command_id"),
        "reason": a.reason, "broker": "mt5-demo",
    })
    ticket.write_json(a.state, state)
    print("Resolved order %d (%s, id=%s) as 'not_sent': %s"
          % (a.index, sym, rec.get("command_id"), a.reason))
    print("You can now approve and send a fresh ticket for order %d." % a.index)
    return 0


# ---------------------------------------------------------------- EA install & compile

def _read_text_auto(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    if b"\x00" in raw[:64]:
        return raw.decode("utf-16-le", errors="replace")
    return raw.decode("utf-8", errors="replace")


def discover_mt5_terminals(appdata=None):
    base_app = appdata if appdata is not None else os.environ.get("APPDATA")
    if not base_app:
        return []
    term_root = os.path.join(base_app, "MetaQuotes", "Terminal")
    if not os.path.isdir(term_root):
        return []
    found = []
    for entry in sorted(os.listdir(term_root)):
        data_dir = os.path.join(term_root, entry)
        experts_dir = os.path.join(data_dir, "MQL5", "Experts")
        origin_file = os.path.join(data_dir, "origin.txt")
        if os.path.isdir(experts_dir) and os.path.isfile(origin_file):
            install_path = _read_text_auto(origin_file).strip().splitlines()[0].strip()
            found.append((entry, data_dir, install_path))
    return found


def parse_metaeditor_log(log_path):
    if not os.path.isfile(log_path):
        raise BridgeError("MetaEditor log not found: %s" % log_path)
    text = _read_text_auto(log_path)
    lines = text.splitlines()
    m = re.search(r"result:\s*(\d+)\s+errors?,\s*(\d+)\s+warnings?", text, re.IGNORECASE)
    if not m:
        raise BridgeError("MetaEditor log missing result line (%s)" % log_path)
    errors = int(m.group(1))
    warnings = int(m.group(2))
    err_lines = [ln.strip() for ln in lines if re.search(r"\berror\b", ln, re.IGNORECASE) and not re.search(r"\bresult:", ln, re.IGNORECASE)]
    return errors, warnings, err_lines


def install_ea(terminal_id=None, no_compile=False, appdata=None, platform_name=None):
    plat = platform_name if platform_name is not None else os.name
    if plat != "nt":
        raise BridgeError("bridge.py install-ea is Windows-only (MetaEditor64 is a Windows binary)")

    terminals = discover_mt5_terminals(appdata=appdata)
    if not terminals:
        raise BridgeError("no MT5 data folder found under %APPDATA%\\MetaQuotes\\Terminal (expected MQL5\\Experts and origin.txt)")

    if terminal_id:
        matches = [t for t in terminals if t[0].lower() == terminal_id.lower()]
        if not matches:
            avail = ", ".join(t[0] for t in terminals)
            raise BridgeError("MT5 terminal %r not found; available: %s" % (terminal_id, avail))
        tid, data_dir, install_dir = matches[0]
    elif len(terminals) == 1:
        tid, data_dir, install_dir = terminals[0]
    else:
        listing = "\n".join("  %s  (%s)" % (t[0], t[2]) for t in terminals)
        raise BridgeError("multiple MT5 data folders found; pass --terminal ID:\n%s" % listing)

    src_mq5 = os.path.join(_HERE, "mql5", "TraderSkillBridge.mq5")
    if not os.path.isfile(src_mq5):
        raise BridgeError("EA source not found: %s" % src_mq5)

    experts_dir = os.path.join(data_dir, "MQL5", "Experts")
    dst_mq5 = os.path.join(experts_dir, "TraderSkillBridge.mq5")
    bak_mq5 = dst_mq5 + ".bak"
    had_existing = os.path.isfile(dst_mq5)
    if had_existing:
        shutil.copy2(dst_mq5, bak_mq5)
    shutil.copy2(src_mq5, dst_mq5)

    if no_compile:
        print("Copied TraderSkillBridge.mq5 to %s (--no-compile)." % dst_mq5)
        return 0

    metaeditor = shutil.which("metaeditor64", path=install_dir)
    if not metaeditor:
        cand = os.path.join(install_dir, "metaeditor64.exe")
        if os.path.isfile(cand):
            metaeditor = cand
    if not metaeditor:
        if had_existing and os.path.isfile(bak_mq5):
            shutil.copy2(bak_mq5, dst_mq5)
        raise BridgeError("metaeditor64.exe not found in %s" % install_dir)

    log_path = os.path.join(experts_dir, "TraderSkillBridge.compile.log")
    if os.path.isfile(log_path):
        os.remove(log_path)
    subprocess.run(
        [metaeditor, "/compile:%s" % dst_mq5, "/log:%s" % log_path],
        capture_output=True, text=True, check=False,
    )
    try:
        errors, _warnings, err_lines = parse_metaeditor_log(log_path)
    except BridgeError as e:
        if had_existing and os.path.isfile(bak_mq5):
            shutil.copy2(bak_mq5, dst_mq5)
        raise BridgeError("%s (log: %s)" % (e, log_path))

    if errors > 0:
        if had_existing and os.path.isfile(bak_mq5):
            shutil.copy2(bak_mq5, dst_mq5)
        detail = "\n".join(err_lines[:10]) if err_lines else "see log"
        raise BridgeError("MetaEditor compile failed (%d error(s), log: %s):\n%s" % (errors, log_path, detail))

    print("Compiled. MT5 reloads an attached EA automatically after a recompile and keeps its inputs; check with bridge.py status.")
    return 0


def cmd_install_ea(a):
    return install_ea(terminal_id=a.terminal, no_compile=a.no_compile)


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="MT5 demo-only file bridge for Trader Skill ID")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--bridge-dir", default=None)
    ap.add_argument("--now", default=None, help="Pin clock (e.g. '2026-11-26 05:00' or '...Z')")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Check MT5 demo status, algo flags, heartbeat, and FlatTimeUTC")

    pq = sub.add_parser("quote", help="Show live bid/ask/spread from status.txt")
    pq.add_argument("symbol")

    sub.add_parser("positions", help="List open MT5 positions for this EA")

    ps = sub.add_parser("send", help="Send an approved order from trader/orders.json to MT5 demo")
    ps.add_argument("--index", type=int, required=True)
    ps.add_argument("--orders", default="trader/orders.json")
    ps.add_argument("--risk", default="trader/state/risk.json")
    ps.add_argument("--state", default="trader/state/broker.json")
    ps.add_argument("--portfolio", default="trader/portfolio.json")
    ps.add_argument("--deviation", type=int, default=20)
    ps.add_argument("--timeout", type=float, default=15.0)
    ps.add_argument("--poll", type=float, default=0.2)

    pc = sub.add_parser("close", help="Close open MT5 position(s) for this EA")
    pc.add_argument("symbol", nargs="?")
    pc.add_argument("--all", action="store_true")
    pc.add_argument("--deviation", type=int, default=20)
    pc.add_argument("--timeout", type=float, default=15.0)
    pc.add_argument("--poll", type=float, default=0.2)

    sub.add_parser("stop", help="Create STOP file to close all EA positions and halt opens")
    sub.add_parser("resume", help="Delete STOP file to resume")

    py = sub.add_parser("sync", help="Idempotently sync outbox/ and deals.txt into broker.json")
    py.add_argument("--state", default="trader/state/broker.json")
    py.add_argument("--portfolio", default="trader/portfolio.json")

    pr = sub.add_parser("resolve", help="Mark an unknown/placed order as not_sent after verifying no position or deal")
    pr.add_argument("--index", type=int, required=True)
    pr.add_argument("--not-sent", action="store_true", dest="not_sent")
    pr.add_argument("--reason", default="confirmed no position in status.txt and no deal in deals.txt")
    pr.add_argument("--orders", default="trader/orders.json")
    pr.add_argument("--state", default="trader/state/broker.json")

    pi = sub.add_parser("install-ea", help="Copy TraderSkillBridge.mq5 to MT5 MQL5\\Experts and compile (Windows)")
    pi.add_argument("--terminal", default=None, help="MT5 Terminal ID when multiple data folders exist")
    pi.add_argument("--no-compile", action="store_true", help="Copy .mq5 without running metaeditor64.exe")

    args = ap.parse_args(argv)
    handlers = {
        "status": cmd_status, "quote": cmd_quote, "positions": cmd_positions,
        "send": cmd_send, "close": cmd_close, "stop": cmd_stop, "resume": cmd_resume,
        "sync": cmd_sync, "resolve": cmd_resolve, "install-ea": cmd_install_ea,
    }
    try:
        return handlers[args.cmd](args)
    except (BridgeError, ticket.TicketError) as e:
        print("bridge.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
