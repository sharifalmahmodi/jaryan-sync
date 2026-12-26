"""Jaryan (جريان) - bandwidth-budgeted offline-first record sync.

Public API: the JARYAN scheduler, delta encoding, hot-record model,
SQLite store, HTTP hub and site client SDK.  Zero runtime dependencies.
"""
from .delta import (DeltaBaseMismatch, DeltaCorrupt, apply_delta,
                    encode_delta, is_cosmetic_edit, normalize_arabic)
from .hotness import HotnessModel, featurise, train_logistic
from .model import Operation, RecordState, VectorClock, materialise
from .scheduler import PendingOp, Schedule, jaryan_schedule
from .store import OpConflictError, OpIdentityError, Store

__version__ = "0.5.0"
__all__ = [
    "encode_delta", "apply_delta", "is_cosmetic_edit", "normalize_arabic",
    "DeltaBaseMismatch", "DeltaCorrupt",
    "HotnessModel", "featurise", "train_logistic",
    "Operation", "RecordState", "VectorClock", "materialise",
    "PendingOp", "Schedule", "jaryan_schedule", "Store",
    "OpIdentityError", "OpConflictError", "__version__",
]
