# Algorithms

## JARYAN — Joint Allocation under Re-edit Yield, Age and Need
*Original algorithm by Sharif Ahmed Mohammed Musaed AL-MAHMODI (2026).*

### Problem
A sync session offers a hard byte budget `B`. Pending operations `i` have
wire cost `c_i` (after delta encoding), application priority `p_i ∈ [1,10]`,
age `a_i`, predicted re-edit probability `r_i` within the next horizon, a
record identity, a site, and causal dependencies `D_i`. Choose the subset
to transmit now maximising delivered value

```
v_i = p_i · exp(-a_i / τ) · (1 - r_i)
```

subject to `Σc_i ≤ B`, causal closure, and a per-site fairness floor.
The problem contains knapsack, so it is NP-hard in general; JARYAN is a
polynomial approximation, verified against an exact DP optimum on small
instances (≥90% of optimum in tests) and against FIFO / priority / greedy
density on real data.

### Algorithm
1. **Superseded-version compaction.** If several pending ops touch one
   record, only the newest crosses (fields merged into it first). Field-LWW
   stamps make the receiver converge without intermediates. This component
   was *added after* the first real-data ablation showed closure accounting
   forcing delivery of stale intermediates — it is the largest single
   saver in burst-edit workloads (+43 value at a 10% budget, wasted-byte
   share 73% → 42%).
2. **Fairness floor.** Each site first spends `floor_share / #sites` of the
   budget on its own best closure-density ops.
3. **Competitive closure-density greedy** with lazy heap re-evaluation:
   when an op is taken, dependents' closure costs shrink because their
   dependencies are already paid — the effect plain knapsack greedy misses.
4. **Bounded local repair** (swap worst selected for a better unselected),
   constrained so it can never undo the fairness floor (a bug the test
   suite caught and now guards).

Complexity `O((n+e) log n)`. Edge cases: zero budget selects nothing;
dependency cycles are guarded; ops already delivered are excluded;
re-edit probability is clamped to [0, 0.95] so a hot record is deferred,
never permanently starved (staleness decay also raises its relative value
as competitors age).

### Ablation (real data, 10% budget; full table in benchmarks.md)
Compaction carries the win in this proxy. Re-edit and staleness terms were
≈neutral (±1 value) once compaction is on — printed, not hidden. Their
value is expected where versions cannot be compacted (append-only ledgers,
audit-required intermediates); that claim is a hypothesis until measured
on such a workload, and the code keeps both terms switchable for exactly
that test.

### Defense in one paragraph
"Existing sync engines ask *how* to merge; JARYAN asks *what deserves the
next scarce byte*. It compacts superseded versions, prices causal closure,
discounts records an ML model expects to change again, decays stale value,
and floors every site's share — then proves the selection on 7,322 real
Arabic edits against FIFO and greedy baselines, with ablations showing
which component earns its keep."

## Adapted algorithms (before / after)
- **rsync block delta** (Tridgell & Mackerras, 1996): adapted with
  field-aware blocking, an Arabic presentation-normalisation layer
  (tatweel, harakat, alef/ya/ta-marbuta variants) that flags cosmetic-only
  edits as deferrable, and a small-payload path. Before: full payload
  14.38 MB on 250 real Arabic revision pairs. After: 1.18 MB (−91.8% before
integrity digests, −91.6% with the 0.2.0 base/result SHA-256 binding);
  2.8% of edits cosmetic-only.
- **Field-level LWW CRDT merge**: adapted with causal-depth stamps and a
  deterministic site tie-break; convergence property-tested under shuffle
  + duplication.
- **Logistic regression** for hot-record prediction, implemented from
  scratch with class balancing; coefficients are inspectable and the model
  runs on any clinic laptop. AUC 0.715 vs 0.659/0.675 heuristics.

## Provenance table
| Component | Ready-made | Adapted & improved | From scratch |
|---|:---:|:---:|:---:|
| Block delta | | ✓ (Arabic layer, field blocking) | |
| LWW merge | | ✓ (causal stamps) | |
| Logistic model | | ✓ (balanced, from-scratch code) | |
| JARYAN scheduler | | | ✓ (named, Sharif Al-Mahmodi) |
| Hub / console / SDK | | | ✓ |
