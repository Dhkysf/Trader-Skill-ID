import json
import os
import subprocess
import sys
import tempfile
import unittest

from _load import ROOT, load

journal = load("trader-journal", "journal")
size_mod = load("trader-budget", "size")
check_mod = load("trader-risk", "check")
ticket_mod = load("trader-broker", "ticket")

GOLDEN_R = [
    2, -1, -1, 2, 1.5, -1, 2, -1, -0.4, 2,
    -1, 2, -1, -1, 2, 0.8, -1, 2, -1, 2,
    -1, -1, 2, -1, 1.2, 2, -1, -1, 2, -1,
]


def _run_script(skill, script, args, cwd):
    return subprocess.run(
        [sys.executable, os.path.join(ROOT, "skills", skill, script)] + args,
        cwd=cwd, capture_output=True, text=True,
    )


class JournalTest(unittest.TestCase):
    def test_csv_golden_series_and_trials(self):
        with tempfile.TemporaryDirectory() as d:
            csv_p = os.path.join(d, "trades.csv")
            with open(csv_p, "w", encoding="utf-8") as fh:
                fh.write("symbol,setup,date,r\n")
                for i, r in enumerate(GOLDEN_R, 1):
                    fh.write("BBCA,orb,2026-10-%02d,%s\n" % (i, r))
            r1 = _run_script("trader-journal", "journal.py", ["stats", "--csv", csv_p, "--json"], d)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            doc = json.loads(r1.stdout)
            self.assertEqual(doc["trades"], 30)
            self.assertAlmostEqual(doc["win_rate"], 0.466667, places=4)
            self.assertAlmostEqual(doc["avg_r"], 0.336667, places=4)
            self.assertAlmostEqual(doc["sd_r"], 1.439464, places=4)
            self.assertAlmostEqual(doc["sharpe"], 0.233883, places=4)
            self.assertAlmostEqual(doc["skew"], 0.207055, places=4)
            self.assertAlmostEqual(doc["kurtosis"], 0.994634, places=4)
            self.assertAlmostEqual(doc["psr"], 0.901683, places=4)
            self.assertAlmostEqual(doc["min_trl"], 48.061, places=3)
            self.assertAlmostEqual(doc["payoff_b"], 1.892393, places=4)
            self.assertAlmostEqual(doc["kelly_full"], 0.184837, places=4)
            self.assertAlmostEqual(doc["profit_factor"], 1.655844, places=4)
            self.assertAlmostEqual(doc["max_drawdown_r"], 2.0, places=4)
            self.assertAlmostEqual(doc["max_drawdown_equity_1pct"], 0.0199, places=4)
            self.assertAlmostEqual(doc["var_95_r"], 1.0, places=4)
            self.assertEqual(doc["longest_losing_streak"], 2)
            self.assertEqual(doc["verdict"], "promising but unproven")

            r5 = _run_script("trader-journal", "journal.py", ["stats", "--csv", csv_p, "--trials", "5", "--json"], d)
            self.assertEqual(r5.returncode, 0, r5.stderr)
            doc5 = json.loads(r5.stdout)
            self.assertAlmostEqual(doc5["expected_max_sharpe"], 0.221459, places=4)
            self.assertAlmostEqual(doc5["dsr"], 0.527342, places=4)

    def test_semicolon_csv_with_indonesian_decimal_commas(self):
        with tempfile.TemporaryDirectory() as d:
            csv_p = os.path.join(d, "mt5_id.csv")
            with open(csv_p, "w", encoding="utf-8") as fh:
                fh.write("symbol;setup;date;r\n")
                for i, r in enumerate(GOLDEN_R, 1):
                    r_str = str(r).replace(".", ",")
                    fh.write("EURUSD;orb;2026-10-%02d;%s\n" % (i, r_str))
            r1 = _run_script("trader-journal", "journal.py", ["stats", "--csv", csv_p, "--json"], d)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            doc = json.loads(r1.stdout)
            self.assertEqual(doc["trades"], 30)
            self.assertAlmostEqual(doc["avg_r"], 0.336667, places=4)
            self.assertAlmostEqual(doc["psr"], 0.901683, places=4)

            # Also verify thousand-dot + decimal-comma (1.234,5), thousand-dot int (1.000.000), and blank row skipping
            csv2 = os.path.join(d, "pnl_id.csv")
            with open(csv2, "w", encoding="utf-8") as fh:
                fh.write("symbol;pnl;risk\nBBCA;1.234,5;1.000,0\nBBRI;1.000.000;500.000,0\n;;;\n")
            trades = journal.read_csv(csv2)
            self.assertEqual(len(trades), 2)
            self.assertAlmostEqual(trades[0]["r"], 1.2345, places=4)
            self.assertAlmostEqual(trades[1]["r"], 2.0, places=4)
            self.assertIsNone(journal._parse_num("1.2.3", semicolon=False))

    def test_broker_json_built_with_real_commands_idx(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader"), exist_ok=True)
            cfg = {"market": "idx", "budget": 10000000, "max_loss_per_trade": 100000,
                   "max_daily_loss": 500000, "max_trades_per_day": 5}
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)

            # Trade 1 (2026-11-23): BBCA orb, approved + filled buy 5875 + filled sell 5975
            plan1 = {"symbol": "BBCA", "side": "buy", "setup": "orb", "date": "2026-11-23",
                     "entry": 5875, "stop": 5825, "target": 5975, "entry_time": "9:25 AM"}
            with open(os.path.join(d, "trader", "plan.json"), "w", encoding="utf-8") as fh:
                json.dump(plan1, fh)
            self.assertEqual(_run_script("trader-budget", "size.py", ["--now", "2026-11-23 09:30", "--write"], d).returncode, 0)
            self.assertEqual(_run_script("trader-risk", "check.py", ["--now", "2026-11-23 09:30"], d).returncode, 0)
            self.assertEqual(_run_script("trader-broker", "ticket.py", ["approve", "--index", "1", "--reply", "yes", "--now", "2026-11-23 09:30"], d).returncode, 0)
            self.assertEqual(_run_script("trader-broker", "ticket.py", ["fill", "--symbol", "BBCA", "--side", "buy", "--qty", "1200", "--price", "5875", "--now", "2026-11-23 09:31"], d).returncode, 0)
            self.assertEqual(_run_script("trader-broker", "ticket.py", ["fill", "--symbol", "BBCA", "--side", "sell", "--qty", "1200", "--price", "5975", "--now", "2026-11-23 10:15"], d).returncode, 0)

            # Trade 2 (2026-11-24): BBRI range, approved + filled buy 4000 + filled sell 3950
            plan2 = {"symbol": "BBRI", "side": "buy", "setup": "range", "date": "2026-11-24",
                     "entry": 4000, "stop": 3950, "target": 4100, "entry_time": "10:00 AM"}
            with open(os.path.join(d, "trader", "plan.json"), "w", encoding="utf-8") as fh:
                json.dump(plan2, fh)
            self.assertEqual(_run_script("trader-budget", "size.py", ["--now", "2026-11-24 10:00", "--write"], d).returncode, 0)
            self.assertEqual(_run_script("trader-risk", "check.py", ["--now", "2026-11-24 10:00"], d).returncode, 0)
            self.assertEqual(_run_script("trader-broker", "ticket.py", ["approve", "--index", "1", "--reply", "yes", "--now", "2026-11-24 10:00"], d).returncode, 0)
            self.assertEqual(_run_script("trader-broker", "ticket.py", ["fill", "--symbol", "BBRI", "--side", "buy", "--qty", "1500", "--price", "4000", "--now", "2026-11-24 10:01"], d).returncode, 0)
            self.assertEqual(_run_script("trader-broker", "ticket.py", ["fill", "--symbol", "BBRI", "--side", "sell", "--qty", "1500", "--price", "3950", "--now", "2026-11-24 10:30"], d).returncode, 0)

            # Trade 3 (2026-11-25): TLKM without approval/stop (plain fill in + fill out)
            self.assertEqual(_run_script("trader-broker", "ticket.py", ["fill", "--symbol", "TLKM", "--side", "buy", "--qty", "500", "--price", "3000", "--now", "2026-11-25 09:30"], d).returncode, 0)
            self.assertEqual(_run_script("trader-broker", "ticket.py", ["fill", "--symbol", "TLKM", "--side", "sell", "--qty", "500", "--price", "3050", "--now", "2026-11-25 10:00"], d).returncode, 0)

            r = _run_script("trader-journal", "journal.py", ["stats"], d)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("2 closed trade(s) with R (1 skipped: no stop)", r.stdout)
            self.assertIn("Skipped (no stop): buy TLKM", r.stdout)

            rj = _run_script("trader-journal", "journal.py", ["stats", "--json"], d)
            doc = json.loads(rj.stdout)
            self.assertEqual(doc["trades"], 2)
            self.assertEqual(doc["skipped_no_stop"], 1)
            self.assertAlmostEqual(doc["win_rate"], 0.5, places=4)

            with open(os.path.join(d, "trader", "state", "broker.json"), encoding="utf-8") as fh:
                bstate = json.load(fh)
            rebuilt = journal.reconstruct_broker(bstate, cfg=cfg)
            self.assertAlmostEqual(rebuilt[0]["r"], 91500.0 / 88050.0, places=4)
            self.assertAlmostEqual(rebuilt[1]["r"], -98813.0 / 98812.5, places=4)
            self.assertAlmostEqual(doc["avg_r"], (rebuilt[0]["r"] + rebuilt[1]["r"]) / 2.0, places=4)

            # Filters: --setup orb, --symbol BBRI, --since 2026-11-24
            r_orb = _run_script("trader-journal", "journal.py", ["stats", "--setup", "orb", "--json"], d)
            self.assertEqual(json.loads(r_orb.stdout)["trades"], 1)
            r_bbri = _run_script("trader-journal", "journal.py", ["stats", "--symbol", "BBRI", "--json"], d)
            self.assertEqual(json.loads(r_bbri.stdout)["trades"], 1)
            r_since = _run_script("trader-journal", "journal.py", ["stats", "--since", "2026-11-24", "--json"], d)
            self.assertEqual(json.loads(r_since.stdout)["trades"], 1)

    def test_fx_usd_account_r_without_double_counting_spread(self):
        cfg = {"market": "fx", "account_currency": "USD"}
        state = {
            "orders": [
                {"status": "approved", "symbol": "EURUSD", "side": "sell", "qty": "0.10",
                 "kind": "entry", "stop": 1.09845, "max_loss": 10.0, "setup": "orb"},
                {"status": "filled", "symbol": "EURUSD", "side": "sell", "qty": "0.10",
                 "price": 1.09745, "date": "2026-11-26"},
                {"status": "filled", "symbol": "EURUSD", "side": "buy", "qty": "0.10",
                 "price": 1.09575, "date": "2026-11-26"},
            ]
        }
        trades = journal.reconstruct_broker(state, cfg=cfg)
        self.assertEqual(len(trades), 1)
        self.assertAlmostEqual(trades[0]["pnl"], 17.0, places=4)
        self.assertAlmostEqual(trades[0]["r"], 1.7, places=4)

    def test_verdict_edge_looks_real_and_no_edge(self):
        # 60+ trades with strong positive edge -> "edge looks real"
        strong = [{"r": 2.0 if i % 2 == 0 else -0.5} for i in range(60)]
        res_real = journal.analyze(strong, trials=1)
        self.assertEqual(res_real["verdict"], "edge looks real")

        # Negative series -> "no evidence of edge"
        weak = [{"r": -1.0 if i % 2 == 0 else 0.5} for i in range(30)]
        res_weak = journal.analyze(weak, trials=1)
        self.assertEqual(res_weak["verdict"], "no evidence of edge")

    def test_timemachine_edge_line_and_budget_kelly_line(self):
        tm_mod = load("trader-timemachine", "timemachine")
        eurusd_gz = os.path.join(ROOT, "tests", "fixtures", "fx", "EURUSD=X-5m-60d-2026-11-27.json.gz")
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader", "state"), exist_ok=True)
            with open(os.path.join(ROOT, "skills", "trader-budget", "config.fx.example.json"), encoding="utf-8") as fh:
                fx_cfg = json.load(fh)
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump(fx_cfg, fh)
            self.assertEqual(_run_script("trader-entry", "entry.py",
                                         ["check", "EURUSD", "--side", "sell", "--session", "london",
                                          "--offline", eurusd_gz, "--now", "2026-11-26 05:00", "--write"], d).returncode, 0)
            self.assertEqual(_run_script("trader-exit", "exit.py",
                                         ["plan", "--from", "trader/entry.json", "--stop", "or-high",
                                          "--target", "2R", "--now", "2026-11-26 05:01", "--write"], d).returncode, 0)
            r_tm = _run_script("trader-timemachine", "timemachine.py",
                               ["run", "--plan", "trader/plan.json", "--offline", eurusd_gz,
                                "--now", "2026-11-26 05:01", "--seed", "19", "--write"], d)
            self.assertEqual(r_tm.returncode, 0, r_tm.stderr)
            self.assertIn("Edge check (History, 47 trades): PSR", r_tm.stdout)
            self.assertIn("trades needed.", r_tm.stdout)

            with open(os.path.join(d, "trader", "timemachine.json"), encoding="utf-8") as fh:
                tm_doc = json.load(fh)
            tm_doc["history"]["trades"] = tm_doc["history"]["trades"][:9]
            tm_doc["history"]["triggered"] = 9
            self.assertNotIn("Edge check (History", "\n".join(tm_mod.report(tm_doc)))

        # Budget Kelly info line: never changes lot size, only prints when >= 30 journal trades
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "trader", "state"), exist_ok=True)
            cfg = {"market": "idx", "budget": 10000000, "max_loss_per_trade": 100000}
            with open(os.path.join(d, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
            plan = {"symbol": "BBCA", "side": "buy", "setup": "orb", "date": "2026-11-26",
                    "entry": 5875, "stop": 5825, "target": 5975, "entry_time": "9:25 AM"}
            with open(os.path.join(d, "trader", "plan.json"), "w", encoding="utf-8") as fh:
                json.dump(plan, fh)

            r_no_j = _run_script("trader-budget", "size.py", ["--now", "2026-11-26 10:30", "--write"], d)
            self.assertEqual(r_no_j.returncode, 0, r_no_j.stderr)
            self.assertNotIn("Kelly from your journal:", r_no_j.stdout)
            with open(os.path.join(d, "trader", "orders.json"), encoding="utf-8") as fh:
                qty_no_j = json.load(fh)["orders"][0]["qty"]

            def _make_broker(rs_list):
                orders = []
                for idx, rv in enumerate(rs_list, 1):
                    orders.append({"status": "approved", "symbol": "BBCA", "side": "buy", "qty": "100",
                                   "kind": "entry", "stop": 5825, "max_loss": 5000.0, "setup": "orb"})
                    orders.append({"status": "filled", "symbol": "BBCA", "side": "buy", "qty": "100",
                                   "price": 5875.0, "date": "2026-10-%02d" % ((idx - 1) % 28 + 1)})
                    close_px = 5875.0 + rv * 50.0
                    orders.append({"status": "filled", "symbol": "BBCA", "side": "sell", "qty": "100",
                                   "price": close_px, "date": "2026-10-%02d" % ((idx - 1) % 28 + 1)})
                return {"orders": orders}

            # 29 trades -> no Kelly line
            with open(os.path.join(d, "trader", "state", "broker.json"), "w", encoding="utf-8") as fh:
                json.dump(_make_broker(GOLDEN_R[:29]), fh)
            r_29 = _run_script("trader-budget", "size.py", ["--now", "2026-11-26 10:30"], d)
            self.assertEqual(r_29.returncode, 0, r_29.stderr)
            self.assertNotIn("Kelly from your journal:", r_29.stdout)

            # 30 trades (positive edge) -> Kelly line printed, lot size identical
            with open(os.path.join(d, "trader", "state", "broker.json"), "w", encoding="utf-8") as fh:
                json.dump(_make_broker(GOLDEN_R), fh)
            r_30 = _run_script("trader-budget", "size.py", ["--now", "2026-11-26 10:30", "--write"], d)
            self.assertEqual(r_30.returncode, 0, r_30.stderr)
            self.assertIn("Kelly from your journal: full ", r_30.stdout)
            self.assertIn("your max_loss_per_trade is 1.0 %.", r_30.stdout)
            with open(os.path.join(d, "trader", "orders.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["orders"][0]["qty"], qty_no_j)

            # 30 losing trades -> paper trading warning, lot size identical
            with open(os.path.join(d, "trader", "state", "broker.json"), "w", encoding="utf-8") as fh:
                json.dump(_make_broker([-1.0] * 30), fh)
            r_neg = _run_script("trader-budget", "size.py", ["--now", "2026-11-26 10:30", "--write"], d)
            self.assertEqual(r_neg.returncode, 0, r_neg.stderr)
            self.assertIn("your journal shows no edge yet: consider paper trading.", r_neg.stdout)
            with open(os.path.join(d, "trader", "orders.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["orders"][0]["qty"], qty_no_j)


    def test_min_trl_uses_luck_benchmark_with_trials(self):
        with tempfile.TemporaryDirectory() as d:
            csv_p = os.path.join(d, "r60.csv")
            with open(csv_p, "w", encoding="utf-8") as fh:
                fh.write("r\n")
                for r in GOLDEN_R * 2:
                    fh.write("%s\n" % r)
            rj = _run_script("trader-journal", "journal.py", ["stats", "--csv", csv_p, "--trials", "5", "--json"], d)
            self.assertEqual(rj.returncode, 0, rj.stderr)
            doc = json.loads(rj.stdout)
            self.assertEqual(doc["trades"], 60)
            self.assertAlmostEqual(doc["psr"], 0.968258, places=4)
            self.assertAlmostEqual(doc["expected_max_sharpe"], 0.155263, places=4)
            self.assertAlmostEqual(doc["dsr"], 0.737062, places=4)
            self.assertAlmostEqual(doc["min_trl"], 397.733, delta=1e-3)
            self.assertEqual(doc["verdict"], "no evidence of edge")

            rt = _run_script("trader-journal", "journal.py", ["stats", "--csv", csv_p, "--trials", "5"], d)
            self.assertEqual(rt.returncode, 0, rt.stderr)
            self.assertIn("MinTRL (95 %, vs luck benchmark of 5 trials): about 398 trades needed, you have 60", rt.stdout)

        res_low = journal.analyze([{"r": r} for r in GOLDEN_R], trials=10)
        self.assertIsNone(res_low["min_trl"])
        self.assertIn(
            "the Sharpe is not above the luck benchmark of 10 trials, so no number of trades proves an edge",
            journal.format_report(res_low),
        )

    def test_small_sample_and_no_double_percent(self):
        # 1 winning trade: Too few trades line, no Sharpe/PSR/MinTRL/Kelly/VaR, no %%
        res_one = journal.analyze([{"r": 0.028}], trials=1)
        self.assertEqual(res_one["verdict"], "no evidence of edge")
        self.assertEqual(res_one["var_95_r"], 0.0)
        self.assertEqual(res_one["es_95_r"], 0.0)
        txt_one = journal.format_report(res_one)
        self.assertIn("Too few trades for edge statistics (1 closed, need 10 with at least one loss)", txt_one)
        self.assertIn("Win rate:", txt_one)
        self.assertIn("Avg R", txt_one)
        self.assertIn("Profit factor:", txt_one)
        self.assertIn("Max drawdown:", txt_one)
        self.assertIn("Longest losing streak:", txt_one)
        self.assertIn("Verdict: no evidence of edge.", txt_one)
        for absent in ("Sharpe", "PSR", "MinTRL", "Kelly", "VaR", "%%"):
            self.assertNotIn(absent, txt_one)

        # 10 winning trades with 0 losses: still small-sample, clamped VaR, no Kelly/VaR
        res_ten_wins = journal.analyze([{"r": 1.0}] * 10, trials=1)
        self.assertEqual(res_ten_wins["verdict"], "no evidence of edge")
        self.assertEqual(res_ten_wins["var_95_r"], 0.0)
        txt_ten = journal.format_report(res_ten_wins)
        self.assertIn("Too few trades for edge statistics (10 closed, need 10 with at least one loss)", txt_ten)
        for absent in ("Kelly", "VaR", "%%"):
            self.assertNotIn(absent, txt_ten)

        # >= 10 trades with negative avg R: hits MinTRL line without %%
        res_neg = journal.analyze([{"r": -1.0}] * 10, trials=1)
        txt_neg = journal.format_report(res_neg)
        self.assertIn("MinTRL (95 %): average R is not above zero", txt_neg)
        self.assertNotIn("%%", txt_neg)


if __name__ == "__main__":
    unittest.main()
