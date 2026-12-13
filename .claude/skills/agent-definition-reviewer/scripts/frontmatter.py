"""Shared SKILL.md frontmatter parsing for the repo's gate scripts.

One reader for every script, so the manifest, the version-bump check and the README check agree on what a
value is. It handles the YAML a skill's top-level scalars actually use: plain, single- and double-quoted
values (`''` in single quotes; in double quotes each escape is decoded on its own: `\\0 \\a \\b \\e \\f \\n \\r \\t \\v
\\/ \\" \\\\ \\<space> \\N \\_ \\L \\P`, `\\xNN`, `\\uNNNN`, `\\UNNNNNNNN`, and backslash-newline; any other escape, a malformed hex escape or a surrogate raises
FrontmatterError naming the file and the key), a trailing ` # comment` or a bare `key: # comment` (empty value), a scalar continued on indented
lines (a line break folds to a space, n blank lines to n newlines, as in YAML), and
block scalars (`|` literal, `>` folded, with a `-`, `+` or indentation indicator). Nested keys (`metadata:`,
`dependencies:`) are not read; a block scalar's value is returned trimmed, so a manifest description never
ends in a newline. Not supported: flow collections (`[a, b]`, `{a: b}`), anchors and tags; they come back as
their literal text.

Why not PyYAML: the gate scripts run in CI on a bare Python with no third-party packages, and a gate must not
gain a dependency to read a name and a version. This reader therefore follows YAML by hand for the subset above;
test_frontmatter_parity.py compares it with `yaml.safe_load` (skipped where PyYAML is not installed) so the two
cannot drift apart unnoticed.
"""
from __future__ import annotations

import re
from pathlib import Path

_KEY = re.compile(r"^([A-Za-z0-9_][\w-]*):(?:[ \t]+(.*))?$")
_BLOCK = re.compile(r"^([|>])[+\-0-9]*[ \t]*(?:#.*)?$")
_DOUBLE = re.compile(r'^"((?:[^"\\]|\\.)*)"[ \t]*(?:#.*)?$')
_SINGLE = re.compile(r"^'((?:[^']|'')*)'[ \t]*(?:#.*)?$")
_COMMENT = re.compile(r"[ \t]+#.*$")
_ESCAPE = re.compile(r"\\(x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|.)", re.S)
_SIMPLE_ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
                   "v": "\v", "/": "/", '"': '"', "\\": "\\", " ": " ", "\t": "\t",
                   "N": "\u0085", "_": "\u00a0", "L": "\u2028", "P": "\u2029"}
_HEX_DIGITS = {"x": 2, "u": 4, "U": 8}


class FrontmatterError(ValueError):
    """A frontmatter value the reader refuses (for example an unknown escape); the message names the file."""


def _unescape(m: re.Match[str]) -> str:
    code = m.group(1)
    if len(code) > 1:  # \xNN, \uNNNN, \UNNNNNNNN
        try:
            char = chr(int(code[1:], 16))
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"invalid escape \\{code} in a double-quoted value") from exc
        if 0xD800 <= ord(char) <= 0xDFFF:  # a lone surrogate cannot be written as UTF-8 (YAML rejects it too)
            raise ValueError(f"invalid escape \\{code} in a double-quoted value: a surrogate is not a character")
        return char
    if code in _SIMPLE_ESCAPES:
        return _SIMPLE_ESCAPES[code]
    if code in _HEX_DIGITS:  # \x, \u or \U not followed by enough hex digits
        raise ValueError(f"malformed \\{code} escape in a double-quoted value: it needs {_HEX_DIGITS[code]} hex digits")
    raise ValueError(f"unknown escape \\{code} in a double-quoted value")


def _frontmatter_lines(text: str) -> list[str] | None:
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    return text[3:end].lstrip("\r\n").splitlines()


