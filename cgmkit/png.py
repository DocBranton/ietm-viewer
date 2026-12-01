# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Pillow raster backend.

The renderer draws at a supersampled working resolution and downscales with
Lanczos, which keeps hairlines and small text legible without any native
rasteriser.  Geometry is fitted into the requested pixel box; the default is
a 1200 px long edge.
"""

from __future__ import annotations

import math
import os

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .model import Document, Hatch, ImageOp, MarkerOp, Picture, PolylineOp, RGB, Style, TextOp
from .svg import effective_extent

_FONT_DIRS = (
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu",
    "/usr/local/share/fonts",
)
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def _font_file(style: Style) -> str:
    family = (style.font_family or "").lower()
    base = "DejaVuSans.ttf"
    if "mono" in family or "courier" in family:
        base = "DejaVuSansMono.ttf"
    elif "serif" in family or "times" in family:
        base = "DejaVuSerif.ttf"
    if style.font_weight == "bold":
        base = base.replace(".ttf", "-Bold.ttf")
    if style.font_style == "italic":
        base = base.replace(".ttf", "-Oblique.ttf")
    return base


def _get_font(style: Style, px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    px = max(1, int(px))
    key = (_font_file(style), px)
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    name = key[0]
    for directory in _FONT_DIRS:
        path = os.path.join(directory, name)
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, px)
                _FONT_CACHE[key] = font
                return font
            except Exception:  # noqa: BLE001
                break
    try:
        font = ImageFont.truetype(name, px)
        _FONT_CACHE[key] = font
        return font
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
        _FONT_CACHE[key] = font
        return font


def _rgba(colour: RGB | None, alpha: int = 255) -> tuple[int, int, int, int]:
    if colour is None:
        return (0, 0, 0, 0)
    r, g, b = (max(0, min(255, int(c))) for c in colour)
    return (r, g, b, alpha)


class _Raster:
    def __init__(
        self,
        pic: Picture,
        background: RGB | None,
        supersample: float,
    ) -> None:
        self.pic = pic
        self.extent = effective_extent(pic)
        self.supersample = max(1.0, supersample)
        self.background = background

    # -- transform ------------------------------------------------------------
    def fit(self, width: float | None, height: float | None) -> tuple[int, int, float, float, float]:
        xmin, ymin, xmax, ymax = self.extent
        ext_w = max(xmax - xmin, 1e-9)
        ext_h = max(ymax - ymin, 1e-9)
        aspect = ext_h / ext_w
        if width is None and height is None:
            out_w = 1200.0
            out_h = out_w * aspect
        elif width is None:
            out_h = float(height)
            out_w = out_h / aspect
        elif height is None:
            out_w = float(width)
            out_h = out_w * aspect
        else:
            out_w, out_h = float(width), float(height)
        out_w = max(1, int(round(out_w)))
        out_h = max(1, int(round(out_h)))
        if out_w * out_h > 64_000_000:
            factor = math.sqrt(64_000_000 / (out_w * out_h))
            out_w = max(1, int(out_w * factor))
            out_h = max(1, int(out_h * factor))
        scale = min(out_w / ext_w, out_h / ext_h)
        offx = (out_w - ext_w * scale) / 2.0
        offy = (out_h - ext_h * scale) / 2.0
        return out_w, out_h, scale, offx, offy

    def make_transform(self, scale: float, offx: float, offy: float):
        xmin, ymin, xmax, ymax = self.extent

        def tx(x: float) -> float:
            return (x - xmin) * scale + offx

        def ty(y: float) -> float:
            return (ymax - y) * scale + offy

        return tx, ty

    # -- basic painting -------------------------------------------------------
    def _dash_segments(
        self,
        points: list[tuple[float, float]],
        pattern: tuple[float, ...],
    ) -> list[list[tuple[float, float]]]:
        if not pattern:
            return [points]
        out: list[list[tuple[float, float]]] = []
        idx = 0
        remaining = pattern[0]
        drawing = True
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            dx, dy = x1 - x0, y1 - y0
            length = math.hypot(dx, dy)
            if length <= 0:
                continue
            ux, uy = dx / length, dy / length
            pos = 0.0
            current: list[tuple[float, float]] = []
            while pos < length:
                step = min(remaining, length - pos)
                if drawing:
                    if not current:
                        current = [(x0 + ux * pos, y0 + uy * pos)]
                    current.append((x0 + ux * (pos + step), y0 + uy * (pos + step)))
                pos += step
                remaining -= step
                if remaining <= 1e-9:
                    if drawing and len(current) >= 2:
                        out.append(current)
                    current = []
                    idx = (idx + 1) % len(pattern)
                    remaining = pattern[idx]
                    drawing = not drawing
            if drawing and len(current) >= 2:
                out.append(current)
        return out

    def _stroke(
        self,
        draw: ImageDraw.ImageDraw,
        points: list[tuple[float, float]],
        style: Style,
        scale: float,
    ) -> None:
        if style.stroke is None:
            return
        width = max(1, int(round(style.stroke_width * scale)))
        colour = _rgba(style.stroke, int(round(255 * max(0.0, min(1.0, style.opacity)))))
        dash = tuple(v * scale for v in style.dash) if style.dash else ()
        joint = "curve"
        paths = self._dash_segments(points, dash) if dash else [points]
        for path in paths:
            if len(path) < 2:
                continue
            draw.line(path, fill=colour, width=width, joint=joint)
            if style.line_cap == "round" and width > 2:
                r = width / 2.0
                for px, py in (path[0], path[-1]):
                    draw.ellipse((px - r, py - r, px + r, py + r), fill=colour)

    def _hatch_mask(
        self,
        points: list[tuple[float, float]],
        hatch: Hatch,
        scale: float,
        size: tuple[int, int],
    ) -> Image.Image:
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).polygon(points, fill=255)
        if not hatch.colour:
            return Image.new("L", size, 0)
        paint = Image.new("RGBA", size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(paint)
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        cx, cy = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
        diag = math.hypot(max(xs) - min(xs), max(ys) - min(ys)) + 4
        spacing = max(hatch.spacing * scale, 1.0)
        width = max(1, int(round(hatch.width * scale)))
        colour = _rgba(hatch.colour)
        angles = [-hatch.angle_deg]
        if hatch.cross:
            angles.append(-hatch.angle_deg + 90.0)
        for angle in angles:
            rad = math.radians(angle)
            ux, uy = math.cos(rad), math.sin(rad)
            nx, ny = -uy, ux
            steps = int(diag / spacing) + 2
            for i in range(-steps, steps + 1):
                ox, oy = cx + nx * spacing * i, cy + ny * spacing * i
                draw.line(
                    [(ox - ux * diag, oy - uy * diag), (ox + ux * diag, oy + uy * diag)],
                    fill=colour,
                    width=width,
                )
        hatch_layer = Image.new("RGBA", size, (0, 0, 0, 0))
        hatch_layer.paste(paint, (0, 0), mask)
        return hatch_layer.getchannel("A")

    def _clip_mask(self, clip: tuple[float, float, float, float], tx, ty, size) -> Image.Image:
        x0, y0, x1, y1 = clip
        if x0 > x1:
            x0, x1 = x1, x0
        if y0 > y1:
            y0, y1 = y1, y0
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).rectangle(
            (tx(x0), ty(y1), tx(x1), ty(y0)), fill=255
        )
        return mask

    # -- ops ------------------------------------------------------------------
    def draw_polyline(self, base: Image.Image, op: PolylineOp, tx, ty, scale: float) -> None:
        screen = [[(tx(x), ty(y)) for x, y in path] for path in op.subpaths]
        target = base
        layer = None
        clip_mask = None
        if op.style.clip is not None:
            layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
            target = layer
            clip_mask = self._clip_mask(op.style.clip, tx, ty, base.size)
        draw = ImageDraw.Draw(target)
        fill = op.style.fill
        if op.fill and (fill is not None or op.style.hatch is not None):
            for path in screen:
                if len(path) < 3:
                    continue
                if fill is not None:
                    draw.polygon(path, fill=_rgba(fill))
                if op.style.hatch is not None:
                    mask = self._hatch_mask(path, op.style.hatch, scale, base.size)
                    if fill is not None:
                        # fill already painted; hatch rides on top via its own mask
                        hatch_layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
                        hatch_layer.paste(_rgba(op.style.hatch.colour), (0, 0), mask)
                        target.alpha_composite(hatch_layer) if target.mode == "RGBA" else None
                    else:
                        hatch_layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
                        hatch_layer.paste(_rgba(op.style.hatch.colour), (0, 0), mask)
                        if target.mode == "RGBA":
                            target.alpha_composite(hatch_layer)
                        else:
                            target.paste(hatch_layer, (0, 0), hatch_layer)
        for path in screen:
            if len(path) >= 2:
                if op.closed and len(path) >= 3:
                    path = path + [path[0]]
                self._stroke(draw, path, op.style, scale)
        if layer is not None:
            if clip_mask is not None:
                alpha = ImageChops.multiply(layer.getchannel("A"), clip_mask)
                layer.putalpha(alpha)
            base.alpha_composite(layer)

    def draw_markers(self, base: Image.Image, op: MarkerOp, tx, ty, scale: float) -> None:
        xmin, ymin, xmax, ymax = self.extent
        fallback = max(xmax - xmin, ymax - ymin) / 250.0
        radius = max(op.size * 0.5, fallback) * scale
        width = max(1, int(round(max(op.style.stroke_width, radius / scale * 0.15) * scale)))
        colour = _rgba(op.style.stroke or op.style.fill)
        layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        for x, y in op.points:
            cx, cy = tx(x), ty(y)
            kind = op.marker_type
            if kind == 1:
                r = max(1.0, radius * 0.5)
                draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour)
            elif kind == 2:
                draw.line([(cx - radius, cy), (cx + radius, cy)], fill=colour, width=width)
                draw.line([(cx, cy - radius), (cx, cy + radius)], fill=colour, width=width)
            elif kind == 3:
                for k in range(3):
                    a = math.radians(60 * k)
                    dx, dy = math.cos(a) * radius, math.sin(a) * radius
                    draw.line(
                        [(cx - dx, cy - dy), (cx + dx, cy + dy)], fill=colour, width=width
                    )
            elif kind == 4:
                draw.ellipse(
                    (cx - radius, cy - radius), (cx + radius, cy + radius),
                    outline=colour,
                    width=width,
                )
            else:
                draw.line(
                    [(cx - radius, cy - radius), (cx + radius, cy + radius)],
                    fill=colour,
                    width=width,
                )
                draw.line(
                    [(cx - radius, cy + radius), (cx + radius, cy - radius)],
                    fill=colour,
                    width=width,
                )
        base.alpha_composite(layer)

    def draw_text(self, base: Image.Image, op: TextOp, tx, ty, scale: float) -> None:
        colour = op.style.fill or op.style.stroke or (0, 0, 0)
        px = max(1, int(round(op.size * scale)))
        font = _get_font(op.style, px)
        lines = op.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        anchor = {"start": "l", "middle": "m", "end": "r"}.get(op.anchor_h, "l") + "s"
        ax_screen, ay_screen = tx(op.x), ty(op.y)
        try:
            boxes = [font.getbbox(line, anchor=anchor) for line in lines]
        except Exception:  # noqa: BLE001
            boxes = [(0, 0, font.getbbox(line)[2], font.getbbox(line)[3]) for line in lines]
        left = min(b[0] for b in boxes)
        right = max(b[2] for b in boxes)
        top = min(b[1] for b in boxes)
        bottom = max(b[3] for b in boxes) + int(px * 1.2 * (len(lines) - 1))
        text_w = max(1, right - left)
        text_h = max(1, bottom - top)
        pad = int(max(text_w, text_h)) + 8
        width = text_w + pad * 2
        height = text_h + pad * 2
        ax = pad - left
        ay = pad - top
        layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        dy = 0.0
        for line in lines:
            draw.text((ax, ay + dy), line, font=font, fill=_rgba(colour), anchor=anchor)
            dy += px * 1.2
        if op.expansion and abs(op.expansion - 1.0) > 1e-3:
            ex = max(op.expansion, 0.05)
            new_w = max(1, int(round(width * ex)))
            layer = layer.resize((new_w, height), Image.BICUBIC)
            ax = int(round(ax * ex))
        if abs(op.angle) > 1e-6:
            layer = layer.rotate(op.angle, center=(ax, ay), resample=Image.BICUBIC)
        paste_x = int(round(ax_screen)) - int(round(ax))
        paste_y = int(round(ay_screen)) - int(round(ay))
        base.alpha_composite(layer, (paste_x, paste_y))

    def draw_image(self, base: Image.Image, op: ImageOp, tx, ty, scale: float) -> None:
        image = op.image
        if image is None:
            return
        if image.mode != "RGBA":
            image = image.convert("RGBA")
        px, py = tx(op.origin[0]), ty(op.origin[1])
        qx, qy = tx(op.x_corner[0]), ty(op.x_corner[1])
        rx, ry = tx(op.y_corner[0]), ty(op.y_corner[1])
        a, b = qx - px, qy - py
        c, d = rx - px, ry - py
        det = a * d - b * c
        if abs(det) < 1e-9:
            return
        xs, ys = (px, qx, rx), (py, qy, ry)
        x0, x1 = int(math.floor(min(xs))), int(math.ceil(max(xs)))
        y0, y1 = int(math.floor(min(ys))), int(math.ceil(max(ys)))
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(base.width, x1), min(base.height, y1)
        if x1 <= x0 or y1 <= y0:
            return
        out_w, out_h = x1 - x0, y1 - y0
        # destination pixel -> source pixel: invert [a c; b d] then scale metafile
        # coordinates into raster pixel coordinates.
        iw, ih = float(image.width), float(image.height)
        ia, ic = iw * d / det, -iw * c / det
        ib, id_ = -ih * b / det, ih * a / det
        coeffs = (
            ia,
            ic,
            ia * (x0 - px) + ic * (y0 - py),
            ib,
            id_,
            ib * (x0 - px) + id_ * (y0 - py),
        )
        warped = image.transform(
            (out_w, out_h), Image.AFFINE, coeffs, resample=Image.BICUBIC
        )
        if op.opacity < 1.0:
            alpha = warped.getchannel("A").point(lambda v: int(v * max(0.0, min(1.0, op.opacity))))
            warped.putalpha(alpha)
        base.alpha_composite(warped, (x0, y0))

    # -- main -----------------------------------------------------------------
    def render(
        self,
        width: float | None,
        height: float | None,
    ) -> Image.Image:
        out_w, out_h, scale, offx, offy = self.fit(width, height)
        ss = self.supersample
        if out_w * ss * out_h * ss > 36_000_000:
            ss = 1.0
        draw_w, draw_h = int(out_w * ss), int(out_h * ss)
        scale *= ss
        offx *= ss
        offy *= ss
        tx, ty = self.make_transform(scale, offx, offy)
        canvas = Image.new("RGBA", (draw_w, draw_h), (0, 0, 0, 0))
        if self.background is not None:
            canvas.paste(_rgba(self.background), (0, 0, draw_w, draw_h))
        for op in self.pic.ops:
            if isinstance(op, PolylineOp):
                self.draw_polyline(canvas, op, tx, ty, scale)
            elif isinstance(op, MarkerOp):
                self.draw_markers(canvas, op, tx, ty, scale)
            elif isinstance(op, TextOp):
                self.draw_text(canvas, op, tx, ty, scale)
            elif isinstance(op, ImageOp):
                self.draw_image(canvas, op, tx, ty, scale)
        if ss != 1.0:
            canvas = canvas.resize((out_w, out_h), Image.LANCZOS)
        return canvas


def render(
    document: Document,
    picture_index: int = 0,
    width: float | None = None,
    height: float | None = None,
    background: str | None = "auto",
    supersample: float = 2.0,
) -> Image.Image:
    """Render one picture of ``document`` to an RGBA Pillow image."""
    if not document.pictures:
        raise ValueError("document has no pictures")
    pic = document.pictures[picture_index]
    if background is None or background == "auto":
        bg = pic.background
    elif background.lower() in ("none", "transparent", ""):
        bg = None
    else:
        text = background.strip().lstrip("#")
        if len(text) == 6:
            try:
                bg = (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
            except ValueError:
                bg = (255, 255, 255)
        else:
            bg = (255, 255, 255)
    raster = _Raster(pic, bg, supersample)
    return raster.render(width, height)
