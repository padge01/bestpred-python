"""Best prediction of lactation yields and persistency: USDA's subroutine bestpred() in bestpred.f90.

The steps are BESTPRED's: clean the test days, scale the standard curve to the herd, then predict each trait's lactation
yield, persistency and daily curve from how far the test days sit from that curve. Quirks of the original that change
results are kept and marked `sic`, because the aim is the same numbers USDA's program gives.

reference/ holds the line-by-line port of the Fortran that this was written from, and tests/test_against_reference.py
holds the two to the same answers.
"""

from dataclasses import dataclass, field
import warnings

import numpy as np

from .curves import Obs, ObsDays, ParityTables, covary, parity_tables, vary_matrix, vary_true_days
from .tables import BRDSD, BRDYLD, BREEDS, F32, LB, NEW3X, OLD3X, RMONTH, X305

LAST = 2  # parity groups: first, second and later
MAXTD = 50  # the test days USDA's program reads from a lactation (maxtd in bestpred.par)
TRAITS = ('milk', 'fat', 'protein', 'scs')
# The traits predicted together, by Settings.mtrait: a trait on its own is BESTPRED's single-trait estimate.
TRAIT_GROUPS = {1: ((0,), (1,), (2,), (3,)), 3: ((0, 1, 2), (3,)), 4: ((0, 1, 2, 3),)}
MISSING = -999.0  # a day with no value in the daily curves


@dataclass
class Settings:
    """The options in bestpred.par that change the calculation. Defaults are the file's."""

    mtrait: int = 3  # 1 single-trait only; 3 multi-trait milk, fat, protein (SCS single-trait); 4 multi-trait all four
    use3X: int = 3  # 0 no 3X adjustment; 1 old factors; 2 new factors; 3 phased in by fresh year
    laclen: int = 305
    maxlen: int = 365
    method: str = 'W'  # milk, fat, protein standard curves: L linear, W Woods, R region, C calving season, T both
    method_scs: str = 'G'  # SCS curves: L linear, G Morant-Gnanasakthy, S region, D calving season, U both
    units_in: str = 'P'  # 'P' pounds or 'K' kilograms, milk, fat and protein
    units_out: str = 'P'
    breed_unknown: int = 4  # breed used for an unknown breed code: 1 AY 2 BS 3 GU 4 HO 5 JE 6 MS
    dim0: tuple = (115, 115, 150, 155, 161, 152, 159, 148)  # persistency mid-points, first then later parities
    maxtd: int | None = None  # test days used, the first so many as given: None for all, 50 (MAXTD) as USDA does

    def __post_init__(self):
        if self.mtrait not in (1, 3, 4):
            raise ValueError('mtrait must be 1, 3 or 4')
        if not 0 < self.laclen <= self.maxlen:
            raise ValueError('need 0 < laclen <= maxlen')
        if self.maxtd is not None and self.maxtd < 1:
            raise ValueError('maxtd must be 1 or more, or None for every test day')


@dataclass
class TestDay:
    """One test day as Format 4 carries it. Milk in the input unit, fat and protein in %, SCS on its 0-9.9 scale."""

    __test__ = False  # not a pytest class, despite the name

    dim: int
    milk: float
    fat: float = 0.0
    protein: float = 0.0
    scs: float = 0.0
    super: int = 1  # supervision code: 1 supervised, 2 owner-sampler, 0 or 4 unusable, ...
    times_milked: int = 2
    times_weighed: int = 2
    times_sampled: int = 2
    mrd: int = 1  # milk-recorded days averaged into this test (LER); 1 for an ordinary test day


