# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Deterministic SVG 1.1 renderer.

Coordinates remain in VDC user space (the viewBox is the picture extent) so
consumers can scale freely.  Every point is flipped about the extent mid-line
because CGM VDC space is y-up while SVG is y-down; text angles and hatch
angles flip with it.  The output contains no scripts, no external references
and no fonts beyond a generic family list.
"""

from __future__ import annotations

import base64
import io
import math
from html import escape

from .model import (
    Document,
    Hatch,
    ImageOp,
    MarkerOp,
    Picture,
    PolylineOp,
    RGB,
    Style,
    TextOp,
)


def _n(value: float) -> str:
    """Compact deterministic number: trim trailing zeros, avoid -0."""
    if not math.isfinite(value):
        value = 0.0
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _rgb(colour: RGB | None) -> str:
    if colour is None:
        return "none"
    r, g, b = (max(0, min(255, int(c))) for c in colour)
    return f"#{r:02x}{g:02x}{b:02x}"


def effective_extent(pic: Picture) -> tuple[float, float, float, float]:
    """Picture extent, falling back to geometry bounds, then a unit box."""
    ext = pic.extent
    if ext is not None:
        xmin, ymin, xmax, ymax = ext
        if all(math.isfinite(v) for v in ext) and xmax > xmin and ymax > ymin:
            return ext
    box = pic.bounds()
    if box is not None:
        xmin, ymin, xmax, ymax = box
        if xmax > xmin and ymax > ymin:
            pad = max(xmax - xmin, ymax - ymin) * 0.02
            return (xmin - pad, ymin - pad, xmax + pad, ymax + pad)
    return (0.0, 0.0, 1.0, 1.0)


class _Flipper:
    def __init__(self, extent: tuple[float, float, float, float]) -> None:
        self.xmin, self.ymin, self.xmax, self.ymax = extent
        self.sum = self.ymin + self.ymax

    def fy(self, y: float) -> float:
        return self.sum - y


class _Renderer:
    def __init__(self, pic: Picture, background: str | None) -> None:
        self.pic = pic
        self.extent = effective_extent(pic)
        self.flip = _Flipper(self.extent)
        self.defs: list[str] = []
        self.clips: dict[tuple[float, float, float, float], str] = {}
        self.hatches: dict[tuple[float, float, float, str, bool], str] = {}
        self.body: list[str] = []
        self.background = self._background_value(background)

    # -- helpers --------------------------------------------------------------
    def _background_value(self, background: str | None) -> RGB | None:
        if background is None or background == "auto":
            return self.pic.background
        if background.lower() in ("none", "transparent", ""):
            return None
        text = background.strip().lstrip("#")
        if len(text) == 6:
            try:
                return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
            except ValueError:
                return (255, 255, 255)
        return (255, 255, 255)

    def _clip_ref(self, rect: tuple[float, float, float, float]) -> str:
        key = tuple(round(v, 6) for v in rect)  # type: ignore[assignment]
        existing = self.clips.get(key)
        if existing is not None:
            return existing
        name = f"clip{len(self.clips) + 1}"
        x0, y0, x1, y1 = rect
        if x0 > x1:
            x0, x1 = x1, x0
        if y0 > y1:
            y0, y1 = y1, y0
        top = self.flip.fy(y1)
        self.defs.append(
            f'<clipPath id="{name}" clipPathUnits="userSpaceOnUse">'
            f'<rect x="{_n(x0)}" y="{_n(top)}" width="{_n(x1 - x0)}" height="{_n(y1 - y0)}"/>'
            "</clipPath>"
        )
        self.clips[key] = name
        return name

    def _hatch_ref(self, hatch: Hatch) -> str:
        key = (round(hatch.angle_deg, 3), round(hatch.spacing, 6), round(hatch.width, 6), str(hatch.colour), hatch.cross)
        existing = self.hatches.get(key)
        if existing is not None:
            return existing
        name = f"hatch{len(self.hatches) + 1}"
        spacing = max(hatch.spacing, 1e-6)
        stroke = _rgb(hatch.colour)
        width = max(hatch.width, 1e-6)
        lines = [f'<path d="M 0 0 L {_n(spacing * 2)} 0" stroke="{stroke}" stroke-width="{_n(width)}"/>']
        if hatch.cross:
            lines.append(
                f'<path d="M 0 0 L 0 {_n(spacing * 2)}" stroke="{stroke}" stroke-width="{_n(width)}"/>'
            )
        self.defs.append(
            f'<pattern id="{name}" patternUnits="userSpaceOnUse" width="{_n(spacing * 2)}" '
            f'height="{_n(spacing * 2)}" patternTransform="rotate({_n(-hatch.angle_deg)})">'
            + "".join(lines)
            + "</pattern>"
        )
        self.hatches[key] = name
        return name

    def _common_attrs(self, style: Style, filled: bool) -> str:
        parts: list[str] = []
        if filled and style.fill is not None:
            parts.append(f'fill="{_rgb(style.fill)}"')
        elif filled and style.hatch is not None:
            parts.append(f'fill="url(#{self._hatch_ref(style.hatch)})"')
        else:
            parts.append('fill="none"')
        if style.stroke is not None and style.stroke_width > 0:
            parts.append(f'stroke="{_rgb(style.stroke)}"')
            parts.append(f'stroke-width="{_n(style.stroke_width)}"')
            parts.append(f'stroke-linecap="{style.line_cap}"')
            parts.append(f'stroke-linejoin="{style.line_join}"')
            if style.dash:
                parts.append('stroke-dasharray="' + " ".join(_n(v) for v in style.dash) + '"')
        else:
            parts.append('stroke="none"')
        if style.opacity < 1.0:
            parts.append(f'opacity="{_n(style.opacity)}"')
        if style.clip is not None:
            parts.append(f'clip-path="url(#{self._clip_ref(style.clip)})"')
        return " ".join(parts)

    # -- op emission ----------------------------------------------------------
    def _emit(self, element: str) -> None:
        self.body.append(element)

    def emit_background(self) -> None:
        if self.background is None:
            return
        xmin, ymin, xmax, ymax = self.extent
        self._emit(
            f'<rect x="{_n(xmin)}" y="{_n(ymin)}" width="{_n(xmax - xmin)}" '
            f'height="{_n(ymax - ymin)}" fill="{_rgb(self.background)}"/>'
        )

    def emit_polyline(self, op: PolylineOp) -> None:
        parts: list[str] = []
        for path in op.subpaths:
            if len(path) < 2:
                continue
            first = path[0]
            parts.append(f"M {_n(first[0])} {_n(self.flip.fy(first[1]))}")
            for x, y in path[1:]:
                parts.append(f"L {_n(x)} {_n(self.flip.fy(y))}")
            if op.closed:
                parts.append("Z")
        if not parts:
            return
        attrs = self._common_attrs(op.style, op.fill)
        self._emit(f'<path d="{" ".join(parts)}" {attrs}/>')

    def emit_markers(self, op: MarkerOp) -> None:
        xmin, ymin, xmax, ymax = self.extent
        fallback = max(xmax - xmin, ymax - ymin) / 250.0
        radius = max(op.size * 0.5, fallback)
        stroke = op.style.stroke or op.style.fill or (0, 0, 0)
        colour = _rgb(stroke)
        width = max(op.style.stroke_width, radius * 0.25)
        for x, y in op.points:
            cy = self.flip.fy(y)
            kind = op.marker_type
            if kind == 1:
                self._emit(f'<circle cx="{_n(x)}" cy="{_n(cy)}" r="{_n(radius * 0.5)}" fill="{colour}" stroke="none"/>')
            elif kind == 2:
                d = (
                    f"M {_n(x - radius)} {_n(cy)} L {_n(x + radius)} {_n(cy)} "
                    f"M {_n(x)} {_n(cy - radius)} L {_n(x)} {_n(cy + radius)}"
                )
                self._emit(f'<path d="{d}" fill="none" stroke="{colour}" stroke-width="{_n(width)}"/>')
            elif kind == 3:
                segs = []
                for k in range(3):
                    a = math.radians(60 * k)
                    dx, dy = math.cos(a) * radius, math.sin(a) * radius
                    segs.append(f"M {_n(x - dx)} {_n(cy - dy)} L {_n(x + dx)} {_n(cy + dy)}")
                self._emit(f'<path d="{" ".join(segs)}" fill="none" stroke="{colour}" stroke-width="{_n(width)}"/>')
            elif kind == 4:
                self._emit(
                    f'<circle cx="{_n(x)}" cy="{_n(cy)}" r="{_n(radius)}" fill="none" '
                    f'stroke="{colour}" stroke-width="{_n(width)}"/>'
                )
            else:
                d = (
                    f"M {_n(x - radius)} {_n(cy - radius)} L {_n(x + radius)} {_n(cy + radius)} "
                    f"M {_n(x - radius)} {_n(cy + radius)} L {_n(x + radius)} {_n(cy - radius)}"
                )
                self._emit(f'<path d="{d}" fill="none" stroke="{colour}" stroke-width="{_n(width)}"/>')

    def emit_text(self, op: TextOp) -> None:
        colour = _rgb(op.style.fill or op.style.stroke or (0, 0, 0))
        anchor = {"start": "start", "middle": "middle", "end": "end"}.get(op.anchor_h, "start")
        baseline = self.flip.fy(op.y)
        transforms: list[str] = []
        if op.angle:
            transforms.append(f'rotate({_n(-op.angle)} {_n(op.x)} {_n(baseline)})')
        if op.expansion and abs(op.expansion - 1.0) > 1e-3:
            ex = max(op.expansion, 0.05)
            transforms.append(
                f'translate({_n(op.x)} {_n(baseline)}) scale({_n(ex)} 1) '
                f'translate({_n(-op.x)} {_n(-baseline)})'
            )
        attrs = [
            f'x="{_n(op.x)}"',
            f'y="{_n(baseline)}"',
            f'font-size="{_n(op.size)}"',
            f'fill="{colour}"',
            f'text-anchor="{anchor}"',
            'font-family="' + escape(op.style.font_family, quote=True) + '"',
        ]
        if op.style.font_weight != "normal":
            attrs.append(f'font-weight="{op.style.font_weight}"')
        if op.style.font_style != "normal":
            attrs.append(f'font-style="{op.style.font_style}"')
        if op.restricted and op.box_width and op.box_width > 0:
            attrs.append(f'textLength="{_n(op.box_width)}"')
            attrs.append('lengthAdjust="spacingAndGlyphs"')
        if transforms:
            attrs.append('transform="' + " ".join(transforms) + '"')
        if op.style.clip is not None:
            attrs.append(f'clip-path="url(#{self._clip_ref(op.style.clip)})"')
        lines = op.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if len(lines) == 1:
            self._emit(f'<text {" ".join(attrs)}>{escape(op.text)}</text>')
            return
        spans = []
        for i, line in enumerate(lines):
            dy = "0" if i == 0 else _n(op.size * 1.2)
            spans.append(f'<tspan x="{_n(op.x)}" dy="{dy}">{escape(line)}</tspan>')
        self._emit(f'<text {" ".join(attrs)}>{"".join(spans)}</text>')

    def emit_image(self, op: ImageOp) -> None:
        image = op.image
        if image is None:
            return
        if image.mode != "RGBA":
            image = image.convert("RGBA")
        buf = io.BytesIO()
        image.save(buf, format="PNG", optimize=False)
        payload = base64.b64encode(buf.getvalue()).decode("ascii")
        px, py = op.origin
        qx, qy = op.x_corner
        rx, ry = op.y_corner
        py, qy, ry = self.flip.fy(py), self.flip.fy(qy), self.flip.fy(ry)
        a, b = qx - px, qy - py
        c, d = rx - px, ry - py
        attrs = [
            'x="0"',
            'y="0"',
            'width="1"',
            'height="1"',
            'preserveAspectRatio="none"',
            f'transform="matrix({_n(a)} {_n(b)} {_n(c)} {_n(d)} {_n(px)} {_n(py)})"',
        ]
        if op.opacity < 1.0:
            attrs.append(f'opacity="{_n(op.opacity)}"')
        self._emit(
            f'<image {" ".join(attrs)} xlink:href="data:image/png;base64,{payload}"/>'
        )

    # -- document -------------------------------------------------------------
    def render(self) -> str:
        self.emit_background()
        for op in self.pic.ops:
            if isinstance(op, PolylineOp):
                self.emit_polyline(op)
            elif isinstance(op, MarkerOp):
                self.emit_markers(op)
            elif isinstance(op, TextOp):
                self.emit_text(op)
            elif isinstance(op, ImageOp):
                self.emit_image(op)
        xmin, ymin, xmax, ymax = self.extent
        view_box = f"{_n(xmin)} {_n(ymin)} {_n(xmax - xmin)} {_n(ymax - ymin)}"
        defs = ""
        if self.defs:
            defs = "<defs>" + "".join(self.defs) + "</defs>"
        name = escape(self.pic.name or f"picture {self.pic.index}")
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'version="1.1" viewBox="{view_box}" width="{_n(xmax - xmin)}" height="{_n(ymax - ymin)}">\n'
            f"<title>{name}</title>\n{defs}\n"
            + "\n".join(self.body)
            + "\n</svg>\n"
        )


def render(
    document: Document,
    picture_index: int = 0,
    width: float | None = None,
    height: float | None = None,
    background: str | None = "auto",
) -> str:
    """Render one picture of ``document`` to an SVG string.

    ``picture_index`` indexes ``document.pictures``.  ``width``/``height`` set
    the outer pixel dimensions; the viewBox stays in VDC units.
    """
    if not document.pictures:
        raise ValueError("document has no pictures")
    pic = document.pictures[picture_index]
    renderer = _Renderer(pic, background)
    svg = renderer.render()
    if width is not None or height is not None:
        xmin, ymin, xmax, ymax = renderer.extent
        aspect = (ymax - ymin) / (xmax - xmin) if xmax > xmin else 1.0
        if width is not None and height is None:
            height = width * aspect
        elif height is not None and width is None:
            width = height / aspect if aspect else height
        svg = _set_size(svg, width, height)
    return svg


def _set_size(svg: str, width: float | None, height: float | None) -> str:
    import re

    def repl(match: re.Match[str]) -> str:
        return f'viewBox="{match.group(1)}" width="{_n(width or 0)}" height="{_n(height or 0)}"'

    return re.sub(r'viewBox="([^"]*)" width="[^"]*" height="[^"]*"', repl, svg, count=1)
