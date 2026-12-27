"""Stable macOS volume identity for private screenshot receipts.

st_dev can change between mounts. An existing receipt may be upgraded only
while all its original checks still pass. Never infer ownership from a name.
"""
from __future__ import annotations

import os
import sys


def stable_id(path):
    if sys.platform != "darwin":
        return None
    # Darwin sys/attr.h: ATTR_VOL_INFO | ATTR_VOL_UUID, FSOPT_NOFOLLOW.
    # A 32-bit length precedes the 16-byte UUID. No subprocess per frame.
    import ctypes
    import struct
    try:
        stat = path.lstat()
        attrs = struct.pack("=HH5I", 5, 0, 0, 0x80040000, 0, 0, 0)
        output = ctypes.create_string_buffer(20)
        if ctypes.CDLL(None).getattrlist(os.fsencode(path), attrs, output, 20, 1):
            return None
        length, volume = struct.unpack("=I16s", output.raw)
        if length != 20 or not any(volume) or stat.st_birthtime <= 0:
            return None
        return volume.hex() + ":" + stat.st_birthtime.hex()
    except (AttributeError, OSError, ValueError):
        return None


def matches(path, observed, expected, enrolled):
    """Require every non-device attribute and the original volume, or exact legacy identity."""
    if observed is None or observed[1:] != expected[1:]:
        return False
    if enrolled is None:
        return observed == expected
    return bool(enrolled) and stable_id(path) == enrolled
