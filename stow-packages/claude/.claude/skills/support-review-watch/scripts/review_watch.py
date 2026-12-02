#!/usr/bin/env python3
"""Deterministic half of support-review-watch.

Parses slack_read_channel pages from #fes-platform-support, keeps top-level
messages with a :review: reaction, pulls out GitHub PR and Actions run links,
and compares them to a JSON state file so each PR is reviewed once per head SHA.

Commands:
  scan [--backlog] [--out FILE] PAGE...
        JSON: pick_list, backlog, dispatch, queued, in_flight, notices, errors, messages_parsed.
        With --out, writes the JSON to FILE and prints "SCAN_OK FILE". Exits 2 on an unreadable page.
  oldest-ts PAGE...            smallest Message TS across pages (the `latest` for the next page)
  claim STATUS TOKEN...        record tokens as in_flight|done|skipped|error; prints the tokens it changed.
                               in_flight skips tokens already handled at that SHA and stops at the cap.
  init                         create the state file if missing
  slack-fail | slack-ok        bump or reset the consecutive Slack failure counter
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time

CHANNEL_ID = "C06PUG6V6NT"
WORKSPACE = "https://betfanatics.enterprise.slack.com"
DEFAULT_STATE = os.path.expanduser("~/Documents/Work/reviews/.state.json")
WINDOW_SECONDS = 24 * 3600
MAX_IN_FLIGHT = 3
IN_FLIGHT_TTL = 2 * 3600
ERROR_BACKOFF = 1800
TRIGGER = "review"
DONE_REACTIONS = {"pr_approved", "white_check_mark", "green_check"}
CLAIM_STATUSES = ("in_flight", "done", "skipped", "error")

HEADER_RE = re.compile(r"^=== Message from (.+?) \((\w+)\) at (.+?) ===\s*$", re.M)
TS_RE = re.compile(r"^Message TS: (\d+\.\d+)\s*$", re.M)
REACTIONS_RE = re.compile(r"^> Reactions: (.+)$", re.M)
LINK_RE = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/(pull|actions/runs)/(\d+)")


class PageError(Exception):
    pass


def unwrap(raw):
    """Return (text, is_tool_result). Accepts raw text, the tool's {"messages": ...}
    JSON, or a list of content blocks wrapping that JSON."""
    try:
        data = json.loads(raw)
    except ValueError:
        return raw, False
    if isinstance(data, list):
        return unwrap("".join(b.get("text", "") for b in data if isinstance(b, dict)))
    if isinstance(data, dict) and isinstance(data.get("messages"), str):
        return data["messages"], True
    return raw, False


def parse_page(raw):
    return parse_text(unwrap(raw)[0])


def read_page(raw):
    """parse_page, but raise PageError when the page doesn't look like a real channel read,
    so a mangled page can't pass as a quiet channel."""
    text, is_tool_result = unwrap(raw)
    headers = len(HEADER_RE.findall(text))
    messages = parse_text(text)
    if len(messages) != headers:
        raise PageError(f"{headers - len(messages)} message(s) have no Message TS line")
    if not messages and not (is_tool_result or text.lstrip().startswith("Channel:")):
        raise PageError("page has no Slack messages and isn't a slack_read_channel result")
    return messages


def oldest_ts(messages):
    return min((m["ts"] for m in messages), key=float) if messages else ""


def parse_text(raw):
    headers = list(HEADER_RE.finditer(raw))
    messages = []
    for i, h in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(raw)
        body = raw[h.end():end]
        ts = TS_RE.search(body)
        if not ts:
            continue
        reactions = set()
        r = REACTIONS_RE.search(body)
        if r:
            for part in r.group(1).split(", "):
                name = part.rsplit(" (", 1)[0].strip()
                if name:
                    reactions.add(name)
        messages.append({
            "ts": ts.group(1),
            "author": h.group(1).split(" <")[0].strip(),
            "reactions": reactions,
            "text": body,
        })
    return messages


