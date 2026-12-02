from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import html.parser
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

SKILL_NAME = "ticket-tabletop:ticket-tabletop"
ENGINEER = "ticket-tabletop:tabletop-engineer"
ATLASSIAN_READ_TOOLS = ["getJiraIssue", "searchJiraIssuesUsingJql"]
ATLASSIAN_PREFIX = "mcp__plugin_fbg-core_atlassian__"
ATLASSIAN_SITE = "betfanatics.atlassian.net"
ATLASSIAN_DENY_TOOLS = [
    "execute*",
    "createJiraIssue",
    "editJiraIssue",
    "transitionJiraIssue",
    "addOrEditJiraIssueComment",
    "createConfluenceContent",
    "updateConfluenceContent",
    "addGraphContext",
]
SHIM_DIR_NAME = "fbg-core-shim"
SESSION_SCRIPTS = [
    "build_graph",
    "validate_catalog",
    "ingest_llm",
    "make_brief",
    "apply_result",
    "reconcile",
    "schedule",
    "render_report",
    "build_baseline",
    "aws_readonly",
    "session_check",
]

# One list for the permission template (launch renders these as Read denies), the guard and verify_declaration.
SECRET_GLOBS = [
    "**/.env*",
    "**/*.tfstate*",
    "**/*.tfvars",
    "**/*.tfvars.json",
    "**/.terraform/**",
    "**/*.pem",
    "**/*.key",
    "**/*secret*",
    "**/*credentials*",
    "**/.git-credentials",
    "**/.npmrc",
    "**/.netrc",
    "**/.pypirc",
    "**/.docker/config.json",
    "**/*kubeconfig*",
    "**/id_rsa*",
    "**/id_ed25519*",
    "**/.git/config",
]

ZERO_HASH = "0" * 64
KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-[0-9]+$")
SESSION_DIR_VAR = "TABLETOP_SESSION_DIR"


class TabletopError(Exception):
    pass


def cli_main(fn) -> None:
    try:
        fn(sys.argv[1:])
    except TabletopError as e:
        print(str(e), file=sys.stderr)
        sys.exit(2)


def work_root() -> Path:
    env = os.environ.get("TABLETOP_WORK_ROOT")
    return Path(env) if env else Path.home() / "Documents" / "Work"


def default_bases() -> list:
    root = work_root()
    bases = [root / "tabletops"]
    bases.extend(sorted(p for p in (root / "projects").glob("*/tabletops")))
    return bases


def base_for(dir: Path) -> Path:
    for b in default_bases():
        real = Path(os.path.realpath(b))
        if real in Path(dir).parents:
            return real
    return Path(dir).parent


def dismissed_path(base: Path, root: str) -> Path:
    return Path(base) / f"{root}-dismissed.yml"


def load_dismissed(path: Path) -> set:
    path = Path(path)
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("- "):
            fp = line[2:].strip()
            if len(fp) > 1 and fp[0] == fp[-1] and fp[0] in "'\"":
                fp = fp[1:-1]
            if fp:
                out.add(fp)
    return out


def resolve_dir(path: str, bases: list | None = None) -> Path:
    """A run dir is a direct child of a tabletops base. In a launched session it must be that session's dir."""
    real = Path(os.path.realpath(path))
    pinned = os.environ.get(SESSION_DIR_VAR)
    if pinned and real != Path(os.path.realpath(pinned)):
        raise TabletopError(f"{path} is not this session's run dir")
    for base in bases if bases is not None else default_bases():
        if real.parent == Path(os.path.realpath(base)):
            return real
    raise TabletopError(f"{path} does not resolve to a run dir inside an allowed tabletops directory")


def inside_bases(path: str, bases: list | None = None) -> bool:
    real = Path(os.path.realpath(path))
    for base in bases if bases is not None else default_bases():
        real_base = Path(os.path.realpath(base))
        if real == real_base or real_base in real.parents:
            return True
    return False


def require_inside(path: str, root: Path) -> Path:
    """Refuse an input file unless its realpath is under root, so a script never opens a file the session names
    outside its run dir."""
    real = Path(os.path.realpath(path))
    if Path(os.path.realpath(root)) not in real.parents:
        raise TabletopError(f"{path} must be a file under {root}")
    return real


def glob_match(value: str, globs: list) -> bool:
    """Case-insensitive match of a path against permission-style globs; `**/x` also matches a bare basename."""
    value = value.casefold()
    for g in globs:
        g = g.casefold()
        short = g[3:] if g.startswith("**/") else g
        if fnmatch.fnmatch(value, g) or fnmatch.fnmatch(os.path.basename(value), short):
            return True
    return False


def is_secret_path(paths: list, globs: list | None = None) -> bool:
    return any(glob_match(str(p), SECRET_GLOBS if globs is None else globs) for p in paths)


def atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, sort_keys=True, indent=2) + "\n")
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def load_state(dir: Path) -> dict:
    state = read_json(Path(dir) / "state.json")
    if state is None:
        raise TabletopError(f"{dir}/state.json is missing")
    return state


