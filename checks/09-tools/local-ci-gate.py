#!/usr/bin/env python3
"""local-ci-gate.py — did one of the owner's machines already pass this commit's checks?

CI asks this before a job it could skip. The answer is a green `local-ci/<os>` commit status, which
local-ci.py posts from the machine that ran the checks. Only the newest status counts, and only when
the repo's owner posted it: a workflow can also set statuses, and that proves nothing about a machine.

  local-ci-gate.py --repo OWNER/NAME --sha SHA --os macos|windows|linux [--claim-wait S] [--finish-wait S]
  local-ci-gate.py --self-test

It can wait. A machine that takes a commit posts `pending` first, which is its claim. With --claim-wait,
the gate gives the machines that long to claim the commit, then hands it to CI. Once it is claimed, the
gate waits for the result, up to --finish-wait after the claim. A machine that fell asleep or failed the
checks doesn't cover the commit, so CI runs the job.

Prints `covered=true` or `covered=false`, says why on stderr, and appends the answer to
$GITHUB_OUTPUT when that is set. Any doubt is `false`, so CI runs the job.

This file and its action are published to snds/app-updates by publish-checks.py. Change them in the
workspace, never in the copy.

Exit codes: 0 answered · 1 a self-test failed · 2 could not ask, or bad arguments. Stdlib only;
Python 3.9+.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

STATUS_PREFIX = "local-ci/"
OS_NAMES = ("macos", "windows", "linux")
GH_TIMEOUT_S = 30
POLL_S = 10
FINISH_WAIT_S = 900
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


def claimed_at(rows: Optional[List[dict]], owner: str, os_name: str) -> Optional[float]:
    """When one of the owner's machines started on this commit, if its run is still going."""
    cur = latest_by_context(rows or []).get(f"{STATUS_PREFIX}{os_name}") or {}
    who = str((cur.get("creator") or {}).get("login") or "")
    if cur.get("state") != "pending" or who.lower() != owner.lower():
        return None
    try:
        t = datetime.datetime.strptime(str(cur.get("created_at")), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return t.replace(tzinfo=datetime.timezone.utc).timestamp()


def finished(rows: Optional[List[dict]], owner: str, os_name: str) -> bool:
    cur = latest_by_context(rows or []).get(f"{STATUS_PREFIX}{os_name}") or {}
    who = str((cur.get("creator") or {}).get("login") or "")
    return who.lower() == owner.lower() and cur.get("state") in ("success", "failure", "error")


def wait_for(ask, owner: str, os_name: str, claim_wait: int, finish_wait: int,
             now=time.time, sleep=time.sleep) -> Tuple[Optional[List[dict]], str]:
    """The commit's statuses once there is an answer, and why the wait ended early, if it did."""
    start = now()
    while True:
        rows = ask()
        if finished(rows, owner, os_name):
            return rows, ""
        since = claimed_at(rows, owner, os_name)
        # The second limit holds even if a machine keeps claiming again without finishing.
        if since is not None and (now() - since >= finish_wait or now() - start >= claim_wait + finish_wait):
            return rows, f"claimed, but not finished within {finish_wait} s"
        if since is None and now() - start >= claim_wait:
            return rows, f"no machine claimed it within {claim_wait} s" if claim_wait else ""
        sleep(POLL_S)


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--self-test"]:
        return self_test()
    ap = argparse.ArgumentParser(prog="local-ci-gate.py", description="Has a machine already passed this commit?")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--os", required=True, choices=OS_NAMES)
    ap.add_argument("--claim-wait", type=int, default=0, metavar="S", help="give a machine this long to claim it")
    ap.add_argument("--finish-wait", type=int, default=FINISH_WAIT_S, metavar="S", help="then this long to finish")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", a.repo) or not re.fullmatch(r"[0-9a-f]{40}", a.sha):
        print(f"{TAG}: --repo must be OWNER/NAME and --sha a full commit id", file=sys.stderr)
        return 2
    owner, name = a.repo.split("/", 1)
    if a.claim_wait > 0:
        rows, early = wait_for(lambda: statuses((owner, name), a.sha), owner, a.os, a.claim_wait, a.finish_wait)
    else:
        rows, early = statuses((owner, name), a.sha), ""
    covered, why = verdict(rows, owner, a.os)
    why = f"{early} ({why})" if early else why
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
    clock = [1000000.0]

    def at(state: str, when: float, who: str = "Owner") -> dict:
        stamp = datetime.datetime.fromtimestamp(when, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return dict(row(state, who), created_at=stamp)

    def wait(answers) -> Tuple[bool, float, str]:
        """answers(seconds since the start) -> rows. Returns covered, seconds waited, why it ended early."""
        t0 = clock[0] = 1000000.0
        rows, early = wait_for(lambda: answers(clock[0] - t0), "owner", "macos", 120, 900,
                               now=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        return verdict(rows, "owner", "macos")[0], clock[0] - t0, early

    ok(wait(lambda s: [])[:2] == (False, 120), "nobody claims it: CI takes it after the claim wait")
    ok(wait(lambda s: None)[:2] == (False, 120), "GitHub unreadable: CI takes it after the claim wait")
    ok(wait(lambda s: [at("success", 0)])[:2] == (True, 0), "already passed: no wait")
    ok(wait(lambda s: [at("failure", 0)])[:2] == (False, 0), "already failed: CI runs it at once")
    ok(wait(lambda s: [] if s < 100 else [at("pending", 1000100)] if s < 500 else [at("success", 1000500)])[:2]
       == (True, 500), "claimed in time, then passed: covered")
    got = wait(lambda s: [at("pending", 1000000)])
    ok(got[:2] == (False, 900) and "not finished" in got[2], "a machine that fell asleep: CI takes it")
    ok(wait(lambda s: [at("pending", 999000)])[:2] == (False, 0), "a claim from long ago is not waited on")
    ok(wait(lambda s: [at("pending", 1000000 + s)])[1] <= 1020, "claiming again and again doesn't wait forever")
    ok(wait(lambda s: [at("pending", 1000000, "someone")])[:2] == (False, 120), "a stranger's claim is no claim")
    ok(wait(lambda s: None if 100 < s < 300 else [at("pending", 1000000)] if s < 400 else [at("success", 1000400)])[1] <= 400,
       "an unreadable moment ends the wait or is ridden out, never past the result")
    ok(main(["--repo", "owner/x", "--sha", "main", "--os", "macos"]) == 2, "a branch name is not a commit id")
    print(f"{TAG}: self-test {'FAILED' if fails else 'ok'} ({len(fails)} failures)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
