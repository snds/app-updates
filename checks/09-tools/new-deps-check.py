#!/usr/bin/env python3
"""new-deps-check.py — refuse a newly added dependency that does not exist or was born yesterday.

Coding agents sometimes name packages that do not exist. Attackers register those names and wait
("slopsquatting"; a 2025 study of 576,000 generated samples found about one in five suggested at
least one package that did not exist). A brand-new package name is also how most malicious
packages arrive. osv-scanner cannot catch either: a package with no advisory yet looks clean.

This check reads the change, finds the direct dependencies it adds, and asks the public registry
two questions about each one: does it exist, and how old is it? It is one of the review harness's
checks (02-shared-references/review-harness.json → checks.new-deps) and runs in CI, because it
needs the network. A commit never waits on it.

Findings (both block):
  deps.not-found   the registry has no package by that name: a typo, a hallucination, or a trap
  deps.too-new     the package was first published fewer than --min-age-days days ago (default 30)

Manifests read: package.json (dependencies, devDependencies, optionalDependencies,
peerDependencies), requirements*.txt, pyproject.toml ([project] dependencies and
optional-dependencies). Local, git, file and URL specs are skipped: they are not registry names.

Usage:
  new-deps-check.py --repo DIR --base REF     dependencies added since REF (CI)
  new-deps-check.py --repo DIR --all          every direct dependency (a first look at a repo)
  new-deps-check.py --self-test

Waivers: `.security-waivers.json`, check "new-deps", with "package": "npm:<name>" or "pypi:<name>".
If a registry cannot be reached the check exits 2, and CI fails: a gate that could not look did not pass.
Exit codes: 0 pass · 1 findings · 2 could not run. Stdlib only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import importlib.util
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, List, Optional, Set, Tuple

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
NPM_KEYS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
MANIFESTS = ("package.json", "requirements*.txt", "pyproject.toml")
SKIP_SPEC = re.compile(r"^(?:file:|link:|workspace:|portal:|git\+|git:|github:|https?:|\.{0,2}/)")
TIMEOUT_S = 20


class Unreachable(Exception):
    pass


def _waivers():
    spec = importlib.util.spec_from_file_location("sec_waivers", HERE / "sec_waivers.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _norm_py(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse(rel: str, text: str) -> Set[str]:
    """Registry names ('npm:x' or 'pypi:x') a manifest asks for."""
    out: Set[str] = set()
    name = rel.rsplit("/", 1)[-1]
    if name == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return out
        for k in NPM_KEYS:
            for dep, spec in ((data or {}).get(k) or {}).items():
                spec = str(spec)
                if SKIP_SPEC.match(spec):
                    continue
                if spec.startswith("npm:"):  # an alias: the real name is inside the spec
                    real = spec[4:]
                    scoped = real.startswith("@")
                    if real.count("@") > (1 if scoped else 0):
                        real = real.rsplit("@", 1)[0]  # drop the version part
                    out.add("npm:" + real)
                else:
                    out.add("npm:" + dep)
        return out
    lines: List[str] = []
    if fnmatch.fnmatchcase(name, "requirements*.txt"):
        lines = text.splitlines()
    elif name == "pyproject.toml":
        block = re.search(r"(?ms)^\[project\]\s*$(.*?)(?=^\[)", text + "\n[")
        body = block.group(1) if block else ""
        opt = re.search(r"(?ms)^\[project\.optional-dependencies\]\s*$(.*?)(?=^\[)", text + "\n[")
        body += "\n" + (opt.group(1) if opt else "")
        lines = re.findall(r"[\"']([^\"']+)[\"']", "\n".join(re.findall(r"(?s)\[(.*?)\]", body)))
    for ln in lines:
        ln = ln.split("#", 1)[0].strip()
        if not ln or ln.startswith("-") or SKIP_SPEC.match(ln) or " @ " in ln:
            continue
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", ln)
        if m:
            out.add("pypi:" + _norm_py(m.group(1)))
    return out


def _git(repo: Path, *args: str) -> Tuple[int, str]:
    p = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout


def _is_manifest(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if any(part in ("node_modules", "fixtures", "_archive") for part in rel.split("/")[:-1]):
        return False
    return any(fnmatch.fnmatchcase(name, g) for g in MANIFESTS)


def added_deps(repo: Path, base: Optional[str]) -> Set[str]:
    """Names in the working tree's manifests that the base did not have. base=None: every name."""
    if base is None:
        _, out = _git(repo, "ls-files", "-z")
        rels = [f for f in out.split("\0") if f and _is_manifest(f)]
    else:
        code, out = _git(repo, "diff", "--name-only", "--diff-filter=ACMR", "-z", f"{base}...HEAD")
        if code != 0:
            code, out = _git(repo, "diff", "--name-only", "--diff-filter=ACMR", "-z", base)
        rels = [f for f in out.split("\0") if f and _is_manifest(f)]
    added: Set[str] = set()
    for rel in rels:
        try:
            new = parse(rel, (repo / rel).read_text(encoding="utf-8"))
        except OSError:
            continue
        old: Set[str] = set()
        if base is not None:
            c, text = _git(repo, "show", f"{base}:{rel}")
            if c == 0:
                old = parse(rel, text)
        added |= new - old
    return added


