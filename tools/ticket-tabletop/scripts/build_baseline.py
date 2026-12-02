from __future__ import annotations

import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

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
NAME_RE = re.compile(r"^[A-Za-z0-9._/+:-]+$")


def build(dir: Path) -> dict:
    kinds = load_kinds(SKILL)
    for kind in kinds.values():
        if kind.domain == "aws" and kind.lookup != "-" and len(kind.lookup.split(":", 3)) != 4:
            raise TabletopError(f"kind {kind.name}: lookup must be service:Operation:param:template")
    catalog = (read_json(dir / "catalog.json", {}) or {}).get("entries", {})
    accounts = (read_json(dir / ".control" / "accounts.json", {}) or {}).get("accounts", {})
    entries: dict = {}
    for cid, item in sorted(catalog.items()):
        kind_name = item.get("kind") if isinstance(item, dict) else None
        key = item.get("key") if isinstance(item, dict) else None
        if not kind_name or not key or not isinstance(key, str) or not isinstance(kind_name, str):
            print(f"baseline: {cid} has no kind or key", file=sys.stderr)
            entries[cid] = {"result": "error", "account": None}
            continue
        kind = kinds.get(kind_name)
        if kind is None or kind.domain != "aws" or kind.lookup == "-":
            continue
        account = None
        try:
            account = split_key(key)[0]
            if account not in accounts:
                entries[cid] = {"result": "unmapped", "account": account}
                continue
            expanded = expand_template(key)
            if expanded is None:
                entries[cid] = {"result": "untemplatable", "account": account}
                continue
            _, region, _, _, name = split_key(expanded)
            if not NAME_RE.match(name):
                raise TabletopError("resource name has unsupported characters")
            if not REGION_RE.match(region):
                region = FALLBACK_REGION
            service, operation, param, template = kind.lookup.split(":", 3)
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