@dataclass
class Result:
    """Outputs of bestpred(), named. Index 0 of yldvec is mature equivalent, 1 actual; columns are 305-d, 365-d,
    laclen-d and to-date (part record) yields, each milk, fat, protein, SCS (SCS as a lactation mean)."""

    yldvec: np.ndarray  # (2, 16)
    persistency: np.ndarray  # (4,)
    rel_yield: np.ndarray  # (4,)
    rel_persistency: np.ndarray  # (4,)
    dcr: np.ndarray  # (4,) data collection rating by trait
    dcr_milk: float
    dcr_components: float
    dcr_scs: float
    yvec: np.ndarray  # (2, 4) expanded yields (or persistency for SCS)
    herd305: np.ndarray  # (2, 4) contemporary means, ME and actual
    herdavg: np.ndarray  # (4,) the herd average as the caller's array ends up (breed mean filled in when missing)
    bump: np.ndarray  # (4,) test-day bumpiness
    ntests: np.ndarray  # (4,)
    method: tuple  # 'MT' or 'ST' per trait
    agefac: np.ndarray
    fact3X: np.ndarray
    daily_bp: np.ndarray = field(repr=False)  # (2, 4, maxlen+1): the cow's daily deviation from the herd curve, ME/actual
    daily_herd: np.ndarray = field(repr=False)  # (2, 4, maxlen+1): the herd (contemporary) curve, ME/actual

    def yields(self, basis: str = 'actual') -> dict:
        """{trait: {'305': .., '365': .., 'laclen': .., 'to_date': ..}} for basis 'actual' or 'me'."""
        row = self.yldvec[1 if basis == 'actual' else 0]
        return {name: {'305': row[t], '365': row[4 + t], 'laclen': row[8 + t], 'to_date': row[12 + t]}
                for t, name in enumerate(TRAITS)}


def breed_index(cowid: str, breed_unknown: int) -> int:
    i = BREEDS.find(cowid[:1]) + 1 if cowid[:1] else 0
    return i if i > 0 else breed_unknown


def state_to_region(state: str) -> int:
    for region, codes in ((1, '50 51 52 54 55 61 63'), (2, '31 32 33 34 35 41 42 43'), (3, '45 46 47 48 81 83 84 87'),
                          (4, '11 12 13 14 15 16 21 22 23'), (5, '82 91 92 96'),
                          (6, '56 57 58 64 65 71 72 73 74 94'), (7, '85 86 88 93 95')):
        if state in codes.split():
            return region
    return 2


def date_to_season(fresh: str) -> int:
    month = fresh[4:6]
    for season, months in ((1, '03 04 05'), (2, '06 07 08'), (3, '09 10 11'), (4, '12 01 02')):
        if month in months.split():
            return season
    return 1


def mirrored(lower: np.ndarray) -> np.ndarray:
    """The symmetric matrix BESTPRED builds: the lower triangle as computed, the upper its mirror image."""
    return np.tril(lower) + np.tril(lower, -1).T


# ...................................................................................................... the test days

@dataclass
class TestDays:
    """A lactation's test days as arrays, one entry a test day (BESTPRED's dim, super, Xmilk, weigh, sample, MRD)."""

    __test__ = False  # not a pytest class, despite the name

    dim: np.ndarray
    super: np.ndarray
    xmilk: np.ndarray  # times milked
    weigh: np.ndarray  # times weighed
    sample: np.ndarray  # times sampled
    mrd: np.ndarray  # days averaged into the test (LER)
    yld: np.ndarray  # (4, n): milk kg, then fat %, protein % and SCS; fat and protein are kg once cleaned
    usable: np.ndarray  # the test day owns its day in milk (in range, and no earlier test day has it)
    recorded: np.ndarray  # (4, n): the trait was measured that day

    @classmethod
    def read(cls, test_days: list, s: Settings) -> 'TestDays':
        """The test days (the first `maxtd` of them when that is set), in kilograms, cleaned as BESTPRED cleans them."""
        td = test_days if s.maxtd is None else test_days[:s.maxtd]
        if len(td) < len(test_days):
            warnings.warn(f'only the first {len(td)} of {len(test_days)} test days were used (Settings.maxtd)',
                          stacklevel=3)
        n = len(td)
        column = lambda name: np.array([getattr(t, name) for t in td], dtype=int)  # noqa: E731
        yld = np.array([(t.milk, t.fat, t.protein, t.scs) for t in td], dtype=np.float64).reshape(n, 4).T.copy()
        if s.units_in == 'P':
            yld[0] = yld[0] / np.float64(LB)
        dim, xmilk = column('dim'), column('times_milked')
        usable, mrd = claim_days(dim, column('mrd'), s.maxlen)

        # No more samples than milkings; an LER segment is weighed at every milking.
        sample = np.minimum(column('times_sampled'), xmilk)
        weigh = np.where(mrd > 1, xmilk, column('times_weighed'))
        # Not weighed: nothing that day counts. Not sampled: no components, but an SCS still counts as one sample.
        yld[:, weigh < 1] = 0.
        yld[1:3, sample < 1] = 0.
        sample = np.where((sample < 1) & (yld[3] > 0.), 1, sample)
        recorded = ~(yld <= 0.)  # so a NaN counts as recorded, and shows in the results
        # Fat and protein from percent to yield. sic: the milk is not checked, so a day with a component percent but
        # no milk still gives a (zero) component yield.
        yld[1:3] = np.where(recorded[1:3], yld[0] * yld[1:3] / 100., yld[1:3])
        return cls(dim=dim, super=column('super'), xmilk=xmilk, weigh=weigh, sample=sample, mrd=mrd, yld=yld,
                   usable=usable, recorded=recorded)

    def observations(self, traits: tuple) -> tuple[list[Obs], list[int]]:
        """Every usable record of `traits`, by test day and then trait, and the test day each one comes from."""
        found = [(i, j) for i in np.flatnonzero(self.usable) for j in traits if self.recorded[j, i]]
        obs = [Obs(int(self.dim[i]), j, int(self.super[i]), int(self.xmilk[i]),
                   int(self.weigh[i] if j == 0 else self.sample[i]), int(self.mrd[i])) for i, j in found]
        return obs, [i for i, _ in found]


