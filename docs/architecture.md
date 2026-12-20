# Architecture

## Layers
| Layer | Module | Responsibility |
|---|---|---|
| Model | `model.py` | Operations, vector clocks, field-LWW merge, digests |
| Delta | `delta.py` | rsync-style block delta + Arabic cosmetic detection |
| ML | `hotness.py` | Hot-record logistic model (from scratch), AUC/AP |
| Scheduler | `scheduler.py` | JARYAN + baselines + exact DP verifier |
| Store | `store.py` | SQLite: ops log, records, sites, tokens, audit, sessions; migrations; incremental materialisation |
| Hub | `server.py` | HTTP API, sync planner, Arabic RTL console, metrics |
| Client | `client.py` | Offline queue SDK; local JARYAN for the push leg |
| CLI | `cli.py` | init / serve / demo / loadtest |

## Decisions (ADR summary)
1. **Zero dependencies, stdlib only.** The operator is a district office
   with a laptop and no package mirror. Rejected: FastAPI/Postgres
   (install friction), Rust/Go rewrite (iteration speed now, port later).
2. **SQLite single file.** Backup = copy file; restore = copy back.
   Rejected: embedded document DBs (opaque), Postgres (ops burden).
3. **Field-level LWW, not text CRDT.** Records are forms, not documents;
   Automerge/Yjs solve a harder problem at higher metadata cost.
4. **Budget as API input.** `/sync/plan {clock, budget_bytes}` returns the
   selection *and* the deferral list — operators can explain every byte.
5. **Compaction before scheduling** (benchmark-driven, see algorithms.md).
6. **Incremental materialisation** with a replay-equivalence test; the ops
   log remains the source of truth after restart.

## Data flow
Write locally → queue (SQLite) → link appears → client runs JARYAN on its
queue for the push budget → hub ingests idempotently, rematerialises,
audits → client asks hub to plan the pull leg with the same budget →
deferred ops stay queued for the next window. A dropped link mid-session
loses nothing: ops are idempotent and queues clear only on acknowledgement.

## Scaling limits (honest)
Single-process hub; ~4.7k ops/s measured. Plan cost grows with pending
backlog. Intended topology is one hub per district/programme (tens of
sites), hubs federating later — not one global hub.
