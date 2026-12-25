# Operations & safety

## Run it
```bash
pip install . && jaryan init --db jaryan.db   # admin token shown once
jaryan serve --db jaryan.db --port 8790
# or: docker compose up
```
Console: `/console` (admin token). Metrics: `/metrics`. Health: `/health`.

## Backup / restore / rollback
The whole state is one SQLite file. Backup: copy it (WAL-safe: use
`sqlite3 jaryan.db ".backup backup.db"`). Restore: stop hub, replace file,
start. Rollback of a bad release: previous package + same DB file; schema
is versioned (`meta.schema_version`) and migrations are additive.

## Security posture
- Tokens hashed at rest (SHA-256), shown once; roles: admin / site.
- Identity contract (0.4.0): a site token may only push its own
  site's ops (403 `OpIdentityError`); op-identity conflicts refuse
  atomically (409 `OpConflictError`, zero partial writes);
  re-registering a site revokes its prior tokens (rotation);
  malformed ops return 400 naming the problem. Admin is exempt from
  identity binding, not from conflict checks. Direct `Store`
  callers without an actor are a trusted local path
  (identity-exempt, conflict-checked) — protect the DB file.
- Audit log for site registration, token rotation, op pushes and
  refused pushes; session ledger for syncs.
- v0.1 does **not** encrypt payloads; run behind TLS outside a LAN.
  Record-level encryption is roadmap, stated not implied.
- No telemetry, no external calls. Data sovereignty: the operator's file.

## Failure modes
| Failure | Behaviour |
|---|---|
| Link drops mid-sync | Idempotent ops; queue clears only on ack; resume next window |
| Hub disk full / crash | SQLite transactions; ops log replays materialisation |
| Clock skew at sites | Causal stamps, not wall-clock, decide merges |
| One site floods backlog | Fairness floor protects small sites |
| Hot record edited constantly | Compaction + re-edit discount; never permanent starvation |

## Runbook: a clinic says records are missing
1. `/console`: check the site's last session (budget vs sent vs deferred).
2. Deferred > 0 means the budget, not data loss — widen the window or
   raise priorities. 3. Check audit log for pushes. 4. Compare record
   digest hub vs client. 5. Escalate with session id + digests, never with
   patient payloads in tickets.
