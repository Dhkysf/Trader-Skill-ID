import argparse
import datetime
from decimal import Decimal
import gzip
import json
import os
import subprocess
import sys
import tempfile
import unittest

from _load import ROOT, load

market = load("trader-core", "market")
scan = load("trader-scanner", "scan")
entry = load("trader-entry", "entry")
exit_mod = load("trader-exit", "exit")
alerts = load("trader-alerts", "alerts")
size_mod = load("trader-budget", "size")
check_mod = load("trader-risk", "check")
ticket_mod = load("trader-broker", "ticket")
tm_mod = load("trader-timemachine", "timemachine")

FX_DIR = os.path.join(ROOT, "tests", "fixtures", "fx")
EURUSD_GZ = os.path.join(FX_DIR, "EURUSD=X-5m-60d-2026-11-27.json.gz")
USDJPY_GZ = os.path.join(FX_DIR, "USDJPY=X-5m-60d-2026-11-27.json.gz")
USDIDR_GZ = os.path.join(FX_DIR, "USDIDR=X-5m-60d-2026-11-27.json.gz")


class FxProfileTest(unittest.TestCase):
    def setUp(self):
        self.fx = market.load("fx")
        self.idx = market.load("idx")
        self.cfg = {"market": "fx", "allow_short": True, "allow_margin": True}

    def test_london_dst_in_ny_time(self):
        # Winter: both std -> London 08:00 UTC = 03:00 ET
        self.assertEqual(market.orb_session_open(self.fx, "london", datetime.date(2026, 1, 15)),
                         datetime.datetime(2026, 1, 15, 3, 0))
        # Summer: both DST -> London 08:00 BST (07:00 UTC) = 03:00 ET
        self.assertEqual(market.orb_session_open(self.fx, "london", datetime.date(2026, 7, 15)),
                         datetime.datetime(2026, 7, 15, 3, 0))
        # March gap week: US switched (2nd Sun Mar 8), UK not yet (last Sun Mar 29) -> 04:00 ET
        self.assertEqual(market.orb_session_open(self.fx, "london", datetime.date(2026, 3, 18)),
                         datetime.datetime(2026, 3, 18, 4, 0))

    def test_24_5_market_status(self):
        sun_closed = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 22, 16, 59))
        st_sc = alerts.market_status(sun_closed, p=self.fx)
        self.assertFalse(st_sc["open"])
        self.assertEqual(st_sc["next_open"], "2026-11-22 17:00")

        sun_open = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 22, 17, 0))
        self.assertTrue(alerts.market_status(sun_open, p=self.fx)["open"])

        fri_open = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 27, 16, 59))
        self.assertTrue(alerts.market_status(fri_open, p=self.fx)["open"])

        fri_closed = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 27, 17, 0))
        st_fc = alerts.market_status(fri_closed, p=self.fx)
        self.assertFalse(st_fc["open"])
        self.assertEqual(st_fc["next_open"], "2026-11-29 17:00")

    def test_calendar_note_disabled(self):
        self.assertIsNone(market.calendar_note(self.fx, "2026-12-25"))
        self.assertIsNone(market.calendar_note(self.fx, "2030-01-01"))

    def test_pair_helpers_require_symbol_loudly(self):
        for fn, args in (
            (market.price, (self.fx, 1.12345)),
            (market.price_tol, (self.fx,)),
            (market.round_tick, (self.fx, 1.12345)),
            (market.pip_size, (self.fx,)),
            (market.price_decimals, (self.fx,)),
            (market.tick_size, (self.fx, 1.12345)),
        ):
            with self.assertRaises(ValueError):
                fn(*args)

    def test_jpy_and_usdidr_precision(self):
        with gzip.open(USDIDR_GZ, "rt", encoding="utf-8") as fh:
            meta = json.load(fh)["chart"]["result"][0]["meta"]
        self.assertEqual(market.price_decimals(self.fx, "USDIDR"), meta["priceHint"])
        self.assertEqual(market.price(self.fx, 15850.5, symbol="USDIDR"), "15,850.5000")
        self.assertEqual(market.price(self.fx, 155.23, symbol="USDJPY=X"), "155.230")

        # exit.py plan on USDJPY=X -> 3 decimals
        a = argparse.Namespace(
            from_path=None, symbol="USDJPY=X", entry=155.23, or_high=155.50, or_low=155.10,
            or_minutes=15, setup="orb", date="2026-11-26", time="04:00 AM", entry_bar=4,
            interval="5m", side="sell", stop="or-high", target="2R", flat_by=None,
            prev_close=None, config=None, offline=None, now="2026-11-26 04:05",
        )
        with unittest.mock.patch.object(exit_mod, "read_config", return_value=self.cfg):
            plan, _ = exit_mod.build_plan(a, market.local_to_utc(self.fx, datetime.datetime(2026, 11, 26, 4, 5)))
        lines = "\n".join(exit_mod.describe(plan, p=self.fx))
        self.assertIn("155.230", lines)
        self.assertIn("pips", lines)
        self.assertIn("Risk per unit", lines)
        self.assertNotIn("Risk a share", lines)

        # alerts.py evaluate on USDJPY=X -> 3 decimals
        st = alerts.market_status(market.local_to_utc(self.fx, datetime.datetime(2026, 11, 26, 4, 5)), p=self.fx)
        rings, _ = alerts.evaluate(
            [{"id": "jpy-t", "symbol": "USDJPY=X", "type": "above", "price": 155.20}],
            {"USDJPY": {"price": 155.23}}, st, {}, datetime.datetime(2026, 11, 26, 9, 5), p=self.fx,
        )
        self.assertEqual(len(rings), 1)
        self.assertIn("155.230", rings[0]["message"])

    def test_unsupported_pair_refused_everywhere(self):
        with self.assertRaises(scan.ScanError) as ctx1:
            scan.read_symbols(argparse.Namespace(symbols="EURGBP", watchlist=None, universe=None, limit=None), p=self.fx)
        self.assertIn("EURGBP is not a supported pair yet", str(ctx1.exception))

        ch = {"symbol": "EURGBP", "bars": [], "data_time": None}
        with self.assertRaises(entry.EntryError) as ctx2:
            entry.evaluate(ch, datetime.datetime(2026, 11, 26, 9, 0), cfg=self.cfg, p=self.fx)
        self.assertIn("EURGBP is not a supported pair yet", str(ctx2.exception))

        a = argparse.Namespace(
            from_path=None, symbol="EURGBP", entry=0.85, or_high=0.86, or_low=0.84,
            or_minutes=15, setup="orb", date="2026-11-26", time="04:00 AM", entry_bar=4,
            interval="5m", side="sell", stop="or-high", target="2R", flat_by=None,
            prev_close=None, config=None, offline=None, now="2026-11-26 04:05",
        )
        with unittest.mock.patch.object(exit_mod, "read_config", return_value=self.cfg):
            with self.assertRaises(exit_mod.PlanError) as ctx3:
                exit_mod.build_plan(a, datetime.datetime(2026, 11, 26, 4, 5))
        self.assertIn("EURGBP is not a supported pair yet", str(ctx3.exception))

        with self.assertRaises(alerts.AlertError) as ctx4:
            alerts.get_quotes(["EURGBP"], offline=FX_DIR, p=self.fx)
        self.assertIn("EURGBP is not a supported pair yet", str(ctx4.exception))

    def test_eurusd_short_orb_trigger_and_exit_plan_in_pips(self):
        ch = entry.get_chart("EURUSD=X", "5m", offline=EURUSD_GZ, p=self.fx)
        now_utc = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 26, 4, 0))
        res = entry.evaluate(ch, now_utc, setup="orb", or_minutes=15, cfg=self.cfg, p=self.fx,
                             side="sell", session_name="london")
        self.assertEqual(res["status"], "triggered")
        self.assertEqual(res["side"], "sell")
        self.assertLess(res["trigger"]["price"], res["opening_range"]["low"])

        doc = entry.entry_doc(res, now_utc)
        c = exit_mod.compute(doc["price"], "or_high", None, "r", Decimal("2"),
                             or_high=doc["opening_range"]["high"], or_low=doc["opening_range"]["low"],
                             p=self.fx, side="sell", symbol="EURUSD")
        self.assertGreater(c["stop"], c["entry"])
        self.assertLess(c["target"], c["entry"])
        pip = market.pip_size(self.fx, "EURUSD")
        self.assertGreater(float(c["risk"] / pip), 0.0)
        flat_by, _ = exit_mod.resolve_flat_by(datetime.date(2026, 11, 26), None, self.cfg,
                                              datetime.time(3, 20), p=self.fx)
        self.assertEqual(flat_by, "16:45")

    def test_idx_short_still_refused(self):
        with self.assertRaises(entry.EntryError) as ctx1:
            entry._opts(argparse.Namespace(side="sell", setup="orb", level=None, min_volume_x=None,
                                           or_minutes=15, interval="5m", session=None), {"market": "idx"})
        self.assertIn("v2 plans longs only", str(ctx1.exception))

        with self.assertRaises(exit_mod.PlanError) as ctx2:
            exit_mod.gather(argparse.Namespace(symbol="BBCA", from_path=None, side="sell", entry=9800,
                                               or_high=9900, or_low=9700, or_minutes=15, setup="orb",
                                               date="2026-11-23", time="09:35 AM", entry_bar=6, interval="5m"),
                            p=self.idx, cfg={"market": "idx"})
        self.assertIn("v2 plans longs only", str(ctx2.exception))

    def test_parse_clock_idx_and_fx(self):
        self.assertEqual(tm_mod.parse_clock("03:20", "entry_time", p=self.fx), 3 * 60 + 20)
        self.assertEqual(tm_mod.parse_clock("3:20", "entry_time", p=self.fx), 3 * 60 + 20)
        self.assertEqual(tm_mod.parse_clock("1:35", "entry_time", p=self.idx), 13 * 60 + 35)
        self.assertEqual(tm_mod.parse_clock("09:45", "entry_time", p=self.idx), 9 * 60 + 45)
        self.assertEqual(tm_mod.parse_clock("03:20", "entry_time", p=self.idx), 3 * 60 + 20)
        with self.assertRaises(tm_mod.TMError) as fx_err:
            tm_mod.parse_clock("bad", "entry_time", p=self.fx)
        self.assertIn("03:20 or 15:55", str(fx_err.exception))
        with self.assertRaises(tm_mod.TMError) as idx_err:
            tm_mod.parse_clock("bad", "entry_time", p=self.idx)
        self.assertIn("10:15 AM or 15:55", str(idx_err.exception))


