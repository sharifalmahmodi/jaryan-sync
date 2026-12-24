# Changelog

All notable changes follow semantic versioning. Dates are release dates;
no history is backdated.

## [0.3.0] - 2026-12-24
### Fixed
- Clock coverage: budgeted pull selection is non-contiguous, but the
  client merged every pulled seq into its vector clock, so deferred ops
  below a selected seq were never offered again. The hub now returns a
  contiguous `covered_clock` plus `compacted_op_ids`; the client merges
  only coverage and reports pulled ops above it as persisted
  `seen_op_ids` exceptions. Compaction survivors now actually carry the
  field-level LWW merge of their record's pending ops (charged at merged
  wire cost, survivor chosen by causal stamp not wall-clock age).
  Measured on the 7,322-edit arwiki replay at 30 KB/session: legacy
  protocol left 6,239 ops unreachable and 2,641/3,213 records differing
  from the hub; fixed protocol 0 unreachable, 0 differing, 0 duplicate
  bytes (`docs/clock-coverage.json`,
  `scripts/clock_coverage_benchmark.py`). 20 tests.

## [0.2.0] - 2026-12-23
### Fixed
- Delta integrity: deltas now carry SHA-256 digests of their exact base
  and result; applying one to a stale/diverged base raises
  `DeltaBaseMismatch` instead of silently corrupting the record
  (measured 121/250 silent corruptions before, 0/250 after, on 250 real
  Arabic revision pairs; `docs/delta-integrity.json`). Tampered literals
  raise `DeltaCorrupt`. Overhead 128 B/delta; byte saving 91.6% incl.
  digests. 17 tests.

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
