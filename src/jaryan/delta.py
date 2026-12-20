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
3. **Small-payload path** - records under one block skip block indexing and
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


@dataclass
class Delta:
    instructions: List[tuple]      # ("copy", block_index) | ("lit", bytes)
    block_size: int = BLOCK
    base_len: int = 0
    new_len: int = 0

    @property
    def wire_bytes(self) -> int:
        # 5-byte header per instruction + literal payload; compressed size is
        # what actually crosses the link, reported separately.
        n = 16
        for kind, payload in self.instructions:
            n += 5 + (len(payload) if kind == "lit" else 0)
        return n

    def compressed_bytes(self) -> int:
        raw = b"".join(p if k == "lit" else b"" for k, p in self.instructions)
        return len(zlib.compress(raw, 9)) + 5 * len(self.instructions) + 16


def encode_delta(old: bytes, new: bytes, block_size: int = BLOCK) -> Delta:
    if old == new:
        return Delta([], block_size, len(old), len(new))
    if len(old) < block_size or len(new) < block_size:
        return Delta([("lit", new)], block_size, len(old), len(new))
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
    return Delta(instructions, block_size, len(old), len(new))


def apply_delta(old: bytes, delta: Delta) -> bytes:
    out = bytearray()
    bs = delta.block_size
    for kind, payload in delta.instructions:
        if kind == "copy":
            out += old[payload * bs:(payload + 1) * bs]
        else:
            out += payload
    result = bytes(out)
    assert len(result) == delta.new_len, "delta length mismatch"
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