def claim_days(dim: np.ndarray, mrd: np.ndarray, maxlen: int) -> tuple[np.ndarray, np.ndarray]:
    """Drop duplicate test days and overlapping LER segments: each day in milk goes to the first test that covers it.

    Returns which test days are usable (each owns its own day) and `mrd` with every segment cut back to the days it
    owns: it cannot start before day 1, and it stops at a day an earlier test already has."""
    owner = np.zeros(maxlen + 2, dtype=int)  # day -> 1 + the test day that owns it
    mrd = mrd.copy()
    usable = np.zeros(len(dim), dtype=bool)
    for i, day in enumerate(dim):
        if not 1 <= day <= maxlen:
            continue
        mrd[i] = min(mrd[i], day)
        for k in range(mrd[i]):
            if owner[day - k]:
                mrd[i] = k
                break
            owner[day - k] = i + 1
        usable[i] = owner[day] == i + 1
    return usable, mrd


def adjust3x(dim, xmilk, length: int, yearfr: int, parity: int, meanyld: np.ndarray, use3X: int, maxlen: int):
    """Factors that take milking three times a day out of each test day (test3x, (4, n)), the 305-d record (fact3x)
    and the part record (part3x): a record is the standard curve with each stretch between tests at its own factor."""
    lacn3 = min(parity, 3)  # sic: an unknown parity (0 or less) is meant to become 3, but the original tests `lacn`
    if use3X == 1:
        extra = OLD3X[:, lacn3 - 1]
    elif use3X == 2:
        extra = NEW3X[:, lacn3 - 1]
    elif use3X == 3:  # phased in over fresh years 1996 to 1999
        old_share = F32(1999 - max(min(yearfr, 1999), 1996)) / F32(1999 - 1996)
        extra = old_share * OLD3X[:, lacn3 - 1] + (F32(1.) - old_share) * NEW3X[:, lacn3 - 1]
    else:
        extra = np.zeros(4, dtype=np.float32)
    adj3x = (F32(1.) / (F32(1.) + extra)).astype(np.float64)
    ones = np.ones(4)
    test3x = np.where(np.asarray(xmilk)[None, :] > 2, adj3x[:, None], 1.)

    # sic: the test days within maxlen are sorted in place among the slots of all of them, so one past maxlen ahead
    # of the rest leaves a zero in front, and the record then goes unadjusted.
    within = [int(d) <= maxlen for d in dim]
    days = sorted([int(d) if ok else 0 for d, ok in zip(dim, within)][:sum(within)])
    if not days or days[0] <= 0:
        return test3x, ones, ones
    milkings = {int(d): int(x) for d, x, ok in zip(dim, xmilk, within) if ok}  # the last test on a day counts

    lac3x, yld3x = np.zeros(4), np.zeros(4)  # the 305-d and part records as milked
    end1 = end2 = 0
    for i, day in enumerate(days):
        begin1, begin2 = end1, end2
        end1, end2 = min(day, 305), min(day, length)
        a3x = adj3x if milkings[day] > 2 else ones
        if i > 0:
            lac3x -= meanyld[:, begin1] / a3x
            yld3x -= meanyld[:, begin2] / a3x
        lac3x += meanyld[:, end1] / a3x
        yld3x += meanyld[:, end2] / a3x
    if end1 < 305:
        lac3x += (meanyld[:, 305] - meanyld[:, end1]) / a3x
    if end1 < length:  # sic: end1, not end2
        yld3x += (meanyld[:, length] - meanyld[:, end2]) / a3x
    with np.errstate(divide='ignore', invalid='ignore'):
        fact3x = np.where(lac3x == 0., 1., meanyld[:, 305] / lac3x)
        part3x = np.where(yld3x == 0., 1., meanyld[:, length] / yld3x)
    return test3x, fact3x, part3x


