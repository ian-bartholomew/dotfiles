from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabletop_lib import Ledger, TabletopError, cli_main, inside_bases, read_json, resolve_dir  # noqa: E402

SKILL = Path(__file__).resolve().parents[1]
PARAM_NAME_RE = re.compile(r"^[a-z0-9-]+$")
REGION_RE = re.compile(r"^[a-z]{2}(-gov)?-[a-z]+-[0-9]$")
TIMEOUT_SECONDS = 30

_CLASSES = [
    ("not-found", re.compile(r"NoSuchBucket|NotFound|NoSuchEntity|ResourceNotFoundException|DBInstanceNotFound|\(404\)")),
    ("denied", re.compile(r"AccessDenied|UnauthorizedOperation|\(403\)")),
    ("auth-expired", re.compile(r"ExpiredToken|Token has expired|SSO session|Unable to locate credentials|InvalidClientTokenId")),
    ("throttled", re.compile(r"Throttling|TooManyRequests|Rate exceeded")),
]


class Entry(NamedTuple):
    service: str
    operation: str
    cli: str
    params: list


def load_allowlist(skill: Path) -> dict:
    path = Path(skill) / "aws-allowlist.txt"
    out = {}
    for n, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) != 4 or not all(c.strip() for c in cols[:3]):
            raise TabletopError(f"{path}:{n}: expected 4 tab-separated columns")
        service, operation, cli, params = (c.strip() for c in cols)
        names = [p.strip() for p in params.split(",")] if params else []
        for name in names:
            if not PARAM_NAME_RE.match(name):
                raise TabletopError(f"{path}:{n}: bad parameter name {name!r}")
        if (service, operation) in out:
            raise TabletopError(f"{path}:{n}: duplicate row for {service} {operation}")
        out[(service, operation)] = Entry(service, operation, cli, names)
    return out


def parse_params(args: list, allowed: list) -> dict:
    out: dict = {}
    i = 0
    while i < len(args):
        tok = args[i]
        if not tok.startswith("--"):
            raise TabletopError(f"unexpected argument {tok!r}")
        if "=" in tok:
            name, value = tok[2:].split("=", 1)
            i += 1
        else:
            name = tok[2:]
            if i + 1 >= len(args):
                raise TabletopError(f"parameter --{name} needs a value")
            value = args[i + 1]
            i += 2
        if name not in allowed:
            raise TabletopError(f"parameter --{name} is not allowed")
        if name in out:
            raise TabletopError(f"parameter --{name} given twice")
        if not value:
            raise TabletopError(f"parameter --{name} is empty")
        if value.startswith(("file://", "fileb://")) or "://" in value or "@=" in value:
            raise TabletopError(f"parameter --{name} may not load a file or URL")
        if value.startswith("-"):
            raise TabletopError(f"parameter --{name} value may not start with '-'")
        out[name] = value
    return out


def classify(returncode: int, stderr: str, timed_out: bool) -> str:
    if timed_out:
        return "error"
    if returncode == 0:
        return "ok"
    for label, pattern in _CLASSES:
        if pattern.search(stderr or ""):
            return label
    return "error"


def _reject(ledger: Ledger, note: str, why: str, result: str = "rejected"):
    ledger.append(actor="aws_readonly", action="aws-rejected", result=result, note=note)
    raise TabletopError(f"aws call rejected: {why}")


def call(dir: Path, account: str, service: str, operation: str, args: list, region: str) -> dict:
    dir = Path(dir)
    ledger = Ledger(dir / "setup-ledger.jsonl", "setup")
    note = f"{service} {operation} {account} {region}"

    try:
        control_mode = stat.S_IMODE(os.stat(dir / ".control").st_mode)
    except OSError:
        control_mode = None
    if control_mode != 0o555:
        _reject(ledger, note, "control directory is not the launcher's read-only one")
    control = read_json(dir / ".control" / "accounts.json", {}) or {}
    accounts = control.get("accounts", {})
    if account not in accounts or not accounts[account].get("profile"):
        _reject(ledger, note, "account is not pinned")
    try:
        entry = load_allowlist(SKILL).get((service, operation))
    except TabletopError as e:
        _reject(ledger, note, str(e), "error")
    if entry is None:
        _reject(ledger, note, "operation is not on the allowlist")
    if not REGION_RE.match(region or ""):
        _reject(ledger, note, "bad region")
    try:
        params = parse_params(list(args), entry.params)
    except TabletopError as e:
        _reject(ledger, note, str(e))
    found = shutil.which("aws")
    aws = os.path.realpath(found) if found else None
    if aws is None or not os.path.isabs(aws):
        _reject(ledger, note, "aws CLI not found", "error")

    argv = [aws, service, entry.cli]
    for name, value in params.items():
        argv += [f"--{name}", value]
    argv += ["--region", region, "--output", "json", "--no-cli-pager"]
    env = {
        "PATH": "/usr/bin:/bin:" + os.path.dirname(os.path.abspath(found)),
        "HOME": str(Path.home()),
        "AWS_PROFILE": accounts[account]["profile"],
    }
    pinned = control.get("aws_files") or {}
    for field, var in (("config_file", "AWS_CONFIG_FILE"), ("shared_credentials_file", "AWS_SHARED_CREDENTIALS_FILE")):
        path = pinned.get(field)
        if path is None:
            continue
        if not isinstance(path, str) or not os.path.isabs(path) or not os.path.isfile(path):
            _reject(ledger, note, f"pinned {field} is not an existing absolute file", "error")
        if inside_bases(path):
            _reject(ledger, note, f"pinned {field} is inside a tabletops directory")
        env[var] = path

    timed_out = False
    rc, stdout, stderr = 1, "", ""
    try:
        proc = subprocess.run(argv, env=env, timeout=TIMEOUT_SECONDS, capture_output=True, text=True)
        rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError:
        rc = 127

    result = classify(rc, stderr, timed_out)
    data = None
    if result == "ok":
        if stdout.strip():
            try:
                data = json.loads(stdout)
            except ValueError:
                result = "error"
        else:
            data = {}
    ledger.append(actor="aws_readonly", action="aws-call", result=result, note=note)
    return {"result": result, "data": data}


def main(argv: list) -> None:
    if len(argv) < 1:
        raise TabletopError("usage: aws_readonly.py <dir> --account <name> --region <region> <service> <Operation> [--param value ...]")
    dir = resolve_dir(argv[0])
    rest = argv[1:]
    opts = {}
    while rest and rest[0] in ("--account", "--region"):
        if len(rest) < 2:
            raise TabletopError(f"{rest[0]} needs a value")
        opts[rest[0][2:]] = rest[1]
        rest = rest[2:]
    if "account" not in opts or "region" not in opts or len(rest) < 2:
        raise TabletopError("usage: aws_readonly.py <dir> --account <name> --region <region> <service> <Operation> [--param value ...]")
    print(json.dumps(call(dir, opts["account"], rest[0], rest[1], rest[2:], opts["region"])))


if __name__ == "__main__":
    cli_main(main)
