#!/usr/bin/env python3
"""Upsert the rendered Start of Day section into today's daily note.

Appends the section on the first run of the day. On a re-run it replaces the
existing block, from the `## Start of Day` heading through `<!-- sod:end -->`,
in place. Everything outside that block is left byte-for-byte alone.

Exit codes:
  0  written, and the note now holds exactly one sod:begin marker
  2  bad input (note missing or unreadable, section file malformed); note untouched
  3  note is in a state we won't touch (duplicate or unterminated markers); note untouched
  4  post-write check failed; the note WAS written and needs inspecting
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

HEADING = "## Start of Day"
BEGIN = "<!-- sod:begin"
END = "<!-- sod:end -->"


def fail(code: int, msg: str) -> None:
    print(f"upsert: {msg}", file=sys.stderr)
    sys.exit(code)


def read(path: Path) -> str:
    # newline="" keeps CRLF intact so untouched parts of the note round-trip exactly.
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def count_begin(lines: list[str]) -> int:
    return sum(1 for line in lines if line.startswith(BEGIN))


def splice(note: str, section: str) -> tuple[str, str]:
    lines = note.splitlines(keepends=True)
    found = count_begin(lines)

    if found == 0:
        prefix = note if note.endswith("\n") or not note else note + "\n"
        return prefix + "\n" + section, "appended"

    if found > 1:
        fail(3, f"note has {found} sod:begin markers; fix it by hand")

    begin = next(i for i, line in enumerate(lines) if line.startswith(BEGIN))
    end = next((i for i in range(begin, len(lines)) if lines[i].rstrip("\r\n") == END), None)
    if end is None:
        fail(3, "note has sod:begin but no sod:end after it; fix it by hand")

    start = begin
    i = begin - 1
    while i >= 0 and not lines[i].strip():
        i -= 1
    if i >= 0 and lines[i].rstrip() == HEADING:
        start = i

    return "".join(lines[:start]) + section + "".join(lines[end + 1 :]), "replaced"


def atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".sod-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--note", required=True, type=Path, help="absolute path to today's daily note")
    ap.add_argument("--section", required=True, type=Path, help="file holding render.py stdout")
    args = ap.parse_args()

    if not args.note.is_absolute():
        fail(2, f"--note must be absolute, got {args.note}")
    if not args.note.is_file():
        fail(2, f"note not found: {args.note}")

    # Write through a symlinked note to its target rather than replacing the link.
    note_path = args.note.resolve()
    try:
        section = read(args.section)
        sec_lines = section.splitlines(keepends=True)
        if count_begin(sec_lines) != 1 or sum(1 for l in sec_lines if l.rstrip("\r\n") == END) != 1:
            fail(2, "section file must hold exactly one sod:begin and one sod:end")
        if not section.endswith("\n"):
            section += "\n"

        # Read immediately before writing so a concurrent end-of-day write isn't clobbered.
        updated, mode = splice(read(note_path), section)
    except (OSError, UnicodeDecodeError) as exc:
        fail(2, f"cannot read input: {exc}")

    atomic_write(note_path, updated)

    after = count_begin(read(note_path).splitlines())
    if after != 1:
        fail(4, f"post-write check found {after} sod:begin markers in {args.note}")

    print(f"upsert: {mode} {args.note}")


if __name__ == "__main__":
    main()
