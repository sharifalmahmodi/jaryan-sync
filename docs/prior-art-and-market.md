# Prior art, gap and market

## Suffering, quantified (named sources)
- ITU *Facts and Figures 2024*: 2.6B people offline (32%), 1.8B rural;
  low-income countries 27% online vs 93% high-income.
- UNICEF–ITU Giga: roughly half of ~6M schools offline (~500M children).
- DHIS2: ministries of health in 75–80+ LMICs, ~3.2B people covered; its
  offline guidance includes carrying devices to district offices to sync.
- Yemen design point: ~18% internet use; 5 GB basket ≈ 7.8% of GNI per
  capita (2024) vs the 2% affordability target.

## Prior art — what exists, and the specific gap
| System | Does well | Gap Jaryan targets |
|---|---|---|
| CouchDB / PouchDB | Revision-tree replication | No byte budget; conflicts left to app |
| RxDB | Client DB + replication plugins | No budgeted value scheduling |
| Automerge / Yjs | Merge semantics | No server, budgets, auth, console |
| PowerSync / Electric | Postgres→SQLite partial sync | Cloud-priced ($49–599/mo), read-path focus, no re-edit ML |
| DHIS2 / ODK / Kobo / CommCare | Field data collection at scale | All-pending sync; no budgeted selection |
| Prioritised transfer research (e.g. MIT ICEDB) | Scheduling under constraints | Not productised Arabic-first self-host |

**Claim, bounded to searched sources:** no shipped self-hostable system
combines (1) hard byte budget as a first-class sync input, (2) compaction +
causal closure + staleness + fairness value scheduling, (3) ML re-edit
prediction, and (4) Arabic-first self-host (RTL console, Arabic-aware
delta, single-file SQLite) for clinics/schools/NGOs. Each ingredient
exists somewhere; the combination for this operator is the gap. Jaryan is
not claimed to be the first offline sync engine — it is not.

## Payer and pricing evidence
ODK 2M+ users, Kobo 35k+ nonprofits, CommCare 1M+ frontline workers prove
demand. Comparable pricing clusters at $100–700/mo/org (ODK Cloud
$199–499, CommCare $100–1,000, PowerSync $49–599; Kobo free for nonprofits).
Model: MIT open core (self-host free forever) + paid deployment, training
and support for NGO programmes and ministry digital-health units — the
buyer who already pays for DHIS2/ODK implementation. No fake revenue is
claimed; there are no customers yet. Payment collection from Yemen is a
known friction to solve after a first pilot, not a reason to reject the
market.

## Objections, answered
- "Just use DHIS2/ODK" — Jaryan is the transport layer under such apps,
  not a form builder; it can sit beneath them.
- "Bandwidth is getting cheaper" — the 2.6B-offline figure says otherwise
  for the target operator; budgets also cover satellite/2G windows.
- "ML is overkill" — the model is 11 coefficients, interpretable, and its
  ablation is printed; compaction alone still beats baselines.
