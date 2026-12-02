# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Embedded raster decoding: private IsoDraw tiles, CELL ARRAY and JPEG.

Bitonal CCITT G3/G4 payloads are decoded by wrapping the raw fax stream in a
minimal in-memory TIFF and asking Pillow (libtiff) to decode it.  Decoded
bitonal images become RGBA with transparent paper and opaque black ink so they
can be composited over vector geometry.
"""

from __future__ import annotations

import contextlib
import io
import os
import struct
from dataclasses import dataclass, field

from PIL import Image

from .model import Diagnostics


# ---------------------------------------------------------------------------
# In-memory CCITT TIFF wrapper
# ---------------------------------------------------------------------------

def _tiff_fax(data: bytes, width: int, height: int, compression: int, t4options: int = 0) -> bytes:
    entries = [
        (256, 3, 1, width),        # ImageWidth
        (257, 3, 1, height),       # ImageLength
        (258, 3, 1, 1),            # BitsPerSample
        (259, 3, 1, compression),  # Compression
        (262, 3, 1, 0),            # PhotometricInterpretation: WhiteIsZero
        (266, 3, 1, 1),            # FillOrder: MSB-to-LSB
        (278, 4, 1, height),       # RowsPerStrip
        (279, 4, 1, len(data)),    # StripByteCounts
        (273, 4, 1, 0),            # StripOffsets (patched)
    ]
    if compression == 3:
        entries.append((292, 4, 1, t4options))
    entries.sort(key=lambda e: e[0])
    ifd_size = 2 + len(entries) * 12 + 4
    data_off = 8 + ifd_size
    out = bytearray(b"II" + struct.pack("<HI", 42, 8))
    out += struct.pack("<H", len(entries))
    for tag, typ, count, value in entries:
        if tag == 273:
            value = data_off
        out += struct.pack("<HHI", tag, typ, count)
        if typ == 3 and count == 1:
            out += struct.pack("<H", value) + b"\x00\x00"
        else:
            out += struct.pack("<I", value)
    out += struct.pack("<I", 0)
    if len(out) != data_off:
        raise ValueError("internal TIFF layout error")
    out += data
    return bytes(out)


@contextlib.contextmanager
def _quiet_stderr():
    """Silence libtiff's benign 'Bad code word' chatter on stderr."""
    try:
        saved = os.dup(2)
    except OSError:
        yield
        return
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, 2)
        yield
    finally:
        os.dup2(saved, 2)
        os.close(devnull)
        os.close(saved)


def _decode_fax(data: bytes, width: int, height: int, compression: int) -> Image.Image:
    if width <= 0 or height <= 0:
        raise ValueError("invalid fax dimensions")
    errors: list[str] = []
    options = [0, 1] if compression == 3 else [0]
    candidates = [data]
    for skip in (4, 8, 12):
        if len(data) > skip + 8:
            candidates.append(data[skip:])
    with _quiet_stderr():
        for cand in candidates:
            for opt in options:
                try:
                    im = Image.open(io.BytesIO(_tiff_fax(cand, width, height, compression, opt)))
                    im.load()
                    im = im.convert("L")
                    if im.size == (width, height):
                        return im
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc))
    raise ValueError("fax decode failed: " + "; ".join(errors[:3]))


def _bitmap_to_rgba(im: Image.Image) -> Image.Image:
    """White-on-zero L image -> RGBA with transparent paper, black ink."""
    alpha = im.point(lambda p: 255 - p)
    out = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ink = Image.new("RGBA", im.size, (0, 0, 0, 255))
    out.paste(ink, (0, 0), alpha)
    return out


def _raw_packed(data: bytes, width: int, height: int, bit_order: int) -> Image.Image:
    row_bytes = (width + 7) // 8
    needed = row_bytes * height
    if len(data) < needed:
        raise ValueError("raw bitmap payload too short")
    mask = Image.new("1", (width, height), 0)
    px = mask.load()
    for y in range(height):
        row = data[y * row_bytes : (y + 1) * row_bytes]
        for x in range(width):
            byte = row[x >> 3]
            if bit_order == 1:
                byte = int(f"{byte:08b}"[::-1], 2)
            if (byte >> (7 - (x & 7))) & 1:
                px[x, y] = 1
    # bit == 1 means ink; convert 1-bit image to L with ink=0
    im = mask.convert("L").point(lambda p: 0 if p else 255)
    return im


