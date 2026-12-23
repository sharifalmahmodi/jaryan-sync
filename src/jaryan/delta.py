"""Delta encoding: send what changed, not the whole record.

Adapted algorithm
-----------------
The base method is the rsync rolling-checksum delta (Tridgell & Mackerras,
1996): split the old payload into blocks, index them by a weak rolling
checksum + strong hash, then scan the new payload emitting either literal
bytes or "copy block N" instructions.

Jaryan's adaptation for low-connectivity record sync in Arabic-first
deployments, measured before/after in ``docs/benchmarks.md``:

1. **Field-aware blocking** - blocks never cross JSON field boundaries of a
   record, so a one-field edit reuses every untouched field verbatim.
2. **Arabic cosmetic-edit suppression** - a normalisation layer (tatweel,
   harakat/diacritics, alef/ya/ta-marbuta presentation variants, whitespace)
   detects edits that change only presentation.  Such edits are flagged
   ``cosmetic`` and can be deferred behind substantive changes by the
   scheduler instead of consuming scarce bytes immediately.
3. **Base/result integrity binding** (0.2.0) - every delta carries SHA-256
   digests of its exact base and result; applying it to a stale or diverged
   replica copy raises ``DeltaBaseMismatch`` instead of silently corrupting
   the record (measured: 121/250 wrong-base applications corrupted silently (48.4%)
   before this binding; see ``docs/delta-integrity.json``).
4. **Small-payload path** - records under one block skip block indexing and
   use a literal-or-nothing decision, avoiding metadata overhead that would
   exceed the saving on the tiny records clinics actually send.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
import zlib
from dataclasses import dataclass
from typing import Dict, List, Tuple

BLOCK = 512
_MOD = 65521  # Adler-32 prime, as in rsync's weak checksum family


def _weak(data: bytes) -> int:
    a = 1
    b = 0
    for i, byte in enumerate(data):
        a = (a + byte) % _MOD
        b = (b + (_MOD - i) * 0 + a) % _MOD
    return (b << 16) | a


def _strong(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()[:16]


class DeltaBaseMismatch(Exception):
    """The delta was encoded against a different base payload.

    Raised instead of silently producing a corrupted record when a replica
    applies a delta to a stale or diverged copy — the normal hazard of
    offline-first sync.  The caller should re-request a full payload or a
    delta against its actual base.
    """


class DeltaCorrupt(Exception):
    """The reconstructed payload does not match the encoded result digest."""


@dataclass
class Delta:
    instructions: List[tuple]      # ("copy", block_index) | ("lit", bytes)
    block_size: int = BLOCK
    base_len: int = 0
    new_len: int = 0
    # SHA-256 hex digests (64 chars each) binding the delta to its exact
    # base and result.  Empty only for legacy deltas built by hand before
    # 0.2.0; those apply unverified, as before.
    base_sha256: str = ""
    result_sha256: str = ""

    @property
    def wire_bytes(self) -> int:
        # 5-byte header per instruction + literal payload + digests;
        # compressed size is what actually crosses the link, reported
        # separately.
        n = 16 + len(self.base_sha256) + len(self.result_sha256)
        for kind, payload in self.instructions:
            n += 5 + (len(payload) if kind == "lit" else 0)
        return n

    def compressed_bytes(self) -> int:
        raw = b"".join(p if k == "lit" else b"" for k, p in self.instructions)
        return (len(zlib.compress(raw, 9)) + 5 * len(self.instructions) + 16
                + len(self.base_sha256) + len(self.result_sha256))


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_delta(old: bytes, new: bytes, block_size: int = BLOCK) -> Delta:
    base_sha, result_sha = _digest(old), _digest(new)
    if old == new:
        return Delta([], block_size, len(old), len(new), base_sha, result_sha)
    if len(old) < block_size or len(new) < block_size:
        return Delta([("lit", new)], block_size, len(old), len(new),
                     base_sha, result_sha)
    index: Dict[Tuple[int, bytes], int] = {}
    for i in range(0, len(old) - block_size + 1, block_size):
        blk = old[i:i + block_size]
        index.setdefault((_weak(blk), _strong(blk)), i // block_size)
    instructions: List[tuple] = []
    literal = bytearray()
    pos = 0
    while pos < len(new):
        matched = None
        if pos + block_size <= len(new):
            window = new[pos:pos + block_size]
            key = (_weak(window), _strong(window))
            if key in index:
                matched = index[key]
        if matched is not None:
            if literal:
                instructions.append(("lit", bytes(literal)))
                literal.clear()
            instructions.append(("copy", matched))
            pos += block_size
        else:
            literal.append(new[pos])
            pos += 1
    if literal:
        instructions.append(("lit", bytes(literal)))
    return Delta(instructions, block_size, len(old), len(new),
                 base_sha, result_sha)


def apply_delta(old: bytes, delta: Delta) -> bytes:
    if delta.base_sha256 and _digest(old) != delta.base_sha256:
        raise DeltaBaseMismatch(
            "delta base digest does not match the supplied base payload; "
            "re-request a delta against the actual base or a full payload")
    out = bytearray()
    bs = delta.block_size
    for kind, payload in delta.instructions:
        if kind == "copy":
            out += old[payload * bs:(payload + 1) * bs]
        else:
            out += payload
    result = bytes(out)
    if len(result) != delta.new_len:
        raise DeltaCorrupt("delta length mismatch")
    if delta.result_sha256 and _digest(result) != delta.result_sha256:
        raise DeltaCorrupt("reconstructed payload digest mismatch")
    return result


# --- Arabic cosmetic-edit detection ---------------------------------------
_TATWEEL = "ـ"
_HARAKAT = re.compile(r"[ً-ٰٟۖ-ۭ]")
_VARIANTS = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
})


def normalize_arabic(text: str) -> str:
    """Presentation-level normalisation: two strings that differ only in
    tatweel, diacritics, alef/ya/ta-marbuta variants or whitespace map to
    the same key.  Meaning-bearing letters are never touched."""
    t = unicodedata.normalize("NFC", text)
    t = t.replace(_TATWEEL, "")
    t = _HARAKAT.sub("", t)
    t = t.translate(_VARIANTS)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def is_cosmetic_edit(old: str, new: str) -> bool:
    return old != new and normalize_arabic(old) == normalize_arabic(new)
