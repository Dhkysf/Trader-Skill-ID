#!/usr/bin/env python3
"""Chart Scanner for trader-scanner: scan IDX charts for setups. Standard library only.

    python scan.py universe --from data\\daftar-saham.csv   # IDX list -> trader/universe.txt
    python scan.py daily                                  # before the open: daily setups -> trader/watchlist.json
    python scan.py daily --symbols BBCA,BBRI,TLKM         # or --watchlist FILE, or --limit 200
    python scan.py orb                                    # after 09:20 WIB: opening-range breakouts so far
    python scan.py orb --at 10:15 --or-minutes 15         # cut the clock at 10:15 WIB
    python scan.py orb --offline BBCA.JK.json.gz --now "2026-11-23 09:35" --min-price 0

universe  Reads an IDX Daftar Saham CSV (comma or semicolon separated, dropping
          Pemantauan Khusus rows) or plain text list (one code per line).

daily     Pre-market scan of daily CLOSES (Yahoo spark: 20 symbols a request,
          3 months of 1-day bars, closes only). Liquidity from the spark meta:
          regularMarketPrice >= --min-price (100) and traded value >=
          --min-value (5,000,000,000). Setups, from closes only:
            breakout_20d     the last close is above every close of the 20 before it
            bull_flag        up more than 10 % over the 10 sessions before the
                             last 5, then the last 5 closes inside a 5 % range
            reclaim_ma20     closed under the 20-day average, then closed above it
            oversold         RSI 14 (Wilder) under 30
            oversold_bounce  RSI 14 was under 30 yesterday and today closed up
          Today's daily bar is dropped until the session's close.

orb       Opening-range breakouts, 5-minute bars. The range is the first
          --or-minutes (15) of the session. Stage 1: spark closes for every
          symbol (1 day of 5-minute bars, 20 a request); a chart goes on only
          if a completed bar after the range closed at or above the highest
          close of the range (a necessary condition). Stage 2: each candidate's
          v8 chart (real highs and lows): range high = the highest high of the
          range bars, a hit = the first completed bar to CLOSE above it, at that
          bar's close time. Stage 2 fetches at most --max-confirm (200) charts,
          the most traded candidates first (price x volume so far), and says
          so when it stops short. A chart is usable only when every 5-minute
          bar from 09:00 to the cutoff is there (a missing bar is a halt or no
          trades). Floors: --min-price 100 (last close), --min-volume 0.

Bars: null closes are dropped, a bar off the 5-minute grid (the live tick,
like 10:49:45) is dropped, and a bar counts only once it is complete
(start + 5 minutes <= the clock). Times are WIB. --now pins the
clock ("2026-11-23 09:35", WIB; ...Z for UTC).

Yahoo's endpoints are free, unofficial and can lag. query2 first, query1 on
a 429 or 5xx, one retry after a pause on a 429. A polite pause between
requests (--pause). Partial results are reported as partial.

--offline PATH reads files instead of the network: daily and orb take a folder
of <T>.json v8 chart files or spark responses, or one file that is a spark
response, a v8 chart, or a bundle {"BBCA": <v8 json>, ...}. .json.gz is fine.

A scan is a list of charts that match a rule, not a list of stocks to buy.
Exit code 0 when the scan found something, 1 when it did not or could not run.
"""

import argparse
import csv
import datetime
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

_CORE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "trader-core"))
if _CORE not in sys.path:
    sys.path.insert(0, _CORE)
import market  # noqa: E402

UA = "Mozilla/5.0 (compatible; trader-skill-id/0.1; +https://github.com/Dhkysf/Trader-Skill-ID)"
YAHOO_HOSTS = ("https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com")
SPARK_MAX = 20      # Yahoo's spark answers 400 above 20 symbols
PAUSE = 0.3         # seconds between requests: be polite to free endpoints
BACKOFF = 5.0       # seconds to wait before the one retry after a 429
SLEEP = time.sleep  # tests swap this out
BAR_MIN = 5
RANGE_BARS_DEFAULT = 12
RANGE_BARS_MIN = 6
MAX_CONFIRM = 200   # stage-2 v8 charts per orb scan, most traded first
MIN_DAILY_BARS = 30
DEFAULT_UNIVERSE = "trader/universe.txt"
NOTE = "A scan is a list of charts that match a rule, not a list of stocks to buy."
FX_NOTE = "A scan is a list of charts that match a rule, not a list of trades to take."

_IDX = market.load("idx")

SETUPS = [
    ("breakout_20d", "20-day closing-high breakout"),
    ("bull_flag", "bull flag"),
    ("reclaim_ma20", "reclaimed the 20-day average"),
    ("oversold", "oversold (RSI under 30)"),
    ("oversold_bounce", "oversold bounce"),
]
LABEL = dict(SETUPS)


class ScanError(Exception):
    pass


# ---------------------------------------------------------------- time

def parse_now(text, p=None):
    """ISO time -> naive UTC. Naive times are interpreted in profile `p`'s local time."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    prof = p or _IDX
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise ScanError('--now wants a time like "2026-11-23 09:35" (%s) or ...Z (UTC)' % _tz_label(prof))
    if dt.tzinfo is None:
        return market.local_to_utc(prof, dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_hhmm(text, flag="--at"):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", text or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ScanError("%s wants a local time like 10:15" % flag)
    return datetime.time(int(m.group(1)), int(m.group(2)))


def _tz_label(p=None):
    return (p or _IDX).get("tz_label", "WIB")


def ts_to_local(ts, p=None):
    """Unix seconds -> naive local wall-clock time for profile `p`."""
    return market.to_local(p or _IDX, datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(ts)))


def _parse_now_in(text, p=None):
    """ISO time -> naive UTC. Naive times are interpreted in profile `p`'s local time."""
    return parse_now(text, p=p)


def _delay_line(p):
    delay = (p or {}).get("data_delay_min", 0)
    if delay > 0:
        ex = p.get("exchange") or p["id"].upper()
        return "%s data from Yahoo is about %d minutes late. Check your broker app before acting." % (ex, delay)
    return None


def _fmt_price(x, p=None, symbol=None):
    return market.price(p or _IDX, x, symbol=symbol)


def trading_day(d, p=None):
    """(is_trading_day, reason). Weekends and the profile's holiday list."""
    prof = p or _IDX
    if market.is_trading_day(prof, d):
        return True, ""
    name = (prof.get("holidays") or {}).get(d.isoformat())
    ex = prof.get("exchange", "IDX")
    return False, ("%s holiday: %s" % (ex, name)) if name else "weekend"


def clock_label(t):
    """datetime or time -> '10:15 AM'."""
    h = t.hour % 12 or 12
    return "%d:%02d %s" % (h, t.minute, "AM" if t.hour < 12 else "PM")


def day_label(d):
    return "%s %s" % (d.strftime("%a"), d.isoformat())


# ---------------------------------------------------------------- network

def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def yahoo_get(path):
    """GET a Yahoo Finance path. query2 first, query1 on a 429 or 5xx, and one
    more round after BACKOFF seconds if a 429 was seen. 4xx other than 429 is final."""
    last = "no answer"
    for attempt in (0, 1):
        saw_429 = False
        for host in YAHOO_HOSTS:
            try:
                return http_get(host + path)
            except urllib.error.HTTPError as e:
                last = "HTTP %d" % e.code
                try:
                    body = e.read().decode("utf-8", "replace") if 400 <= e.code < 500 and e.code != 429 else ""
                except Exception:
                    body = ""
                finally:
                    e.close()
                if e.code == 429:
                    saw_429 = True
                    continue
                if e.code >= 500:
                    continue
                if body.strip().startswith("{"):
                    return body  # Yahoo's JSON error ("No data found"), parsed by the caller
                raise ScanError("Yahoo answered %s for %s" % (last, path.split("?")[0]))
            except (urllib.error.URLError, OSError) as e:
                last = str(getattr(e, "reason", e))
                continue
        if attempt == 0 and saw_429:
            SLEEP(BACKOFF)
            continue
        break
    raise ScanError("Yahoo answered %s for %s" % (last, path.split("?")[0]))


