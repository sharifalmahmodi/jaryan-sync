# Changelog

All notable changes follow semantic versioning. Dates are release dates;
no history is backdated.

## [0.1.0] - 2026-12-20
### Added
- JARYAN scheduler: superseded-version compaction, causal closure,
  staleness decay, ML re-edit discount, per-site fairness floor, local repair.
- Hot-record logistic model trained from scratch; Arabic Wikipedia benchmark
  (AUC 0.715 vs 0.659 recency heuristic).
- Arabic-aware delta encoding (rsync-style blocks + cosmetic-edit detection);
  91.8% byte saving on 250 real Arabic revision pairs.
- Hub: HTTP API, SQLite store with migrations, site tokens/roles, audit log,
  sync-session metrics, Arabic RTL operations console.
- Site client SDK with offline queue; CLI (init/serve/demo/loadtest).
- Docker/compose self-host; CI on Python 3.10-3.12; 15 tests.
