#!/usr/bin/env python3
"""Tombstone-register benchmark (0.5.0): deletion must not be a latch.

Gap (pre-registered before measuring, bars B1-B6): RecordState.apply
only let deleted=True ops touch the __deleted__ register and never
unset self.deleted, so a record deleted then recreated by a later
(higher-stamp) write stayed deleted=True forever, and an older or
concurrent delete arriving after a newer write still killed the
record. plan_sync compaction compounded it: the survivor clone got
deleted=any(group), propagating a superseded delete over a recreate.

Legacy column is a LABELLED REPRODUCTION of pre-0.5.0 semantics
(latch materialise + any() compaction), run against the same
scenario constructions first measured live on the unmodified 0.4.0
code (numbers must match that live run). The fixed column runs the
shipped 0.5.0 model/store/plan_sync. Fix: the tombstone is an LWW
register like every field — every op votes deleted=op.deleted at
its stamp, maximum stamp wins; the compaction survivor carries the
max-stamp op's deleted value.

Usage: python3 scripts/tombstone_benchmark.py \
           --out docs/tombstone-register.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from jaryan.model import Operation, RecordState, materialise  # noqa: E402
from jaryan.server import plan_sync  # noqa: E402
from jaryan.store import Store  # noqa: E402


def op(op_id, seq, fields, deleted=False, site="clinic-a", deps=None):
    return Operation(op_id=op_id, record_id="rec-1", site_id=site,
                     seq=seq, fields=fields, deps=deps or {}, priority=5,
                     created_at=1700000000.0 + seq, deleted=deleted)


WRITE1 = op("w1", 1, {"name": "Amina", "visits": 1})
DELETE2 = op("d2", 2, {}, deleted=True, deps={"clinic-a": 1})
RECREATE3 = op("w3", 3, {"name": "Amina", "visits": 2},
               deps={"clinic-a": 2})
CONC_DELETE = op("db1", 1, {}, deleted=True, site="clinic-b")


def legacy_state(ops):
    """Pre-0.5.0 RecordState.apply, reproduced: one-way delete latch."""
    st = RecordState("rec-1")
    for o in ops:
        stamp = RecordState._stamp(o)
        if o.deleted:
            cur = st.fields.get("__deleted__")
            if cur is None or stamp > cur.stamp:
                from jaryan.model import FieldState
                st.fields["__deleted__"] = FieldState(True, stamp, o.op_id)
                st.deleted = True
        for name, value in o.fields.items():
            cur = st.fields.get(name)
            if cur is None or stamp > cur.stamp:
                from jaryan.model import FieldState
                st.fields[name] = FieldState(value, stamp, o.op_id)
    return {"deleted": st.deleted, "values": st.values(),
            "digest": st.digest()[:12]}


def fixed_state(ops):
    st = materialise(ops)["rec-1"]
    return {"deleted": st.deleted, "values": st.values(),
            "digest": st.digest()[:12]}


def compaction(ops, legacy):
    with tempfile.TemporaryDirectory() as td:
        store = Store(os.path.join(td, "hub.db"))
        store.apply_ops(ops)
        plan = plan_sync(store, {}, 10 ** 9)
        store.close()
    out = [{"op_id": o["op_id"], "deleted": o["deleted"],
            "fields": o["fields"]} for o in plan["operations"]]
    if legacy and len(ops) > 1:
        # Pre-0.5.0 clone.deleted = any(op.deleted for op in group).
        for o in out:
            o["deleted"] = any(x.deleted for x in ops)
    return out


def scenarios(state_fn, legacy):
    return {
        "B1_delete_then_recreate":
            state_fn([WRITE1, DELETE2, RECREATE3]),
        "B2_newer_write_then_older_delete":
            state_fn([WRITE1, RECREATE3, DELETE2]),
        "B2_reverse_order":
            state_fn([WRITE1, DELETE2, RECREATE3]),
        "B3_delete_latest": state_fn([WRITE1, DELETE2]),
        "B3_delete_first_arrival": state_fn([DELETE2, WRITE1]),
        "B4_concurrent_write_then_delete":
            state_fn([WRITE1, RECREATE3, CONC_DELETE]),
        "B4_concurrent_delete_then_write":
            state_fn([CONC_DELETE, WRITE1, RECREATE3]),
        "B5_compaction_delete_recreate":
            compaction([WRITE1, DELETE2, RECREATE3], legacy),
        "B5_compaction_write_delete":
            compaction([WRITE1, DELETE2], legacy),
    }


def bars(legacy, fixed):
    return {
        "B1_recreate_resurrects": {
            "legacy_deleted": legacy["B1_delete_then_recreate"]["deleted"],
            "fixed_deleted": fixed["B1_delete_then_recreate"]["deleted"],
            "fixed_values": fixed["B1_delete_then_recreate"]["values"],
            "pass": fixed["B1_delete_then_recreate"]["deleted"] is False},
        "B2_older_delete_cannot_kill_newer_write": {
            "legacy_deleted":
                legacy["B2_newer_write_then_older_delete"]["deleted"],
            "fixed_deleted":
                fixed["B2_newer_write_then_older_delete"]["deleted"],
            "orders_agree": (fixed["B2_newer_write_then_older_delete"]
                             ["digest"]
                             == fixed["B2_reverse_order"]["digest"]),
            "pass": (fixed["B2_newer_write_then_older_delete"]["deleted"]
                     is False
                     and fixed["B2_newer_write_then_older_delete"]["digest"]
                     == fixed["B2_reverse_order"]["digest"])},
        "B3_latest_delete_still_deletes": {
            "fixed_deleted": fixed["B3_delete_latest"]["deleted"],
            "orders_agree": (fixed["B3_delete_latest"]["digest"]
                             == fixed["B3_delete_first_arrival"]["digest"]),
            "pass": (fixed["B3_delete_latest"]["deleted"] is True
                     and fixed["B3_delete_first_arrival"]["deleted"]
                     is True)},
        "B4_concurrent_deterministic": {
            "legacy_deleted":
                legacy["B4_concurrent_write_then_delete"]["deleted"],
            "fixed_deleted":
                fixed["B4_concurrent_write_then_delete"]["deleted"],
            "orders_agree": (fixed["B4_concurrent_write_then_delete"]
                             ["digest"]
                             == fixed["B4_concurrent_delete_then_write"]
                             ["digest"]),
            "pass": (fixed["B4_concurrent_write_then_delete"]["digest"]
                     == fixed["B4_concurrent_delete_then_write"]["digest"])},
        "B5_compaction_survivor": {
            "legacy_delete_recreate":
                legacy["B5_compaction_delete_recreate"],
            "fixed_delete_recreate":
                fixed["B5_compaction_delete_recreate"],
            "fixed_write_delete": fixed["B5_compaction_write_delete"],
            "pass": (fixed["B5_compaction_delete_recreate"][0]["deleted"]
                     is False
                     and fixed["B5_compaction_write_delete"][0]["deleted"]
                     is True)},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args()
    legacy = scenarios(legacy_state, legacy=True)
    fixed = scenarios(fixed_state, legacy=False)
    result = {
        "benchmark": "tombstone register (0.5.0)",
        "method": ("legacy = labelled reproduction of pre-0.5.0 latch "
                   "semantics on the constructions first measured live "
                   "on unmodified 0.4.0; fixed = shipped 0.5.0 "
                   "model/store/plan_sync"),
        "legacy_0_4_0_reproduction": legacy,
        "fixed_0_5_0": fixed,
        "bars": bars(legacy, fixed),
        "residuals": [
            "a write that causally follows a delete resurrects the "
            "record by design (recreate); apps that must never "
            "resurrect should mint a new record_id",
            "concurrent delete-vs-write is decided by the total stamp "
            "order (causal depth, site_id, op_id), not by wall clock; "
            "the losing side's fields still merge per-field",
            "values() still returns merged fields for a deleted "
            "record (digest covers them); callers must honour the "
            "deleted flag",
        ],
        "headline_metrics": ("JARYAN scheduler / delta / clock-coverage "
                             "/ identity metrics not re-run in 0.5.0 "
                             "and unchanged; see docs/benchmarks.md, "
                             "docs/delta-integrity.json, "
                             "docs/clock-coverage.json, "
                             "docs/identity-contract.json"),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