def _norm_sym(sym, p=None):
    s = sym.upper()
    suf = (p or {}).get("yahoo_suffix") or ""
    if suf:
        if s.endswith(suf.upper()):
            return s[:-len(suf)]
        return s
    return s.replace("-", ".")


def to_yahoo(sym, p=None):
    s = sym.upper()
    suf = (p or {}).get("yahoo_suffix") or ""
    if suf:
        return s if s.endswith(suf.upper()) else s + suf
    return s.replace(".", "-")


def spark_path(symbols, rng, interval, p=None):
    return "/v7/finance/spark?symbols=%s&range=%s&interval=%s" % (
        ",".join(to_yahoo(s, p) for s in symbols), rng, interval)


def chart_path(sym, rng, interval, p=None):
    return "/v8/finance/chart/%s?range=%s&interval=%s" % (to_yahoo(sym, p), rng, interval)


# ---------------------------------------------------------------- parsing

def series_from_result(res):
    """A Yahoo chart result (v8 or one spark response) -> plain lists."""
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    t = res.get("timestamp") or []
    n = len(t)

    def col(k):
        v = q.get(k)
        return list(v) + [None] * (n - len(v)) if isinstance(v, list) else None
    return {"t": list(t), "c": col("close") or [None] * n, "o": col("open"), "h": col("high"),
            "l": col("low"), "v": col("volume"), "meta": res.get("meta") or {}}


def parse_spark(text_or_doc, wanted=None, p=None):
    """Spark JSON -> {SYM: series}. Symbols Yahoo does not know are simply missing
    from the answer. `wanted` maps Yahoo symbols back to ours (BRK-B -> BRK.B)."""
    doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
    sp = (doc or {}).get("spark") if isinstance(doc, dict) else None
    if not isinstance(sp, dict):
        raise ScanError("Yahoo's spark answer is not the shape this tool knows")
    err = sp.get("error")
    out = {}
    for item in sp.get("result") or []:
        resp = item.get("response") or []
        if not resp:
            continue
        ysym = item.get("symbol") or (resp[0].get("meta") or {}).get("symbol") or ""
        sym = (wanted or {}).get(ysym.upper(), _norm_sym(ysym, p))
        out[sym] = series_from_result(resp[0])
    if err and not out:
        raise ScanError("Yahoo spark: %s" % (err.get("description") or err.get("code") or err))
    return out


def parse_chart(text_or_doc, sym=""):
    """v8 chart JSON -> series. Raises ScanError for Yahoo's 'no data' answers."""
    try:
        doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
        chart = doc["chart"]
    except (ValueError, KeyError, TypeError):
        raise ScanError("Yahoo returned something unexpected for %s" % sym)
    res = chart.get("result")
    if not res:
        err = chart.get("error") or {}
        raise ScanError("no data for %s: %s" % (sym, err.get("description", "unknown ticker")))
    return series_from_result(res[0])


def _read_maybe_gz(path):
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _stem(name):
    for ext in (".json.gz", ".json"):
        if name.endswith(ext):
            return name[:-len(ext)]
    return name


def _absorb(doc, name_hint, data, errors, p=None):
    """One parsed offline JSON doc -> data / errors."""
    if isinstance(doc, dict) and "spark" in doc:
        data.update(parse_spark(doc, p=p))
    elif isinstance(doc, dict) and "chart" in doc:
        sym = ""
        try:
            sym = (doc["chart"].get("result") or [{}])[0]["meta"]["symbol"]
        except (AttributeError, KeyError, TypeError, IndexError):
            sym = name_hint
        if not sym:
            raise ScanError("an offline v8 chart without a symbol: name the file <TICKER>.json")
        sym = _norm_sym(sym, p)
        try:
            data[sym] = parse_chart(doc, sym)
        except ScanError as e:
            errors[sym] = str(e)
    elif isinstance(doc, dict):
        for k, v in doc.items():
            _absorb(v, k, data, errors, p=p)
    else:
        raise ScanError("offline file %s is not a spark answer, a v8 chart or a bundle" % name_hint)


def load_offline(path, p=None):
    """A folder of <T>.json(.gz) files or one file -> ({SYM: series}, {SYM: error})."""
    data, errors = {}, {}
    if os.path.isdir(path):
        names = sorted(f for f in os.listdir(path) if f.endswith((".json", ".json.gz")))
        if not names:
            raise ScanError("no .json files in %s" % path)
        for f in names:
            try:
                doc = json.loads(_read_maybe_gz(os.path.join(path, f)))
            except ValueError as e:
                raise ScanError("%s is not valid JSON: %s" % (f, e))
            if isinstance(doc, dict) and ("chart" in doc or "spark" in doc):
                _absorb(doc, "" if "spark" in doc else _stem(f), data, errors, p=p)
            else:
                _absorb(doc, "", data, errors, p=p)
    elif os.path.isfile(path):
        try:
            doc = json.loads(_read_maybe_gz(path))
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        _absorb(doc, "", data, errors, p=p)
    else:
        raise ScanError("no offline file or folder at %s" % path)
    return data, errors


# ---------------------------------------------------------------- universe

def parse_idx_universe(text, p=None):
    """IDX Daftar Saham CSV (',' or ';' separated) or plain text (one code per line) -> (kept, counts)."""
    prof = p or _IDX
    clean = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln for ln in clean.split("\n") if ln.strip()]
    if not lines:
        raise ScanError("empty universe file")
    first = lines[0]
    delim = ";" if ";" in first and first.count(";") >= first.count(",") else ","
    kept, counts = {}, {"rows": 0, "keep": 0}
    if delim in first:
        rows = list(csv.reader(lines, delimiter=delim))
        hdr = [" ".join(c.strip().lower().split()) for c in rows[0]]
        if "kode" in hdr:
            i_code = hdr.index("kode")
            i_name = hdr.index("nama perusahaan") if "nama perusahaan" in hdr else (
                hdr.index("nama") if "nama" in hdr else None)
            i_board = hdr.index("papan pencatatan") if "papan pencatatan" in hdr else None
            for r in rows[1:]:
                if len(r) <= i_code:
                    continue
                sym = market.base_symbol(prof, r[i_code])
                counts["rows"] += 1
                if i_board is not None and len(r) > i_board:
                    board = " ".join(r[i_board].strip().lower().split())
                    if board == "pemantauan khusus":
                        counts["Pemantauan Khusus"] = counts.get("Pemantauan Khusus", 0) + 1
                        continue
                name = " ".join(r[i_name].split()) if i_name is not None and len(r) > i_name else ""
                kept[sym] = name
                counts["keep"] += 1
            return sorted(kept.items()), counts
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split("|", 1)
        sym = market.base_symbol(prof, parts[0])
        if not sym:
            continue
        counts["rows"] += 1
        kept[sym] = " ".join(parts[1].split()) if len(parts) > 1 else ""
        counts["keep"] += 1
    return sorted(kept.items()), counts


# ---------------------------------------------------------------- daily setups

def rsi(closes, n=14):
    """Wilder's RSI on closes (the same math as the reel's refs/scan.py)."""
    if len(closes) < n + 1:
        return None
    g = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    lo = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + lo[i]) / n
    return 100 - 100 / (1 + ag / al) if al else 100.0


def daily_closes(series, now_utc, p=None):
    """[(date, close)] of COMPLETE daily bars: null closes dropped, today's bar dropped
    until the session closes, anything dated after the clock dropped."""
    prof = p or _IDX
    now = market.to_local(prof, now_utc)
    today = now.date()
    sess = market.sessions(prof, today)
    today_done = (not sess) or now.time() >= sess[-1][1]
    out = {}
    for ts, c in zip(series["t"], series["c"]):
        if c is None:
            continue
        d = ts_to_local(ts, prof).date()
        if d > today or (d == today and not today_done):
            continue
        out[d] = float(c)  # one bar a day: a late duplicate (the live tick) wins
    return sorted(out.items())


