#!/usr/bin/env python3
"""pictures-check.py — a pull request that changes how screens look shows the pictures.

A reviewer cannot approve a look they never saw. On 2026-12-10 a Warpcore PR approved a baseline
of 752 screen fingerprints while the pictures stayed on the agent's machine. This check makes the
pictures part of the PR: one of the review harness's checks
(02-shared-references/review-harness.json → checks.pictures), run in CI on pull requests.

A project opts in from its `.design-harness.json`:

    "pictures": {
      "paths": ["apps/web/src/**", "design/drift-baseline/**"],
      "how": "the pictures CI job posts contact sheets and links them here"
    }

When a pull request touches a file under `paths`, its description needs a `## Pictures` section
(any heading level) holding at least one of:
  - an image: `![...](...)` or `<img ...>`
  - a link: `https://...` (a contact sheet, a workflow artifact, a hosted folder)
  - `none:` and a reason of 10 or more characters, when nothing anyone can see changed

Findings (block):
  pictures.missing   the change touches a declared path and the description has no Pictures section
  pictures.empty     the section is there but holds no image, link or reason

Editing the description re-runs the check (the caller workflow listens for `edited`).
No `pictures` block, no pull request (a push), or no declared path touched: the check passes.

Usage:
  pictures-check.py --repo DIR --base REF [--body-file F]   F defaults to the PR body in $GITHUB_EVENT_PATH
  pictures-check.py --self-test

Exit codes: 0 pass · 1 findings · 2 could not run. Stdlib only; Python 3.9+.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

CONFIG = ".design-harness.json"
HEADING = re.compile(r"^\s{0,3}#{1,6}\s*pictures\b.*$", re.I | re.M)
NEXT_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+\S", re.M)
IMAGE = re.compile(r"!\[[^\]]*\]\([^)\s]+[^)]*\)|<img\b[^>]*\bsrc=", re.I)
LINK = re.compile(r"https?://\S+", re.I)
NONE = re.compile(r"^\s*[-*]?\s*none\s*:\s*(.{10,})$", re.I | re.M)


def declared_paths(repo: Path) -> Optional[List[str]]:
    """The project's picture paths, or None when it has not opted in."""
    try:
        cfg = json.loads((repo / CONFIG).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    block = cfg.get("pictures") if isinstance(cfg, dict) else None
    if not isinstance(block, dict):
        return None
    paths = [str(p) for p in block.get("paths") or [] if str(p).strip()]
    return paths or None


def matches(path: str, globs: List[str]) -> bool:
    # fnmatch's * crosses slashes, so `src/**` and `src/*` both cover a whole tree.
    return any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path, g.rstrip("/") + "/*") for g in globs)


def touched_files(repo: Path, base: str) -> List[str]:
    out = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=repo, capture_output=True, text=True)
    if out.returncode != 0:  # a shallow base: fall back to the two-dot range
        out = subprocess.run(["git", "diff", "--name-only", base, "HEAD"], cwd=repo, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "git diff failed")
    return [l for l in out.stdout.splitlines() if l.strip()]


def pr_body(body_file: Optional[str]) -> Optional[str]:
    """The description, or None when this run is not for a pull request."""
    if body_file:
        return Path(body_file).read_text(encoding="utf-8")
    ev = os.environ.get("GITHUB_EVENT_PATH")
    if not ev or not Path(ev).is_file():
        return None
    event = json.loads(Path(ev).read_text(encoding="utf-8"))
    pr = event.get("pull_request")
    if not isinstance(pr, dict):
        return None
    return str(pr.get("body") or "")


def section(body: str) -> Optional[str]:
    m = HEADING.search(body)
    if not m:
        return None
    rest = body[m.end():]
    n = NEXT_HEADING.search(rest)
    return rest[: n.start()] if n else rest


def judge(body: str) -> Tuple[bool, str]:
    s = section(body)
    if s is None:
        return False, "pictures.missing: the description has no `## Pictures` section"
    if IMAGE.search(s) or LINK.search(s) or NONE.search(s):
        return True, "pictures: shown"
    return False, "pictures.empty: the Pictures section holds no image, link, or `none: <reason>`"


