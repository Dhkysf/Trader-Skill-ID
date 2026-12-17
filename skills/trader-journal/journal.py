#!/usr/bin/env python3
"""Trade journal & edge check (trader-journal). Standard library only.

Rebuilds closed trades FIFO per symbol from trader/state/broker.json (or reads
a CSV export with an r column, or pnl + risk columns) and runs quant-trading-math
statistics to answer: is my edge real, how many more trades do I need, and how
much may I risk?

    python journal.py stats
    python journal.py stats --csv trades.csv --trials 5
    python journal.py stats --symbol BBCA --setup orb --since 2026-10-01 --json
"""

import argparse
import csv
from decimal import Decimal, ROUND_HALF_UP
import json
import math
import os
import re
import statistics
import sys

_CORE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "trader-core"))
if _CORE not in sys.path:
    sys.path.insert(0, _CORE)
import market  # noqa: E402
import quant  # noqa: E402


class JournalError(Exception):
    pass


def _read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise JournalError("missing %s: %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as e:
        raise JournalError("could not read %s (%s): %s" % (what, path, e))


def _f(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _fx_pnl(prof, sym, open_side, open_px, close_px, qty, acct_ccy, usdidr):
    """FX P&L in account currency from real open/close fill prices (no extra spread)."""
    pip = market.pip_size(prof, sym)
    # shortcut: converts FX P&L using the latest USDIDR from prices.json or --usdidr rather than historical close-date FX rates; upgrade when historical rates are stored per fill
    pip_val = market.pip_value(prof, sym, close_px, acct_ccy, usdidr)
    d_open = market._to_decimal(open_px)
    d_close = market._to_decimal(close_px)
    d_pips = ((d_close - d_open) if open_side == "buy" else (d_open - d_close)) / pip
    q_step = Decimal("1") if acct_ccy == "IDR" else Decimal("0.01")
    return float((d_pips * pip_val * market._to_decimal(qty)).quantize(q_step, rounding=ROUND_HALF_UP))


def reconstruct_broker(state, cfg=None, p=None, usdidr=None):
    """Rebuild closed round-trip trades FIFO per symbol from broker.json state."""
    prof = p or market.from_config(cfg)
    is_fx = market.is_fx(prof)
    acct_ccy = market.account_currency(prof, cfg) if is_fx else (prof.get("currency") or "IDR").upper()
    pending = {}
    open_lots = {}
    trades = []

    for rec in (state or {}).get("orders", []):
        st = str(rec.get("status") or "").lower()
        sym = market.base_symbol(prof, rec.get("symbol"))
        side = str(rec.get("side") or "").lower()
        if not sym or side not in ("buy", "sell"):
            continue

        if st == "approved" and rec.get("kind") != "exit":
            qty = _f(rec.get("qty"))
            ml = _f(rec.get("max_loss"))
            stop = _f(rec.get("stop"))
            if qty and qty > 0 and stop is not None and ml and ml > 0:
                pending[(sym, side)] = {
                    "stop": stop,
                    "max_loss": ml,
                    "qty": qty,
                    "remaining_qty": qty,
                    "setup": rec.get("setup") or "unknown",
                }
            else:
                pending.pop((sym, side), None)
            continue

        if st != "filled":
            continue

        qty = _f(rec.get("qty"))
        price = _f(rec.get("price"))
        if not qty or qty <= 0 or not price or price <= 0:
            continue
        fee = _f(rec.get("fee")) or 0.0
        date = str(rec.get("date") or str(rec.get("at", ""))[:10])
        lots = open_lots.setdefault(sym, [])
        rem = qty

        while rem > 1e-9 and lots and lots[0]["side"] != side:
            lot = lots[0]
            take = min(rem, lot["qty"])
            e_fee = lot["fee"] * (take / lot["orig_qty"])
            x_fee = fee * (take / qty)
            if is_fx:
                pnl = _fx_pnl(prof, sym, lot["side"], lot["price"], price, take, acct_ccy, usdidr) - e_fee - x_fee
            else:
                sign = 1.0 if lot["side"] == "buy" else -1.0
                pnl = sign * (price - lot["price"]) * take - e_fee - x_fee
            risk = (lot["unit_risk"] * take) if lot["unit_risk"] is not None else None
            r_val = (pnl / risk) if (risk is not None and risk > 0) else None
            trades.append({
                "symbol": sym,
                "side": lot["side"],
                "qty": take,
                "open_date": lot["date"],
                "close_date": date,
                "open_price": lot["price"],
                "close_price": price,
                "stop": lot["stop"],
                "risk": risk,
                "pnl": pnl,
                "r": r_val,
                "setup": lot["setup"],
            })
            lot["qty"] = round(lot["qty"] - take, 9)
            rem = round(rem - take, 9)
            if lot["qty"] <= 1e-9:
                lots.pop(0)

        if not lots and rem <= 1e-9:
            pending.pop((sym, "buy"), None)
            pending.pop((sym, "sell"), None)

        if rem > 1e-9:
            appr = pending.get((sym, side))
            unit_risk, stop, setup = None, None, "unknown"
            if appr and appr["remaining_qty"] > 1e-9:
                unit_risk = appr["max_loss"] / appr["qty"]
                stop = appr["stop"]
                setup = appr["setup"]
                appr["remaining_qty"] = round(appr["remaining_qty"] - rem, 9)
                if appr["remaining_qty"] <= 1e-9:
                    pending.pop((sym, side), None)
            lots.append({
                "side": side,
                "qty": rem,
                "orig_qty": rem,
                "price": price,
                "fee": fee * (rem / qty),
                "date": date,
                "stop": stop,
                "unit_risk": unit_risk,
                "setup": setup,
            })

    return trades


def _parse_num(raw, semicolon=False):
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if semicolon:
        if "," in s:
            s = s.replace(".", "").replace(",", ".")
        elif s.count(".") > 1:
            s = s.replace(".", "")
    return _f(s)


def read_csv(path, p=None):
    """Read closed trades from a CSV file with an r column (or pnl + risk columns)."""
    if not os.path.exists(path):
        raise JournalError("CSV file not found: %s" % path)
    with open(path, encoding="utf-8-sig", newline="") as fh:
        sample = fh.readline()
        if not sample:
            raise JournalError("CSV file is empty: %s" % path)
        semicolon = ";" in sample and ("," not in sample or sample.count(";") >= sample.count(","))
        fh.seek(0)
        reader = csv.DictReader(fh, delimiter=";" if semicolon else ",")
        if not reader.fieldnames:
            raise JournalError("CSV file has no header: %s" % path)
        cols = {c.strip().lower(): c for c in reader.fieldnames if c}
        has_r = "r" in cols
        has_pr = "pnl" in cols and "risk" in cols
        if not has_r and not has_pr:
            raise JournalError("CSV needs an 'r' column (or 'pnl' and 'risk' columns)")

        trades = []
        for row in reader:
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            if not any(norm.values()):
                continue
            r_val = _parse_num(norm.get("r"), semicolon) if has_r else None
            pnl = _parse_num(norm.get("pnl"), semicolon) if "pnl" in cols else None
            risk = _parse_num(norm.get("risk"), semicolon) if "risk" in cols else None
            if r_val is None and pnl is not None and risk is not None and risk > 0:
                r_val = pnl / risk
            sym = norm.get("symbol") or ""
            if sym and p is not None:
                sym = market.base_symbol(p, sym)
            trades.append({
                "symbol": sym,
                "side": norm.get("side") or "",
                "qty": _parse_num(norm.get("qty"), semicolon),
                "open_date": norm.get("open_date") or norm.get("date") or "",
                "close_date": norm.get("close_date") or norm.get("date") or "",
                "open_price": None,
                "close_price": None,
                "stop": _parse_num(norm.get("stop"), semicolon),
                "risk": risk,
                "pnl": pnl,
                "r": r_val,
                "setup": norm.get("setup") or "unknown",
            })
        return trades


def filter_trades(trades, symbol=None, setup=None, since=None, p=None):
    """Filter trades by symbol, setup, and/or close_date >= since."""
    if since is not None and not re.match(r"^\d{4}-\d{2}-\d{2}$", since):
        raise JournalError("--since wants YYYY-MM-DD, got %r" % since)
    sym_target = market.base_symbol(p, symbol) if symbol else None
    setup_target = setup.strip().lower() if setup else None
    out = []
    for t in trades:
        if sym_target and market.base_symbol(p, t.get("symbol")) != sym_target:
            continue
        if setup_target and str(t.get("setup") or "unknown").strip().lower() != setup_target:
            continue
        if since:
            cd = str(t.get("close_date") or "")[:10]
            if not cd or cd < since:
                continue
        out.append(t)
    return out


def analyze(trades, trials=1):
    """Compute edge and risk statistics over closed trades."""
    if trials < 1:
        raise JournalError("--trials must be >= 1")
    with_r = [t for t in trades if t.get("r") is not None]
    skipped = [t for t in trades if t.get("r") is None]
    rs = [float(t["r"]) for t in with_r]
    n = len(rs)

    wins = [x for x in rs if x > 0.0]
    losses = [x for x in rs if x < 0.0]
    win_rate = (len(wins) / n) if n else None
    avg_r = statistics.mean(rs) if n else None
    sd_r = statistics.stdev(rs) if n >= 2 else None
    payoff_b = (statistics.mean(wins) / abs(statistics.mean(losses))) if (wins and losses) else None
    pf = quant.profit_factor(rs) if n else None
    sr = quant.sharpe(rs)
    t_stat = quant.sharpe_tstat(rs)
    sk = quant.sample_skew(rs)
    ku = quant.raw_kurtosis(rs)
    p_psr = quant.psr(sr, n, sk, ku, benchmark=0.0)
    emax = quant.expected_max_sharpe(trials, 1.0 / math.sqrt(n - 1)) if (trials > 1 and n >= 2) else (0.0 if trials == 1 else None)
    p_dsr = quant.dsr(sr, n, n_trials=trials, skew=sk, kurtosis=ku) if trials > 1 else None
    trl_bench = emax if (trials > 1 and emax is not None) else 0.0
    m_trl = quant.min_trl(sr, sk, ku, benchmark=trl_bench, confidence=0.95)
    mdd_r = quant.max_drawdown_r(rs)
    mdd_eq = quant.max_drawdown_equity(quant.equity_curve(rs, 0.01))
    streak = quant.longest_losing_streak(rs)
    var95, es95 = quant.historical_var_es(rs, confidence=0.95)

    pnls = [float(t["pnl"]) for t in with_r if t.get("pnl") is not None]
    mdd_money = quant.max_drawdown_r(pnls) if pnls else None

    if n == 0:
        kelly_full, kelly_half = None, None
    elif wins and not losses:
        kelly_full, kelly_half = 1.0, 0.5
    elif not wins:
        kelly_full, kelly_half = 0.0, 0.0
    else:
        kelly_full = quant.kelly(win_rate, payoff_b)
        kelly_half = (0.5 * kelly_full) if kelly_full is not None else None

    gate = min(p_psr, p_dsr) if (trials > 1 and p_psr is not None and p_dsr is not None) else p_psr
    if (n >= 10 and losses
            and p_psr is not None and p_psr >= 0.975
            and (trials <= 1 or (p_dsr is not None and p_dsr >= 0.975))
            and n >= 60 and m_trl is not None and m_trl <= n):
        verdict = "edge looks real"
    elif n >= 10 and losses and gate is not None and gate >= 0.80:
        verdict = "promising but unproven"
    else:
        verdict = "no evidence of edge"

    return {
        "trades": n,
        "skipped_no_stop": len(skipped),
        "skipped_trades": skipped,
        "win_rate": win_rate,
        "avg_r": avg_r,
        "sd_r": sd_r,
        "payoff_b": payoff_b,
        "profit_factor": pf,
        "sharpe": sr,
        "t_stat": t_stat,
        "skew": sk,
        "kurtosis": ku,
        "psr": p_psr,
        "trials": trials,
        "expected_max_sharpe": emax,
        "dsr": p_dsr,
        "min_trl": m_trl,
        "max_drawdown_r": mdd_r,
        "max_drawdown_money": mdd_money,
        "max_drawdown_equity_1pct": mdd_eq,
        "longest_losing_streak": streak,
        "var_95_r": var95,
        "es_95_r": es95,
        "kelly_full": kelly_full,
        "kelly_half": kelly_half,
        "verdict": verdict,
    }


def format_report(res, p=None, cfg=None):
    """Render a human-readable journal and edge-check report."""
    prof = p or market.load("idx")
    acct_ccy = market.account_currency(prof, cfg) if market.is_fx(prof) else (prof.get("currency") or "IDR").upper()
    n = res["trades"]
    lines = ["Journal & edge check: %d closed trade(s) with R" % n +
             ((" (%d skipped: no stop)" % res["skipped_no_stop"]) if res["skipped_no_stop"] else "") + "."]
    if res["skipped_trades"]:
        for t in res["skipped_trades"]:
            lines.append("  Skipped (no stop): %s %s %s on %s" % (
                t.get("side") or "?", t.get("symbol") or "?", t.get("qty") or "", t.get("close_date") or "?"))
    if n == 0:
        lines.append("Verdict: %s." % res["verdict"])
        lines.append("Educational, not financial advice.")
        return "\n".join(lines)

    pf_s = ("%.2f" % res["profit_factor"]) if res["profit_factor"] is not None else "n/a (no losses)"
    small_sample = (n < 10 or res["profit_factor"] is None)
    if small_sample:
        lines.append("  Win rate: %.1f %% | Avg R (expectancy): %+.3f R | Profit factor: %s" % (
            res["win_rate"] * 100.0, res["avg_r"], pf_s))
        lines.append("  Too few trades for edge statistics (%d closed, need 10 with at least one loss)" % n)
    else:
        sr_s = ("%.3f (t=%.2f)" % (res["sharpe"], res["t_stat"])) if res["sharpe"] is not None else "n/a"
        lines.append("  Win rate: %.1f %% | Avg R (expectancy): %+.3f R | Profit factor: %s | Sharpe/trade: %s" % (
            res["win_rate"] * 100.0, res["avg_r"], pf_s, sr_s))

        if res["psr"] is not None:
            lines.append("  PSR (chance the edge is above zero): %.1f %% (need 97.5 %%)" % (res["psr"] * 100.0))
        if res["trials"] > 1 and res["dsr"] is not None:
            lines.append("  DSR (%d trials, max noise SR %.3f): %.1f %% (need 97.5 %%)" % (
                res["trials"], res["expected_max_sharpe"], res["dsr"] * 100.0))
        if res["trials"] > 1:
            if res["min_trl"] is not None:
                lines.append("  MinTRL (95 %%, vs luck benchmark of %d trials): about %.0f trades needed, you have %d" % (
                    res["trials"], res["min_trl"], n))
            else:
                lines.append("  MinTRL (95 %%, vs luck benchmark of %d trials): the Sharpe is not above the luck benchmark of %d trials, so no number of trades proves an edge" % (
                    res["trials"], res["trials"]))
        elif res["min_trl"] is not None:
            lines.append("  MinTRL (95 %%): about %.0f trades needed, you have %d" % (res["min_trl"], n))
        else:
            lines.append("  MinTRL (95 %): average R is not above zero, so no number of trades proves an edge")

    mdd_m = (" | %s" % market.money(prof, res["max_drawdown_money"], currency=acct_ccy)) if res["max_drawdown_money"] is not None else ""
    lines.append("  Max drawdown: %.2f R%s (%.2f %% at 1 %% risk) | Longest losing streak: %d" % (
        res["max_drawdown_r"], mdd_m, res["max_drawdown_equity_1pct"] * 100.0, res["longest_losing_streak"]))
    if not small_sample:
        lines.append("  Historical VaR 95 %% per trade: %.2f R (ES %.2f R)" % (res["var_95_r"], res["es_95_r"]))
        if res["kelly_full"] is not None:
            lines.append("  Kelly per trade: full %.1f %% / half %.1f %% of account" % (
                res["kelly_full"] * 100.0, res["kelly_half"] * 100.0))
    lines.append("Verdict: %s." % res["verdict"])
    lines.append("Educational, not financial advice.")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Trade journal and edge check (trader-journal).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("stats", help="summarize closed trades and test whether the edge is real")
    p.add_argument("--state", default="trader/state/broker.json")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--prices", help="prices JSON for FX USDIDR conversion (default trader/prices.json if present)")
    p.add_argument("--usdidr", type=float, help="USDIDR rate for forex IDR accounts")
    p.add_argument("--csv", help="read closed trades from a CSV file (r, or pnl + risk)")
    p.add_argument("--trials", type=int, default=1, help="number of setups/variants tried (default 1)")
    p.add_argument("--setup", help="filter by setup name")
    p.add_argument("--symbol", help="filter by symbol")
    p.add_argument("--since", help="filter trades closed on or after YYYY-MM-DD")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        cfg = _read_json(a.config, "config", required=False) or {}
        prof = market.from_config(cfg)
        if a.csv:
            trades = read_csv(a.csv, p=prof)
        else:
            state = _read_json(a.state, "broker state", required=False) or {"orders": []}
            usdidr = a.usdidr
            ppath = a.prices or ("trader/prices.json" if os.path.exists("trader/prices.json") else None)
            if usdidr is None and ppath and os.path.exists(ppath):
                pdoc = _read_json(ppath, "prices", required=False) or {}
                usdidr = _f((pdoc.get("prices") or {}).get("USDIDR"))
            trades = reconstruct_broker(state, cfg, p=prof, usdidr=usdidr)
        trades = filter_trades(trades, symbol=a.symbol, setup=a.setup, since=a.since, p=prof)
        res = analyze(trades, trials=a.trials)
        if a.json:
            out = {k: v for k, v in res.items() if k != "skipped_trades"}
            print(json.dumps(out, indent=2))
        else:
            print(format_report(res, p=prof, cfg=cfg))
        return 0
    except (JournalError, ValueError) as e:
        print("journal.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