def decode_bitonal(
    data: bytes,
    width: int,
    height: int,
    compression: int,
    row_padding: int = 0,
    bit_order: int = 0,
) -> Image.Image | None:
    """Decode a bitonal payload to an RGBA image.

    ``compression``: 0 = packed, 1 = G3, 2/4 = G4 (empirical corpus mapping).
    """
    if width <= 0 or height <= 0:
        return None
    # Fax streams carry their own run lengths, so decoding at any width other
    # than the declared one yields corrupt, partially uninitialised rasters.
    # Row padding applies only to raw packed bitmaps.
    widths: list[int] = [width]
    if compression == 0:
        if row_padding > 8:
            widths = [width + row_padding // 2, width, width + row_padding]
        elif row_padding > 0:
            widths = [width + row_padding, width]
    best = None
    best_score = -1.0
    for w in dict.fromkeys(w for w in widths if w > 0):
        try:
            if compression == 0:
                im = _raw_packed(data, w, height, bit_order)
            elif compression == 1:
                im = _decode_fax(data, w, height, 3)
            elif compression in (2, 4):
                im = _decode_fax(data, w, height, 4)
            else:
                return None
        except Exception:  # noqa: BLE001
            continue
        if w != width:
            im = im.crop((0, 0, width, height))
        hist = im.histogram()
        total = width * height
        ink = (total - hist[255]) / total if total else 1.0
        if ink <= 0.0002 or ink > 0.25:
            continue
        # A wrong tile width decodes as long solid bands; reject those.
        solid = 0
        sampled = 0
        for y in range(0, height, max(1, height // 64)):
            row = im.crop((0, y, width, y + 1)).histogram()
            sampled += 1
            if row[0] / width > 0.9:
                solid += 1
        solid_fraction = solid / max(1, sampled)
        score = -abs(ink - 0.05) - 2.0 * solid_fraction
        if best is None or score > best_score:
            best, best_score = im, score
    if best is None:
        return None
    return _bitmap_to_rgba(best)


# ---------------------------------------------------------------------------
# Private C4E28 tile records
# ---------------------------------------------------------------------------

@dataclass
class TilePayload:
    compression: int
    row_padding: int
    bit_order: int
    orientation: int
    data: bytes


def split_tile_payload(params: bytes) -> TilePayload:
    if len(params) < 7:
        return TilePayload(0, 0, 0, 0, params)
    return TilePayload(
        compression=int.from_bytes(params[0:2], "big"),
        row_padding=int.from_bytes(params[2:4], "big"),
        bit_order=int.from_bytes(params[4:6], "big"),
        orientation=params[6],
        data=params[7:],
    )


@dataclass
class TileArray:
    origin: tuple[float, float]
    cell_path: int
    cols: int
    rows: int
    tile_width: int
    tile_height: int
    scale_x: float
    scale_y: float
    rotation: float
    total_width: int
    total_height: int
    tiles: list[tuple[int, int, TilePayload]] = field(default_factory=list)


def parse_tile_array_header(raw: bytes, vdc_size: int) -> TileArray | None:
    """Parse the corpus tile-array header.

    Layout (origin is encoded using the current VDC precision):
      origin (2 VDC), cell_path (u32), cols (u16), rows (u16),
      tile_width (u16), tile_height (u16), scale_x (f32), scale_y (f32),
      rotation (u32), total_width (u16), total_height (u16)
    """
    def vdc(off: int) -> tuple[float, bool]:
        if vdc_size == 2:
            return (struct.unpack_from(">h", raw, off)[0], True)
        if vdc_size == 4:
            return (struct.unpack_from(">f", raw, off)[0], True)
        if vdc_size == 8:
            return (struct.unpack_from(">d", raw, off)[0], True)
        return (0.0, False)

    need = 2 * vdc_size + 4 + 2 + 2 + 2 + 2 + 4 + 4 + 4 + 2 + 2
    if len(raw) < need:
        return None
    ox, okx = vdc(0)
    oy, oky = vdc(vdc_size)
    if not (okx and oky):
        return None
    off = 2 * vdc_size
    cell_path = struct.unpack_from(">I", raw, off)[0]
    cols = struct.unpack_from(">H", raw, off + 4)[0]
    rows = struct.unpack_from(">H", raw, off + 6)[0]
    tile_w = struct.unpack_from(">H", raw, off + 8)[0]
    tile_h = struct.unpack_from(">H", raw, off + 10)[0]
    scale_x = struct.unpack_from(">f", raw, off + 12)[0]
    scale_y = struct.unpack_from(">f", raw, off + 16)[0]
    rotation = struct.unpack_from(">I", raw, off + 20)[0]
    total_w = struct.unpack_from(">H", raw, off + 24)[0]
    total_h = struct.unpack_from(">H", raw, off + 26)[0]
    if not (0 < cols <= 4096 and 0 < rows <= 4096):
        return None
    if not (0 < tile_w <= 32767 and 0 < tile_h <= 32767):
        return None
    if not (0 < total_w <= 32767 and 0 < total_h <= 32767):
        total_w, total_h = tile_w * cols, tile_h * rows
    return TileArray(
        (ox, oy), cell_path, cols, rows, tile_w, tile_h,
        scale_x, scale_y, float(rotation), total_w, total_h,
    )


def compose_tile_array(array: TileArray, diag: Diagnostics) -> Image.Image | None:
    if not array.tiles:
        return None
    canvas = Image.new("RGBA", (array.cols * array.tile_width, array.rows * array.tile_height), (0, 0, 0, 0))
    decoded = 0
    for col, row, tile in array.tiles:
        if col >= array.cols or row >= array.rows:
            continue
        # A tile's own dimensions are not stored separately; use the array tile size.
        width, height = array.tile_width, array.tile_height
        img = decode_bitonal(tile.data, width, height, tile.compression, tile.row_padding, tile.bit_order)
        if img is None:
            diag.warn(
                "tile_decode_failed",
                f"could not decode tile at column {col}, row {row}",
                action="tile omitted",
            )
            continue
        canvas.paste(img, (col * array.tile_width, row * array.tile_height), img)
        decoded += 1
    if not decoded:
        return None
    return canvas.crop((0, 0, array.total_width, array.total_height))


# ---------------------------------------------------------------------------
# JPEG payloads
# ---------------------------------------------------------------------------

def decode_jpeg(payload: bytes, diag: Diagnostics) -> Image.Image | None:
    marker = payload.find(b"\xff\xd8\xff")
    if marker < 0 or marker > 64:
        return None
    try:
        im = Image.open(io.BytesIO(payload[marker:]))
        im.load()
        return im.convert("RGBA")
    except Exception as exc:  # noqa: BLE001
        diag.warn("jpeg_decode_failed", f"JPEG raster could not be decoded: {exc}")
        return None


# ---------------------------------------------------------------------------
# Standard CELL ARRAY (C4E9)
# ---------------------------------------------------------------------------

def decode_cell_array(reader, env, palette, diag: Diagnostics):
    """Decode a packed CELL ARRAY.

    Returns ``(image, p, q, r)`` where the three points are the cell-array
    corners, or ``None``.  Run-length representation is reported unsupported.
    """
    p = reader.read_point()
    q = reader.read_point()
    r = reader.read_point()
    nx = reader.read_int()
    ny = reader.read_int()
    local_prec = reader.read_int()
    mode = reader.read_enum()
    if nx <= 0 or ny <= 0 or nx * ny > 80_000_000:
        diag.warn("cell_array_dimensions", f"implausible CELL ARRAY size {nx}x{ny}", action="skipped")
        return None
    if mode != 0:
        diag.warn(
            "cell_array_run_length",
            "run-length CELL ARRAY representation is not supported",
            action="array skipped",
        )
        return None

    data = reader.data
    pos = reader.pos

    def take_bits(nbits: int) -> int | None:
        nonlocal pos
        if nbits <= 0:
            return 0
        nbytes = (nbits + 7) // 8
        if pos + nbytes > len(data):
            return None
        raw = int.from_bytes(data[pos : pos + nbytes], "big")
        pos += nbytes
        return (raw >> (nbytes * 8 - nbits)) & ((1 << nbits) - 1)

    image = Image.new("RGB", (nx, ny), (255, 255, 255))
    px = image.load()
    row_bits = 0
    if local_prec == 1:
        row_bits = nx
    elif env.colour_mode == 0:
        row_bits = nx * max(1, local_prec)
    else:
        comp_bits = local_prec // 3 if local_prec >= 3 else 8
        row_bits = nx * comp_bits * 3
    for y in range(ny):
        start = pos
        for x in range(nx):
            if local_prec == 1:
                v = take_bits(1)
                if v is None:
                    diag.warn("cell_array_truncated", "CELL ARRAY payload ended early", action="remaining cells white")
                    return image.convert("RGBA"), p, q, r
                px[x, y] = palette.lookup(v)
            elif env.colour_mode == 0:
                v = take_bits(max(1, local_prec))
                if v is None:
                    return image.convert("RGBA"), p, q, r
                px[x, y] = palette.lookup(v)
            else:
                comp_bits = local_prec // 3 if local_prec >= 3 else 8
                vals = [take_bits(comp_bits) for _ in range(3)]
                if any(v is None for v in vals):
                    return image.convert("RGBA"), p, q, r
                px[x, y] = palette.scale_direct((vals[0], vals[1], vals[2]))
        used = pos - start
        pad = (-used) % 8
        pos += pad
    reader.pos = pos
    return image.convert("RGBA"), p, q, r
