"""Compact storage of large JSON payloads (zlib) readable alongside legacy text.

``fibaro_snapshots.payload_json`` keeps its name and column type. New rows hold
the zlib-compressed UTF-8 JSON as a BLOB (SQLite's TEXT affinity stores a BLOB
unchanged); rows written before this change remain plain JSON text. Readers use
``decode_payload`` and accept both, so no schema migration and no flag day are
needed and an old image can still read nothing but legacy rows.
"""
from __future__ import annotations

import json
import zlib

COMPRESSION_LEVEL = 6


def encode_payload(text: str) -> bytes:
    """Return the compressed form of a canonical JSON string."""
    if not isinstance(text, str):
        raise TypeError("payload must be a JSON string")
    return zlib.compress(text.encode("utf-8"), COMPRESSION_LEVEL)


def is_compressed(value) -> bool:
    return isinstance(value, (bytes, bytearray, memoryview))


def decode_text(value) -> str:
    """Return the original JSON text from either storage form."""
    if is_compressed(value):
        try:
            return zlib.decompress(bytes(value)).decode("utf-8")
        except (zlib.error, UnicodeDecodeError) as error:
            raise ValueError("corrupt compressed payload") from error
    if isinstance(value, str):
        return value
    raise ValueError("payload is neither text nor a compressed blob")


def decode_payload(value):
    """Parse a stored payload of either form into Python objects."""
    return json.loads(decode_text(value))
