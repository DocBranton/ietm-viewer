# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Curve solving and flattening into polylines (VDC space, y-up).

All functions operate in the source VDC coordinate system.  Curves are
flattened to polylines so the SVG and PNG backends consume identical
geometry.  Arc traversal follows the CGM convention of increasing angle being
counter-clockwise in VDC space.
"""

from __future__ import annotations

import math

Point = tuple[float, float]
TAU = 2.0 * math.pi


def _sub(a: Point, b: Point) -> Point:
    return (a[0] - b[0], a[1] - b[1])


def _cross(a: Point, b: Point) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _norm(p: Point) -> float:
    return math.hypot(p[0], p[1])


def _segments(sweep: float, radius: float, tolerance: float) -> int:
    sweep = abs(sweep)
    radius = abs(radius)
    if radius <= tolerance or sweep <= 1e-12:
        return max(8, int(math.ceil(sweep / (math.pi / 36.0))))
    ratio = max(-1.0, min(1.0, 1.0 - tolerance / radius))
    step = 2.0 * math.acos(ratio)
    if step <= 1e-6:
        step = math.pi / 36.0
    return max(8, min(4096, int(math.ceil(sweep / step))))


def _arc_points(
    centre: Point,
    radius: float,
    start_angle: float,
    sweep: float,
    tolerance: float,
) -> list[Point]:
    n = _segments(sweep, radius, tolerance)
    pts = []
    for i in range(n + 1):
        a = start_angle + sweep * (i / n)
        pts.append((centre[0] + radius * math.cos(a), centre[1] + radius * math.sin(a)))
    return pts


def arc_three_point(p1: Point, p2: Point, p3: Point, tolerance: float) -> list[Point]:
    """Arc from p1 through p2 to p3.  Collinear input falls back to a chord."""
    ax, ay = p1
    bx, by = p2
    cx, cy = p3
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-9:
        return [p1, p2, p3]
    a2 = ax * ax + ay * ay
    b2 = bx * bx + by * by
    c2 = cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    centre = (ux, uy)
    radius = math.hypot(ax - ux, ay - uy)
    if radius <= 1e-12:
        return [p1, p3]
    a1 = math.atan2(ay - uy, ax - ux)
    a2a = math.atan2(by - uy, bx - ux)
    a3 = math.atan2(cy - uy, cx - ux)
    ccw_to_end = (a3 - a1) % TAU
    ccw_to_mid = (a2a - a1) % TAU
    if ccw_to_mid <= ccw_to_end + 1e-9:
        sweep = ccw_to_end
    else:
        sweep = -((a1 - a3) % TAU)
    pts = _arc_points(centre, radius, a1, sweep, tolerance)
    # Anchor the exact endpoints to avoid floating drift at the joins.
    if pts:
        pts[0] = p1
        pts[-1] = p3
    return pts


def arc_centre(
    centre: Point,
    start_vector: Point,
    end_vector: Point,
    radius: float,
    close: str | None,
    tolerance: float,
) -> tuple[list[Point], bool]:
    """Circular arc from a centre plus start/end direction vectors.

    ``close`` is ``None``, ``"chord"" or """pie""".
    """
    ls = _norm(start_vector)
    le = _norm(end_vector)
    if radius <= 0 or ls <= 1e-12 or le <= 1e-12:
        return [], False
    a1 = math.atan2(start_vector[1], start_vector[0])
    a2 = math.atan2(end_vector[1], end_vector[0])
    sweep = (a2 - a1) % TAU
    if sweep <= 1e-9:
        sweep = TAU
    pts = _arc_points(centre, abs(radius), a1, sweep, tolerance)
    closed = False
    if close == "pie":
        pts.append(centre)
        closed = True
    elif close == "chord":
        closed = True
    return pts, closed


def ellipse_points(centre: Point, v1: Point, v2: Point, tolerance: float) -> list[Point]:
    """Full ellipse from centre and two conjugate-diameter offset vectors."""
    perimeter = TAU * max(_norm(v1), _norm(v2))
    n = max(16, min(4096, int(math.ceil(perimeter / max(tolerance, 1e-9)))))
    n = min(n, 720)
    pts = []
    for i in range(n):
        t = TAU * i / n
        c, s = math.cos(t), math.sin(t)
        pts.append((centre[0] + v1[0] * c + v2[0] * s, centre[1] + v1[1] * c + v2[1] * s))
    return pts


def ellipse_arc(
    centre: Point,
    v1: Point,
    v2: Point,
    start_vector: Point,
    end_vector: Point,
    close: str | None,
    tolerance: float,
) -> tuple[list[Point], bool]:
    """Elliptical arc from conjugate diameters plus start/end offset vectors.

    The vectors are positions relative to the centre, expressed in the same
    coordinates as the conjugate diameters.
    """
    det = _cross(v1, v2)
    if abs(det) < 1e-12:
        return [], False

    def angle_of(q: Point) -> float | None:
        s = (q[0] * v2[1] - q[1] * v2[0]) / det
        t = (v1[0] * q[1] - v1[1] * q[0]) / det
        if abs(s) < 1e-12 and abs(t) < 1e-12:
            return None
        return math.atan2(t, s)

    a1 = angle_of(start_vector)
    a2 = angle_of(end_vector)
    if a1 is None or a2 is None:
        return [], False
    if det > 0:
        sweep = (a2 - a1) % TAU
    else:
        sweep = -((a1 - a2) % TAU)
        if sweep > -1e-9:
            sweep = -TAU
    radius = max(_norm(v1), _norm(v2))
    n = _segments(sweep, radius, tolerance)
    pts = []
    for i in range(n + 1):
        t = a1 + sweep * (i / n)
        c, s = math.cos(t), math.sin(t)
        pts.append((centre[0] + v1[0] * c + v2[0] * s, centre[1] + v1[1] * c + v2[1] * s))
    closed = False
    if close == "pie":
        pts.append(centre)
        closed = True
    elif close == "chord":
        closed = True
    return pts, closed


def _bezier_flat(
    p0: Point, p1: Point, p2: Point, p3: Point, tolerance: float, depth: int
) -> list[Point]:
    d1 = abs((p1[0] - p0[0]) * (p0[1] - p3[1]) - (p1[1] - p0[1]) * (p0[0] - p3[0]))
    d2 = abs((p2[0] - p0[0]) * (p0[1] - p3[1]) - (p2[1] - p0[1]) * (p0[0] - p3[0]))
    if depth >= 18 or max(d1, d2) <= tolerance:
        return [p3]
    # de Casteljau split at t = 0.5
    ab = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
    bc = ((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2)
    cd = ((p2[0] + p3[0]) / 2, (p2[1] + p3[1]) / 2)
    abc = ((ab[0] + bc[0]) / 2, (ab[1] + bc[1]) / 2)
    bcd = ((bc[0] + cd[0]) / 2, (bc[1] + cd[1]) / 2)
    mid = ((abc[0] + bcd[0]) / 2, (abc[1] + bcd[1]) / 2)
    left = _bezier_flat(p0, ab, abc, mid, tolerance, depth + 1)
    right = _bezier_flat(mid, bcd, cd, p3, tolerance, depth + 1)
    return left + right


def flatten_bezier(points: list[Point], tolerance: float) -> list[Point]:
    """Flatten a polybezier: one anchor followed by 3k control points."""
    if len(points) < 4:
        return list(points)
    out = [points[0]]
    i = 1
    while i + 2 < len(points):
        out.extend(_bezier_flat(out[-1], points[i], points[i + 1], points[i + 2], tolerance, 0))
        i += 3
    return out
