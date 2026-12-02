from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (KEY_RE, Ledger, TabletopError, atomic_write_json, cli_main, commit_state, html_to_text,
                          load_kinds, load_state, looks_like_html, normalize_key, read_json, require_inside,
                          resolve_dir)

SKILL = Path(__file__).resolve().parent.parent
FINDING_ID_RE = re.compile(r"^F-[0-9]+$")
ENTRY_ID_RE = re.compile(r"^E-[0-9]+$")
CATALOG_ID_RE = re.compile(r"^C-[0-9]+$")
RUN_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ISO_RE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,6}))?"
                    r"(Z|[+-][0-9]{2}:?[0-9]{2})?")
METHODS = {"parent", "parent-link", "issue-links"}
STATUS_CATEGORIES = {"new", "indeterminate", "done"}
BASES = {"summary", "ac", "code"}
FINDING_CATEGORIES = {"missing-dependency", "missing-ticket", "incorrect-ac", "incorrect-step", "ac-gap", "step-gap"}

ISSUE_FIELDS = {
    "key": "key", "summary": "str", "description": "str?", "issuetype": "str", "status": "str",
    "status_category": "cat", "resolution": "str?", "parent": "key?", "subtasks": "keys", "blocks": "keys",
    "blocked_by": "keys", "points": "num?", "rank": "str?", "in_tree": "bool", "fetch_error": "str?",
}


def _is_str(v) -> bool:
    return isinstance(v, str)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_key(v) -> bool:
    return isinstance(v, str) and bool(KEY_RE.fullmatch(v))


def _is_iso(v) -> bool:
    m = ISO_RE.fullmatch(v)
    if not m:
        return False
    base, frac, zone = m.groups()
    # Python 3.9's fromisoformat needs 3 or 6 fraction digits and a +HH:MM offset; Jira sends .000+0000.
    if zone == "Z":
        zone = "+00:00"
    elif zone and ":" not in zone:
        zone = f"{zone[:3]}:{zone[3:]}"
    try:
        datetime.fromisoformat(base + (f".{frac.ljust(6, '0')}" if frac else "") + (zone or ""))
    except ValueError:
        return False
    return True


def _is_keys(v) -> bool:
    return isinstance(v, list) and all(_is_key(k) for k in v)


def _field_ok(spec: str, v) -> bool:
    nullable = spec.endswith("?")
    spec = spec.rstrip("?")
    if v is None:
        return nullable
    return {
        "str": _is_str, "num": _is_num, "key": _is_key, "keys": _is_keys,
        "bool": lambda x: isinstance(x, bool),
        "cat": lambda x: _is_str(x) and x in STATUS_CATEGORIES,
    }[spec](v)


def _check_shape(obj, required: dict, where: str, errors: list) -> bool:
    if not isinstance(obj, dict):
        errors.append(f"{where} must be an object")
        return False
    for name in sorted(set(obj) - set(required)):
        errors.append(f"{where}: unknown field {name!r}")
    for name, spec in required.items():
        if name not in obj:
            errors.append(f"{where}: missing field {name!r}")
        elif not _field_ok(spec, obj[name]):
            errors.append(f"{where}.{name}: invalid value {obj[name]!r}")
    return True


def validate_snapshot(data, dir: Path) -> list:
    errors: list = []
    top = {"root": "key", "fetched_at": "str", "method": "str", "field_ids": "any", "issues": "any"}
    if not isinstance(data, dict):
        return ["snapshot must be an object"]
    for name in sorted(set(data) - set(top)):
        errors.append(f"snapshot: unknown field {name!r}")
    for name in ("root", "fetched_at"):
        if not _is_str(data.get(name)):
            errors.append(f"snapshot.{name}: missing or not a string")
    if _is_str(data.get("fetched_at")) and not _is_iso(data["fetched_at"]):
        errors.append("snapshot.fetched_at: must be an ISO 8601 timestamp like 2026-11-30T15:00:00Z")
    if "root" in data and _is_str(data["root"]) and not _is_key(data["root"]):
        errors.append(f"snapshot.root: invalid key {data['root']!r}")
    if not (_is_str(data.get("method")) and data["method"] in METHODS):
        errors.append(f"snapshot.method: must be one of {sorted(METHODS)}")
    fids = data.get("field_ids")
    if not isinstance(fids, dict) or set(fids) != {"points", "rank"} or not all(_is_str(v) for v in fids.values()):
        errors.append("snapshot.field_ids: must be {points: str, rank: str}")
    issues = data.get("issues")
    if not isinstance(issues, dict):
        errors.append("snapshot.issues must be an object")
        return errors
    for key, issue in issues.items():
        where = f"issues[{key}]"
        if not _is_key(key):
            errors.append(f"{where}: invalid key")
        if _check_shape(issue, ISSUE_FIELDS, where, errors):
            if issue.get("key") != key:
                errors.append(f"{where}: key field {issue.get('key')!r} does not match its map key")
    for key, issue in issues.items():
        if not isinstance(issue, dict):
            continue
        refs = []
        if _is_key(issue.get("parent")):
            refs.append(("parent", issue["parent"]))
        for field in ("subtasks", "blocks", "blocked_by"):
            if _is_keys(issue.get(field)):
                refs.extend((field, k) for k in issue[field])
        for field, ref in refs:
            if ref not in issues:
                errors.append(f"issues[{key}].{field}: {ref} is not in issues")
    if _is_key(data.get("root")) and data["root"] not in issues:
        errors.append(f"snapshot.root: {data['root']} is not in issues")
    return errors