def extract_links(text):
    seen, links = set(), []
    for owner, repo, kind, num in LINK_RE.findall(text):
        link = ("pr" if kind == "pull" else "run", f"{owner}/{repo}", num)
        if link not in seen:
            seen.add(link)
            links.append(link)
    return links


def permalink(ts):
    return f"{WORKSPACE}/archives/{CHANNEL_ID}/p{ts.replace('.', '')}"


def load_state(path):
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def save_state(path, state):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def empty_state():
    return {"version": 1, "entries": {}, "slack_failures": 0}


def init_state(path):
    if load_state(path) is None:
        save_state(path, empty_state())


def split_token(token):
    key, _, sha = token.partition("@")
    return key, sha or None


def count_in_flight(state, now):
    entries = (state or {}).get("entries", {})
    return sum(1 for k in entries if (live_entry(state, k, now) or {}).get("status") == "in_flight")


def live_entry(state, key, now):
    """The state entry for key. An expired in_flight/error entry falls back to the
    done/skipped entry it replaced, so the last reviewed SHA isn't lost."""
    entry = (state or {}).get("entries", {}).get(key)
    if not entry:
        return None
    age = now - entry["at"]
    if entry["status"] == "in_flight" and age > IN_FLIGHT_TTL:
        return entry.get("prev")
    if entry["status"] == "error" and age > ERROR_BACKOFF:
        return entry.get("prev")
    return entry


def gh_pr(repo, number):
    out = subprocess.run(
        ["gh", "pr", "view", number, "-R", repo, "--json", "state,headRefOid,title,isDraft"],
        capture_output=True, text=True, timeout=30,
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "gh pr view failed")
    return json.loads(out.stdout)


def gh_run(repo, run_id):
    out = subprocess.run(
        ["gh", "run", "view", run_id, "-R", repo, "--json", "status,conclusion"],
        capture_output=True, text=True, timeout=30,
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "gh run view failed")
    return json.loads(out.stdout)


def scan(messages, state, now, pr_lookup=gh_pr, run_lookup=gh_run, backlog_mode=False):
    candidates, notices, errors, seen_keys = [], [], [], set()
    in_flight = count_in_flight(state, now)

    for msg in sorted(messages, key=lambda m: float(m["ts"])):
        if float(msg["ts"]) < now - WINDOW_SECONDS:
            continue
        if TRIGGER not in msg["reactions"] or msg["reactions"] & DONE_REACTIONS:
            continue
        base = {
            "msg_ts": msg["ts"],
            "slack": permalink(msg["ts"]),
            "author": msg["author"],
            "eyes": "eyes" in msg["reactions"],
        }
        links = extract_links(msg["text"])
        if not links:
            key = f"msg:{msg['ts']}"
            if not live_entry(state, key, now):
                notices.append(dict(base, kind="none", token=key))
            continue

        for link_kind, repo, num in links:
            if link_kind == "pr":
                key = f"pr:{repo}#{num}"
                url = f"https://github.com/{repo}/pull/{num}"
            else:
                key = f"run:{repo}/{num}"
                url = f"https://github.com/{repo}/actions/runs/{num}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            item = dict(base, repo=repo, number=num, url=url)
            entry = live_entry(state, key, now)
            if entry and entry["status"] in ("in_flight", "error"):
                continue

            if link_kind == "pr":
                try:
                    pr = pr_lookup(repo, num)
                except Exception as e:
                    errors.append(dict(item, kind="pr", token=key, error=str(e)))
                    continue
                if pr["state"] != "OPEN":
                    continue
                sha = pr["headRefOid"]
                if entry and entry.get("sha") == sha:
                    continue
                item.update(kind="pr", token=f"{key}@{sha}", sha=sha, title=pr["title"], draft=pr["isDraft"])
                if entry:
                    item.update(reason="new-commits", last_sha=entry.get("sha"))
                else:
                    item["reason"] = "new"
                candidates.append(item)
            else:
                if entry:
                    continue
                kind = "tf_run" if "terraform" in repo else "other_run"
                try:
                    run = run_lookup(repo, num)
                except Exception as e:
                    errors.append(dict(item, kind=kind, token=key, error=str(e)))
                    continue
                if run["status"] == "completed":
                    continue
                item.update(kind=kind, token=key, run_status=run["status"])
                if kind == "tf_run":
                    candidates.append(item)
                else:
                    notices.append(item)

    if backlog_mode:
        backlog = sorted(notices + candidates, key=lambda i: float(i["msg_ts"]))
        return {"pick_list": True, "backlog": backlog, "dispatch": [], "queued": 0,
                "in_flight": in_flight, "notices": [], "errors": errors}
    slots = max(0, MAX_IN_FLIGHT - in_flight)
    return {"pick_list": False, "backlog": [], "dispatch": candidates[:slots],
            "queued": max(0, len(candidates) - slots), "in_flight": in_flight,
            "notices": notices, "errors": errors}


