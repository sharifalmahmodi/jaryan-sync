"""Re-edit ("hot record") prediction - the ML signal inside JARYAN.

A record edited again within the next sync horizon makes the bytes spent
sending its current version largely wasted.  This module trains a small,
interpretable logistic-regression model *from scratch* (no ML library) on
real edit-history features so it can run on a clinic laptop or a Raspberry
Pi at a district office, and so every coefficient can be defended in an
audit.  Features are deliberately operational, not content-based:

  log record size, size-change ratio of the last edit, minutes since the
  previous edit of the same record, edits of this record in the last day,
  editor experience (edits by this editor in the window), bot/automation
  flag, minor-edit flag, hour-of-day (sin/cos), new-record flag.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

FEATURES = [
    "bias", "log_size", "size_change_ratio", "log_minutes_since_prev",
    "edits_last_day", "log_editor_edits", "is_bot", "is_minor",
    "hour_sin", "hour_cos", "is_new",
]


def featurise(size: int, prev_size: int, minutes_since_prev: float,
              edits_last_day: int, editor_edits: int, is_bot: bool,
              is_minor: bool, hour: int, is_new: bool) -> List[float]:
    return [
        1.0,
        math.log1p(max(size, 0)) / 10.0,
        max(-2.0, min(2.0, (size - prev_size) / max(prev_size, 1))),
        math.log1p(max(minutes_since_prev, 0.0)) / 8.0,
        min(edits_last_day, 50) / 10.0,
        math.log1p(max(editor_edits, 0)) / 8.0,
        1.0 if is_bot else 0.0,
        1.0 if is_minor else 0.0,
        math.sin(2 * math.pi * hour / 24.0),
        math.cos(2 * math.pi * hour / 24.0),
        1.0 if is_new else 0.0,
    ]


@dataclass
class HotnessModel:
    weights: List[float]
    horizon_hours: float = 6.0

    def predict(self, x: Sequence[float]) -> float:
        z = sum(w * xi for w, xi in zip(self.weights, x))
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))

    def to_json(self) -> str:
        return json.dumps({"weights": self.weights,
                           "horizon_hours": self.horizon_hours,
                           "features": FEATURES})

    @classmethod
    def from_json(cls, s: str) -> "HotnessModel":
        d = json.loads(s)
        return cls(d["weights"], d.get("horizon_hours", 6.0))


def train_logistic(X: List[List[float]], y: List[int], epochs: int = 300,
                   lr: float = 0.5, l2: float = 1e-4) -> HotnessModel:
    """Full-batch gradient descent with L2; deterministic, dependency-free."""
    n, d = len(X), len(X[0])
    w = [0.0] * d
    # class-balance weighting: re-edits are the minority that matters
    pos = max(1, sum(y))
    w_pos = n / (2.0 * pos)
    w_neg = n / (2.0 * (n - pos)) if n > pos else 1.0
    for _ in range(epochs):
        grad = [0.0] * d
        for xi, yi in zip(X, y):
            z = sum(wj * xij for wj, xij in zip(w, xi))
            p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))
            err = (p - yi) * (w_pos if yi else w_neg)
            for j in range(d):
                grad[j] += err * xi[j]
        for j in range(d):
            w[j] -= lr * (grad[j] / n + l2 * w[j])
    return HotnessModel(w)


def auc(scores: Sequence[float], y: Sequence[int]) -> float:
    pairs = sorted(zip(scores, y))
    pos = sum(y)
    neg = len(y) - pos
    if pos == 0 or neg == 0:
        return float("nan")
    rank_sum, i = 0.0, 0
    sorted_scores = [s for s, _ in pairs]
    ranks = [0.0] * len(pairs)
    while i < len(pairs):
        j = i
        while j + 1 < len(pairs) and sorted_scores[j + 1] == sorted_scores[i]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[k] = avg
        i = j + 1
    rank_sum = sum(r for r, (_, yi) in zip(ranks, pairs) if yi)
    return (rank_sum - pos * (pos + 1) / 2.0) / (pos * neg)


def average_precision(scores: Sequence[float], y: Sequence[int]) -> float:
    order = sorted(range(len(y)), key=lambda i: -scores[i])
    pos = sum(y)
    if pos == 0:
        return float("nan")
    hits, total = 0, 0.0
    for rank, idx in enumerate(order, 1):
        if y[idx]:
            hits += 1
            total += hits / rank
    return total / pos
