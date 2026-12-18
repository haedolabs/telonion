# Synthetic benchmarks

`run.py` measures address masking, an ordinary incremental commit, a first push, 24 commits, a 1 MiB minified line, mixed binary files, and 40 annotated tags sharing one commit. It uses temporary repositories and a fictional private term, and records runtime, Python peak allocation, Git subprocess count, inspection counts, and decisions. No timing threshold is part of the unit suite.

```bash
python3 benchmarks/run.py --output benchmarks/after.json
python3 benchmarks/compare.py benchmarks/before.json benchmarks/after.json --output benchmarks/results.json
```

To reproduce the reviewed 0.5.1 comparison, extract commit `dcb631c` into a temporary directory and pass that directory as `--source` to a separate baseline run. `before.json`, `after.json`, and `results.json` contain the recorded comparison. The two implementations produced identical decisions and inspection counts for every clean synthetic scenario.

The pathological address input removes quadratic backtracking. On Python 3.12.16, its 16 KiB case fell from 317.0 ms to 1.22 ms (about 260×). The mixed-binary case used 13 Git subprocesses instead of 17 and took 0.269 s instead of 0.315 s. The minified case's Python peak allocation fell from 4.20 MB to 3.17 MB. Other scenarios are small enough that process startup dominates their timings; exact values are in `results.json`.