def commit_state(dir: Path, state: dict, phase: str | None = None) -> None:
    if phase is not None:
        state["phase"] = phase
    atomic_write_json(Path(dir) / "state.json", state)


def _dump(record: dict) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def _hash(line: str) -> str:
    return hashlib.sha256(line.encode()).hexdigest()


def _append_locked(path: Path, build) -> dict:
    """Append one chained line; build(last_record_or_None) returns the record sans prev."""
    path = Path(path)
    with open(path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.seek(0)
            lines = [ln for ln in f.read().split("\n") if ln]
            last = json.loads(lines[-1]) if lines else None
            record = build(last)
            record["prev"] = _hash(lines[-1]) if lines else ZERO_HASH
            f.seek(0, os.SEEK_END)
            f.write(_dump(record) + "\n")
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return record


def chain_append(path: Path, record: dict) -> dict:
    return _append_locked(path, lambda _last: dict(record))


def chain_verify(path: Path) -> tuple:
    path = Path(path)
    if not path.exists():
        return True, None
    prev = ZERO_HASH
    for n, line in enumerate((ln for ln in path.read_text().split("\n") if ln), start=1):
        try:
            rec = json.loads(line)
        except ValueError:
            return False, n
        if rec.get("prev") != prev:
            return False, n
        prev = _hash(line)
    return True, None


class Ledger:
    def __init__(self, path: Path, run: str):
        self.path = Path(path)
        self.run = run

    def append(self, **fields) -> int:
        def build(last):
            rec = dict(fields)
            rec["seq"] = (last["seq"] if last else 0) + 1
            rec["ts"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            rec["run"] = self.run
            return rec

        return _append_locked(self.path, build)["seq"]

    def entries(self, committed: set | None = None) -> list:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text().split("\n"):
            if not line:
                continue
            rec = json.loads(line)
            apply_id = rec.get("apply_id")
            if committed is None or apply_id is None or apply_id in committed:
                out.append(rec)
        return out


DOMAINS = {"aws", "k8s", "kafka", "process", "other"}
SEVERITIES = {"blocker", "major", "minor"}
VOID_RESOLUTIONS = {"won't do", "wont do", "cancelled", "canceled", "duplicate", "won't fix"}
AC_HEADINGS = {"ac", "acceptance criteria", "definition of done"}


class Kind(NamedTuple):
    name: str
    domain: str
    case: str
    lookup: str


def _table_rows(path: Path, width: int) -> list:
    rows = []
    for n, line in enumerate(Path(path).read_text().splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) != width or not all(c.strip() for c in cols):
            raise TabletopError(f"{path}:{n}: expected {width} tab-separated columns")
        rows.append([c.strip() for c in cols])
    return rows


def load_kinds(skill: Path) -> dict:
    path = Path(skill) / "kinds.txt"
    kinds = {}
    for name, domain, case, lookup in _table_rows(path, 4):
        if domain not in DOMAINS or case not in ("ci", "cs"):
            raise TabletopError(f"{path}: bad domain or case for {name}")
        kinds[name] = Kind(name, domain, case, lookup)
    return kinds


def _split_key(key: str) -> list:
    # The name is the remainder after four separators, so names like secret paths keep their slashes.
    parts = [p.strip() for p in key.strip().split("/", 4)]
    if len(parts) != 5 or not all(parts):
        raise TabletopError(f"malformed key {key!r}: want account/region/scope/kind/name")
    return parts


def split_key(key: str) -> list:
    return _split_key(key)


def _bad_key_text(key: str) -> bool:
    return "  " in key or any((c.isspace() and c != " ") or unicodedata.category(c).startswith("C") for c in key)


def normalize_key(key: str, kinds) -> str:
    if _bad_key_text(key):
        raise TabletopError(f"key {key!r} has a control character or whitespace other than single spaces")
    account, region, scope, kind, name = _split_key(key)
    kind = kind.lower()
    if kind not in kinds:
        raise TabletopError(f"unknown kind {kind!r} in key {key!r}")
    if kinds[kind].case == "ci":
        name = name.lower()
    return "/".join([account.lower(), region.lower(), scope, kind, name])


def expand_template(key: str) -> str | None:
    account, region = _split_key(key)[:2]
    out = key.replace("${env}", account).replace("${region}", region)
    return None if "${" in out else out


_MD_HEADING = re.compile(r"^#{1,6}\s+(.*?)[\s#]*$")
_WIKI_HEADING = re.compile(r"^h[1-6]\.\s+(.*)$")
_BOLD_LINE = re.compile(r"^(?:\*\*(.+?)\*\*|__(.+?)__|\*(\S(?:.*\S)?)\*):?$")
_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(.*\S)")
_BARE_CHECKBOX = re.compile(r"^\[[ xX]\]\s+(.*\S)")


def _heading_text(line: str) -> str | None:
    for pattern in (_MD_HEADING, _WIKI_HEADING, _BOLD_LINE):
        m = pattern.match(line)
        if m:
            return next(g for g in m.groups() if g is not None)
    return None


def _heading_is_ac(text: str) -> bool:
    return " ".join(text.replace(":", " ").split()).lower() in AC_HEADINGS


def extract_ac(description: str | None) -> list | None:
    if not description:
        return None
    items = None
    for raw in description.splitlines():
        line = raw.strip()
        heading = _heading_text(line)
        if heading is not None:
            if items is not None:
                break
            if _heading_is_ac(heading):
                items = []
            continue
        if items is None:
            continue
        m = _ITEM.match(line) or _BARE_CHECKBOX.match(line)
        if m:
            items.append(m.group(1).strip())
    return items


_HTML_START = re.compile(r"^\s*<(?:p|h[1-6]|ul|ol|div|table|pre|blockquote)\b", re.IGNORECASE)
_BLOCK_TAGS = ("div", "tr", "blockquote", "table", "pre", "hr")
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def looks_like_html(text) -> bool:
    return isinstance(text, str) and bool(_HTML_START.match(text))


class _TextParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines: list = []
        self.prefix = ""
        self.buf = ""
        self.depth = 0
        self.pre = 0
        self.cell = 0
        self.cells_in_row = 0
        self.heading = False

    def flush(self) -> None:
        text = self.buf.strip() if not self.pre else self.buf
        if text:
            self.lines.append(self.prefix + text)
        self.prefix, self.buf = "", ""

    def space(self) -> None:
        if self.buf and not self.buf.endswith(" "):
            self.buf += " "

    def handle_starttag(self, tag, attrs):
        if tag in ("td", "th"):
            if self.cells_in_row:
                self.buf = self.buf.rstrip() + " | "
            self.cells_in_row += 1
            self.cell += 1
        elif tag in ("strong", "b"):
            if not self.heading:
                self.buf += "**"
        elif self.cell:
            if tag in ("p", "br", "li", "div") or tag in _HEADINGS:
                self.space()
        elif tag in ("ul", "ol"):
            self.flush()
            self.depth += 1
        elif tag == "li":
            self.flush()
            self.prefix = "  " * max(self.depth - 1, 0) + "- "
        elif tag in _HEADINGS:
            self.flush()
            self.prefix = "#" * int(tag[1]) + " "
            self.heading = True
        elif tag in ("p", "br", "hr"):
            if tag != "p" or self.buf.strip():
                self.flush()
        elif tag in _BLOCK_TAGS:
            if self.buf.strip():
                self.flush()
            if tag == "tr":
                self.cells_in_row = 0
            elif tag == "pre":
                self.pre += 1

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.cell = max(self.cell - 1, 0)
        elif tag in ("strong", "b"):
            if not self.heading:
                self.buf = self.buf.rstrip() + "**"
        elif self.cell:
            return
        elif tag in ("ul", "ol"):
            self.flush()
            self.depth = max(self.depth - 1, 0)
        elif tag in ("li", "p") or tag in _HEADINGS or tag in _BLOCK_TAGS:
            self.flush()
            self.heading = False
            if tag == "pre":
                self.pre = max(self.pre - 1, 0)
            elif tag == "tr":
                self.cells_in_row = 0

    def handle_data(self, data):
        if self.pre:
            *done, rest = data.split("\n")
            for part in done:
                self.buf += part
                self.lines.append(self.prefix + self.buf)
                self.prefix, self.buf = "", ""
            self.buf += rest
            return
        text = re.sub(r"\s+", " ", data)
        self.buf += text.lstrip() if not self.buf or self.buf.endswith(" ") else text


def html_to_text(s: str) -> str:
    if not looks_like_html(s):
        return s
    parser = _TextParser()
    parser.feed(s)
    parser.close()
    parser.flush()
    return "\n".join(parser.lines)


def classify_status(issue: dict) -> str:
    if issue.get("status_category") != "done":
        return "active"
    if (issue.get("resolution") or "").strip().lower() in VOID_RESOLUTIONS:
        return "void"
    return "done"


def load_severity(skill: Path) -> dict:
    path = Path(skill) / "severity.txt"
    table = {}
    for rule, severity in _table_rows(path, 2):
        if severity not in SEVERITIES:
            raise TabletopError(f"{path}: bad severity {severity!r} for {rule}")
        table[rule] = severity
    return table


def severity_for(rule: str, table) -> str:
    if rule not in table:
        raise TabletopError(f"no severity for rule {rule!r}")
    return table[rule]


def fingerprint(category: str, subject: str, producer: str | None) -> str:
    return f"{category}|{subject}|{producer or '-'}"


def make_finding(category, rule, tickets, detail, *, subject, producer=None, affected=(), evidence=(),
                 matched_by="script", table) -> dict:
    return {
        "fingerprint": fingerprint(category, subject, producer),
        "category": category,
        "rule": rule,
        "severity": severity_for(rule, table),
        "severity_basis": "points",
        "tickets": list(tickets),
        "affected": list(affected),
        "evidence": list(evidence),
        "matched_by": matched_by,
        "detail": detail,
        "draft_fix": None,
    }
