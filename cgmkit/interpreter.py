# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Semantic interpretation of CGM elements into the intermediate representation.

The interpreter owns the graphics state.  Binary and clear-text front ends
decode parameters and call the same semantic methods, so both encodings share
one state machine.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from . import geometry, raster
from .binary import RawElement
from .cleartext import ClearCommand
from .model import (
    Diagnostics,
    Document,
    Hatch,
    ImageOp,
    MarkerOp,
    Picture,
    Point,
    PolylineOp,
    RGB,
    Style,
    TextOp,
)
from .palette import Palette
from .reader import Env, ParseError, Reader

CAP_NAMES = {1: "butt", 2: "round", 3: "square"}
JOIN_NAMES = {1: "miter", 2: "round", 3: "bevel"}
INTERIOR_NAMES = {
    "HOLLOW": 1, "SOLID": 2, "PATTERN": 3, "HATCH": 4, "EMPTY": 5,
}
CLOSE_NAMES = {1: "pie", 2: "chord"}

BASE_DASHES = {
    1: (),
    2: (4.0, 2.0),
    3: (1.0, 2.0),
    4: (4.0, 2.0, 1.0, 2.0),
    5: (4.0, 2.0, 1.0, 2.0, 1.0, 2.0),
}

# Private escapes with registered, non-graphical semantics.  Anything else in
# class 6 cannot be assumed harmless for a static preview.
KNOWN_ESCAPES = {
    0xF060: "isodraw_object_id",
}

HATCH_SPECS = {
    1: (0.0, False),
    2: (90.0, False),
    3: (45.0, False),
    4: (135.0, False),
    5: (0.0, True),
    6: (45.0, True),
}


@dataclass
class Attributes:
    line_type: int = 1
    line_width: float = 1.0
    line_width_mode: int = 0
    line_colour: RGB = (0, 0, 0)
    line_cap: int = 1
    line_join: int = 1

    marker_type: int = 1
    marker_size: float = 1.0
    marker_colour: RGB = (0, 0, 0)

    fill_style: int = 1
    fill_colour: RGB = (255, 255, 255)
    hatch_index: int = 1
    pattern_index: int = 1
    pattern_size: float = 1.0

    edge_type: int = 1
    edge_width: float = 1.0
    edge_width_mode: int = 0
    edge_colour: RGB = (0, 0, 0)
    edge_visible: bool = False
    edge_cap: int = 1
    edge_join: int = 1

    text_font_index: int = 1
    text_colour: RGB = (0, 0, 0)
    char_height: float = 0.0
    char_expansion: float = 1.0
    char_spacing: float = 0.0
    char_orient_base: Point = (1.0, 0.0)
    char_orient_up: Point = (0.0, 1.0)
    text_path: int = 0
    text_align_h: int = 0
    text_align_v: int = 0
    text_precision: int = 0
    char_set_index: int = 1
    alt_char_set_index: int = 1
    restricted_text_type: int = 0
    line_types: dict[int, list[float]] = field(default_factory=dict)

    def clone(self) -> "Attributes":
        return replace(self, line_types=dict(self.line_types))


def _finite(value: float, default: float = 0.0) -> float:
    return value if math.isfinite(value) else default


def _offset(point: Point, origin: Point) -> Point:
    return (point[0] - origin[0], point[1] - origin[1])


