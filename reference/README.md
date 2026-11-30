# The line-by-line port

`core.py` and `curves.py` are the first Python port of USDA's BESTPRED 2.0rc7, kept as they were written
(commit `bf94f4c`; only the two lines that import the tables changed when they moved here).

- `core.py` is subroutine `bestpred()` in `bestpred.f90`.
- `curves.py` is subroutine `interpolate()` and functions `vary()` and `covary()`.

They follow the Fortran's structure, names and order of operations, so the two can be read side by side, and they
keep its quirks (marked `sic`). This is the code that was checked against USDA's program, output by output.

The package itself (`src/bestpred/`) does the same calculation reorganized and much faster. These files are not
installed with it. They stay here for two reasons:

1. **To read next to the Fortran**, when a result needs tracing back to USDA's source.
2. **To hold the package to the same answers.** `tests/test_against_reference.py` runs random lactations through
   both and fails if any output differs by more than rounding.

They are frozen, as BESTPRED 2.0rc7 is: new options in the package are not added here, and the 50-test-day limit of
the original stays. If a porting mistake is ever found, fix it in both places.

To run it:

```python
from reference.core import bestpred   # from the repository root; same arguments as bestpred.bestpred
```