def _get(url: str) -> Optional[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "workspace-new-deps-check", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:  # noqa: S310 - fixed registry hosts
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise Unreachable(f"{url} answered {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise Unreachable(f"{url}: {exc}") from exc


def first_published(dep: str, fetch: Callable[[str], Optional[dict]] = _get) -> Optional[dt.datetime]:
    """When the package name first appeared, or None when the registry has no such package."""
    eco, name = dep.split(":", 1)
    if eco == "npm":
        data = fetch("https://registry.npmjs.org/" + urllib.parse.quote(name, safe="@"))
        if data is None:
            return None
        created = (data.get("time") or {}).get("created")
        stamps = [created] if created else [v for k, v in (data.get("time") or {}).items() if k not in ("modified",)]
    else:
        data = fetch(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json")
        if data is None:
            return None
        stamps = [f.get("upload_time_iso_8601") for files in (data.get("releases") or {}).values() for f in files]
        stamps = [s for s in stamps if s]
        if not stamps:  # a name with no files at all is as good as missing
            return None
    when = [dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")) for s in stamps if s]
    return min(when) if when else None


def check(deps: Set[str], min_age_days: int, fetch=_get, now: Optional[dt.datetime] = None) -> List[dict]:
    now = now or dt.datetime.now(dt.timezone.utc)
    found: List[dict] = []
    for dep in sorted(deps):
        born = first_published(dep, fetch)
        if born is None:
            found.append({"package": dep, "rule": "deps.not-found",
                          "message": "the registry has no package by this name (typo, hallucination, or a trap)",
                          "fix": "Check the name against the project's official docs; never install a guessed name."})
            continue
        if born.tzinfo is None:
            born = born.replace(tzinfo=dt.timezone.utc)
        age = (now - born).days
        if age < min_age_days:
            found.append({"package": dep, "rule": "deps.too-new",
                          "message": f"first published {age} day(s) ago ({born.date()}); new names are how most malicious packages arrive",
                          "fix": "Prefer an established package; or read its source and maintainer, then waive it with a reason and expiry."})
    return found


def _self_test() -> int:
    import tempfile

    fails: List[str] = []

    def ok(cond: bool, what: str) -> None:
        print(f"  {'✓' if cond else '✗'} {what}")
        if not cond:
            fails.append(what)

    pj = json.dumps({"dependencies": {"react": "^18.3.1", "local": "file:../x", "@acme/ui": "1.0.0",
                                      "alias": "npm:lodash@4.17.21"}, "devDependencies": {"vitest": "3.0.0"}})
    ok(parse("package.json", pj) == {"npm:react", "npm:@acme/ui", "npm:lodash", "npm:vitest"},
       "package.json: registry names are read; file: specs skipped; an alias resolves to its real name")
    req = "requests==2.32.3  # http\n-r base.txt\nDjango_Rest.framework>=3\ngit+https://x/y.git\npkg @ https://x/p.whl\n"
    ok(parse("requirements.txt", req) == {"pypi:requests", "pypi:django-rest-framework"},
       "requirements.txt: names are normalised; includes, git and URL specs skipped")
    pp = '[project]\nname = "x"\ndependencies = ["httpx>=0.27", "rich"]\n[project.optional-dependencies]\ndev = ["pytest"]\n[tool.x]\ny = ["no"]\n'
    ok(parse("pyproject.toml", pp) == {"pypi:httpx", "pypi:rich", "pypi:pytest"}, "pyproject.toml: project and optional deps are read")
    now = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
    reg = {"https://registry.npmjs.org/react": {"time": {"created": "2011-10-26T17:46:21Z"}},
           "https://registry.npmjs.org/@acme%2Ffresh": {"time": {"created": "2026-11-25T00:00:00Z"}},
           "https://pypi.org/pypi/requests/json": {"releases": {"2.0": [{"upload_time_iso_8601": "2013-09-24T00:00:00Z"}]}},
           "https://pypi.org/pypi/empty/json": {"releases": {}}}
    fetch = lambda u: reg.get(u)  # noqa: E731
    got = {(f["package"], f["rule"]) for f in check({"npm:react", "npm:@acme/fresh", "npm:reakt-dom-helpers",
                                                     "pypi:requests", "pypi:empty"}, 30, fetch, now)}
    ok(got == {("npm:@acme/fresh", "deps.too-new"), ("npm:reakt-dom-helpers", "deps.not-found"), ("pypi:empty", "deps.not-found")},
       "an old package passes; a missing, empty or five-day-old one is flagged")

    def down(_u):
        raise Unreachable("offline")
    try:
        check({"npm:react"}, 30, down, now)
        ok(False, "an unreachable registry is an error, never a pass")
    except Unreachable:
        ok(True, "an unreachable registry is an error, never a pass")
    with tempfile.TemporaryDirectory() as td:
        r = Path(td)
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "fixture@example.invalid"], ["config", "user.name", "f"]):
            _git(r, *args)
        (r / "package.json").write_text(json.dumps({"dependencies": {"react": "18.3.1"}}), encoding="utf-8")
        _git(r, "add", ".")
        _git(r, "commit", "-q", "-m", "a")
        (r / "package.json").write_text(json.dumps({"dependencies": {"react": "18.3.1", "left-padd": "1.0.0"}}), encoding="utf-8")
        _git(r, "commit", "-qam", "b")
        ok(added_deps(r, "HEAD~1") == {"npm:left-padd"}, "only the dependency the change adds is checked")
        ok(added_deps(r, None) == {"npm:react", "npm:left-padd"}, "--all checks every direct dependency")
    print(f"new-deps-check self-test: {'FAIL' if fails else 'ok'} ({len(fails)} failing)")
    return 1 if fails else 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--repo", default=".")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--base")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--min-age-days", type=int, default=30)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    repo = Path(a.repo).resolve()
    if not a.all and not a.base:
        print("new-deps-check: pass --base REF or --all", file=sys.stderr)
        return 2
    deps = added_deps(repo, None if a.all else a.base)
    if not deps:
        print("new-deps-check: no new direct dependency in the change")
        return 0
    try:
        found = check(deps, a.min_age_days)
    except Unreachable as exc:
        print(f"new-deps-check: could not reach the registry ({exc}); not a pass", file=sys.stderr)
        return 2
    active, notes = _waivers().load(repo, "new-deps")
    waived = {str(w.get("package")) for w in active}
    kept = [f for f in found if f["package"] not in waived]
    for f in kept:
        print(f"{f['package']} {f['rule']}: {f['message']}")
        print(f"    fix: {f['fix']}")
    for n in notes:
        print(f"note: {n}")
    if len(found) != len(kept):
        print(f"note: {len(found) - len(kept)} finding(s) waived in .security-waivers.json")
    print(f"new-deps-check: {len(deps)} new dependenc{'y' if len(deps) == 1 else 'ies'} checked, {len(kept)} finding(s)")
    return 1 if kept else 0


if __name__ == "__main__":
    sys.exit(main())
