# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""cgmkit - a self-contained Computer Graphics Metafile (CGM) to SVG/PNG converter.

The package implements the binary (ISO/IEC 8632-3) and clear-text
(ISO/IEC 8632-4) encodings, interprets the graphical model of
ISO/IEC 8632-1 into a small intermediate representation, and renders that IR
to deterministic SVG or to PNG using Pillow.

Only the Python standard library and an already-installed Pillow are used.
"""

from .model import Document, Picture, Diagnostic
from .convert import convert_bytes, convert_file, ConversionResult

__all__ = [
    "Document",
    "Picture",
    "Diagnostic",
    "ConversionResult",
    "convert_bytes",
    "convert_file",
]

__version__ = "0.1.0"