class FxCliTest(unittest.TestCase):
    def _run_cli(self, skill, script, args, cfg):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
            cmd = [sys.executable, os.path.join(ROOT, "skills", skill, script)] + args
            return subprocess.run(cmd, cwd=d, capture_output=True, text=True)

    def test_exit_cli_fx_sell_plan(self):
        r = self._run_cli(
            "trader-exit", "exit.py",
            ["plan", "--symbol", "EURUSD", "--side", "sell", "--entry", "1.09745",
             "--stop", "price:1.09830", "--target", "2R", "--date", "2026-11-26",
             "--now", "2026-11-26 03:25"],
            {"market": "fx", "allow_short": True},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("EURUSD short", r.stdout)
        self.assertIn("1.09745", r.stdout)
        self.assertIn("1.09830", r.stdout)
        self.assertIn("8.5 pips", r.stdout)
        self.assertIn("17.0 pips", r.stdout)

    def test_exit_cli_fx_example_config(self):
        with open(os.path.join(ROOT, "skills", "trader-budget", "config.fx.example.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
        r = self._run_cli(
            "trader-exit", "exit.py",
            ["plan", "--symbol", "EURUSD", "--side", "sell", "--entry", "1.09745",
             "--stop", "price:1.09830", "--target", "2R", "--date", "2026-11-26",
             "--now", "2026-11-26 03:25"],
            cfg,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("EURUSD short", r.stdout)

    def test_entry_cli_fx_sell_check(self):
        r = self._run_cli(
            "trader-entry", "entry.py",
            ["check", "EURUSD", "--side", "sell", "--session", "london",
             "--offline", EURUSD_GZ, "--now", "2026-11-26 05:00"],
            {"market": "fx", "allow_short": True},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue("TRIGGERED" in r.stdout or "WAITING" in r.stdout, r.stdout)
        self.assertIn("BEFORE you enter", r.stdout)
        self.assertNotIn("BEFORE you buy", r.stdout)

    def test_idx_cli_sell_still_refused(self):
        r = self._run_cli(
            "trader-exit", "exit.py",
            ["plan", "--symbol", "BBCA", "--side", "sell", "--entry", "9800",
             "--stop", "price:9900", "--date", "2026-11-26", "--now", "2026-11-26 10:00"],
            {"market": "idx", "allow_short": True},
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("v2 plans longs only", r.stderr)

    def test_null_time_limits_everywhere(self):
        ch = entry.get_chart("EURUSD=X", "5m", offline=EURUSD_GZ, p=market.load("fx"))
        res = entry.evaluate(
            ch, market.local_to_utc(market.load("fx"), datetime.datetime(2026, 11, 26, 4, 0)),
            setup="orb", or_minutes=15,
            cfg={"market": "fx", "allow_short": True, "no_entries_before": None, "no_entries_after": None},
            side="sell", session_name="london",
        )
        self.assertEqual(res["status"], "triggered")
        self.assertIsNone(res["no_entries_before"])
        self.assertIsNone(res["no_entries_after"])

        flat_by, note = exit_mod.resolve_flat_by(
            datetime.date(2026, 11, 26), None, {"market": "fx", "flat_by": None},
            datetime.time(3, 20), p=market.load("fx"),
        )
        self.assertIsNone(flat_by)
        self.assertEqual(note, "")

        rules = alerts.rules_from_plan(
            {"symbol": "EURUSD", "market": "fx", "side": "sell", "stop": 1.09830, "target": 1.09575, "flat_by": None},
            p=market.load("fx"),
        )
        self.assertEqual([x["type"] for x in rules], ["above", "below"])

        check_mod = load("trader-risk", "check")
        reasons, warns = check_mod.window_check(
            datetime.datetime(2026, 11, 26, 3, 25),
            {"market": "fx", "no_entries_before": None, "no_entries_after": "16:30"},
        )
        self.assertEqual((reasons, warns), ([], []))

    def test_scanner_cli_fx_short_wording(self):
        r = self._run_cli(
            "trader-scanner", "scan.py",
            ["orb", "--session", "london", "--offline", FX_DIR, "--now", "2026-11-26 05:00"],
            {"market": "fx", "allow_short": True},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("closed below the range low", r.stdout)
        self.assertIn("under", r.stdout)
        self.assertIn("short", r.stdout)
        self.assertNotIn("closed above their opening-range high", r.stdout)
        self.assertNotIn("% over", r.stdout)

    def test_timemachine_cli_fx_bare_early_morning_time(self):
        r = self._run_cli(
            "trader-timemachine", "timemachine.py",
            ["run", "--symbol", "EURUSD", "--side", "sell", "--date", "2026-11-26",
             "--entry", "1.09745", "--stop", "1.09995", "--target", "1.09245",
             "--entry-time", "03:20", "--offline", EURUSD_GZ,
             "--now", "2026-11-26 03:25", "--seed", "19"],
            {"market": "fx", "allow_short": True},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("at 3:20 AM", r.stdout)
        self.assertIn("per unit", r.stdout)
        self.assertNotIn("a share", r.stdout)

    def test_timemachine_cli_fx_orb_london_and_newyork(self):
        with open(os.path.join(ROOT, "skills", "trader-budget", "config.fx.example.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
        chains = [
            ("london", "2026-11-26 05:00", "2026-11-26 05:01", "or-high", 3, "03:00"),
            ("newyork", "2026-11-26 12:00", "2026-11-26 12:01", "pct:0.1", 37, "08:00"),
        ]
        for sess, now_e, now_x, stop_arg, want_bar, want_rs in chains:
            with tempfile.TemporaryDirectory() as d:
                os.makedirs(os.path.join(d, "trader"), exist_ok=True)
                with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                    json.dump(cfg, fh)

                def run(skill, script, args):
                    return subprocess.run(
                        [sys.executable, os.path.join(ROOT, "skills", skill, script)] + args,
                        cwd=d, capture_output=True, text=True,
                    )

                r1 = run("trader-entry", "entry.py",
                         ["check", "EURUSD", "--side", "sell", "--session", sess,
                          "--offline", EURUSD_GZ, "--now", now_e, "--write"])
                self.assertEqual(r1.returncode, 0, r1.stderr)
                r2 = run("trader-exit", "exit.py",
                         ["plan", "--from", "trader/entry.json", "--stop", stop_arg,
                          "--target", "2R", "--now", now_x, "--write"])
                self.assertEqual(r2.returncode, 0, r2.stderr)
                with open(os.path.join(d, "trader", "plan.json"), encoding="utf-8") as fh:
                    plan = json.load(fh)
                self.assertEqual(plan["entry_bar"], want_bar)
                self.assertEqual(plan.get("range_start"), want_rs)
                r3 = run("trader-timemachine", "timemachine.py",
                         ["run", "--plan", "trader/plan.json", "--offline", EURUSD_GZ,
                          "--now", now_x, "--seed", "19"])
                self.assertEqual(r3.returncode, 0, r3.stderr)
                self.assertIn("10,000 replays", r3.stdout)
                self.assertIn("History:", r3.stdout)
                r4 = run("trader-timemachine", "timemachine.py",
                         ["run", "--plan", "trader/plan.json", "--offline", EURUSD_GZ,
                          "--now", now_x, "--seed", "19"])
                self.assertEqual(r4.returncode, 0, r4.stderr)
                self.assertEqual(r3.stdout, r4.stdout)

    def test_range_fx_long_short_and_rollover(self):
        # 1. Mid-session long range trigger on 2026-11-26 08:05 ET (07:55 bar closes 08:00)
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "allow_short": True}, fh)
            r_scan = subprocess.run(
                [sys.executable, os.path.join(ROOT, "skills", "trader-scanner", "scan.py"),
                 "range", "--symbols", "EURUSD", "--offline", FX_DIR, "--now", "2026-11-26 08:05"],
                cwd=d, capture_output=True, text=True,
            )
            self.assertEqual(r_scan.returncode, 0, r_scan.stderr)
            with open(os.path.join(d, "trader", "watchlist.json"), encoding="utf-8") as fh:
                wl = json.load(fh)
            self.assertEqual(wl["mode"], "range")
            self.assertEqual(len(wl["hits"]), 1)
            h = wl["hits"][0]
            self.assertEqual(h["side"], "buy")
            self.assertEqual(h["base_bars"], 12)
            self.assertAlmostEqual(h["base_high"], 1.09794, places=5)
            self.assertAlmostEqual(h["base_low"], 1.09709, places=5)

            r_ent = subprocess.run(
                [sys.executable, os.path.join(ROOT, "skills", "trader-entry", "entry.py"),
                 "check", "EURUSD", "--setup", "range", "--offline", EURUSD_GZ, "--now", "2026-11-26 08:05", "--write"],
                cwd=d, capture_output=True, text=True,
            )
            self.assertEqual(r_ent.returncode, 0, r_ent.stderr)
            with open(os.path.join(d, "trader", "entry.json"), encoding="utf-8") as fh:
                ed = json.load(fh)
            self.assertEqual(ed["setup"], "range")
            self.assertEqual(ed["status"], "triggered")
            self.assertEqual(ed["base_bars"], 12)
            self.assertAlmostEqual(ed["base_high"], 1.09794, places=5)
            self.assertAlmostEqual(ed["base_low"], 1.09709, places=5)

        # 2. Short range trigger on 2026-11-26 10:00 ET (09:50 bar closes 09:55)
        r_short = self._run_cli(
            "trader-entry", "entry.py",
            ["check", "EURUSD", "--setup", "range", "--side", "sell",
             "--offline", EURUSD_GZ, "--now", "2026-11-26 10:00", "--json"],
            {"market": "fx", "allow_short": True},
        )
        self.assertEqual(r_short.returncode, 0, r_short.stderr)
        ds = json.loads(r_short.stdout)
        self.assertEqual(ds["status"], "triggered")
        self.assertEqual(ds["side"], "sell")
        self.assertEqual(ds["trigger"]["bar_start"], "09:50")

        # 3. Base across 17:00 ET rollover is refused (17:30 ET has only 6 bars, < 12)
        r_roll = self._run_cli(
            "trader-entry", "entry.py",
            ["check", "EURUSD", "--setup", "range", "--offline", EURUSD_GZ, "--now", "2026-11-26 17:30", "--json"],
            {"market": "fx", "allow_short": True},
        )
        self.assertEqual(r_roll.returncode, 1)
        dr = json.loads(r_roll.stdout)
        self.assertEqual(dr["status"], "waiting")
        self.assertEqual(dr["phase"], "forming")

    def test_range_stale_after_30_minutes(self):
        # Same EURUSD 07:55 bar (closes 08:00 ET) checked 30 min later at 08:30 ET -> stale (exit 1)
        r_ent = self._run_cli(
            "trader-entry", "entry.py",
            ["check", "EURUSD", "--setup", "range", "--offline", EURUSD_GZ, "--now", "2026-11-26 08:30"],
            {"market": "fx", "allow_short": True},
        )
        self.assertEqual(r_ent.returncode, 1)
        self.assertIn("triggered 30 min ago", r_ent.stdout)
        self.assertIn("Stale (older than 15 min: price has moved, do not chase)", r_ent.stdout)

        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "allow_short": True}, fh)
            r_scan = subprocess.run(
                [sys.executable, os.path.join(ROOT, "skills", "trader-scanner", "scan.py"),
                 "range", "--symbols", "EURUSD", "--offline", FX_DIR, "--now", "2026-11-26 08:30"],
                cwd=d, capture_output=True, text=True,
            )
            self.assertEqual(r_scan.returncode, 0, r_scan.stderr)
            self.assertIn("Stale (older than 15 min: price has moved, do not chase)", r_scan.stdout)
            self.assertIn("triggered 30 min ago", r_scan.stdout)
            with open(os.path.join(d, "trader", "watchlist.json"), encoding="utf-8") as fh:
                wl = json.load(fh)
            self.assertEqual(wl["hits"][0]["minutes_since"], 30)
            self.assertFalse(wl["hits"][0]["fresh"])


class FxPipelineTest(unittest.TestCase):
    def setUp(self):
        self.fx = market.load("fx")
        with open(os.path.join(ROOT, "skills", "trader-budget", "config.fx.example.json"), encoding="utf-8") as fh:
            self.cfg = json.load(fh)

    def test_pip_values_and_missing_usdidr(self):
        from decimal import Decimal
        self.assertEqual(market.pip_value(self.fx, "EURUSD", 1.08350, "IDR", 16000), Decimal("160000"))
        self.assertEqual(market.pip_value(self.fx, "USDJPY", 150.000, "IDR", 16000),
                         Decimal("1000") / Decimal("150") * Decimal("16000"))
        self.assertEqual(market.pip_value(self.fx, "USDCAD", 1.40000, "IDR", 16000),
                         Decimal("10") / Decimal("1.4") * Decimal("16000"))
        self.assertEqual(market.pip_value(self.fx, "USDIDR", 16000.0, "IDR"), Decimal("100000"))
        with self.assertRaises(ValueError) as ctx:
            market.pip_value(self.fx, "EURUSD", 1.08350, "IDR", None)
        self.assertIn("need a USDIDR quote", str(ctx.exception))

    def test_lot_sizing_idr_and_usd_and_below_min(self):
        # EURUSD IDR: 500,000 / ((25 + 1) * 160,000) = 0.1201 -> 0.12 lot
        plan_eu = {"market": "fx", "symbol": "EURUSD", "side": "sell", "date": "2026-11-26",
                   "entry": 1.08350, "stop": 1.08600, "target": 1.07850, "setup": "orb"}
        s_eu = size_mod.size_trade(plan_eu, dict(self.cfg, budget=25000000), usdidr=16000)
        self.assertEqual(s_eu["lots"], 0.12)
        self.assertEqual(s_eu["max_loss"], 499200.0)

        # USDJPY IDR: 500,000 / ((25 + 1) * (1000/150 * 16000)) = 0.1802 -> 0.18 lot
        plan_jy = {"market": "fx", "symbol": "USDJPY", "side": "buy", "date": "2026-11-26",
                   "entry": 150.000, "stop": 149.750, "target": 150.500, "setup": "orb"}
        s_jy = size_mod.size_trade(plan_jy, dict(self.cfg, budget=30000000), usdidr=16000)
        self.assertEqual(s_jy["lots"], 0.18)

        # EURUSD USD account: $50 / ((25 + 1) * $10) = 0.1923 -> 0.19 lot
        cfg_usd = dict(self.cfg, account_currency="USD", budget=3000, max_loss_per_trade=50)
        s_usd = size_mod.size_trade(plan_eu, cfg_usd)
        self.assertEqual(s_usd["lots"], 0.19)

        # Below 0.01 lot -> refusal
        cfg_tiny = dict(self.cfg, max_loss_per_trade=10000)
        s_tiny = size_mod.size_trade(plan_eu, cfg_tiny, usdidr=16000)
        self.assertEqual(s_tiny["lots"], 0.0)
        self.assertIsNotNone(s_tiny["refusal"])

    def _fx_order(self, qty="0.12", stop="1.08600", side="sell", entry=1.08350, target="1.07850"):
        o = {"symbol": "EURUSD", "side": side, "qty": qty, "type": "market", "time_in_force": "day",
             "market": "fx", "order_class": "bracket", "take_profit_limit_price": target,
             "plan": {"entry": entry, "stop": float(stop) if stop else None, "target": float(target),
                      "stop_pips": 25.0, "target_pips": 50.0, "spread_pips": 1.0, "account_currency": "IDR"}}
        if stop is not None:
            o["stop_loss_stop_price"] = stop
        return o

    def test_risk_fx_every_block_reason(self):
        now_open = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 26, 10, 0))
        # 1. No stop
        r1 = check_mod.check([self._fx_order(stop=None)], self.cfg, now=now_open, usdidr=16000)
        self.assertTrue(any("stop:" in x for x in r1["results"][0]["reasons"]))
        # 2. Max loss incl. spread over limit (0.13 lot -> 540,800 > 500,000)
        r2 = check_mod.check([self._fx_order(qty="0.13")], self.cfg, now=now_open, usdidr=16000)
        self.assertTrue(any("loss:" in x for x in r2["results"][0]["reasons"]))
        # 3. Lots above max_lots
        r3 = check_mod.check([self._fx_order(qty="1.50")], self.cfg, now=now_open, usdidr=16000)
        self.assertTrue(any("lots:" in x for x in r3["results"][0]["reasons"]))
        # 4. Effective leverage above max_leverage (0.12 lot = 208M > 10 * 20M = 200M)
        r4 = check_mod.check([self._fx_order(qty="0.12")], self.cfg, now=now_open, usdidr=16000)
        self.assertTrue(any("leverage:" in x for x in r4["results"][0]["reasons"]))
        # 5. After no_entries_after (16:31 ET)
        now_late = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 26, 16, 31))
        r5 = check_mod.check([self._fx_order(qty="0.05")], self.cfg, now=now_late, usdidr=16000)
        self.assertTrue(any("window:" in x for x in r5["results"][0]["reasons"]))
        # 6. Market closed (Saturday)
        now_sat = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 28, 12, 0))
        r6 = check_mod.check([self._fx_order(qty="0.05")], self.cfg, now=now_sat, usdidr=16000)
        self.assertTrue(any("window:" in x for x in r6["results"][0]["reasons"]))
        # 7. Short disallowed
        r7 = check_mod.check([self._fx_order(qty="0.05")], dict(self.cfg, allow_short=False), now=now_open, usdidr=16000)
        self.assertTrue(any("short:" in x for x in r7["results"][0]["reasons"]))
        # 8. Margin disallowed
        r8 = check_mod.check([self._fx_order(qty="0.05")], dict(self.cfg, allow_margin=False), now=now_open, usdidr=16000)
        self.assertTrue(any("margin:" in x for x in r8["results"][0]["reasons"]))
        # 9. Missing USDIDR
        r9 = check_mod.check([self._fx_order(qty="0.05")], self.cfg, now=now_open)
        self.assertTrue(any("need a USDIDR quote" in x for x in r9["results"][0]["reasons"]))

    def test_fx_ticket_and_parse_yes(self):
        o = self._fx_order(qty="0.12")
        o["plan"]["max_loss"] = 499200.0
        txt = ticket_mod.plain(o, p=self.fx, cfg=self.cfg)
        self.assertIn("SELL 0.12 lot EURUSD at 1.08350, stop 1.08600 (25 pips), target 1.07850 (50 pips)", txt)
        self.assertIn("Enter it on your broker platform yourself.", txt)
        self.assertTrue(ticket_mod.parse_yes("yes", o, p=self.fx, cfg=self.cfg)[0])
        self.assertTrue(ticket_mod.parse_yes("yes 0.12 lot", o, p=self.fx, cfg=self.cfg)[0])
        ok, why = ticket_mod.parse_yes("yes GBPUSD", o, p=self.fx, cfg=self.cfg)
        self.assertFalse(ok)
        self.assertIn("GBPUSD", why)

    def test_fx_cli_end_to_end_flow(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            cfg = dict(self.cfg, budget=25000000)
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
            with open(os.path.join(d, "trader", "prices.json"), "w", encoding="utf-8") as fh:
                json.dump({"as_of": "2026-11-26T15:00:00Z", "prices": {"USDIDR": 16000}}, fh)
            plan = {"market": "fx", "symbol": "EURUSD", "side": "sell", "date": "2026-11-26",
                    "entry": 1.08350, "stop": 1.08600, "target": 1.07850, "setup": "orb"}
            with open(os.path.join(d, "trader", "plan.json"), "w", encoding="utf-8") as fh:
                json.dump(plan, fh)

            def run(skill, script, args):
                return subprocess.run([sys.executable, os.path.join(ROOT, "skills", skill, script)] + args,
                                      cwd=d, capture_output=True, text=True)

            r_sz = run("trader-budget", "size.py", ["--now", "2026-11-26 10:00", "--write"])
            self.assertEqual(r_sz.returncode, 0, r_sz.stderr)
            r_rk = run("trader-risk", "check.py", ["--now", "2026-11-26 10:00"])
            self.assertEqual(r_rk.returncode, 0, r_rk.stderr)
            r_sh = run("trader-broker", "ticket.py", ["show", "--now", "2026-11-26 10:00"])
            self.assertEqual(r_sh.returncode, 0, r_sh.stderr)
            self.assertIn("SELL 0.12 lot EURUSD", r_sh.stdout)
            r_ap = run("trader-broker", "ticket.py", ["approve", "--index", "1", "--reply", "yes 0.12 lot", "--now", "2026-11-26 10:00"])
            self.assertEqual(r_ap.returncode, 0, r_ap.stderr)
            r_f1 = run("trader-broker", "ticket.py", ["fill", "--symbol", "EURUSD", "--side", "sell", "--qty", "0.12", "--price", "1.08350", "--now", "2026-11-26 10:00"])
            self.assertEqual(r_f1.returncode, 0, r_f1.stderr)
            with open(os.path.join(d, "trader", "portfolio.json"), encoding="utf-8") as fh:
                pf1 = json.load(fh)
            self.assertEqual(pf1["cash"], 25000000.0)
            # Close 50 pips in profit minus 1 pip spread = 49 pips * 160,000 * 0.12 = +940,800 IDR
            r_f2 = run("trader-broker", "ticket.py", ["fill", "--symbol", "EURUSD", "--side", "buy", "--qty", "0.12", "--price", "1.07850", "--now", "2026-11-26 11:00"])
            self.assertEqual(r_f2.returncode, 0, r_f2.stderr)
            with open(os.path.join(d, "trader", "portfolio.json"), encoding="utf-8") as fh:
                pf2 = json.load(fh)
            self.assertEqual(pf2["cash"], 25940800.0)
            self.assertEqual(pf2["positions"], [])

    def test_fx_timemachine_24h_short_reproducible(self):
        with gzip.open(EURUSD_GZ, "rt", encoding="utf-8") as fh:
            text = fh.read()
        now_utc = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 26, 17, 0))
        plan = tm_mod.normalize_plan({
            "market": "fx", "symbol": "EURUSD", "side": "sell", "date": "2026-11-26",
            "entry": 1.05500, "stop": 1.05750, "target": 1.05000, "entry_time": "03:20 AM",
            "setup": "orb", "opening_range": {"minutes": 15}, "flat_by": "16:45",
        }, p=self.fx)
        doc1 = tm_mod.time_machine(text, plan, now_utc, replays=200, seed=19, p=self.fx)
        doc2 = tm_mod.time_machine(text, plan, now_utc, replays=200, seed=19, p=self.fx)
        self.assertEqual(doc1["mc"], doc2["mc"])
        self.assertEqual(doc1["mc"]["until"], "16:45")
        self.assertNotIn("ar_band", doc1["mc"])
        self.assertEqual(tm_mod.slot_map(self.fx, "2026-11-26")["total"], 288)
        self.assertEqual(tm_mod.slot_map(self.fx, "2026-11-28")["total"], 0)

    def test_fx_timemachine_range_start_mismatch_and_history_session(self):
        with self.assertRaises(tm_mod.TMError) as ctx:
            tm_mod.normalize_plan({
                "market": "fx", "symbol": "EURUSD", "side": "sell", "date": "2026-11-26",
                "entry": 1.09745, "stop": 1.09995, "target": 1.09245,
                "entry_time": "3:20 AM", "entry_bar": 4, "range_start": "03:00",
                "setup": "orb", "opening_range": {"minutes": 15},
            }, p=self.fx)
        self.assertIn("entry_bar 4 from the London open 03:00 = 03:20 bar, entry_time 3:20 AM", str(ctx.exception))

        with gzip.open(EURUSD_GZ, "rt", encoding="utf-8") as fh:
            text = fh.read()
        now_utc = market.local_to_utc(self.fx, datetime.datetime(2026, 11, 26, 17, 0))
        plan_orb = tm_mod.normalize_plan({
            "market": "fx", "symbol": "EURUSD", "side": "sell", "date": "2026-11-26",
            "entry": 1.09745, "stop": 1.09995, "target": 1.09245,
            "entry_time": "3:20 AM", "entry_bar": 3, "range_start": "03:00",
            "setup": "orb", "opening_range": {"minutes": 15}, "flat_by": "16:45",
        }, p=self.fx)
        doc_orb = tm_mod.time_machine(text, plan_orb, now_utc, replays=50, seed=19, p=self.fx)
        self.assertEqual(doc_orb["history"]["rule"].get("orb_session"), "london")
        for tr in doc_orb["history"]["trades"]:
            open_dt = market.orb_session_open(self.fx, "london", datetime.date.fromisoformat(tr["date"]))
            earliest_min = open_dt.hour * 60 + open_dt.minute + 20
            tm_min = tm_mod.parse_clock(tr["time"], "t", p=self.fx)
            self.assertGreaterEqual(tm_min, earliest_min)

    def test_fx_exit_range_and_atr_stops(self):
        def _cli(script, args, cwd):
            return subprocess.run([sys.executable, os.path.join(ROOT, script)] + args, cwd=cwd, capture_output=True, text=True)
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "config.json")
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "paper": True, "allow_short": True}, fh)
            # USDJPY atr:1.5 with 3 decimals
            usdjpy_gz = os.path.join(FX_DIR, "USDJPY=X-5m-60d-2026-11-27.json.gz")
            r_jpy = _cli(
                "skills/trader-exit/exit.py",
                ["plan", "--config", cfg, "--symbol", "USDJPY", "--entry", "151.500",
                 "--stop", "atr:1.5", "--offline", usdjpy_gz, "--date", "2026-11-26",
                 "--time", "03:30", "--now", "2026-11-26 03:30", "--json"],
                cwd=d,
            )
            self.assertEqual(r_jpy.returncode, 0, r_jpy.stderr)
            plan_jpy = json.loads(r_jpy.stdout)
            self.assertEqual(plan_jpy["stop_rule"], "atr")
            self.assertEqual(plan_jpy["atr_bars"], 14)
            self.assertEqual(plan_jpy["atr_mult"], 1.5)
            self.assertEqual(round(plan_jpy["stop"], 3), plan_jpy["stop"])
            self.assertEqual(round(plan_jpy["target"], 3), plan_jpy["target"])

            # FX ATR with < 14 bars today emits warning
            r_early = _cli(
                "skills/trader-exit/exit.py",
                ["plan", "--config", cfg, "--symbol", "USDJPY", "--entry", "151.500",
                 "--stop", "atr:5", "--offline", usdjpy_gz, "--date", "2026-11-26",
                 "--entry-bar", "3", "--now", "2026-11-26 17:20", "--json"],
                cwd=d,
            )
            self.assertEqual(r_early.returncode, 0, r_early.stderr)
            plan_early = json.loads(r_early.stdout)
            self.assertLess(plan_early["atr_bars"], 14)
            self.assertTrue(any("fewer than 14" in w and "consider range-low/high" in w for w in plan_early["warnings"]))

            # range-low, range-high, range-mid, and defaults
            entry_path = os.path.join(d, "entry.json")
            with open(entry_path, "w", encoding="utf-8") as fh:
                json.dump({
                    "symbol": "EURUSD", "side": "buy", "setup": "range", "status": "triggered",
                    "date": "2026-11-26", "time": "10:30 AM", "bar_index": 209,
                    "price": 1.05700, "base_high": 1.05680, "base_low": 1.05500, "base_bars": 12,
                }, fh)
            r_def_buy = _cli("skills/trader-exit/exit.py", ["plan", "--config", cfg, "--from", entry_path, "--now", "2026-11-26 10:30", "--json"], cwd=d)
            self.assertEqual(r_def_buy.returncode, 0, r_def_buy.stderr)
            p_buy = json.loads(r_def_buy.stdout)
            self.assertEqual(p_buy["stop_rule"], "range_low")
            self.assertEqual(p_buy["stop"], 1.055)

            r_mid = _cli("skills/trader-exit/exit.py", ["plan", "--config", cfg, "--from", entry_path, "--stop", "range-mid", "--now", "2026-11-26 10:30", "--json"], cwd=d)
            self.assertEqual(r_mid.returncode, 0, r_mid.stderr)
            self.assertEqual(json.loads(r_mid.stdout)["stop"], 1.0559)

            with open(entry_path, "w", encoding="utf-8") as fh:
                json.dump({
                    "symbol": "EURUSD", "side": "sell", "setup": "range", "status": "triggered",
                    "date": "2026-11-26", "time": "10:30 AM", "bar_index": 209,
                    "price": 1.05480, "base_high": 1.05680, "base_low": 1.05500, "base_bars": 12,
                }, fh)
            r_def_sell = _cli("skills/trader-exit/exit.py", ["plan", "--config", cfg, "--from", entry_path, "--now", "2026-11-26 10:30", "--json"], cwd=d)
            self.assertEqual(r_def_sell.returncode, 0, r_def_sell.stderr)
            p_sell = json.loads(r_def_sell.stdout)
            self.assertEqual(p_sell["stop_rule"], "range_high")
            self.assertEqual(p_sell["stop"], 1.0568)

    def test_fx_range_fresh_chain_and_timemachine(self):
        def _cli(script, args, cwd):
            return subprocess.run([sys.executable, os.path.join(ROOT, script)] + args, cwd=cwd, capture_output=True, text=True)
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            cfg = os.path.join(d, "trader", "config.json")
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "paper": True, "allow_short": True}, fh)
            r_ent = _cli(
                "skills/trader-entry/entry.py",
                ["check", "EURUSD", "--setup", "range", "--side", "sell", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30", "--write"],
                cwd=d,
            )
            self.assertEqual(r_ent.returncode, 0, r_ent.stdout + r_ent.stderr)
            with open(os.path.join(d, "trader", "entry.json"), encoding="utf-8") as fh:
                edoc = json.load(fh)
            self.assertEqual(edoc["status"], "triggered")
            self.assertEqual(edoc["minutes_since"], 0)
            self.assertEqual(edoc["side"], "sell")

            r_ex = _cli(
                "skills/trader-exit/exit.py",
                ["plan", "--config", cfg, "--from", "trader/entry.json", "--now", "2026-11-26 10:30", "--write"],
                cwd=d,
            )
            self.assertEqual(r_ex.returncode, 0, r_ex.stderr)
            self.assertIn("pips", r_ex.stdout)
            with open(os.path.join(d, "trader", "plan.json"), encoding="utf-8") as fh:
                pdoc = json.load(fh)
            self.assertEqual(pdoc["stop_rule"], "range_high")
            self.assertEqual(pdoc["stop"], pdoc["base_high"])

            tm_args = ["run", "--plan", "trader/plan.json", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30", "--seed", "19"]
            r_tm1 = _cli("skills/trader-timemachine/timemachine.py", tm_args, cwd=d)
            r_tm2 = _cli("skills/trader-timemachine/timemachine.py", tm_args, cwd=d)
            self.assertEqual(r_tm1.returncode, 0, r_tm1.stderr)
            self.assertEqual(r_tm1.stdout, r_tm2.stdout)
            self.assertIn("History:", r_tm1.stdout)
            self.assertIn("12-bar range", r_tm1.stdout)
            self.assertIn("pips beyond the base low", r_ent.stdout)
            self.assertNotIn("+0.00%", r_ent.stdout)
            r_tm_atr = _cli("skills/trader-timemachine/timemachine.py", tm_args + ["--setup", "range", "--stop-rule", "atr"], cwd=d)
            self.assertEqual(r_tm_atr.returncode, 0, r_tm_atr.stderr)
            self.assertIn("History:", r_tm_atr.stdout)

    def test_fx_range_stale_stops_at_exit_and_scan_pips(self):
        def _cli(script, args, cwd):
            return subprocess.run([sys.executable, os.path.join(ROOT, script)] + args, cwd=cwd, capture_output=True, text=True)
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            cfg = os.path.join(d, "trader", "config.json")
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "paper": True, "allow_short": True}, fh)
            r_ent = _cli(
                "skills/trader-entry/entry.py",
                ["check", "EURUSD", "--setup", "range", "--side", "buy", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30", "--write"],
                cwd=d,
            )
            self.assertEqual(r_ent.returncode, 1)
            self.assertIn("STALE", r_ent.stdout)
            self.assertIn("pips beyond the base high", r_ent.stdout)
            self.assertNotIn("Next: set the stop", r_ent.stdout)

            r_ex = _cli(
                "skills/trader-exit/exit.py",
                ["plan", "--config", cfg, "--from", "trader/entry.json", "--now", "2026-11-26 10:30"],
                cwd=d,
            )
            self.assertEqual(r_ex.returncode, 1)
            self.assertIn("this trigger is 85 min old; run /trader-entry again or give --entry yourself", r_ex.stderr)

            r_scan = _cli(
                "skills/trader-scanner/scan.py",
                ["range", "--offline", FX_DIR, "--now", "2026-11-26 10:30", "--no-write"],
                cwd=d,
            )
            self.assertEqual(r_scan.returncode, 0, r_scan.stderr)
            self.assertIn("pips beyond the base", r_scan.stdout)
            self.assertNotIn("+0.00%", r_scan.stdout)

    def test_fx_entry_auto_side_picks_most_recent_and_handles_tie(self):
        def _cli(args, cwd):
            return subprocess.run(
                [sys.executable, os.path.join(ROOT, "skills", "trader-entry", "entry.py")] + args,
                cwd=cwd, capture_output=True, text=True,
            )
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "paper": True, "allow_short": True}, fh)

            # Without --side at 2026-11-26 10:30 ET: picks fresh SELL over stale BUY
            r_auto = _cli(["check", "EURUSD", "--setup", "range", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30", "--write"], d)
            self.assertEqual(r_auto.returncode, 0, r_auto.stdout + r_auto.stderr)
            self.assertIn("Side: sell (most recent trigger; pass --side to force one side)", r_auto.stdout)
            self.assertIn("TRIGGERED", r_auto.stdout)
            with open(os.path.join(d, "trader", "entry.json"), encoding="utf-8") as fh:
                ed = json.load(fh)
            self.assertEqual(ed["side"], "sell")
            self.assertEqual(ed["status"], "triggered")

            # Explicit --side buy still reports stale BUY without Side: line
            r_buy = _cli(["check", "EURUSD", "--setup", "range", "--side", "buy", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30"], d)
            self.assertEqual(r_buy.returncode, 1)
            self.assertIn("STALE", r_buy.stdout)
            self.assertNotIn("Side:", r_buy.stdout)

            # Neither side triggered (waiting at 17:30 rollover)
            r_wait = _cli(["check", "EURUSD", "--setup", "range", "--offline", EURUSD_GZ, "--now", "2026-11-26 17:30"], d)
            self.assertEqual(r_wait.returncode, 1)
            self.assertIn("RANGE FORMING", r_wait.stdout)

            # watchlist uses each hit's recorded side, not auto
            fx_sub = os.path.join(d, "fx")
            os.makedirs(fx_sub, exist_ok=True)
            with gzip.open(EURUSD_GZ, "rb") as src, open(os.path.join(fx_sub, "EURUSD.json"), "wb") as dst:
                dst.write(src.read())
            wl_path = os.path.join(d, "trader", "watchlist.json")
            with open(wl_path, "w", encoding="utf-8") as fh:
                json.dump({"hits": [{"symbol": "EURUSD", "side": "buy"}]}, fh)
            r_wl = _cli(["watchlist", "--setup", "range", "--offline", fx_sub, "--now", "2026-11-26 10:30"], d)
            self.assertEqual(r_wl.returncode, 1)
            self.assertIn("stale", r_wl.stdout)

        # Synthetic same-bar tie: picks neither and asks for --side
        fx = market.load("fx")
        cfg = {"market": "fx", "allow_short": True}
        day = datetime.date(2026, 11, 26)
        open_dt = market.orb_session_open(fx, "london", day)
        bars = []
        for i in range(4):
            t = int(market.local_to_utc(fx, open_dt + datetime.timedelta(minutes=5 * i)).replace(tzinfo=datetime.timezone.utc).timestamp())
            if i < 3:
                bars.append({"t": t, "o": 1.1000, "h": 1.1010, "l": 1.0990, "c": 1.1000, "v": 100})
            else:
                # Bar 3 closes above 1.1010? No, a single bar can't close both above and below;
                # use level or test evaluate(..., side="auto") tie-breaking directly?
                # Wait: in ORB, a bar can't close > high AND < low simultaneously, so test tie via monkeypatch or level?
                bars.append({"t": t, "o": 1.1000, "h": 1.1020, "l": 1.0980, "c": 1.1015, "v": 100})
        now_u = market.local_to_utc(fx, open_dt + datetime.timedelta(minutes=20))
        res_tie = entry.evaluate({"symbol": "EURUSD", "bars": bars}, now_u, setup="orb", cfg=cfg, p=fx, side="auto", session_name="london")
        self.assertEqual(res_tie["side"], "buy")  # only buy triggered

        # Direct same-bar tie in describe() prints both sides and asks for --side
        tie_res = dict(res_tie, status="waiting", trigger=None,
                       side_tie={"buy": "the 03:15 bar closed above the range high",
                                 "sell": "the 03:15 bar closed below the range low"})
        tie_txt = "\n".join(entry.describe(tie_res))
        self.assertIn("TRIGGERED TIE", tie_txt)
        self.assertIn("pass --side buy or --side sell", tie_txt)
        self.assertIn("buy:", tie_txt)
        self.assertIn("sell:", tie_txt)

    def test_fx_timemachine_keeps_late_start_mondays_and_none_safe(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            with open(os.path.join(ROOT, "skills", "trader-budget", "config.fx.example.json"), encoding="utf-8") as fh:
                cfg = json.load(fh)
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)

            def run(skill, script, args):
                return subprocess.run(
                    [sys.executable, os.path.join(ROOT, "skills", skill, script)] + args,
                    cwd=d, capture_output=True, text=True,
                )

            # (a) London ORB
            r1 = run("trader-entry", "entry.py", ["check", "EURUSD", "--side", "sell", "--session", "london", "--offline", EURUSD_GZ, "--now", "2026-11-26 05:00", "--write"])
            self.assertEqual(r1.returncode, 0, r1.stderr)
            r2 = run("trader-exit", "exit.py", ["plan", "--from", "trader/entry.json", "--stop", "or-high", "--target", "2R", "--now", "2026-11-26 05:01", "--write"])
            self.assertEqual(r2.returncode, 0, r2.stderr)
            tm_orb1 = run("trader-timemachine", "timemachine.py", ["run", "--plan", "trader/plan.json", "--offline", EURUSD_GZ, "--now", "2026-11-26 05:01", "--seed", "19"])
            tm_orb2 = run("trader-timemachine", "timemachine.py", ["run", "--plan", "trader/plan.json", "--offline", EURUSD_GZ, "--now", "2026-11-26 05:01", "--seed", "19"])
            self.assertEqual(tm_orb1.returncode, 0, tm_orb1.stderr)
            self.assertEqual(tm_orb1.stdout, tm_orb2.stdout)
            self.assertIn("Left out 4 short session(s)", tm_orb1.stdout)
            for gap_day in ("2026-10-15", "2026-11-05", "2026-11-18", "2026-11-23"):
                self.assertIn(gap_day, tm_orb1.stdout)
            self.assertIn("economic data releases, central bank news and spread spikes", tm_orb1.stdout)
            self.assertNotIn("earnings, news and halts", tm_orb1.stdout)
            self.assertIn("Based on 54 full sessions.", tm_orb1.stdout)
            self.assertNotIn("Fewer than 20", tm_orb1.stdout)

            # (b) --setup range plan + (c) atr:1.5 stop plan, JSON safety check
            def _check_json_safe(tm_args):
                j1 = run("trader-timemachine", "timemachine.py", tm_args + ["--json"])
                j2 = run("trader-timemachine", "timemachine.py", tm_args + ["--json"])
                self.assertEqual(j1.returncode, 0, j1.stderr)
                self.assertEqual(j1.stdout, j2.stdout)
                doc = json.loads(j1.stdout)
                for k_num in ("median_close", "p5_close", "p95_close"):
                    v = doc["mc"][k_num]
                    self.assertTrue(isinstance(v, (int, float)) and v > 0 and v == v, (k_num, v))
                for row in doc["mc"]["bands"]:
                    self.assertTrue(all(isinstance(x, (int, float)) and x > 0 and x == x for x in row))
                for tr in doc["history"]["trades"]:
                    for fld in ("entry", "stop", "target"):
                        self.assertTrue(isinstance(tr[fld], (int, float)) and tr[fld] > 0 and tr[fld] == tr[fld], (fld, tr))

            _check_json_safe(["run", "--plan", "trader/plan.json", "--offline", EURUSD_GZ, "--now", "2026-11-26 05:01", "--seed", "19"])
            r_ent_rng = run("trader-entry", "entry.py", ["check", "EURUSD", "--setup", "range", "--side", "sell", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30", "--write"])
            self.assertEqual(r_ent_rng.returncode, 0, r_ent_rng.stderr)
            r_ex_rng = run("trader-exit", "exit.py", ["plan", "--from", "trader/entry.json", "--now", "2026-11-26 10:30", "--write"])
            self.assertEqual(r_ex_rng.returncode, 0, r_ex_rng.stderr)
            _check_json_safe(["run", "--plan", "trader/plan.json", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30", "--seed", "19"])
            r_ex_atr = run("trader-exit", "exit.py", ["plan", "--from", "trader/entry.json", "--stop", "atr:3", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30", "--write"])
            self.assertEqual(r_ex_atr.returncode, 0, r_ex_atr.stderr)
            _check_json_safe(["run", "--plan", "trader/plan.json", "--offline", EURUSD_GZ, "--now", "2026-11-26 10:30", "--seed", "19"])

        # Forex report with < 20 sessions still prints Fewer than 20
        fx = market.load("fx")
        small_doc = {
            "plan": {"market": "fx", "symbol": "EURUSD", "side": "sell", "date": "2026-11-26",
                     "entry": 1.09745, "stop": 1.09995, "target": 1.09245, "entry_time": "3:20 AM",
                     "entry_bar": 3, "target_r": 2.0, "risk_per_share": 0.0025},
            "mc": {"until": "16:45", "replays": 100, "bars_left": 10, "seed": 19, "window": 2,
                   "pool_sessions": 12, "pool_from": "2026-11-01", "pool_to": "2026-11-25",
                   "p_target": 0.3, "p_stop": 0.5, "p_neither": 0.2, "p_green": 0.4,
                   "median_close": 1.097, "p5_close": 1.092, "p95_close": 1.101,
                   "avg_R": -0.1, "r_at_target": 2.0},
            "history": {"sessions": 12, "triggered": 0, "rule": None, "note": "skipped."},
            "verdict": "Close to break-even.",
            "verdict_notes": [],
            "warnings": [],
            "data": {"short_sessions_left_out": []},
            "note": "A simulation built from EURUSD's own last 12 full sessions.",
        }
        rep_small = "\n".join(tm_mod.report(small_doc))
        self.assertIn("Fewer than 20 full sessions means no verdict.", rep_small)

    def test_orb_and_range_wait_for_pending_bar(self):
        fx = market.load("fx")
        cfg = {"market": "fx", "allow_short": True}
        day = datetime.date(2026, 11, 26)
        open_dt = market.orb_session_open(fx, "london", day)

        def _utc_ts(local_dt):
            return int(market.local_to_utc(fx, local_dt).replace(tzinfo=datetime.timezone.utc).timestamp())

        # 3 ORB bars (03:00, 03:05, 03:10 ET); 3rd bar has highest high (1.07250)
        bars = [
            {"t": _utc_ts(open_dt), "o": 1.0715, "h": 1.0720, "l": 1.0710, "c": 1.0718, "v": 100},
            {"t": _utc_ts(open_dt + datetime.timedelta(minutes=5)), "o": 1.0718, "h": 1.0721, "l": 1.0712, "c": 1.07193, "v": 100},
            {"t": _utc_ts(open_dt + datetime.timedelta(minutes=10)), "o": 1.0719, "h": 1.0725, "l": 1.0714, "c": 1.0722, "v": 100},
        ]
        # Yahoo's last trade is 03:14:40 ET, before 03:15:00 bar close
        dt_ts = _utc_ts(open_dt + datetime.timedelta(minutes=14, seconds=40))
        ch = {"symbol": "EURUSD", "bars": bars, "data_time": dt_ts}

        # At 03:15:10 ET (before SETTLE=60s): 3rd bar is pending -> waiting/forming, no level
        now_10 = market.local_to_utc(fx, open_dt + datetime.timedelta(minutes=15, seconds=10))
        r1 = entry.evaluate(ch, now_10, setup="orb", or_minutes=15, cfg=cfg, p=fx, side="buy", session_name="london")
        self.assertEqual((r1["status"], r1["phase"]), ("waiting", "forming"))
        self.assertIsNone(r1["level"])
        self.assertFalse(r1["opening_range"]["complete"])
        self.assertEqual(r1["opening_range"]["bars"], 2)
        self.assertIn("range bar 03:10 still pending at Yahoo (2 of 3 closed)", r1["reason"])

        # At 03:16:10 ET (after SETTLE=60s): all 3 bars closed, level uses 3-bar high 1.0725
        now_70 = market.local_to_utc(fx, open_dt + datetime.timedelta(minutes=16, seconds=10))
        r2 = entry.evaluate(ch, now_70, setup="orb", or_minutes=15, cfg=cfg, p=fx, side="buy", session_name="london")
        self.assertEqual(r2["opening_range"]["bars"], 3)
        self.assertTrue(r2["opening_range"]["complete"])
        self.assertEqual(r2["level"], 1.0725)

        # Range setup (base_bars=6): 6th bar pending at base_end + 10s -> waiting/forming, no level
        sess_open = market.trading_day_window(fx, day)[0][0]
        rbars = [
            {"t": _utc_ts(sess_open + datetime.timedelta(minutes=5 * i)), "o": 1.071, "h": 1.072, "l": 1.070, "c": 1.0715, "v": 100}
            for i in range(6)
        ]
        r_dt = _utc_ts(sess_open + datetime.timedelta(minutes=29, seconds=40))
        rch = {"symbol": "EURUSD", "bars": rbars, "data_time": r_dt}
        r_now = market.local_to_utc(fx, sess_open + datetime.timedelta(minutes=30, seconds=10))
        rr = entry.evaluate(rch, r_now, setup="range", base_bars=6, cfg=cfg, p=fx, side="buy")
        self.assertEqual((rr["status"], rr["phase"]), ("waiting", "forming"))
        self.assertIsNone(rr["level"])
        self.assertIn("still pending at Yahoo (5 of 6 closed)", rr["reason"])


if __name__ == "__main__":
    unittest.main()
