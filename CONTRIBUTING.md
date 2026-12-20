# Contributing

Issues and pull requests are welcome, especially from people running
offline-first systems in clinics, schools and NGOs.

- Zero runtime dependencies is a hard rule: the hub must install on a
  district-office laptop with no package downloads.
- Every scheduling change needs a benchmark run (`scripts/benchmark.py`)
  and an ablation, not just a unit test.
- Arabic text handling changes need cosmetic-edit test cases.
- Run `python -m unittest discover -s tests` before opening a PR.