def claim(path, status, tokens, now):
    if status not in CLAIM_STATUSES:
        raise ValueError(f"status must be one of {CLAIM_STATUSES}")
    state = load_state(path) or empty_state()
    changed = []
    in_flight = count_in_flight(state, now)
    for token in tokens:
        key, sha = split_token(token)
        current = live_entry(state, key, now)
        if status == "in_flight":
            if current and current["status"] == "in_flight":
                continue
            if current and current["status"] in ("done", "skipped") and current.get("sha") == sha:
                continue
            if in_flight >= MAX_IN_FLIGHT:
                continue
            in_flight += 1
        entry = {"status": status, "sha": sha, "at": now}
        if status in ("in_flight", "error") and current:
            prev = current if current["status"] in ("done", "skipped") else current.get("prev")
            if prev:
                entry["prev"] = prev
        state["entries"][key] = entry
        changed.append(token)
    save_state(path, state)
    return changed


def slack_fail(path):
    state = load_state(path) or empty_state()
    state["slack_failures"] = state.get("slack_failures", 0) + 1
    save_state(path, state)
    return state["slack_failures"]


def slack_ok(path):
    state = load_state(path)
    if state and state.get("slack_failures"):
        state["slack_failures"] = 0
        save_state(path, state)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--state", default=os.environ.get("REVIEW_WATCH_STATE", DEFAULT_STATE))
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("pages", nargs="+")
    s.add_argument("--backlog", action="store_true", help="return everything unhandled as a pick-list")
    s.add_argument("--out", help="write the JSON here and print SCAN_OK <path>")
    o = sub.add_parser("oldest-ts")
    o.add_argument("pages", nargs="+")
    c = sub.add_parser("claim")
    c.add_argument("status", choices=CLAIM_STATUSES)
    c.add_argument("tokens", nargs="+")
    sub.add_parser("init")
    sub.add_parser("slack-fail")
    sub.add_parser("slack-ok")
    args = p.parse_args(argv)
    now = time.time()

    if args.cmd in ("scan", "oldest-ts"):
        messages = []
        for page in args.pages:
            with open(page) as f:
                try:
                    messages.extend(read_page(f.read()))
                except PageError as e:
                    print(f"SCAN_ERROR: {page}: {e}", file=sys.stderr)
                    return 2
        messages = list({m["ts"]: m for m in messages}.values())
        if args.cmd == "oldest-ts":
            print(oldest_ts(messages))
            return 0
        result = scan(messages, load_state(args.state), now, backlog_mode=args.backlog)
        result["messages_parsed"] = len(messages)
        text = json.dumps(result, indent=1)
        if args.out:
            with open(args.out, "w") as f:
                f.write(text)
            print(f"SCAN_OK {args.out}")
        else:
            print(text)
    elif args.cmd == "claim":
        print("\n".join(claim(args.state, args.status, args.tokens, now)))
    elif args.cmd == "init":
        init_state(args.state)
    elif args.cmd == "slack-fail":
        print(slack_fail(args.state))
    elif args.cmd == "slack-ok":
        slack_ok(args.state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
