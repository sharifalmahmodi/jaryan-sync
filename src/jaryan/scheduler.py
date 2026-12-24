"""JARYAN - Joint Allocation under Re-edit Yield, Age and Need (Sharif Al-Mahmodi, 2026).

The problem no mainstream sync engine solves
--------------------------------------------
CouchDB/PouchDB, RxDB, Automerge and DHIS2-style offline queues all assume
that when a link appears, *everything* pending eventually crosses it, in
arrival or priority order.  On a 2G link that opens for four minutes, or a
satellite window billed per megabyte, the real question is different:

    Given a hard byte budget B for this session, which subset of pending
    operations should cross *now* to maximise delivered clinical /
    educational value, when (a) an operation is useless without its causal
    dependencies, (b) a record that will be edited again in an hour wastes
    the bytes spent sending its current version, (c) stale data decays in
    value, and (d) one large site must not starve every small clinic?

JARYAN formulation
----------------
Each pending operation i has wire cost c_i (after delta encoding),
application priority p_i in [1,10], age a_i, predicted re-edit probability
r_i in [0,1] within the next session horizon (see ``hotness.py``), and a
causal dependency set D_i (operations the receiver must hold first).
Delivered value:

    v_i = p_i * exp(-a_i / tau) * (1 - r_i)          [staleness x re-edit]

Select S maximising sum(v_i) subject to sum(c_i) <= B, causal closure
(i in S => D_i subset of S or already delivered), and a per-site fairness
floor: every site with pending work receives at least ``floor_share`` of
the budget before competitive allocation, so small clinics are never
starved by a large hospital's backlog.

Algorithm (from scratch, no library optimiser)
----------------------------------------------
1. Compute each operation's *closure cost* and *closure value* (itself plus
   undelivered dependencies), memoised over the dependency DAG.
2. Fairness phase: round-robin per site, each site spends its floor share
   on its own best closure-density operations.
3. Competitive phase: greedy by closure value density v/c with a
   lazy re-evaluation heap; when an operation is taken, dependents'
   closure costs shrink (dependencies now paid), which is exactly the
   effect plain knapsack greedy misses.
4. Local repair: try swapping the lowest-density selected item for any
   unselected item that then fits with higher value (bounded passes).

Complexity: O((n + e) log n) for n operations and e dependency edges.
The selection problem is NP-hard in general (it contains knapsack), so
JARYAN is a polynomial approximation; ``exact_knapsack`` is provided for
small-n verification and the benchmark reports the optimality gap.

Ablations (each component can be switched off) live in the benchmark:
no re-edit term, no staleness, no fairness floor, no closure accounting.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set


@dataclass
class PendingOp:
    op_id: str
    site_id: str
    cost: int                 # wire bytes after delta encoding
    priority: float = 5.0     # 1..10
    age_seconds: float = 0.0
    reedit_prob: float = 0.0  # predicted P(record edited again soon)
    deps: Set[str] = field(default_factory=set)
    record_id: Optional[str] = None  # enables superseded-version compaction
    stamp: Optional[tuple] = None    # causal stamp; compaction survivor key


@dataclass
class Schedule:
    selected: List[str]
    total_cost: int
    total_value: float
    budget: int
    per_site_cost: Dict[str, int]


def op_value(op: PendingOp, tau: float = 86400.0,
             use_staleness: bool = True, use_reedit: bool = True) -> float:
    v = float(op.priority)
    if use_staleness:
        v *= math.exp(-op.age_seconds / tau)
    if use_reedit:
        v *= (1.0 - min(max(op.reedit_prob, 0.0), 0.95))
    return v


def _closure(op_id: str, by_id: Dict[str, PendingOp],
             delivered: Set[str], memo: Dict[str, Set[str]]) -> Set[str]:
    if op_id in memo:
        return memo[op_id]
    memo[op_id] = set()  # cycle guard; dependency graphs are DAGs in practice
    acc = {op_id}
    for dep in by_id[op_id].deps:
        if dep not in delivered and dep in by_id:
            acc |= _closure(dep, by_id, delivered, memo)
    memo[op_id] = acc
    return acc


def jaryan_schedule(ops: Sequence[PendingOp], budget: int,
         delivered: Optional[Set[str]] = None,
         tau: float = 86400.0, floor_share: float = 0.5,
         use_staleness: bool = True, use_reedit: bool = True,
         use_fairness: bool = True, use_closure: bool = True,
         use_compaction: bool = True) -> Schedule:
    delivered = set(delivered or set())
    ops = [o for o in ops if o.op_id not in delivered]
    if use_compaction:
        # Superseded-version compaction (added after the first real-data
        # ablation showed closure accounting forcing delivery of stale
        # intermediates): when several pending ops touch one record, only
        # the newest needs to cross - field-level LWW stamps make the
        # receiver converge without intermediates, provided the caller
        # merges fields into the newest op first (plan_sync does).  This
        # is the single largest byte saver in burst-edit workloads.
        newest = {}
        for o in ops:
            if o.record_id is None:
                continue
            cur = newest.get(o.record_id)
            if cur is None:
                newest[o.record_id] = o
            elif o.stamp is not None and cur.stamp is not None:
                # Causal stamp, not wall-clock age: the survivor must be
                # the op whose stamp wins field-level LWW, or merged
                # fields would be applied under a losing stamp (0.3.0).
                if o.stamp > cur.stamp:
                    newest[o.record_id] = o
            elif o.age_seconds < cur.age_seconds:
                newest[o.record_id] = o
        keep = {id(o) for o in newest.values()}
        ops = [o for o in ops if o.record_id is None or id(o) in keep]
        # dependencies on compacted-away intermediates are satisfied by
        # the surviving newest op of that record
        surviving = {o.op_id for o in ops}
        for o in ops:
            o.deps = {d for d in o.deps if d in surviving}
    by_id = {o.op_id: o for o in ops}
    values = {oid: op_value(o, tau, use_staleness, use_reedit)
              for oid, o in by_id.items()}
    memo: Dict[str, Set[str]] = {}
    closures = {oid: (_closure(oid, by_id, delivered, memo)
                      if use_closure else {oid}) for oid in by_id}

    selected: Set[str] = set()
    spent = 0

    def closure_cost(oid: str) -> int:
        return sum(by_id[x].cost for x in closures[oid] if x not in selected)

    def closure_value(oid: str) -> float:
        return sum(values[x] for x in closures[oid] if x not in selected)

    def take(oid: str) -> bool:
        nonlocal spent
        add = [x for x in closures[oid] if x not in selected]
        cost = sum(by_id[x].cost for x in add)
        if spent + cost > budget:
            return False
        selected.update(add)
        spent += cost
        return True

    sites = sorted({o.site_id for o in by_id.values()})
    # Phase 1: fairness floor - every site gets a guaranteed slice first.
    if use_fairness and sites and floor_share > 0:
        floor_budget = int(budget * floor_share)
        per_site = max(1, floor_budget // len(sites))
        for site in sites:
            site_spent = 0
            cands = [o for o in by_id.values() if o.site_id == site]
            cands.sort(key=lambda o: -(closure_value(o.op_id) /
                                       max(1, closure_cost(o.op_id))))
            for o in cands:
                if o.op_id in selected:
                    continue
                c = closure_cost(o.op_id)
                if site_spent + c <= per_site and take(o.op_id):
                    site_spent += c
    # Phase 2: competitive greedy on closure density with lazy re-evaluation.
    heap = []
    for oid in by_id:
        if oid not in selected:
            c = closure_cost(oid)
            if c > 0:
                heapq.heappush(heap, (-(closure_value(oid) / c), oid))
    while heap:
        neg_density, oid = heapq.heappop(heap)
        if oid in selected:
            continue
        c = closure_cost(oid)
        if c == 0:
            continue
        density = closure_value(oid) / c
        if heap and -heap[0][0] > density + 1e-12:
            heapq.heappush(heap, (-density, oid))  # stale entry; reinsert fresh
            continue
        if spent + c <= budget:
            take(oid)
    # Phase 3: bounded local repair (swap worst selected for better unselected).
    for _ in range(3):
        improved = False
        unselected = [oid for oid in by_id if oid not in selected]
        if not unselected or not selected:
            break
        worst = min(selected, key=lambda x: values[x] / max(1, by_id[x].cost))
        # only swap leaf items whose removal breaks no selected closure
        needed = set()
        for oid in selected:
            needed |= (closures[oid] - {oid})
        if worst in needed:
            break
        for oid in unselected:
            # never let repair undo the fairness floor: a swap must keep
            # the worst item's site represented at least as much
            if by_id[oid].site_id != by_id[worst].site_id and use_fairness:
                site_selected = sum(1 for x in selected
                                    if by_id[x].site_id == by_id[worst].site_id)
                if site_selected <= 1:
                    continue
            add = closures[oid] - selected
            if worst in add:
                continue
            cost = sum(by_id[x].cost for x in add)
            val = sum(values[x] for x in add)
            if spent - by_id[worst].cost + cost <= budget and val > values[worst]:
                selected.discard(worst)
                spent -= by_id[worst].cost
                selected.update(add)
                spent += cost
                improved = True
                break
        if not improved:
            break

    per_site_cost: Dict[str, int] = {}
    for oid in selected:
        s = by_id[oid].site_id
        per_site_cost[s] = per_site_cost.get(s, 0) + by_id[oid].cost
    return Schedule(sorted(selected), spent,
                    sum(values[x] for x in selected), budget, per_site_cost)


# --- Baselines (what existing engines effectively do) ---------------------

def fifo(ops: Sequence[PendingOp], budget: int, **kw) -> Schedule:
    return _simple(ops, budget, key=lambda o: o.age_seconds, reverse=True)


def priority_first(ops: Sequence[PendingOp], budget: int, **kw) -> Schedule:
    return _simple(ops, budget, key=lambda o: o.priority, reverse=True)


def greedy_density(ops: Sequence[PendingOp], budget: int, **kw) -> Schedule:
    return _simple(ops, budget,
                   key=lambda o: op_value(o) / max(1, o.cost), reverse=True)


def _simple(ops, budget, key, reverse):
    ordered = sorted(ops, key=key, reverse=reverse)
    selected, spent = [], 0
    chosen = set()
    for o in ordered:
        # naive engines still must respect causality to be usable at all:
        # they pay closure cost but do not account for it when ordering.
        need = {o.op_id} | {d for d in o.deps}
        add = [x for x in ops if x.op_id in need and x.op_id not in chosen]
        cost = sum(x.cost for x in add)
        if spent + cost <= budget:
            for x in add:
                chosen.add(x.op_id)
                selected.append(x.op_id)
            spent += cost
    by_id = {o.op_id: o for o in ops}
    per_site: Dict[str, int] = {}
    for oid in selected:
        per_site[by_id[oid].site_id] = per_site.get(by_id[oid].site_id, 0) + by_id[oid].cost
    return Schedule(selected, spent,
                    sum(op_value(by_id[x]) for x in selected), budget, per_site)


def exact_knapsack(ops: Sequence[PendingOp], budget: int) -> Schedule:
    """Exact DP optimum ignoring closure/fairness - small-n verification."""
    items = list(ops)
    n = len(items)
    dp = [[0.0] * (budget + 1) for _ in range(n + 1)]
    for i, o in enumerate(items, 1):
        v = op_value(o)
        for b in range(budget + 1):
            dp[i][b] = dp[i - 1][b]
            if o.cost <= b:
                dp[i][b] = max(dp[i][b], dp[i - 1][b - o.cost] + v)
    selected, b = [], budget
    for i in range(n, 0, -1):
        if dp[i][b] != dp[i - 1][b]:
            selected.append(items[i - 1].op_id)
            b -= items[i - 1].cost
    by_id = {o.op_id: o for o in ops}
    return Schedule(selected, sum(by_id[x].cost for x in selected),
                    dp[n][budget], budget, {})