def validate_catalog_run(data, dir: Path) -> list:
    errors: list = []
    if not isinstance(data, dict):
        return ["catalog-run must be an object"]
    for name in sorted(set(data) - {"run", "epic", "entries"}):
        errors.append(f"catalog-run: unknown field {name!r}")
    if not (type(data.get("run")) is int and data["run"] in (1, 2)):
        errors.append("catalog-run.run: must be 1 or 2")
    if not _is_key(data.get("epic")):
        errors.append(f"catalog-run.epic: invalid key {data.get('epic')!r}")
    entries = data.get("entries")
    if not isinstance(entries, list):
        errors.append("catalog-run.entries must be a list")
        return errors
    kinds = load_kinds(SKILL)
    for i, entry in enumerate(entries):
        where = f"entries[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{where} must be an object")
            continue
        for name in sorted(set(entry) - {"kind", "key", "description", "mentioned_by", "declared"}):
            errors.append(f"{where}: unknown field {name!r}")
        if not (_is_str(entry.get("kind")) and entry["kind"] in kinds):
            errors.append(f"{where}.kind: unknown kind {entry.get('kind')!r}")
        if not _is_str(entry.get("description")):
            errors.append(f"{where}.description: missing or not a string")
        if not _is_keys(entry.get("mentioned_by")):
            errors.append(f"{where}.mentioned_by: must be a list of ticket keys")
        declared = entry.get("declared", "absent")
        if declared == "absent":
            errors.append(f"{where}: missing field 'declared'")
        elif declared is not None and not (
                isinstance(declared, dict) and set(declared) == {"evidence"} and _is_str(declared["evidence"])):
            errors.append(f"{where}.declared: must be null or {{evidence: str}}")
        if not _is_str(entry.get("key")):
            errors.append(f"{where}.key: missing or not a string")
            continue
        try:
            normalized = normalize_key(entry["key"], kinds)
        except TabletopError as e:
            errors.append(f"{where}.key: {e}")
            continue
        if _is_str(entry.get("kind")) and entry["kind"] in kinds and normalized.split("/")[3] != entry["kind"]:
            errors.append(f"{where}: kind {entry['kind']!r} does not match key {entry['key']!r}")
    return errors


def validate_external(data, dir: Path) -> list:
    errors: list = []
    if not isinstance(data, dict):
        return ["external must be an object"]
    for name in sorted(set(data) - {"outputs"}):
        errors.append(f"external: unknown field {name!r}")
    outputs = data.get("outputs")
    if not isinstance(outputs, list):
        return errors + ["external.outputs must be a list"]
    catalog = read_json(dir / "catalog.json")
    if catalog is None:
        return errors + [f"{dir}/catalog.json is missing"]
    entries = catalog.get("entries") if isinstance(catalog, dict) else None
    ids = set(entries) if isinstance(entries, dict) else set()
    for i, out in enumerate(outputs):
        where = f"outputs[{i}]"
        if not isinstance(out, dict):
            errors.append(f"{where} must be an object")
            continue
        for name in sorted(set(out) - {"ticket", "catalog_id", "attrs", "basis"}):
            errors.append(f"{where}: unknown field {name!r}")
        if not _is_key(out.get("ticket")):
            errors.append(f"{where}.ticket: must be a ticket key")
        if not isinstance(out.get("attrs"), dict):
            errors.append(f"{where}.attrs: must be an object")
        if not (_is_str(out.get("basis")) and out["basis"] in BASES):
            errors.append(f"{where}.basis: must be one of {sorted(BASES)}")
        cid = out.get("catalog_id")
        if not _is_str(cid) or cid not in ids:
            errors.append(f"{where}.catalog_id: {cid!r} is not in catalog.json")
    return errors


