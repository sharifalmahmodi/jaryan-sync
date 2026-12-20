#!/usr/bin/env python3
"""Real-data benchmark for Jaryan on Arabic Wikipedia edit history.

Data: ar.wikipedia.org recent-changes API (human edits only; bots excluded
and disclosed), fetched with scripts/fetch_data.py.  Wikipedia editing is
used as a *proxy workload* for human record-keeping under bursts - it is
not clinic data, and docs/benchmarks.md states that limit plainly.

Three measurements:
1. Hot-record model: predict re-edit of the same record within 6h.
   Temporal split; AUC/AP vs base rate and two heuristics.
2. Scheduling simulation: sync sessions every 3h with a hard byte budget
   (25% of pending wire cost).  Delivered value is measured from the data:
   an edit delivered while it is still the latest version 24h later counts
   1, a superseded edit counts 0.05.  JARYAN vs FIFO / priority / greedy
   density, plus ablations.  Unsent operations carry over, as in the field.
3. Delta encoding on real consecutive Arabic revision texts: full payload
   vs rsync-style block delta vs Jaryan's Arabic-aware layer (cosmetic
   edits detected and deferrable).
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from jaryan.delta import encode_delta, is_cosmetic_edit  # noqa: E402
from jaryan.hotness import (auc, average_precision, featurise,  # noqa: E402
                            train_logistic)
from jaryan.scheduler import (PendingOp, fifo, greedy_density,  # noqa: E402
                              jaryan_schedule, priority_first)

HORIZON_S = 6 * 3600


def ts(row):
    return datetime.fromisoformat(
        row["timestamp"].replace("Z", "+00:00")).timestamp()


def load_edits(path):
    rows = [json.loads(l) for l in open(path, encoding="utf-8")]
    total = len(rows)
    rows = [r for r in rows if "bot" not in r]
    rows.sort(key=lambda r: r["timestamp"])
    return rows, total


def build_dataset(rows):
    """Features + re-edit label per edit; last horizon window censored."""
    by_title = collections.defaultdict(list)
    for i, r in enumerate(rows):
        by_title[r["title"]].append(i)
    editor_counts = collections.Counter()
    X, y, meta = [], [], []
    end = ts(rows[-1])
    last_seen = {}
    title_times = collections.defaultdict(list)
    for i, r in enumerate(rows):
        t = ts(r)
        prev_t = last_seen.get(r["title"])
        minutes_since = (t - prev_t) / 60.0 if prev_t else 100000.0
        edits_day = sum(1 for x in title_times[r["title"]] if t - x <= 86400)
        editor_counts[r["user"]] += 1
        if t <= end - HORIZON_S:
            nxt = [j for j in by_title[r["title"]] if j > i]
            label = 1 if nxt and ts(rows[nxt[0]]) - t <= HORIZON_S else 0
            X.append(featurise(
                size=r["newlen"], prev_size=r.get("oldlen", 0),
                minutes_since_prev=minutes_since, edits_last_day=edits_day,
                editor_edits=editor_counts[r["user"]], is_bot=False,
                is_minor="minor" in r,
                hour=datetime.fromtimestamp(t).hour,
                is_new=r["type"] == "new"))
            y.append(label)
            meta.append((i, minutes_since, edits_day))
        last_seen[r["title"]] = t
        title_times[r["title"]].append(t)
    return X, y, meta


def hotness_benchmark(rows):
    X, y, meta = build_dataset(rows)
    split = int(0.7 * len(X))
    model = train_logistic(X[:split], y[:split], epochs=250)
    scores = [model.predict(x) for x in X[split:]]
    y_test = y[split:]
    recency = [-math.log1p(m[1]) for m in meta[split:]]
    burst = [m[2] for m in meta[split:]]
    return {
        "labelled_edits": len(X), "train": split, "test": len(y_test),
        "reedit_rate_test": round(sum(y_test) / len(y_test), 4),
        "model_auc": round(auc(scores, y_test), 4),
        "model_ap": round(average_precision(scores, y_test), 4),
        "recency_heuristic_auc": round(auc(recency, y_test), 4),
        "burst_heuristic_auc": round(auc(burst, y_test), 4),
        "weights": {k: round(v, 3) for k, v in
                    zip(["bias", "log_size", "size_change_ratio",
                         "log_minutes_since_prev", "edits_last_day",
                         "log_editor_edits", "is_bot", "is_minor",
                         "hour_sin", "hour_cos", "is_new"], model.weights)},
    }, model


def wire_cost(row):
    # Field-level delta estimate: fixed op overhead + changed bytes.
    return 180 + min(abs(row["newlen"] - row.get("oldlen", 0)), row["newlen"])


def scheduling_simulation(rows, model, budget_share=0.25, session_hours=3):
    """Replay the test period as budgeted sync sessions."""
    X, y, meta = build_dataset(rows)
    split = int(0.7 * len(X))
    test_idx = [m[0] for m in meta[split:]]
    reedit = {rows[meta[split + k][0]]["revid"]: model.predict(X[split + k])
              for k in range(len(meta) - split)}
    # ground-truth usefulness: still latest version 24h after the edit
    by_title = collections.defaultdict(list)
    for r in rows:
        by_title[r["title"]].append(r)
    useful = {}
    for r in rows:
        later = [x for x in by_title[r["title"]]
                 if ts(r) < ts(x) <= ts(r) + 24 * 3600]
        useful[r["revid"]] = 0.05 if later else 1.0

    strategies = {
        "fifo": lambda ops, b: fifo(ops, b),
        "priority_first": lambda ops, b: priority_first(ops, b),
        "greedy_density": lambda ops, b: greedy_density(ops, b),
        "jaryan": lambda ops, b: jaryan_schedule(ops, b),
        "jaryan_no_reedit": lambda ops, b: jaryan_schedule(ops, b, use_reedit=False),
        "jaryan_no_staleness": lambda ops, b: jaryan_schedule(ops, b, use_staleness=False),
        "jaryan_no_fairness": lambda ops, b: jaryan_schedule(ops, b, use_fairness=False),
        "jaryan_no_closure": lambda ops, b: jaryan_schedule(ops, b, use_closure=False),
        "jaryan_no_compaction": lambda ops, b: jaryan_schedule(ops, b, use_compaction=False),
    }
    results = {}
    start_t = ts(rows[test_idx[0]])
    end_t = ts(rows[test_idx[-1]])
    for name, fn in strategies.items():
        pending = {}          # revid -> row
        delivered_value = wasted_bytes = sent_bytes = sent_ops = 0
        cursor = 0
        session_t = start_t
        delivered_ids = set()
        while session_t <= end_t:
            while cursor < len(test_idx) and ts(rows[test_idx[cursor]]) <= session_t:
                r = rows[test_idx[cursor]]
                pending[r["revid"]] = r
                cursor += 1
            if pending:
                # causal chain: previous pending edit of same title
                last = {}
                ops = []
                for r in sorted(pending.values(), key=ts):
                    ops.append(PendingOp(
                        op_id=str(r["revid"]), site_id=r["user"],
                        cost=wire_cost(r), priority=5.0,
                        age_seconds=session_t - ts(r),
                        reedit_prob=reedit.get(r["revid"], 0.0),
                        deps={str(last[r["title"]])} if r["title"] in last else set(),
                        record_id=r["title"]))
                    last[r["title"]] = r["revid"]
                budget = int(budget_share * sum(o.cost for o in ops))
                sched = fn(ops, budget)
                for oid in sched.selected:
                    r = pending.pop(int(oid))
                    delivered_ids.add(oid)
                    delivered_value += useful[r["revid"]]
                    sent_bytes += wire_cost(r)
                    sent_ops += 1
                    if useful[r["revid"]] < 1.0:
                        wasted_bytes += wire_cost(r)
            if name.startswith("jaryan") and name != "jaryan_no_compaction":
                # compaction drops superseded intermediates locally; they
                # never need to cross and leave the pending set
                newest = {}
                for r in pending.values():
                    cur = newest.get(r["title"])
                    if cur is None or ts(r) > ts(cur):
                        newest[r["title"]] = r
                keep = {r["revid"] for r in newest.values()}
                pending = {k: v for k, v in pending.items() if k in keep}
            session_t += session_hours * 3600
        results[name] = {
            "delivered_value": round(delivered_value, 1),
            "sent_ops": sent_ops, "sent_bytes": sent_bytes,
            "wasted_bytes_share": round(wasted_bytes / max(sent_bytes, 1), 4),
            "value_per_kb": round(delivered_value / max(sent_bytes, 1) * 1000, 3),
            "still_pending": len(pending),
        }
    return results


def delta_benchmark(pairs_path):
    pairs = json.load(open(pairs_path, encoding="utf-8"))
    full = delta_bytes = cosmetic = cosmetic_bytes = 0
    for p in pairs:
        old, new = p["old"].encode(), p["new"].encode()
        full += len(new)
        d = encode_delta(old, new)
        delta_bytes += min(d.wire_bytes, len(new))
        if is_cosmetic_edit(p["old"], p["new"]):
            cosmetic += 1
            cosmetic_bytes += len(new)
    return {
        "revision_pairs": len(pairs),
        "full_payload_bytes": full,
        "delta_bytes": delta_bytes,
        "delta_saving_share": round(1 - delta_bytes / full, 4),
        "cosmetic_edits": cosmetic,
        "cosmetic_share": round(cosmetic / len(pairs), 4),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--out", default="evaluation.json")
    args = ap.parse_args()
    rows, total = load_edits(os.path.join(args.data_dir,
                                          "arwiki_recentchanges.jsonl"))
    hot, model = hotness_benchmark(rows)
    report = {
        "dataset": {
            "source": "ar.wikipedia.org recent-changes API",
            "window": [rows[0]["timestamp"], rows[-1]["timestamp"]],
            "edits_fetched": total, "human_edits_used": len(rows),
            "bot_edits_excluded": total - len(rows),
            "titles": len({r["title"] for r in rows}),
            "editors": len({r["user"] for r in rows}),
        },
        "hotness_model": hot,
        "scheduling_budget_25pct": scheduling_simulation(rows, model),
        "scheduling_budget_10pct": scheduling_simulation(rows, model, 0.10),
        "delta": delta_benchmark(os.path.join(
            args.data_dir, "arwiki_revision_pairs.json")),
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
