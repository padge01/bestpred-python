"""The package against the line-by-line port in reference/: the same lactations must give the same answers."""

from dataclasses import fields
from pathlib import Path
import random
import sys

import numpy as np
import pytest

from bestpred import Format4, Result, Settings, TestDay, bestpred, format4, run_format4
from bestpred.core import MAXTD

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tools')]
import compare  # noqa: E402
from reference.core import bestpred as reference_bestpred  # noqa: E402

# The two add and multiply in different orders, so they differ in the last places: about 1e-10 here.
RTOL, ATOL = 1e-6, 1e-8


def assert_same(got: Result, want, case: str):
    for f in fields(Result):
        a, b = getattr(got, f.name), getattr(want, f.name)
        if f.name == 'method':
            assert a == b, f'{case}: {f.name}'
            continue
        a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        assert a.shape == b.shape, f'{case}: {f.name}'
        ok = compare.close(a, b, RTOL, ATOL)
        assert ok.all(), f'{case}: {f.name} differs, got {a[~ok][:4]} reference {b[~ok][:4]}'


@pytest.mark.parametrize('config', ['default', 'single-trait', 'mt-all-four', 'old-3x', 'laclen-330',
                                    'region-season-curves', 'kilograms'])
def test_random_format4_records(config, monkeypatch):
    """Records as tools/compare.py draws them: gaps, duplicates, LER segments, 3X, odd supervision codes."""
    rng = random.Random(11)
    records = [Format4.parse(compare.random_record(rng)) for _ in range(40)]
    settings = compare.settings_for(compare.CONFIGS[config])
    got = [run_format4(rec, settings) for rec in records]
    monkeypatch.setattr(format4, 'bestpred', reference_bestpred)
    for k, rec in enumerate(records):
        assert_same(got[k], run_format4(rec, settings), f'{config} record {k}')


def lactations() -> dict:
    """Lactations Format 4 records do not reach: many test days, whole-lactation LER, and inputs that make no sense."""
    g = np.random.default_rng(5)
    d = np.arange(1, 366)
    milk = 55 * d ** 0.20 * np.exp(-0.0035 * d) + g.normal(0, 4, d.size)

    def test(i, **kw):
        return TestDay(dim=int(d[i]), milk=float(milk[i]), fat=float(3.8 + g.normal(0, .3)),
                       protein=float(3.1 + g.normal(0, .2)), scs=float(np.clip(2.5 + g.normal(0, 1), .1, 9.9)), **kw)

    segments = [TestDay(dim=int(d[grp[-1]]), milk=float(milk[grp].mean()), fat=3.7, protein=3.2, scs=2.,
                        mrd=len(grp)) for grp in np.array_split(np.arange(305), 25)]
    odd = [test(i, super=int(g.integers(0, 10)), times_milked=int(g.integers(0, 4)),
                times_weighed=int(g.integers(0, 4)), times_sampled=int(g.integers(0, 4))) for i in range(2, 364, 8)]
    odd += [TestDay(dim=0, milk=50.), TestDay(dim=400, milk=40., fat=3.), TestDay(dim=50, milk=0., fat=3.5, scs=2.),
            TestDay(dim=62, milk=-5., fat=3.5, protein=3., scs=2.), TestDay(dim=80, milk=60., scs=3., times_sampled=0)]
    not_a_number = [test(i) for i in range(20, 300, 40)] + [TestDay(dim=310, milk=50., fat=float('nan'))]
    return {'none': [], 'one': [test(100)], 'weekly': [test(i) for i in range(3, 340, 7)],
            'daily, the first 50 kept': [test(i) for i in range(120)],
            'out of order': [test(i) for i in (200, 30, 364, 90)],
            'segments': segments, 'segments then tests': segments[:9] + [test(i) for i in range(150, 300, 11)],
            'odd': odd, 'a value that is not a number': not_a_number}


@pytest.mark.filterwarnings('ignore:only the first 50')
@pytest.mark.parametrize('name, tests', lactations().items())
@pytest.mark.parametrize('mtrait', [1, 3, 4])
def test_lactations(name, tests, mtrait):
    for parity, herdavg, length in ((1, (25000, 950, 780, 2.5), None), (3, (0, 0, 0, 0), 250)):
        args = dict(herdavg=herdavg, agefac=(1.05, 1.04, 1.03, 1.0), cowid='J' if parity == 1 else 'H',
                    fresh='20240315', parity=parity, length=length, herdstate='35',
                    settings=Settings(mtrait=mtrait, maxtd=MAXTD))  # the reference keeps USDA's limit
        # The reference takes its default length from every test day; the package, like USDA's program, from the
        # first MAXTD it reads.
        ref_length = length if length is not None else max((t.dim for t in tests[:MAXTD]), default=0)
        assert_same(bestpred(tests, **args), reference_bestpred(tests, **{**args, 'length': ref_length}),
                    f'{name}, parity {parity}')
