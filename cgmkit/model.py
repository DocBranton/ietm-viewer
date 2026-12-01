# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Intermediate representation shared by the interpreters and renderers."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Optional


RGB = tuple[int, int, int]
Point = tuple[float, float]


SEVERITY_INFO = "info"
SEVERITY_WARNING = "warning"
SEVERITY_ERROR = "error"


@dataclass
class Diagnostic:
    severity: str
    code: str
    message: str
    element: str = ""
    offset: Optional[int] = None
    action: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "element": self.element,
            "offset": self.offset,
            "action": self.action,
        }


class Diagnostics:
    """Ordered diagnostic sink with convenience helpers."""

    def __init__(self) -> None:
        self.items: list[Diagnostic] = []

    def add(
        self,
        severity: str,
        code: str,
        message: str,
        element: str = "",
        offset: Optional[int] = None,
        action: str = "",
    ) -> None:
        self.items.append(Diagnostic(severity, code, message, element, offset, action))

    def info(self, code: str, message: str, **kw: Any) -> None:
        self.add(SEVERITY_INFO, code, message, **kw)

    def warn(self, code: str, message: str, **kw: Any) -> None:
        self.add(SEVERITY_WARNING, code, message, **kw)

    def error(self, code: str, message: str, **kw: Any) -> None:
        self.add(SEVERITY_ERROR, code, message, **kw)

    def extend(self, other: "Diagnostics") -> None:
        self.items.extend(other.items)

    def count(self, severity: str) -> int:
        return sum(1 for d in self.items if d.severity == severity)

    def __len__(self) -> int:
        return len(self.items)


@dataclass
class Hatch:
    """Resolved hatch fill: parallel lines at an angle, spaced in VDC units."""

    angle_deg: float = 45.0
    spacing: float = 1.0
    width: float = 0.5
    colour: RGB = (0, 0, 0)
    cross: bool = False


@dataclass
class Style:
    stroke: Optional[RGB] = (0, 0, 0)
    stroke_width: float = 1.0
    dash: tuple[float, ...] = ()
    line_cap: str = "butt"      # butt | round | square
    line_join: str = "miter"    # miter | round | bevel
    fill: Optional[RGB] = None
    hatch: Optional[Hatch] = None
    opacity: float = 1.0
    clip: Optional[tuple[float, float, float, float]] = None
    font_family: str = "DejaVu Sans, Helvetica, Arial, sans-serif"
    font_weight: str = "normal"
    font_style: str = "normal"

    def clone(self) -> "Style":
        return replace(self)


@dataclass
class PolylineOp:
    """One or more point sequences drawn together.

    ``closed`` fills/adds a closing segment for each subpath.  ``subpaths``
    keeps disjoint line segments independent instead of joining them.
    """

    subpaths: list[list[Point]]
    style: Style
    closed: bool = False
    fill: bool = False


@dataclass
class MarkerOp:
    points: list[Point]
    style: Style
    marker_type: int = 1
    size: float = 1.0


@dataclass
class TextOp:
    x: float
    y: float
    text: str
    style: Style
    size: float
    angle: float = 0.0          # degrees CCW in VDC space
    anchor_h: str = "start"     # start | middle | end
    anchor_v: str = "alphabetic"  # alphabetic | middle | hanging
    baseline_offset: float = 0.0  # additional VDC offset along the up vector
    expansion: float = 1.0
    box_width: Optional[float] = None
    restricted: bool = False


@dataclass
class ImageOp:
    """Raster placed by three VDC corners: origin P, X corner Q, Y corner R."""

    image: Any  # PIL.Image.Image, RGBA
    origin: Point
    x_corner: Point
    y_corner: Point
    opacity: float = 1.0
    label: str = "raster"
    bitonal: bool = True


@dataclass
class Picture:
    index: int
    name: str = ""
    extent: Optional[tuple[float, float, float, float]] = None
    ops: list[Any] = field(default_factory=list)
    background: Optional[RGB] = None
    diagnostics: Diagnostics = field(default_factory=Diagnostics)
    has_vector: bool = False
    has_raster: bool = False

    def add(self, op: Any) -> None:
        self.ops.append(op)
        if isinstance(op, ImageOp):
            self.has_raster = True
        else:
            self.has_vector = True

    def bounds(self) -> Optional[tuple[float, float, float, float]]:
        """Bounding box of vector geometry (ignores stroke width)."""
        xs: list[float] = []
        ys: list[float] = []
        for op in self.ops:
            if isinstance(op, PolylineOp):
                for path in op.subpaths:
                    for x, y in path:
                        xs.append(x)
                        ys.append(y)
            elif isinstance(op, MarkerOp):
                for x, y in op.points:
                    xs.append(x)
                    ys.append(y)
            elif isinstance(op, TextOp):
                xs.append(op.x)
                ys.append(op.y)
            elif isinstance(op, ImageOp):
                for x, y in (op.origin, op.x_corner, op.y_corner):
                    xs.append(x)
                    ys.append(y)
        if not xs:
            return None
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class Document:
    encoding: str = "binary"
    version: int = 0
    description: str = ""
    profile: str = ""
    fonts: list[str] = field(default_factory=list)
    pictures: list[Picture] = field(default_factory=list)
    diagnostics: Diagnostics = field(default_factory=Diagnostics)
    source: str = ""

    def bounds(self) -> Optional[tuple[float, float, float, float]]:
        for pic in self.pictures:
            b = pic.bounds()
            if b is not None:
                return b
        return None
