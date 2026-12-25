#!/usr/bin/env python3
"""Identity-contract benchmark (0.4.0): a site token must only push
its own site's ops, and op identity conflicts must refuse by name.

Gap (pre-registered before measuring, bars B1-B8): POST /ops
authenticated a site token but never bound op.site_id to it, so site
A could push ops claiming site B with arbitrary seq (clock/coverage
poisoning); INSERT OR IGNORE silently swallowed same-op_id /
different-payload pushes as duplicates; two op_ids could share one
(site_id, seq) with seq_index hiding one; re-registering a site left
old tokens valid; a malformed op crashed the handler unnamed.

Legacy column is a LABELLED REPRODUCTION of pre-0.4.0 semantics, run
against the same scenario constructions that were first measured
live on the real 0.3.0 HTTP hub (numbers must match that live run):
identity via the no-actor trusted path (the 0.3.0 server passed no
actor), conflicts via legacy_apply_ops below (the 0.3.0 INSERT OR
IGNORE ingest, reproduced because 0.4.0 refuses conflicts for every
actor including trusted local callers), token re-register via direct
token-row insertion without revocation, malformed via
Operation.from_dict. The fixed column runs the shipped 0.4.0 hub
over real HTTP on localhost.

Usage: python3 scripts/identity_contract_benchmark.py \
           --out docs/identity-contract.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from jaryan.model import Operation, canonical_json  # noqa: E402
from jaryan.server import serve  # noqa: E402
from jaryan.store import Store  # noqa: E402


def op(op_id, record, site, seq, fields):
    return Operation(op_id=op_id, record_id=record, site_id=site, seq=seq,
                     fields=fields, deps={}, priority=5,
                     created_at=1700000000.0)


def legacy_apply_ops(store, ops):
    """0.3.0 Store.apply_ops, reproduced: INSERT OR IGNORE, no checks."""
    accepted = duplicates = 0
    touched = set()
    with store._lock:
        for o in ops:
            cur = store.db.execute(
                "INSERT OR IGNORE INTO ops VALUES(?,?,?,?,?,?,?,?)",
                (o.op_id, o.record_id, o.site_id, o.seq, o.priority,
                 o.created_at, canonical_json(o.to_dict()).decode(),
                 time.time()))
            if cur.rowcount:
                accepted += 1
                touched.add(o.record_id)
            else:
                duplicates += 1
        new_by_record = {}
        for o in ops:
            if o.record_id in touched:
                new_by_record.setdefault(o.record_id, []).append(o)
        for record_id in touched:
            store._rematerialise(record_id, new_by_record.get(record_id, []))
        store.db.commit()
    return {"accepted": accepted, "duplicates": duplicates}


def legacy_add_site_token(store, site_id):
    """0.3.0 add_site token minting, reproduced: no revocation."""
    token = secrets.token_urlsafe(32)
    with store._lock:
        store.db.execute(
            "INSERT INTO tokens VALUES(?,?,?,?,0)",
            (hashlib.sha256(token.encode()).hexdigest(), site_id,
             "site", time.time()))
        store.db.commit()
    return token


def run_legacy():
    r = {}
    # B1 impersonation: no actor bound (0.3.0 server passed none).
    s = Store(":memory:")
    r["B1_impersonation"] = s.apply_ops(
        [op("evil-1", "victim-rec", "site-b", 9999, {"v": "attacker"})],
        actor=None)
    r["B1_clock_site_b"] = s.clock().get("site-b")
    r["B1_victim_record_values"] = s.get_record("victim-rec")["values"]
    # B2 op_id conflict, existing + within batch.
    s = Store(":memory:")
    legacy_apply_ops(s, [op("conflict-op", "conf-rec", "site-a", 10, {"v": 1})])
    r["B2_op_id_conflict_second_push"] = legacy_apply_ops(
        s, [op("conflict-op", "conf-rec", "site-a", 10, {"v": 2})])
    r["B2_stored_values"] = s.get_record("conf-rec")["values"]
    s = Store(":memory:")
    r["B2b_within_batch_op_id_conflict"] = legacy_apply_ops(s, [
        op("wb-op", "wb-rec", "site-a", 11, {"v": 1}),
        op("wb-op", "wb-rec", "site-a", 11, {"v": 2})])
    r["B2b_ops_stored"] = s.metrics()["operations"]
    # B3 (site, seq) collision, existing + within batch.
    s = Store(":memory:")
    legacy_apply_ops(s, [op("seq-op-1", "seq-rec-1", "site-a", 20, {"v": 1})])
    r["B3_site_seq_collision_second_push"] = legacy_apply_ops(
        s, [op("seq-op-2", "seq-rec-2", "site-a", 20, {"v": 2})])
    r["B3_ops_stored"] = s.metrics()["operations"]
    r["B3_seq_index_site_a_20"] = s.seq_index()["site-a"][20]
    s = Store(":memory:")
    r["B3b_within_batch_site_seq_collision"] = legacy_apply_ops(s, [
        op("wb-seq-1", "wb-seq-rec-1", "site-a", 21, {"v": 1}),
        op("wb-seq-2", "wb-seq-rec-2", "site-a", 21, {"v": 2})])
    r["B3b_ops_stored"] = s.metrics()["operations"]
    # B4 old token after re-register.
    s = Store(":memory:")
    token1 = s.add_site("site-a", "A")
    legacy_add_site_token(s, "site-a")  # 0.3.0 re-register mint
    r["B4_old_token_still_valid"] = s.authenticate(token1) is not None
    # B5 malformed op.
    try:
        Operation.from_dict({"record_id": "r"})
        r["B5_malformed"] = {"named_400": 0, "unnamed_exception": 0}
    except Exception as e:  # noqa: BLE001 - measuring the crash itself
        r["B5_malformed"] = {"named_400": 0, "unnamed_exception": 1,
                             "exception_type": type(e).__name__}
    # B6 controls.
    s = Store(":memory:")
    own = op("own-op", "own-rec", "site-a", 30, {"v": 1})
    r["B6a_own_site"] = legacy_apply_ops(s, [own])
    r["B6b_exact_duplicate"] = legacy_apply_ops(s, [own])
    r["B6c_admin_foreign_site"] = legacy_apply_ops(
        s, [op("admin-op", "admin-rec", "site-b", 40, {"v": 1})])
    # B8 admin conflict (legacy: silently duplicate).
    r["B8_admin_op_id_conflict"] = legacy_apply_ops(
        s, [op("own-op", "own-rec", "site-a", 30, {"v": 99})])
    # B7 mixed batches: everything writable gets written.
    s = Store(":memory:")
    r["B7_foreign_mixed_batch"] = legacy_apply_ops(s, [
        op("valid-1", "valid-rec-1", "site-a", 50, {"v": 1}),
        op("foreign-1", "foreign-rec", "site-b", 51, {"v": 1})])
    r["B7_ops_after_foreign_mixed"] = s.metrics()["operations"]
    legacy_apply_ops(s, [op("pre-op", "pre-rec", "site-a", 52, {"v": 1})])
    r["B7_conflict_mixed_batch"] = legacy_apply_ops(s, [
        op("valid-2", "valid-rec-2", "site-a", 53, {"v": 1}),
        op("pre-op", "pre-rec", "site-a", 52, {"v": 2})])
    r["B7_ops_final"] = s.metrics()["operations"]
    r["B7_valid_companion_written"] = \
        s.get_record("valid-rec-2") is not None
    return r


def call(hub, method, path, token=None, body=None):
    req = urllib.request.Request(
        hub + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}" if token else "",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return {"status": resp.status,
                    "body": json.loads(resp.read() or b"{}")}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            parsed = json.loads(raw or b"{}")
        except Exception:
            parsed = raw.decode(errors="replace")
        return {"status": e.code, "body": parsed}
    except Exception as e:  # noqa: BLE001 - a dropped connection is data
        return {"status": None, "exception": f"{type(e).__name__}: {e}"}


def fresh_hub():
    store = Store(":memory:")
    admin = store.add_admin_token()
    tok_a = store.add_site("site-a", "A")
    store.add_site("site-b", "B")
    httpd = serve(store, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return store, admin, tok_a, httpd, \
        f"http://127.0.0.1:{httpd.server_address[1]}"


def push(hub, token, ops):
    return call(hub, "POST", "/ops", token,
                {"operations": [o.to_dict() for o in ops]})


def run_fixed():
    r = {}
    store, admin, ta, httpd, hub = fresh_hub()
    r["B1_impersonation"] = push(hub, ta, [
        op("evil-1", "victim-rec", "site-b", 9999, {"v": "attacker"})])
    r["B1_clock"] = store.clock()
    r["B1_ops_stored"] = store.metrics()["operations"]
    r["B1_victim_record"] = store.get_record("victim-rec")
    httpd.shutdown()

    store, admin, ta, httpd, hub = fresh_hub()
    push(hub, ta, [op("conflict-op", "conf-rec", "site-a", 10, {"v": 1})])
    r["B2_op_id_conflict_second_push"] = push(hub, ta, [
        op("conflict-op", "conf-rec", "site-a", 10, {"v": 2})])
    r["B2_ops_stored"] = store.metrics()["operations"]
    r["B2_stored_values"] = store.get_record("conf-rec")["values"]
    httpd.shutdown()

    store, admin, ta, httpd, hub = fresh_hub()
    r["B2b_within_batch_op_id_conflict"] = push(hub, ta, [
        op("wb-op", "wb-rec", "site-a", 11, {"v": 1}),
        op("wb-op", "wb-rec", "site-a", 11, {"v": 2})])
    r["B2b_ops_stored"] = store.metrics()["operations"]
    httpd.shutdown()

    store, admin, ta, httpd, hub = fresh_hub()
    push(hub, ta, [op("seq-op-1", "seq-rec-1", "site-a", 20, {"v": 1})])
    r["B3_site_seq_collision_second_push"] = push(hub, ta, [
        op("seq-op-2", "seq-rec-2", "site-a", 20, {"v": 2})])
    r["B3_ops_stored"] = store.metrics()["operations"]
    httpd.shutdown()

    store, admin, ta, httpd, hub = fresh_hub()
    r["B3b_within_batch_site_seq_collision"] = push(hub, ta, [
        op("wb-seq-1", "wb-seq-rec-1", "site-a", 21, {"v": 1}),
        op("wb-seq-2", "wb-seq-rec-2", "site-a", 21, {"v": 2})])
    r["B3b_ops_stored"] = store.metrics()["operations"]
    httpd.shutdown()

    store, admin, ta, httpd, hub = fresh_hub()
    token2 = store.add_site("site-a", "A again")  # rotation
    r["B4_old_token_still_valid"] = store.authenticate(ta) is not None
    r["B4_old_token_http"] = push(hub, ta, [
        op("rot-op", "rot-rec", "site-a", 1, {"v": 1})])
    r["B4_new_token_http"] = push(hub, token2, [
        op("rot-op", "rot-rec", "site-a", 1, {"v": 1})])
    r["B4_rotation_audit_rows"] = store.db.execute(
        "SELECT COUNT(*) FROM audit WHERE action='site.token_rotated'"
    ).fetchone()[0]
    httpd.shutdown()

    store, admin, ta, httpd, hub = fresh_hub()
    r["B5_malformed"] = call(hub, "POST", "/ops", ta,
                             {"operations": [{"record_id": "r"}]})
    r["B5_health_after"] = call(hub, "GET", "/health")
    r["B5_ops_stored"] = store.metrics()["operations"]
    httpd.shutdown()

    store, admin, ta, httpd, hub = fresh_hub()
    own = op("own-op", "own-rec", "site-a", 30, {"v": 1})
    r["B6a_own_site"] = push(hub, ta, [own])
    r["B6b_exact_duplicate"] = push(hub, ta, [own])
    r["B6c_admin_foreign_site"] = push(hub, admin, [
        op("admin-op", "admin-rec", "site-b", 40, {"v": 1})])
    r["B8_admin_op_id_conflict"] = push(hub, admin, [
        op("own-op", "own-rec", "site-a", 30, {"v": 99})])
    r["B6_ops_stored"] = store.metrics()["operations"]
    httpd.shutdown()

    store, admin, ta, httpd, hub = fresh_hub()
    r["B7_foreign_mixed_batch"] = push(hub, ta, [
        op("valid-1", "valid-rec-1", "site-a", 50, {"v": 1}),
        op("foreign-1", "foreign-rec", "site-b", 51, {"v": 1})])
    r["B7_ops_after_foreign_mixed"] = store.metrics()["operations"]
    push(hub, ta, [op("pre-op", "pre-rec", "site-a", 52, {"v": 1})])
    r["B7_conflict_mixed_batch"] = push(hub, ta, [
        op("valid-2", "valid-rec-2", "site-a", 53, {"v": 1}),
        op("pre-op", "pre-rec", "site-a", 52, {"v": 2})])
    r["B7_ops_final"] = store.metrics()["operations"]
    r["B7_valid_companion_written"] = \
        store.get_record("valid-rec-2") is not None
    httpd.shutdown()
    return r


def bars(legacy, fixed):
    """Pre-registered bars, evaluated as written — tripped or not."""
    def bar(id_, desc, tripped, holds):
        return {"id": id_, "bar": desc,
                "tripped_on_legacy": bool(tripped),
                "holds_after_fix": bool(holds)}
    return [
        bar("B1", "impersonation accepted + clock poisoned to 9999",
            legacy["B1_impersonation"]["accepted"] == 1
            and legacy["B1_clock_site_b"] == 9999,
            fixed["B1_impersonation"]["status"] == 403
            and fixed["B1_impersonation"]["body"].get("error")
            == "OpIdentityError" and fixed["B1_ops_stored"] == 0
            and "site-b" not in fixed["B1_clock"]),
        bar("B2", "op_id conflict silently counted as duplicate",
            legacy["B2_op_id_conflict_second_push"]
            == {"accepted": 0, "duplicates": 1},
            fixed["B2_op_id_conflict_second_push"]["status"] == 409
            and fixed["B2_op_id_conflict_second_push"]["body"].get("error")
            == "OpConflictError" and fixed["B2_ops_stored"] == 1),
        bar("B2b", "within-batch op_id conflict silently swallowed",
            legacy["B2b_within_batch_op_id_conflict"]
            == {"accepted": 1, "duplicates": 1},
            fixed["B2b_within_batch_op_id_conflict"]["status"] == 409
            and fixed["B2b_ops_stored"] == 0),
        bar("B3", "(site_id, seq) collision: both ops stored",
            legacy["B3_site_seq_collision_second_push"]["accepted"] == 1
            and legacy["B3_ops_stored"] == 2,
            fixed["B3_site_seq_collision_second_push"]["status"] == 409
            and fixed["B3_ops_stored"] == 1),
        bar("B3b", "within-batch (site_id, seq) collision: both stored",
            legacy["B3b_within_batch_site_seq_collision"]["accepted"] == 2
            and legacy["B3b_ops_stored"] == 2,
            fixed["B3b_within_batch_site_seq_collision"]["status"] == 409
            and fixed["B3b_ops_stored"] == 0),
        bar("B4", "old token valid after site re-register",
            legacy["B4_old_token_still_valid"] is True,
            fixed["B4_old_token_still_valid"] is False
            and fixed["B4_old_token_http"]["status"] == 401
            and fixed["B4_new_token_http"]["status"] == 200
            and fixed["B4_rotation_audit_rows"] == 1),
        bar("B5", "malformed op: unnamed crash, no named 400",
            legacy["B5_malformed"]["unnamed_exception"] == 1
            and legacy["B5_malformed"]["named_400"] == 0,
            fixed["B5_malformed"]["status"] == 400
            and fixed["B5_malformed"]["body"].get("error")
            == "MalformedOperation" and fixed["B5_ops_stored"] == 0
            and fixed["B5_health_after"]["status"] == 200),
        bar("B6a", "control: own-site op accepted",
            legacy["B6a_own_site"] == {"accepted": 1, "duplicates": 0},
            fixed["B6a_own_site"]["status"] == 200
            and fixed["B6a_own_site"]["body"]
            == {"accepted": 1, "duplicates": 0}),
        bar("B6b", "control: exact duplicate counted as duplicate",
            legacy["B6b_exact_duplicate"]
            == {"accepted": 0, "duplicates": 1},
            fixed["B6b_exact_duplicate"]["status"] == 200
            and fixed["B6b_exact_duplicate"]["body"]
            == {"accepted": 0, "duplicates": 1}),
        bar("B6c", "control: admin may push for another site",
            legacy["B6c_admin_foreign_site"]["accepted"] == 1,
            fixed["B6c_admin_foreign_site"]["status"] == 200
            and fixed["B6c_admin_foreign_site"]["body"]["accepted"] == 1),
        bar("B7", "refused mixed batch writes nothing (atomic)",
            legacy["B7_foreign_mixed_batch"]["accepted"] == 2
            and legacy["B7_valid_companion_written"] is True,
            fixed["B7_foreign_mixed_batch"]["status"] == 403
            and fixed["B7_ops_after_foreign_mixed"] == 0
            and fixed["B7_conflict_mixed_batch"]["status"] == 409
            and fixed["B7_valid_companion_written"] is False),
        bar("B8", "admin not exempt from conflict checks",
            legacy["B8_admin_op_id_conflict"]
            == {"accepted": 0, "duplicates": 1},
            fixed["B8_admin_op_id_conflict"]["status"] == 409),
    ]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    legacy = run_legacy()
    fixed = run_fixed()
    result = {
        "workload": ("deterministic identity/conflict scenarios B1-B8 "
                     "(pre-registered); legacy = labelled reproduction "
                     "of 0.3.0 semantics matching the live 0.3.0 hub "
                     "measurement, fixed = shipped 0.4.0 hub over "
                     "real HTTP on localhost"),
        "legacy_0_3_0_reproduction": legacy,
        "fixed_0_4_0": fixed,
        "bars": bars(legacy, fixed),
        "residuals": [
            "actor=None direct Store callers (CLI/demo/benchmarks) are "
            "a trusted local path: exempt from identity binding, NOT "
            "from conflict checks; anyone who can call the Store "
            "directly already owns the database file",
            "admin token remains identity-exempt by design (hub "
            "operator importing on behalf of sites)",
            "a pre-0.4.0 log already containing a (site_id, seq) "
            "collision is not repaired; exact re-push of a stored op "
            "stays idempotent, new ops at a collided seq refuse",
        ],
        "headline_metrics": ("JARYAN scheduler / delta / clock-coverage "
                             "metrics not re-run in 0.4.0 and unchanged; "
                             "see docs/benchmarks.md, "
                             "docs/delta-integrity.json, "
                             "docs/clock-coverage.json"),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