def _scalar(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("#"):  # `key: # note` has no value
        return ""
    single = _SINGLE.match(raw)
    if single:
        return single.group(1).replace("''", "'")
    double = _DOUBLE.match(raw)
    if double:
        return _ESCAPE.sub(_unescape, double.group(1))
    if raw[:1] in "\"'":  # an unterminated or oddly quoted value: keep the old behaviour (strip a matching pair)
        return raw[1:-1] if raw[-1:] == raw[:1] and len(raw) > 1 else raw
    return _COMMENT.sub("", raw).strip()


def _block(style: str, body: list[str]) -> str:
    indents = [len(line) - len(line.lstrip()) for line in body if line.strip()]
    pad = min(indents) if indents else 0
    lines = [line[pad:].rstrip() for line in body]
    if style == "|":
        return "\n".join(lines).strip()
    paragraphs: list[list[str]] = [[]]  # folded: a blank line is a paragraph break, other newlines become spaces
    for line in lines:
        if line.strip():
            paragraphs[-1].append(line.strip())
        elif paragraphs[-1]:
            paragraphs.append([])
    return "\n".join(" ".join(p) for p in paragraphs if p)


def parse_frontmatter_text(text: str, source: str | None = None) -> dict[str, str] | None:
    """Top-level scalar fields of the leading frontmatter, or None when there is none.

    Raises FrontmatterError (naming `source`, the file or git path the text came from) for a value it refuses."""
    lines = _frontmatter_lines(text)
    if lines is None:
        return None
    fields: dict[str, str] = {}
    i = 0
    while i < len(lines):
        m = _KEY.match(lines[i])
        i += 1
        if not m:
            continue
        key, value = m.group(1), (m.group(2) or "").strip()
        block = _BLOCK.match(value)
        if block:
            body = []
            while i < len(lines) and (not lines[i].strip() or lines[i][:1] in " \t"):
                body.append(lines[i])
                i += 1
            fields[key] = _block(block.group(1), body)
        elif value:
            # a plain or quoted scalar may continue on indented lines; YAML folds a line break into a space and
            # n blank lines into n newlines. Trailing blank lines belong to nothing and are dropped.
            blanks = 0
            while i < len(lines):
                line = lines[i]
                if not line.strip():
                    blanks += 1
                elif line[0] in " \t" and not line.strip().startswith("#"):
                    if value.startswith('"') and (len(value) - len(value.rstrip("\\"))) % 2:
                        # backslash-newline: the escaped line break joins with nothing; blank lines after it still count
                        value = value[:-1] + "\n" * blanks + line.strip()
                    else:
                        value += ("\n" * blanks or " ") + line.strip()
                    blanks = 0
                else:
                    break
                i += 1
            try:
                fields[key] = _scalar(value)
            except ValueError as exc:
                raise FrontmatterError(f"{source + ': ' if source else ''}frontmatter key {key!r}: {exc}") from exc
    return fields


def parse_frontmatter(filepath: Path, source: str | None = None) -> dict[str, str] | None:
    """`source` is how errors name the file (callers pass a repo-relative path); it defaults to the path given."""
    return parse_frontmatter_text(filepath.read_text(encoding="utf-8"), source or str(filepath))


def frontmatter_field(text: str, field: str, source: str | None = None) -> str | None:
    """Return a scalar field from a SKILL.md's leading frontmatter, if present."""
    fields = parse_frontmatter_text(text, source)
    return fields.get(field) if fields else None


def frontmatter_version(text: str, source: str | None = None) -> str | None:
    return frontmatter_field(text, "version", source)


def is_retired(skill_md: Path, repo_root: Path) -> bool:
    """True when a RETIRED marker file sits in the skill's directory or any directory above it below the repo
    root: the skill is kept for reference (a vendored mirror upstream no longer maintains) and is not listed
    as installable in the manifest or the README."""
    return any((d / "RETIRED").is_file() for d in skill_md.parents if d != repo_root and repo_root in d.parents)
