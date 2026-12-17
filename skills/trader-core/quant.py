"""Pure-Python standard-library quantitative trading statistics (Python 3.8+).

Re-implemented without external dependencies from:
- github.com/51bodila/quant-trading-math (MIT)
- Bailey & Lopez de Prado (2012), "The Sharpe Ratio Efficient Frontier",
  Journal of Risk 15(2), pp. 3-44 (PSR, MinTRL).
- Bailey & Lopez de Prado (2014), "The Deflated Sharpe Ratio: Correcting for
  Selection Bias, Backtest Overfitting, and Non-Normality", Journal of
  Portfolio Management 40(5), pp. 94-107 (expected max Sharpe, DSR).
- Kelly (1956), "A New Interpretation of Information Rate", Bell System
  Technical Journal 35(4), pp. 917-926.
"""

import math
import statistics

EULER_GAMMA = 0.5772156649015329
_NORM = statistics.NormalDist()


def sample_skew(xs):
    """Bias-corrected sample skewness matching scipy.stats.skew(xs, bias=False).

    Formula: g1 * sqrt(n * (n - 1)) / (n - 2), where g1 = m3 / m2^(3/2).
    Source: github.com/51bodila/quant-trading-math (MIT).
    Returns None if fewer than 3 samples or zero variance.
    """
    n = len(xs)
    if n < 3:
        return None
    m = statistics.mean(xs)
    m2 = sum((x - m) ** 2 for x in xs) / n
    if m2 <= 0.0:
        return None
    m3 = sum((x - m) ** 3 for x in xs) / n
    g1 = m3 / (m2 ** 1.5)
    return g1 * math.sqrt(n * (n - 1)) / (n - 2)


def raw_kurtosis(xs):
    """Bias-corrected raw (Pearson) kurtosis matching scipy.stats.kurtosis(xs, fisher=False, bias=False).

    Formula: G2 + 3, where G2 = ((n + 1) * g2 + 6) * (n - 1) / ((n - 2) * (n - 3))
    and g2 = m4 / m2^2 - 3.
    Source: github.com/51bodila/quant-trading-math (MIT).
    Returns None if fewer than 4 samples or zero variance.
    """
    n = len(xs)
    if n < 4:
        return None
    m = statistics.mean(xs)
    m2 = sum((x - m) ** 2 for x in xs) / n
    if m2 <= 0.0:
        return None
    m4 = sum((x - m) ** 4 for x in xs) / n
    g2 = m4 / (m2 ** 2) - 3.0
    g2_adj = ((n + 1) * g2 + 6.0) * (n - 1) / ((n - 2) * (n - 3))
    return g2_adj + 3.0


def sharpe(xs):
    """Per-trade Sharpe ratio: mean(xs) / stdev(xs).

    Source: github.com/51bodila/quant-trading-math (MIT).
    Returns None if fewer than 2 samples or zero sample standard deviation.
    """
    if len(xs) < 2:
        return None
    sd = statistics.stdev(xs)
    if sd <= 0.0:
        return None
    return statistics.mean(xs) / sd


def sharpe_tstat(xs):
    """Sharpe t-statistic: SR * sqrt(n).

    Source: github.com/51bodila/quant-trading-math (MIT).
    Returns None if Sharpe is undefined.
    """
    sr = sharpe(xs)
    if sr is None:
        return None
    return sr * math.sqrt(len(xs))


def _psr_var(sr, skew, kurtosis):
    """Variance denominator for PSR/MinTRL; falls back to normal case (skew=0, kurt=3) if <= 0."""
    v = 1.0 - skew * sr + ((kurtosis - 1.0) / 4.0) * sr * sr
    if v <= 0.0:
        return 1.0 + 0.5 * sr * sr
    return v


def psr(sr, n, skew=0.0, kurtosis=3.0, benchmark=0.0):
    """Probabilistic Sharpe Ratio (Bailey & Lopez de Prado 2012).

    Formula: Phi((SR - SR*) * sqrt(n - 1) / sqrt(1 - skew*SR + (kurtosis - 1)/4 * SR^2)).
    Falls back to the normal case (skew=0, kurtosis=3) if the variance term <= 0.
    Source: github.com/51bodila/quant-trading-math (MIT); Bailey & Lopez de Prado (2012).
    """
    if sr is None or n < 2:
        return None
    sk = 0.0 if skew is None else skew
    ku = 3.0 if kurtosis is None else kurtosis
    v = _psr_var(sr, sk, ku)
    return _NORM.cdf((sr - benchmark) * math.sqrt(n - 1) / math.sqrt(v))


def expected_max_sharpe(n_trials, sr_std):
    """Expected maximum Sharpe ratio across N independent worthless trials (Bailey & Lopez de Prado 2014).

    Formula: sr_std * ((1 - gamma) * Phi^-1(1 - 1/N) + gamma * Phi^-1(1 - 1/(N*e))),
    with Euler gamma = 0.5772156649015329.
    Source: github.com/51bodila/quant-trading-math (MIT); Bailey & Lopez de Prado (2014).
    """
    if n_trials is None or n_trials < 1 or sr_std is None or sr_std < 0.0:
        return None
    if n_trials == 1:
        return 0.0
    z1 = _NORM.inv_cdf(1.0 - 1.0 / n_trials)
    z2 = _NORM.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    return sr_std * ((1.0 - EULER_GAMMA) * z1 + EULER_GAMMA * z2)


