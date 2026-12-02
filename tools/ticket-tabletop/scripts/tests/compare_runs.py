from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def row_matches(row, findings, accepted):
    wanted = set(row["tickets"])
    for f in findings:
        cat = f.get("category")
        if cat not in accepted:
            continue
        have = set(f.get("tickets", [])) | set(f.get("affected", []))
        if wanted <= have:
            return cat
    return None


def parse_alts(values):
    alts = {}
    for v in values:
        cat, sep, alt = v.partition("=")
        if not sep or not cat or not alt:
            raise ValueError("bad --alt %r, expected CATEGORY=ALT" % v)
        alts.setdefault(cat, []).append(alt)
    return alts


def catalog_keys(run_dir):
    path = run_dir / "catalog.json"
    if not path.is_file():
        return set()
    entries = load_json(path).get("entries", [])
    if isinstance(entries, dict):
        entries = entries.values()
    return {e["key"] for e in entries if "key" in e}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="compare_runs.py")
    parser.add_argument("expected")
    parser.add_argument("dirs", nargs="+")
    parser.add_argument("--alt", action="append", default=[])
    try:
        args = parser.parse_args(argv)
        alts = parse_alts(args.alt)
    except SystemExit as exc:
        return 2 if exc.code else 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    dirs = [Path(d) for d in args.dirs]
    try:
        expected = load_json(args.expected)
        states = []
        for d in dirs:
            if not (d / "state.json").is_file():
                print("no state.json in %s" % d, file=sys.stderr)
                return 2
            states.append(load_json(d / "state.json"))
    except (OSError, ValueError) as exc:
        print("cannot read input: %s" % exc, file=sys.stderr)
        return 2

    runs = len(dirs)
    need = 1 if runs == 1 else 2
    failed = 0
    for row in expected:
        accepted = {row["category"], *alts.get(row["category"], [])}
        found = 0
        via = Counter()
        for st in states:
            cat = row_matches(row, st.get("findings", []), accepted)
            if cat is not None:
                found += 1
                if cat != row["category"]:
                    via[cat] += 1
        if found < need:
            failed += 1
        line = "%d/%d  %s  %s  %s" % (
            found, runs, row["category"], ",".join(row["tickets"]), row["gap"])
        if via:
            line += "  (via alt: %s)" % ", ".join(
                "%s x%d" % kv for kv in sorted(via.items()))
        print(line)
    print("summary: %d/%d expected rows found in at least %d run(s)"
          % (len(expected) - failed, len(expected), need))

    print("\nper-run counts")
    keysets = []
    for d, st in zip(dirs, states):
        counts = Counter(f.get("category", "?") for f in st.get("findings", []))
        keys = catalog_keys(d)
        keysets.append(keys)
        cats = ", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "none"
        print("%s: findings %d (%s); catalog entries %d"
              % (d, sum(counts.values()), cats, len(keys)))

    print("\ncatalog key differences")
    union = set().union(*keysets)
    common = set.intersection(*keysets)
    if union == common:
        print("none")
    for d, keys in zip(dirs, keysets):
        extra = sorted(keys - common)
        if extra:
            print("%s only in some runs: %s" % (d, ", ".join(extra)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
