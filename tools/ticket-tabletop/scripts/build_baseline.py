from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from aws_readonly import REGION_RE, SKILL, call  # noqa: E402
from tabletop_lib import (  # noqa: E402
    TabletopError,
    atomic_write_json,
    cli_main,
    expand_template,
    load_kinds,
    read_json,
    resolve_dir,
    split_key,
)

FALLBACK_REGION = "us-east-1"


def build(dir: Path) -> dict:
    kinds = load_kinds(SKILL)
    catalog = (read_json(dir / "catalog.json", {}) or {}).get("entries", {})
    accounts = (read_json(dir / ".control" / "accounts.json", {}) or {}).get("accounts", {})
    entries: dict = {}
    for cid, item in sorted(catalog.items()):
        kind = kinds.get(item.get("kind"))
        if kind is None or kind.domain != "aws" or kind.lookup == "-":
            continue
        account = split_key(item["key"])[0]
        if account not in accounts:
            entries[cid] = {"result": "unmapped", "account": account}
            continue
        expanded = expand_template(item["key"])
        if expanded is None:
            entries[cid] = {"result": "untemplatable", "account": account}
            continue
        _, region, _, _, name = split_key(expanded)
        if not REGION_RE.match(region):
            region = FALLBACK_REGION
        service, operation, param, template = kind.lookup.split(":", 3)
        try:
            out = call(dir, account, service, operation, [f"--{param}", template.replace("{name}", name)], region)
            result = out["result"]
        except TabletopError as e:
            print(f"baseline: {cid} rejected: {e}", file=sys.stderr)
            result = "error"
        entries[cid] = {"result": result, "account": account}
    return {"entries": entries}


def main(argv: list) -> None:
    if len(argv) != 1:
        raise TabletopError("usage: build_baseline.py <dir>")
    dir = resolve_dir(argv[0])
    atomic_write_json(dir / "baseline.json", build(dir))


if __name__ == "__main__":
    cli_main(main)
