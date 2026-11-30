"""Daily milk weights as LER segments: runs of days averaged together, the form BESTPRED takes daily recording in.

bestpred() uses every test day it is given, and a lactation of daily weights takes a few hundred times the work of
monthly tests. Averaged into segments first, the milk record comes out the same and the work drops back.
"""

from dataclasses import replace
from math import ceil

from .core import MAXTD, TestDay


def _mergeable(t: TestDay) -> bool:
    """An ordinary day with every milking weighed (an LER segment is taken as weighed at every milking)."""
    return t.mrd == 1 and t.milk > 0 and t.times_weighed >= t.times_milked >= 1


def _has_components(t: TestDay) -> bool:
    return t.fat > 0 or t.protein > 0 or t.scs > 0


def _segment(days: list[TestDay]) -> TestDay:
    """One LER segment from consecutive days: mean milk, and the component sample nearest the middle day."""
    if len(days) == 1:
        return days[0]
    last = days[-1]
    middle = last.dim - (len(days) - 1) // 2  # the day BESTPRED places a segment's components on
    sampled = min((t for t in days if _has_components(t)), key=lambda t: abs(t.dim - middle), default=None)
    out = replace(last, milk=sum(t.milk for t in days) / len(days), mrd=len(days), fat=0., protein=0., scs=0.)
    if sampled is not None:
        out = replace(out, fat=sampled.fat, protein=sampled.protein, scs=sampled.scs,
                      times_sampled=sampled.times_sampled)
    return out


def segments(test_days: list[TestDay], max_tests: int = MAXTD) -> list[TestDay]:
    """Average runs of consecutive daily test days into LER segments until no more than `max_tests` remain.

    Returns the test days in order of days in milk. With `max_tests` or fewer nothing is averaged. Otherwise days that
    follow one another (same supervision code and milkings a day, every milking weighed) are averaged in equal
    stretches, as short as gets the count down; test days that stand alone are left as they are, so the count can
    stay above `max_tests` when there are many of those.

    Milk loses nothing: the mean of the days carries the same total. A segment holds one component sample, the one
    nearest its middle day, so fat, protein and SCS tests taken more often than the segments are long are dropped."""
    tests = sorted(test_days, key=lambda t: t.dim)
    if len(tests) <= max_tests:
        return tests
    runs: list[list[TestDay]] = []
    for t in tests:
        prev = runs[-1][-1] if runs else None
        if (prev is not None and _mergeable(t) and _mergeable(prev) and t.dim == prev.dim + 1
                and (t.super, t.times_milked) == (prev.super, prev.times_milked)):
            runs[-1].append(t)
        else:
            runs.append([t])
    longest = max(len(r) for r in runs)
    for size in range(2, longest + 1):
        if sum(ceil(len(r) / size) for r in runs) <= max_tests:
            break
    else:
        size = longest
    out = []
    for run in runs:
        parts = ceil(len(run) / size)
        for k in range(parts):  # equal stretches, the longer ones first
            out.append(_segment(run[k * len(run) // parts:(k + 1) * len(run) // parts]))
    return out
