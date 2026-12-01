# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Conversion orchestration: detect encoding, interpret, classify outcome."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from . import binary, cleartext
from .binary import FramingError
from .interpreter import Interpreter
from .model import Diagnostics, Document

COMPLETE = "complete_for_declared_capabilities"
INCOMPLETE = "incomplete_preview"
UNSUPPORTED = "unsupported_feature"
MALFORMED = "malformed_input"
RESOURCE_LIMIT = "resource_limit"
INTERNAL = "internal_error"

_UNSUPPORTED_CODES = {
    "unknown_element",
    "unknown_command",
    "escape_unsupported",
    "gdp_unsupported",
    "cell_array_run_length",
    "polygonset_clear",
    "primitive_unsupported",
}
_FATAL_FRAMING_CODES = {
    "truncated_element",
    "truncated_partition",
    "truncated_partition_header",
    "unrecognised_format",
    "empty_cleartext",
}


@dataclass
class ConversionResult:
    document: Document
    diagnostics: Diagnostics
    status: str
    encoding: str
    source: str = ""
    error: str = ""

    @property
    def picture_count(self) -> int:
        return len(self.document.pictures)

    @property
    def ok(self) -> bool:
        return self.status != INTERNAL and bool(self.document.pictures)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "encoding": self.encoding,
            "source": self.source,
            "error": self.error,
            "description": self.document.description,
            "profile": self.document.profile,
            "version": self.document.version,
            "fonts": list(self.document.fonts),
            "pictures": [
                {
                    "index": pic.index,
                    "name": pic.name,
                    "extent": list(pic.extent) if pic.extent else None,
                    "bounds": list(pic.bounds()) if pic.bounds() else None,
                    "ops": len(pic.ops),
                    "has_vector": pic.has_vector,
                    "has_raster": pic.has_raster,
                }
                for pic in self.document.pictures
            ],
            "diagnostics": [d.as_dict() for d in self.diagnostics.items],
            "counts": {
                "info": self.diagnostics.count("info"),
                "warning": self.diagnostics.count("warning"),
                "error": self.diagnostics.count("error"),
            },
        }


def classify(diag: Diagnostics, has_pictures: bool) -> str:
    codes = {d.code for d in diag.items}
    if diag.count("error"):
        if any(code in _FATAL_FRAMING_CODES for code in codes) or not has_pictures:
            return MALFORMED
        return INCOMPLETE
    if codes & _UNSUPPORTED_CODES:
        return UNSUPPORTED
    if diag.count("warning"):
        return INCOMPLETE
    if has_pictures:
        return COMPLETE
    return MALFORMED


def convert_bytes(data: bytes, source: str = "") -> ConversionResult:
    diag = Diagnostics()
    interp = Interpreter(diag)
    encoding = "binary"
    error = ""
    try:
        if binary.looks_like_cleartext(data):
            encoding = "cleartext"
            commands = cleartext.parse(data, diag)
            for command in commands:
                interp.apply_clear(command)
        else:
            if not binary.looks_like_binary(data):
                diag.warn(
                    "encoding_guess",
                    "input does not look like a standard CGM header; attempting binary framing",
                )
            encoding = "binary"
            elements = binary.iter_elements(data, diag)
            for element in elements:
                interp.apply_binary(element)
        interp.end_metafile()
        status = classify(diag, bool(interp.doc.pictures))
    except FramingError as exc:
        encoding = encoding
        error = str(exc)
        diag.error("resource_limit", f"conversion stopped: {exc}", action="aborted")
        interp.end_metafile()
        status = RESOURCE_LIMIT
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
        diag.error("internal_error", error, action="aborted")
        status = INTERNAL
    doc = interp.doc
    doc.encoding = encoding
    doc.source = source
    doc.diagnostics = diag
    return ConversionResult(doc, diag, status, encoding, source, error)


def convert_file(path: str) -> ConversionResult:
    with open(path, "rb") as handle:
        return convert_bytes(handle.read(), source=path)