# .................................................................................................. the herd's curve

@dataclass
class Herd:
    """The standard curve scaled to the herd: what a cow of the herd is expected to give (mature equivalent, kg)."""

    avg: np.ndarray  # (4,) the herd average, the breed mean where it was not given
    yields: np.ndarray  # (3, 4) expected yield to 305 days, 365 days and laclen
    ratio: np.ndarray  # (4,) herd over standard curve (hratio)
    curve: np.ndarray  # (4, maxlen+1) expected daily yield, slot 0 MISSING
    varfac: np.ndarray  # (4,) breed SD over the standard curve's, which scales every (co)variance

    @classmethod
    def scale(cls, herdavg: np.ndarray, tab: ParityTables, brd: int, lacn: int, yearfr: int, fact3x: np.ndarray,
              laclen: int, pounds_in: bool) -> 'Herd':
        brdyld, brdsd = BRDYLD[brd - 1], BRDSD[brd - 1]
        if pounds_in:
            herdavg = np.concatenate([herdavg[:3] / np.float64(LB), herdavg[3:]])
            brdyld = np.concatenate([brdyld[:3] / LB, brdyld[3:]])
            brdsd = np.concatenate([brdsd[:3] / LB, brdsd[3:]])
        avg = np.where(herdavg <= 0., brdyld[:, lacn - 1], herdavg)  # sic: the year group is taken by parity group
        herd305 = avg * X305 * fact3x
        herd305 = np.where(herd305 <= 0., brdyld[:, 0 if yearfr < 2000 else 1] * X305, herd305)
        ratio = herd305 / tab.meanyld[:, 305]
        daily = tab.dyield[:, 1:].astype(np.float64) * ratio[:, None]
        to305 = daily[:, :305].sum(axis=1)
        yields = np.array([herd305, herd305 * (daily[:, :365].sum(axis=1) / to305),
                           herd305 * (daily[:, :laclen].sum(axis=1) / to305)])
        curve = np.full((4, daily.shape[1] + 1), MISSING)
        curve[:, 1:] = daily
        varfac = (brdsd * F32(305.)).astype(np.float64) / np.sqrt(tab.stdvar)
        return cls(avg=avg, yields=yields, ratio=ratio, curve=curve, varfac=varfac)


def ymean(tab: ParityTables, trait: int, dim: int, mrd: int, hratio: np.ndarray) -> float:
    """Expected yield on a test day from the standard curve, scaled to the herd (function ymean)."""
    if trait > 0:
        begin = end = dim - (mrd - 1) // 2
    else:
        begin, end = dim - mrd + 1, dim
    total = float(tab.dyield[trait, begin:end + 1].astype(np.float64).sum())
    return total / (end - begin + 1) * hratio[trait]


# ................................................................................................... best prediction

@dataclass
class Prediction:
    """Best prediction of a group of traits from its observations; one entry a trait, as mature-equivalent deviations
    from the herd's curve."""

    yields: np.ndarray  # (3, k) lactation yield to 305 days, 365 days and laclen
    to_date: np.ndarray  # (k,) yield to the last test day or the end of the record
    var305: np.ndarray  # (k,) variance of the 305-d prediction, for the reliability
    persistency: np.ndarray  # (k,)
    var_persistency: np.ndarray  # (k,)
    daily: np.ndarray | None  # (k, maxlen+1) daily yields; None without observations
    var: np.ndarray  # (n, n) (co)variances among the observations

    @classmethod
    def none(cls, k: int) -> 'Prediction':
        return cls(np.zeros((3, k)), np.zeros(k), np.zeros(k), np.zeros(k), np.zeros(k), None, np.zeros((0, 0)))