def find_setups(closes):
    """closes (oldest first, >= 30) -> (setup keys, numbers)."""
    c = closes
    last = c[-1]
    hi20 = max(c[-21:-1])
    ma20 = sum(c[-20:]) / 20.0
    ma20_prev = sum(c[-21:-1]) / 20.0
    run = c[-6] / c[-16] - 1
    rng5 = (max(c[-5:]) - min(c[-5:])) / last
    r = rsi(c)
    r_prev = rsi(c[:-1])
    tags = []
    if last > hi20:
        tags.append("breakout_20d")
    if run > 0.10 and rng5 < 0.05:
        tags.append("bull_flag")
    if c[-2] < ma20_prev and last > ma20:
        tags.append("reclaim_ma20")
    if r is not None and r < 30:
        tags.append("oversold")
    if r_prev is not None and r_prev < 30 and last > c[-2]:
        tags.append("oversold_bounce")
    return tags, {"rsi": r, "rsi_prev": r_prev, "high20": hi20, "ma20": ma20,
                  "run_pct": run * 100, "range5_pct": rng5 * 100}


def scan_daily(data, symbols, now_utc, min_price, min_volume, min_value=0, p=None):
    """Pure. data = {SYM: series}. Returns (hits, counts, last_date)."""
    hits, dates = [], {}
    counts = {"requested": len(symbols), "fetched": 0, "illiquid": 0, "short": 0, "scanned": 0}
    for sym in symbols:
        s = data.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = daily_closes(s, now_utc, p=p)
        meta = s.get("meta") or {}
        price = meta.get("regularMarketPrice")
        if price is None and bars:
            price = bars[-1][1]
        vol = meta.get("regularMarketVolume")
        if vol is None and s.get("v"):
            for vv in reversed(s["v"]):
                if vv is not None:
                    vol = vv
                    break
        if (price is None or price < min_price
                or (min_volume > 0 and (vol is None or vol < min_volume))
                or (min_value > 0 and (vol is None or price * vol < min_value))):
            counts["illiquid"] += 1
            continue
        if len(bars) < MIN_DAILY_BARS:
            counts["short"] += 1
            continue
        counts["scanned"] += 1
        d_last = bars[-1][0]
        dates[d_last] = dates.get(d_last, 0) + 1
        closes = [c for _, c in bars]
        tags, nums = find_setups(closes)
        if tags:
            pdec = market.price_decimals(p, sym) if (p and p.get("pairs")) else 2
            hits.append({"symbol": sym, "setups": tags, "price": round(closes[-1], pdec),
                         "close_date": d_last.isoformat(), "rsi": round(nums["rsi"], 1),
                         "volume": int(vol) if vol is not None else None})
    hits.sort(key=lambda h: (-(h["price"] * (h["volume"] or 0)), h["symbol"]))  # most dollars traded first
    last_date = max(dates, key=lambda d: (dates[d], d)) if dates else None
    counts["hits"] = len(hits)
    return hits, counts, last_date


# ---------------------------------------------------------------- opening-range breakout

def _orb_windows(prof, day, session_name=None):
    if session_name and prof.get("orb_sessions"):
        open_dt = market.orb_session_open(prof, session_name, day)
        tw = market.trading_day_window(prof, day)
        close_dt = tw[-1][1] if tw else datetime.datetime.combine(day, datetime.time(17, 0))
        return [(open_dt, close_dt)]
    return market.trading_day_window(prof, day)


def expected_slots(day, cutoff, p=None, session_name=None):
    """Expected 5-minute bar start datetimes on `day` up to `cutoff`, across all continuous sessions."""
    prof = p or _IDX
    windows = _orb_windows(prof, day, session_name=session_name)
    step = datetime.timedelta(minutes=BAR_MIN)
    out = []
    for so, sc in windows:
        end_dt = min(sc, cutoff)
        cur = so
        while cur + step <= end_dt:
            out.append(cur)
            cur += step
    return out


def session_bars(series, day, cutoff, p=None, session_name=None):
    """5-minute bars of `day` that are complete at `cutoff` (naive local time),
    on the grid, with a close. Sorted, one per slot."""
    prof = p or _IDX
    windows = _orb_windows(prof, day, session_name=session_name)
    out = {}
    hs, ls = series.get("h"), series.get("l")
    for i, ts in enumerate(series["t"]):
        c = series["c"][i]
        if c is None:
            continue
        lt = ts_to_local(ts, prof)
        if lt.second or lt.minute % BAR_MIN:
            continue  # live tick off the grid
        if not any(so <= lt < sc for so, sc in windows):
            continue  # outside session window
        if lt + datetime.timedelta(minutes=BAR_MIN) > cutoff:
            continue  # still in progress at the cutoff
        v = series.get("v")
        out[lt] = {"start": lt, "c": float(c),
                   "h": None if not hs or hs[i] is None else float(hs[i]),
                   "l": None if not ls or ls[i] is None else float(ls[i]),
                   "v": (v[i] or 0) if v else 0}
    return [out[k] for k in sorted(out)]


def usable(bars, day, cutoff, n_range, p=None, session_name=None):
    """Every expected session slot up to the cutoff is there, and at least the range."""
    want = expected_slots(day, cutoff, p=p, session_name=session_name)
    if len(want) < n_range or len(bars) != len(want):
        return False
    return all(b["start"] == w for b, w in zip(bars, want))


def orb_candidate(bars, n_range, allow_short=False):
    """Stage 1, closes only: some completed bar after the range closed at or above
    the highest close of the range (or at/below lowest close if allow_short)."""
    top = max(b["c"] for b in bars[:n_range])
    if any(b["c"] >= top for b in bars[n_range:]):
        return True
    if allow_short:
        bot = min(b["c"] for b in bars[:n_range])
        return any(b["c"] <= bot for b in bars[n_range:])
    return False


def orb_hit(bars, n_range, allow_short=False, dec=2):
    """Stage 2, real highs and lows: the first completed bar to CLOSE beyond the opening range."""
    rng = bars[:n_range]
    if any(b["h"] is None or b["l"] is None for b in rng):
        return None
    oh = max(b["h"] for b in rng)
    ol = min(b["l"] for b in rng)
    for k in range(n_range, len(bars)):
        b = bars[k]
        if b["c"] > oh:
            closes_at = b["start"] + datetime.timedelta(minutes=BAR_MIN)
            hit = {"price": round(b["c"], dec), "at": clock_label(closes_at),
                   "bar_start": b["start"].strftime("%H:%M"), "bar_index": k,
                   "or_high": round(oh, dec), "or_low": round(ol, dec),
                   "pct_over": round((b["c"] / oh - 1) * 100, 2), "_t": closes_at}
            if allow_short:
                hit["side"] = "buy"
            return hit
        if allow_short and b["c"] < ol:
            closes_at = b["start"] + datetime.timedelta(minutes=BAR_MIN)
            return {"side": "sell", "price": round(b["c"], dec), "at": clock_label(closes_at),
                    "bar_start": b["start"].strftime("%H:%M"), "bar_index": k,
                    "or_high": round(oh, dec), "or_low": round(ol, dec),
                    "pct_over": round((1 - b["c"] / ol) * 100, 2), "_t": closes_at}
    return None


