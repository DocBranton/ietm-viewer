# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Command-line entry point: ``python3 -m cgmkit FILE [options]``."""

from __future__ import annotations

import argparse
import json
import sys

from . import svg
from .convert import INTERNAL, convert_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cgmkit",
        description="Convert a CGM metafile to SVG and/or PNG.",
    )
    parser.add_argument("input", help="path to the .CGM file")
    parser.add_argument("--svg", metavar="PATH", help="write SVG here")
    parser.add_argument("--png", metavar="PATH", help="write PNG here")
    parser.add_argument("--picture", type=int, default=0, help="picture index (default 0)")
    parser.add_argument("--width", type=float, help="output width in pixels")
    parser.add_argument("--height", type=float, help="output height in pixels")
    parser.add_argument(
        "--background",
        default="auto",
        help="'auto' (CGM background), 'none', or '#RRGGBB'",
    )
    parser.add_argument("--supersample", type=float, default=2.0, help="PNG supersampling factor")
    parser.add_argument("--dump", action="store_true", help="print metadata and diagnostics as JSON")
    parser.add_argument(
        "--json-diagnostics",
        action="store_true",
        help="print diagnostics as JSON on stderr (implies nothing else)",
    )
    parser.add_argument(
        "--fail-on-warning",
        action="store_true",
        help="exit 3 when the outcome is not complete_for_declared_capabilities",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = convert_file(args.input)
    if result.status == INTERNAL:
        print(f"error: {result.error}", file=sys.stderr)

    if args.dump:
        print(json.dumps(result.as_dict(), indent=2))
    if args.json_diagnostics:
        print(json.dumps(result.as_dict()["diagnostics"], indent=2), file=sys.stderr)

    if not result.document.pictures:
        if not args.dump:
            print(f"no pictures produced ({result.status})", file=sys.stderr)
            for item in result.diagnostics.items:
                print(f"  {item.severity}: {item.code}: {item.message}", file=sys.stderr)
        return 2

    if args.picture < 0 or args.picture >= len(result.document.pictures):
        print(
            f"picture index {args.picture} out of range "
            f"(0..{len(result.document.pictures) - 1})",
            file=sys.stderr,
        )
        return 2

    wrote = False
    if args.svg:
        text = svg.render(
            result.document,
            args.picture,
            width=args.width,
            height=args.height,
            background=args.background,
        )
        with open(args.svg, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        wrote = True
    if args.png:
        # Deferred import: PNG rendering needs Pillow; SVG conversion does not.
        # Importing lazily keeps SVG-only use Pillow-free.
        from . import png

        image = png.render(
            result.document,
            args.picture,
            width=args.width,
            height=args.height,
            background=args.background,
            supersample=args.supersample,
        )
        image.save(args.png, format="PNG")
        wrote = True

    if args.fail_on_warning and result.status != "complete_for_declared_capabilities":
        return 3
    return 0 if wrote or args.dump else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
