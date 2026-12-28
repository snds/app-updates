#!/usr/bin/env python3
"""product-docs-check.py — a guide helps the person using the thing today, not the people who made it.

Agents leave their own notes in documentation: "Since 1.1", "Sean's ruling", "framework 09". This
check reads a project's Markdown guides with Vale and the rules in
02-shared-references/product-text/styles/Docs, and looks for components whose notes never say when to
use them. No model runs. **It only warns: findings never fail a change.** Text on screens has its own
check, product-text-check.py, which this one borrows its tools from.

A project opts in from its `.design-harness.json`:

    "product_docs": {
      "paths": ["docs/*.md"],
      "exclude": ["docs/*-migrating-*.md"],
      "team": {"people": ["Sean"], "decisions": ["Unicron"]},
      "parts": [{"file": "docs/03-components.md", "under": ["Notes by component"], "level": 3}]
    }

  paths    the guides (.md, .mdx). Leave out changelogs and migration guides: history belongs there
  exclude  files in them to leave out
  team     people: names of the makers; decisions: names that come before a decision's number ("Unicron 16")
  parts    where components are described: the file, the headings they sit under, and their heading level.
           Each one should say when to use it, when not to, and how it works for everyone

Only lines the change adds or edits are read, and only new components are asked for their parts.

Usage:
  product-docs-check.py [--repo DIR] [--base REF]   the change since REF (default: where this branch left main)
  product-docs-check.py --all [--list FILE]         every guide; --list writes the findings as Markdown
  product-docs-check.py --install                   install the pinned Vale
  product-docs-check.py --self-test [--need-tools]  --need-tools fails, rather than skips, when Vale is missing

Exit codes: 0 done, with or without warnings · 1 self-test failed · 2 could not run. Stdlib only; Python 3.9+.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Set

sys.dont_write_bytecode = True

_spec = importlib.util.spec_from_file_location("product_text_check", Path(__file__).resolve().parent / "product-text-check.py")
pt = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules[_spec.name] = pt  # type: ignore[union-attr]
_spec.loader.exec_module(pt)  # type: ignore[union-attr]

KEYS = {"paths", "exclude", "team", "parts"}
PARTS = {
    "when to use it": re.compile(r"\bwhen to use\b|\buse (?:it|this|one|them) (?:when|for|to|if|where)\b", re.I),
    "when not to use it": re.compile(r"\bwhen not to use\b|\b(?:don['’]t|do not|never) use\b|\binstead of\b|\bnot for\b", re.I),
    "accessibility": re.compile(r"accessib|screen reader|keyboard|\bfocus|\baria-", re.I),
}

# A table row that opens with a date is a log entry. A log is meant to hold history.
LOG_ROW = re.compile(r"\s*\|\s*20\d\d-\d\d")


class Warn(NamedTuple):
    path: str
    line: int
    text: str
    message: str
    rule: str


# --------------------------------------------------------------------------- config


def config_errors(b: object) -> List[str]:
    if not isinstance(b, dict):
        return ["must be an object"]

    def strings(v: object) -> bool:
        return isinstance(v, list) and all(isinstance(s, str) and s.strip() for s in v)

    errs = [f"unknown key {k!r}" for k in sorted(set(b) - KEYS)]
    if not b.get("paths"):
        errs.append("paths must name at least one guide")
    errs += [f"{k} must be a list of text values" for k in ("paths", "exclude") if not strings(b.get(k, []))]
    team = b.get("team", {})
    if not isinstance(team, dict) or set(team) - {"people", "decisions"} or not all(strings(v) for v in team.values()):
        errs.append("team takes people and decisions, each a list of names")
    parts = b.get("parts", [])
    if not isinstance(parts, list) or not all(
            isinstance(p, dict) and set(p) == {"file", "under", "level"} and isinstance(p["file"], str)
            and strings(p["under"]) and isinstance(p["level"], int) for p in parts):
        errs.append("each parts entry needs file, under (a list of headings) and level (a number)")
    return errs


def load_config(repo: Path) -> Optional[dict]:
    """The project's product_docs block, or None when it has not opted in."""
    try:
        cfg = json.loads((repo / pt.CONFIG).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise pt.CannotRun(f"cannot read {pt.CONFIG}: {exc}") from exc
    block = cfg.get("product_docs") if isinstance(cfg, dict) else None
    if block is None:
        return None
    errs = config_errors(block)
    if errs:
        raise pt.CannotRun(f"{pt.CONFIG} product_docs: " + "; ".join(errs))
    return block


def in_scope(path: str, cfg: dict) -> bool:
    return path.lower().endswith((".md", ".mdx")) and pt.matches(path, cfg["paths"]) and not pt.matches(path, cfg.get("exclude", []))


# --------------------------------------------------------------------------- rules


def team_rule(team: Dict[str, List[str]]) -> Optional[str]:
    """A Vale rule from the project's names. JSON strings are valid YAML, so nothing can break out."""
    def either(names: List[str]) -> str:
        return "(?:" + "|".join(re.sub(r"([^\w\s])", r"\\\1", n) for n in names) + ")"

    tokens = []
    if team.get("people"):
        tokens.append(r"\b" + either(team["people"]) + r"\b(?:['’]s)?")
    if team.get("decisions"):
        # "Unicron 16" is a decision; "Unicron 1.1" is a version and "16px" a size.
        tokens.append(r"\b" + either(team["decisions"]) + r"\s+\d+\b(?!\.\d|,\s*\d|\s*(?:px|%))")
    if not tokens:
        return None
    return ("extends: existence\nmessage: \"'%s' is a note between the makers. A reader can't look it up.\"\n"
            "level: warning\nnonword: true\ntokens:\n" + "".join(f"  - {json.dumps(t)}\n" for t in tokens))


def wording(docs: Dict[str, str], cfg: dict, vale: Path) -> List[Warn]:
    """What Vale finds in each guide. It skips code by itself."""
    if not docs:
        return []
    names = list(docs)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        shutil.copytree(pt.RULES / "styles", tmp / "styles")
        styles = ["Docs"]
        rule = team_rule(cfg.get("team", {}))
        if rule:
            (tmp / "styles" / "Project").mkdir()
            (tmp / "styles" / "Project" / "TeamNotes.yml").write_text(rule, encoding="utf-8")
            styles.append("Project")
        (tmp / "vale.ini").write_text("StylesPath = styles\nMinAlertLevel = warning\n[formats]\nmdx = md\n[*.md]\n"
                                      f"BasedOnStyles = {', '.join(styles)}\n", encoding="utf-8")
        for i, name in enumerate(names):
            (tmp / f"{i}.md").write_bytes(docs[name].encode("utf-8"))
        p = subprocess.run([str(vale), "--no-global", "--config", "vale.ini", "--output", "JSON",
                            *(f"{i}.md" for i in range(len(names)))], cwd=tmp, capture_output=True, timeout=pt.TIMEOUT_S)
    try:
        if p.returncode not in (0, 1):
            raise ValueError
        found = json.loads(p.stdout.decode("utf-8") or "{}")
        out = []
        for file, alerts in found.items():
            name = names[int(Path(file).stem)]
            rows = docs[name].splitlines()
            out += [Warn(name, a["Line"], rows[a["Line"] - 1].strip(), a["Message"], a["Check"]) for a in alerts
                    if not LOG_ROW.match(rows[a["Line"] - 1])]
    except (ValueError, AttributeError, KeyError, IndexError) as exc:
        raise pt.CannotRun("Vale failed: " + (p.stdout + p.stderr).decode("utf-8", "replace").strip()[-400:]) from exc
    return out


def missing_parts(name: str, source: str, spec: dict) -> List[Warn]:
    """Components, by heading, whose notes never say when to use them or how they work for everyone."""
    out: List[Warn] = []
    inside, fence = False, False
    current: Optional[List] = None  # [line, heading, text so far]
    under = {u.lower() for u in spec["under"]}

    def close() -> None:
        if current:
            gone = [part for part, seen in PARTS.items() if not seen.search(current[2])]
            if gone:
                out.append(Warn(name, current[0], current[1], "Doesn't say: " + ", ".join(gone) + ".", "Docs.MissingParts"))

    for i, line in enumerate(source.splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        m = None if fence else re.match(r"(#{1,6})\s+(.*?)\s*#*$", line)
        if m and len(m.group(1)) <= spec["level"]:
            close()
            current = None
            if len(m.group(1)) < spec["level"]:
                inside = m.group(2).lower() in under
            elif inside:
                current = [i, line.strip(), ""]
        elif current:
            current[2] += line + "\n"
    close()
    return out


# --------------------------------------------------------------------------- check


def collect(repo: Path, cfg: dict, start: Optional[str], vale: Path) -> List[Warn]:
    """Every finding, or only those on lines that are new since START."""
    if start is None:
        names = (pt.git(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z") or "").split("\0")
    else:
        names = pt.touched(repo, start)
    names = sorted({n for n in names if n and in_scope(n, cfg)})
    docs = {n: (repo / n).read_text(encoding="utf-8", errors="replace") for n in names if (repo / n).is_file()}
    old: Set[str] = set()
    if start is not None:
        for n in names:
            old |= {row.strip() for row in (pt.git(repo, "show", f"{start}:{n}", check=False) or "").splitlines()}
    found = wording(docs, cfg, vale)
    for spec in cfg.get("parts", []):
        if spec["file"] in docs:
            found += missing_parts(spec["file"], docs[spec["file"]], spec)
    return sorted({w for w in found if w.text not in old}, key=lambda w: (w.path, w.line, w.rule, w.message))


def table(found: List[Warn]) -> str:
    rows = ["| Line | Where | What the check says |", "|---|---|---|"]
    return "\n".join(rows + [f"| {pt.cell(w.text)} | {pt.cell(w.path)}:{w.line} | {pt.cell(w.message)} |" for w in found]) + "\n"


def check(repo: Path, base: Optional[str], everything: bool = False, list_to: Optional[str] = None, out=None) -> int:
    out = out or sys.stdout
    cfg = load_config(repo)
    if cfg is None:
        print(f"product-docs: nothing to do (no `product_docs` block in {pt.CONFIG})", file=out)
        return 0
    start = None if everything else pt.find_base(repo, base)
    if start and not any(in_scope(n, cfg) for n in pt.touched(repo, start)):
        print("product-docs: no guide in the change", file=out)
        return 0
    found = collect(repo, cfg, start, pt.find_tools(names=("vale",))["vale"])
    if list_to:
        Path(list_to).write_text(
            "# Guide text to look at\n\nWritten by the workspace's `product-docs-check.py --all --list`. Do not edit it by hand: "
            f"fix the guide, then write it again.\nThese are warnings. Some history is worth keeping.\n\n{len(found)} to look at.\n\n"
            + table(found), encoding="utf-8")
        print(f"product-docs: wrote {len(found)} warning(s) to {list_to}", file=out)
        return 0
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and found and not everything:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## New guide text to look at\n\nWould someone using this today need it? These are warnings and never block.\n\n"
                    + table(found) + "\n")
    for w in found:
        print(f"  {w.path}:{w.line}  “{w.text}”\n      look: {w.message} [{w.rule}]", file=out)
    print(f"product-docs: {len(found)} to look at (warnings only)", file=out)
    return 0


# --------------------------------------------------------------------------- self-test


def _self_test(need_tools: bool) -> int:
    import io

    fails: List[str] = []

    def ok(cond: bool, what: str) -> None:
        print(f"  {'✓' if cond else '✗'} {what}")
        if not cond:
            fails.append(what)

    parts = {"file": "docs/c.md", "under": ["Notes"], "level": 3}
    good = {"paths": ["docs/*.md"], "exclude": ["docs/old.md"], "team": {"people": ["Ann"], "decisions": ["Core"]}, "parts": [parts]}
    ok(config_errors(good) == [], "a full config is valid")
    ok(len(config_errors({"path": 1, "team": {"who": []}, "parts": [{}]})) == 4, "each problem in a wrong config is named")
    ok(in_scope("docs/a.md", good) and not in_scope("docs/old.md", good) and not in_scope("docs/a.ts", good), "only the listed guides are read")
    guide = ("## Notes\n### Chip\nUse it for a filter. Never use it as a button. Keyboard: Enter.\n### Tag\nA label.\n"
             "```\n### not a heading\n```\n## Other\n### Row\nText.\n")
    ok([(w.line, w.text, w.message) for w in missing_parts("docs/c.md", guide, parts)]
       == [(4, "### Tag", "Doesn't say: when to use it, when not to use it, accessibility.")],
       "a component that never says when to use it is shown, and only under the named heading")

    try:
        vale = pt.find_tools(names=("vale",))["vale"]
    except pt.CannotRun as exc:
        print(f"  {'✗' if need_tools else '-'} rules not tested: {exc}")
        print(f"product-docs-check self-test: {'FAIL' if fails or need_tools else 'ok, tools skipped'} ({len(fails)} failing)")
        return 1 if fails or need_tools else 0

    text = "Ann's pick (Core 16).\n\nCore 1.1 ships it. `Ann` is code.\n\nIt began\nas a copy.\n\n| When | What |\n|---|---|\n| 2026-01-02 | Ann chose it |\n"
    ok([(w.line, w.rule) for w in wording({"docs/a.md": text}, good, vale)]
       == [(1, "Project.TeamNotes"), (1, "Project.TeamNotes"), (5, "Docs.History")],
       "names and decision numbers are shown; versions, code and log rows are not; a rule reads across a wrapped line")

    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        (repo / "docs").mkdir()
        saved = os.environ.pop("GITHUB_STEP_SUMMARY", None)
        pt.git(repo, "init", "-q", "-b", "main")
        (repo / "docs" / "a.md").write_text("Since 1.1 it is round.\n", encoding="utf-8")
        (repo / pt.CONFIG).write_text(json.dumps({"product_docs": good}), encoding="utf-8")
        pt.git(repo, "add", "-A")
        pt.git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base")
        (repo / "docs" / "a.md").write_text("Since 1.1 it is round.\n\nBefore 2.0 it was square.\n", encoding="utf-8")
        buf = io.StringIO()
        os.environ["GITHUB_STEP_SUMMARY"] = str(repo / "summary.md")
        code = check(repo, "main", out=buf)
        ok(code == 0 and "a.md:3" in buf.getvalue() and "round" not in buf.getvalue(), "a new line is shown and never blocks; an old one is left alone")
        ok("Before 2.0 it was square." in (repo / "summary.md").read_text(encoding="utf-8"), "the summary page lists it")
        os.environ.pop("GITHUB_STEP_SUMMARY")
        if saved is not None:
            os.environ["GITHUB_STEP_SUMMARY"] = saved
    print(f"product-docs-check self-test: {'FAIL' if fails else 'ok'} ({len(fails)} failing)")
    return 1 if fails else 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--list", metavar="FILE")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--need-tools", action="store_true")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")  # a Windows console may not be UTF-8
    try:
        if a.self_test:
            return _self_test(a.need_tools)
        if a.install:
            pt.find_tools(install=True, names=("vale",))
            print("product-docs: Vale is installed")
            return 0
        if a.list and not a.all:
            ap.error("--list needs --all")
        return check(Path(a.repo).resolve(), a.base, a.all, a.list)
    except (pt.CannotRun, OSError, subprocess.TimeoutExpired) as exc:
        print(f"product-docs: could not run ({exc})")
        return 2


if __name__ == "__main__":
    sys.exit(main())