class Interpreter:
    def __init__(self, diag: Diagnostics | None = None, mode: str = "preview") -> None:
        self.diag = diag if diag is not None else Diagnostics()
        self.mode = mode
        self.env = Env()
        self.palette = Palette()
        self.doc = Document()
        self.defaults = Attributes()
        self.attrs = Attributes()
        self.pic: Picture | None = None
        self._pic_index = 0
        self._max_extent: tuple[float, float, float, float] | None = None
        self._scale_mode: tuple[int, float] | None = None
        self._clip_on = False
        self._clip_rect: tuple[float, float, float, float] | None = None
        self._aps_depth = 0
        self._current_tile: raster.TileArray | None = None
        self._tile_pos = 0
        self._unknown: set[tuple] = set()
        self._unknown_cmd: set[str] = set()
        self._last_text_pos: Point | None = None
        self._warned_approximation: set[str] = set()

    # -- helpers --------------------------------------------------------------
    def _warn_once(self, key: str, code: str, message: str) -> None:
        if key in self._warned_approximation:
            return
        self._warned_approximation.add(key)
        self.diag.warn(code, message, action="continued with approximation")

    def _extent(self) -> tuple[float, float, float, float]:
        if self.pic and self.pic.extent:
            return self.pic.extent
        if self._max_extent:
            return self._max_extent
        b = self.pic.bounds() if self.pic else None
        if b:
            return b
        return (0.0, 0.0, 1.0, 1.0)

    def _span(self) -> tuple[float, float]:
        xmin, ymin, xmax, ymax = self._extent()
        return (max(1e-9, abs(xmax - xmin)), max(1e-9, abs(ymax - ymin)))

    def _default_char_height(self) -> float:
        return max(self._span()[1] / 45.0, 1.0)

    def _resolve_colour(self, spec: tuple[str, int | RGB]) -> RGB:
        kind, value = spec
        if kind == "index":
            assert isinstance(value, int)
            return self.palette.resolve_index(value)
        assert isinstance(value, tuple)
        return self.palette.resolve_direct(value)

    def _width_vdc(self, value: float, mode: int) -> float:
        v = abs(_finite(value, 0.0))
        sx, sy = self._span()
        if mode == 0:
            return v
        if mode == 1:
            self._warn_once("width_mode_scaled", "width_mode_scaled", "scaled width mode approximated")
            return v * max(sx, sy) / 100.0
        if mode == 2:
            ch = self.attrs.char_height or self._default_char_height()
            return v * ch
        self._warn_once("width_mode_mm", "width_mode_mm", "metric width mode approximated")
        return v * max(sx, sy) / 250.0

    def _line_width_vdc(self) -> float:
        w = self._width_vdc(self.attrs.line_width, self.attrs.line_width_mode)
        if w <= 0:
            w = max(self._span()) / 2000.0
        return w

    def _edge_width_vdc(self) -> float:
        w = self._width_vdc(self.attrs.edge_width, self.attrs.edge_width_mode)
        if w <= 0:
            w = max(self._span()) / 2000.0
        return w

    def _dash_for(self, line_type: int) -> tuple[float, ...]:
        if line_type in BASE_DASHES:
            base = BASE_DASHES[line_type]
        else:
            base = tuple(self.attrs.line_types.get(line_type, ()))
            if not base:
                return ()
            # Normalise custom definitions to a sane VDC scale.
            m = max(base) if base else 1.0
            if m > 1.0:
                base = tuple(v / m for v in base)
                base = tuple(v * max(1.0, self._line_width_vdc() * 8) for v in base)
            return base
        if not base:
            return ()
        unit = max(self._line_width_vdc() * 2.0, max(self._span()) / 200.0)
        return tuple(v * unit for v in base)

    def _clipped(self, style: Style) -> Style:
        if self._clip_on and self._clip_rect is not None:
            style.clip = self._clip_rect
        return style

    def _line_style(self) -> Style:
        return self._clipped(Style(
            stroke=self.attrs.line_colour,
            stroke_width=self._line_width_vdc(),
            dash=self._dash_for(self.attrs.line_type),
            line_cap=CAP_NAMES.get(self.attrs.line_cap, "butt"),
            line_join=JOIN_NAMES.get(self.attrs.line_join, "miter"),
        ))

    def _area_style(self) -> Style:
        style = Style()
        interior = self.attrs.fill_style
        if interior == 2:
            style.fill = self.attrs.fill_colour
        elif interior in (3, 4):
            angle, cross = HATCH_SPECS.get(self.attrs.hatch_index, (45.0, False))
            if interior == 3:
                self._warn_once("pattern_as_hatch", "pattern_as_hatch", "pattern interiors approximated with hatching")
            spacing = max(max(self._span()) / 45.0, self._line_width_vdc() * 3)
            style.hatch = Hatch(angle, spacing, self._line_width_vdc(), self.attrs.fill_colour, cross)
        # interior 1 (hollow) and 5 (empty) have no interior paint.
        if self.attrs.edge_visible:
            style.stroke = self.attrs.edge_colour
            style.stroke_width = self._edge_width_vdc()
            style.dash = self._dash_for(self.attrs.edge_type)
            style.line_cap = CAP_NAMES.get(self.attrs.edge_cap, "butt")
            style.line_join = JOIN_NAMES.get(self.attrs.edge_join, "miter")
        else:
            style.stroke = None
        return self._clipped(style)

    def _marker_style(self) -> Style:
        return self._clipped(Style(
            stroke=self.attrs.marker_colour,
            fill=self.attrs.marker_colour,
            stroke_width=max(self._line_width_vdc(), max(self._span()) / 2500.0),
        ))

    def _text_style(self) -> Style:
        name = ""
        idx = self.attrs.text_font_index
        if self.doc.fonts and 1 <= idx <= len(self.doc.fonts):
            name = self.doc.fonts[idx - 1]
        upper = name.upper()
        if any(k in upper for k in ("COURIER", "MONO")):
            family = "DejaVu Sans Mono, Courier New, monospace"
        elif any(k in upper for k in ("TIMES", "SERIF")):
            family = "DejaVu Serif, Times New Roman, serif"
        elif "SYMBOL" in upper:
            family = "DejaVu Sans, Symbol, sans-serif"
            self._warn_once("symbol_font", "symbol_font_substitution", "symbol font substituted")
        else:
            family = "DejaVu Sans, Helvetica, Arial, sans-serif"
        weight = "bold" if "BOLD" in upper else "normal"
        fstyle = "italic" if ("ITALIC" in upper or "OBLIQ" in upper) else "normal"
        return self._clipped(Style(
            stroke=None,
            fill=self.attrs.text_colour,
            font_family=family,
            font_weight=weight,
            font_style=fstyle,
        ))

    # -- lifecycle ------------------------------------------------------------
    def begin_metafile(self, name: str = "") -> None:
        if name and not self.doc.description:
            self.doc.description = name

    def begin_picture(self, name: str = "") -> None:
        if self.pic is not None:
            self.end_picture()
        self._pic_index += 1
        self.pic = Picture(index=self._pic_index, name=name)
        self.attrs = self.defaults.clone()
        self._clip_on = False
        self._clip_rect = None
        self._aps_depth = 0
        self._current_tile = None
        self._tile_pos = 0
        if self._max_extent:
            self.pic.extent = self._max_extent

    def begin_picture_body(self) -> None:
        pass

    def end_picture(self) -> None:
        if self.pic is None:
            return
        self.doc.pictures.append(self.pic)
        self.pic = None

    def end_metafile(self) -> None:
        self.end_picture()

    def _ensure_picture(self) -> Picture:
        if self.pic is None:
            self.begin_picture("")
        assert self.pic is not None
        return self.pic

    # -- descriptors ----------------------------------------------------------
    def set_vdc_type(self, value: int) -> None:
        self.env.vdc_type = 0 if value == 0 else 1

    def set_integer_precision(self, bits: int) -> None:
        if 1 <= bits <= 32:
            self.env.int_prec = bits

    def set_index_precision(self, bits: int) -> None:
        if 1 <= bits <= 32:
            self.env.index_prec = bits

    def set_colour_precision(self, bits: int) -> None:
        if 1 <= bits <= 32:
            self.env.colour_prec = bits

    def set_colour_index_precision(self, bits: int) -> None:
        if 1 <= bits <= 32:
            self.env.colour_index_prec = bits

    def set_real_precision(self, form: int, exponent: int, mantissa: int) -> None:
        self.env.real_bytes = 8 if mantissa > 23 else 4

    def set_vdc_integer_precision(self, bits: int) -> None:
        if 1 <= bits <= 32:
            self.env.vdc_int_prec = bits

    def set_vdc_real_precision(self, form: int, exponent: int, mantissa: int) -> None:
        self.env.vdc_real_form = 0 if form == 0 else 1
        self.env.vdc_real_bytes = 8 if mantissa > 23 else 4

    def set_colour_value_extent(self, minima: tuple[int, int, int], maxima: tuple[int, int, int]) -> None:
        self.palette.set_value_extent(maxima)

    def set_colour_mode(self, mode: int) -> None:
        self.env.colour_mode = mode
        if mode not in (0, 1, 2, 3):
            self._warn_once("colour_mode", "unknown_colour_mode", f"unknown colour selection mode {mode}")

    def set_extent(self, extent: tuple[float, float, float, float]) -> None:
        extent = tuple(_finite(v) for v in extent)  # type: ignore[assignment]
        if extent[2] <= extent[0] or extent[3] <= extent[1]:
            self.diag.warn("zero_area_extent", "VDC extent has no area", action="extent kept")
        if self.pic is not None:
            self.pic.extent = extent
        else:
            self._max_extent = extent

    def set_max_extent(self, extent: tuple[float, float, float, float]) -> None:
        self._max_extent = tuple(_finite(v) for v in extent)  # type: ignore[assignment]
        if self.pic is not None and self.pic.extent is None:
            self.pic.extent = self._max_extent

    def set_scaling_mode(self, mode: int, factor: float = 1.0) -> None:
        self._scale_mode = (mode, _finite(factor, 1.0))

    def set_background(self, rgb: RGB) -> None:
        self._ensure_picture().background = rgb

    def set_clip(self, on: bool, rect: tuple[float, float, float, float] | None = None) -> None:
        self._clip_on = on
        if rect is not None:
            self._clip_rect = rect

    def set_transparency(self, on: bool) -> None:
        pass

    def set_colour_table(self, start: int, colours: list[RGB]) -> None:
        self.palette.set_entries(start, colours)

    def add_fonts(self, fonts: list[str]) -> None:
        self.doc.fonts.extend(fonts)

    def set_line_type_definition(self, index: int, pattern: list[float]) -> None:
        self.attrs.line_types[index] = pattern

    # -- attributes -----------------------------------------------------------
    def set_line_colour(self, spec) -> None:
        self.attrs.line_colour = self._resolve_colour(spec)

    def set_fill_colour(self, spec) -> None:
        self.attrs.fill_colour = self._resolve_colour(spec)

    def set_edge_colour(self, spec) -> None:
        self.attrs.edge_colour = self._resolve_colour(spec)

    def set_text_colour(self, spec) -> None:
        self.attrs.text_colour = self._resolve_colour(spec)

    def set_marker_colour(self, spec) -> None:
        self.attrs.marker_colour = self._resolve_colour(spec)

    def set_line_type(self, value: int) -> None:
        self.attrs.line_type = value

    def set_line_width(self, value: float) -> None:
        self.attrs.line_width = abs(_finite(value, self.attrs.line_width))

    def set_line_width_mode(self, mode: int) -> None:
        self.attrs.line_width_mode = mode

    def set_edge_type(self, value: int) -> None:
        self.attrs.edge_type = value

    def set_edge_width(self, value: float) -> None:
        self.attrs.edge_width = abs(_finite(value, self.attrs.edge_width))

    def set_edge_width_mode(self, mode: int) -> None:
        self.attrs.edge_width_mode = mode

    def set_edge_visibility(self, visible: bool) -> None:
        self.attrs.edge_visible = bool(visible)

    def set_interior_style(self, value: int) -> None:
        self.attrs.fill_style = value

    def set_hatch_index(self, value: int) -> None:
        self.attrs.hatch_index = value

    def set_pattern_index(self, value: int) -> None:
        self.attrs.pattern_index = value

    def set_pattern_size(self, width: float, height: float = 0.0) -> None:
        self.attrs.pattern_size = abs(_finite(width, 0.0)) or self.attrs.pattern_size

    def set_marker_type(self, value: int) -> None:
        self.attrs.marker_type = value

    def set_marker_size(self, value: float) -> None:
        self.attrs.marker_size = abs(_finite(value, self.attrs.marker_size))

    def set_text_font_index(self, value: int) -> None:
        self.attrs.text_font_index = value

    def set_char_height(self, value: float) -> None:
        self.attrs.char_height = abs(_finite(value, 0.0))

    def set_char_expansion(self, value: float) -> None:
        self.attrs.char_expansion = abs(_finite(value, 1.0)) or 1.0

    def set_char_spacing(self, value: float) -> None:
        self.attrs.char_spacing = _finite(value, 0.0)

    def set_char_orientation(self, base: Point, up: Point) -> None:
        if math.hypot(*base) > 1e-12:
            self.attrs.char_orient_base = base
        if math.hypot(*up) > 1e-12:
            self.attrs.char_orient_up = up

    def set_text_path(self, value: int) -> None:
        self.attrs.text_path = value

    def set_text_alignment(self, h: int, v: int) -> None:
        self.attrs.text_align_h = h
        self.attrs.text_align_v = v

    def set_text_precision(self, value: int) -> None:
        self.attrs.text_precision = value

    def set_char_set_index(self, value: int) -> None:
        self.attrs.char_set_index = value

    def set_alt_char_set_index(self, value: int) -> None:
        self.attrs.alt_char_set_index = value

    def set_restricted_text_type(self, value: int) -> None:
        self.attrs.restricted_text_type = value

    def set_line_cap(self, value: int) -> None:
        self.attrs.line_cap = value

    def set_line_join(self, value: int) -> None:
        self.attrs.line_join = value

    def set_edge_cap(self, value: int) -> None:
        self.attrs.edge_cap = value

    def set_edge_join(self, value: int) -> None:
        self.attrs.edge_join = value

    def set_fill_reference_point(self, point: Point) -> None:
        pass

    # -- primitives -----------------------------------------------------------
    def line(self, points: list[Point]) -> None:
        if len(points) >= 2:
            self._ensure_picture().add(PolylineOp([points], self._line_style()))

    def disjoint_line(self, points: list[Point]) -> None:
        subpaths = [points[i : i + 2] for i in range(0, len(points) - 1, 2)]
        subpaths = [s for s in subpaths if len(s) == 2]
        if subpaths:
            self._ensure_picture().add(PolylineOp(subpaths, self._line_style()))

    def marker(self, points: list[Point]) -> None:
        if points:
            self._ensure_picture().add(
                MarkerOp(points, self._marker_style(), self.attrs.marker_type, self.attrs.marker_size)
            )

    def polygon(self, points: list[Point], style: Style | None = None) -> None:
        if len(points) >= 3:
            self._ensure_picture().add(
                PolylineOp([points], style or self._area_style(), closed=True, fill=True)
            )

    def polygon_set(self, polygons: list[list[Point]]) -> None:
        style = self._area_style()
        for points in polygons:
            self.polygon(points, style)

    def circle(self, centre: Point, radius: float) -> None:
        if radius <= 0:
            return
        pts = geometry.ellipse_points(centre, (radius, 0.0), (0.0, radius), self._tolerance())
        self._ensure_picture().add(PolylineOp([pts], self._area_style(), closed=True, fill=True))

    def arc_three_point(self, p1: Point, p2: Point, p3: Point, close: str | None = None) -> None:
        pts = geometry.arc_three_point(p1, p2, p3, self._tolerance())
        if len(pts) < 2:
            return
        if close:
            self._ensure_picture().add(
                PolylineOp([pts], self._area_style(), closed=True, fill=True)
            )
        else:
            self._ensure_picture().add(PolylineOp([pts], self._line_style()))

    def arc_centre(
        self, centre: Point, start: Point, end: Point, radius: float, close: str | None = None
    ) -> None:
        pts, closed = geometry.arc_centre(centre, start, end, radius, close, self._tolerance())
        if len(pts) < 2:
            return
        if close:
            self._ensure_picture().add(PolylineOp([pts], self._area_style(), closed=closed, fill=True))
        else:
            self._ensure_picture().add(PolylineOp([pts], self._line_style()))

    def ellipse(self, centre: Point, v1: Point, v2: Point) -> None:
        pts = geometry.ellipse_points(centre, v1, v2, self._tolerance())
        if len(pts) >= 3:
            self._ensure_picture().add(PolylineOp([pts], self._area_style(), closed=True, fill=True))

    def elliptical_arc(
        self,
        centre: Point,
        v1: Point,
        v2: Point,
        start: Point,
        end: Point,
        close: str | None = None,
    ) -> None:
        pts, closed = geometry.ellipse_arc(centre, v1, v2, start, end, close, self._tolerance())
        if len(pts) < 2:
            return
        if close:
            self._ensure_picture().add(PolylineOp([pts], self._area_style(), closed=closed, fill=True))
        else:
            self._ensure_picture().add(PolylineOp([pts], self._line_style()))

    def polybezier(self, continuity: int, points: list[Point]) -> None:
        if len(points) < 4:
            return
        pts = geometry.flatten_bezier(points, self._tolerance())
        self._ensure_picture().add(PolylineOp([pts], self._line_style()))

    def _tolerance(self) -> float:
        sx, sy = self._span()
        return max(max(sx, sy) / 3000.0, 1e-6)

    def text(self, x: float, y: float, text: str, final: bool = True) -> None:
        self._add_text(x, y, text, None, restricted=False)

    def restricted_text(
        self, width: float, height: float, x: float, y: float, text: str, final: bool = True
    ) -> None:
        self._add_text(x, y, text, abs(_finite(width, 0.0)) or None, restricted=True)

    def append_text(self, x: float, y: float, text: str, final: bool = True) -> None:
        self._add_text(x, y, text, None, restricted=False)

    def _add_text(
        self, x: float, y: float, text: str, box_width: float | None, restricted: bool
    ) -> None:
        if not text:
            return
        self._last_text_pos = (_finite(x), _finite(y))
        size = self.attrs.char_height or self._default_char_height()
        base = self.attrs.char_orient_base
        angle = math.degrees(math.atan2(base[1], base[0]))
        h = self.attrs.text_align_h
        anchor_h = "middle" if h == 2 else "end" if h == 3 else "start"
        v = self.attrs.text_align_v
        cap = size * 0.72
        if v in (1, 2):          # top / cap
            baseline = y - cap
        elif v == 3:             # half
            baseline = y - cap / 2.0
        elif v == 5:             # bottom
            baseline = y + size * 0.2
        else:                    # normal / base
            baseline = y
        style = self._text_style()
        self._ensure_picture().add(
            TextOp(
                x=_finite(x),
                y=_finite(baseline),
                text=text,
                style=style,
                size=max(size, 1e-9),
                angle=angle,
                anchor_h=anchor_h,
                anchor_v="alphabetic",
                expansion=self.attrs.char_expansion,
                box_width=box_width,
                restricted=restricted,
            )
        )

    # -- raster ---------------------------------------------------------------
    def add_raster(
        self,
        image,
        origin: Point,
        x_corner: Point,
        y_corner: Point,
        bitonal: bool = True,
        label: str = "raster",
    ) -> None:
        if image is None:
            return
        self._ensure_picture().add(
            ImageOp(image, origin, x_corner, y_corner, 1.0, label, bitonal)
        )

    def _place_over_extent(self):
        xmin, ymin, xmax, ymax = self._extent()
        return (xmin, ymax), (xmax, ymax), (xmin, ymin)

    def _finish_tile_array(self) -> None:
        array = self._current_tile
        self._current_tile = None
        if array is None:
            return
        image = raster.compose_tile_array(array, self.diag)
        if image is None:
            return
        sx, sy = array.scale_x, array.scale_y
        width = height = 0.0
        if math.isfinite(sx) and sx > 0 and math.isfinite(sy) and sy > 0:
            width = array.total_width / sx
            height = array.total_height / sy
        ox, oy = array.origin
        # Validate the placement rectangle; fall back to the picture extent.
        plausible = (
            math.isfinite(ox) and math.isfinite(oy)
            and 0 < width < 1e7 and 0 < height < 1e7
        )
        if plausible:
            origin = (ox, oy)
            x_corner = (ox + width, oy)
            y_corner = (ox, oy - height)
        else:
            self._warn_once(
                "tile_placement",
                "tile_placement_fallback",
                "tile-array placement scale unusable; using picture extent",
            )
            origin, x_corner, y_corner = self._place_over_extent()
        self.add_raster(image, origin, x_corner, y_corner, True, "tile-array")

    # -- binary element application ------------------------------------------
    def apply_binary(self, el: RawElement) -> None:
        try:
            self._apply_binary(el)
        except ParseError as exc:
            self.diag.error(
                "parameter_decode",
                f"{exc} while decoding C{el.cls}E{el.eid}",
                element=f"C{el.cls}E{el.eid}",
                offset=exc.offset or el.offset,
                action="element skipped",
            )
        except (ValueError, OverflowError, ZeroDivisionError) as exc:
            self.diag.error(
                "element_error",
                f"{exc} while applying C{el.cls}E{el.eid}",
                element=f"C{el.cls}E{el.eid}",
                offset=el.offset,
                action="element skipped",
            )

    def _apply_binary(self, el: RawElement) -> None:
        cls, eid = el.cls, el.eid
        r = Reader(el.payload, self.env, el.offset)
        if cls == 0:
            self._binary_delimiter(eid, r, el)
        elif cls == 1:
            self._binary_metafile_descriptor(eid, r, el)
        elif cls == 2:
            self._binary_picture_descriptor(eid, r, el)
        elif cls == 3:
            self._binary_control(eid, r, el)
        elif cls == 4:
            self._binary_primitive(eid, r, el)
        elif cls == 5:
            self._binary_attribute(eid, r, el)
        elif cls == 6:
            self._binary_escape(eid, r, el)
        elif cls == 7:
            self.diag.info("segment_ignored", "SEGMENT element ignored", element=f"C{cls}E{eid}", offset=el.offset)
        elif cls == 9:
            # WebCGM application structures (object identity/layer metadata)
            # carry no geometry; ignoring them does not affect a static render.
            key = (cls, eid)
            if key not in self._unknown:
                self._unknown.add(key)
                self.diag.info(
                    "application_structure_ignored",
                    f"application structure C{cls}E{eid} ignored",
                    element=f"C{cls}E{eid}",
                    offset=el.offset,
                )
        else:
            key = (cls, eid)
            if key not in self._unknown:
                self._unknown.add(key)
                self.diag.warn(
                    "unknown_element",
                    f"unknown element class {cls}, id {eid}",
                    element=f"C{cls}E{eid}",
                    offset=el.offset,
                    action="skipped",
                )

    def _binary_escape(self, eid: int, r: Reader, el: RawElement) -> None:
        escape_id = r.read_uint(16) if r.remaining() >= 2 else None
        purpose = KNOWN_ESCAPES.get(escape_id)
        if purpose is not None:
            if ("esc", escape_id) not in self._unknown:
                self._unknown.add(("esc", escape_id))
                self.diag.info(
                    "escape_ignored",
                    f"registered escape 0x{escape_id:04X} ({purpose}) ignored",
                    element=f"C6E{eid}",
                    offset=el.offset,
                )
            return
        self.diag.warn(
            "escape_unsupported",
            f"unregistered escape 0x{escape_id:04X} ignored"
            if escape_id is not None
            else "malformed ESCAPE element ignored",
            element=f"C6E{eid}",
            offset=el.offset,
        )

    def _binary_delimiter(self, eid: int, r: Reader, el: RawElement) -> None:
        if eid == 1:
            self.begin_metafile(r.read_string() if r.remaining() else "")
        elif eid == 2:
            self.end_metafile()
        elif eid == 3:
            self.begin_picture(r.read_string() if r.remaining() else "")
        elif eid == 4:
            self.begin_picture_body()
        elif eid == 5:
            self.end_picture()
        elif eid in (19,):
            array = raster.parse_tile_array_header(el.payload, self.env.vdc_size())
            if array is None:
                self.diag.warn("tile_header", "tile-array header could not be parsed", offset=el.offset)
            self._current_tile = array
            self._tile_pos = 0
        elif eid == 20:
            self._finish_tile_array()
        elif eid in (21, 22):
            self._aps_depth += 1
        elif eid == 23:
            self._aps_depth = max(0, self._aps_depth - 1)
        else:
            self.diag.info("delimiter_ignored", f"delimiter C0E{eid} ignored", offset=el.offset)

    def _binary_metafile_descriptor(self, eid: int, r: Reader, el: RawElement) -> None:
        if eid == 1:
            self.doc.version = r.read_uint(16)
        elif eid == 2:
            self.doc.description = r.read_string()
            low = self.doc.description.lower()
            if "webcgm" in low:
                self.doc.profile = "WebCGM"
            elif "grexchange" in low or "ata" in low:
                self.doc.profile = "ATA GREXCHANGE"
            elif "cals" in low or "28003" in low:
                self.doc.profile = "CALS"
        elif eid == 3:
            self.set_vdc_type(r.read_uint(16))
        elif eid == 4:
            self.set_integer_precision(abs(r.read_sint(16)))
        elif eid == 5:
            form, exp, mant = r.read_uint(16), r.read_uint(16), r.read_uint(16)
            self.set_real_precision(form, exp, mant)
        elif eid == 6:
            self.set_index_precision(abs(r.read_sint(16)))
        elif eid == 7:
            self.set_colour_precision(abs(r.read_sint(16)))
        elif eid == 8:
            self.set_colour_index_precision(abs(r.read_sint(16)))
        elif eid == 9:
            r.read_colour_index()
        elif eid == 10:
            bits = self.env.colour_prec
            minima = (r.read_uint(bits), r.read_uint(bits), r.read_uint(bits))
            maxima = (r.read_uint(bits), r.read_uint(bits), r.read_uint(bits))
            self.set_colour_value_extent(minima, maxima)
        elif eid == 11:
            pass
        elif eid == 12:
            self._apply_defaults_replacement(el.payload)
        elif eid == 13:
            fonts = []
            while r.remaining() >= 1:
                fonts.append(r.read_string())
            self.add_fonts(fonts)
        elif eid == 14:
            self.diag.info("charset_list", "character set list recorded only", offset=el.offset)
        elif eid == 15:
            announcer = r.read_uint(16)
            if announcer != 1:
                self._warn_once(
                    "char_coding",
                    "character_coding",
                    f"character coding announcer {announcer} is not basic 8-bit",
                )
        elif eid == 16:
            pass
        elif eid == 17:
            self.set_max_extent(r.read_extent())
        elif eid == 34:
            self._read_colour_table(r)
        else:
            self.diag.info("descriptor_ignored", f"metafile descriptor C1E{eid} ignored", offset=el.offset)

    def _apply_defaults_replacement(self, payload: bytes) -> None:
        saved = self.attrs
        self.attrs = self.defaults
        try:
            from .binary import iter_elements

            sub_diag = Diagnostics()
            for el in iter_elements(payload, sub_diag):
                if el.cls in (1, 2, 3, 5, 0):
                    try:
                        self._apply_binary(el)
                    except ParseError:
                        pass
            self.diag.extend(sub_diag)
        finally:
            self.attrs = saved

    def _binary_picture_descriptor(self, eid: int, r: Reader, el: RawElement) -> None:
        if eid == 1:
            mode = r.read_uint(16)
            factor = r.read_real() if r.remaining() >= 4 else 1.0
            self.set_scaling_mode(mode, factor)
        elif eid == 2:
            self.set_colour_mode(r.read_uint(16))
        elif eid == 3:
            self.set_line_width_mode(r.read_uint(16))
        elif eid == 4:
            r.read_uint(16)  # marker size mode, applied when markers are implemented
        elif eid == 5:
            self.set_edge_width_mode(r.read_uint(16))
        elif eid == 6:
            self.set_extent(r.read_extent())
        elif eid == 7:
            bits = self.env.colour_prec
            rgb = (r.read_uint(bits), r.read_uint(bits), r.read_uint(bits))
            self.set_background(self.palette.scale_direct(rgb))
        else:
            self.diag.info("picture_descriptor_ignored", f"picture descriptor C2E{eid} ignored", offset=el.offset)

    def _binary_control(self, eid: int, r: Reader, el: RawElement) -> None:
        if eid == 1:
            self.set_vdc_integer_precision(abs(r.read_sint(16)))
        elif eid == 2:
            form, exp, mant = r.read_uint(16), r.read_uint(16), r.read_uint(16)
            self.set_vdc_real_precision(form, exp, mant)
        elif eid == 3:
            pass
        elif eid == 4:
            self.set_transparency(bool(r.read_uint(16)))
        elif eid == 5:
            rect = (r.read_vdc(), r.read_vdc(), r.read_vdc(), r.read_vdc())
            self.set_clip(True, rect)
        elif eid == 6:
            self.set_clip(bool(r.read_uint(16)))
        else:
            self.diag.info("control_ignored", f"control C3E{eid} ignored", offset=el.offset)

    def _read_real_or_vdc(self, r: Reader) -> float:
        size = 8 if self.env.real_bytes == 8 else 4
        if r.remaining() >= size:
            return r.read_real()
        if r.remaining() >= self.env.vdc_size():
            return r.read_vdc()
        raise ParseError("insufficient bytes for width/size parameter", r.offset())

    def _read_colour_table(self, r: Reader) -> None:
        start = r.read_colour_index()
        comp_bits = self.env.colour_prec
        nbytes = max(1, (comp_bits + 7) // 8)
        colours: list[RGB] = []
        while r.remaining() >= 3 * nbytes:
            comps = tuple(r.read_uint(comp_bits) for _ in range(3))
            colours.append(self.palette.scale_direct(comps))  # type: ignore[arg-type]
        self.set_colour_table(start, colours)

    def _read_direct_rgb(self, r: Reader) -> RGB:
        bits = self.env.colour_prec
        return self.palette.scale_direct((r.read_uint(bits), r.read_uint(bits), r.read_uint(bits)))

    def _binary_primitive(self, eid: int, r: Reader, el: RawElement) -> None:
        if eid == 1:
            self.line(r.read_points())
        elif eid == 2:
            self.disjoint_line(r.read_points())
        elif eid == 3:
            self.marker(r.read_points())
        elif eid == 4:
            x, y = r.read_point()
            r.read_uint(16)  # final flag
            self.text(x, y, r.read_string())
        elif eid == 5:
            width = r.read_vdc()
            height = r.read_vdc()
            x, y = r.read_point()
            r.read_uint(16)
            self.restricted_text(width, height, x, y, r.read_string())
        elif eid == 6:
            self._binary_append_text(el, r)
        elif eid == 7:
            self.polygon(r.read_points())
        elif eid == 8:
            polygons = self._decode_polygon_set(el.payload)
            if polygons:
                self.polygon_set(polygons)
            else:
                self.diag.warn(
                    "polygon_set_undecoded",
                    "POLYGON SET payload did not match ISO or ATA layout",
                    offset=el.offset,
                )
        elif eid == 9:
            decoded = raster.decode_cell_array(r, self.env, self.palette, self.diag)
            if decoded is not None:
                image, p, q, rr = decoded
                self.add_raster(image, rr, (rr[0] + q[0] - p[0], rr[1] + q[1] - p[1]), p, False, "cell-array")
        elif eid == 10:
            self.diag.warn("gdp_unsupported", "GENERALIZED DRAWING PRIMITIVE ignored", offset=el.offset)
        elif eid == 11:
            p1 = r.read_point()
            p2 = r.read_point()
            self.polygon([p1, (p2[0], p1[1]), p2, (p1[0], p2[1])])
        elif eid == 12:
            centre = r.read_point()
            radius = r.read_vdc()
            self.circle(centre, abs(radius))
        elif eid == 13:
            self.arc_three_point(r.read_point(), r.read_point(), r.read_point())
        elif eid == 14:
            self.arc_three_point(r.read_point(), r.read_point(), r.read_point(), close="chord")
        elif eid == 15:
            centre = r.read_point()
            sv = r.read_point()
            ev = r.read_point()
            radius = r.read_vdc()
            self.arc_centre(centre, sv, ev, abs(radius))
        elif eid == 16:
            centre = r.read_point()
            sv = r.read_point()
            ev = r.read_point()
            radius = r.read_vdc()
            close_type = r.read_enum()
            self.arc_centre(centre, sv, ev, abs(radius), CLOSE_NAMES.get(close_type))
        elif eid == 17:
            centre = r.read_point()
            v1 = _offset(r.read_point(), centre)
            v2 = _offset(r.read_point(), centre)
            self.ellipse(centre, v1, v2)
        elif eid == 18:
            centre = r.read_point()
            v1 = _offset(r.read_point(), centre)
            v2 = _offset(r.read_point(), centre)
            start = r.read_point()
            end = r.read_point()
            self.elliptical_arc(centre, v1, v2, start, end)
        elif eid == 19:
            centre = r.read_point()
            v1 = _offset(r.read_point(), centre)
            v2 = _offset(r.read_point(), centre)
            start = r.read_point()
            end = r.read_point()
            close_type = r.read_enum()
            self.elliptical_arc(centre, v1, v2, start, end, CLOSE_NAMES.get(close_type))
        elif eid == 26:
            continuity = r.read_uint(16)
            self.polybezier(continuity, r.read_points())
        elif eid == 28:
            self._private_tile(el)
        elif eid == 29:
            image = raster.decode_jpeg(el.payload, self.diag)
            if image is not None:
                origin, x_corner, y_corner = self._place_over_extent()
                self.add_raster(image, origin, x_corner, y_corner, False, "jpeg")
            else:
                self.diag.warn("private_raster", "private JPEG raster not decoded", offset=el.offset)
        else:
            self.diag.warn(
                "primitive_unsupported",
                f"graphical primitive C4E{eid} is not implemented",
                element=f"C4E{eid}",
                offset=el.offset,
                action="skipped",
            )

    def _binary_append_text(self, el: RawElement, r: Reader) -> None:
        try:
            x, y = r.read_point()
            final = r.read_uint(16)
            text = r.read_string()
            self.append_text(x, y, text, bool(final))
            return
        except ParseError:
            pass
        # ATA/S1000D variant: final flag + string, continuing the last text
        # element's position.
        fallback = Reader(el.payload, self.env, el.offset)
        try:
            final = fallback.read_uint(16)
            text = fallback.read_string()
        except ParseError:
            self.diag.warn(
                "append_text_undecoded",
                "APPEND TEXT payload did not match ISO or ATA layout",
                offset=el.offset,
            )
            return
        if self._last_text_pos is None:
            self.diag.warn(
                "append_text_orphan",
                "APPEND TEXT without a preceding text position",
                offset=el.offset,
            )
            return
        self.append_text(self._last_text_pos[0], self._last_text_pos[1], text, bool(final))

    def _decode_polygon_set(self, payload: bytes) -> list[list[Point]]:
        # ISO form: polygon count, then each polygon's point count and points.
        trial = Reader(payload, self.env, 0)
        try:
            count = trial.read_int()
            if 0 <= count <= 100_000:
                polygons: list[list[Point]] = []
                for _ in range(count):
                    n = trial.read_int()
                    if n < 0:
                        raise ParseError("negative point count")
                    polygons.append(trial.read_points(n))
                if polygons and trial.remaining() == 0:
                    return polygons
        except ParseError:
            pass
        # ATA/S1000D variant: (x, y, edge_out_flag) triples terminated by a
        # flag of 2 (last) or 3 (last and closed).  Some files omit flags for
        # an unterminated final polygon.
        stride = self.env.vdc_size() * 2 + 2
        if stride <= 2 or not payload or len(payload) % stride:
            return []
        reader = Reader(payload, self.env, 0)
        polygons = []
        current: list[Point] = []
        while reader.remaining() >= stride:
            current.append(reader.read_point())
            flag = reader.read_uint(16)
            if flag > 3:
                return []
            if flag in (2, 3):
                if len(current) >= 3:
                    polygons.append(current)
                current = []
        if len(current) >= 3:
            polygons.append(current)
        return polygons

    def _private_tile(self, el: RawElement) -> None:
        if self._current_tile is not None:
            tile = raster.split_tile_payload(el.payload)
            cols = self._current_tile.cols or 1
            col = self._tile_pos % cols
            row = self._tile_pos // cols
            self._current_tile.tiles.append((col, row, tile))
            self._tile_pos += 1
        else:
            self.diag.warn(
                "private_raster_orphan",
                "private raster tile appeared outside a tile array; extent placement used",
                offset=el.offset,
            )
            # Best effort: untile a 1x1 image using the picture extent and a G4 guess.
            tile = raster.split_tile_payload(el.payload)
            xmin, ymin, xmax, ymax = self._extent()
            width = max(1, int(round(xmax - xmin)))
            height = max(1, int(round(ymax - ymin)))
            image = raster.decode_bitonal(
                tile.data, width, height, tile.compression, tile.row_padding, tile.bit_order
            )
            if image is not None:
                origin, x_corner, y_corner = self._place_over_extent()
                self.add_raster(image, origin, x_corner, y_corner, True, "private-raster")

    def _binary_attribute(self, eid: int, r: Reader, el: RawElement) -> None:
        if eid == 2:
            self.set_line_type(r.read_uint(16))
        elif eid == 3:
            self.set_line_width(self._read_real_or_vdc(r))
        elif eid == 4:
            self.set_line_colour(r.read_colour())
        elif eid == 6:
            self.set_marker_type(r.read_uint(16))
        elif eid == 7:
            self.set_marker_size(self._read_real_or_vdc(r))
        elif eid == 8:
            self.set_marker_colour(r.read_colour())
        elif eid == 10:
            self.set_text_font_index(r.read_index())
        elif eid == 11:
            self.set_text_precision(r.read_uint(16))
        elif eid == 12:
            self.set_char_expansion(r.read_real())
        elif eid == 13:
            self.set_char_spacing(r.read_real())
        elif eid == 14:
            self.set_text_colour(r.read_colour())
        elif eid == 15:
            self.set_char_height(r.read_vdc())
        elif eid == 16:
            up = r.read_point()
            base = r.read_point()
            self.set_char_orientation(base, up)
        elif eid == 17:
            self.set_text_path(r.read_uint(16))
        elif eid == 18:
            h = r.read_uint(16)
            v = r.read_uint(16)
            self.set_text_alignment(h, v)
        elif eid == 19:
            self.set_char_set_index(r.read_index())
        elif eid == 20:
            self.set_alt_char_set_index(r.read_index())
        elif eid == 22:
            self.set_interior_style(r.read_uint(16))
        elif eid == 23:
            self.set_fill_colour(r.read_colour())
        elif eid == 24:
            self.set_hatch_index(r.read_index())
        elif eid == 25:
            self.set_pattern_index(r.read_index())
        elif eid == 27:
            self.set_edge_type(r.read_uint(16))
        elif eid == 28:
            self.set_edge_width(self._read_real_or_vdc(r))
        elif eid == 29:
            self.set_edge_colour(r.read_colour())
        elif eid == 30:
            self.set_edge_visibility(bool(r.read_uint(16)))
        elif eid == 31:
            self.set_fill_reference_point(r.read_point())
        elif eid == 32:
            self.diag.info("pattern_table", "pattern table ignored", offset=el.offset)
        elif eid == 33:
            w = r.read_real() if r.remaining() >= 4 else 0.0
            h = r.read_real() if r.remaining() >= 4 else w
            self.set_pattern_size(w, h)
        elif eid == 34:
            self._read_colour_table(r)
        elif eid == 35:
            pass
        elif eid == 36:
            pass
        elif eid == 37:
            self.set_line_cap(r.read_uint(16))
        elif eid == 38:
            self.set_line_join(r.read_uint(16))
        elif eid == 42:
            self.set_restricted_text_type(r.read_uint(16))
        elif eid == 44:
            self.set_edge_cap(r.read_uint(16))
        elif eid == 45:
            self.set_edge_join(r.read_uint(16))
        else:
            if eid not in (1, 5, 9, 21, 26):
                self.diag.info("attribute_ignored", f"attribute C5E{eid} ignored", offset=el.offset)

    # -- clear-text application ----------------------------------------------
    def _nums(self, cmd: ClearCommand) -> list[float]:
        return [_finite(v, 0.0) for v in cmd.numbers()]

    def _word(self, cmd: ClearCommand) -> str:
        words = cmd.words()
        return words[0] if words else ""

    def _on_off(self, cmd: ClearCommand) -> bool:
        return self._word(cmd) in ("ON", "TRUE", "YES", "1")

    def _close_type(self, cmd: ClearCommand) -> str:
        words = cmd.words()
        for w in words:
            if w in ("PIE", "CHORD"):
                return w.lower()
        nums = cmd.numbers()
        if nums:
            return CLOSE_NAMES.get(int(nums[-1]), None)  # type: ignore[return-value]
        return None  # type: ignore[return-value]

    def apply_clear(self, cmd: ClearCommand) -> None:
        try:
            self._apply_clear(cmd)
        except (ValueError, IndexError) as exc:
            self.diag.error(
                "clear_command",
                f"{exc} while applying {cmd.name}",
                offset=cmd.line,
                action="command skipped",
            )

    def _apply_clear(self, cmd: ClearCommand) -> None:
        name = cmd.name
        nums = self._nums(cmd)
        word = self._word(cmd)

        if name == "BEGMF":
            self.begin_metafile(cmd.strings()[0] if cmd.strings() else "")
        elif name == "ENDMF":
            self.end_metafile()
        elif name == "MFVERSION":
            self.doc.version = int(nums[0]) if nums else 0
        elif name == "MFDESC":
            self.doc.description = " ".join(cmd.strings())
            low = self.doc.description.lower()
            if "webcgm" in low:
                self.doc.profile = "WebCGM"
            elif "grexchange" in low or "ata" in low:
                self.doc.profile = "ATA GREXCHANGE"
        elif name in ("MFELEMLIST", "CHARSETLIST", "MFDEFAULTREPLACEMENT"):
            pass
        elif name == "FONTLIST":
            self.add_fonts(cmd.strings())
        elif name == "VDCTYPE":
            self.set_vdc_type(1 if word == "REAL" else 0)
        elif name == "COLRPREC":
            v = int(nums[0]) if nums else 8
            if v > 32:
                self.palette.set_value_extent((v, v, v))
            else:
                self.set_colour_precision(v)
        elif name == "COLRINDEXPREC":
            v = int(nums[0]) if nums else 8
            if v <= 32:
                self.set_colour_index_precision(v)
        elif name == "COLRVALUEEXT" and len(nums) >= 6:
            self.set_colour_value_extent(
                (int(nums[0]), int(nums[1]), int(nums[2])),
                (int(nums[3]), int(nums[4]), int(nums[5])),
            )
        elif name == "MAXCOLRINDEX":
            pass
        elif name == "INTEGERPREC" and len(nums) >= 2:
            mx = max(abs(nums[0]), abs(nums[1]))
            self.set_integer_precision(8 if mx <= 127 else 16 if mx <= 32767 else 32)
        elif name == "REALPREC" and nums:
            self.set_real_precision(0, 9, 23)
        elif name == "CHARCODING":
            if word not in ("BASIC8BIT", ""):
                self._warn_once("char_coding", "character_coding", f"character coding {word} is not basic 8-bit")
        elif name == "MAXVDCEXT" and len(nums) >= 4:
            self.set_max_extent((nums[0], nums[1], nums[2], nums[3]))

        elif name == "BEGPIC":
            self.begin_picture(cmd.strings()[0] if cmd.strings() else "")
        elif name == "ENDPIC":
            self.end_picture()
        elif name == "BEGPICBODY":
            self.begin_picture_body()
        elif name == "SCALEMODE":
            self.set_scaling_mode(1 if word == "METRIC" else 0, nums[0] if nums else 1.0)
        elif name == "VDCEXT" and len(nums) >= 4:
            self.set_extent((nums[0], nums[1], nums[2], nums[3]))
        elif name == "COLRMODE":
            self.set_colour_mode(0 if word == "INDEXED" else 1)
        elif name == "LINEWIDTHMODE":
            self.set_line_width_mode(self._mode_word(word))
        elif name == "EDGEWIDTHMODE":
            self.set_edge_width_mode(self._mode_word(word))
        elif name == "BACKCOLR" and len(nums) >= 3:
            self.set_background((int(nums[0]), int(nums[1]), int(nums[2])))
        elif name == "LINEEDGETYPEDEF" and len(nums) >= 1:
            index = int(nums[0])
            if len(nums) >= 3:
                total = nums[1]
                parts = [v / 10000.0 * total for v in nums[2:]]
                self.set_line_type_definition(index, parts)
        elif name == "CLIP":
            on = self._on_off(cmd)
            rect = (nums[0], nums[1], nums[2], nums[3]) if len(nums) >= 4 else None
            self.set_clip(on, rect)
        elif name == "TRANSPARENCY":
            self.set_transparency(self._on_off(cmd))
        elif name == "VDCREALPREC":
            bits = int(nums[2]) if len(nums) >= 3 else 32
            self.set_vdc_real_precision(0, 9, 52 if bits > 32 else 23)
        elif name == "VDCINTEGERPREC" and nums:
            self.set_vdc_integer_precision(int(nums[0]))
        elif name == "COLRTABLE" and nums:
            start = int(nums[0])
            colours = [
                (int(nums[i]), int(nums[i + 1]), int(nums[i + 2]))
                for i in range(1, len(nums) - 2, 3)
            ]
            self.set_colour_table(start, colours)
        elif name == "EDGEVIS":
            self.set_edge_visibility(self._on_off(cmd))
        elif name == "RESTRTEXTTYPE" and nums:
            self.set_restricted_text_type(int(nums[0]))
        elif name == "CHARSETINDEX" and nums:
            self.set_char_set_index(int(nums[0]))
        elif name == "ALTCHARSETINDEX" and nums:
            self.set_alt_char_set_index(int(nums[0]))
        elif name == "FONTPROP":
            # Font selection metadata; glyphs come from the backend's font.
            if "FONTPROP" not in self._unknown_cmd:
                self._unknown_cmd.add("FONTPROP")
                self.diag.info(
                    "font_properties_ignored",
                    "FONTPROP ignored; backend font substitution applies",
                    offset=cmd.line,
                )
        elif name == "TRANSPCELLCOLR":
            self.diag.info(
                "attribute_ignored",
                "TRANSPCELLCOLR ignored",
                offset=cmd.line,
            )
        elif name in ("BEGFIGURE", "ENDFIGURE"):
            if "FIGURE" not in self._unknown_cmd:
                self._unknown_cmd.add("FIGURE")
                self.diag.info(
                    "figure_group_ignored",
                    "figure grouping ignored; draw order preserved",
                    offset=cmd.line,
                )

        elif name in ("BEGAPS", "BEGAPSBODY", "ENDAPS", "APSATTR"):
            if name in ("BEGAPS", "BEGAPSBODY"):
                self._aps_depth += 1
            elif name == "ENDAPS":
                self._aps_depth = max(0, self._aps_depth - 1)

        elif name == "LINECOLR":
            self.set_line_colour(self._clear_colour(nums))
        elif name == "FILLCOLR":
            self.set_fill_colour(self._clear_colour(nums))
        elif name == "EDGECOLR":
            self.set_edge_colour(self._clear_colour(nums))
        elif name == "TEXTCOLR":
            self.set_text_colour(self._clear_colour(nums))
        elif name == "MARKERCOLR":
            self.set_marker_colour(self._clear_colour(nums))
        elif name == "LINETYPE" and nums:
            self.set_line_type(int(nums[0]))
        elif name == "LINEWIDTH" and nums:
            self.set_line_width(nums[0])
        elif name == "EDGETYPE" and nums:
            self.set_edge_type(int(nums[0]))
        elif name == "EDGEWIDTH" and nums:
            self.set_edge_width(nums[0])
        elif name == "INTSTYLE":
            self.set_interior_style(INTERIOR_NAMES.get(word, 1))
        elif name == "HATCHINDEX" and nums:
            self.set_hatch_index(int(nums[0]))
        elif name == "PATINDEX" and nums:
            self.set_pattern_index(int(nums[0]))
        elif name == "MARKERTYPE" and nums:
            self.set_marker_type(int(nums[0]))
        elif name == "MARKERSIZE" and nums:
            self.set_marker_size(nums[0])
        elif name == "TEXTFONTINDEX" and nums:
            self.set_text_font_index(int(nums[0]))
        elif name == "CHARHEIGHT" and nums:
            self.set_char_height(nums[0])
        elif name == "CHAREXPAN" and nums:
            self.set_char_expansion(nums[0])
        elif name == "CHARSPACE" and nums:
            self.set_char_spacing(nums[0])
        elif name == "CHARORI" and len(nums) >= 4:
            self.set_char_orientation((nums[2], nums[3]), (nums[0], nums[1]))
        elif name == "TEXTPATH" and nums:
            self.set_text_path(int(nums[0]))
        elif name == "TEXTALIGN":
            h = self._align_h(cmd)
            v = self._align_v(cmd)
            self.set_text_alignment(h, v)
        elif name == "TEXTPRECISION" and nums:
            self.set_text_precision(int(nums[0]))
        elif name == "LINECAP" and nums:
            self.set_line_cap(int(nums[0]))
        elif name == "LINEJOIN" and nums:
            self.set_line_join(int(nums[0]))
        elif name == "EDGECAP" and nums:
            self.set_edge_cap(int(nums[0]))
        elif name == "EDGEJOIN" and nums:
            self.set_edge_join(int(nums[0]))

        elif name == "LINE" and len(nums) >= 4:
            self.line([(nums[0], nums[1]), (nums[2], nums[3])])
        elif name == "POLYLINE" and len(nums) >= 4:
            self.line(self._pairs(nums))
        elif name == "POLYGON" and len(nums) >= 6:
            self.polygon(self._pairs(nums))
        elif name == "POLYGONSET":
            self.diag.warn("polygonset_clear", "clear-text POLYGONSET not fully supported", offset=cmd.line)
        elif name == "CIRCLE" and len(nums) >= 3:
            self.circle((nums[0], nums[1]), abs(nums[2]))
        elif name in ("ARC", "ARC3PT") and len(nums) >= 6:
            self.arc_three_point((nums[0], nums[1]), (nums[2], nums[3]), (nums[4], nums[5]))
        elif name == "ARCCTR" and len(nums) >= 7:
            self.arc_centre((nums[0], nums[1]), (nums[2], nums[3]), (nums[4], nums[5]), abs(nums[6]))
        elif name == "ARCCTRCLOSE" and len(nums) >= 7:
            self.arc_centre(
                (nums[0], nums[1]), (nums[2], nums[3]), (nums[4], nums[5]),
                abs(nums[6]), self._close_type(cmd),
            )
        elif name == "ELLIPSE" and len(nums) >= 6:
            centre = (nums[0], nums[1])
            self.ellipse(centre, _offset((nums[2], nums[3]), centre), _offset((nums[4], nums[5]), centre))
        elif name == "ELLIPARC" and len(nums) >= 10:
            centre = (nums[0], nums[1])
            self.elliptical_arc(
                centre, _offset((nums[2], nums[3]), centre), _offset((nums[4], nums[5]), centre),
                (nums[6], nums[7]), (nums[8], nums[9]),
            )
        elif name == "ELLIPARCCLOSE" and len(nums) >= 10:
            centre = (nums[0], nums[1])
            self.elliptical_arc(
                centre, _offset((nums[2], nums[3]), centre), _offset((nums[4], nums[5]), centre),
                (nums[6], nums[7]), (nums[8], nums[9]), self._close_type(cmd),
            )
        elif name == "POLYBEZIER" and len(nums) >= 3:
            continuity = int(nums[0])
            self.polybezier(continuity, self._pairs(nums[1:]))
        elif name == "TEXT" and len(nums) >= 2:
            self.text(nums[0], nums[1], cmd.strings()[0] if cmd.strings() else "")
        elif name == "RESTRTEXT" and len(nums) >= 4:
            self.restricted_text(
                nums[0], nums[1], nums[2], nums[3],
                cmd.strings()[0] if cmd.strings() else "",
            )
        elif name in ("APPENDTEXT", "APNDTEXT") and len(nums) >= 2:
            self.append_text(nums[0], nums[1], cmd.strings()[0] if cmd.strings() else "")

        elif name == "BEGTILEARRAY":
            self._begin_clear_tile_array(nums)
        elif name in ("BITONALTILE", "MONOCHROMETILE", "COLOURTILE", "COLORTILE", "GREYTILE"):
            self._clear_tile(cmd, nums, name)
        elif name == "ENDTILEARRAY":
            self._finish_tile_array()
        elif name in ("CELLARRAY", "CELLARRAYRUNLENGTH"):
            self.diag.warn("cellarray_clear", "clear-text CELL ARRAY not supported", offset=cmd.line)
        else:
            if name not in self._unknown_cmd:
                self._unknown_cmd.add(name)
                self.diag.info("unknown_command", f"unknown clear-text command {name}", offset=cmd.line)

    @staticmethod
    def _mode_word(word: str) -> int:
        return {"ABS": 0, "SCALED": 1, "FRACTIONAL": 2, "MM": 3}.get(word, 0)

    @staticmethod
    def _align_h(cmd: ClearCommand) -> int:
        for w in cmd.words():
            if w in ("LEFT",):
                return 1
            if w in ("CTR", "CENTER", "CENTRE"):
                return 2
            if w == "RIGHT":
                return 3
        nums = cmd.numbers()
        return int(nums[0]) if nums else 0

    @staticmethod
    def _align_v(cmd: ClearCommand) -> int:
        for w in cmd.words():
            if w == "TOP":
                return 1
            if w == "CAP":
                return 2
            if w in ("HALF", "HALF"):
                return 3
            if w == "BASE":
                return 4
            if w == "BOTTOM":
                return 5
        nums = cmd.numbers()
        return int(nums[1]) if len(nums) >= 2 else 0

    @staticmethod
    def _pairs(nums: list[float]) -> list[Point]:
        return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]

    def _clear_colour(self, nums: list[float]):
        if self.env.colour_mode == 0:
            return ("index", int(nums[0]) if nums else 0)
        if len(nums) >= 3:
            return ("direct", (int(nums[0]), int(nums[1]), int(nums[2])))
        return ("index", int(nums[0]) if nums else 0)

    def _begin_clear_tile_array(self, nums: list[float]) -> None:
        if len(nums) < 7:
            self.diag.warn("tile_header", "clear-text BEGTILEARRAY has too few values")
            return
        # Clear-text layout (IsoDraw): origin, cell-path, two reserved values,
        # column/row counts, tile size, scale, rotation, reserved, total size.
        if len(nums) >= 14:
            origin = (nums[0], nums[1])
            cell_path = int(nums[2])
            cols = max(1, int(nums[4]))
            rows = max(1, int(nums[5]))
            tile_w = max(1, int(nums[6]))
            tile_h = max(1, int(nums[7]))
            scale_x, scale_y = nums[8], nums[9]
            rotation = nums[10]
            total_w, total_h = int(nums[12]), int(nums[13])
        else:
            origin = (nums[0], nums[1])
            cell_path = int(nums[2])
            cols = max(1, int(nums[3]))
            rows = max(1, int(nums[4]))
            tile_w = max(1, int(nums[5]))
            tile_h = max(1, int(nums[6]))
            scale_x = scale_y = rotation = 0.0
            total_w = int(nums[-2]) if len(nums) >= 2 else tile_w * cols
            total_h = int(nums[-1]) if len(nums) >= 1 else tile_h * rows
        self._current_tile = raster.TileArray(
            origin, cell_path, cols, rows, tile_w, tile_h, scale_x, scale_y, rotation,
            total_w or tile_w * cols, total_h or tile_h * rows,
        )
        self._tile_pos = 0

    def _clear_tile(self, cmd: ClearCommand, nums: list[float], name: str) -> None:
        if self._current_tile is None:
            self.diag.warn("tile_orphan", f"{name} outside a tile array", offset=cmd.line)
            return
        # The hex payload is wrapped across whitespace; reassemble every hex
        # fragment after the quoted marker (the parameters precede it).
        last_quoted = max((i for i, t in enumerate(cmd.args) if t.quoted), default=-1)
        fragments: list[str] = []
        if last_quoted >= 0:
            for tok in cmd.args[last_quoted + 1:]:
                text = tok.text.strip()
                if text and all(c in "0123456789abcdefABCDEF" for c in text):
                    fragments.append(text)
        if not fragments:
            best = ""
            for tok in cmd.args:
                text = tok.text.strip()
                if len(text) > len(best) and len(text) >= 8 and all(
                    c in "0123456789abcdefABCDEF" for c in text
                ):
                    best = text
            fragments = [best] if best else []
        hexstr = "".join(fragments)
        if not hexstr:
            self.diag.warn("tile_payload", f"{name} has no hex payload", offset=cmd.line)
            return
        if len(hexstr) % 2:
            hexstr = hexstr[:-1]
        try:
            data = bytes.fromhex(hexstr)
        except ValueError:
            self.diag.warn("tile_payload", f"{name} payload is not valid hex", offset=cmd.line)
            return
        compression = int(nums[0]) if nums else 0
        row_padding = int(nums[1]) if len(nums) >= 2 and name in ("BITONALTILE", "MONOCHROMETILE") else 0
        bit_order = int(nums[2]) if len(nums) >= 3 else 0
        tile = raster.TilePayload(compression, row_padding, bit_order, 0, data)
        cols = self._current_tile.cols or 1
        col = self._tile_pos % cols
        row = self._tile_pos // cols
        self._current_tile.tiles.append((col, row, tile))
        self._tile_pos += 1
