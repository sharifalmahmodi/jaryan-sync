"""Delta base-integrity benchmark (0.2.0).

Question: what happens when a delta is applied to the WRONG base — a stale
or diverged replica copy, the normal hazard of offline-first sync?

Protocol (pre-registered before the fix): for each of the 250 real Arabic
revision pairs, encode delta(old -> new), then apply it to the next pair's
old payload.  "Before" strips the SHA-256 digests, reproducing the pre-0.2.0
length-assert-only behaviour exactly; "after" uses the shipped delta.

Usage: python3 scripts/delta_integrity_benchmark.py \
           --pairs ../jaryan-work/arwiki_revision_pairs.json \
           --out docs/delta-integrity.json
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from jaryan.delta import DeltaBaseMismatch, apply_delta, encode_delta  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", required=True)
    ap.add_argument("--out", default="docs/delta-integrity.json")
    args = ap.parse_args()
    pairs = json.load(open(args.pairs, encoding="utf-8"))
    n = len(pairs)
    exact = 0
    before = {"silent_corrupt": 0, "raised": 0, "accidentally_right": 0}
    after = {"base_mismatch_raised": 0, "silent_corrupt": 0}
    wire = 0
    for i, p in enumerate(pairs):
        old, new = p["old"].encode(), p["new"].encode()
        delta = encode_delta(old, new)
        wire += min(delta.wire_bytes, len(new))
        if apply_delta(old, delta) == new:
            exact += 1
        wrong = pairs[(i + 1) % n]["old"].encode()
        legacy = dataclasses.replace(delta, base_sha256="", result_sha256="")
        try:
            out = apply_delta(wrong, legacy)
            key = "accidentally_right" if out == new else "silent_corrupt"
            before[key] += 1
        except Exception:
            before["raised"] += 1
        try:
            apply_delta(wrong, delta)
            after["silent_corrupt"] += 1
        except DeltaBaseMismatch:
            after["base_mismatch_raised"] += 1
    report = {
        "dataset": "250 real Arabic Wikipedia consecutive revision pairs",
        "pairs": n,
        "correct_base_exact_roundtrip": exact,
        "wrong_base_before_0_2_0": before,
        "wrong_base_after_0_2_0": after,
        "mean_delta_wire_bytes_incl_digests": round(wire / n),
        "digest_overhead_bytes_per_delta": 128,
        "note": "128 = two SHA-256 hex digests (base + result). Before "
                "behaviour reproduced by stripping digests from the same "
                "delta, which is exactly the pre-0.2.0 apply path.",
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
