"""Customer-level contrasts. Inputs contain one observation per assigned customer."""

from math import erfc, exp, hypot, log, sqrt
from statistics import NormalDist

import numpy as np


Z95 = NormalDist().inv_cdf(0.975)


def sample_ratio_p(control, treatment):
    """Two-sided score test for a 50:50 split, equivalent to Pearson's one-df test."""
    n = control + treatment
    return erfc(abs(treatment - control) / sqrt(2 * n)) if n else None


def standardized_difference(values, treatment):
    x = np.asarray(values, dtype=float)
    c, t = x[~treatment], x[treatment]
    pooled = sqrt((c.var(ddof=1) + t.var(ddof=1)) / 2)
    gap = abs(float(t.mean() - c.mean()))
    if pooled == 0:
        return 0.0 if gap == 0 else None
    return gap / pooled


def group_estimate(y, x=None):
    if not len(y) or (x is not None and x.sum() == 0):
        return None, None
    if x is None:
        estimate = float(y.mean())
        influence = y
    else:
        estimate = float(y.sum() / x.sum())
        # Linearise the ratio of totals jointly, retaining numerator/denominator covariance.
        influence = (y - estimate * x) / x.mean()
    se = float(influence.std(ddof=1) / sqrt(len(y))) if len(y) > 1 else None
    return estimate, se


def contrast(control, treatment, *, relative=True):
    c, c_se = control
    t, t_se = treatment
    result = dict(control=c, treatment=t, difference=None, low=None, high=None, p=None,
                  lift_pct=None, lift_low_pct=None, lift_high_pct=None)
    if c is None or t is None:
        return result
    diff = t - c
    result["difference"] = diff
    if relative and c > 0 and t >= 0:
        result["lift_pct"] = 100 * diff / c
    if c_se is None or t_se is None:
        return result
    se = hypot(c_se, t_se)
    if se > 0:
        result.update(low=diff - Z95 * se, high=diff + Z95 * se, p=erfc(abs(diff) / (sqrt(2) * se)))
        if relative and c > 0 and t > 0:
            width = Z95 * hypot(c_se / c, t_se / t)
            center = log(t / c)
            result.update(lift_low_pct=100 * (exp(center - width) - 1),
                          lift_high_pct=100 * (exp(center + width) - 1))
    return result


def compare(values, treatment, denominator=None, *, scale=1, relative=True):
    y = np.asarray(values, dtype=float) * scale
    x = None if denominator is None else np.asarray(denominator, dtype=float)
    groups = [group_estimate(y[mask], None if x is None else x[mask]) for mask in (~treatment, treatment)]
    return contrast(*groups, relative=relative)


def holm(rows):
    """Adjust a prespecified family, retaining unestimable outcomes in its size."""
    running = 0.0
    for i, row in enumerate(sorted(rows, key=lambda r: 1.0 if r["p"] is None else r["p"])):
        if row["p"] is None:
            row["holm_p"] = None
        else:
            running = max(running, min(1.0, (len(rows) - i) * row["p"]))
            row["holm_p"] = running


def adjusted_contrast(values, treatment, covariates):
    """Arm-specific regression at the pooled baseline mean, with HC2 standard errors."""
    x = np.asarray(covariates, dtype=float)
    x = x - x.mean(axis=0)
    x = np.column_stack((np.ones(len(x)), x))
    estimates = []
    for mask in (~treatment, treatment):
        design, y = x[mask], np.asarray(values, dtype=float)[mask]
        if len(y) <= x.shape[1] or np.linalg.matrix_rank(design) < x.shape[1]:
            return None
        inverse = np.linalg.pinv(design)
        coef = inverse @ y
        leverage = np.einsum("ij,ji->i", design, inverse)
        if leverage.max() >= 1 - 1e-10:
            return None
        residuals = y - design @ coef
        variance = np.sum((inverse[0] * residuals) ** 2 / (1 - leverage))
        estimates.append((float(coef[0]), sqrt(variance)))
    return contrast(*estimates, relative=False)