def check(repo: Path, base: Optional[str], body_file: Optional[str], out=None) -> int:
    out = out or sys.stdout
    globs = declared_paths(repo)
    if globs is None:
        print(f"pictures: pass (no `pictures` block in {CONFIG})", file=out)
        return 0
    body = pr_body(body_file)
    if body is None:
        print("pictures: pass (not a pull request)", file=out)
        return 0
    if not base:
        print("pictures: could not run (no base to compare with)", file=out)
        return 2
    hit = [f for f in touched_files(repo, base) if matches(f, globs)]
    if not hit:
        print("pictures: pass (no declared picture path in the change)", file=out)
        return 0
    ok, why = judge(body)
    if ok:
        print(f"pictures: pass ({len(hit)} file(s) under picture paths, and the description shows them)", file=out)
        return 0
    print(f"{why}.", file=out)
    print(f"  {len(hit)} changed file(s) under picture paths, for example: {', '.join(hit[:3])}", file=out)
    print("  Add a `## Pictures` section with images or a link to them (contact sheets, a workflow artifact),", file=out)
    print("  or `none: <why nothing visible changed>`. Editing the description re-runs this check.", file=out)
    return 1


def _self_test() -> int:
    import tempfile

    fails = 0

    def eq(name: str, got, want) -> None:
        nonlocal fails
        if got != want:
            fails += 1
            print(f"FAIL {name}: {got!r} != {want!r}")

    eq("no section", judge("## What\nstuff")[0], False)
    eq("empty section", judge("## Pictures\n\nLater.\n## Checks\nhttps://x.test")[0], False)
    eq("image", judge("## Pictures\n![home](https://x.test/a.png)")[0], True)
    eq("img tag", judge("### Pictures\n<img width=300 src=\"a.png\">")[0], True)
    eq("link", judge("## Pictures (all sizes)\nSheets: https://github.com/o/r/actions/runs/1/artifacts/2")[0], True)
    eq("none reason", judge("## Pictures\nnone: only test selectors changed")[0], True)
    eq("none too short", judge("## Pictures\nnone: n/a")[0], False)
    eq("link after section ignored", judge("## Pictures\nsoon\n## Sources\nhttps://x.test")[0], False)
    eq("glob tree", matches("apps/web/src/a/b.tsx", ["apps/web/src/**"]), True)
    eq("glob dir", matches("design/drift-baseline/x.json", ["design/drift-baseline"]), True)
    eq("glob miss", matches("server/x.ts", ["apps/web/src/**"]), False)

    with tempfile.TemporaryDirectory() as d:
        repo = Path(d)
        run = lambda *a: subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True, check=True)
        run("init", "-q", "-b", "main")
        run("config", "user.email", "t@t.test")
        run("config", "user.name", "t")
        (repo / "README.md").write_text("x\n")
        run("add", "-A")
        run("commit", "-q", "-m", "base")
        base = run("rev-parse", "HEAD").stdout.strip()
        (repo / "src").mkdir()
        (repo / "src" / "page.tsx").write_text("x\n")
        run("add", "-A")
        run("commit", "-q", "-m", "ui")
        body = repo / "body.md"
        sink = open(os.devnull, "w")
        body.write_text("## What\nA page.\n")
        eq("not opted in", check(repo, base, str(body), sink), 0)
        (repo / CONFIG).write_text(json.dumps({"pictures": {"paths": ["src/**"]}}))
        eq("opted in, missing", check(repo, base, str(body), sink), 1)
        body.write_text("## Pictures\n![p](https://x.test/p.png)\n")
        eq("opted in, shown", check(repo, base, str(body), sink), 0)
        (repo / CONFIG).write_text(json.dumps({"pictures": {"paths": ["docs/**"]}}))
        body.write_text("## What\n")
        eq("path not touched", check(repo, base, str(body), sink), 0)
        os.environ.pop("GITHUB_EVENT_PATH", None)
        (repo / CONFIG).write_text(json.dumps({"pictures": {"paths": ["src/**"]}}))
        eq("push, no PR", check(repo, base, None, sink), 0)
        sink.close()

    print("pictures-check self-test: " + ("ok" if not fails else f"{fails} failure(s)"))
    return 1 if fails else 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base")
    ap.add_argument("--body-file")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    try:
        return check(Path(a.repo).resolve(), a.base, a.body_file)
    except (OSError, RuntimeError, json.JSONDecodeError) as e:
        print(f"pictures: could not run ({e})")
        return 2


if __name__ == "__main__":
    sys.exit(main())
