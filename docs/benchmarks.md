# Benchmarks — real data, rerunnable

`scripts/fetch_data.py` + `scripts/benchmark.py` reproduce every number.
Raw output: `evaluation.json` in the repo root.

## Data
Arabic Wikipedia recent-changes API, 2026-12-16 → 2026-12-18: 40,000 edits
fetched, **32,678 bot edits excluded (disclosed)**, 7,322 human edits over
3,213 titles by 645 editors. 250 consecutive revision-text pairs for the
delta measurement. **Limit, stated plainly:** Wikipedia editing is a proxy
for bursty human record-keeping, not clinic data. It validates scheduling
and prediction mechanics; field value needs a pilot (see roadmap).

## Hot-record model
Label: same record edited again within 6h (51–57% base rate — humans edit
in bursts). Temporal 70/30 split, 1,889 test edits.
AUC **0.715**, AP 0.770; recency heuristic 0.659; burst-count heuristic
0.675. Largest coefficients: edits-last-day (+0.84), log-size (+0.80),
minutes-since-previous (−1.12) — interpretable and in the expected direction.

## Scheduling simulation
Sessions every 3h; budget = 25% or 10% of pending wire cost; unsent ops
carry over. Ground-truth value from the data: still-current after 24h = 1,
superseded = 0.05. Priority is uniform (the proxy has no clinical priority),
which is why priority-first degenerates to FIFO here — disclosed, not hidden.

| Strategy | Value @25% | Value @10% | Wasted @10% | Pending left @10% |
|---|---:|---:|---:|---:|
| FIFO | 378.8 | 150.7 | 62.6% | 1,292 |
| Greedy density | 573.2 | 440.7 | 90.3% | 755 |
| **JARYAN** | **685.2** | **655.8** | **42.0%** | 174 |
| JARYAN − compaction | 677.1 | 612.9 | 73.2% | 275 |
| JARYAN − re-edit term | 684.3 | 656.0 | — | 175 |
| JARYAN − staleness | 685.2 | 656.7 | — | 173 |
| JARYAN − fairness | 685.2 | 655.8 | — | 174 |
| JARYAN − closure | 685.2 | 655.8 | — | 174 |

Reading: compaction is the dominant component in this proxy; re-edit,
staleness, fairness and closure are ≈neutral here (fairness/closure matter
when sites are few and unequal / dependencies cross records — unit-tested,
not proxy-proven). Greedy density delivers more ops but wastes 90% of bytes
on superseded versions.

## Delta encoding
250 real Arabic revision pairs: full payload 14,384,928 B → delta
1,181,891 B before integrity digests; with the 0.2.0 base/result SHA-256
binding (128 B/delta, mean delta wire 4,853 B) the saving is **−91.6%**.
Cosmetic-only edits: 7/250 (2.8%).

Wrong-base integrity (0.2.0, pre-registered): applying each pair's delta
to the next pair's base silently corrupted **121/250 (48.4%)** records
before the binding (124 raised on length, 5 accidentally right); after,
**250/250 raise `DeltaBaseMismatch`**, correct-base round-trip exact
250/250. Rerun: `scripts/delta_integrity_benchmark.py`;
data: `docs/delta-integrity.json`.

## Load
`jaryan loadtest --sites 50 --ops-per-site 1000` (64 KB budgets):
50,000 queued ops in 10.7 s = **4,696 ops/s**, median sync 174 ms, p95 307 ms,
single laptop core, stdlib HTTP + SQLite. Known scaling limit: plan
computation is O(pending log pending) per session; a hub serving hundreds
of sites should shard by district (documented in operations).

## Clock coverage (0.3.0, pre-registered)
Budgeted pull selection is non-contiguous; the 0.2.0 client merged every
pulled seq into its vector clock, and `ops_since` treats clock entry N as
"seen everything <= N", so deferred ops below a selected seq were never
offered again. Compaction also dropped intermediate ops without merging
their fields into the survivor. Replay of the 7,322 human arwiki edits as
hub ops (site = editor, record = title; synthetic rotating field
assignment f{revid % 4}, disclosed) at 30 KB/session plus a final
unlimited session: legacy protocol 6,239/7,322 ops unreachable,
2,641/3,213 records differing from hub materialisation; fixed protocol
(contiguous `covered_clock`, `seen_op_ids` exceptions, field-merged
compaction survivor) 0 unreachable, 0 differing, 0 duplicate bytes,
46 sessions vs legacy 10 (legacy stopped early because it had silently
lost the rest). Rerun: `scripts/clock_coverage_benchmark.py`;
data: `docs/clock-coverage.json`.

## Identity contract (0.4.0, pre-registered)
`POST /ops` authenticated a site token but never bound `op.site_id`
to it. Deterministic scenarios B1–B8 were pre-registered, measured
live on the 0.3.0 hub, then re-run as a labelled legacy reproduction
vs the shipped 0.4.0 hub over real HTTP
(`scripts/identity_contract_benchmark.py`,
`docs/identity-contract.json`). Legacy: impersonating push accepted
(`accepted=1`), victim clock poisoned to seq 9999; same-`op_id` /
different-payload push silently `duplicates=1` (also within one
batch); `(site_id, seq)` collision stored both ops (also within one
batch) with `seq_index` naming only one; old token still valid after
site re-register; malformed op dropped the connection with an
unnamed `TypeError`; mixed valid+foreign batch wrote both ops.
Fixed: 403 `OpIdentityError` / 409 `OpConflictError` with whole-batch
validation before any write (zero partial writes, valid companions
included), old token 401 after rotation (audit-logged), malformed
op 400 `MalformedOperation` naming the missing fields, server
healthy after. Controls held before and after: own-site push
accepted, exact duplicate counted as duplicate, admin may push for
another site (but admin conflicts now 409). Residual: direct
`Store` callers without an actor are a trusted local path
(identity-exempt, conflict-checked). Headline scheduler / delta /
clock-coverage metrics were not re-run in 0.4.0 and are unchanged.
