"""The whole-matrix forms of vary() and covary() against the pair-at-a-time forms, as first ported from the Fortran."""

import numpy as np
import pytest

from bestpred.core import mirrored
from bestpred.curves import Obs, ObsDays, _err, base_corr, covary, parity_tables, vary_matrix, vary_true_days
from bestpred.tables import DCR_WEIGHT, F32, MFPCORR

LACN, MAXLEN = 2, 365
TAB = parity_tables(LACN, 4, 2, 1, 'W', 'G', MAXLEN, 305, 'P', (115, 115, 150, 155, 161, 152, 159, 148))


def vary_pair(a: Obs, b: Obs, sd: np.ndarray, lacn: int) -> float:
    """Function vary(): the (co)variance of two test-day observations, the mean over the days each covers."""
    di, dj = a.days(), b.days()
    i, j = np.meshgrid(di, dj, indexing='ij')
    same = i == j
    corr = base_corr(a.trait, b.trait, np.abs(i - j), same, lacn)
    mfp = MFPCORR[a.trait, b.trait]
    if same.any():
        ampm = F32(F32(.3) * mfp) * F32(F32(F32(1.) * F32(a.xmilk)) / F32(max(a.sample, b.sample)) - F32(1.))
        corr = np.where(same, corr + np.float64(ampm), corr)
        if a.trait == b.trait and DCR_WEIGHT[a.super] == 0.:
            corr = np.where(same, 1000000., corr)
    err = F32(np.sqrt(F32(_err(a.super) * _err(b.super)))) * mfp
    corr = corr + np.float64(F32(err))
    total = (corr * sd[a.trait, i] * sd[b.trait, j]).sum()
    return total / len(di) / len(dj)


def vary_true_days_one(a: Obs, sd: np.ndarray, lacn: int, maxlen: int) -> np.ndarray:
    """vary(a, true day m of trait l) for l = 0..3 and m = 1..maxlen: shape (4, maxlen+1), slot 0 unused."""
    di = a.days()
    out = np.zeros((4, maxlen + 1))
    i, mm = np.meshgrid(di, np.arange(1, maxlen + 1), indexing='ij')
    same = i == mm
    for t in range(4):
        corr = base_corr(a.trait, t, np.abs(i - mm), same, lacn)
        mfp = MFPCORR[a.trait, t]
        ampm = F32(F32(.3) * mfp) * F32(F32(F32(1.) * F32(a.xmilk)) / F32(max(a.sample, 2)) - F32(1.))
        corr = np.where(same, corr + np.float64(ampm), corr)
        if a.trait == t and DCR_WEIGHT[a.super] == 0.:
            corr = np.where(same, 1000000., corr)
        out[t, 1:] = (corr * sd[a.trait, i] * sd[t, mm]).sum(axis=0) / len(di)
    return out


def covary_one(source: np.ndarray, trt305: int, a: Obs) -> float:
    """Function covary(): covariance of a test day with the lactation yield or persistency of trait trt305."""
    days = a.days()
    return sum(source[trt305, a.trait, m] for m in days) / len(days)


def observations(seed: int, ler: bool) -> list[Obs]:
    """A lactation's observations as bestpred() builds them: test days in any order, up to four traits on each."""
    rng = np.random.default_rng(seed)
    obs = []
    for dim in rng.permutation(np.arange(12, MAXLEN, 9))[:int(rng.integers(1, 30))]:
        xmilk = int(rng.choice([1, 2, 2, 3, 4]))
        weigh, sample = int(rng.integers(1, xmilk + 1)), int(rng.integers(1, xmilk + 1))
        super_ = int(rng.integers(0, 10))
        mrd = int(rng.integers(2, 9)) if ler and rng.random() < 0.5 else 1
        for trait in range(4):
            if rng.random() < 0.85:
                obs.append(Obs(int(dim), trait, super_, xmilk, weigh if trait == 0 else sample, mrd))
    return obs


# Ordinary test days give the same bits; an LER segment's mean is summed in another order, so only nearly the same.
@pytest.mark.parametrize('ler, rtol', [(False, 0.), (True, 1e-12)])
def test_matrix_forms_match_the_pair_forms(ler, rtol):
    for seed in range(12):
        obs = observations(seed, ler)
        od = ObsDays(obs)
        n = len(obs)
        want = np.array([[vary_pair(a, b, TAB.sd, LACN) for b in obs] for a in obs]).reshape(n, n)
        np.testing.assert_allclose(vary_matrix(od, TAB.sd, LACN), want, rtol=rtol)
        want = np.array([vary_true_days_one(a, TAB.sd, LACN, MAXLEN) for a in obs]).reshape(n, 4, MAXLEN + 1)
        np.testing.assert_allclose(vary_true_days(od, TAB.sd, LACN, MAXLEN), want, rtol=rtol)
        np.testing.assert_allclose(vary_true_days(od, TAB.sd, LACN, MAXLEN, traits=(3, 1)), want[:, [3, 1]], rtol=rtol)
        for source in (TAB.covari[305], TAB.covari[365], TAB.covd):
            want = np.array([[covary_one(source, k, a) for a in obs] for k in range(4)]).reshape(4, n)
            np.testing.assert_allclose(covary(source, od), want, rtol=rtol)


def test_no_observations():
    od = ObsDays([])
    assert vary_matrix(od, TAB.sd, LACN).shape == (0, 0)
    assert vary_true_days(od, TAB.sd, LACN, MAXLEN).shape == (0, 4, MAXLEN + 1)
    assert covary(TAB.covd, od).shape == (4, 0)


def test_mirrored_copies_the_lower_triangle():
    assert np.array_equal(mirrored(np.array([[1., 9., 9.], [2., 3., 9.], [4., 5., 6.]])),
                          [[1., 2., 4.], [2., 3., 5.], [4., 5., 6.]])