def predict(obs: list[Obs], dev: np.ndarray, traits: tuple, tab: ParityTables, lacn: int, varfac: np.ndarray,
            agefac: np.ndarray, length: int, laclen: int, maxlen: int) -> Prediction:
    """Selection-index prediction of `traits`: each result is its covariances with the observations, times the inverse
    of the observations' (co)variances, times their deviations `dev` from the herd's curve."""
    if not obs:
        return Prediction.none(len(traits))
    od = ObsDays(obs)
    targets = np.array(traits)
    vf, af = varfac[od.trait], agefac[od.trait]  # by observation
    var = mirrored(vary_matrix(od, tab.sd, lacn) * vf[:, None] * vf[None, :] / (af[:, None] * af[None, :]))
    vinv = np.linalg.inv(var)
    weights = vinv @ dev
    scale = vf * varfac[targets, None] / af  # (k, n): each predicted trait with each observation
    to_end = {e: covary(tab.covari[e], od)[targets] * scale for e in {305, 365, laclen}}
    persistency = covary(tab.covd, od)[targets] * scale
    true_days = vary_true_days(od, tab.sd, lacn, maxlen, traits)  # (n, k, maxlen+1)
    to_date = true_days[:, :, 1:length + 1].sum(axis=2).T * scale
    daily = [(true_days[:, k].T * vf * varfac[t] / (af * agefac[t])) @ weights for k, t in enumerate(traits)]
    return Prediction(yields=np.array([to_end[e] @ weights for e in (305, 365, laclen)]), to_date=to_date @ weights,
                      var305=((to_end[305] @ vinv) * to_end[305]).sum(axis=1), persistency=persistency @ weights,
                      var_persistency=((persistency @ vinv) * persistency).sum(axis=1), daily=np.array(daily),
                      var=var)


def bumpiness(obs: list[Obs], dev: np.ndarray, var: np.ndarray, x305: float) -> float:
    """How much a trait's test days jump about: the squared changes between successive standardized deviations over
    what the correlations between neighbours lead one to expect."""
    if len(obs) < 2:
        return 0.
    sd = np.sqrt(np.diagonal(var))
    z = (dev * 305 / (x305 * sd))[np.argsort([o.dim for o in obs])]
    # sic: the neighbours' correlations are taken in the order the test days came, not in order of days in milk
    expected = (2. * (1. - np.diagonal(var, -1) / (sd[1:] * sd[:-1]))).sum()
    with np.errstate(divide='ignore', invalid='ignore'):
        b = (np.diff(z) ** 2).sum() / expected
    return 0. if b < 0 else 99. if b > 99. else float(b)


