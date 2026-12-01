# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Colour table and colour-specifier resolution."""

from __future__ import annotations

RGB = tuple[int, int, int]

# ISO/WebCGM default colour table.  Producers normally replace this, but a
# deterministic base avoids "whatever the library happened to use" defaults.
_DEFAULT_TABLE = {
    0: (0, 0, 0),
    1: (255, 255, 255),
    2: (255, 0, 0),
    3: (0, 255, 0),
    4: (0, 0, 255),
    5: (255, 255, 0),
    6: (0, 255, 255),
    7: (255, 0, 255),
}


class Palette:
    def __init__(self) -> None:
        self.table: dict[int, RGB] = dict(_DEFAULT_TABLE)
        self.value_extent_max: tuple[int, int, int] = (255, 255, 255)
        self.warnings: list[str] = []

    def reset_table(self) -> None:
        self.table = dict(_DEFAULT_TABLE)

    def set_value_extent(self, maximum: tuple[int, int, int]) -> None:
        self.value_extent_max = tuple(max(1, int(v)) for v in maximum)  # type: ignore[assignment]

    def set_entries(self, start: int, colours: list[RGB]) -> None:
        for offset, rgb in enumerate(colours):
            self.table[start + offset] = rgb

    def lookup(self, index: int) -> RGB:
        rgb = self.table.get(index)
        if rgb is not None:
            return rgb
        self.warnings.append(f"colour index {index} not in table")
        return (0, 0, 0)

    def scale_direct(self, values: tuple[int, int, int]) -> RGB:
        out = []
        for value, extent in zip(values, self.value_extent_max):
            if extent <= 0:
                out.append(0)
                continue
            out.append(max(0, min(255, round(value * 255.0 / extent))))
        return (out[0], out[1], out[2])

    def resolve_index(self, index: int) -> RGB:
        return self.lookup(index)

    def resolve_direct(self, values: tuple[int, int, int]) -> RGB:
        return self.scale_direct(values)
