# AFRL / 711 HPW / RHW
# November 2026
# Distribution C: U.S. Government Agencies and their Contractors

"""Clear-text CGM lexical parser (ISO/IEC 8632-4).

Clear text is not simply semicolon-separated: strings may span lines, may be
single- or double-quoted, and a doubled quote is an embedded quote.  The
parser produces commands with typed tokens; semantic dispatch lives with the
interpreter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator

from .model import Diagnostics


@dataclass
class Token:
    text: str
    quoted: bool = False

    def number(self) -> float:
        return float(self.text)

    def integer(self) -> int:
        return int(float(self.text))


@dataclass
class ClearCommand:
    name: str
    args: list[Token] = field(default_factory=list)
    line: int = 0

    def words(self) -> list[str]:
        return [t.text.upper() for t in self.args if not t.quoted]

    def strings(self) -> list[str]:
        return [t.text for t in self.args if t.quoted]

    def numbers(self) -> list[float]:
        out = []
        for t in self.args:
            if t.quoted:
                continue
            try:
                out.append(float(t.text))
            except ValueError:
                continue
        return out


def _statements(text: str) -> Iterator[tuple[str, int]]:
    buf: list[str] = []
    line = 1
    start_line = 1
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                # Doubled quote inside a string is an escaped quote.
                if i + 1 < n and text[i + 1] == quote:
                    buf.append(text[i + 1])
                    i += 2
                    continue
                quote = None
            if ch == "\n":
                line += 1
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            yield ("".join(buf), start_line)
            buf = []
            i += 1
            start_line = line
            continue
        if ch == "\n":
            line += 1
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        yield (tail, start_line)


def _tokens(statement: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(statement)
    while i < n:
        ch = statement[i]
        if ch.isspace() or ch == ",":
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            out: list[str] = []
            while i < n:
                ch = statement[i]
                if ch == quote:
                    if i + 1 < n and statement[i + 1] == quote:
                        out.append(quote)
                        i += 2
                        continue
                    i += 1
                    break
                out.append(ch)
                i += 1
            tokens.append(Token("".join(out), True))
            continue
        start = i
        while i < n and not statement[i].isspace() and statement[i] != "," and statement[i] not in ("'", '"'):
            i += 1
        tokens.append(Token(statement[start:i], False))
    return tokens


def parse(data: bytes, diag: Diagnostics) -> list[ClearCommand]:
    try:
        text = data.decode("latin-1")
    except UnicodeDecodeError:  # latin-1 always decodes, kept for clarity
        text = data.decode("latin-1", "replace")
    commands: list[ClearCommand] = []
    for statement, line in _statements(text):
        tokens = _tokens(statement)
        if not tokens:
            continue
        name = tokens[0].text.upper()
        if name.startswith("--"):
            continue
        commands.append(ClearCommand(name, tokens[1:], line))
    if not commands:
        diag.error("empty_cleartext", "no clear-text commands found")
    return commands