def orb_window(now_utc, at, or_minutes, until, explicit_day=None, p=None, session_name=None):
    """-> (day, cutoff naive local) or raise ScanError with the plain message."""
    prof = p or _IDX
    tz = _tz_label(prof)
    now = market.to_local(prof, now_utc)
    day = explicit_day or now.date()
    if or_minutes < BAR_MIN or or_minutes % BAR_MIN or or_minutes > 120:
        raise ScanError("--or-minutes wants a multiple of 5 from 5 to 120 (15 is the classic)")
    windows = _orb_windows(prof, day, session_name=session_name)
    if not windows:
        ok, why = trading_day(day, prof)
        raise ScanError("No session on %s (%s): the market is closed. Run orb on a trading day "
                        "after the opening range, or replay a past day with --offline." % (day_label(day), why))
    open_dt, close_dt = windows[0][0], windows[-1][1]
    open_t = open_dt.time()
    range_end = open_dt + datetime.timedelta(minutes=or_minutes)
    first_close = range_end + datetime.timedelta(minutes=BAR_MIN)
    if at is not None:
        cutoff = datetime.datetime.combine(day, at)
        if explicit_day is None and cutoff > now + datetime.timedelta(seconds=59):
            raise ScanError("--at %s is later than now (%s %s)." % (at.strftime("%H:%M"), clock_label(now), tz))
        if cutoff > close_dt:
            raise ScanError("--at %s is after the %s close on %s." % (at.strftime("%H:%M"), clock_label(close_dt),
                                                                       day_label(day)))
    else:
        cutoff = now.replace(second=0, microsecond=0)
        if cutoff >= close_dt:
            raise ScanError("The market closed at %s %s on %s. Replay the session with --at 10:15."
                            % (clock_label(close_dt), tz, day_label(day)))
    if cutoff < first_close:
        raise ScanError("It is %s %s: the %d-minute opening range runs %d:%02d to %s and the first bar after it "
                        "closes at %s. Run orb again after %s."
                        % (clock_label(cutoff), tz, or_minutes, open_t.hour, open_t.minute,
                           clock_label(range_end), clock_label(first_close), clock_label(first_close)))
    if until is not None and cutoff.time() > until:
        raise ScanError("It is %s %s, after %s, your last time for new entries (no_entries_after): an "
                        "opening-range breakout found now is expired. Run orb tomorrow after %s, or replay "
                        "today with --at 10:15." % (clock_label(cutoff), tz, until.strftime("%H:%M"),
                                                      clock_label(first_close)))
    return day, cutoff


