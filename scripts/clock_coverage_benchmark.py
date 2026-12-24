#!/usr/bin/env python3
"""Clock-coverage benchmark (0.3.0): budgeted sessions must not lose ops.

Gap (pre-registered in the pipeline work dir before measuring): plan_sync
selects a non-contiguous subset under a byte budget, but the 0.2.0 client
merged every pulled op's seq into its vector clock, and ops_since treats
clock entry N as "seen everything <= N". Deferred ops below a selected
seq were therefore never offered again. Compaction also dropped
intermediate ops without merging their fields into the survivor, despite
the scheduler comment claiming the caller did.

Replay: the 7,322 human arwiki edits (bots excluded, as in
scripts/benchmark.py) as hub ops — site = editor, record = title,
per-site seq in timestamp order, ages preserved relative to replay end.
Field assignment is synthetic and disclosed: each op sets one of four
rotating fields f{revid % 4} to its revid, modelling field-level deltas.
Repeated budgeted sessions, then one final unlimited session. Legacy
protocol is reproduced faithfully below; the fixed protocol uses the
shipped plan_sync (field-merged compaction + covered_clock + seen-op
exceptions). Before the 0.3.0 fix, plan_sync has no covered_clock and
the "fixed" leg falls back to the legacy clock merge, showing the loss.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from jaryan.model import Operation, materialise  # noqa: E402
from jaryan.scheduler import PendingOp, jaryan_schedule  # noqa: E402
from jaryan.server import plan_sync  # noqa: E402
from jaryan.store import Store  # noqa: E402

BUDGET = 30_000
MAX_SESSIONS = 300


def load_ops(path):
    rows = [json.loads(l) for l in open(path, encoding="utf-8")]
    rows = [r for r in rows if "bot" not in r]
    rows.sort(key=lambda r: r["timestamp"])
    def ts(r):
        return datetime.fromisoformat(
            r["timestamp"].replace("Z", "+00:00")).timestamp()
    end = ts(rows[-1])
    now = time.time()
    seq = collections.Counter()
    ops = []
    for r in rows:
        seq[r["user"]] += 1
        op = Operation.new(r["title"], r["user"], seq[r["user"]],
                           {f"f{r['revid'] % 4}": r["revid"]})
        op.created_at = now - (end - ts(r))
        ops.append(op)
    return ops


def legacy_plan(store, peer_clock, budget):
    """0.2.0 plan_sync, reproduced: compaction, no field merge."""
    pending = store.ops_since(peer_clock)
    now = time.time()
    by_id = {op.op_id: op for op in pending}
    last_for_record, deps = {}, {}
    for op in sorted(pending, key=lambda o: (o.created_at, o.seq)):
        prev = last_for_record.get(op.record_id)
        deps[op.op_id] = {prev} if prev else set()
        last_for_record[op.record_id] = op.op_id
    items = [PendingOp(op_id=op.op_id, site_id=op.site_id,
                       cost=op.wire_bytes, priority=op.priority,
                       age_seconds=max(0.0, now - op.created_at),
                       deps=deps[op.op_id], record_id=op.record_id)
             for op in pending]
    sched = jaryan_schedule(items, budget)
    return {"operations": [by_id[i].to_dict() for i in sched.selected],
            "sent_bytes": sched.total_cost,
            "deferred_count": len(by_id) - len(sched.selected)}


def run_protocol(ops, fixed):
    store = Store(":memory:")
    store.apply_ops(ops)
    clock, seen = {}, set()
    delivered, accounted = [], set()
    sent_bytes = duplicate_bytes = sessions = 0
    delivered_ids = set()
    budgets = [BUDGET] * MAX_SESSIONS + [10 ** 9]
    for budget in budgets:
        sessions += 1
        if fixed:
            try:
                plan = plan_sync(store, clock, budget,
                                 seen_op_ids=sorted(seen))
            except TypeError:  # pre-0.3.0 hub: no coverage protocol
                plan = plan_sync(store, clock, budget)
        else:
            plan = legacy_plan(store, clock, budget)
        sent_bytes += plan["sent_bytes"]
        for raw in plan["operations"]:
            op = Operation.from_dict(raw)
            if op.op_id in delivered_ids:
                duplicate_bytes += op.wire_bytes
            delivered_ids.add(op.op_id)
            delivered.append(op)
            accounted.add(op.op_id)
        accounted.update(plan.get("compacted_op_ids", []))
        if fixed and "covered_clock" in plan:
            for site, n in plan["covered_clock"].items():
                if n > clock.get(site, 0):
                    clock[site] = n
            # seen exceptions: pulled ops above contiguous coverage
            by_id = {o.op_id: o for o in ops}
            seen = {oid for oid in delivered_ids
                    if by_id[oid].seq > clock.get(by_id[oid].site_id, 0)}
        else:  # legacy client: merge every pulled seq
            for raw in plan["operations"]:
                if raw["seq"] > clock.get(raw["site_id"], 0):
                    clock[raw["site_id"]] = raw["seq"]
        if budget < 10 ** 9 and plan["deferred_count"] == 0:
            break
        if budget >= 10 ** 9:
            break
    hub = materialise(ops)
    got = materialise(delivered)
    differing = sum(1 for rid, st in hub.items()
                    if rid not in got or got[rid].digest() != st.digest())
    return {
        "sessions": sessions,
        "sent_bytes": sent_bytes,
        "duplicate_bytes": duplicate_bytes,
        "duplicate_share": round(duplicate_bytes / max(sent_bytes, 1), 4),
        "ops_total": len(ops),
        "ops_accounted": len(accounted),
        "ops_unreachable": len(ops) - len(accounted),
        "records_total": len(hub),
        "records_differing_from_hub": differing,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(
        os.path.dirname(__file__), "..", "..", "jaryan-work",
        "arwiki_recentchanges.jsonl"))
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    ops = load_ops(args.data)
    result = {
        "workload": ("7,322 human arwiki edits replayed as hub ops "
                     "(site=editor, record=title); synthetic rotating "
                     "field assignment f{revid%4}, disclosed"),
        "budget_bytes_per_session": BUDGET,
        "legacy_0_2_0": run_protocol(ops, fixed=False),
        "fixed_0_3_0": run_protocol(ops, fixed=True),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
