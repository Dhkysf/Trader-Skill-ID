import math
import statistics
import unittest

from _load import load

quant = load("trader-core", "quant")

GOLDEN_R = [
    2, -1, -1, 2, 1.5, -1, 2, -1, -0.4, 2,
    -1, 2, -1, -1, 2, 0.8, -1, 2, -1, 2,
    -1, -1, 2, -1, 1.2, 2, -1, -1, 2, -1,
]


class QuantGoldenTest(unittest.TestCase):
    def test_golden_series_values(self):
        rs = GOLDEN_R
        n = len(rs)
        mean_r = statistics.mean(rs)
        sd_r = statistics.stdev(rs)
        sr = quant.sharpe(rs)
        sk = quant.sample_skew(rs)
        ku = quant.raw_kurtosis(rs)

        self.assertAlmostEqual(mean_r, 0.336667, places=4)
        self.assertAlmostEqual(sd_r, 1.439464, places=4)
        self.assertAlmostEqual(sr, 0.233883, places=4)
        self.assertAlmostEqual(sk, 0.207055, places=4)
        self.assertAlmostEqual(ku, 0.994634, places=4)

        self.assertAlmostEqual(quant.psr(sr, n, sk, ku, benchmark=0.0), 0.901683, places=4)
        self.assertAlmostEqual(quant.psr(sr, n, 0.0, 3.0, benchmark=0.0), 0.892996, places=4)
        self.assertAlmostEqual(quant.min_trl(sr, sk, ku, benchmark=0.0, confidence=0.95), 48.061, places=3)

        emax5 = quant.expected_max_sharpe(5, 1.0 / math.sqrt(29))
        self.assertAlmostEqual(emax5, 0.221459, places=4)
        self.assertAlmostEqual(quant.dsr(sr, n, n_trials=5, skew=sk, kurtosis=ku), 0.527342, places=4)
        self.assertAlmostEqual(quant.expected_max_sharpe(50, 0.5), 1.138152, places=4)

        wins = [x for x in rs if x > 0]
        losses = [x for x in rs if x < 0]
        p = len(wins) / n
        b = statistics.mean(wins) / abs(statistics.mean(losses))
        self.assertAlmostEqual(p, 0.466667, places=4)
        self.assertAlmostEqual(b, 1.892393, places=4)
        self.assertAlmostEqual(quant.kelly(p, b), 0.184837, places=4)
        self.assertAlmostEqual(quant.profit_factor(rs), 1.655844, places=4)

        self.assertAlmostEqual(quant.max_drawdown_r(rs), 2.0, places=4)
        eq = quant.equity_curve(rs, risk_per_trade=0.01)
        self.assertAlmostEqual(quant.max_drawdown_equity(eq), 0.0199, places=4)

        var95, es95 = quant.historical_var_es(rs, confidence=0.95)
        self.assertAlmostEqual(var95, 1.0, places=4)
        self.assertAlmostEqual(es95, 1.0, places=4)
        self.assertEqual(quant.longest_losing_streak(rs), 2)
        self.assertAlmostEqual(quant.sharpe_tstat(rs), sr * math.sqrt(n), places=4)

    def test_edge_cases_and_normal_fallback(self):
        self.assertIsNone(quant.sharpe([]))
        self.assertIsNone(quant.sharpe([1.0]))
        self.assertIsNone(quant.sharpe([1.0, 1.0]))
        self.assertIsNone(quant.sample_skew([1.0, 2.0]))
        self.assertIsNone(quant.raw_kurtosis([1.0, 2.0, 3.0]))
        self.assertIsNone(quant.min_trl(0.0))
        self.assertIsNone(quant.min_trl(-0.2))
        self.assertIsNone(quant.kelly(0.5, 0.0))
        self.assertEqual(quant.expected_max_sharpe(1, 0.5), 0.0)

        # When skew/kurtosis make variance term <= 0, PSR/MinTRL fall back to normal case
        p_fb = quant.psr(0.5, 20, skew=5.0, kurtosis=1.0)
        p_norm = quant.psr(0.5, 20, skew=0.0, kurtosis=3.0)
        self.assertAlmostEqual(p_fb, p_norm, places=9)
        m_fb = quant.min_trl(0.5, skew=5.0, kurtosis=1.0)
        m_norm = quant.min_trl(0.5, skew=0.0, kurtosis=3.0)
        self.assertAlmostEqual(m_fb, m_norm, places=9)

        # Positive-only series clamps historical VaR/ES at 0 (never negative)
        self.assertEqual(quant.historical_var_es([0.028]), (0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