def scan_orb(stage1, symbols, day, cutoff, or_minutes, min_price=0.0, min_volume=0, confirm=None,
             max_confirm=None, p=None, session_name=None, allow_short=False, fresh_min=15):
    """stage1 = {SYM: series} with closes (spark or v8). confirm(sym) -> series with highs/lows
    (None = use the stage-1 series). With confirm and max_confirm, only the max_confirm most
    traded candidates (price x volume so far) are confirmed; the rest are counted as unconfirmed.
    Returns (hits, counts, failed {sym: why})."""
    n_range = or_minutes // BAR_MIN
    counts = {"requested": len(symbols), "fetched": 0, "unusable": 0, "illiquid": 0, "scanned": 0,
              "candidates": 0, "confirmed": 0, "unconfirmed": 0}
    hits, failed, cands = [], {}, []
    for sym in symbols:
        s = stage1.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = session_bars(s, day, cutoff, p=p, session_name=session_name)
        if not usable(bars, day, cutoff, n_range, p=p, session_name=session_name):
            counts["unusable"] += 1
            continue
        vol = sum(b["v"] for b in bars) if s.get("v") else (s.get("meta") or {}).get("regularMarketVolume") or 0
        if bars[-1]["c"] < min_price or vol < min_volume:
            counts["illiquid"] += 1
            continue
        counts["scanned"] += 1
        if orb_candidate(bars, n_range, allow_short=allow_short):
            cands.append((sym, bars, bars[-1]["c"] * vol))
    counts["candidates"] = len(cands)
    if confirm is not None and max_confirm and len(cands) > max_confirm:
        cands.sort(key=lambda x: -x[2])
        counts["unconfirmed"] = len(cands) - max_confirm
        cands = cands[:max_confirm]
    for sym, bars, _ in cands:
        full = bars
        if confirm is not None:
            try:
                s2 = confirm(sym)
            except ScanError as e:
                failed[sym] = str(e)
                continue
            full = session_bars(s2, day, cutoff, p=p, session_name=session_name)
            if not usable(full, day, cutoff, n_range, p=p, session_name=session_name):
                failed[sym] = "the v8 chart has a missing bar"
                continue
        counts["confirmed"] += 1
        dec = market.price_decimals(p, sym) if (p and p.get("pairs")) else 2
        h = orb_hit(full, n_range, allow_short=allow_short, dec=dec)
        if h:
            hits.append(dict({"symbol": sym, "setups": ["orb"]}, **h))
    hits.sort(key=lambda x: (x["_t"], x["symbol"]))
    for h in hits:
        mins = int((cutoff - h["_t"]).total_seconds() // 60)
        h["minutes_since"] = mins
        h["fresh"] = mins <= fresh_min
        del h["_t"]
    counts["hits"] = len(hits)
    return hits, counts, failed


# ---------------------------------------------------------------- rolling range breakout

def _range_defaults(p):
    return (8.0, 40.0) if market.is_fx(p) else (0.5, 3.0)


def range_session_bars(series, win, cutoff, p=None):
    """5-minute bars strictly inside continuous session `win` = (so, sc) and closed by `cutoff`."""
    prof = p or _IDX
    so, sc = win
    out = {}
    hs, ls = series.get("h"), series.get("l")
    v = series.get("v")
    for i, ts in enumerate(series["t"]):
        c = series["c"][i]
        if c is None:
            continue
        lt = ts_to_local(ts, prof)
        if lt.second or lt.minute % BAR_MIN or not (so <= lt < sc):
            continue
        if lt + datetime.timedelta(minutes=BAR_MIN) > cutoff:
            continue
        out[lt] = {"start": lt, "c": float(c),
                   "h": None if not hs or hs[i] is None else float(hs[i]),
                   "l": None if not ls or ls[i] is None else float(ls[i]),
                   "v": (v[i] or 0) if v else 0}
    return [out[k] for k in sorted(out)]


def range_window(now_utc, at, n_bars, until, explicit_day=None, p=None):
    """-> (day, cutoff naive local, win (so, sc)) or raise ScanError."""
    prof = p or _IDX
    tz = _tz_label(prof)
    now = market.to_local(prof, now_utc)
    day = explicit_day or now.date()
    if n_bars < RANGE_BARS_MIN:
        raise ScanError("--bars must be at least %d (12 = 1 hour on 5-minute bars)" % RANGE_BARS_MIN)
    if at is not None:
        cutoff = datetime.datetime.combine(day, at)
        if explicit_day is None and cutoff > now + datetime.timedelta(seconds=59):
            raise ScanError("--at %s is later than now (%s %s)." % (at.strftime("%H:%M"), clock_label(now), tz))
    else:
        cutoff = now.replace(second=0, microsecond=0)
    win = market.active_session_window(prof, cutoff)
    if not win:
        ok, why = trading_day(day, prof)
        if not ok:
            raise ScanError("No session on %s (%s): the market is closed." % (day_label(day), why))
        raise ScanError("No active session at %s %s on %s (outside trading hours or lunch break)."
                        % (clock_label(cutoff), tz, day_label(day)))
    if until is not None and cutoff.time() > until:
        raise ScanError("It is %s %s, after %s, your last time for new entries (no_entries_after)."
                        % (clock_label(cutoff), tz, until.strftime("%H:%M")))
    return day, cutoff, win


def range_candidate(bars, n_bars, allow_short=False):
    """Stage 1, closes only: some bar after at least `n_bars` closed at/above prior N-bar max close."""
    if len(bars) <= n_bars:
        return False
    for k in range(n_bars, len(bars)):
        base = bars[k - n_bars:k]
        if bars[k]["c"] >= max(b["c"] for b in base):
            return True
        if allow_short and bars[k]["c"] <= min(b["c"] for b in base):
            return True
    return False


def range_hit(bars, n_bars, min_range, max_range, p=None, symbol=None, allow_short=False, dec=2):
    """Stage 2, real highs and lows: most recent completed bar closing beyond its preceding N-bar base."""
    if len(bars) <= n_bars:
        return None
    step = datetime.timedelta(minutes=BAR_MIN)
    span = datetime.timedelta(minutes=(n_bars - 1) * BAR_MIN)
    prof = p or _IDX
    is_fx = market.is_fx(prof)
    pip = float(market.pip_size(prof, symbol)) if is_fx else None
    for k in range(len(bars) - 1, n_bars - 1, -1):
        b = bars[k]
        base = bars[k - n_bars:k]
        if base[-1]["start"] - base[0]["start"] != span or b["start"] - base[-1]["start"] != step:
            continue
        if any(x["h"] is None or x["l"] is None for x in base):
            continue
        bh = max(x["h"] for x in base)
        bl = min(x["l"] for x in base)
        height = ((bh - bl) / pip) if is_fx else (((bh - bl) / bl * 100.0) if bl > 0 else 0.0)
        if not (min_range <= height <= max_range):
            continue
        closes_at = b["start"] + step
        if b["c"] > bh:
            hit = {"side": "buy", "price": round(b["c"], dec), "at": clock_label(closes_at),
                   "bar_start": b["start"].strftime("%H:%M"), "bar_index": k,
                   "base_high": round(bh, dec), "base_low": round(bl, dec),
                   "base_bars": n_bars, "base_height": round(height, 2),
                   "pct_over": round((b["c"] / bh - 1) * 100, 2), "_t": closes_at}
            if is_fx and pip:
                hit["pips_over"] = round((b["c"] - bh) / pip, 1)
            return hit
        if allow_short and b["c"] < bl:
            hit = {"side": "sell", "price": round(b["c"], dec), "at": clock_label(closes_at),
                   "bar_start": b["start"].strftime("%H:%M"), "bar_index": k,
                   "base_high": round(bh, dec), "base_low": round(bl, dec),
                   "base_bars": n_bars, "base_height": round(height, 2),
                   "pct_over": round((1 - b["c"] / bl) * 100, 2), "_t": closes_at}
            if is_fx and pip:
                hit["pips_over"] = round((bl - b["c"]) / pip, 1)
            return hit
    return None


def scan_range(stage1, symbols, win, cutoff, n_bars, min_range, max_range, min_price=0.0, min_volume=0,
               confirm=None, max_confirm=None, p=None, allow_short=False, fresh_min=15):
    """Two-stage rolling range breakout scan inside continuous session `win`."""
    counts = {"requested": len(symbols), "fetched": 0, "unusable": 0, "illiquid": 0, "scanned": 0,
              "candidates": 0, "confirmed": 0, "unconfirmed": 0}
    hits, failed, cands = [], {}, []
    for sym in symbols:
        s = stage1.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = range_session_bars(s, win, cutoff, p=p)
        if len(bars) <= n_bars:
            counts["unusable"] += 1
            continue
        vol = sum(b["v"] for b in bars) if s.get("v") else (s.get("meta") or {}).get("regularMarketVolume") or 0
        if bars[-1]["c"] < min_price or vol < min_volume:
            counts["illiquid"] += 1
            continue
        counts["scanned"] += 1
        if range_candidate(bars, n_bars, allow_short=allow_short):
            cands.append((sym, bars, bars[-1]["c"] * vol))
    counts["candidates"] = len(cands)
    if confirm is not None and max_confirm and len(cands) > max_confirm:
        cands.sort(key=lambda x: -x[2])
        counts["unconfirmed"] = len(cands) - max_confirm
        cands = cands[:max_confirm]
    for sym, bars, _ in cands:
        full = bars
        if confirm is not None:
            try:
                s2 = confirm(sym)
            except ScanError as e:
                failed[sym] = str(e)
                continue
            full = range_session_bars(s2, win, cutoff, p=p)
            if len(full) <= n_bars:
                failed[sym] = "the v8 chart has too few bars in this session"
                continue
        counts["confirmed"] += 1
        dec = market.price_decimals(p, sym) if (p and p.get("pairs")) else 2
        h = range_hit(full, n_bars, min_range, max_range, p=p, symbol=sym, allow_short=allow_short, dec=dec)
        if h:
            hits.append(dict({"symbol": sym, "setups": ["range"]}, **h))
    hits.sort(key=lambda x: (-x["_t"].timestamp(), x["symbol"]))
    for h in hits:
        mins = int((cutoff - h["_t"]).total_seconds() // 60)
        h["minutes_since"] = mins
        h["fresh"] = mins <= fresh_min
        del h["_t"]
    counts["hits"] = len(hits)
    return hits, counts, failed


# ---------------------------------------------------------------- fetching

def progress(a, msg):
    if not getattr(a, "json", False) and not getattr(a, "quiet", False):
        print(msg, file=sys.stderr)


def fetch_spark(symbols, rng, interval, pause, a=None, p=None):
    """Batches of 20. -> ({SYM: series}, {SYM: error})."""
    data, failed = {}, {}
    batches = [symbols[i:i + SPARK_MAX] for i in range(0, len(symbols), SPARK_MAX)]
    for k, batch in enumerate(batches):
        if k and pause:
            SLEEP(pause)
        wanted = {to_yahoo(s, p): s for s in batch}
        try:
            got = parse_spark(yahoo_get(spark_path(batch, rng, interval, p)), wanted, p=p)
        except (ScanError, ValueError) as e:
            for s in batch:
                failed[s] = str(e)
            continue
        for s in batch:
            if s in got:
                data[s] = got[s]
            else:
                failed[s] = "no data from Yahoo"
        if a is not None and len(batches) > 25 and (k + 1) % 50 == 0:
            progress(a, "  spark %d of %d requests" % (k + 1, len(batches)))
    return data, failed


def read_symbols(a, offline_syms=None, p=None):
    if a.symbols:
        syms = [s for s in re.split(r"[,\s]+", a.symbols.upper()) if s]
    elif a.watchlist:
        syms = symbols_from_file(a.watchlist)
    elif offline_syms is not None and not a.universe:
        syms = sorted(offline_syms)  # offline: every chart in the file, unless a list was given
    elif p and market.pair_symbols(p) and not a.universe:
        syms = market.pair_symbols(p)
    else:
        path = a.universe or DEFAULT_UNIVERSE
        if not os.path.exists(path):
            raise ScanError("no %s yet: run `scan.py universe` first, or pass --symbols" % path)
        syms = symbols_from_file(path)
    out = []
    for s in syms:
        ns = _norm_sym(s, p) if (p and p.get("yahoo_suffix")) else s
        if p and p.get("pairs"):
            try:
                market.require_pair(p, ns)
            except ValueError as e:
                raise ScanError(str(e))
        if ns not in out:
            out.append(ns)
    if a.limit:
        out = out[:a.limit]
    if not out:
        raise ScanError("no symbols to scan")
    return out


def symbols_from_file(path):
    if not os.path.exists(path):
        raise ScanError("no file at %s" % path)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if text.lstrip().startswith(("{", "[")):
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        items = doc.get("hits", []) if isinstance(doc, dict) else doc
        return [str(x.get("symbol") if isinstance(x, dict) else x).upper() for x in items if x]
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            out.append(ln.split("|")[0].strip().upper())
    return out


def read_config(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except ValueError as e:
        raise ScanError("%s is not valid JSON: %s" % (path, e))
    return cfg if isinstance(cfg, dict) else {}


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


# ---------------------------------------------------------------- commands

def _profile_scan_defaults(p):
    defs = (p or {}).get("defaults") or {}
    min_price = defs["min_price"] if defs.get("min_price") is not None else (p or {}).get("min_price", 0.0)
    min_value = defs["min_value"] if defs.get("min_value") is not None else (p or {}).get("min_value", 0.0)
    return float(min_price), float(min_value)


def cmd_universe(a):
    t0 = time.time()
    p = market.from_config(a.config)
    disp = market.display_name(p)
    if not a.from_file:
        site = market.source_host(p)
        via = (" from %s" % site) if site else ""
        raise ScanError("%s universe requires --from <file> (e.g. --from data\\daftar-saham.csv); "
                        "automatic download%s is not used" % (disp, via))
    if not os.path.exists(a.from_file):
        raise ScanError("no universe file at %s" % a.from_file)
    with open(a.from_file, encoding="utf-8-sig", errors="replace") as fh:
        kept, counts = parse_idx_universe(fh.read(), p=p)
    if not a.no_write:
        d = os.path.dirname(a.out)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            for sym, name in kept:
                fh.write("%s|%s\n" % (sym, name) if name else "%s\n" % sym)
    dropped = {k: v for k, v in counts.items() if k not in ("keep", "rows")}
    if a.json:
        print(json.dumps({"count": len(kept), "rows": counts.get("rows", 0),
                          "dropped": dropped, "out": None if a.no_write else a.out,
                          "seconds": round(time.time() - t0, 1)}, indent=2))
    else:
        print("%s symbol list (%s): %s rows." % (disp, a.from_file, "{:,}".format(counts.get("rows", 0))))
        print("Kept %s %s stocks." % ("{:,}".format(len(kept)), disp))
        if dropped:
            print("Dropped: " + ", ".join("%s %s" % ("{:,}".format(v), k)
                                          for k, v in sorted(dropped.items(), key=lambda kv: -kv[1])) + ".")
        if not a.no_write:
            print("Wrote %s (one SYMBOL|Name a line)." % a.out)
    return 0 if kept else 1


def cmd_daily(a):
    t0 = time.time()
    cfg = read_config(a.config)
    p = market.from_config(cfg)
    prof_min_price, prof_min_value = _profile_scan_defaults(p)
    min_price = a.min_price if a.min_price is not None else prof_min_price
    min_volume = a.min_volume if a.min_volume is not None else 0
    min_value = a.min_value if a.min_value is not None else float(cfg.get("min_value_idr", prof_min_value))
    now = _parse_now_in(a.now, p)
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline, p=p)
        offline_syms = sorted(set(data) | set(failed))
    symbols = read_symbols(a, offline_syms, p=p)
    if not a.offline:
        progress(a, "Fetching daily closes for %s symbols (%d spark requests)..."
                 % ("{:,}".format(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
        data, failed = fetch_spark(symbols, "3mo", "1d", a.pause, a, p=p)
    hits, counts, last_date = scan_daily(data, symbols, now, min_price, min_volume, min_value=min_value, p=p)
    nfailed = len(symbols) - counts["fetched"]
    as_of = ("%s close" % last_date.isoformat()) if last_date else None
    delay = _delay_line(p)
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "daily",
           "as_of": as_of, "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "source": "yahoo", "filters": {"min_price": min_price, "min_volume": min_volume},
           "note": NOTE, "hits": hits}
    if min_value > 0:
        doc["filters"]["min_value"] = min_value
    if delay:
        doc["delay_notice"] = delay
    cal_note = market.calendar_note(p, market.to_local(p, now).date())
    if cal_note:
        doc["calendar_note"] = cal_note
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if hits else 1
    local = market.to_local(p, now)
    tz = _tz_label(p)
    print("Daily scan, %s %s, closes through %s (Yahoo spark, daily closes only)." % (
        local.strftime("%a %Y-%m-%d %H:%M"), tz, last_date.isoformat() if last_date else "nothing"))
    if min_value > 0:
        liq_desc = "%s+ and %s+ traded value" % (_fmt_price(min_price, p), _fmt_price(min_value, p))
    else:
        liq_desc = "%s+ and %s+ %s" % (_fmt_price(min_price, p), "{:,}".format(min_volume),
                                      "volume" if market.is_fx(p) else "shares")
    print("Fetched %s of %s charts%s. %s passed the liquidity filter (%s)%s; "
          "%s scanned." % ("{:,}".format(counts["fetched"]), "{:,}".format(len(symbols)),
                           (" (%s failed or had no data)" % "{:,}".format(nfailed)) if nfailed else "",
                           "{:,}".format(counts["fetched"] - counts["illiquid"]), liq_desc,
                           (", %d had under %d days" % (counts["short"], MIN_DAILY_BARS)) if counts["short"] else "",
                           "{:,}".format(counts["scanned"])))
    if hits:
        per = [(k, sum(1 for h in hits if k in h["setups"])) for k, _ in SETUPS]
        print("%d chart%s matched a setup: %s." % (len(hits), "" if len(hits) == 1 else "s",
                                                  ", ".join("%d %s" % (n, LABEL[k]) for k, n in per if n)))
        print("Most traded first (price x volume):")
    else:
        print("No setups.")
    for h in hits[:a.show]:
        print("  %-6s %10s  RSI %5.1f  %s" % (h["symbol"], _fmt_price(h["price"], p, symbol=h["symbol"]), h["rsi"],
                                              ", ".join(LABEL[t] for t in h["setups"])))
    if len(hits) > a.show:
        print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
    if not a.no_write:
        print("Wrote %s (mode daily, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    if delay:
        print(delay)
    if cal_note:
        print(cal_note)
    print((FX_NOTE if market.is_fx(p) else NOTE) + " Next: pick one chart, then /trader-news TICKER.")
    return 0 if hits else 1


def cmd_orb(a):
    t0 = time.time()
    raw_cfg = read_config(a.config)
    p = market.from_config(raw_cfg)
    cfg, _ = market.merge_config(raw_cfg, {"no_entries_after": "15:30"}, p=p)
    prof_min_price, _ = _profile_scan_defaults(p)
    min_price = a.min_price if a.min_price is not None else prof_min_price
    min_volume = a.min_volume if a.min_volume is not None else 0
    tz = _tz_label(p)
    now = _parse_now_in(a.now, p)
    at = parse_hhmm(a.at) if a.at else None
    until_raw = a.until if a.until is not None else cfg.get("no_entries_after")
    until = parse_hhmm(until_raw, "--until") if until_raw else None
    data = failed = None
    explicit_day = None
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline, p=p)
        offline_syms = sorted(set(data) | set(failed))
        if not a.now:
            days = [ts_to_local(s["t"][-1], p).date() for s in data.values() if s["t"]]
            if days:
                explicit_day = max(days)
                if at is None:
                    raise ScanError("offline replay: give --at HH:MM or --now \"YYYY-MM-DD HH:MM\"")
    session_name = getattr(a, "session", None)
    if p.get("orb_sessions"):
        session_name = session_name or "london"
    elif session_name:
        raise ScanError("--session is not used for %s" % market.display_name(p))
    day, cutoff = orb_window(now, at, a.or_minutes, until, explicit_day, p=p, session_name=session_name)
    symbols = read_symbols(a, offline_syms, p=p)
    confirm = None
    if not a.offline:
        today = market.to_local(p, parse_now(None)).date()
        if (today - day).days > 6:
            raise ScanError("Yahoo's free 5-minute history is short: replay %s with --offline" % day.isoformat())
        rng = "1d" if day == today else "5d"
        progress(a, "Stage 1: 5-minute closes for %s symbols (%d spark requests)..."
                 % ("{:,}".format(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
        data, failed = fetch_spark(symbols, rng, "%dm" % BAR_MIN, a.pause, a, p=p)
        done = []

        def confirm(sym):
            if a.pause:
                SLEEP(a.pause)
            done.append(sym)
            if len(done) % 50 == 0:
                progress(a, "  stage 2: %d v8 charts so far" % len(done))
            return parse_chart(yahoo_get(chart_path(sym, rng, "%dm" % BAR_MIN, p)), sym)
    fresh_min = getattr(a, "fresh", 15)
    if fresh_min < 0:
        raise ScanError("--fresh must be 0 or more minutes")
    allow_short = market.allows_short(p, cfg)
    hits, counts, failed2 = scan_orb(data, symbols, day, cutoff, a.or_minutes, min_price, min_volume, confirm,
                                     a.max_confirm, p=p, session_name=session_name, allow_short=allow_short,
                                     fresh_min=fresh_min)
    failed = dict(failed or {})
    failed.update(failed2)
    nfailed = len([s for s in symbols if s in failed])
    as_of = "%s %s %s" % (day.isoformat(), cutoff.strftime("%H:%M"), tz)
    delay = _delay_line(p)
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "orb",
           "as_of": as_of, "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "unconfirmed": counts["unconfirmed"], "source": "yahoo", "or_minutes": a.or_minutes,
           "interval": "%dm" % BAR_MIN,
           "filters": {"min_price": min_price, "min_volume": min_volume}, "note": NOTE, "hits": hits}
    if delay:
        doc["delay_notice"] = delay
    cal_note = market.calendar_note(p, market.to_local(p, now).date())
    if cal_note:
        doc["calendar_note"] = cal_note
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if hits else 1
    open_dt = _orb_windows(p, day, session_name=session_name)[0][0]
    open_t = open_dt.time()
    range_end = open_dt + datetime.timedelta(minutes=a.or_minutes)
    print("Opening-range breakout scan, %s %s %s: %d-minute range (%d:%02d to %s), 5-minute bars, Yahoo."
          % (day_label(day), clock_label(cutoff), tz, a.or_minutes, open_t.hour, open_t.minute,
             clock_label(range_end)))
    print("Fetched %s of %s charts%s; %s usable%s; %s candidates, %s confirmed with real highs and lows."
          % ("{:,}".format(counts["fetched"]), "{:,}".format(len(symbols)),
             (" (%s failed or had no data)" % "{:,}".format(nfailed)) if nfailed else "",
             "{:,}".format(counts["scanned"]),
             (" (%s under the price / volume floor)" % "{:,}".format(counts["illiquid"])) if counts["illiquid"] else "",
             "{:,}".format(counts["candidates"]), "{:,}".format(counts["confirmed"])))
    if counts["unconfirmed"]:
        print("PARTIAL: %s more candidates were not checked (only the %s most traded are; --max-confirm 0 "
              "checks all)." % ("{:,}".format(counts["unconfirmed"]), "{:,}".format(a.max_confirm)))
    if not allow_short:
        if hits:
            print("%d of %s charts closed above their opening-range high by %s:"
                  % (len(hits), ("the %s checked" % "{:,}".format(counts["confirmed"])) if counts["unconfirmed"]
                     else "{:,}".format(counts["scanned"]), clock_label(cutoff)))
            for h in hits[:a.show]:
                side_tag = ("  " + h["side"].upper()) if h.get("side") else ""
                print("  %8s  %-6s%s %10s  range %s to %s  %+.2f%% over" % (
                    h["at"], h["symbol"], side_tag, _fmt_price(h["price"], p, symbol=h["symbol"]),
                    _fmt_price(h["or_low"], p, symbol=h["symbol"]), _fmt_price(h["or_high"], p, symbol=h["symbol"]), h["pct_over"]))
            if len(hits) > a.show:
                print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
        else:
            print("No chart closed above its opening-range high by %s." % clock_label(cutoff))
    elif hits:
        n_long = sum(1 for h in hits if h.get("side") != "sell")
        n_short = sum(1 for h in hits if h.get("side") == "sell")
        side_parts = []
        if n_long:
            side_parts.append("%d long" % n_long)
        if n_short:
            side_parts.append("%d short" % n_short)
        print("%d of %s charts broke out of their opening range by %s (%s):"
              % (len(hits), ("the %s checked" % "{:,}".format(counts["confirmed"])) if counts["unconfirmed"]
                 else "{:,}".format(counts["scanned"]), clock_label(cutoff), ", ".join(side_parts)))
        for h in hits[:a.show]:
            if h.get("side") == "sell":
                print("  %8s  %-6s  SELL %10s  range %s to %s  closed below the range low, %.2f%% under" % (
                    h["at"], h["symbol"], _fmt_price(h["price"], p, symbol=h["symbol"]),
                    _fmt_price(h["or_low"], p, symbol=h["symbol"]), _fmt_price(h["or_high"], p, symbol=h["symbol"]), h["pct_over"]))
            else:
                print("  %8s  %-6s  BUY  %10s  range %s to %s  closed above the range high, %+.2f%% over" % (
                    h["at"], h["symbol"], _fmt_price(h["price"], p, symbol=h["symbol"]),
                    _fmt_price(h["or_low"], p, symbol=h["symbol"]), _fmt_price(h["or_high"], p, symbol=h["symbol"]), h["pct_over"]))
        if len(hits) > a.show:
            print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
    else:
        print("No chart broke out of its opening range by %s." % clock_label(cutoff))
    if hits:
        fresh_syms = [h["symbol"] for h in hits if h.get("fresh")]
        stale_syms = [h["symbol"] for h in hits if not h.get("fresh")]
        print("Fresh (<= %d min): %s. Stale (older, do not chase): %s."
              % (fresh_min, ", ".join(fresh_syms) or "none", ", ".join(stale_syms) or "none"))
    if not a.no_write:
        print("Wrote %s (mode orb, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    if delay:
        print(delay)
    if cal_note:
        print(cal_note)
    print((FX_NOTE if market.is_fx(p) else NOTE) + " Next: pick one chart, then /trader-news TICKER and /trader-entry TICKER.")
    return 0 if hits else 1


def cmd_range(a):
    t0 = time.time()
    raw_cfg = read_config(a.config)
    p = market.from_config(raw_cfg)
    cfg, _ = market.merge_config(raw_cfg, {"no_entries_after": "15:30"}, p=p)
    prof_min_price, _ = _profile_scan_defaults(p)
    min_price = a.min_price if a.min_price is not None else prof_min_price
    min_volume = a.min_volume if a.min_volume is not None else 0
    def_min, def_max = _range_defaults(p)
    min_range = a.min_range if a.min_range is not None else def_min
    max_range = a.max_range if a.max_range is not None else def_max
    if min_range < 0 or max_range < min_range:
        raise ScanError("--min-range and --max-range must satisfy 0 <= min-range <= max-range")
    tz = _tz_label(p)
    now = _parse_now_in(a.now, p)
    at = parse_hhmm(a.at) if a.at else None
    until_raw = a.until if a.until is not None else cfg.get("no_entries_after")
    until = parse_hhmm(until_raw, "--until") if until_raw else None
    data = failed = None
    explicit_day = None
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline, p=p)
        offline_syms = sorted(set(data) | set(failed))
        if not a.now:
            days = [ts_to_local(s["t"][-1], p).date() for s in data.values() if s["t"]]
            if days:
                explicit_day = max(days)
                if at is None:
                    raise ScanError("offline replay: give --at HH:MM or --now \"YYYY-MM-DD HH:MM\"")
    day, cutoff, win = range_window(now, at, a.bars, until, explicit_day, p=p)
    symbols = read_symbols(a, offline_syms, p=p)
    confirm = None
    if not a.offline:
        today = market.to_local(p, parse_now(None)).date()
        if (today - day).days > 6:
            raise ScanError("Yahoo's free 5-minute history is short: replay %s with --offline" % day.isoformat())
        rng = "1d" if (day == today and not market.is_fx(p)) else "5d"
        progress(a, "Stage 1: 5-minute closes for %s symbols (%d spark requests)..."
                 % ("{:,}".format(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
        data, failed = fetch_spark(symbols, rng, "%dm" % BAR_MIN, a.pause, a, p=p)
        done = []

        def confirm(sym):
            if a.pause:
                SLEEP(a.pause)
            done.append(sym)
            if len(done) % 50 == 0:
                progress(a, "  stage 2: %d v8 charts so far" % len(done))
            return parse_chart(yahoo_get(chart_path(sym, rng, "%dm" % BAR_MIN, p)), sym)
    fresh_min = getattr(a, "fresh", 15)
    if fresh_min < 0:
        raise ScanError("--fresh must be 0 or more minutes")
    allow_short = market.allows_short(p, cfg)
    hits, counts, failed2 = scan_range(data, symbols, win, cutoff, a.bars, min_range, max_range,
                                       min_price, min_volume, confirm, a.max_confirm, p=p, allow_short=allow_short,
                                       fresh_min=fresh_min)
    failed = dict(failed or {})
    failed.update(failed2)
    nfailed = len([s for s in symbols if s in failed])
    as_of = "%s %s %s" % (day.isoformat(), cutoff.strftime("%H:%M"), tz)
    delay = _delay_line(p)
    unit = "pips" if market.is_fx(p) else "%"
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "range",
           "as_of": as_of, "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "unconfirmed": counts["unconfirmed"], "source": "yahoo", "base_bars": a.bars,
           "interval": "%dm" % BAR_MIN,
           "filters": {"min_price": min_price, "min_volume": min_volume,
                       "min_range": min_range, "max_range": max_range, "range_unit": unit},
           "note": FX_NOTE if market.is_fx(p) else NOTE, "hits": hits}
    if delay:
        doc["delay_notice"] = delay
    cal_note = market.calendar_note(p, market.to_local(p, now).date())
    if cal_note:
        doc["calendar_note"] = cal_note
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if hits else 1
    print("Rolling range breakout scan, %s %s %s: %d-bar base (%g-%g %s), 5-minute bars, Yahoo."
          % (day_label(day), clock_label(cutoff), tz, a.bars, min_range, max_range, unit))
    print("Fetched %s of %s charts%s; %s usable%s; %s candidates, %s confirmed with real highs and lows."
          % ("{:,}".format(counts["fetched"]), "{:,}".format(len(symbols)),
             (" (%s failed or had no data)" % "{:,}".format(nfailed)) if nfailed else "",
             "{:,}".format(counts["scanned"]),
             (" (%s under the price / volume floor)" % "{:,}".format(counts["illiquid"])) if counts["illiquid"] else "",
             "{:,}".format(counts["candidates"]), "{:,}".format(counts["confirmed"])))
    if hits:
        fresh_hits = [h for h in hits if h.get("fresh")]
        stale_hits = [h for h in hits if not h.get("fresh")]
        print("%d of %s charts broke out of their %d-bar base by %s:"
              % (len(hits), "{:,}".format(counts["scanned"]), a.bars, clock_label(cutoff)))
        def _print_range_hits(group):
            for h in group[:a.show]:
                side_tag = "  " + h["side"].upper()
                if market.is_fx(p) and h.get("pips_over") is not None:
                    base_side = "base low" if h["side"] == "sell" else "base high"
                    dist_s = "%.1f pips beyond the %s" % (h["pips_over"], base_side)
                else:
                    dist_s = "%+.2f%%" % h["pct_over"]
                print("  %8s  %-6s%s %10s  base %s to %s (%g %s)  %s  triggered %d min ago" % (
                    h["at"], h["symbol"], side_tag, _fmt_price(h["price"], p, symbol=h["symbol"]),
                    _fmt_price(h["base_low"], p, symbol=h["symbol"]),
                    _fmt_price(h["base_high"], p, symbol=h["symbol"]), h["base_height"], unit, dist_s,
                    h["minutes_since"]))
        if fresh_hits:
            print("Fresh (<= %d min):" % fresh_min)
            _print_range_hits(fresh_hits)
        if stale_hits:
            print("Stale (older than %d min: price has moved, do not chase):" % fresh_min)
            _print_range_hits(stale_hits)
    else:
        print("No chart broke out of its %d-bar base by %s." % (a.bars, clock_label(cutoff)))
    if not a.no_write:
        print("Wrote %s (mode range, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    if delay:
        print(delay)
    if cal_note:
        print(cal_note)
    print((FX_NOTE if market.is_fx(p) else NOTE) + " Next: pick one chart, then /trader-news TICKER and /trader-entry TICKER --setup range.")
    return 0 if hits else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Chart Scanner (trader-scanner): daily setups and opening-range breakouts.")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("universe", help="build trader/universe.txt from an IDX Daftar Saham CSV or list")
    p.add_argument("--out", default=DEFAULT_UNIVERSE)
    p.add_argument("--from", dest="from_file", metavar="FILE", help="IDX Daftar Saham CSV or plain text list")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--json", action="store_true")

    def common(p):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--symbols", help="comma-separated tickers instead of the universe")
        g.add_argument("--watchlist", metavar="FILE", help="a watchlist.json (hits) or a text file of tickers")
        p.add_argument("--universe", help="symbol list, one SYMBOL|Name a line (default %s)" % DEFAULT_UNIVERSE)
        p.add_argument("--limit", type=int, help="scan only the first N symbols")
        p.add_argument("--min-price", type=float, default=None)
        p.add_argument("--min-volume", type=int, default=None)
        p.add_argument("--offline", metavar="PATH", help="fixture folder or file instead of the network")
        p.add_argument("--now", help='pretend it is this time ("2026-10-19 10:15" local, or ...Z)')
        p.add_argument("--out", default="trader/watchlist.json")
        p.add_argument("--no-write", action="store_true")
        p.add_argument("--pause", type=float, default=PAUSE, help="seconds between requests (%.1f)" % PAUSE)
        p.add_argument("--show", type=int, default=50, help="hits to print (all are written)")
        p.add_argument("--quiet", action="store_true")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("daily", help="pre-market setups from daily closes")
    common(p)
    p.add_argument("--min-value", type=float, default=None, help="minimum daily traded value (price x volume)")
    p.add_argument("--config", default="trader/config.json")
    p = sub.add_parser("orb", help="opening-range breakouts so far today")
    common(p)
    p.add_argument("--or-minutes", type=int, default=15)
    p.add_argument("--fresh", type=int, default=15, help="minutes a trigger stays fresh (default 15)")
    p.add_argument("--session", choices=["london", "newyork"], help="ORB session open (fx: london or newyork)")
    p.add_argument("--max-confirm", type=int, default=MAX_CONFIRM,
                   help="v8 charts to fetch in stage 2, most traded first (%d; 0 = all)" % MAX_CONFIRM)
    p.add_argument("--at", help="cut the clock at this WIB time, HH:MM")
    p.add_argument("--until", help="no new entries after HH:MM (default: config no_entries_after, 15:30)")
    p.add_argument("--config", default="trader/config.json")
    p = sub.add_parser("range", help="rolling N-bar range breakouts in the current session")
    common(p)
    p.add_argument("--bars", type=int, default=RANGE_BARS_DEFAULT, help="base length in 5m bars (default 12, min 6)")
    p.add_argument("--fresh", type=int, default=15, help="minutes a trigger stays fresh (default 15)")
    p.add_argument("--min-range", type=float, default=None, help="min base height (pips for fx, %% for IDX)")
    p.add_argument("--max-range", type=float, default=None, help="max base height (pips for fx, %% for IDX)")
    p.add_argument("--max-confirm", type=int, default=MAX_CONFIRM,
                   help="v8 charts to fetch in stage 2, most traded first (%d; 0 = all)" % MAX_CONFIRM)
    p.add_argument("--at", help="cut the clock at this local time, HH:MM")
    p.add_argument("--until", help="no new entries after HH:MM (default: config no_entries_after, 15:30)")
    p.add_argument("--config", default="trader/config.json")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"universe": cmd_universe, "daily": cmd_daily, "orb": cmd_orb, "range": cmd_range}[a.cmd](a)
    except ScanError as e:
        print("scan.py: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("scan.py: stopped", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