def bestpred(test_days: list, herdavg, agefac, cowid: str = 'H', fresh: str = '20000101', parity: int = 2,
             length: int | None = None, herdstate: str = '00', settings: Settings | None = None) -> Result:
    """Best prediction for one lactation.

    `herdavg` is the herd's 305-d mature-equivalent milk, fat and protein (input units) and mean SCS; zero or less
    means unknown (the breed mean is used). `agefac` multiplies actual yields to mature equivalent (1.0 for none).
    `cowid` only matters for its first letter, the breed (A B G H J M). `fresh` is YYYYMMDD; `length` is days from
    calving to the last test or to the end of the record (default: the last test day used, so with `maxtd` the last
    of the first `maxtd`, as USDA's program sets it from the test days it read)."""
    s = settings or Settings()
    maxlen, laclen = s.maxlen, s.laclen
    test_days = list(test_days)
    if length is None:
        used = test_days if s.maxtd is None else test_days[:s.maxtd]
        length = max((t.dim for t in used), default=0)
    length = min(length, maxlen)
    agefac = np.array(agefac, dtype=np.float64)
    yearfr = int(fresh[:4]) if fresh[:4].strip().isdigit() else 0

    # The standard curve for the cow's breed and parity group (and region and calving season, when the curves use them).
    brd = breed_index(cowid, s.breed_unknown)
    if s.method in 'LW' and s.method_scs in 'LG':
        herdstate = '00'
    region, season = (2, 1) if herdstate == '00' else (state_to_region(herdstate), date_to_season(fresh))
    lacn = min(parity, LAST) if parity > 0 else LAST
    tab = parity_tables(lacn, brd, region, season, s.method, s.method_scs, maxlen, laclen, s.units_in, tuple(s.dim0))

    tests = TestDays.read(test_days, s)
    test3x, fact3x, part3x = adjust3x(tests.dim, tests.xmilk, length, yearfr, parity, tab.meanyld, s.use3X, maxlen)
    herd = Herd.scale(np.array(herdavg, dtype=np.float64), tab, brd, lacn, yearfr, fact3x, laclen, s.units_in == 'P')
    varfac = herd.varfac

    # Mature-equivalent results, a trait at a time: yields to 305 d, 365 d, laclen and to date, and the rest.
    me = np.zeros((4, 4))
    persistency, rel_yield, rel_persistency, bump = np.zeros(4), np.zeros(4), np.zeros(4), np.zeros(4)
    ntests = np.zeros(4, dtype=int)
    daily_bp = np.full((2, 4, maxlen + 1), MISSING)
    for traits in TRAIT_GROUPS[s.mtrait]:
        obs, day = tests.observations(traits)
        # Each observation as a deviation: what was recorded, less what the herd's curve expects of that day.
        dev = np.array([tests.yld[o.trait, i] * test3x[o.trait, i]
                        - ymean(tab, o.trait, o.dim, o.mrd, herd.ratio) / agefac[o.trait] for o, i in zip(obs, day)])
        p = predict(obs, dev, traits, tab, lacn, varfac, agefac, length, laclen, maxlen)
        for k, j in enumerate(traits):
            ntests[j] = sum(o.mrd if j == 0 else 1 for o in obs if o.trait == j)  # an LER segment counts its days
            me[:3, j] = p.yields[:, k] + herd.yields[:, j]
            if length != 0:
                me[3, j] = p.to_date[k] + tab.meanyld[j, length] * herd.ratio[j]
            rel_yield[j] = p.var305[k] / (tab.stdvar[j] * varfac[j] ** 2)
            persistency[j] = p.persistency[k]
            rel_persistency[j] = p.var_persistency[k] / varfac[j] ** 2
            if p.daily is None:
                continue
            if len(traits) > 1:
                daily_bp[0, j, 1:] = p.daily[k, 1:]
            else:  # single-trait: also its bumpiness; sic: a day that is exactly zero is left as missing
                daily_bp[0, j, 1:] = np.where(p.daily[k, 1:] != 0., p.daily[k, 1:], MISSING)
                bump[j] = bumpiness(obs, dev, p.var, np.float64(X305[j]))
    dcr = 100. * rel_yield / RMONTH[:, lacn - 1]

    # Actual yields from mature equivalent, output units, and SCS as a mean rather than a sum over the days.
    lb = np.float64(LB) if s.units_out == 'P' else 1.
    record_3x = np.array([fact3x, fact3x, fact3x, part3x])  # the part record has its own 3X factor
    yields = np.array([me, me / (agefac * record_3x)])  # (ME / actual, endpoint, trait)
    herd305 = np.array([herd.yields[0], herd.yields[0] / (agefac * fact3x)])
    yields[:, :, :3] *= lb
    herd305[:, :3] *= lb
    yields[:, :3, 3] /= (305., 365., laclen)
    yields[:, 3, 3] = yields[:, 3, 3] / length if length > 0 else 0.
    herd305[:, 3] /= 305.

    # Expanded yields: the prediction regressed back out from the herd mean (persistency for a single-trait SCS).
    with np.errstate(divide='ignore', invalid='ignore'):
        if s.mtrait > 1:
            yvec = herd305 + (yields[:, 0] - herd305) / rel_yield
            if s.mtrait == 3:
                yvec[:, 3] = persistency[3] / rel_persistency[3]
        else:
            yvec = np.tile(np.where(rel_persistency == 0, persistency, persistency / rel_persistency), (2, 1))
    yvec[:, 3] /= 305.

    # Daily curves: the herd's, and the cow's deviation from it, mature equivalent then actual.
    def rescaled(curves, factor):
        return np.where(curves > MISSING, curves * factor, curves)

    actual = (agefac * fact3x)[:, None]
    daily_herd = np.array([herd.curve, np.where(herd.curve > MISSING, herd.curve / actual, MISSING)])
    daily_bp[1] = np.where(daily_bp[0] > MISSING, daily_bp[0] / actual, MISSING)
    herdavg = herd.avg.copy()
    if s.units_out == 'P':
        daily_herd[:, :3] = rescaled(daily_herd[:, :3], lb)
        daily_bp[:, :3] = rescaled(daily_bp[:, :3], lb)
        herdavg[:3] = herdavg[:3] * lb

    return Result(yldvec=yields.reshape(2, 16), persistency=persistency, rel_yield=rel_yield,
                  rel_persistency=rel_persistency, dcr=dcr, dcr_milk=dcr[0],
                  dcr_components=dcr[1] if ntests[2] == 0 else (dcr[1] + dcr[2]) / 2., dcr_scs=dcr[3], yvec=yvec,
                  herd305=herd305, herdavg=herdavg, bump=bump, ntests=ntests,
                  method=tuple('MT' if len(g) > 1 else 'ST' for g in TRAIT_GROUPS[s.mtrait] for _ in g),
                  agefac=agefac, fact3X=fact3x, daily_bp=daily_bp, daily_herd=daily_herd)