def dsr(sr, n, n_trials=1, skew=0.0, kurtosis=3.0, sr_std=None):
    """Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014): PSR against expected_max_sharpe.

    Default sr_std is 1 / sqrt(n - 1) when n_trials > 1.
    Source: github.com/51bodila/quant-trading-math (MIT); Bailey & Lopez de Prado (2014).
    """
    if sr is None or n < 2 or n_trials is None or n_trials < 1:
        return None
    if n_trials == 1:
        bench = 0.0
    else:
        sd = (1.0 / math.sqrt(n - 1)) if sr_std is None else sr_std
        bench = expected_max_sharpe(n_trials, sd)
    return psr(sr, n, skew=skew, kurtosis=kurtosis, benchmark=bench)


def min_trl(sr, skew=0.0, kurtosis=3.0, benchmark=0.0, confidence=0.95):
    """Minimum Track Record Length (Bailey & Lopez de Prado 2012).

    Formula: 1 + (1 - skew*SR + (kurtosis - 1)/4 * SR^2) * (Phi^-1(confidence) / (SR - SR*))^2.
    Falls back to the normal case (skew=0, kurtosis=3) if the variance term <= 0.
    Returns None if sr is None, sr <= benchmark, or confidence not in (0, 1).
    Source: github.com/51bodila/quant-trading-math (MIT); Bailey & Lopez de Prado (2012).
    """
    if sr is None or sr <= benchmark or not (0.0 < confidence < 1.0):
        return None
    sk = 0.0 if skew is None else skew
    ku = 3.0 if kurtosis is None else kurtosis
    v = _psr_var(sr, sk, ku)
    z = _NORM.inv_cdf(confidence)
    return 1.0 + v * ((z / (sr - benchmark)) ** 2)


def kelly(p, b):
    """Kelly criterion fraction for a binary bet with win probability p and payoff ratio b (Kelly 1956).

    Formula: p - (1 - p) / b, where b = avg_win / avg_loss.
    Source: github.com/51bodila/quant-trading-math (MIT); Kelly (1956).
    """
    if p is None or b is None or not (0.0 <= p <= 1.0) or b <= 0.0:
        return None
    return p - (1.0 - p) / b


def max_drawdown_r(rs):
    """Maximum peak-to-trough drawdown in R on the cumulative R curve starting at 0.

    Source: github.com/51bodila/quant-trading-math (MIT).
    """
    cum = 0.0
    peak = 0.0
    mdd = 0.0
    for r in rs:
        cum += r
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > mdd:
            mdd = dd
    return mdd


def equity_curve(rs, risk_per_trade=0.01, start=1.0):
    """Compound equity curve starting at `start`, risking `risk_per_trade` fraction per 1R."""
    eq = float(start)
    curve = [eq]
    for r in rs:
        eq = max(0.0, eq * (1.0 + risk_per_trade * r))
        curve.append(eq)
    return curve


def max_drawdown_equity(curve):
    """Maximum fractional drawdown (peak - trough) / peak on an equity curve.

    Source: github.com/51bodila/quant-trading-math (MIT).
    """
    if not curve:
        return 0.0
    peak = curve[0]
    mdd = 0.0
    for x in curve:
        if x > peak:
            peak = x
        if peak > 0.0:
            dd = (peak - x) / peak
            if dd > mdd:
                mdd = dd
    return mdd


def historical_var_es(xs, confidence=0.95):
    """Historical Value at Risk and Expected Shortfall at `confidence` as positive loss magnitudes.

    Uses numpy default linear quantile at q = 1 - confidence.
    Source: github.com/51bodila/quant-trading-math (MIT).
    Returns (None, None) if xs is empty or confidence is not in (0, 1).
    """
    if not xs or not (0.0 < confidence < 1.0):
        return None, None
    s = sorted(xs)
    n = len(s)
    pos = (1.0 - confidence) * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    val = s[lo] + frac * (s[hi] - s[lo])
    var = max(0.0, -val)
    tail = [x for x in s if x <= val] or [s[0]]
    es = max(0.0, -statistics.mean(tail))
    return var, es


def profit_factor(rs):
    """Gross wins divided by gross losses: sum(wins) / abs(sum(losses)).

    Source: github.com/51bodila/quant-trading-math (MIT).
    Returns None if there are no losing trades.
    """
    wins = [x for x in rs if x > 0.0]
    losses = [x for x in rs if x < 0.0]
    if not losses:
        return None
    return sum(wins) / abs(sum(losses))


def longest_losing_streak(rs):
    """Longest consecutive run of trades with R < 0.

    Source: github.com/51bodila/quant-trading-math (MIT).
    """
    cur = 0
    best = 0
    for r in rs:
        if r < 0.0:
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 0
    return best
