#!/usr/bin/env python3
"""Pull one named section out of meeting summaries under <vault>/meetings/.

Read-only. Prints one block per meeting in the date window, then a short
summary. Meeting folders with no summary file are listed on stderr.
"""
import argparse
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_VAULT = Path.home() / "Documents" / "Work"
DIR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
BOLD_LINE_RE = re.compile(r"^\*\*([^*]+)\*\*:?\s*$")
BULLET_RE = re.compile(r"^(\s*)[-*]\s+")
CHECKBOX_RE = re.compile(r"^\s*[-*]\s+(\[[ xX]\]\s+)?")
CHECKED_RE = re.compile(r"^\s*[-*]\s+\[[xX]\]")
BOLD_ASSIGNEE_RE = re.compile(r"^\*\*([^*]+?):?\*\*:?\s")
BARE_ASSIGNEE_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 /,+&.-]*):\s")

# Owners that count as "mine" for --mine. An item's owner is split on / , + &
# and the word "and", and each part is matched exactly after lowercasing.
ASSIGNEE_ALLOW = {
    "ian", "ian bartholomew", "ian-bartholomew", "ian b", "ian b.",
    "ian bart", "me",
    "all", "all recipients", "all hands", "all employees", "everyone",
    "team", "fes", "fes team", "fes platform", "fes platform team",
    "platform", "platform team", "sre", "sre team",
}


def normalize_heading(text: str) -> str:
    t = text.replace("**", "").strip()
    t = re.sub(r"^\d+\.?\s+", "", t)
    t = re.sub(r":?\s*$", "", t)
    return t.strip().lower()


def heading_of(line: str):
    """Return (depth, name) for a heading line, else None.

    A line that is nothing but bold text is treated as the deepest heading
    (depth 7): some summaries use `**3. Action Items**` instead of `###`.
    """
    m = HEADING_RE.match(line)
    if m:
        return len(m.group(1)), normalize_heading(m.group(2))
    m = BOLD_LINE_RE.match(line)
    if m:
        return 7, normalize_heading(m.group(1))
    return None


def heading_matches(name: str, want: str, exact: bool) -> bool:
    if exact:
        return name == want
    return name.startswith(want) and not name[len(want):len(want) + 1].isalnum()


def extract_section(text: str, want: str):
    """Lines under the wanted heading, or None if the heading is absent.

    An exact heading match wins. Failing that, a heading that starts with the
    wanted words counts, so "Decisions" finds "Decisions Made". The section
    ends at the next heading of the same or shallower depth.
    """
    want = normalize_heading(want)
    all_lines = text.splitlines()
    for exact in (True, False):
        lines, depth = None, 0
        for line in all_lines:
            h = heading_of(line)
            if lines is not None:
                if h and h[0] <= depth:
                    break
                lines.append(line)
            elif h and heading_matches(h[1], want, exact):
                lines, depth = [], h[0]
        if lines is not None:
            break
    if lines is None:
        return None
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def owner_of(bullet: str) -> str:
    """Owner named at the start of a bullet, or "" if none.

    Only `**Name:**`, `**Name**:` or a short `Name:` prefix count. A bold
    phrase without a colon is emphasis, not an owner, so the item is kept.
    """
    body = CHECKBOX_RE.sub("", bullet, count=1)
    m = BOLD_ASSIGNEE_RE.match(body)
    if m and (":" in body[: m.end()]):
        return m.group(1).strip()
    m = BARE_ASSIGNEE_RE.match(body)
    if m and len(m.group(1).split()) <= 4:
        return m.group(1).strip()
    return ""


def is_mine(owner: str) -> bool:
    if not owner:
        return True
    parts = re.split(r"[/,+&]|\band\b", owner.lower())
    return any(p.strip() in ASSIGNEE_ALLOW for p in parts)


