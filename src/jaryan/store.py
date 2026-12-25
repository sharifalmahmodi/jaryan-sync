"""SQLite persistence: operation log, materialised records, sites, tokens,
audit trail and metrics.  One file per deployment - a district office can
back the whole system up by copying a single file, and restore by copying
it back.  Schema is versioned with explicit migrations."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from .model import Operation, RecordState, canonical_json

SCHEMA_VERSION = 1


class OpIdentityError(Exception):
    """A site actor tried to push an op claiming a different site_id.

    Raised before any write (0.4.0 identity contract); the HTTP hub
    maps it to 403. Admin actors are exempt from identity binding;
    ``actor=None`` is the trusted local path (see Store.apply_ops).
    """


class OpConflictError(Exception):
    """An op conflicts with the log or its own batch (0.4.0).

    Either the same op_id carries a different canonical payload, or
    the same (site_id, seq) is claimed by a different op_id. Raised
    before any write, so a refused batch writes nothing; the HTTP
    hub maps it to 409. An identical re-push is not a conflict: it
    still counts as a duplicate.
    """

_MIGRATIONS = ["""
CREATE TABLE IF NOT EXISTS sites(
  site_id TEXT PRIMARY KEY, name TEXT, kind TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS tokens(
  token_hash TEXT PRIMARY KEY, site_id TEXT, role TEXT, created_at REAL,
  revoked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS ops(
  op_id TEXT PRIMARY KEY, record_id TEXT, site_id TEXT, seq INTEGER,
  priority INTEGER, created_at REAL, payload TEXT, received_at REAL);
CREATE INDEX IF NOT EXISTS idx_ops_record ON ops(record_id);
CREATE INDEX IF NOT EXISTS idx_ops_site_seq ON ops(site_id, seq);
CREATE TABLE IF NOT EXISTS records(
  record_id TEXT PRIMARY KEY, values_json TEXT, deleted INTEGER,
  digest TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor TEXT, action TEXT,
  detail TEXT);
CREATE TABLE IF NOT EXISTS sync_sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, site_id TEXT,
  budget_bytes INTEGER, sent_bytes INTEGER, ops_sent INTEGER,
  ops_deferred INTEGER, value_delivered REAL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""]


class Store:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._state_cache = {}  # record_id -> RecordState (incremental merge)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self._lock:
            for mig in _MIGRATIONS:
                self.db.executescript(mig)
            self.db.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version',?)",
                (str(SCHEMA_VERSION),))
            self.db.commit()

    # -- sites & auth -------------------------------------------------------
    def add_site(self, site_id: str, name: str, kind: str = "clinic") -> str:
        """Register a site and return its bearer token (shown once).

        Re-registering an existing site ROTATES its credential
        (0.4.0): every prior token for the site is revoked before the
        new one is minted, and the rotation is audit-logged. Before
        0.4.0 the old tokens stayed valid alongside the new one.
        """
        token = secrets.token_urlsafe(32)
        with self._lock:
            cur = self.db.execute(
                "UPDATE tokens SET revoked=1 WHERE site_id=? AND revoked=0 "
                "AND role='site'", (site_id,))
            revoked = cur.rowcount
            self.db.execute(
                "INSERT OR REPLACE INTO sites VALUES(?,?,?,?)",
                (site_id, name, kind, time.time()))
            self.db.execute(
                "INSERT INTO tokens VALUES(?,?,?,?,0)",
                (hashlib.sha256(token.encode()).hexdigest(), site_id,
                 "site", time.time()))
            self.db.commit()
        self.audit("admin", "site.add", site_id)
        if revoked:
            self.audit("admin", "site.token_rotated",
                       f"{site_id} revoked_prior_tokens={revoked}")
        return token

    def add_admin_token(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self.db.execute(
                "INSERT INTO tokens VALUES(?,?,?,?,0)",
                (hashlib.sha256(token.encode()).hexdigest(), "__admin__",
                 "admin", time.time()))
            self.db.commit()
        return token

    def authenticate(self, token: Optional[str]) -> Optional[Dict[str, str]]:
        if not token:
            return None
        h = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            row = self.db.execute(
                "SELECT site_id, role FROM tokens WHERE token_hash=? AND revoked=0",
                (h,)).fetchone()
        return dict(row) if row else None

    def list_sites(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM sites ORDER BY site_id")]

    # -- operations ---------------------------------------------------------
    @staticmethod
    def _actor_site(actor) -> Optional[str]:
        """Site an actor is bound to, or None if not identity-bound.

        ``actor`` may be the dict ``authenticate()`` returns, a bare
        site_id string, ``"admin"``/``"__admin__"``, or None. Admin
        actors and None are not identity-bound; None is the trusted
        local path (CLI/demo/benchmarks/direct in-process callers)
        and keeps pre-0.4.0 identity semantics — a declared residual:
        anyone who can call the Store directly already owns the file.
        Conflict checks apply to every actor, admin and trusted
        included.
        """
        if actor is None:
            return None
        if isinstance(actor, dict):
            if actor.get("role") == "admin":
                return None
            if not actor.get("site_id"):
                raise OpIdentityError(
                    "actor has no site_id and is not admin; refusing "
                    "to treat it as identity-exempt")
            return actor.get("site_id")
        if actor in ("admin", "__admin__"):
            return None
        return str(actor)

    def _validate_batch(self, ops: List[Operation], actor) -> None:
        """Identity + conflict contract for a whole batch (0.4.0).

        Runs before any write, so a refusal is atomic: zero partial
        writes, including valid companion ops in the same batch.
        Caller must hold the lock.
        """
        bound_site = self._actor_site(actor)
        if bound_site is not None:
            for op in ops:
                if op.site_id != bound_site:
                    raise OpIdentityError(
                        f"actor site {bound_site!r} may not push op "
                        f"{op.op_id!r} claiming site_id {op.site_id!r}")
        payloads = [canonical_json(op.to_dict()).decode() for op in ops]
        # Within-batch conflicts.
        by_op_id: Dict[str, str] = {}
        by_site_seq: Dict[Any, str] = {}
        for op, payload in zip(ops, payloads):
            seen_payload = by_op_id.setdefault(op.op_id, payload)
            if seen_payload != payload:
                raise OpConflictError(
                    f"op_id {op.op_id!r} appears in the batch with "
                    f"different payloads")
            seen_op = by_site_seq.setdefault((op.site_id, op.seq), op.op_id)
            if seen_op != op.op_id:
                raise OpConflictError(
                    f"(site_id={op.site_id!r}, seq={op.seq}) is claimed "
                    f"by both op_id {seen_op!r} and {op.op_id!r} "
                    f"in the batch")
        if not ops:
            return
        # Against the stored log: same op_id, different payload.
        existing_payload: Dict[str, str] = {}
        op_ids = list(by_op_id)
        for i in range(0, len(op_ids), 500):
            chunk = op_ids[i:i + 500]
            marks = ",".join("?" for _ in chunk)
            for op_id, payload in self.db.execute(
                    f"SELECT op_id, payload FROM ops WHERE op_id IN ({marks})",
                    chunk):
                existing_payload[op_id] = payload
        for op, payload in zip(ops, payloads):
            stored = existing_payload.get(op.op_id)
            if stored is not None and stored != payload:
                raise OpConflictError(
                    f"op_id {op.op_id!r} already exists with a "
                    f"different payload")
        # Against the stored log: same (site_id, seq), different op_id.
        # An exact duplicate of a stored op is exempt from this check
        # so re-pushing stays idempotent even over a pre-0.4.0 log
        # that already contains a collision.
        ops_by_site: Dict[str, list] = {}
        for op in ops:
            ops_by_site.setdefault(op.site_id, []).append(op)
        for site_id, site_ops in ops_by_site.items():
            stored_seq: Dict[int, set] = {}
            for seq, op_id in self.db.execute(
                    "SELECT seq, op_id FROM ops WHERE site_id=?",
                    (site_id,)):
                stored_seq.setdefault(seq, set()).add(op_id)
            for op in site_ops:
                if existing_payload.get(op.op_id) == by_op_id[op.op_id]:
                    continue  # exact duplicate: idempotent re-push
                others = stored_seq.get(op.seq, set()) - {op.op_id}
                if others:
                    raise OpConflictError(
                        f"(site_id={op.site_id!r}, seq={op.seq}) already "
                        f"belongs to op_id {sorted(others)[0]!r}, "
                        f"not {op.op_id!r}")

    def apply_ops(self, ops: List[Operation], actor=None) -> Dict[str, int]:
        """Idempotently ingest operations and rematerialise touched records.

        Identity contract (0.4.0): when ``actor`` is a site (dict from
        ``authenticate()`` or bare site_id), every op's site_id must
        equal it or OpIdentityError is raised with zero writes. Admin
        actors are exempt from identity binding but not from the
        conflict contract (OpConflictError: same op_id with a
        different canonical payload, or same (site_id, seq) with a
        different op_id, against the log or within the batch —
        validated for the whole batch before any write). Identical
        re-pushes still count as duplicates. ``actor=None`` is the
        trusted local path used by the CLI, demo and benchmarks; it
        skips identity binding (declared residual) but not conflicts.
        """
        accepted = duplicates = 0
        touched = set()
        with self._lock:
            self._validate_batch(ops, actor)
            for op in ops:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO ops VALUES(?,?,?,?,?,?,?,?)",
                    (op.op_id, op.record_id, op.site_id, op.seq, op.priority,
                     op.created_at, canonical_json(op.to_dict()).decode(),
                     time.time()))
                if cur.rowcount:
                    accepted += 1
                    touched.add(op.record_id)
                else:
                    duplicates += 1
            new_by_record = {}
            for op in ops:
                if op.record_id in touched:
                    new_by_record.setdefault(op.record_id, []).append(op)
            for record_id in touched:
                self._rematerialise(record_id, new_by_record.get(record_id, []))
            self.db.commit()
        return {"accepted": accepted, "duplicates": duplicates}

    def _rematerialise(self, record_id: str, new_ops=()) -> None:
        # Incremental merge: field-level LWW merge is commutative and
        # idempotent, so applying only the new ops to the cached state is
        # equivalent to replaying the whole log (verified in tests).  The
        # cache is rebuilt from the log once after a restart.
        state = self._state_cache.get(record_id)
        if state is None:
            state = RecordState(record_id)
            rows = self.db.execute(
                "SELECT payload FROM ops WHERE record_id=?", (record_id,))
            for (payload,) in rows:
                state.apply(Operation.from_dict(json.loads(payload)))
            self._state_cache[record_id] = state
        else:
            for op in new_ops:
                state.apply(op)
        self.db.execute(
            "INSERT OR REPLACE INTO records VALUES(?,?,?,?,?)",
            (record_id, json.dumps(state.values(), ensure_ascii=False),
             1 if state.deleted else 0, state.digest(), time.time()))

    def ops_since(self, clock: Dict[str, int], limit: int = 10000) -> List[Operation]:
        """Operations a peer with ``clock`` has not seen (delta-state sync)."""
        # SQL-side causal filter: an op is unseen iff its per-site sequence
        # exceeds the peer clock entry for its site (sites absent from the
        # clock have seen nothing).
        with self._lock:
            if clock:
                conds = " OR ".join("(site_id=? AND seq>?)" for _ in clock)
                params = [v for kv in clock.items() for v in kv]
                known = ",".join("?" for _ in clock)
                sql = (f"SELECT payload FROM ops WHERE {conds} "
                       f"OR site_id NOT IN ({known}) "
                       f"ORDER BY received_at LIMIT ?")
                rows = self.db.execute(sql, params + list(clock) + [limit]).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT payload FROM ops ORDER BY received_at LIMIT ?",
                    (limit,)).fetchall()
        return [Operation.from_dict(json.loads(r[0])) for r in rows]

    def seq_index(self) -> Dict[str, Dict[int, str]]:
        """site_id -> {seq: op_id} over the whole log (coverage checks)."""
        with self._lock:
            rows = self.db.execute(
                "SELECT site_id, seq, op_id FROM ops").fetchall()
        index: Dict[str, Dict[int, str]] = {}
        for site_id, seq, op_id in rows:
            index.setdefault(site_id, {})[seq] = op_id
        return index

    def clock(self) -> Dict[str, int]:
        with self._lock:
            rows = self.db.execute(
                "SELECT site_id, MAX(seq) FROM ops GROUP BY site_id").fetchall()
        return {s: m for s, m in rows}

    def get_record(self, record_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM records WHERE record_id=?", (record_id,)).fetchone()
        if not row:
            return None
        return {"record_id": record_id,
                "values": json.loads(row["values_json"]),
                "deleted": bool(row["deleted"]), "digest": row["digest"]}

    def list_records(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.db.execute(
                "SELECT record_id, values_json, deleted, digest FROM records "
                "ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [{"record_id": r[0], "values": json.loads(r[1]),
                 "deleted": bool(r[2]), "digest": r[3]} for r in rows]

    # -- sessions, audit, metrics -------------------------------------------
    def log_session(self, site_id: str, budget: int, sent_bytes: int,
                    ops_sent: int, ops_deferred: int, value: float) -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO sync_sessions(ts,site_id,budget_bytes,sent_bytes,"
                "ops_sent,ops_deferred,value_delivered) VALUES(?,?,?,?,?,?,?)",
                (time.time(), site_id, budget, sent_bytes, ops_sent,
                 ops_deferred, value))
            self.db.commit()

    def audit(self, actor: str, action: str, detail: str = "") -> None:
        with self._lock:
            self.db.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)",
                            (time.time(), actor, action, detail))
            self.db.commit()

    def metrics(self) -> Dict[str, Any]:
        with self._lock:
            q = lambda sql: self.db.execute(sql).fetchone()[0]
            return {
                "schema_version": SCHEMA_VERSION,
                "sites": q("SELECT COUNT(*) FROM sites"),
                "records": q("SELECT COUNT(*) FROM records"),
                "operations": q("SELECT COUNT(*) FROM ops"),
                "sync_sessions": q("SELECT COUNT(*) FROM sync_sessions"),
                "bytes_sent_total": q("SELECT COALESCE(SUM(sent_bytes),0) FROM sync_sessions"),
                "ops_deferred_total": q("SELECT COALESCE(SUM(ops_deferred),0) FROM sync_sessions"),
                "clock": self.clock(),
            }

    def recent_sessions(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM sync_sessions ORDER BY id DESC LIMIT ?", (limit,))]

    def close(self):
        with self._lock:
            self.db.close()