class _Refs:
    """Lazy lookups for evidence refs: committed ledger lines per run, and snapshot ticket keys."""

    def __init__(self, dir: Path):
        self.dir = dir
        self._seqs: dict = {}
        self._tickets = None

    def seqs(self, run: str) -> set:
        if run not in self._seqs:
            committed = set((read_json(self.dir / "state.json") or {}).get("applied", {}).values())
            ledger = Ledger(self.dir / "runs" / run / "ledger.jsonl", run)
            self._seqs[run] = {e.get("seq") for e in ledger.entries(committed)}
        return self._seqs[run]

    def tickets(self):
        if self._tickets is None:
            snapshot = read_json(self.dir / "snapshot.json")
            issues = snapshot.get("issues") if isinstance(snapshot, dict) else None
            self._tickets = set(issues) if isinstance(issues, dict) else False
        return self._tickets


def _evidence_errors(evidence, where: str, refs: _Refs) -> list:
    if not isinstance(evidence, list) or not evidence:
        return [f"{where}.evidence: must be a non-empty list of refs"]
    errors = []
    for i, ref in enumerate(evidence):
        at = f"{where}.evidence[{i}]"
        if isinstance(ref, dict) and set(ref) == {"ticket"} and _is_key(ref["ticket"]):
            tickets = refs.tickets()
            if tickets is False:
                errors.append(f"{at}: {refs.dir}/snapshot.json is missing")
            elif ref["ticket"] not in tickets:
                errors.append(f"{at}: {ref['ticket']} is not in snapshot.json")
        elif (isinstance(ref, dict) and set(ref) == {"run", "seq"} and _is_str(ref["run"])
              and RUN_RE.fullmatch(ref["run"]) and type(ref["seq"]) is int):
            if ref["seq"] not in refs.seqs(ref["run"]):
                errors.append(f"{at}: {ref['run']}#{ref['seq']} is not in that run's ledger")
        else:
            errors.append(f"{at}: must be {{ticket: KEY}} or {{run: name, seq: int}}")
    return errors


def validate_llm_findings(data, dir: Path) -> list:
    errors: list = []
    if not isinstance(data, dict):
        return ["llm-findings must be an object"]
    for name in sorted(set(data) - {"matches", "findings"}):
        errors.append(f"llm-findings: unknown field {name!r}")
    matches = data.get("matches")
    if not isinstance(matches, list):
        errors.append("llm-findings.matches must be a list")
        matches = []
    for i, m in enumerate(matches):
        where = f"matches[{i}]"
        if not isinstance(m, dict) or set(m) != {"entry", "catalog_id"}:
            errors.append(f"{where}: must be {{entry, catalog_id}}")
            continue
        if not (_is_str(m["entry"]) and ENTRY_ID_RE.fullmatch(m["entry"])):
            errors.append(f"{where}.entry: invalid id {m['entry']!r}")
        if not (_is_str(m["catalog_id"]) and CATALOG_ID_RE.fullmatch(m["catalog_id"])):
            errors.append(f"{where}.catalog_id: invalid id {m['catalog_id']!r}")
    findings = data.get("findings")
    if not isinstance(findings, list):
        errors.append("llm-findings.findings must be a list")
        findings = []
    refs = _Refs(Path(dir))
    for i, f in enumerate(findings):
        where = f"findings[{i}]"
        if not isinstance(f, dict):
            errors.append(f"{where} must be an object")
            continue
        errors += _evidence_errors(f.get("evidence"), where, refs)
        for name in sorted(set(f) - {"category", "tickets", "subject", "producer", "detail", "evidence"}):
            errors.append(f"{where}: unknown field {name!r}")
        if not (_is_str(f.get("category")) and f["category"] in FINDING_CATEGORIES):
            errors.append(f"{where}.category: must be one of {sorted(FINDING_CATEGORIES)}")
        if not _is_keys(f.get("tickets")) or not f.get("tickets"):
            errors.append(f"{where}.tickets: must be a non-empty list of ticket keys")
        for name in ("subject", "detail"):
            if not _is_str(f.get(name)) or not f[name].strip():
                errors.append(f"{where}.{name}: missing or empty")
        if f.get("producer") is not None and not _is_str(f.get("producer")):
            errors.append(f"{where}.producer: must be a string or null")
        if "producer" not in f:
            errors.append(f"{where}: missing field 'producer'")
    return errors


