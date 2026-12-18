"""Offline tests for trader-autotrade/bridge.py using a FakeEA helper."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout

from _load import load

market = load("trader-core", "market")
ticket = load("trader-broker", "ticket")
bridge = load("trader-autotrade", "bridge")
journal = load("trader-journal", "journal")


class FakeEA:
    """Minimal PROTOCOL.md responder on a temp bridge directory."""

    def __init__(self, bdir):
        self.bdir = bdir
        os.makedirs(os.path.join(bdir, "inbox"), exist_ok=True)
        os.makedirs(os.path.join(bdir, "outbox"), exist_ok=True)

    def write_status(self, time_utc="2026-11-26T08:20:00Z", trade_mode="demo",
                     term_ok=1, ea_ok=1, stopped=0, flat_time_utc="21:45",
                     server_offset_sec=None,
                     positions=(), quotes=(("EURUSD", "1.09740", "1.09750", 10),)):
        lines = [
            "time_utc=%s" % time_utc,
            "login=12345678",
            "server=MetaQuotes-Demo",
            "trade_mode=%s" % trade_mode,
            "balance=10000.00",
            "equity=10000.00",
            "currency=USD",
            "terminal_trade_allowed=%d" % term_ok,
            "ea_trade_allowed=%d" % ea_ok,
            "stopped=%d" % stopped,
            "flat_time_utc=%s" % flat_time_utc,
        ]
        if server_offset_sec is not None:
            lines.append("server_offset_sec=%s" % server_offset_sec)
        for p in positions:
            lines.append("position=%s" % ",".join(str(x) for x in p))
        for q in quotes:
            lines.append("quote=%s" % ",".join(str(x) for x in q))
        with open(os.path.join(self.bdir, "status.txt"), "w", encoding="ascii", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")

    def answer_next_cmd(self, status="filled", retcode=10009, ticket_id=101, deal_id=202,
                        price="1.09742", volume="0.01", sl="1.09995", tp="1.09245",
                        time_utc="2026-11-26T08:20:01Z", message="ok"):
        inbox = os.path.join(self.bdir, "inbox")
        cmds = sorted(f for f in os.listdir(inbox) if f.endswith(".txt"))
        if not cmds:
            return None
        path = os.path.join(inbox, cmds[0])
        kv = {}
        with open(path, "rb") as fh:
            raw = fh.read().decode("ascii")
        for line in raw.split("\r\n"):
            if "=" in line:
                k, v = line.strip().split("=", 1)
                kv[k] = v
        os.remove(path)
        cid = kv["id"]
        res_lines = [
            "id=%s" % cid, "status=%s" % status, "retcode=%d" % retcode,
            "ticket=%d" % ticket_id, "deal_ticket=%d" % deal_id,
            "price=%s" % price, "volume=%s" % volume, "sl=%s" % sl, "tp=%s" % tp,
            "time_utc=%s" % time_utc, "message=%s" % message,
        ]
        with open(os.path.join(self.bdir, "outbox", "%s.txt" % cid), "w", encoding="ascii", newline="\n") as fh:
            fh.write("\n".join(res_lines) + "\n")
        return kv


class _FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, dt):
        self.t += max(0.0, float(dt))


@contextmanager
def _fast_bridge_io(answer_fn=None):
    mods = (bridge, autotrade.bridge)
    orig_times = [m.time for m in mods]
    orig_writes = [m._atomic_write_text for m in mods]
    clk = _FakeClock()
    for m in mods:
        m.time = clk
        if answer_fn is not None:
            ow = m._atomic_write_text
            def _sync_write(path, text, _ow=ow):
                _ow(path, text)
                if os.path.basename(os.path.dirname(path)) == "inbox" and path.endswith(".txt"):
                    answer_fn()
            m._atomic_write_text = _sync_write
    try:
        yield
    finally:
        for m, ot, ow in zip(mods, orig_times, orig_writes):
            m.time = ot
            m._atomic_write_text = ow


def _run_bridge(cwd, argv):
    old = os.getcwd()
    out, err = io.StringIO(), io.StringIO()
    os.chdir(cwd)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            rc = bridge.main(argv)
    finally:
        os.chdir(old)
    return rc, out.getvalue(), err.getvalue()


def _seed_workspace(ws, bdir, enabled=True, sym="EURUSD", qty="0.01", approved=True,
                    passed=True, symbol_map=None, now_local="2026-11-26T03:20:00-05:00"):
    os.makedirs(os.path.join(ws, "trader", "state"), exist_ok=True)
    cfg = {
        "market": "fx", "account_currency": "USD", "budget": 10000,
        "max_loss_per_trade": 100, "max_daily_loss": 300, "max_lots": 1.0,
        "paper": True, "require_stop": True, "allow_short": True, "allow_margin": True,
        "flat_by": "16:45",
        "autotrade": {
            "enabled": enabled, "bridge_dir": bdir,
            "allowed_symbols": ["EURUSD", "GBPUSD", "USDJPY"],
            "symbol_map": symbol_map or {},
            "max_volume": 0.10, "max_positions": 1, "daily_loss_limit": 300,
        },
    }
    ticket.write_json(os.path.join(ws, "trader", "config.json"), cfg)
    order = {
        "symbol": sym, "side": "sell", "qty": qty, "type": "market",
        "time_in_force": "day", "market": "fx", "order_class": "bracket",
        "stop_loss_stop_price": "1.09995", "take_profit_limit_price": "1.09245",
    }
    ticket.write_json(os.path.join(ws, "trader", "orders.json"), {"orders": [order]})
    fp = ticket.fingerprint(order)
    today = now_local[:10]
    risk_doc = {
        "at": now_local, "date": today,
        "results": [{"fingerprint": fp, "verdict": "PASS" if passed else "BLOCK",
                     "reasons": [] if passed else ["blocked"]}],
    }
    ticket.write_json(os.path.join(ws, "trader", "state", "risk.json"), risk_doc)
    orders_state = []
    if approved:
        orders_state.append({
            "at": now_local, "date": today, "index": 1, "fingerprint": fp,
            "symbol": sym, "side": "sell", "qty": qty, "kind": "entry",
            "max_loss": 25.0, "stop": 1.09995, "status": "approved", "reply": "yes",
        })
    ticket.write_json(os.path.join(ws, "trader", "state", "broker.json"), {"orders": orders_state})
    ticket.write_json(os.path.join(ws, "trader", "portfolio.json"), {"cash": 10000.0, "positions": []})
    return fp


class AutotradeTests(unittest.TestCase):
    def test_send_after_yes_and_pass_fills_with_real_price(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()

            with _fast_bridge_io(lambda: ea.answer_next_cmd(price="1.09742", deal_id=555)):
                rc, out, err = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "2.0", "--poll", "0.02"])
            self.assertEqual(rc, 0, err)
            self.assertIn("1.09742", out)
            state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            fills = [r for r in state["orders"] if r.get("status") == "filled"]
            self.assertEqual(len(fills), 1)
            self.assertAlmostEqual(fills[0]["price"], 1.09742, places=5)
            self.assertEqual(fills[0]["mt5_deal_ticket"], "555")

    def test_refusals_before_writing_cmd(self):
        cases = [
            ("no_yes", {"approved": False}, {}),
            ("no_pass", {"passed": False}, {}),
            ("non_fx", {"sym": "BBCA"}, {}),
            ("disabled", {"enabled": False}, {}),
            ("over_max_vol", {"qty": "0.25"}, {}),
            ("stale_status", {}, {"time_utc": "2026-11-26T08:19:00Z"}),
            ("real_mode", {}, {"trade_mode": "real"}),
            ("missing_quote", {}, {"quotes": (("GBPUSD", "1.25000", "1.25010", 10),)}),
        ]
        for name, seed_kw, st_kw in cases:
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
                    _seed_workspace(ws, bdir, **seed_kw)
                    ea = FakeEA(bdir)
                    ea.write_status(**st_kw)
                    rc, _, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "0.2"])
                    self.assertNotEqual(rc, 0)
                    self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])

    def test_expired_and_rejected_record_nothing(self):
        for st in ("expired", "rejected"):
            with self.subTest(status=st):
                with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
                    _seed_workspace(ws, bdir)
                    ea = FakeEA(bdir)
                    ea.write_status()

                    with _fast_bridge_io(lambda: ea.answer_next_cmd(status=st, retcode=0, ticket_id=0, deal_id=0, price="0", message=st)):
                        rc, _, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "2.0", "--poll", "0.02"])
                    self.assertNotEqual(rc, 0)
                    state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
                    self.assertEqual([r["status"] for r in state["orders"]], ["approved"])

    def test_ghost_order_timeout_and_one_send_per_approval(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()
            with _fast_bridge_io():
                rc, out, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "0.05", "--poll", "0.02"])
            self.assertNotEqual(rc, 0)
            self.assertIn("sync", out)
            # One send per approval: second send must be refused before writing .txt
            rc2, _, err2 = _run_bridge(ws, ["--now", "2026-11-26T08:20:03Z", "send", "--index", "1", "--timeout", "0.05"])
            self.assertNotEqual(rc2, 0)
            self.assertIn("one send per approval", err2)
            # Late EA response arrives -> sync picks it up once
            kv = ea.answer_next_cmd(price="1.09744", deal_id=777)
            self.assertIsNotNone(kv)
            rc3, out3, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:10Z", "sync"])
            self.assertEqual(rc3, 0)
            self.assertIn("1 new fill", out3)
            rc4, out4, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:12Z", "sync"])
            self.assertEqual(rc4, 0)
            self.assertIn("0 new fill", out4)

    def test_broker_symbol_map_and_suffix(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir, symbol_map={"EURUSD": "EURUSDm"})
            ea = FakeEA(bdir)
            ea.write_status(
                positions=((99, "EURUSDm", "sell", "0.01", "1.09740", "1.09995", "1.09245", "1.25"),),
                quotes=(("EURUSDm", "1.09740", "1.09750", 10),),
            )
            rc_q, out_q, err_q = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "quote", "EURUSD"])
            self.assertEqual(rc_q, 0, err_q)
            self.assertIn("EURUSDm", out_q)
            rc_p, out_p, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "positions"])
            self.assertEqual(rc_p, 0)
            self.assertIn("EURUSD", out_p)

            sent_cmds = []

            def _resp_map():
                kv = ea.answer_next_cmd(price="1.09741", deal_id=888)
                if kv:
                    sent_cmds.append(kv)

            with _fast_bridge_io(_resp_map):
                rc_s, _, err_s = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "2.0", "--poll", "0.02"])
            self.assertEqual(rc_s, 0, err_s)
            self.assertEqual(sent_cmds[0]["symbol"], "EURUSDm")

    def test_flat_time_dst_winter_and_summer(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            # Winter (2026-11-26, EST -> 16:45 ET = 21:45 UTC): 21:55 UTC > +5m -> refuse
            _seed_workspace(ws, bdir, now_local="2026-11-26T03:20:00-05:00")
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:20:00Z", flat_time_utc="21:55")
            rc_st, out_st, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "status"])
            self.assertEqual(rc_st, 0)
            self.assertIn("WARNING", out_st)
            rc_sd, _, err_sd = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "0.1"])
            self.assertNotEqual(rc_sd, 0)
            self.assertIn("FlatTimeUTC", err_sd)

            # Summer (2026-07-15, EDT -> 16:45 ET = 20:45 UTC): 21:45 UTC is 60m late -> warn & refuse
            _seed_workspace(ws, bdir, now_local="2026-07-15T04:20:00-04:00")
            ea.write_status(time_utc="2026-07-15T08:20:00Z", flat_time_utc="21:45")
            rc_st2, out_st2, _ = _run_bridge(ws, ["--now", "2026-07-15T08:20:02Z", "status"])
            self.assertEqual(rc_st2, 0)
            self.assertIn("20:45 UTC", out_st2)
            self.assertIn("03:45 WIB", out_st2)
            rc_sd2, _, _ = _run_bridge(ws, ["--now", "2026-07-15T08:20:02Z", "send", "--index", "1", "--timeout", "0.1"])
            self.assertNotEqual(rc_sd2, 0)

    def test_sync_idempotent_and_stop_resume_and_atomic_cmd(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()
            with open(os.path.join(bdir, "deals.txt"), "w", encoding="ascii", newline="\n") as fh:
                fh.write("901,10,2026-11-26T08:20:01Z,EURUSD,sell,0.01,1.09745,0.00,-0.07,0.00\n")
                fh.write("902,10,2026-11-26T09:20:01Z,EURUSD,buy,0.01,1.09245,5.00,-0.07,0.00\n")
            rc1, out1, _ = _run_bridge(ws, ["--now", "2026-11-26T09:25:00Z", "sync"])
            self.assertEqual(rc1, 0)
            self.assertIn("2 new fill", out1)
            rc2, out2, _ = _run_bridge(ws, ["--now", "2026-11-26T09:25:05Z", "sync"])
            self.assertEqual(rc2, 0)
            self.assertIn("0 new fill", out2)

            state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            cfg = ticket.read_json(os.path.join(ws, "trader", "config.json"), "config")
            trades = journal.reconstruct_broker(state, cfg=cfg)
            self.assertEqual(len(trades), 1)

            rc_stop, _, _ = _run_bridge(ws, ["stop"])
            self.assertEqual(rc_stop, 0)
            self.assertTrue(os.path.isfile(os.path.join(bdir, "STOP")))
            rc_res, _, _ = _run_bridge(ws, ["resume"])
            self.assertEqual(rc_res, 0)
            self.assertFalse(os.path.isfile(os.path.join(bdir, "STOP")))

            replaced = []
            orig_replace = os.replace

            def spy_replace(src, dst):
                replaced.append((src, dst))
                return orig_replace(src, dst)

            os.replace = spy_replace
            try:
                _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "close", "--all", "--timeout", "0.02", "--poll", "0.01"])
            finally:
                os.replace = orig_replace
            self.assertTrue(any(s.endswith(".tmp") and d.endswith(".txt") for s, d in replaced))

    def test_status_shows_server_offset_sec(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status(server_offset_sec=7200)
            rc, out, err = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "status"])
            self.assertEqual(rc, 0, err)
            self.assertIn("server_offset_sec=7200", out)

    def test_placed_status_no_resend_and_sync_resolves_once(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            fp = _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()

            with _fast_bridge_io(lambda: ea.answer_next_cmd(status="placed", retcode=10008, ticket_id=321, deal_id=0,
                                                              price="0", volume="0.01", message="Request placed")):
                rc, out, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "2.0", "--poll", "0.02"])
            self.assertNotEqual(rc, 0)
            self.assertIn("sync", out)

            state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            placed = [r for r in state["orders"] if r.get("status") == "placed"]
            self.assertEqual(len(placed), 1)
            self.assertEqual(placed[0]["mt5_ticket"], "321")
            cid = placed[0]["command_id"]

            rc2, _, err2 = _run_bridge(ws, ["--now", "2026-11-26T08:20:03Z", "send", "--index", "1", "--timeout", "0.05"])
            self.assertNotEqual(rc2, 0)
            self.assertIn("one send per approval", err2)
            self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])

            with open(os.path.join(bdir, "deals.txt"), "w", encoding="ascii", newline="\r\n") as fh:
                fh.write("654,321,2026-11-26T08:20:02Z,EURUSD,sell,0.01,1.09743,0.00,-0.07,0.00\n")

            rc3, out3, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:10Z", "sync"])
            self.assertEqual(rc3, 0)
            self.assertIn("1 new fill", out3)

            state2 = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            fills = [r for r in state2["orders"] if r.get("status") == "filled"]
            self.assertEqual(len(fills), 1)
            self.assertEqual(fills[0]["mt5_deal_ticket"], "654")
            self.assertEqual(fills[0]["mt5_ticket"], "321")
            self.assertEqual(fills[0]["fingerprint"], fp)
            self.assertEqual(fills[0]["command_id"], cid)

            rc4, out4, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:12Z", "sync"])
            self.assertEqual(rc4, 0)
            self.assertIn("0 new fill", out4)

    def test_deals_txt_utc_time_journals_on_right_date(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()
            with open(os.path.join(bdir, "deals.txt"), "w", encoding="ascii", newline="\r\n") as fh:
                fh.write("911,20,2026-11-27T03:30:00Z,EURUSD,sell,0.01,1.09745,0.00,-0.07,0.00\n")
                fh.write("912,20,2026-11-27T04:00:00Z,EURUSD,buy,0.01,1.09245,5.00,-0.07,0.00\n")
            rc, out, _ = _run_bridge(ws, ["--now", "2026-11-27T04:05:00Z", "sync"])
            self.assertEqual(rc, 0)
            self.assertIn("2 new fill", out)

            state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            fills = [r for r in state["orders"] if r.get("status") == "filled"]
            self.assertEqual(fills[0]["date"], "2026-11-26")
            self.assertEqual(fills[0]["at"], "2026-11-26T22:30:00-05:00")
            cfg = ticket.read_json(os.path.join(ws, "trader", "config.json"), "config")
            trades = journal.reconstruct_broker(state, cfg=cfg)
            self.assertEqual(len(trades), 1)

    def test_cmd_and_stop_written_with_crlf_only(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()

            rc_stop, _, err_stop = _run_bridge(ws, ["stop"])
            self.assertEqual(rc_stop, 0, err_stop)
            with open(os.path.join(bdir, "STOP"), "rb") as fh:
                stop_raw = fh.read()
            self.assertIn(b"\r\n", stop_raw)
            self.assertNotIn(b"\n", stop_raw.replace(b"\r\n", b""))

            _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "close", "--all", "--timeout", "0.02", "--poll", "0.01"])
            cmds = [f for f in os.listdir(os.path.join(bdir, "inbox")) if f.endswith(".txt")]
            self.assertEqual(len(cmds), 1)
            with open(os.path.join(bdir, "inbox", cmds[0]), "rb") as fh:
                cmd_raw = fh.read()
            self.assertIn(b"\r\n", cmd_raw)
            self.assertNotIn(b"\n", cmd_raw.replace(b"\r\n", b""))

    def test_resolve_not_sent_allowed_and_refused(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir, symbol_map={"EURUSD": "EURUSDm"})
            ea = FakeEA(bdir)
            ea.write_status(quotes=(("EURUSDm", "1.09740", "1.09750", 10),))

            # Timeout -> unknown at 08:20:02Z
            rc, _, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "0.05", "--poll", "0.02"])
            self.assertNotEqual(rc, 0)

            # Older deal before created_utc does not block resolve
            with open(os.path.join(bdir, "deals.txt"), "w", encoding="ascii", newline="\r\n") as fh:
                fh.write("100,10,2026-11-26T08:19:59Z,EURUSDm,sell,0.01,1.09740,0.00,-0.07,0.00\n")

            # Refused when status.txt shows an open position for EURUSD (mapped via EURUSDm)
            ea.write_status(
                positions=((99, "EURUSDm", "sell", "0.01", "1.09740", "1.09995", "1.09245", "0.00"),),
                quotes=(("EURUSDm", "1.09740", "1.09750", 10),),
            )
            rc_pos, _, err_pos = _run_bridge(ws, ["--now", "2026-11-26T08:20:05Z", "resolve", "--index", "1", "--not-sent"])
            self.assertNotEqual(rc_pos, 0)
            self.assertIn("open EURUSD position", err_pos)

            # Refused when deals.txt has a deal at or after created_utc
            ea.write_status(quotes=(("EURUSDm", "1.09740", "1.09750", 10),))
            with open(os.path.join(bdir, "deals.txt"), "a", encoding="ascii", newline="\r\n") as fh:
                fh.write("101,11,2026-11-26T08:20:02Z,EURUSDm,sell,0.01,1.09742,0.00,-0.07,0.00\n")
            rc_deal, _, err_deal = _run_bridge(ws, ["--now", "2026-11-26T08:20:05Z", "resolve", "--index", "1", "--not-sent"])
            self.assertNotEqual(rc_deal, 0)
            self.assertIn("deal #101", err_deal)

            # Allowed when no open position and no deal at/after created_utc
            with open(os.path.join(bdir, "deals.txt"), "w", encoding="ascii", newline="\r\n") as fh:
                fh.write("100,10,2026-11-26T08:19:59Z,EURUSDm,sell,0.01,1.09740,0.00,-0.07,0.00\n")
            rc_ok, out_ok, err_ok = _run_bridge(ws, ["--now", "2026-11-26T08:20:05Z", "resolve", "--index", "1", "--not-sent"])
            self.assertEqual(rc_ok, 0, err_ok)
            self.assertIn("not_sent", out_ok)

            state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            self.assertEqual(state["orders"][-1]["status"], "not_sent")
            self.assertTrue(state["orders"][-1]["reason"])

            # Second resolve refused because latest is already not_sent
            rc_again, _, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:06Z", "resolve", "--index", "1", "--not-sent"])
            self.assertNotEqual(rc_again, 0)

    def test_only_allowed_extensions_and_old_cmd_warning(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()

            # Leftover pre-0.2.x .cmd file triggers warning in status
            with open(os.path.join(bdir, "inbox", "old-order.cmd"), "w", encoding="ascii") as fh:
                fh.write("id=old-order\r\n")
            rc_st, out_st, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "status"])
            self.assertEqual(rc_st, 0)
            self.assertIn("old .cmd files from before 0.2.x: the EA cannot read them; delete them by hand", out_st)
            self.assertIn("old-order.cmd", out_st)

            created_paths = []
            orig_replace = os.replace

            def spy_replace(src, dst):
                created_paths.extend([src, dst])
                return orig_replace(src, dst)

            os.replace = spy_replace
            try:
                # 1. send -> timeout (unknown) -> sync -> stop -> resume -> resolve --not-sent
                _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "0.04", "--poll", "0.01"])
                _run_bridge(ws, ["--now", "2026-11-26T08:20:03Z", "sync"])
                _run_bridge(ws, ["stop"])
                _run_bridge(ws, ["resume"])
                rc_res, _, err_res = _run_bridge(ws, ["--now", "2026-11-26T08:20:05Z", "resolve", "--index", "1", "--not-sent"])
                self.assertEqual(rc_res, 0, err_res)
            finally:
                os.replace = orig_replace

            bdir_abs = os.path.abspath(bdir)
            bdir_paths = [p for p in created_paths if os.path.abspath(p).startswith(bdir_abs)]
            self.assertTrue(bdir_paths)
            for p in bdir_paths:
                name = os.path.basename(p)
                self.assertTrue(name.endswith(".txt") or name.endswith(".tmp") or name == "STOP",
                                "unexpected bridge file: %s" % p)

    def test_zero_fill_price_uses_deals_txt_or_records_pending(self):
        # Case 1: .res has price=0, matching deals.txt row exists -> records deals price and exits 0
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()
            with open(os.path.join(bdir, "deals.txt"), "w", encoding="ascii", newline="\r\n") as fh:
                fh.write("556,101,2026-11-26T08:20:01Z,EURUSD,sell,0.01,1.09743,0.00,-0.07,0.00\n")

            with _fast_bridge_io(lambda: ea.answer_next_cmd(price="0", deal_id=556, message="price pending")):
                rc, out, err = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "2.0", "--poll", "0.02"])
            self.assertEqual(rc, 0, err)
            self.assertIn("1.09743", out)
            state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            fills = [r for r in state["orders"] if r.get("status") == "filled"]
            self.assertEqual(len(fills), 1)
            self.assertAlmostEqual(fills[0]["price"], 1.09743, places=5)
            self.assertEqual(fills[0]["mt5_deal_ticket"], "556")

        # Case 2: .res has price=0, no deals.txt row -> filled_price_pending, second send refused, sync completes once
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            fp = _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()

            with _fast_bridge_io(lambda: ea.answer_next_cmd(price="0", ticket_id=401, deal_id=557, message="price pending")):
                rc, out, err = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "0.1", "--poll", "0.02"])
            self.assertEqual(rc, 1, err)
            self.assertIn("sync", out)

            state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            pend = [r for r in state["orders"] if r.get("status") == "filled_price_pending"]
            self.assertEqual(len(pend), 1)
            self.assertEqual(pend[0]["mt5_deal_ticket"], "557")
            cid = pend[0]["command_id"]

            rc2, _, err2 = _run_bridge(ws, ["--now", "2026-11-26T08:20:03Z", "send", "--index", "1", "--timeout", "0.05"])
            self.assertNotEqual(rc2, 0)
            self.assertIn("one send per approval", err2)
            self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])

            with open(os.path.join(bdir, "deals.txt"), "w", encoding="ascii", newline="\r\n") as fh:
                fh.write("557,401,2026-11-26T08:20:02Z,EURUSD,sell,0.01,1.09744,0.00,-0.07,0.00\n")
            rc3, out3, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:10Z", "sync"])
            self.assertEqual(rc3, 0)
            self.assertIn("1 new fill", out3)

            state2 = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            fills = [r for r in state2["orders"] if r.get("status") == "filled"]
            self.assertEqual(len(fills), 1)
            self.assertAlmostEqual(fills[0]["price"], 1.09744, places=5)
            self.assertEqual(fills[0]["fingerprint"], fp)
            self.assertEqual(fills[0]["command_id"], cid)

            rc4, out4, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:12Z", "sync"])
            self.assertEqual(rc4, 0)
            self.assertIn("0 new fill", out4)

    def test_post_write_exception_leaves_unknown_record(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status()

            orig = bridge._record_fill_both

            def boom(*args, **kwargs):
                raise RuntimeError("disk hiccup")

            bridge._record_fill_both = boom
            try:
                with _fast_bridge_io(lambda: ea.answer_next_cmd(price="1.09742", deal_id=558)):
                    with self.assertRaises(RuntimeError):
                        _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "2.0", "--poll", "0.02"])
            finally:
                bridge._record_fill_both = orig

            state = ticket.load_state(os.path.join(ws, "trader", "state", "broker.json"))
            unk = [r for r in state["orders"] if r.get("status") == "unknown"]
            self.assertEqual(len(unk), 1)
            self.assertTrue(unk[0].get("command_id"))

    def test_entry_drift_live_risk_and_approval_age_guards(self):
        def seed_buy(ws, bdir, max_loss=1.06, max_drift=None):
            _seed_workspace(ws, bdir, qty="0.01")
            if max_drift is not None:
                cfg_p = os.path.join(ws, "trader", "config.json")
                cfg = ticket.read_json(cfg_p, "config")
                cfg["autotrade"]["max_entry_drift_pips"] = max_drift
                ticket.write_json(cfg_p, cfg)
            order = {
                "symbol": "EURUSD", "side": "buy", "qty": "0.01", "type": "market",
                "time_in_force": "day", "market": "fx", "order_class": "bracket",
                "stop_loss_stop_price": "1.06716", "take_profit_limit_price": "1.07016",
                "plan": {"entry": 1.06816, "stop": 1.06716, "target": 1.07016},
            }
            ticket.write_json(os.path.join(ws, "trader", "orders.json"), {"orders": [order]})
            fp = ticket.fingerprint(order)
            now_local = "2026-11-26T03:20:00-05:00"
            today = "2026-11-26"
            ticket.write_json(os.path.join(ws, "trader", "state", "risk.json"), {
                "at": now_local, "date": today,
                "results": [{"fingerprint": fp, "verdict": "PASS", "reasons": []}],
            })
            ticket.write_json(os.path.join(ws, "trader", "state", "broker.json"), {"orders": [{
                "at": now_local, "date": today, "index": 1, "fingerprint": fp,
                "symbol": "EURUSD", "side": "buy", "qty": "0.01", "kind": "entry",
                "max_loss": max_loss, "stop": 1.06716, "status": "approved", "reply": "yes",
            }]})

        # 1. Ask 2.9 pips above buy entry -> refused before writing command
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            seed_buy(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status(quotes=(("EURUSD", "1.06835", "1.06845", 10),))
            rc, _, err = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "0.2"])
            self.assertNotEqual(rc, 0)
            self.assertIn("2.9", err)
            self.assertIn("2.0", err)
            self.assertIn("make a new ticket", err)
            self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])

        # 2. Ask 1.0 pip above buy entry -> passes
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            seed_buy(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status(quotes=(("EURUSD", "1.06816", "1.06826", 10),))

            with _fast_bridge_io(lambda: ea.answer_next_cmd(price="1.06826", deal_id=601)):
                rc, _, err = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "2.0", "--poll", "0.02"])
            self.assertEqual(rc, 0, err)

        # 3. Ask below buy entry (favourable) -> passes
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            seed_buy(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status(quotes=(("EURUSD", "1.06790", "1.06800", 10),))

            with _fast_bridge_io(lambda: ea.answer_next_cmd(price="1.06800", deal_id=602)):
                rc, _, err = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "2.0", "--poll", "0.02"])
            self.assertEqual(rc, 0, err)

        # 4. Drift within max_entry_drift_pips (5.0), but live risk > 110% of approved max_loss -> refused
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            seed_buy(ws, bdir, max_loss=1.00, max_drift=5.0)
            ea = FakeEA(bdir)
            ea.write_status(quotes=(("EURUSD", "1.06821", "1.06831", 10),))
            rc, _, err = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "send", "--index", "1", "--timeout", "0.2"])
            self.assertNotEqual(rc, 0)
            self.assertIn("$1.15", err)
            self.assertIn("$1.00", err)
            self.assertIn("make a new ticket", err)
            self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])

        # 5. Approval older than 120 s -> refused
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            seed_buy(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:22:01Z", quotes=(("EURUSD", "1.06806", "1.06816", 10),))
            rc, _, err = _run_bridge(ws, ["--now", "2026-11-26T08:22:01Z", "send", "--index", "1", "--timeout", "0.2"])
            self.assertNotEqual(rc, 0)
            self.assertIn("121s", err)
            self.assertIn("make a new ticket", err)
            self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])


    def test_read_status_retries_permission_error_and_raises_busy(self):
        import builtins
        from unittest import mock

        with tempfile.TemporaryDirectory() as bdir:
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:20:00Z")
            now_utc = datetime.datetime(2026, 11, 26, 8, 20, 2)
            status_path = os.path.join(bdir, "status.txt")
            real_open = builtins.open

            # 1. Fails twice with PermissionError, then succeeds
            calls = [0]
            sleeps = []

            def flaky_open(file, *args, **kwargs):
                if os.path.abspath(str(file)) == os.path.abspath(status_path) and calls[0] < 2:
                    calls[0] += 1
                    raise PermissionError(13, "Permission denied", status_path)
                return real_open(file, *args, **kwargs)

            with mock.patch("builtins.open", side_effect=flaky_open):
                scalars, _, quotes, _ = bridge.read_status(bdir, now_utc, sleep_fn=sleeps.append)
            self.assertEqual(scalars["trade_mode"], "demo")
            self.assertIn("EURUSD", quotes)
            self.assertEqual(len(sleeps), 2)

            # 2. Always PermissionError -> BridgeError with "busy" (no raw OSError)
            sleeps_busy = []

            def always_locked(file, *args, **kwargs):
                if os.path.abspath(str(file)) == os.path.abspath(status_path):
                    raise PermissionError(13, "Permission denied", status_path)
                return real_open(file, *args, **kwargs)

            with mock.patch("builtins.open", side_effect=always_locked):
                with self.assertRaises(bridge.BridgeError) as ctx:
                    bridge.read_status(bdir, now_utc, sleep_fn=sleeps_busy.append)
            self.assertIn("busy", str(ctx.exception))
            self.assertEqual(len(sleeps_busy), bridge.IO_RETRIES)

        # 3. Missing status.txt after retries keeps the "is TraderSkillBridge.mq5 running?" message
        with tempfile.TemporaryDirectory() as empty_bdir:
            with self.assertRaises(bridge.BridgeError) as ctx_miss:
                bridge.read_status(empty_bdir, now_utc, sleep_fn=lambda _: None)
            self.assertIn("is TraderSkillBridge.mq5 running in MT5?", str(ctx_miss.exception))


import argparse
import datetime
from _load import ROOT
autotrade = load("trader-autotrade", "autotrade")


class AutotradeRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._fx_profile = market.load("fx")
        cls._fx_dir = os.path.join(ROOT, "tests", "fixtures", "fx")
        cfg_path = os.path.join(ROOT, "skills", "trader-budget", "config.fx.example.json")
        with open(cfg_path, encoding="utf-8") as fh:
            cls._base_cfg = json.load(fh)
        cls._orig_send_timeout = autotrade.SEND_TIMEOUT
        cls._orig_send_poll = autotrade.SEND_POLL
        autotrade.SEND_TIMEOUT = 0.1
        autotrade.SEND_POLL = 0.01

    @classmethod
    def tearDownClass(cls):
        autotrade.SEND_TIMEOUT = cls._orig_send_timeout
        autotrade.SEND_POLL = cls._orig_send_poll

    def _seed_at_ws(self, ws, bdir, mode="dry_run", extra_at=None, extra_cfg=None):
        cfg = json.loads(json.dumps(self._base_cfg))
        cfg["account_currency"] = "USD"
        cfg["budget"] = 1000.0
        cfg["max_loss_per_trade"] = 20.0
        cfg["max_daily_loss"] = 50.0
        cfg["autotrade"]["enabled"] = True
        cfg["autotrade"]["mode"] = mode
        cfg["autotrade"]["bridge_dir"] = bdir
        if extra_at:
            cfg["autotrade"].update(extra_at)
        if extra_cfg:
            cfg.update(extra_cfg)
        os.makedirs(os.path.join(ws, "trader", "state"), exist_ok=True)
        cpath = os.path.join(ws, "trader", "config.json")
        with open(cpath, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
        return cpath, cfg

    def test_cli_cannot_override_dry_run_mode(self):
        with self.assertRaises(SystemExit) as ctx:
            autotrade.main(["run", "--mode", "demo"])
        self.assertNotEqual(ctx.exception.code, 0)

    def test_lock_refuses_second_runner_while_pid_alive(self):
        with tempfile.TemporaryDirectory() as ws:
            lock_path = os.path.join(ws, "autotrade.lock")
            now = datetime.datetime(2026, 11, 26, 8, 20, 15)
            autotrade.acquire_lock(lock_path, now)
            try:
                with self.assertRaises(autotrade.AutotradeError) as ctx:
                    autotrade.acquire_lock(lock_path, now)
                self.assertIn("already active", str(ctx.exception))
            finally:
                autotrade.release_lock(lock_path)
            self.assertFalse(os.path.exists(lock_path))

    def test_late_data_skips_without_evaluating_older_bar(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, cfg = self._seed_at_ws(ws, bdir)
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:25:15Z")
            p = market.load("fx")
            at = autotrade.load_and_validate_config(cpath)[2]
            now_utc = datetime.datetime(2026, 11, 26, 8, 25, 15)
            # Ask for a future bar_start that is not in the fixture
            missing_bar_start = int(datetime.datetime(2026, 11, 26, 8, 20, 0, tzinfo=datetime.timezone.utc).timestamp()) + 86400 * 30
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            evs = autotrade.run_cycle(
                cfg, p, at, bdir, now_utc, missing_bar_start,
                config_path=cpath,
                state_path=os.path.join(ws, "trader", "state", "broker.json"),
                portfolio_path=os.path.join(ws, "trader", "portfolio.json"),
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=log_path,
                at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
                offline_dir=os.path.join(ROOT, "tests", "fixtures", "fx"),
            )
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["decision"], "skip")
            self.assertIn("data late", evs[0]["reason"])

    def test_stale_trigger_skipped(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, cfg = self._seed_at_ws(ws, bdir, extra_at={"fresh_minutes": 5})
            ea = FakeEA(bdir)
            # Trigger on 2026-11-26 is at 08:20 UTC; at 08:30:15 UTC it is 10 min old > 5
            ea.write_status(time_utc="2026-11-26T08:30:15Z")
            p = market.load("fx")
            at = autotrade.load_and_validate_config(cpath)[2]
            now_utc = datetime.datetime(2026, 11, 26, 8, 30, 15)
            bar_start = int(datetime.datetime(2026, 11, 26, 8, 25, 0, tzinfo=datetime.timezone.utc).timestamp())
            evs = autotrade.run_cycle(
                cfg, p, at, bdir, now_utc, bar_start,
                config_path=cpath,
                state_path=os.path.join(ws, "trader", "state", "broker.json"),
                portfolio_path=os.path.join(ws, "trader", "portfolio.json"),
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=os.path.join(ws, "trader", "state", "autotrade.jsonl"),
                at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
                offline_dir=os.path.join(ROOT, "tests", "fixtures", "fx"),
            )
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["decision"], "skip")
            self.assertIn("stale trigger", evs[0]["reason"])

    def test_edge_gate_refuses_high_min_psr(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, cfg = self._seed_at_ws(ws, bdir, extra_at={"edge_gate": {"min_history_trades": 20, "min_psr": 0.999, "min_avg_r": 0.0}})
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:20:15Z")
            p = market.load("fx")
            at = autotrade.load_and_validate_config(cpath)[2]
            now_utc = datetime.datetime(2026, 11, 26, 8, 20, 15)
            bar_start = int(datetime.datetime(2026, 11, 26, 8, 15, 0, tzinfo=datetime.timezone.utc).timestamp())
            evs = autotrade.run_cycle(
                cfg, p, at, bdir, now_utc, bar_start,
                config_path=cpath,
                state_path=os.path.join(ws, "trader", "state", "broker.json"),
                portfolio_path=os.path.join(ws, "trader", "portfolio.json"),
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=os.path.join(ws, "trader", "state", "autotrade.jsonl"),
                at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
                offline_dir=os.path.join(ROOT, "tests", "fixtures", "fx"),
            )
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["decision"], "refused")
            self.assertIn("edge gate", evs[0]["reason"])
            self.assertIn("0.999"[:4], evs[0]["reason"])

    def test_global_gates_block_send(self):
        p = market.load("fx")
        now_utc = datetime.datetime(2026, 11, 26, 8, 20, 15)
        today_str = market.to_local(p, now_utc).date().isoformat()
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, cfg = self._seed_at_ws(ws, bdir, mode="demo")
            at = autotrade.load_and_validate_config(cpath)[2]
            ea = FakeEA(bdir)
            bo_path = os.path.join(ws, "trader", "state", "blackout.json")

            # 1. Stale heartbeat
            ea.write_status(time_utc="2026-11-26T08:19:00Z")
            ok, why, _ = autotrade.check_global_gates(cfg, p, at, bdir, {"orders": []}, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("stale", why)

            # Fresh heartbeat from here
            ea.write_status(time_utc="2026-11-26T08:20:10Z")

            # 2. STOP file
            with open(os.path.join(bdir, "STOP"), "w") as fh:
                fh.write("STOP\n")
            ok, why, _ = autotrade.check_global_gates(cfg, p, at, bdir, {"orders": []}, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("STOP", why)
            os.remove(os.path.join(bdir, "STOP"))

            # 3. Blackout window
            with open(bo_path, "w") as fh:
                json.dump([{"start_utc": "2026-11-26T08:00:00Z", "end_utc": "2026-11-26T09:00:00Z", "reason": "FOMC"}], fh)
            ok, why, _ = autotrade.check_global_gates(cfg, p, at, bdir, {"orders": []}, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("FOMC", why)
            os.remove(bo_path)

            # 4. Open position
            ea.write_status(time_utc="2026-11-26T08:20:10Z", positions=((101, "EURUSD", "sell", 0.01, 1.055, 1.058, 1.049, 0.0),))
            ok, why, _ = autotrade.check_global_gates(cfg, p, at, bdir, {"orders": []}, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("open position", why)
            ea.write_status(time_utc="2026-11-26T08:20:10Z")

            # 5. Unresolved unknown order
            ok, why, _ = autotrade.check_global_gates(cfg, p, at, bdir, {"orders": [{"symbol": "EURUSD", "status": "unknown"}]}, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("unresolved", why)

            # 6. max_trades_per_day
            state_max = {"orders": [
                {"date": today_str, "symbol": "EURUSD", "side": "buy", "status": "filled", "qty": "0.01", "price": "1.05", "at": "2026-11-26T05:00:00Z"},
                {"date": today_str, "symbol": "GBPUSD", "side": "buy", "status": "filled", "qty": "0.01", "price": "1.25", "at": "2026-11-26T05:10:00Z"},
            ]}
            ok, why, _ = autotrade.check_global_gates(cfg, p, at, bdir, state_max, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("max_trades_per_day", why)

            # 7. Cooldown after loss (1 loss 10 min ago, cooldown=60)
            at_cool = dict(at, max_trades_per_day=5)
            state_loss = {"orders": [
                {"date": today_str, "symbol": "EURUSD", "side": "buy", "status": "filled", "qty": "0.01", "price": "1.0500", "at": "2026-11-26T08:00:00Z"},
                {"date": today_str, "symbol": "EURUSD", "side": "sell", "status": "filled", "qty": "0.01", "price": "1.0490", "at": "2026-11-26T08:10:00Z"},
            ]}
            ok, why, _ = autotrade.check_global_gates(cfg, p, at_cool, bdir, state_loss, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("cooldown", why)

            # 8. Consecutive losses (3 losses, cooldown=0)
            at_consec = dict(at, max_trades_per_day=10, cooldown_minutes_after_loss=0, max_consecutive_losses=3)
            state_3l = {"orders": [
                {"date": today_str, "symbol": "EURUSD", "side": "buy", "status": "filled", "qty": "0.01", "price": "1.0500", "at": "2026-11-26T04:00:00Z"},
                {"date": today_str, "symbol": "EURUSD", "side": "sell", "status": "filled", "qty": "0.01", "price": "1.0490", "at": "2026-11-26T04:05:00Z"},
                {"date": today_str, "symbol": "EURUSD", "side": "buy", "status": "filled", "qty": "0.01", "price": "1.0500", "at": "2026-11-26T04:10:00Z"},
                {"date": today_str, "symbol": "EURUSD", "side": "sell", "status": "filled", "qty": "0.01", "price": "1.0490", "at": "2026-11-26T04:15:00Z"},
                {"date": today_str, "symbol": "EURUSD", "side": "buy", "status": "filled", "qty": "0.01", "price": "1.0500", "at": "2026-11-26T04:20:00Z"},
                {"date": today_str, "symbol": "EURUSD", "side": "sell", "status": "filled", "qty": "0.01", "price": "1.0490", "at": "2026-11-26T04:25:00Z"},
            ]}
            ok, why, _ = autotrade.check_global_gates(cfg, p, at_consec, bdir, state_3l, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("max_consecutive_losses", why)

            # 9. Daily loss
            at_dl = dict(at, max_trades_per_day=10, cooldown_minutes_after_loss=0, max_consecutive_losses=10)
            cfg_dl = dict(cfg, max_daily_loss=0.5)
            ok, why, _ = autotrade.check_global_gates(cfg_dl, p, at_dl, bdir, state_3l, now_utc, today_str, bo_path)
            self.assertFalse(ok)
            self.assertIn("max_daily_loss", why)

    def test_strategy_exception_logged_and_loop_continues(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            strats = [
                {"name": "bad-strat", "symbol": "BADPAIR", "setup": "orb", "session": "london", "enabled": True},
                {"name": "eurusd-orb-london", "symbol": "EURUSD", "setup": "orb", "session": "london", "enabled": True},
            ]
            cpath, cfg = self._seed_at_ws(ws, bdir, extra_at={"strategies": strats})
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:20:15Z")
            p = market.load("fx")
            at = autotrade.load_and_validate_config(cpath)[2]
            now_utc = datetime.datetime(2026, 11, 26, 8, 20, 15)
            bar_start = int(datetime.datetime(2026, 11, 26, 8, 15, 0, tzinfo=datetime.timezone.utc).timestamp())
            evs = autotrade.run_cycle(
                cfg, p, at, bdir, now_utc, bar_start,
                config_path=cpath,
                state_path=os.path.join(ws, "trader", "state", "broker.json"),
                portfolio_path=os.path.join(ws, "trader", "portfolio.json"),
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=os.path.join(ws, "trader", "state", "autotrade.jsonl"),
                at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
                offline_dir=os.path.join(ROOT, "tests", "fixtures", "fx"),
            )
            self.assertEqual(len(evs), 2)
            self.assertEqual(evs[0]["strategy"], "bad-strat")
            self.assertEqual(evs[0]["decision"], "error")
            self.assertEqual(evs[1]["strategy"], "eurusd-orb-london")
            self.assertEqual(evs[1]["decision"], "dry_run")

    def test_replay_dry_run_2026_11_26(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir, mode="dry_run")
            ea = FakeEA(bdir)
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            state_path = os.path.join(ws, "trader", "state", "broker.json")
            evs = autotrade.replay_day(
                os.path.join(ROOT, "tests", "fixtures", "fx"), "2026-11-26", bdir,
                config_path=cpath, state_path=state_path,
                portfolio_path=os.path.join(ws, "trader", "portfolio.json"),
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=log_path,
                at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
                on_tick=lambda dt: ea.write_status(time_utc=dt.strftime("%Y-%m-%dT%H:%M:%SZ")),
            )
            dry_evs = [e for e in evs if e.get("decision") == "dry_run"]
            self.assertEqual(len(dry_evs), 1)
            self.assertEqual(dry_evs[0]["gates"]["stop_rule"], "or-high")
            self.assertIn("PSR", dry_evs[0]["reason"])
            self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])
            self.assertFalse(os.path.exists(state_path))

    def test_replay_demo_sends_fills_closes_and_preserves_manual_plan(self):
        import threading
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, cfg = self._seed_at_ws(ws, bdir, mode="demo")
            manual_plan_path = os.path.join(ws, "trader", "plan.json")
            manual_bytes = b'{"manual": "keep-me-byte-identical"}\n'
            with open(manual_plan_path, "wb") as fh:
                fh.write(manual_bytes)

            ea = FakeEA(bdir)
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            state_path = os.path.join(ws, "trader", "state", "broker.json")
            pf_path = os.path.join(ws, "trader", "portfolio.json")
            with _fast_bridge_io(lambda: ea.answer_next_cmd(
                status="filled", retcode=10009, ticket_id=501, deal_id=601,
                price="1.09745", volume="0.01", sl="1.09995", tp="1.09245",
                time_utc="2026-11-26T08:20:16Z",
            )):
                evs = autotrade.replay_day(
                    self._fx_dir, "2026-11-26", bdir,
                    config_path=cpath, state_path=state_path, portfolio_path=pf_path,
                    prices_path=os.path.join(ws, "trader", "prices.json"),
                    log_path=log_path,
                    at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                    blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                    work_dir=os.path.join(ws, "trader", "autotrade"),
                    on_tick=lambda dt: ea.write_status(
                        time_utc=dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        quotes=(("EURUSD", "1.09745", "1.09755", 10),),
                    ),
                )

            filled_evs = [e for e in evs if e.get("decision") == "filled"]
            self.assertEqual(len(filled_evs), 1)
            with open(manual_plan_path, "rb") as fh:
                self.assertEqual(fh.read(), manual_bytes)
            self.assertTrue(os.path.isfile(os.path.join(ws, "trader", "autotrade", "plan.json")))

            state = ticket.load_state(state_path)
            approvals = [r for r in state["orders"] if r.get("status") == "approved"]
            self.assertEqual(len(approvals), 1)
            self.assertEqual(approvals[0]["approved_by"], "autotrade")
            self.assertEqual(approvals[0]["strategy"], "eurusd-orb-london")
            self.assertIn("psr", approvals[0]["reasons"])

            # Simulate EA closing the trade in deals.txt, then sync + journal
            with open(os.path.join(bdir, "deals.txt"), "w", encoding="ascii", newline="\n") as fh:
                fh.write("602,501,2026-11-26T09:00:00Z,EURUSD,buy,0.01,1.09245,5.00,0.00,0.00\n")
            bridge.cmd_sync(argparse.Namespace(
                config=cpath, bridge_dir=bdir, now="2026-11-26T09:05:00Z",
                state=state_path, portfolio=pf_path,
            ))
            trades = journal.reconstruct_broker(ticket.load_state(state_path), cfg=cfg, p=market.load("fx"))
            self.assertEqual(len(trades), 1)
            self.assertGreater(trades[0]["pnl"], 0)

    def test_one_action_per_trigger_after_quick_stop_hit(self):
        import threading
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, cfg = self._seed_at_ws(ws, bdir, mode="demo", extra_at={"cooldown_minutes_after_loss": 0, "fresh_minutes": 15})
            ea = FakeEA(bdir)
            p = self._fx_profile
            at = autotrade.load_and_validate_config(cpath)[2]
            state_path = os.path.join(ws, "trader", "state", "broker.json")
            pf_path = os.path.join(ws, "trader", "portfolio.json")
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            at_state_path = os.path.join(ws, "trader", "state", "autotrade_state.json")
            with _fast_bridge_io(lambda: ea.answer_next_cmd(
                status="filled", retcode=10009, ticket_id=701, deal_id=801,
                price="1.09745", volume="0.01", sl="1.09995", tp="1.09245",
                time_utc="2026-11-26T08:20:16Z",
            )):
                ea.write_status(time_utc="2026-11-26T08:20:15Z", quotes=(("EURUSD", "1.09745", "1.09755", 10),))
                bs1 = int(datetime.datetime(2026, 11, 26, 8, 15, 0, tzinfo=datetime.timezone.utc).timestamp())
                evs1 = autotrade.run_cycle(
                    cfg, p, at, bdir, datetime.datetime(2026, 11, 26, 8, 20, 15), bs1,
                    config_path=cpath, state_path=state_path, portfolio_path=pf_path,
                    prices_path=os.path.join(ws, "trader", "prices.json"),
                    log_path=log_path, at_state_path=at_state_path,
                    blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                    work_dir=os.path.join(ws, "trader", "autotrade"),
                    offline_dir=self._fx_dir,
                )
                self.assertEqual(evs1[0]["decision"], "filled")

            # Stop hit within 2 minutes -> position closed, trigger still fresh (5m <= 15m)
            ea.write_status(time_utc="2026-11-26T08:25:15Z", positions=(), quotes=(("EURUSD", "1.05800", "1.05810", 10),))
            bs2 = int(datetime.datetime(2026, 11, 26, 8, 20, 0, tzinfo=datetime.timezone.utc).timestamp())
            evs2 = autotrade.run_cycle(
                cfg, p, at, bdir, datetime.datetime(2026, 11, 26, 8, 25, 15), bs2,
                config_path=cpath, state_path=state_path, portfolio_path=pf_path,
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=log_path, at_state_path=at_state_path,
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
                offline_dir=os.path.join(ROOT, "tests", "fixtures", "fx"),
            )
            self.assertEqual(evs2[0]["decision"], "skip")
            self.assertIn("already acted", evs2[0]["reason"])

    def test_report_output_in_wib(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir)
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            state_path = os.path.join(ws, "trader", "state", "broker.json")
            autotrade._log_event(log_path, datetime.datetime(2026, 11, 26, 8, 20, 15), "eurusd-orb-london", "dry_run", "dry_run sell 0.01")
            out = autotrade.format_report("2026-11-26", log_path=log_path, state_path=state_path, config_path=cpath)
            self.assertIn("2026-11-26", out)
            self.assertIn("WIB", out)
            self.assertIn("dry_run=1", out)
            self.assertIn("15:20:15 WIB", out)

    def test_cli_replay_self_contained_dry_run_and_refuses_real_mt5_dir(self):
        import subprocess
        import sys
        script = os.path.join(ROOT, "skills", "trader-autotrade", "autotrade.py")
        fx_dir = os.path.join(ROOT, "tests", "fixtures", "fx")
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir, mode="demo")
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            state_path = os.path.join(ws, "trader", "state", "broker.json")
            res = subprocess.run(
                [
                    sys.executable, script, "replay",
                    "--offline", fx_dir, "--date", "2026-11-26", "--bridge-dir", bdir,
                    "--config", cpath, "--state", state_path,
                    "--portfolio", os.path.join(ws, "trader", "portfolio.json"),
                    "--prices", os.path.join(ws, "trader", "prices.json"),
                    "--log", log_path,
                    "--at-state", os.path.join(ws, "trader", "state", "autotrade_state.json"),
                    "--blackout", os.path.join(ws, "trader", "state", "blackout.json"),
                    "--work-dir", os.path.join(ws, "trader", "autotrade"),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("dry_run=1", res.stdout)
            self.assertIn("stop=or-high", res.stdout)
            self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])
            self.assertFalse(os.path.exists(state_path))

            real_mt5 = os.path.join(ws, "MetaQuotes", "Terminal", "Common", "Files", "TraderSkillID")
            res_bad = subprocess.run(
                [
                    sys.executable, script, "replay",
                    "--offline", fx_dir, "--date", "2026-11-26", "--bridge-dir", real_mt5,
                    "--config", cpath,
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(res_bad.returncode, 0)
            self.assertIn("refuses", res_bad.stderr)

    def test_cli_replay_simulate_fills_journals_trade(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, cfg = self._seed_at_ws(ws, bdir, mode="dry_run")
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            state_path = os.path.join(ws, "trader", "state", "broker.json")
            pf_path = os.path.join(ws, "trader", "portfolio.json")
            evs = autotrade.replay_day(
                os.path.join(ROOT, "tests", "fixtures", "fx"), "2026-11-26", bdir,
                config_path=cpath, state_path=state_path, portfolio_path=pf_path,
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=log_path,
                at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
                simulate_fills=True,
            )
            filled = [e for e in evs if e.get("decision") == "filled"]
            self.assertEqual(len(filled), 1)
            trades = journal.reconstruct_broker(ticket.load_state(state_path), cfg=cfg, p=market.load("fx"))
            self.assertEqual(len(trades), 1)

    def test_replay_log_is_quiet_and_has_hourly_heartbeat(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir, mode="dry_run")
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            autotrade.replay_day(
                os.path.join(ROOT, "tests", "fixtures", "fx"), "2026-11-26", bdir,
                config_path=cpath,
                state_path=os.path.join(ws, "trader", "state", "broker.json"),
                portfolio_path=os.path.join(ws, "trader", "portfolio.json"),
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=log_path,
                at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
            )
            with open(log_path, encoding="utf-8") as fh:
                lines = [ln for ln in fh if ln.strip()]
            self.assertLessEqual(len(lines), 36)
            self.assertTrue(any("alive, no new trigger" in ln for ln in lines))

    def test_refused_logged_once_per_trigger_bar(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, cfg = self._seed_at_ws(ws, bdir, extra_at={"edge_gate": {"min_history_trades": 20, "min_psr": 0.999, "min_avg_r": 0.0}})
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:20:15Z")
            p = market.load("fx")
            at = autotrade.load_and_validate_config(cpath)[2]
            now_utc = datetime.datetime(2026, 11, 26, 8, 20, 15)
            bar_start = int(datetime.datetime(2026, 11, 26, 8, 15, 0, tzinfo=datetime.timezone.utc).timestamp())
            log_state = {}
            kw = dict(
                config_path=cpath,
                state_path=os.path.join(ws, "trader", "state", "broker.json"),
                portfolio_path=os.path.join(ws, "trader", "portfolio.json"),
                prices_path=os.path.join(ws, "trader", "prices.json"),
                log_path=os.path.join(ws, "trader", "state", "autotrade.jsonl"),
                at_state_path=os.path.join(ws, "trader", "state", "autotrade_state.json"),
                blackout_path=os.path.join(ws, "trader", "state", "blackout.json"),
                work_dir=os.path.join(ws, "trader", "autotrade"),
                offline_dir=os.path.join(ROOT, "tests", "fixtures", "fx"),
                log_state=log_state,
            )
            evs1 = autotrade.run_cycle(cfg, p, at, bdir, now_utc, bar_start, **kw)
            evs2 = autotrade.run_cycle(cfg, p, at, bdir, now_utc, bar_start, **kw)
            self.assertEqual(len(evs1), 1)
            self.assertEqual(evs1[0]["decision"], "refused")
            self.assertEqual(evs2, [])

    def test_report_lists_non_skips_first_then_counts_then_last_5_skips(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir)
            log_path = os.path.join(ws, "trader", "state", "autotrade.jsonl")
            state_path = os.path.join(ws, "trader", "state", "broker.json")
            for i in range(7):
                autotrade._log_event(log_path, datetime.datetime(2026, 11, 26, 8, i, 0), "eurusd-orb-london", "skip", "skip-%d" % i)
            autotrade._log_event(log_path, datetime.datetime(2026, 11, 26, 8, 20, 15), "eurusd-orb-london", "dry_run", "dry_run sell 0.01")
            out = autotrade.format_report("2026-11-26", log_path=log_path, state_path=state_path, config_path=cpath)
            self.assertLess(out.index("dry_run sell 0.01"), out.index("Decisions:"))
            self.assertLess(out.index("Decisions:"), out.index("Last 5 skip reasons:"))
            self.assertNotIn("skip-0", out)
            self.assertNotIn("skip-1", out)
            self.assertIn("skip-2", out)
            self.assertIn("skip-6", out)

    def test_refuse_real_mt5_dir_case_insensitive_posix(self):
        with self.assertRaises(autotrade.AutotradeError):
            autotrade._refuse_real_mt5_dir("/tmp/x/MetaQuotes/Terminal/Common/Files/TraderSkillID")
        autotrade._refuse_real_mt5_dir("/tmp/x/sim")

    def test_replay_without_paths_isolates_from_live_state_and_suffixes_same_second(self):
        import subprocess
        import sys
        script = os.path.join(ROOT, "skills", "trader-autotrade", "autotrade.py")
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            self._seed_at_ws(ws, bdir, mode="demo")
            live_broker = os.path.join(ws, "trader", "state", "broker.json")
            live_pf = os.path.join(ws, "trader", "portfolio.json")
            live_work = os.path.join(ws, "trader", "autotrade")
            os.makedirs(live_work, exist_ok=True)
            broker_bytes = b'{"orders": [{"id": "keep-live"}]}\n'
            pf_bytes = b'{"cash": 1000.0, "positions": []}\n'
            work_bytes = b'{"keep": true}\n'
            with open(live_broker, "wb") as fh:
                fh.write(broker_bytes)
            with open(live_pf, "wb") as fh:
                fh.write(pf_bytes)
            with open(os.path.join(live_work, "plan.json"), "wb") as fh:
                fh.write(work_bytes)

            res = subprocess.run(
                [sys.executable, script, "replay", "--offline", self._fx_dir, "--date", "2026-11-26", "--simulate-fills"],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("filled=1", res.stdout)
            self.assertIn("report: autotrade.py report --log ", res.stdout)

            with open(live_broker, "rb") as fh:
                self.assertEqual(fh.read(), broker_bytes)
            with open(live_pf, "rb") as fh:
                self.assertEqual(fh.read(), pf_bytes)
            with open(os.path.join(live_work, "plan.json"), "rb") as fh:
                self.assertEqual(fh.read(), work_bytes)
            self.assertFalse(os.path.exists(os.path.join(ws, "trader", "state", "autotrade.jsonl")))
            self.assertFalse(os.path.exists(os.path.join(ws, "trader", "state", "autotrade_state.json")))

            replay_root = os.path.join(ws, "trader", "replay")
            runs = sorted(os.listdir(replay_root))
            self.assertEqual(len(runs), 1)
            run_dir = os.path.join(replay_root, runs[0])
            self.assertTrue(os.path.isfile(os.path.join(run_dir, "autotrade.jsonl")))
            self.assertTrue(os.path.isfile(os.path.join(run_dir, "broker.json")))
            with open(os.path.join(run_dir, "blackout.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), [])

            # Same-second replay gets a -2 suffix
            old_cwd = os.getcwd()
            os.chdir(ws)
            try:
                fixed = datetime.datetime(2026, 11, 26, 12, 0, 0)
                d1 = autotrade._make_replay_run_dir("2026-11-26", now_utc=fixed)
                d2 = autotrade._make_replay_run_dir("2026-11-26", now_utc=fixed)
                self.assertNotEqual(d1, d2)
                self.assertTrue(d2.endswith("-2"))
            finally:
                os.chdir(old_cwd)

    def test_replay_refuses_explicit_live_state_path(self):
        import subprocess
        import sys
        script = os.path.join(ROOT, "skills", "trader-autotrade", "autotrade.py")
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            self._seed_at_ws(ws, bdir, mode="dry_run")
            res = subprocess.run(
                [sys.executable, script, "replay", "--offline", self._fx_dir, "--date", "2026-11-26",
                 "--state", os.path.join("trader", "state", "broker.json")],
                cwd=ws, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("refuses", res.stderr)

    def test_config_upgrade_preserves_values_lists_order_and_creates_backup(self):
        with tempfile.TemporaryDirectory() as ws:
            os.makedirs(os.path.join(ws, "trader"), exist_ok=True)
            cpath = os.path.join(ws, "trader", "config.json")
            old_cfg = {
                "market": "fx",
                "account_currency": "USD",
                "budget": 1000,
                "autotrade": {
                    "enabled": True,
                    "bridge_dir": "C:\\temp\\bridge",
                    "allowed_symbols": ["EURUSD"],
                    "symbol_map": {"EURUSD": "EURUSDm"},
                    "max_volume": 0.01,
                    "max_positions": 1,
                    "daily_loss_limit": 30,
                },
            }
            with open(cpath, "w", encoding="utf-8") as fh:
                json.dump(old_cfg, fh, indent=2)
                fh.write("\n")

            out_chk = io.StringIO()
            with redirect_stdout(out_chk):
                rc_chk = autotrade.main(["config", "--check", "--config", cpath])
            self.assertEqual(rc_chk, 1)
            self.assertIn("autotrade.mode", out_chk.getvalue())
            self.assertIn("autotrade.edge_gate", out_chk.getvalue())
            self.assertIn("autotrade.strategies", out_chk.getvalue())

            out_up1 = io.StringIO()
            with redirect_stdout(out_up1):
                rc_up1 = autotrade.main(["config", "--upgrade", "--config", cpath])
            self.assertEqual(rc_up1, 0)
            self.assertIn("autotrade.mode", out_up1.getvalue())

            baks = [f for f in os.listdir(os.path.join(ws, "trader")) if f.startswith("config.json.bak-")]
            self.assertEqual(len(baks), 1)
            with open(cpath, encoding="utf-8") as fh:
                upgraded = json.load(fh)
            self.assertEqual(upgraded["autotrade"]["mode"], "dry_run")
            self.assertEqual(upgraded["autotrade"]["max_volume"], 0.01)
            self.assertEqual(upgraded["autotrade"]["daily_loss_limit"], 30)
            self.assertEqual(upgraded["autotrade"]["allowed_symbols"], ["EURUSD"])
            self.assertEqual(list(upgraded["autotrade"].keys())[:7], list(old_cfg["autotrade"].keys()))
            self.assertIn("edge_gate", upgraded["autotrade"])
            self.assertIn("strategies", upgraded["autotrade"])

            # Second run adds nothing and creates no extra backup
            out_up2 = io.StringIO()
            with redirect_stdout(out_up2):
                rc_up2 = autotrade.main(["config", "--upgrade", "--config", cpath])
            self.assertEqual(rc_up2, 0)
            self.assertIn("nothing added", out_up2.getvalue())
            baks2 = [f for f in os.listdir(os.path.join(ws, "trader")) if f.startswith("config.json.bak-")]
            self.assertEqual(len(baks2), 1)

    def test_config_upgrade_refuses_non_fx_and_invalid_json_without_backup(self):
        with tempfile.TemporaryDirectory() as ws:
            os.makedirs(os.path.join(ws, "trader"), exist_ok=True)
            idx_path = os.path.join(ws, "trader", "idx.json")
            with open(idx_path, "w", encoding="utf-8") as fh:
                json.dump({"market": "idx", "budget": 10000000}, fh)
            with self.assertRaises(autotrade.AutotradeError):
                autotrade.upgrade_autotrade_config(idx_path)
            bad_path = os.path.join(ws, "trader", "bad.json")
            with open(bad_path, "w", encoding="utf-8") as fh:
                fh.write("{not valid json")
            with self.assertRaises(autotrade.AutotradeError):
                autotrade.upgrade_autotrade_config(bad_path)
            self.assertEqual([f for f in os.listdir(os.path.join(ws, "trader")) if ".bak-" in f], [])

    def test_run_refuses_when_required_autotrade_keys_missing(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            os.makedirs(os.path.join(ws, "trader"), exist_ok=True)
            cpath = os.path.join(ws, "trader", "config.json")
            with open(cpath, "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "autotrade": {"enabled": True, "bridge_dir": bdir}}, fh)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = autotrade.main(["run", "--once", "--config", cpath, "--bridge-dir", bdir])
            self.assertEqual(rc, 1)
            self.assertIn("config --upgrade", err.getvalue())

    def test_ea_version_matches_bridge_and_status_warns_on_old_or_missing(self):
        import re
        mq5_path = os.path.join(ROOT, "skills", "trader-autotrade", "mql5", "TraderSkillBridge.mq5")
        with open(mq5_path, encoding="utf-8") as fh:
            mq5_src = fh.read()
        m_prop = re.search(r'#property\s+version\s+"([^"]+)"', mq5_src)
        m_def = re.search(r'#define\s+EA_VERSION\s+"([^"]+)"', mq5_src)
        self.assertIsNotNone(m_prop)
        self.assertIsNotNone(m_def)
        self.assertEqual(m_prop.group(1), bridge.EA_VERSION)
        self.assertEqual(m_def.group(1), bridge.EA_VERSION)

        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            _seed_workspace(ws, bdir)
            ea = FakeEA(bdir)
            # Matching version -> no version warning
            ea.write_status(time_utc="2026-11-26T08:20:00Z")
            with open(os.path.join(bdir, "status.txt"), "a", encoding="ascii") as fh:
                fh.write("ea_version=%s\n" % bridge.EA_VERSION)
            rc_ok, out_ok, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "status"])
            self.assertEqual(rc_ok, 0)
            self.assertIn("EA %s" % bridge.EA_VERSION, out_ok)
            self.assertNotIn("install-ea", out_ok)

            # Old version -> warns
            ea.write_status(time_utc="2026-11-26T08:20:00Z")
            with open(os.path.join(bdir, "status.txt"), "a", encoding="ascii") as fh:
                fh.write("ea_version=1.00\n")
            rc_old, out_old, _ = _run_bridge(ws, ["--now", "2026-11-26T08:20:02Z", "status"])
            self.assertEqual(rc_old, 0)
            self.assertIn("EA in MT5 is 1.00, this skill expects %s: run bridge.py install-ea" % bridge.EA_VERSION, out_old)

    def test_install_ea_fake_appdata_compile_backup_restore_and_multi_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdata = os.path.join(tmp, "AppData")
            mt5_bin = os.path.join(tmp, "MT5Install")
            os.makedirs(mt5_bin, exist_ok=True)
            t1_exp = os.path.join(appdata, "MetaQuotes", "Terminal", "TERM1", "MQL5", "Experts")
            os.makedirs(t1_exp, exist_ok=True)
            with open(os.path.join(appdata, "MetaQuotes", "Terminal", "TERM1", "origin.txt"), "wb") as fh:
                fh.write(mt5_bin.encode("utf-16"))

            # Pre-existing EA to verify .mq5.bak and restore on compile failure
            dst_mq5 = os.path.join(t1_exp, "TraderSkillBridge.mq5")
            with open(dst_mq5, "w", encoding="utf-8") as fh:
                fh.write("// old-good-ea\n")

            def _write_fake_metaeditor(log_text):
                if os.name == "nt":
                    me_cmd = os.path.join(mt5_bin, "metaeditor64.cmd")
                    with open(me_cmd, "w", encoding="ascii") as fh:
                        fh.write(
                            "@echo off\n"
                            "setlocal enabledelayedexpansion\n"
                            "for %%a in (%*) do (\n"
                            "  set arg=%%~a\n"
                            "  if \"!arg:~0,5!\"==\"/log:\" set LOGF=!arg:~5!\n"
                            ")\n"
                            + '"%s" -c "import sys; open(sys.argv[1],\'wb\').write(%r.encode(\'utf-16\'))" "!LOGF!"\n'
                            % (sys.executable, log_text)
                        )
                else:
                    me_bin = os.path.join(mt5_bin, "metaeditor64")
                    with open(me_bin, "w", encoding="utf-8") as fh:
                        fh.write(
                            "#!/usr/bin/env python3\n"
                            "import sys\n"
                            "logf = next(a[5:] for a in sys.argv[1:] if a.startswith('/log:'))\n"
                            "open(logf, 'wb').write(%r.encode('utf-16'))\n" % log_text
                        )
                    os.chmod(me_bin, 0o755)

            # Fake metaeditor64 writing UTF-16 log with 0 errors
            _write_fake_metaeditor("result: 0 errors, 0 warnings\r\n")

            out = io.StringIO()
            with redirect_stdout(out):
                rc = bridge.install_ea(appdata=appdata, platform_name="nt")
            self.assertEqual(rc, 0)
            self.assertIn("Compiled. MT5 reloads an attached EA automatically", out.getvalue())
            self.assertTrue(os.path.isfile(dst_mq5 + ".bak"))
            with open(dst_mq5 + ".bak", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "// old-good-ea\n")

            # Fake metaeditor64 writing UTF-16 log with 2 errors -> restores .bak and prints log path
            with open(dst_mq5, "w", encoding="utf-8") as fh:
                fh.write("// last-good-ea\n")
            _write_fake_metaeditor("TraderSkillBridge.mq5(10,1) : error 1: bad\r\nresult: 2 errors, 0 warnings\r\n")
            with self.assertRaises(bridge.BridgeError) as ctx:
                bridge.install_ea(appdata=appdata, platform_name="nt")
            self.assertIn("2 error(s)", str(ctx.exception))
            self.assertIn("TraderSkillBridge.compile.log", str(ctx.exception))
            with open(dst_mq5, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "// last-good-ea\n")

            # Second terminal -> requires --terminal
            t2_exp = os.path.join(appdata, "MetaQuotes", "Terminal", "TERM2", "MQL5", "Experts")
            os.makedirs(t2_exp, exist_ok=True)
            with open(os.path.join(appdata, "MetaQuotes", "Terminal", "TERM2", "origin.txt"), "wb") as fh:
                fh.write(mt5_bin.encode("utf-16"))
            with self.assertRaises(bridge.BridgeError) as ctx2:
                bridge.install_ea(appdata=appdata, platform_name="nt")
            self.assertIn("--terminal", str(ctx2.exception))
            self.assertIn("TERM1", str(ctx2.exception))
            self.assertIn("TERM2", str(ctx2.exception))

            # Non-Windows refused
            with self.assertRaises(bridge.BridgeError):
                bridge.install_ea(appdata=appdata, platform_name="posix")

    def _run_args(self, ws, bdir, cpath, once=False):
        return argparse.Namespace(
            once=once, config=cpath, bridge_dir=bdir,
            state=os.path.join(ws, "trader", "state", "broker.json"),
            portfolio=os.path.join(ws, "trader", "portfolio.json"),
            prices=os.path.join(ws, "trader", "prices.json"),
            log=os.path.join(ws, "trader", "state", "autotrade.jsonl"),
            at_state=os.path.join(ws, "trader", "state", "autotrade_state.json"),
            lock=os.path.join(ws, "trader", "state", "autotrade.lock"),
            blackout=os.path.join(ws, "trader", "state", "blackout.json"),
            work_dir=os.path.join(ws, "trader", "autotrade"),
        )

    def test_run_loop_survives_startup_sync_and_global_gates_error_then_processes_next_bar(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir, mode="dry_run")
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:20:15Z")
            a = self._run_args(ws, bdir, cpath)

            times = iter([
                datetime.datetime(2026, 11, 26, 8, 15, 0),   # startup
                datetime.datetime(2026, 11, 26, 8, 15, 15),  # iter 1: gates raises
                datetime.datetime(2026, 11, 26, 8, 20, 15),  # iter 2: EURUSD triggers
                datetime.datetime(2026, 11, 26, 9, 25, 0),   # iter 3: hourly alive
            ])
            real_gates = autotrade.check_global_gates
            gate_calls = [0]

            def flaky_gates(*args, **kwargs):
                gate_calls[0] += 1
                if gate_calls[0] == 1:
                    raise RuntimeError("gates boom")
                return real_gates(*args, **kwargs)

            out = io.StringIO()
            sleeps = []
            with mock.patch.object(autotrade.bridge, "cmd_sync", side_effect=RuntimeError("sync boom")):
                with mock.patch.object(autotrade, "check_global_gates", side_effect=flaky_gates):
                    with redirect_stdout(out):
                        rc = autotrade.cmd_run(
                            a, now_fn=lambda: next(times), sleep_fn=sleeps.append,
                            max_iterations=3, offline_dir=self._fx_dir,
                        )
            self.assertEqual(rc, 0)
            self.assertFalse(os.path.exists(a.lock))
            self.assertEqual(os.listdir(os.path.join(bdir, "inbox")), [])
            self.assertEqual(sleeps, [20, 20, 20])
            with open(a.log, encoding="utf-8") as fh:
                rows = [json.loads(ln) for ln in fh if ln.strip()]
            reasons = [r["reason"] for r in rows]
            self.assertTrue(any("startup_sync: RuntimeError: sync boom" in r for r in reasons))
            self.assertTrue(any("global_gates: RuntimeError: gates boom" in r for r in reasons))
            self.assertTrue(any(r["decision"] == "dry_run" for r in rows))
            self.assertTrue(any("alive, no new trigger" in r for r in reasons))
            stdout = out.getvalue()
            self.assertIn("WIB", stdout)
            self.assertIn("error", stdout)
            self.assertIn("dry_run", stdout)
            self.assertIn("alive, no new trigger", stdout)

    def test_run_loop_backoff_after_five_consecutive_errors_and_resets(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir, mode="dry_run")
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:20:15Z")
            a = self._run_args(ws, bdir, cpath)

            base = datetime.datetime(2026, 11, 26, 8, 20, 15)
            times = iter([base] + [base + datetime.timedelta(minutes=5 * i) for i in range(6)])
            real_gates = autotrade.check_global_gates
            calls = [0]

            def fail_five(*args, **kwargs):
                calls[0] += 1
                if calls[0] <= 5:
                    raise RuntimeError("boom %d" % calls[0])
                return real_gates(*args, **kwargs)

            sleeps = []
            with mock.patch.object(autotrade, "check_global_gates", side_effect=fail_five):
                with redirect_stdout(io.StringIO()):
                    rc = autotrade.cmd_run(
                        a, now_fn=lambda: next(times), sleep_fn=sleeps.append,
                        max_iterations=6, offline_dir=self._fx_dir,
                    )
            self.assertEqual(rc, 0)
            self.assertEqual(sleeps[:4], [20, 20, 20, 20])
            self.assertEqual(sleeps[4], 60)
            self.assertEqual(sleeps[5], 20)

    def test_run_loop_keyboard_interrupt_exits_zero_and_removes_lock(self):
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir, mode="dry_run")
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:20:15Z")
            a = self._run_args(ws, bdir, cpath)
            now = datetime.datetime(2026, 11, 26, 8, 0, 0)

            def stop_sleep(_sec):
                raise KeyboardInterrupt()

            out = io.StringIO()
            with redirect_stdout(out):
                rc = autotrade.cmd_run(a, now_fn=lambda: now, sleep_fn=stop_sleep, offline_dir=self._fx_dir)
            self.assertEqual(rc, 0)
            self.assertFalse(os.path.exists(a.lock))
            self.assertIn("stopped by KeyboardInterrupt", out.getvalue())

    def _live_eurusd_json(self, up_to_utc, reg_market_utc):
        doc = json.loads(autotrade._fetch_chart_raw("EURUSD", self._fx_profile, offline_dir=self._fx_dir))
        res = doc["chart"]["result"][0]
        up_ts = int(up_to_utc.replace(tzinfo=datetime.timezone.utc).timestamp())
        reg_ts = int(reg_market_utc.replace(tzinfo=datetime.timezone.utc).timestamp())
        ts_list = res["timestamp"]
        keep = [i for i, t in enumerate(ts_list) if int(t) <= up_ts]
        res["timestamp"] = [ts_list[i] for i in keep]
        q = res["indicators"]["quote"][0]
        for k in ("open", "high", "low", "close", "volume"):
            if k in q and isinstance(q[k], list):
                q[k] = [q[k][i] for i in keep]
        res["meta"]["regularMarketTime"] = reg_ts
        return json.dumps(doc)

    def test_runner_retries_pending_range_bar_past_settle(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir, mode="dry_run")
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:16:10Z")
            a = self._run_args(ws, bdir, cpath)

            # 08:10 UTC (03:10 ET) is the 3rd ORB bar; regularMarketTime 08:14:40 < 08:15:00 close
            raw_json = self._live_eurusd_json(
                datetime.datetime(2026, 11, 26, 8, 10, 0),
                datetime.datetime(2026, 11, 26, 8, 14, 40),
            )
            times = iter([
                datetime.datetime(2026, 11, 26, 8, 15, 0),   # startup
                datetime.datetime(2026, 11, 26, 8, 15, 10),  # +10s: 03:10 pending
                datetime.datetime(2026, 11, 26, 8, 15, 30),  # +30s: 03:10 still pending (deduped)
                datetime.datetime(2026, 11, 26, 8, 15, 50),  # +50s: 03:10 still pending (deduped)
                datetime.datetime(2026, 11, 26, 8, 16, 10),  # +70s: after SETTLE=60s -> evaluated as closed
                datetime.datetime(2026, 11, 26, 8, 16, 30),  # +90s: already acted, no re-eval
            ])
            cycle_calls = [0]
            real_run_cycle = autotrade.run_cycle

            def counting_cycle(*args, **kwargs):
                cycle_calls[0] += 1
                return real_run_cycle(*args, **kwargs)

            with mock.patch.object(autotrade, "_fetch_chart_raw", return_value=raw_json):
                with mock.patch.object(autotrade, "run_cycle", side_effect=counting_cycle):
                    with redirect_stdout(io.StringIO()):
                        rc = autotrade.cmd_run(
                            a, now_fn=lambda: next(times), sleep_fn=lambda _: None, max_iterations=5,
                        )
            self.assertEqual(rc, 0)
            self.assertEqual(cycle_calls[0], 4)  # +10, +30, +50, +70; not +90
            with open(a.log, encoding="utf-8") as fh:
                rows = [json.loads(ln) for ln in fh if ln.strip()]
            late_rows = [r for r in rows if r.get("decision") == "skip" and str(r.get("reason", "")).startswith("data late:")]
            self.assertEqual(len(late_rows), 1)
            self.assertEqual(late_rows[0]["reason"], "data late: 03:10 pending")
            post_rows = [r for r in rows if r.get("decision") == "skip" and "last close" in r.get("reason", "")]
            self.assertEqual(len(post_rows), 1)

    def test_runner_triggers_fresh_after_pending_breakout_bar_settles(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as bdir:
            cpath, _ = self._seed_at_ws(ws, bdir, mode="dry_run")
            ea = FakeEA(bdir)
            ea.write_status(time_utc="2026-11-26T08:21:10Z")
            a = self._run_args(ws, bdir, cpath)

            # 08:15 UTC (03:15 ET) is the breakout bar; regularMarketTime 08:19:40 < 08:20:00 close
            raw_json = self._live_eurusd_json(
                datetime.datetime(2026, 11, 26, 8, 15, 0),
                datetime.datetime(2026, 11, 26, 8, 19, 40),
            )
            times = iter([
                datetime.datetime(2026, 11, 26, 8, 20, 0),   # startup
                datetime.datetime(2026, 11, 26, 8, 20, 10),  # +10s: 03:15 pending
                datetime.datetime(2026, 11, 26, 8, 20, 30),  # +30s: 03:15 pending
                datetime.datetime(2026, 11, 26, 8, 20, 50),  # +50s: 03:15 pending
                datetime.datetime(2026, 11, 26, 8, 21, 10),  # +70s: settled, triggers fresh
            ])
            with mock.patch.object(autotrade, "_fetch_chart_raw", return_value=raw_json):
                with redirect_stdout(io.StringIO()):
                    rc = autotrade.cmd_run(
                        a, now_fn=lambda: next(times), sleep_fn=lambda _: None, max_iterations=4,
                    )
            self.assertEqual(rc, 0)
            with open(a.log, encoding="utf-8") as fh:
                rows = [json.loads(ln) for ln in fh if ln.strip()]
            late_rows = [r for r in rows if r.get("decision") == "skip" and str(r.get("reason", "")).startswith("data late:")]
            self.assertEqual(len(late_rows), 1)
            self.assertEqual(late_rows[0]["reason"], "data late: 03:15 pending")
            self.assertTrue(any(r.get("decision") == "dry_run" for r in rows))

    def test_config_upgrade_adds_bar_window_seconds(self):
        with tempfile.TemporaryDirectory() as ws:
            os.makedirs(os.path.join(ws, "trader"), exist_ok=True)
            cpath = os.path.join(ws, "trader", "config.json")
            cfg = json.loads(json.dumps(self._base_cfg))
            cfg["autotrade"].pop("bar_window_seconds", None)
            with open(cpath, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh, indent=2)
                fh.write("\n")

            out_chk = io.StringIO()
            with redirect_stdout(out_chk):
                rc_chk = autotrade.main(["config", "--check", "--config", cpath])
            self.assertEqual(rc_chk, 1)
            self.assertIn("autotrade.bar_window_seconds", out_chk.getvalue())

            with redirect_stdout(io.StringIO()):
                rc_up = autotrade.main(["config", "--upgrade", "--config", cpath])
            self.assertEqual(rc_up, 0)
            with open(cpath, encoding="utf-8") as fh:
                upgraded = json.load(fh)
            self.assertEqual(upgraded["autotrade"]["bar_window_seconds"], 90)


if __name__ == "__main__":
    unittest.main()
