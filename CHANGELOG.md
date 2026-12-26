# Changelog

All notable changes follow semantic versioning. Dates are release dates;
no history is backdated.

## [0.5.0] - 2026-12-26
### Fixed
- Tombstone register: deletion was a one-way latch — only
  `deleted=True` ops touched the `__deleted__` register and
  `deleted` was never unset, so a record deleted then recreated by a
  later write stayed deleted forever, and an older/concurrent delete
  arriving after a newer write still killed the record; `plan_sync`
  compaction compounded it with `deleted=any(group)` on the survivor
  (all measured live on unmodified 0.4.0). Deletion is now an LWW
  register like every field: every op votes `deleted=op.deleted` at
  its stamp, maximum stamp wins, and the compaction survivor carries
  the max-stamp op's value. Delete-then-recreate ends
  `deleted=False` with the new values in every delivery order;
  latest-delete still deletes; concurrent delete-vs-write is decided
  by the total stamp order (declared). Pre-registered bars B1-B5
  (`docs/tombstone-register.json`,
  `scripts/tombstone_benchmark.py`). Headline scheduler / delta /
  clock-coverage / identity metrics unchanged, not re-run. 32 tests.

## [0.4.0] - 2026-12-25
### Fixed
- Identity contract: `POST /ops` authenticated a site token but never
  bound `op.site_id` to it, so one site could push ops claiming
  another site with arbitrary `seq` (measured live on 0.3.0:
  impersonation accepted, victim clock poisoned to seq 9999);
  same-`op_id`/different-payload pushes were silently counted as
  duplicates; two `op_id`s could share one `(site_id, seq)` with
  `seq_index` hiding one; re-registering a site left old tokens
  valid; a malformed op dropped the connection unnamed. Now a site
  actor may only push its own ops (`OpIdentityError`, HTTP 403),
  conflicts refuse by name (`OpConflictError`, HTTP 409) with the
  whole batch validated before any write (zero partial writes),
  re-registration revokes prior tokens (rotation, audit-logged),
  and malformed ops return HTTP 400 naming the problem. Admin is
  exempt from identity binding, not from conflict checks; direct
  `Store` callers without an actor remain a trusted local path
  (identity-exempt, conflict-checked — declared residual).
  Own-site, exact-duplicate and admin-import controls unchanged.
  Pre-registered scenarios B1–B8, all bars tripped on legacy and
  hold after (`docs/identity-contract.json`,
  `scripts/identity_contract_benchmark.py`). Headline scheduler /
  delta / clock-coverage metrics unchanged, not re-run. 29 tests.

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