def validate_draft_fixes(data, dir: Path) -> list:
    errors: list = []
    if not isinstance(data, dict):
        return ["draft-fixes must be an object"]
    for name in sorted(set(data) - {"fixes", "jira_actions"}):
        errors.append(f"draft-fixes: unknown field {name!r}")
    fixes = data.get("fixes")
    if not isinstance(fixes, dict):
        errors.append("draft-fixes.fixes must be an object")
        fixes = {}
    known = {f["id"] for f in load_state(dir).get("findings", []) if isinstance(f, dict) and _is_str(f.get("id"))}
    for fid, text in fixes.items():
        if fid not in known:
            errors.append(f"fixes[{fid}]: no such finding in state.json")
        if not _is_str(text) or not text.strip():
            errors.append(f"fixes[{fid}]: text missing or empty")
    actions = data.get("jira_actions")
    if not isinstance(actions, dict):
        return errors + ["draft-fixes.jira_actions must be an object"]
    for name in sorted(set(actions) - {"links", "stubs", "ac_rewrites"}):
        errors.append(f"jira_actions: unknown field {name!r}")
    for name, shape in (("links", {"from": "key", "to": "key"}),
                        ("stubs", {"type": "str", "parent": "key", "summary": "str", "ac": "strs"}),
                        ("ac_rewrites", {"ticket": "key", "text": "str"})):
        items = actions.get(name)
        if not isinstance(items, list):
            errors.append(f"jira_actions.{name} must be a list")
            continue
        for i, item in enumerate(items):
            where = f"jira_actions.{name}[{i}]"
            if not isinstance(item, dict):
                errors.append(f"{where} must be an object")
                continue
            for field in sorted(set(item) - set(shape)):
                errors.append(f"{where}: unknown field {field!r}")
            for field, spec in shape.items():
                v = item.get(field)
                ok = (_is_key(v) if spec == "key" else
                      isinstance(v, list) and all(_is_str(x) for x in v) if spec == "strs" else
                      _is_str(v) and bool(v.strip()))
                if not ok:
                    errors.append(f"{where}.{field}: missing or invalid")
    return errors


VALIDATORS = {
    "snapshot": validate_snapshot,
    "catalog-run": validate_catalog_run,
    "external": validate_external,
    "llm-findings": validate_llm_findings,
    "draft-fixes": validate_draft_fixes,
}


def _dest(dir: Path, kind: str, data) -> Path:
    if kind == "snapshot":
        return dir / "snapshot.json"
    if kind == "catalog-run":
        return dir / "catalog-runs" / f"run{data['run']}-{data['epic']}.json"
    if kind == "external":
        return dir / "external.json"
    return dir / "state.json"


def _normalize_catalog(data: dict) -> dict:
    kinds = load_kinds(SKILL)
    out = dict(data)
    out["entries"] = [dict(e, key=normalize_key(e["key"], kinds)) for e in data["entries"]]
    return out


def _normalize_snapshot(data: dict) -> dict:
    out = dict(data, issues={})
    for key, issue in data["issues"].items():
        desc = issue.get("description")
        out["issues"][key] = dict(issue, description=html_to_text(desc)) if looks_like_html(desc) else issue
    return out


def ingest(dir: Path, kind: str, src: Path) -> Path:
    dir = Path(dir)
    if kind not in VALIDATORS:
        raise TabletopError(f"unknown kind {kind!r}: want one of {sorted(VALIDATORS)}")
    try:
        data = json.loads(Path(src).read_text())
    except (OSError, ValueError) as e:
        raise TabletopError(f"cannot read {src} as JSON: {e}")
    errors = VALIDATORS[kind](data, dir)
    if errors:
        raise TabletopError(f"{kind} rejected, nothing written:\n" + "\n".join(f"  {e}" for e in errors))

    dest = _dest(dir, kind, data)
    if kind == "llm-findings":
        state = load_state(dir)
        state["llm"] = data
        commit_state(dir, state)
    elif kind == "draft-fixes":
        state = load_state(dir)
        for finding in state.get("findings", []):
            if _is_str(finding.get("id")) and finding["id"] in data["fixes"]:
                finding["draft_fix"] = data["fixes"][finding["id"]]
        state["jira_actions"] = data["jira_actions"]
        commit_state(dir, state)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        normalize = {"catalog-run": _normalize_catalog, "snapshot": _normalize_snapshot}.get(kind)
        atomic_write_json(dest, normalize(data) if normalize else data)
    Ledger(dir / "setup-ledger.jsonl", "setup").append(actor="orchestrator", action="ingest", note=f"{kind} {dest}")
    return dest


def main(argv: list) -> None:
    if len(argv) != 3:
        raise TabletopError("usage: ingest_llm.py <dir> <kind> <file>")
    dir = resolve_dir(argv[0])
    print(ingest(dir, argv[1], require_inside(argv[2], dir / "tmp")))


if __name__ == "__main__":
    cli_main(main)