def filter_mine(lines):
    """Keep open items owned by me, the team, or no one.

    Returns (kept_lines, dropped_count). Nested lines travel with their
    top-level bullet; text outside any bullet is dropped.
    """
    indents = [len(m.group(1)) for m in map(BULLET_RE.match, lines) if m]
    if not indents:
        return [], 0
    top = min(indents)
    items, current = [], None
    for line in lines:
        m = BULLET_RE.match(line)
        if m and len(m.group(1)) == top:
            current = [line]
            items.append(current)
        elif current is not None:
            current.append(line)
    kept, dropped = [], 0
    for item in items:
        if CHECKED_RE.match(item[0]) or not is_mine(owner_of(item[0])):
            dropped += 1
            continue
        kept.extend(l for l in item if l.strip())
    return kept, dropped


def summary_file(meeting_dir: Path):
    default = meeting_dir / "summary-default.md"
    if default.is_file():
        return default
    others = sorted(meeting_dir.glob("summary-*.md"))
    return others[0] if others else None


def resolve_window(args, today: date):
    if args.on:
        return args.on, args.on
    if args.since:
        return args.since, today
    days = args.last if args.last is not None else 7
    return today - timedelta(days=max(days, 1) - 1), today


def parse_datetime(s: str) -> datetime:
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an ISO date-time: {s}")


def parse_date(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {s}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("section", help='heading to pull, e.g. "Action Items"')
    window = p.add_mutually_exclusive_group()
    window.add_argument("--since", type=parse_date, help="from this date through today")
    window.add_argument("--on", type=parse_date, help="only this date")
    window.add_argument("--last", type=int, help="last N days including today (default 7)")
    p.add_argument("--topic", help="substring match on the meeting folder name")
    p.add_argument("--newer-than", type=parse_datetime, metavar="YYYY-MM-DDTHH:MM:SS",
                   help="only meetings whose summary file changed after this local time")
    p.add_argument("--mine", action="store_true",
                   help="open items owned by me, the team, or no one")
    p.add_argument("--vault", type=Path, default=DEFAULT_VAULT)
    p.add_argument("--today", type=parse_date, help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    meetings = args.vault / "meetings"
    if not meetings.is_dir():
        print(f"meetings folder not found: {meetings}", file=sys.stderr)
        return 1

    start, end = resolve_window(args, args.today or date.today())
    selected = []
    for d in sorted(meetings.iterdir()):
        m = DIR_RE.match(d.name)
        if not (d.is_dir() and m):
            continue
        if not (start <= date.fromisoformat(m.group(1)) <= end):
            continue
        if args.topic and args.topic.lower() not in m.group(2).lower():
            continue
        selected.append(d)

    found = absent = scanned = 0
    dropped_total = 0
    missing = []
    for d in selected:
        f = summary_file(d)
        if f is None:
            missing.append(d)
            continue
        if args.newer_than and datetime.fromtimestamp(f.stat().st_mtime) <= args.newer_than:
            continue
        scanned += 1
        print(f"=== {f.relative_to(args.vault)} ===")
        lines = extract_section(f.read_text(encoding="utf-8", errors="replace"), args.section)
        if lines is None:
            absent += 1
            print(f"(no {args.section} section found)")
        else:
            found += 1
            if args.mine:
                lines, dropped = filter_mine(lines)
                dropped_total += dropped
                print("\n".join(lines) if lines else "(no items left after --mine)")
            else:
                print("\n".join(lines) if lines else "(section present but empty)")
        print()

    window = f"{start} to {end}"
    if args.newer_than:
        window += f", changed after {args.newer_than.isoformat(timespec='seconds')}"
    print(f"Scanned {scanned + len(missing)} meetings ({window})")
    print(f"- {found} had the {args.section} section")
    print(f"- {absent} had no such section")
    print(f"- {len(missing)} had no summary file")
    if args.mine:
        print(f"- {dropped_total} items dropped by --mine (someone else's, or already done)")
    for d in missing:
        print(f"MISSING_SUMMARY: {d.relative_to(args.vault)}/", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
