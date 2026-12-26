# Jaryan جريان — bandwidth-budgeted offline-first record sync

**When the link opens for four minutes, which records cross first?**
Jaryan is a self-hosted sync platform for clinics, schools and NGOs where
connectivity is weak, expensive or intermittent. Every sync session has a
**hard byte budget**, and the **JARYAN algorithm** (Joint Allocation under
Re-edit Yield, Age and Need, by Sharif Ahmed Mohammed Musaed AL-MAHMODI)
decides which pending operations cross *now* — compacting superseded
versions, respecting causal dependencies, discounting records likely to be
edited again soon, and guaranteeing every small site a fair share so a large
hospital's backlog never starves a rural clinic.

![CI](https://github.com/sharifalmahmodi/jaryan-sync/actions/workflows/ci.yml/badge.svg)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Zero dependencies](https://img.shields.io/badge/dependencies-zero-brightgreen)

## Measured on real data (Arabic Wikipedia human edits, Dec 2026)

7,322 human edits, 3,213 records, replayed as budgeted sync sessions.
Delivered value is measured from the data itself: an edit still current
24h later counts 1, a superseded edit 0.05. Full method and ablations in
[docs/benchmarks.md](docs/benchmarks.md); rerun with `scripts/benchmark.py`.

| Strategy | Value @25% budget | Value @10% budget | Wasted bytes @10% |
|---|---:|---:|---:|
| FIFO (arrival order) | 379 | 151 | 63% |
| Greedy value density | 573 | 441 | 90% |
| **JARYAN** | **685** | **656** | **42%** |

- Hot-record model (will this record be edited again within 6h?):
  **AUC 0.715**, vs 0.659 recency heuristic, 0.675 burst heuristic.
- Arabic-aware delta encoding on 250 real consecutive revision texts:
  **91.6% fewer bytes** than full payload (including integrity digests);
  2.8% of edits are cosmetic-only (tatweel/diacritics/alef variants) and
  deferrable.
- Delta integrity (0.2.0): every delta is bound to its exact base and
  result by SHA-256. Applying a delta to a stale/diverged replica copy
  raised `DeltaBaseMismatch` in **250/250** wrong-base trials on the same
  250 real pairs; before this binding **121/250 (48.4%) silently produced
  a corrupted record** of the right length. Overhead 128 B/delta
  (`docs/delta-integrity.json`, rerunnable script).
- Clock coverage (0.3.0): budgeted selection is non-contiguous, so the
  hub returns a contiguous `covered_clock` and the client merges only
  that (pulled ops above coverage are `seen_op_ids` exceptions);
  compaction survivors carry the field-level merge of their record's
  pending ops. On the same 7,322-edit replay at 30 KB/session the old
  protocol left **6,239 ops unreachable** and **2,641/3,213 records**
  differing from the hub; the fixed protocol leaves **0 / 0** with zero
  duplicate bytes (`docs/clock-coverage.json`).
- Identity contract (0.4.0): a site token may only push its own
  site's ops, and op-identity conflicts refuse by name. Measured on
  pre-registered scenarios, first live on the 0.3.0 hub: an
  impersonating push was **accepted and poisoned the victim site's
  clock to seq 9999**; a same-`op_id`/different-payload push was
  silently counted as a duplicate; two `op_id`s shared one
  `(site_id, seq)`; an old token stayed valid after site
  re-register; a malformed op dropped the connection unnamed.
  After: **403 `OpIdentityError`** / **409 `OpConflictError`** with
  the whole batch validated before any write (zero partial writes),
  old token **401** after rotation, malformed op **400** naming the
  missing fields; own-site, exact-duplicate and admin-import
  controls unchanged (`docs/identity-contract.json`, rerunnable
  script). Declared residual: direct `Store` callers without an
  actor (CLI/demo/benchmarks) are a trusted local path —
  identity-exempt, still conflict-checked. The headline scheduler,
  delta and clock-coverage metrics above are **unchanged and were
  not re-run** in 0.4.0.
- Tombstone register (0.5.0): deletion was a one-way latch — a record
  deleted then recreated by a later write stayed **deleted forever**,
  and an older delete arriving after a newer write still killed it
  (measured live on 0.4.0; compaction also propagated a superseded
  delete via `any(group)`). Deletion is now an LWW register like
  every field: every op votes at its stamp, maximum stamp wins, so
  recreate resurrects in every delivery order and latest-delete
  still deletes (`docs/tombstone-register.json`, rerunnable script).
  The headline scheduler, delta, clock-coverage and identity metrics
  above are **unchanged and were not re-run** in 0.5.0.
- Load: 50 sites × 1,000 queued ops, 64 KB session budgets —
  **4,696 ops/s** end-to-end on one laptop core, median sync 174 ms.

Honest limits: Wikipedia editing is a proxy workload, not clinic data; the
re-edit and staleness terms were ≈neutral beyond compaction in this proxy
(ablations printed, not hidden). See [docs/benchmarks.md](docs/benchmarks.md).

## Why this exists

ITU (Facts and Figures 2024): **2.6 billion people are offline**, 1.8B of
them rural; only 27% of people in low-income countries use the internet.
DHIS2 serves ministries in 75+ countries and its own offline guidance
includes physically carrying devices to a district office to sync. Existing
engines (CouchDB/PouchDB, RxDB, Automerge, DHIS2/ODK queues) assume
everything pending eventually crosses, in arrival or priority order. None
treats the session byte budget as a first-class input, predicts re-edits to
avoid wasting bytes on soon-superseded versions, or ships an Arabic-first
self-hosted hub. That combination is Jaryan's gap — documented against
prior art in [docs/prior-art-and-market.md](docs/prior-art-and-market.md).

## The system (not a library demo)

```
clinic app ──► JaryanClient (offline queue, local JARYAN)
                    │  budgeted session (push + pull)
                    ▼
              Hub (HTTP API) ──► JARYAN planner ──► SQLite store
                    │                                  │ ops log, records,
              Arabic RTL console                       │ sites, tokens,
              /console  /metrics                       │ audit, sessions
```

- **Convergence**: field-level last-writer-wins with causal stamps —
  commutative, associative, idempotent; any delivery order converges
  (property-tested with duplicates and shuffles).
- **Auth**: per-site bearer tokens (SHA-256 hashed at rest), admin role,
  audit log of pushes and site registrations. A site token may only
  push its own site's ops (0.4.0 identity contract); re-registering a
  site revokes its prior tokens.
- **Observability**: sync-session ledger (budget, sent, deferred, value),
  `/metrics`, Arabic RTL operations console.
- **Self-host**: one SQLite file; `docker compose up` or plain
  `pip install . && jaryan serve`. Zero runtime dependencies.
- **Client SDK**: offline queue that only clears on hub acknowledgement;
  the site runs JARYAN locally for its push leg too.

## Quick start

```bash
pip install .
jaryan init --db jaryan.db          # prints the admin token once
jaryan serve --db jaryan.db         # hub + console on :8790
jaryan demo --budget 6000           # two clinics + a school, one short window
jaryan loadtest --sites 50 --ops-per-site 1000
```

```python
from jaryan.client import JaryanClient
client = JaryanClient("clinic-taiz", "https://hub.example.org", token)
client.write("visit-1042", {"patient": "…", "vaccine": "BCG"}, priority=9)
# ... days offline ...
result = client.sync(budget_bytes=64_000)   # the link we actually have
```

## Screenshots (real running system)

![Field demo: budgeted sync](docs/screenshots/demo.png)
![Load test: 50 sites](docs/screenshots/loadtest.png)
![Benchmark results](docs/screenshots/benchmark.png)
![Delta integrity benchmark output](docs/screenshots/04-delta-integrity.png)
![Clock coverage benchmark output](docs/screenshots/05-clock-coverage.png)
![Identity contract benchmark output](docs/screenshots/06-identity-contract.png)
![Tombstone register benchmark output](docs/screenshots/07-tombstone-register.png)

## Algorithm provenance

| Component | Source | What changed |
|---|---|---|
| Block delta encoding | rsync (Tridgell & Mackerras 1996), adapted | Field-aware blocking, Arabic cosmetic-edit suppression, small-payload path; before/after measured |
| Field-level LWW merge | CRDT literature, adapted | Causal-depth stamps + deterministic site tie-break for record (not text) semantics |
| Logistic regression | Standard, implemented from scratch | Class-balanced, interpretable coefficients, runs anywhere |
| **JARYAN scheduling** | **Original, Sharif Al-Mahmodi (2026)** | Compaction + causal closure + staleness + re-edit discount + fairness floor under a hard byte budget |

Full formulation, complexity, ablation and defense notes:
[docs/algorithms.md](docs/algorithms.md).

## Documentation

[Architecture](docs/architecture.md) ·
[Algorithms](docs/algorithms.md) ·
[Benchmarks](docs/benchmarks.md) ·
[Prior art & market](docs/prior-art-and-market.md) ·
[Operations & safety](docs/operations-and-safety.md) ·
[Scorecard & harsh-judge review](docs/scorecard-and-harsh-judge.md)

## License & disclosure

MIT. Built by Sharif Ahmed Mohammed Musaed AL-MAHMODI with AI assistance;
all measurements above are from the rerunnable benchmark in this repo.
Arabic Wikipedia content is CC BY-SA; benchmark data is fetched, not bundled.
