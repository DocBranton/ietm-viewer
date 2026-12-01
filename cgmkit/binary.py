# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Binary CGM record framing (ISO/IEC 8632-3).

This layer recovers element boundaries only; it does not interpret geometry.
Long-form records may be split into several partitions.  A partition header's
high bit marks continuation, and each odd-length partition is followed by one
alignment byte which is not part of the payload.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .model import Diagnostics

MAX_PAYLOAD = 64 * 1024 * 1024
MAX_ELEMENTS = 8_000_000
MAX_PARTITIONS = 1_000_000


@dataclass
class RawElement:
    cls: int
    eid: int
    payload: bytes
    offset: int          # file offset of the command header
    long_form: bool = False
    partitions: int = 1


class FramingError(Exception):
    pass


def looks_like_binary(data: bytes) -> bool:
    if len(data) < 4:
        return False
    h = struct.unpack_from(">H", data, 0)[0]
    cls = (h >> 12) & 0xF
    eid = (h >> 5) & 0x7F
    length = h & 0x1F
    if cls > 0x0F:
        return False
    # The first element of a conforming metafile is BEGIN METAFILE (0,1).
    if cls == 0 and eid == 1:
        return True
    # Some producers omit BEGIN METAFILE but still use a plausible descriptor.
    if cls in (1, 2) and length != 0x1F:
        return True
    return False


def looks_like_cleartext(data: bytes) -> bool:
    head = data[:16].lstrip(b"\xef\xbb\xbf\t\r\n ")
    return head[:5].upper() == b"BEGMF"


def iter_elements(data: bytes, diag: Diagnostics) -> list[RawElement]:
    els: list[RawElement] = []
    off = 0
    n = len(data)
    while off + 2 <= n:
        header_off = off
        h = struct.unpack_from(">H", data, off)[0]
        off += 2
        cls = (h >> 12) & 0x0F
        eid = (h >> 5) & 0x7F
        short = h & 0x1F
        if short != 0x1F:
            plen = short
            if off + plen > n:
                diag.error(
                    "truncated_element",
                    f"truncated short-form element C{cls}E{eid}",
                    element=f"C{cls}E{eid}",
                    offset=header_off,
                )
                break
            payload = data[off : off + plen]
            off += plen
            if plen & 1:
                if off >= n:
                    diag.warn(
                        "missing_pad_byte",
                        "missing padding byte after odd short-form payload",
                        element=f"C{cls}E{eid}",
                        offset=off,
                    )
                else:
                    off += 1
            els.append(RawElement(cls, eid, payload, header_off))
        else:
            parts: list[bytes] = []
            total = 0
            partitions = 0
            while True:
                if off + 2 > n:
                    diag.error(
                        "truncated_partition_header",
                        "truncated long-form partition header",
                        element=f"C{cls}E{eid}",
                        offset=off,
                    )
                    return els
                ph = struct.unpack_from(">H", data, off)[0]
                off += 2
                more = bool(ph & 0x8000)
                plen = ph & 0x7FFF
                partitions += 1
                if partitions > MAX_PARTITIONS:
                    raise FramingError("partition count limit exceeded")
                if off + plen > n:
                    diag.error(
                        "truncated_partition",
                        f"long-form partition needs {plen} bytes, {n - off} remain",
                        element=f"C{cls}E{eid}",
                        offset=off,
                    )
                    return els
                total += plen
                if total > MAX_PAYLOAD:
                    raise FramingError("element payload limit exceeded")
                parts.append(data[off : off + plen])
                off += plen
                if plen & 1:
                    if off >= n:
                        diag.warn(
                            "missing_partition_pad",
                            "missing padding byte after odd partition",
                            element=f"C{cls}E{eid}",
                            offset=off,
                        )
                    else:
                        off += 1
                if not more:
                    break
            els.append(RawElement(cls, eid, b"".join(parts), header_off, True, partitions))
        if len(els) > MAX_ELEMENTS:
            raise FramingError("element count limit exceeded")
    if off != n:
        # A single trailing byte cannot be a command header; producers
        # occasionally append one filler byte and it carries no geometry.
        level = diag.info if n - off == 1 else diag.warn
        level(
            "trailing_bytes",
            f"{n - off} trailing byte(s) could not form a command",
            offset=off,
        )
    return els
