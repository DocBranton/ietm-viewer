# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Precision environment and bounded typed-parameter reader."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

RGB = tuple[int, int, int]
Point = tuple[float, float]


class ParseError(Exception):
    def __init__(self, message: str, offset: int = 0) -> None:
        super().__init__(message)
        self.offset = offset


@dataclass
class Env:
    """Current encoding precision environment (ISO/IEC 8632-3)."""

    vdc_type: int = 0            # 0 = integer, 1 = real
    vdc_int_prec: int = 16       # bits
    vdc_real_form: int = 0       # 0 = floating point, 1 = fixed point
    vdc_real_bytes: int = 4      # 4 or 8
    int_prec: int = 16           # bits for general integers
    index_prec: int = 16         # bits for indexes
    colour_prec: int = 8         # bits per direct-colour component
    colour_index_prec: int = 8   # bits for colour-table indexes
    real_bytes: int = 4          # 4 or 8 for ordinary reals
    colour_mode: int = 0         # 0 = indexed, 1 = direct

    def vdc_size(self) -> int:
        if self.vdc_type == 0:
            return max(1, (self.vdc_int_prec + 7) // 8)
        return 4 if self.vdc_real_form == 1 else self.vdc_real_bytes


def _bits_to_bytes(bits: int) -> int:
    if bits <= 0:
        return 1
    return max(1, (bits + 7) // 8)


def _signed(value: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


def _fixed_16_16(raw: bytes, off: int) -> float:
    whole = struct.unpack_from(">h", raw, off)[0]
    frac = struct.unpack_from(">H", raw, off + 2)[0]
    return whole + frac / 65536.0


class Reader:
    """Bounded reader over one element payload."""

    def __init__(self, data: bytes, env: Env, base_offset: int = 0) -> None:
        self.data = data
        self.env = env
        self.pos = 0
        self.base = base_offset

    # -- primitive byte access ------------------------------------------------
    def remaining(self) -> int:
        return len(self.data) - self.pos

    def eof(self) -> bool:
        return self.pos >= len(self.data)

    def offset(self) -> int:
        return self.base + self.pos

    def read_bytes(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise ParseError(
                f"parameter buffer underrun: need {n} bytes, {self.remaining()} left",
                self.offset(),
            )
        chunk = self.data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def skip(self, n: int) -> None:
        self.read_bytes(n)

    def peek_uint(self, n: int) -> int | None:
        if self.pos + n > len(self.data):
            return None
        return int.from_bytes(self.data[self.pos : self.pos + n], "big")

    # -- typed reads ----------------------------------------------------------
    def read_uint(self, bits: int) -> int:
        n = _bits_to_bytes(bits)
        raw = self.read_bytes(n)
        value = int.from_bytes(raw, "big")
        if bits < n * 8:
            value &= (1 << bits) - 1
        return value

    def read_sint(self, bits: int) -> int:
        n = _bits_to_bytes(bits)
        raw = self.read_bytes(n)
        value = int.from_bytes(raw, "big")
        if bits < n * 8:
            value &= (1 << bits) - 1
        return _signed(value, bits)

    def read_int(self) -> int:
        return self.read_sint(self.env.int_prec)

    def read_index(self) -> int:
        return self.read_uint(self.env.index_prec)

    def read_colour_index(self) -> int:
        return self.read_uint(self.env.colour_index_prec)

    def read_enum(self) -> int:
        return self.read_uint(16)

    def read_real(self) -> float:
        n = 8 if self.env.real_bytes == 8 else 4
        raw = self.read_bytes(n)
        return struct.unpack(">d" if n == 8 else ">f", raw)[0]

    def read_fixed(self) -> float:
        raw = self.read_bytes(4)
        return _fixed_16_16(raw, 0)

    def read_vdc(self) -> float:
        env = self.env
        if env.vdc_type == 0:
            return float(self.read_sint(env.vdc_int_prec))
        n = env.vdc_size()
        raw = self.read_bytes(n)
        if env.vdc_real_form == 1:
            return _fixed_16_16(raw, 0)
        return struct.unpack(">d" if n == 8 else ">f", raw)[0]

    def read_point(self) -> Point:
        return (self.read_vdc(), self.read_vdc())

    def read_points(self, count: int | None = None) -> list[Point]:
        pts: list[Point] = []
        stride = self.env.vdc_size() * 2
        if count is None:
            count = self.remaining() // stride
        for _ in range(count):
            pts.append(self.read_point())
        return pts

    def read_string(self) -> str:
        first = self.read_uint(8)
        length = first
        if first == 0xFF:
            length = self.read_uint(16) & 0x7FFF
        raw = self.read_bytes(length)
        return raw.decode("latin-1", "replace")

    def read_colour(self) -> tuple[str, int | RGB]:
        """Return ``("index", n)`` or ``("direct", (r, g, b))``.

        Mode 0 is indexed; modes 1/2 are three direct components; mode 3 is the
        ATA/IsoDraw variant of one index byte followed by three components.
        """
        mode = self.env.colour_mode
        if mode == 0:
            return ("index", self.read_colour_index())
        bits = self.env.colour_prec
        if mode == 3:
            self.skip(1)  # index byte carried alongside direct RGB
        values = (self.read_uint(bits), self.read_uint(bits), self.read_uint(bits))
        return ("direct", values)

    # -- extent decoding (float / fixed-point quirk) --------------------------
    def read_extent(self) -> tuple[float, float, float, float]:
        n = self.env.vdc_size()
        raw = self.read_bytes(n * 4)
        return decode_extent(raw, self.env)

    def read_extent_raw(self) -> tuple[float, float, float, float]:
        """Read four VDC values without the fixed-point fallback."""
        return tuple(self.read_vdc() for _ in range(4))  # type: ignore[return-value]


def _decode_vdc_block(raw: bytes, env: Env) -> list[float]:
    values: list[float] = []
    if env.vdc_type == 0:
        bits = env.vdc_int_prec
        n = _bits_to_bytes(bits)
        for i in range(0, len(raw), n):
            value = int.from_bytes(raw[i : i + n], "big")
            values.append(float(_signed(value, bits)))
        return values
    n = env.vdc_size()
    for i in range(0, len(raw), n):
        if env.vdc_real_form == 1:
            values.append(_fixed_16_16(raw, i))
        else:
            values.append(struct.unpack(">d" if n == 8 else ">f", raw[i : i + n])[0])
    return values


def decode_extent(raw: bytes, env: Env) -> tuple[float, float, float, float]:
    """Decode a VDC extent, tolerating the 16.16 fixed-point producer quirk.

    Several IsoDraw-era files declare a real VDC type but encode the extent as
    fixed-point before the VDC real precision element appears.  A block of
    denormal or non-finite float values is re-read as 16.16 fixed point.
    """
    values = _decode_vdc_block(raw, env)
    if env.vdc_type == 1 and env.vdc_real_form == 0 and env.vdc_size() == 4:
        suspicious = False
        for v in values:
            if not math.isfinite(v) or (v != 0.0 and abs(v) < 1e-20):
                suspicious = True
                break
        if suspicious:
            fixed = [_fixed_16_16(raw, i) for i in range(0, len(raw), 4)]
            if all(math.isfinite(v) for v in fixed):
                return (fixed[0], fixed[1], fixed[2], fixed[3])
    if len(values) < 4:
        raise ParseError("VDC extent needs four values")
    return (values[0], values[1], values[2], values[3])
