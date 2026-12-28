#!/usr/bin/env python3
"""local-ci-gate.py — did one of the owner's machines already pass this commit's checks?

CI asks this before a job it could skip. The answer is a green `local-ci/<os>` commit status, which
local-ci.py posts from the machine that ran the checks. Only the newest status counts, and only when
the repo's owner posted it: a workflow can also set statuses, and that proves nothing about a machine.

  local-ci-gate.py --repo OWNER/NAME --sha SHA --os macos|windows|linux
  local-ci-gate.py --self-test

Prints `covered=true` or `covered=false`, says why on stderr, and appends the answer to
$GITHUB_OUTPUT when that is set. Any doubt is `false`, so CI runs the job.

This file and its action are published to snds/app-updates by publish-checks.py. Change them in the
workspace, never in the copy.

Exit codes: 0 answered · 1 a self-test failed · 2 could not ask, or bad arguments. Stdlib only;
Python 3.9+.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

STATUS_PREFIX = "local-ci/"
OS_NAMES = ("macos", "windows", "linux")
GH_TIMEOUT_S = 30
TAG = "local-ci-gate"


def gh(args: List[str], timeout: int = GH_TIMEOUT_S) -> Tuple[int, str]:
    exe = os.environ.get("WS_LOCAL_CI_GH") or shutil.which("gh")
    if not exe:
        return 127, "gh is not installed"
    try:
        r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip() or (r.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 2, str(exc)


def statuses(slug: Tuple[str, str], sha: str) -> Optional[List[dict]]:
    """The commit's local-ci statuses, newest first, or None when GitHub could not be read."""
    rc, out = gh(["api", f"repos/{slug[0]}/{slug[1]}/commits/{sha}/statuses?per_page=100"])
    if rc != 0:
        return None
    try:
        rows = json.loads(out or "[]")
    except ValueError:
        return None
    return [r for r in rows if str(r.get("context", "")).startswith(STATUS_PREFIX)]


def latest_by_context(rows: List[dict]) -> Dict[str, dict]:
    """GitHub lists a commit's statuses newest first; the first row per context is current."""
    out: Dict[str, dict] = {}
    for r in rows:
        out.setdefault(str(r.get("context")), r)
    return out


def verdict(rows: Optional[List[dict]], owner: str, os_name: str) -> Tuple[bool, str]:
    if rows is None:
        return False, "could not read the commit's statuses"
    cur = latest_by_context(rows).get(f"{STATUS_PREFIX}{os_name}")
    if not cur:
        return False, f"no {STATUS_PREFIX}{os_name} result on this commit"
    said = f"{cur.get('state')}: {cur.get('description') or 'no description'}"
    who = str((cur.get("creator") or {}).get("login") or "")
    if who.lower() != owner.lower():
        return False, f"posted by {who or 'an unknown account'}, not {owner} ({said})"
    return cur.get("state") == "success", said


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--self-test"]:
        return self_test()
    ap = argparse.ArgumentParser(prog="local-ci-gate.py", description="Has a machine already passed this commit?")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--os", required=True, choices=OS_NAMES)
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", a.repo) or not re.fullmatch(r"[0-9a-f]{40}", a.sha):
        print(f"{TAG}: --repo must be OWNER/NAME and --sha a full commit id", file=sys.stderr)
        return 2
    owner, name = a.repo.split("/", 1)
    rows = statuses((owner, name), a.sha)
    covered, why = verdict(rows, owner, a.os)
    line = f"covered={'true' if covered else 'false'}"
    print(line)
    print(f"{TAG}: {a.os} at {a.sha[:12]}: {why}", file=sys.stderr)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    return 2 if rows is None else 0


def self_test() -> int:
    fails: List[str] = []

    def ok(cond: bool, what: str) -> None:
        if not cond:
            fails.append(what)
            print(f"  FAIL {what}")

    def row(state: str, who: str = "Owner", os_name: str = "macos") -> dict:
        return {"context": f"{STATUS_PREFIX}{os_name}", "state": state, "creator": {"login": who}}

    ok(verdict([row("success")], "owner", "macos")[0], "the owner's green result covers the commit")
    ok(not verdict([row("success")], "owner", "windows")[0], "a Mac result doesn't cover Windows")
    ok(not verdict([], "owner", "macos")[0], "no result is not covered")
    ok(not verdict(None, "owner", "macos")[0], "an unreadable commit is not covered")
    for state in ("pending", "failure", "error"):
        ok(not verdict([row(state), row("success")], "owner", "macos")[0], f"a newer {state} beats an older success")
    ok(verdict([row("success"), row("failure")], "owner", "macos")[0], "a newer success beats an older failure")
    ok(not verdict([row("success", "github-actions[bot]")], "owner", "macos")[0], "a workflow's own status is refused")
    ok(not verdict([{"context": f"{STATUS_PREFIX}macos", "state": "success"}], "owner", "macos")[0],
       "a status with no creator is refused")
    ok(main(["--repo", "owner/x", "--sha", "main", "--os", "macos"]) == 2, "a branch name is not a commit id")
    print(f"{TAG}: self-test {'FAILED' if fails else 'ok'} ({len(fails)} failures)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
